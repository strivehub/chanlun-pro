"""
K线读取本地缓存层（读时回填）

设计要点：
1. 仅拦截"取最新N根K线"的请求（不传 start_date/end_date），
   指定时间区间的请求（如回测、按区间查询）原样透传上游，行为零变化；
2. 日/周/月/年线：走数据库缓存（db 的 a_klines_* 表，与回测 kline_sync 共表），
   未命中 -> 上游拉取 -> klines_insert 幂等 upsert 回填，下次直接读库零网络；
3. 分钟线：走进程内存缓存（不同数据源 bar 时间标签规则不同，
   跨源混写库会产生同日重复K线，故不入库；进程重启后首次请求拉一次上游）；
4. 非交易时段（ex.now_trading() is False）：本地有数据则零网络请求；
   盘中：同一 (code, freq) 按 KLINE_CACHE_INTRADAY_TTL 秒窗口去重网络请求；
5. 数据损坏自愈：读取时检测"未来日期"与"尾部 NaN/全零"，
   命中即 invalidate() 清库重建（upsert 幂等保证重拉安全）；
6. 任何内部异常一律降级为 ex.klines() 直连（缓存层最坏情形 = 现状行为）。
"""

import datetime
import threading
import time

import pandas as pd

from chanlun import config, fun

log = fun.get_logger()

# DB 读取根数：与 exchange_tdx 上游拉取量对齐（d/w/m/y 12页*700=8400，分钟 8页*700=5600）
_DB_READ_LIMITS = {"d": 8400, "w": 8400, "m": 8400, "y": 8400}
_DB_READ_LIMIT_DEFAULT = 5600

# 最后一条日期超过 now+该天数 视为"未来数据"损坏
_FUTURE_DAYS_TOLERANCE = 5

# 全量回填分块大小：klines_insert 对 sqlite 是单事务逐行 upsert，
# 8400 行一个事务会长时间持有写锁，导致并发请求 "database is locked"；
# 分块后每块独立 commit，写锁仅短时持有，块间间隙放行其他读写
_UPSERT_CHUNK = 500


def _is_minute_freq(frequency: str) -> bool:
    """30m/15m/5m 等分钟级周期（注意 'm' 是月线）"""
    return len(frequency) > 1 and frequency.endswith("m")


# 本地 config.py 不随 git 分发（被 .gitignore），旧版可能缺少以下新增配置项，
# 用 getattr 带默认值读取，避免 AttributeError 导致缓存层整体降级
def _cache_enable() -> bool:
    return getattr(config, "KLINE_CACHE_ENABLE", True)


def _cache_markets() -> list:
    return getattr(config, "KLINE_CACHE_MARKETS", ["a"])


def _cache_ttl() -> int:
    return getattr(config, "KLINE_CACHE_INTRADAY_TTL", 30)


class KlineCache:
    """K线本地缓存（读时回填），每个 market 一个实例"""

    def __init__(self, market: str):
        self.market = market
        self._ex_db = None
        self._lock = threading.RLock()
        # (code, freq) -> 最新一次上游返回的分钟级 DataFrame（内存缓存）
        self._mem_cache: dict[tuple, pd.DataFrame] = {}
        # (code, freq) -> 上次网络请求时间戳（盘中 TTL 窗口）
        self._last_fetch_ts: dict[tuple, float] = {}
        # (code, freq) -> 收盘刷新标记：每轮非交易时段首访刷新一次，
        # 防止非交易时段永远读到盘中写入的未完成当日 bar；盘中清除待下轮再刷
        self._closed_refreshed: set[tuple] = set()
        # (code, freq) -> threading.Lock：拉取回填仅锁单个 key，不同标的可并行
        self._key_locks: dict[tuple, threading.Lock] = {}

    def _key_lock(self, key: tuple) -> threading.Lock:
        """获取 (code, freq) 级拉取锁（per-key 锁，不同标的互不阻塞）"""
        with self._lock:
            _lk = self._key_locks.get(key)
            if _lk is None:
                _lk = threading.Lock()
                self._key_locks[key] = _lk
            return _lk

    @property
    def ex_db(self):
        """本地数据库行情（懒加载单例）"""
        if self._ex_db is not None:
            return self._ex_db
        from chanlun.exchange.exchange_db import ExchangeDB

        self._ex_db = ExchangeDB(self.market)
        return self._ex_db

    def invalidate(self, code: str, frequency: str):
        """
        主动失效：清内存缓存、清 TTL 标记、清库中该 code+freq 数据、
        同步删除回测 kline_sync 历史补齐标记文件（防脏数据被判定"已补齐"）
        """
        with self._lock:
            self._mem_cache.pop((code, frequency), None)
            self._last_fetch_ts.pop((code, frequency), None)
            self._closed_refreshed.discard((code, frequency))
            if self.market in _cache_markets() and not _is_minute_freq(
                frequency
            ):
                try:
                    self.ex_db.del_klines_by_code_freq(code, frequency)
                except Exception as e:  # noqa: BLE001
                    log.error(
                        f"kline_cache invalidate 清库失败 {self.market} "
                        f"{code} {frequency}：{e}"
                    )
                try:
                    _mark = (
                        config.get_data_path()
                        / "kline_sync_marks"
                        / self.market
                        / f"{code}_{frequency}.mark"
                    )
                    if _mark.is_file():
                        _mark.unlink()
                except Exception as e:  # noqa: BLE001
                    log.error(
                        f"kline_cache invalidate 删除历史补齐标记失败 {self.market} "
                        f"{code} {frequency}：{e}"
                    )

    def _read_db_checked(self, code: str, frequency: str) -> pd.DataFrame | None:
        """读取DB缓存（带损坏检测），无数据 / 损坏 / 异常 均返回 None"""
        _limit = _DB_READ_LIMITS.get(frequency, _DB_READ_LIMIT_DEFAULT)
        _k = self.ex_db.klines(code, frequency, args={"limit": _limit})
        if _k is None or len(_k) == 0:
            return None
        if self._is_corrupt(_k):
            log.warning(
                f"kline_cache 检测到缓存数据异常，已清除重建："
                f"{self.market} {code} {frequency}"
            )
            self.invalidate(code, frequency)
            return None
        return _k

    @staticmethod
    def _is_corrupt(klines: pd.DataFrame) -> bool:
        """
        损坏检测：
        1. 未来日期：最后一根日期超过 now + 容忍天数（脏数据/系统时间异常）；
        2. 尾部 NaN/全零：最新一根的 OHLC / volume 含 NaN，或 OHLC 全为 0（烂尾数据）。
        """
        _last_dt = klines.iloc[-1]["date"]
        try:
            _now = (
                pd.Timestamp.now(tz=_last_dt.tz)
                if _last_dt.tzinfo is not None
                else pd.Timestamp.now()
            )
        except Exception:  # noqa: BLE001
            return False
        if _last_dt > _now + pd.Timedelta(days=_FUTURE_DAYS_TOLERANCE):
            return True
        _row = klines.iloc[-1]
        _ohlc = [_row["open"], _row["high"], _row["low"], _row["close"]]
        if any(pd.isna(_v) for _v in _ohlc + [_row["volume"]]):
            return True
        if all(float(_v) == 0 for _v in _ohlc):
            return True
        return False

    def _read_local(
        self, code: str, frequency: str, is_minute: bool
    ) -> pd.DataFrame | None:
        """读取本地缓存（分钟走内存、日线级走DB），未命中返回 None"""
        if is_minute:
            _k = self._mem_cache.get((code, frequency))
            if _k is not None and len(_k) > 0:
                return _k
            return None
        return self._read_db_checked(code, frequency)

    def _upsert(self, code: str, frequency: str, klines: pd.DataFrame):
        """
        增量回填：仅写入 >= 库内最后日期 的行（含最后一根，用于刷新盘中变动）。
        sqlite 的 klines_insert 为逐行 upsert，全量写 8400 行耗时过长（分钟级），
        常规刷新场景只需写入尾部 1~2 根，秒级完成；库为空时才全量写入（一次性成本）。
        """
        _last = None
        try:
            _last = self.ex_db.query_last_datetime(code, frequency)
        except Exception as e:  # noqa: BLE001
            log.error(f"kline_cache 查询库内最后日期失败 {code} {frequency}：{e}")
        _last_dt = None
        if _last is not None and str(_last).strip() != "":
            _last_dt = pd.Timestamp(str(_last))
        if _last_dt is None:
            # 全量回填（首次）：分块短事务，避免长写锁阻塞并发请求
            for _i in range(0, len(klines), _UPSERT_CHUNK):
                self.ex_db.insert_klines(
                    code, frequency, klines.iloc[_i : _i + _UPSERT_CHUNK]
                )
            return
        _dates = klines["date"]
        if getattr(_dates.dt, "tz", None) is not None:
            _dates = _dates.dt.tz_localize(None)
        _tail = klines[_dates >= _last_dt]
        if len(_tail) > 0:
            self.ex_db.insert_klines(code, frequency, _tail)

    def _fetch_and_cache(
        self, ex, code: str, frequency: str, args, is_minute: bool
    ) -> pd.DataFrame | None:
        """
        拉取上游并回填缓存。
        持 (code, freq) 级锁而非市场级锁：同一 key 双重检查 TTL 防并发重复拉取，
        不同标的之间完全并行（原先市场级锁会把慢上游的不同标的串成请求雪崩）。
        """
        _key = (code, frequency)
        with self._key_lock(_key):
            _last_ts = self._last_fetch_ts.get(_key)
            if (
                _last_ts is not None
                and time.time() - _last_ts < _cache_ttl()
            ):
                _k = self._read_local(code, frequency, is_minute)
                if _k is not None:
                    return _k

            _k = ex.klines(code, frequency, args=args)
            if _k is None or len(_k) == 0:
                return _k
            try:
                if is_minute:
                    self._mem_cache[_key] = _k
                else:
                    self._upsert(code, frequency, _k)
                    # 回写后立即读库，保证返回数据与库内一致
                    _db_k = self._read_local(code, frequency, is_minute)
                    if _db_k is not None:
                        self._last_fetch_ts[_key] = time.time()
                        return _db_k
            except Exception as e:  # noqa: BLE001
                log.error(
                    f"kline_cache 回填缓存失败（降级返回上游数据）"
                    f"{self.market} {code} {frequency}：{e}"
                )
            self._last_fetch_ts[_key] = time.time()
            return _k

    def klines(
        self,
        ex,
        code: str,
        frequency: str,
        start_date=None,
        end_date=None,
        args=None,
    ) -> pd.DataFrame | None:
        """
        K线读取统一入口（带缓存）。

        :param ex: 上游交易所对象（get_exchange 的返回值）
        :param code: 标的代码，如 SH.000001
        :param frequency: 周期，如 d / 30m
        :param start_date: 需求区间开始；非 None 时直接透传上游（不走缓存）
        :param end_date: 需求区间结束；非 None 时直接透传上游（不走缓存）
        :param args: 上游 klines 的额外参数
        """
        try:
            return self._klines_inner(
                ex, code, frequency, start_date, end_date, args
            )
        except Exception as e:  # noqa: BLE001
            log.error(
                f"kline_cache 内部异常，降级上游直连 {self.market} "
                f"{code} {frequency}：{e}"
            )
            return ex.klines(code, frequency, start_date, end_date, args)

    def _klines_inner(
        self, ex, code: str, frequency: str, start_date, end_date, args
    ) -> pd.DataFrame | None:
        if not _cache_enable():
            return ex.klines(code, frequency, start_date, end_date, args)
        if self.market not in _cache_markets():
            return ex.klines(code, frequency, start_date, end_date, args)
        if start_date is not None or end_date is not None:
            # 缓存层只覆盖"取最新N根"场景，指定区间的请求原样透传
            return ex.klines(code, frequency, start_date, end_date, args)

        _is_minute = _is_minute_freq(frequency)
        _key = (code, frequency)
        _trading = None
        try:
            _trading = ex.now_trading()
        except Exception:  # noqa: BLE001
            _trading = None

        if _trading is True:
            # 盘中：清除收盘刷新标记（下轮非交易时段收盘后需重新刷新一次）
            self._closed_refreshed.discard(_key)

        # 非交易时段：本轮收盘后首访拉一次上游刷新（把盘中写入的未完成
        # 当日 bar 刷成收盘终值），之后零网络请求直读本地
        if _trading is False:
            _k = self._read_local(code, frequency, _is_minute)
            if _k is not None:
                if _key in self._closed_refreshed:
                    return _k
                _fresh = self._fetch_and_cache(
                    ex, code, frequency, args, _is_minute
                )
                if _fresh is not None and len(_fresh) > 0:
                    self._closed_refreshed.add(_key)
                    return _fresh
                return _k
            _fresh = self._fetch_and_cache(ex, code, frequency, args, _is_minute)
            if _fresh is not None and len(_fresh) > 0:
                self._closed_refreshed.add(_key)
            return _fresh

        # 盘中：TTL 窗口内直接读本地（未设置 TTL 或已过期则拉上游回填）
        _last_ts = self._last_fetch_ts.get(_key)
        if (
            _last_ts is not None
            and time.time() - _last_ts >= _cache_ttl()
        ):
            # TTL 已过期：清掉标记，走拉取回填路径刷新数据
            self._last_fetch_ts.pop(_key, None)
            _last_ts = None
        if _last_ts is not None:
            _k = self._read_local(code, frequency, _is_minute)
            if _k is not None:
                return _k

        return self._fetch_and_cache(ex, code, frequency, args, _is_minute)


_g_kline_caches: dict[str, KlineCache] = {}
_g_lock = threading.Lock()


def get_kline_cache(market: str) -> KlineCache:
    """获取指定市场的缓存实例（进程级单例）"""
    with _g_lock:
        if market not in _g_kline_caches:
            _g_kline_caches[market] = KlineCache(market)
        return _g_kline_caches[market]


def klines(
    market: str,
    ex,
    code: str,
    frequency: str,
    start_date=None,
    end_date=None,
    args=None,
) -> pd.DataFrame | None:
    """K线读取统一入口（模块级便捷方法）"""
    return get_kline_cache(market).klines(
        ex, code, frequency, start_date, end_date, args
    )


class CachedExchange:
    """
    K线读请求走缓存层的交易所代理：
    klines() 路由到 KlineCache，其余方法与属性全部透传原 ex。
    用于不方便在调用处逐个包裹的场景（如选股任务的 OnlineMarketDatas）。
    """

    def __init__(self, ex, market: str):
        self._ex = ex
        self._market = market

    def klines(
        self, code, frequency, start_date=None, end_date=None, args=None
    ) -> pd.DataFrame | None:
        return get_kline_cache(self._market).klines(
            self._ex, code, frequency, start_date, end_date, args
        )

    def __getattr__(self, name):
        return getattr(self._ex, name)


if __name__ == "__main__":
    from chanlun.exchange.exchange_tdx import ExchangeTDX

    _ex = ExchangeTDX()
    _cache = KlineCache("a")
    _s = datetime.datetime.now()
    _k1 = _cache.klines(_ex, "SH.000001", "d")
    print(f"首次（缓存未命中）：{time.time() - _s.timestamp():.2f}s {len(_k1)} 根")
    _s = datetime.datetime.now()
    _k2 = _cache.klines(_ex, "SH.000001", "d")
    print(f"二次（缓存命中）：{time.time() - _s.timestamp():.2f}s {len(_k2)} 根")
