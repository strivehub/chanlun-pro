"""
K线数据自动同步器：检测本地 sqlite 数据缺口 -> 在线数据源下载补齐 -> 幂等入库

设计要点：
1. 仅在回测任务执行前调用（task_runner），不改变图表/查询链路的取数逻辑；
2. 入库复用 ExchangeDB.insert_klines -> db.klines_insert（幂等 upsert，按 code+f+dt 去重）；
3. 在线源仅支持 market=a（ExchangeBaostock），其他市场不做自动更新；
4. 补数据策略：本地无数据 -> 全量下载需求区间；本地尾部不足 -> 增量追加缺口段；
   前部缺口不回补（历史前复权数据以本地已有为准，避免前复权漂移引发的整段重刷）；
5. 下载过程通过 progress_cb 实时上报文案，供任务进度展示。
"""

import datetime
import os
import socket
import time

import pandas as pd
import pytz

# 同步结果常量
SYNC_HIT = "hit"  # 本地数据已覆盖需求区间，未下载
SYNC_UPDATED = "updated"  # 下载并入库了新数据
SYNC_EMPTY = "empty"  # 有缺口但在线源返回空数据（如区间超出在线源范围）
SYNC_UNREACHABLE = "unreachable"  # 在线源网络不可达（如企业网封禁直连端口），跳过下载
SYNC_UNSUPPORTED = "unsupported"  # 市场不支持自动更新

# 下载异常重试次数
_RETRY_TIMES = 2

# 连通性预检（秒）：baostock 为 TCP 直连，企业网络可能封禁端口，
# 其库内 socket 无超时且失败会递归重登录，若不预检将导致任务永久卡死
_CONNECTIVITY_TIMEOUT = 10
# 全局 socket 默认超时（秒）：兜底防止 baostock 库内网络调用永久阻塞
_SOCKET_DEFAULT_TIMEOUT = 15
# 尾部缺口容忍天数：≤该天数且在线也无数时，视为"本地已到最新交易日"
# （覆盖 周末/长短节假日/当日K线未生成 等正常无数据场景）
_TAIL_GAP_TOLERANCE_DAYS = 10

# market -> (在线数据源类路径, 连通性预检 host, 端口)
_ONLINE_EX_MAP = {
    "a": (
        "chanlun.exchange.exchange_baostock",
        "ExchangeBaostock",
        "public-api.baostock.com",
        10030,
    ),
}

# 代理隧道（baostock 走原生 socket，不读 HTTP_PROXY 环境变量；
# 企业网络直连被封时，monkey-patch socketutil 让 connect 改走 HTTP CONNECT 隧道；
# 同参考工程 tick-stock-panel 已实测可行）
_PROXY_TUNNEL_INSTALLED = False


def _install_proxy_tunnel(proxy_host: str, proxy_port: int):
    """patch baostock socketutil：connect 到 baostock 端口时改走 HTTP CONNECT 代理隧道（幂等）"""
    global _PROXY_TUNNEL_INSTALLED
    if _PROXY_TUNNEL_INSTALLED:
        return
    import baostock.util.socketutil as sockutil

    _orig_socket = sockutil.socket.socket

    class _TunnelSocket(_orig_socket):
        def connect(self, address):
            _host, _port = address[0], address[1]
            if _port != 10030:
                return super().connect(address)
            try:
                super().connect((proxy_host, proxy_port))
                _req = (
                    f"CONNECT {_host}:{_port} HTTP/1.1\r\n"
                    f"Host: {_host}:{_port}\r\n"
                    f"User-Agent: baostock-client\r\n\r\n"
                )
                self.sendall(_req.encode("utf-8"))
                _resp = b""
                while b"\r\n\r\n" not in _resp and len(_resp) < 4096:
                    _chunk = self.recv(2048)
                    if not _chunk:
                        break
                    _resp += _chunk
                if b" 200 " not in _resp.split(b"\r\n", 1)[0]:
                    raise OSError(
                        _resp[:200].decode("utf-8", errors="replace")
                    )
                return
            except OSError:
                # 隧道失败回退原生直连，避免彻底阻断
                super().connect(address)

    sockutil.socket.socket = _TunnelSocket
    _PROXY_TUNNEL_INSTALLED = True


def _detect_proxy() -> tuple[str, int] | None:
    """
    解析可用代理：BAOSTOCK_PROXY=host:port 显式优先（off/0/false 显式禁用），
    未设置时从系统代理推导（Windows 下含注册表 IE 代理）。
    """
    _proxy = os.environ.get("BAOSTOCK_PROXY", "").strip()
    if _proxy.lower() in ("off", "0", "false", "none"):
        return None
    if not _proxy:
        import urllib.request

        _proxy = urllib.request.getproxies().get("http", "").strip()
        if not _proxy:
            return None
    if "://" in _proxy:
        _proxy = _proxy.split("://", 1)[1]
    if "@" in _proxy:
        _proxy = _proxy.rsplit("@", 1)[1]
    if ":" not in _proxy:
        return None
    _host, _, _port_s = _proxy.rpartition(":")
    try:
        return _host, int(_port_s)
    except ValueError:
        return None


class KlineSyncer:
    """K线数据自动同步器"""

    def __init__(self, market: str):
        self.market = market
        self.tz = pytz.timezone("Asia/Shanghai")
        self._online_ex = None

    @property
    def online_ex(self):
        """在线数据源（懒加载单例）"""
        if self._online_ex is not None:
            return self._online_ex
        if self.market not in _ONLINE_EX_MAP:
            return None
        import importlib

        _module, _cls_name = _ONLINE_EX_MAP[self.market][:2]
        _cls = getattr(importlib.import_module(_module), _cls_name)
        self._online_ex = _cls()
        return self._online_ex

    def _local_ex(self):
        from chanlun.exchange.exchange_db import ExchangeDB

        return ExchangeDB(self.market)

    def _check_online_reachable(self, progress_cb=None) -> bool:
        """
        连通性预检：TCP 直探在线源端口，避免库内无超时 socket 永久阻塞。
        直连不通时尝试经代理 HTTP CONNECT 隧道（企业网络），隧道可用则安装 monkey-patch。
        """
        _module, _cls_name, _host, _port = _ONLINE_EX_MAP[self.market]
        socket.setdefaulttimeout(_SOCKET_DEFAULT_TIMEOUT)
        try:
            with socket.create_connection(
                (_host, _port), timeout=_CONNECTIVITY_TIMEOUT
            ):
                return True
        except OSError:
            pass

        # 直连失败：尝试代理隧道
        _proxy = _detect_proxy()
        if _proxy is None:
            return False
        _phost, _pport = _proxy
        try:
            with socket.create_connection(
                (_phost, _pport), timeout=_CONNECTIVITY_TIMEOUT
            ) as _s:
                _s.settimeout(_CONNECTIVITY_TIMEOUT)
                _s.sendall(
                    f"CONNECT {_host}:{_port} HTTP/1.1\r\n"
                    f"Host: {_host}:{_port}\r\n\r\n".encode("utf-8")
                )
                _resp = _s.recv(1024)
            if b" 200 " not in _resp.split(b"\r\n", 1)[0]:
                return False
        except OSError:
            return False
        _install_proxy_tunnel(_phost, _pport)
        if progress_cb is not None:
            progress_cb(f"直连不通，已启用代理隧道（{_phost}:{_pport}）")
        return True

    def sync(
        self,
        code: str,
        frequency: str,
        need_start: datetime.datetime,
        need_end: datetime.datetime,
        progress_cb=None,
    ) -> tuple[str, int]:
        """
        同步单个 标的+周期 的K线数据。

        :param code: 标的代码，如 SH.512100
        :param frequency: 周期，如 d / 30m
        :param need_start: 需求区间开始（tz-aware）
        :param need_end: 需求区间结束（tz-aware）
        :param progress_cb: 进度回调 fn(msg: str)
        :return: (结果常量, 入库根数)
        """

        def _report(msg: str):
            if progress_cb is not None:
                progress_cb(f"{code} {frequency}：{msg}")

        if self.market not in _ONLINE_EX_MAP:
            _report("当前市场暂不支持自动更新数据，使用本地已有数据")
            return SYNC_UNSUPPORTED, 0

        ex_db = self._local_ex()
        _start_str = need_start.strftime("%Y-%m-%d")
        _end_str = need_end.strftime("%Y-%m-%d")

        # 本地最后数据日期
        local_last = ex_db.query_last_datetime(code, frequency)

        # 缺口区间计算
        if local_last is not None:
            if local_last >= _end_str:
                return SYNC_HIT, 0
            # 本地有数据但尾部不足：从本地最后日期的次日开始增量补
            _gap_start_dt = datetime.datetime.strptime(local_last, "%Y-%m-%d") + (
                datetime.timedelta(days=1)
            )
            _dl_start = max(_gap_start_dt.strftime("%Y-%m-%d"), _start_str)
        else:
            # 本地无数据：全量下载需求区间
            _dl_start = _start_str

        # 连通性预检：不通则降级跳过下载（本地数据有什么用什么），不阻塞任务
        if not self._check_online_reachable(progress_cb):
            _report(
                "在线数据源不可达（baostock 直连失败，请检查代理/VPN），跳过下载"
            )
            return SYNC_UNREACHABLE, 0

        _report(f"检查完成，下载缺口 {_dl_start} ~ {_end_str} …")

        # 在线下载（带重试）
        _online = self.online_ex
        if _online is None:
            return SYNC_UNSUPPORTED, 0
        klines: pd.DataFrame | None = None
        _last_err: Exception | None = None
        for _i in range(_RETRY_TIMES + 1):
            try:
                klines = _online.klines(
                    code, frequency, start_date=_dl_start, end_date=_end_str
                )
                _last_err = None
                break
            except Exception as e:  # noqa: BLE001
                _last_err = e
                _report(f"下载失败（第 {_i + 1} 次）：{e}，重试中 …")
                time.sleep(1)
        if _last_err is not None:
            raise _last_err

        if klines is None or len(klines) == 0:
            # 尾部小缺口（≤10天）在线也无数：多为 周末/节假日/当日K线未生成，
            # 视为本地已到最新交易日，避免误报"在线无数据"警告
            if local_last is not None:
                _tail_gap_days = (
                    datetime.datetime.strptime(_end_str, "%Y-%m-%d")
                    - datetime.datetime.strptime(local_last, "%Y-%m-%d")
                ).days
                if _tail_gap_days <= _TAIL_GAP_TOLERANCE_DAYS:
                    _report(f"本地数据已到最新交易日（{local_last}）")
                    return SYNC_HIT, 0
            _report(f"在线数据源无该区间数据（{_dl_start} ~ {_end_str}）")
            return SYNC_EMPTY, 0

        # 入库（幂等 upsert）
        _report(f"下载完成 {len(klines)} 根，写入本地库 …")
        ex_db.insert_klines(code, frequency, klines)
        _report(f"已入库 {len(klines)} 根（{_dl_start} ~ {_end_str}）")
        return SYNC_UPDATED, len(klines)
