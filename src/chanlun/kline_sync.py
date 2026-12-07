"""
K线数据自动同步器：检测本地 sqlite 数据缺口 -> 在线数据源下载补齐 -> 幂等入库

设计要点：
1. 仅在回测任务执行前调用（task_runner），不改变图表/查询链路的取数逻辑；
2. 入库复用 ExchangeDB.insert_klines -> db.klines_insert（幂等 upsert，按 code+f+dt 去重）；
3. 在线源仅支持 market=a（ExchangeBaostock），其他市场不做自动更新；
4. 补数据策略（数据起点 = 上市日期，不设任何固定前移天数）：
   - 本地无数据 -> 从历史锚点（早于任何上市日期）全量下载，在线源自动返回上市以来数据；
   - 本地有数据但未做历史补齐 -> 下载 锚点 ~ 本地最早日期前一天 的前置段，
     无论下载到多少都写标记文件（每个 code+freq 仅探测一次，防重复全量下载）；
   - 本地尾部不足 -> 增量追加缺口段（尾部 10 天内在线无数，视为已到最新交易日）；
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

# 历史锚点日期：早于任何上市日期，在线源按此查询自动返回上市以来的最早数据
_HISTORY_ANCHOR = "1990-01-01"
# 在线源单次查询返回行数上限（baostock 实测 4000 行截断），
# 下载量达到该值即翻页续传，否则长区间会出现中间缺口
_ONLINE_PAGE_LIMIT = 4000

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


def hist_mark_file(market: str, code: str, frequency: str):
    """
    历史补齐标记文件路径（唯一构造方：market/code/frequency → mark 文件）。
    kline_cache 的invalidate 等外部清理逻辑必须经由本模块函数，
    禁止自行拼接路径（历史原因曾两处复制粘贴，布局改动会静默失配）。
    """
    from chanlun.config import get_data_path

    _dir = get_data_path() / "kline_sync_marks" / market
    if _dir.is_dir() is False:
        _dir.mkdir(parents=True)
    return _dir / f"{code}_{frequency}.mark"


def clear_hist_mark(market: str, code: str, frequency: str) -> bool:
    """删除历史补齐标记文件；文件不存在也返回 True（幂等）"""
    _f = hist_mark_file(market, code, frequency)
    if _f.is_file():
        _f.unlink()
    return True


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

    def _hist_mark_file(self, code: str, frequency: str):
        """上市以来历史补齐标记文件路径（每个 code+freq 一个，存在即表示已补齐）"""
        return hist_mark_file(self.market, code, frequency)

    def _write_hist_mark(self, code: str, frequency: str):
        """写入历史补齐标记（内容为标记时间，便于排查）"""
        import pathlib

        _f = self._hist_mark_file(code, frequency)
        pathlib.Path(_f).write_text(
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            encoding="utf-8",
        )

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
        _end_str = need_end.strftime("%Y-%m-%d")

        # 本地最后数据日期 与 上市以来历史补齐标记
        local_last = ex_db.query_last_datetime(code, frequency)
        _hist_done = self._hist_mark_file(code, frequency).is_file()

        # 阶段0：本地数据已覆盖需求区间尾部、且上市以来历史已补齐 -> 无需联网
        if (
            local_last is not None
            and local_last >= _end_str
            and _hist_done
        ):
            return SYNC_HIT, 0

        # 连通性预检：不通则降级跳过下载（本地数据有什么用什么），不阻塞任务
        if not self._check_online_reachable(progress_cb):
            _report(
                "在线数据源不可达（baostock 直连失败，请检查代理/VPN），跳过下载"
            )
            return SYNC_UNREACHABLE, 0

        _online = self.online_ex
        if _online is None:
            return SYNC_UNSUPPORTED, 0

        def _download(dl_start: str, dl_end: str) -> pd.DataFrame | None:
            """在线下载（带重试），返回 K线 DataFrame（可能为空）"""
            _klines = None
            for _i in range(_RETRY_TIMES + 1):
                try:
                    _klines = _online.klines(
                        code, frequency, start_date=dl_start, end_date=dl_end
                    )
                    return _klines
                except Exception as e:  # noqa: BLE001
                    _report(f"下载失败（第 {_i + 1} 次）：{e}，重试中 …")
                    time.sleep(1)
            raise Exception(f"下载K线数据失败：{code} {frequency}（{_RETRY_TIMES + 1} 次）")  # noqa: TRY002

        def _download_all(dl_start: str, dl_end: str) -> pd.DataFrame | None:
            """
            分页下载整个 [dl_start, dl_end] 区间：
            在线源单次返回有行数上限（实测 4000 行截断），
            达到上限则从最后一根的下一日续传，避免长区间出现中间缺口。
            """
            _frames = []
            _cur_start = dl_start
            _last_date = None
            while _cur_start <= dl_end:
                _k = _download(_cur_start, dl_end)
                if _k is None or len(_k) == 0:
                    break
                _frames.append(_k)
                _cur_last = str(_k.iloc[-1]["date"])[:10]
                if len(_k) < _ONLINE_PAGE_LIMIT:
                    break
                # 防死循环：最后一根日期未前进则终止
                if _cur_last == _last_date:
                    break
                _last_date = _cur_last
                _cur_start = (
                    datetime.datetime.strptime(_cur_last, "%Y-%m-%d")
                    + datetime.timedelta(days=1)
                ).strftime("%Y-%m-%d")
            if not _frames:
                return None
            return pd.concat(_frames, ignore_index=True) if len(_frames) > 1 else _frames[0]

        _inserted = 0

        # 阶段1：上市以来历史补齐（每个 code+freq 仅一次，标记文件防重复）
        # 不区分本地有无数据：分页下载整个 [上市锚点, 需求结束] 一次性入库，
        # 幂等 upsert 自动补上头部/中间/尾部所有缺口，本地即拥有该标的上市以来全量数据
        if not _hist_done:
            _report(f"补齐上市以来历史 {_HISTORY_ANCHOR} ~ {_end_str} …")
            _k = _download_all(_HISTORY_ANCHOR, _end_str)
            if _k is not None and len(_k) > 0:
                ex_db.insert_klines(code, frequency, _k)
                _inserted += len(_k)
                _report(f"已入库 {len(_k)} 根（{_HISTORY_ANCHOR} ~ {_end_str}）")
            else:
                _report(f"在线数据源无该区间数据（{_HISTORY_ANCHOR} ~ {_end_str}）")
                return SYNC_EMPTY, 0
            self._write_hist_mark(code, frequency)
            return SYNC_UPDATED, _inserted

        # 阶段2：尾部增量补齐
        local_last = ex_db.query_last_datetime(code, frequency)
        if local_last is None:
            # 已写历史标记但本地无数据（库被清空等异常态），删标记下个任务重新补
            self._hist_mark_file(code, frequency).unlink(missing_ok=True)
            _report("本地数据缺失，已重置历史补齐标记")
            return SYNC_EMPTY, 0
        if local_last >= _end_str:
            return (SYNC_UPDATED, _inserted) if _inserted else (SYNC_HIT, 0)

        _dl_start = (
            datetime.datetime.strptime(local_last, "%Y-%m-%d")
            + datetime.timedelta(days=1)
        ).strftime("%Y-%m-%d")
        _report(f"检查完成，下载缺口 {_dl_start} ~ {_end_str} …")
        _k = _download_all(_dl_start, _end_str)
        if _k is None or len(_k) == 0:
            # 尾部小缺口（≤10天）在线也无数：多为 周末/节假日/当日K线未生成，
            # 视为本地已到最新交易日，避免误报"在线无数据"警告
            _tail_gap_days = (
                datetime.datetime.strptime(_end_str, "%Y-%m-%d")
                - datetime.datetime.strptime(local_last, "%Y-%m-%d")
            ).days
            if _tail_gap_days <= _TAIL_GAP_TOLERANCE_DAYS:
                _report(f"本地数据已到最新交易日（{local_last}）")
                return (SYNC_UPDATED, _inserted) if _inserted else (SYNC_HIT, 0)
            _report(f"在线数据源无该区间数据（{_dl_start} ~ {_end_str}）")
            return SYNC_EMPTY, 0

        ex_db.insert_klines(code, frequency, _k)
        _inserted += len(_k)
        _report(f"已入库 {len(_k)} 根（{_dl_start} ~ {_end_str}）")
        return SYNC_UPDATED, _inserted
