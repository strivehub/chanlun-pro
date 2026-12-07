"""
缠论计算缓存（CalcCache / CalcStore）—— SQLite 轻量存储 + 新鲜度短路

设计方案见：《缠论计算缓存与增量更新设计方案.md》Phase 1：
- 仅在开源引擎（CL_ENGINE=opensource）下启用
- 查询时缓存新鲜（最后一根K线指纹一致）直接返回，零计算
- 不新鲜/失效/异常 → 全量重算（与现有 process_klines 行为完全一致，天然不失真）
- 交易日 17:01 锚点任务对 watchlist 全量重算（calc_tasks.py）
- audit_log 记录计算事件，作为 Phase 2 影子对账的基线

铁律说明：Phase 1 没有任何增量计算路径，所有缓存条目均为全量计算结果，
等价性由"全量重算 = 现有行为"天然保证。
"""

import contextlib
import datetime
import hashlib
import json
import os
import pickle
import sqlite3
import threading
from concurrent.futures import BrokenExecutor, ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path

import pandas as pd

from chanlun import cl
from chanlun.cl_interface import ICL
from chanlun.config import get_data_path

SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
    market TEXT NOT NULL,
    code TEXT NOT NULL,
    frequencys TEXT NOT NULL,
    cl_config TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    memo TEXT DEFAULT '',
    PRIMARY KEY (market, code)
);
CREATE TABLE IF NOT EXISTS calc_results (
    market TEXT NOT NULL,
    code TEXT NOT NULL,
    frequency TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    state BLOB NOT NULL,
    last_kline_dt TEXT NOT NULL,
    last_kline_fp TEXT NOT NULL,
    prefix_digest TEXT,
    confirm_boundary TEXT,
    calc_mode TEXT NOT NULL,
    struct_summary TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (market, code, frequency, config_hash, engine_version)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market TEXT, code TEXT, frequency TEXT, config_hash TEXT,
    check_type TEXT NOT NULL,
    result TEXT NOT NULL,
    detail TEXT,
    action TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_code ON audit_log(market, code, frequency, created_at);
CREATE TABLE IF NOT EXISTS incr_health (
    market TEXT NOT NULL, code TEXT NOT NULL, frequency TEXT NOT NULL, config_hash TEXT NOT NULL,
    consecutive_fail INTEGER NOT NULL DEFAULT 0,
    degraded INTEGER NOT NULL DEFAULT 0,
    last_fail_at TEXT,
    PRIMARY KEY (market, code, frequency, config_hash)
);
"""

_ENGINE_VERSION_FILES = [
    "cl_opensource.py",
    "cl_bi_replica.py",
    "cl_interface.py",
]
_ENGINE_VERSION_DIRS = ["cl_engine"]

_engine_version_cache: str | None = None


def engine_version() -> str:
    """
    开源引擎代码指纹：引擎相关源码文件内容 md5。
    代码变更后旧缓存自动失效（全量重建），无静默错读。
    """
    global _engine_version_cache
    if _engine_version_cache is not None:
        return _engine_version_cache
    import chanlun

    pkg = Path(chanlun.__file__).parent
    h = hashlib.md5()
    for name in _ENGINE_VERSION_FILES:
        f = pkg / name
        if f.is_file():
            h.update(f.read_bytes())
    for d in _ENGINE_VERSION_DIRS:
        dpath = pkg / d
        if dpath.is_dir():
            for f in sorted(dpath.glob("*.py")):
                h.update(f.read_bytes())
    _engine_version_cache = h.hexdigest()
    return _engine_version_cache


def calc_store_available() -> bool:
    """仅在开源引擎下启用（官方加密引擎路径行为不变）"""
    return os.environ.get("CL_ENGINE", "").lower() in ("opensource", "os")


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def kline_fingerprint(row: pd.Series) -> str:
    """K线 OHLCV Decimal 指纹（复权漂移/新K线检测的判定基础）"""
    return "|".join(
        [str(row["date"])]
        + [str(Decimal(str(row[c]))) for c in ("open", "high", "low", "close", "volume")]
    )


# ---------------------------------------------------------------------- #
# 结构指纹（设计方案 4.4）：等价比对的规范序列化
# ---------------------------------------------------------------------- #


def _d(v) -> str:
    """数值 Decimal 规范化，消除浮点表示差异"""
    return str(Decimal(str(v)))


def _line_tuple(line) -> tuple:
    return (
        line.type,
        line.start.type,
        str(line.start.k.date),
        _d(line.start.val),
        line.end.type,
        str(line.end.k.date),
        _d(line.end.val),
        bool(line.is_done()),
    )


def _zs_tuple(zs) -> tuple:
    return (
        zs.zs_type,
        str(zs.start.k.date),
        str(zs.end.k.date) if zs.end is not None else "",
        _d(zs.zg) if zs.zg is not None else "",
        _d(zs.zd) if zs.zd is not None else "",
        _d(zs.gg) if zs.gg is not None else "",
        _d(zs.dd) if zs.dd is not None else "",
        zs.type,
        zs.line_num,
        zs.done,
        zs.real,
    )


def struct_fingerprint(
    cd: ICL,
    max_bis: int | None = None,
    max_xds: int | None = None,
    max_bizs: int | None = None,
    max_xdzs: int | None = None,
) -> str:
    """
    结构指纹：将缠论结构提取为确定性规范序列后 md5。

    - 价格数值一律 Decimal(str(v)) 规范化
    - MACD 指标数组不参与结构指纹（背驰/买卖点已把指标影响固化为结构结果）
    - max_* 限制各列表参与比对的条数（取前 N 条）：D1 前缀守卫必须用固定窗口
      （前后状态取相同 N），否则"列表增长"本身就会导致指纹不同
    - 纯函数，纳入回归测试（指纹自身必须稳定）
    """
    parts: list[str] = []

    bis = cd.get_bis()
    xds = cd.get_xds()
    bizss = cd.get_bi_zss()
    xdzss = cd.get_xd_zss()
    p_bis = bis if max_bis is None else bis[:max_bis]
    p_xds = xds if max_xds is None else xds[:max_xds]
    p_bizss = bizss if max_bizs is None else bizss[:max_bizs]
    p_xdzss = xdzss if max_xdzs is None else xdzss[:max_xdzs]
    for b in p_bis:
        parts.append(f"bi:{_line_tuple(b)}")
    for x in p_xds:
        parts.append(f"xd:{_line_tuple(x)}")
    for zs in p_bizss:
        parts.append(f"bizs:{_zs_tuple(zs)}")
    for zs in p_xdzss:
        parts.append(f"xdzs:{_zs_tuple(zs)}")
    for b in p_bis:
        for m in b.get_mmds():
            parts.append(f"bimmd:{b.type}:{str(b.start.k.date)}:{m.name}")
        for bc in b.get_bcs():
            parts.append(f"bibc:{b.type}:{str(b.start.k.date)}:{bc.type}:{bc.bc}")
    for x in p_xds:
        for m in x.get_mmds():
            parts.append(f"xdmmd:{x.type}:{str(x.start.k.date)}:{m.name}")
        for bc in x.get_bcs():
            parts.append(f"xdbc:{x.type}:{str(x.start.k.date)}:{bc.type}:{bc.bc}")
    return hashlib.md5("\n".join(parts).encode("UTF-8")).hexdigest()


# D1 前缀守卫的可变尾部缓冲（设计 4.2：窗口取大勿小）
PREFIX_GUARD_TAIL_BIS = 3
PREFIX_GUARD_TAIL_XDS = 2
PREFIX_GUARD_TAIL_ZSS = 1
# D2 影子对账：默认开启；抽样对账——每 N 次增量采纳执行 1 次影子全量对账
# （D1 前缀守卫仍然每次执行，抽样只影响 D2 的全量复核频率）
SHADOW_AUDIT_ENABLE = True
SHADOW_AUDIT_SAMPLE_EVERY = 3
# D4 失真降级阈值：连续 N 次失真 → 该条目永久降级为全量
DEGRADE_THRESHOLD = 3

# ---------------------------------------------------------------------- #
# 全量计算进程池（绕开 GIL：多个全量计算可在多核上真正并行）
# ---------------------------------------------------------------------- #

# 进程池开关/容量：False 或初始化失败时自动回退进程内计算（行为不变，仅失去并行）
# 4 worker：预热/影子对账常驻占 1~2 个，剩余给前台双窗口冷计算并行
FULL_CALC_PROCESS_POOL_ENABLE = True
FULL_CALC_POOL_WORKERS = max(1, min(4, os.cpu_count() or 1))

_calc_pool: ProcessPoolExecutor | None = None
_calc_pool_guard = threading.Lock()
# 池初始化/提交出现致命错误后置 True，永久回退进程内计算（避免反复失败重试拖慢请求）
_calc_pool_broken = False


def _full_calc_worker(code: str, frequency: str, cl_config: dict, klines: pd.DataFrame):
    """
    子进程全量计算 worker（ProcessPoolExecutor 通用 pickle 协议进出）。
    必须保持模块级 + 无副作用：Windows spawn 模式下子进程会 re-import 本模块。
    """
    cd_worker = cl.CL(code, frequency, cl_config)
    cd_worker.process_klines(klines)
    return cd_worker


def _get_calc_pool() -> ProcessPoolExecutor | None:
    """懒加载进程池单例；不可用返回 None（调用方回退进程内计算）"""
    global _calc_pool, _calc_pool_broken
    if not FULL_CALC_PROCESS_POOL_ENABLE or _calc_pool_broken:
        return None
    if _calc_pool is None:
        with _calc_pool_guard:
            if _calc_pool is None:
                try:
                    _calc_pool = ProcessPoolExecutor(
                        max_workers=FULL_CALC_POOL_WORKERS,
                    )
                except Exception as e:  # noqa: BLE001
                    _calc_pool_broken = True
                    print(f"CalcCache 进程池初始化失败，回退进程内计算 - {e}")
                    return None
    return _calc_pool


def run_full_calc(code: str, frequency: str, cl_config: dict, klines: pd.DataFrame):
    """
    全量计算统一入口：优先提交进程池（绕开 GIL，多请求/影子对账可并行），
    池不可用或提交/执行异常时回退进程内计算——结果完全一致，仅失去并行。
    """
    pool = _get_calc_pool()
    if pool is not None:
        try:
            return pool.submit(_full_calc_worker, code, frequency, cl_config, klines).result()
        except BrokenExecutor as e:  # noqa: BLE001
            # 进程池致命损坏（子进程崩溃等）→ 永久降级为进程内计算
            global _calc_pool_broken
            _calc_pool_broken = True
            if CalcStore._logger() is not None:
                CalcStore._logger().error(
                    f"CalcCache 进程池损坏，回退进程内计算 {code} {frequency} - {e}"
                )
        except Exception as e:  # noqa: BLE001
            # 派发/执行异常（序列化失败等）→ 本次回退进程内，池保留供后续尝试
            if CalcStore._logger() is not None:
                CalcStore._logger().warning(
                    f"CalcCache 进程池计算异常，本次回退进程内 {code} {frequency} - {e}"
                )
    cd = cl.CL(code, frequency, cl_config)
    cd.process_klines(klines)
    return cd


class CalcStore:
    """
    缠论计算结果 SQLite 存储（WAL 模式，短事务，计算在事务外完成）
    """

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or (get_data_path() / "calc_cache.db")
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # D2 影子对账在跑的 key 集合（同一 key 不重入）
        self._shadow_running: set[str] = set()
        self._shadow_guard = threading.Lock()
        # D2 抽样对账计数（每 SHADOW_AUDIT_SAMPLE_EVERY 次增量采纳执行 1 次对账）
        self._shadow_sample_count = 0
        self._init_db()

    # ------------------------------------------------------------------ #
    # 基础
    # ------------------------------------------------------------------ #

    @contextlib.contextmanager
    def _conn(self):
        """短事务连接：退出时提交并关闭（防止连接泄漏 + Windows 文件锁）"""
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self):
        with self._conn() as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    def lock(self, market: str, code: str, frequency: str, config_hash: str) -> threading.Lock:
        """per-(code,freq,config) 进程内锁，合并并发重入计算"""
        key = f"{market}|{code}|{frequency}|{config_hash}"
        with self._locks_guard:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
            return self._locks[key]

    def audit(
        self,
        market: str,
        code: str,
        frequency: str,
        config_hash: str,
        check_type: str,
        result: str,
        detail: str | None = None,
        action: str | None = None,
    ):
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO audit_log (market, code, frequency, config_hash, "
                    "check_type, result, detail, action, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        market,
                        code,
                        frequency,
                        config_hash,
                        check_type,
                        result,
                        detail,
                        action,
                        _now_str(),
                    ),
                )
        except Exception:  # noqa: BLE001
            # 审计写入失败不影响主流程
            pass

    # ------------------------------------------------------------------ #
    # 查询路径：新鲜度判定 + 全量计算写库
    # ------------------------------------------------------------------ #

    def get_fresh(
        self,
        market: str,
        code: str,
        frequency: str,
        config_hash: str,
        klines: pd.DataFrame,
    ) -> ICL | None:
        """
        新鲜度判定链（设计 5.3）：
        miss / engine_version 变 / 序列化失败 / 断档 / 历史漂移 / 最后一根指纹不一致 → None
        最后一根指纹一致 → 返回反序列化对象（零计算，目标 <100ms）
        """
        cd, last_fp = self._restore_valid(market, code, frequency, config_hash, klines)
        if cd is None:
            return None
        if kline_fingerprint(klines.iloc[-1]) == last_fp:
            return cd
        return None

    def _restore_valid(
        self,
        market: str,
        code: str,
        frequency: str,
        config_hash: str,
        klines: pd.DataFrame,
    ) -> tuple[ICL | None, str | None]:
        """
        恢复缓存状态并做校验（不含最后一根K线新鲜度比对）。
        校验通过返回 (反序列化对象, 缓存记录的最后K线指纹)，否则 (None, None)。
        """
        if len(klines) == 0:
            return None, None
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT state, last_kline_fp FROM calc_results "
                    "WHERE market=? AND code=? AND frequency=? AND config_hash=? "
                    "AND engine_version=?",
                    (market, code, frequency, config_hash, engine_version()),
                ).fetchone()
        except Exception:  # noqa: BLE001
            return None, None
        if row is None:
            return None, None
        state_blob, last_fp = row
        try:
            cd: ICL = pickle.loads(state_blob)
        except Exception as e:  # noqa: BLE001
            # F6 防线：序列化失败 → 失效该条目，回退全量
            self._delete_result(market, code, frequency, config_hash)
            self.audit(
                market, code, frequency, config_hash,
                "freshness", "FAIL", f"unpickle error: {e}", "fallback_full",
            )
            return None, None

        try:
            src_klines = cd.get_src_klines()
            # 恢复自检（F6）：状态完整性断言
            if len(src_klines) == 0:
                raise RuntimeError("empty src_klines after unpickle")
            # 断档检测（F4，与 file_db 现有逻辑同口径）
            if (
                src_klines[-1].date < klines.iloc[0]["date"]
                or src_klines[0].date > klines.iloc[0]["date"]
            ):
                self.audit(
                    market, code, frequency, config_hash,
                    "freshness", "FAIL", "kline gap detected", "fallback_full",
                )
                return None, None
            # 历史数据漂移检测（F3，与 file_db 现有逻辑同口径：倒数第二根 OHLCV）
            if len(src_klines) >= 2 and len(klines) >= 2:
                cd_pre = src_klines[-2]
                src_rows = klines[klines["date"] == cd_pre.date]
                if (
                    len(src_rows) == 0
                    or Decimal(str(src_rows.iloc[0]["close"])) != Decimal(str(cd_pre.c))
                    or Decimal(str(src_rows.iloc[0]["high"])) != Decimal(str(cd_pre.h))
                    or Decimal(str(src_rows.iloc[0]["low"])) != Decimal(str(cd_pre.l))
                    or Decimal(str(src_rows.iloc[0]["open"])) != Decimal(str(cd_pre.o))
                    or Decimal(str(src_rows.iloc[0]["volume"])) != Decimal(str(cd_pre.a))
                ):
                    self.audit(
                        market, code, frequency, config_hash,
                        "freshness", "FAIL", "history kline drift", "fallback_full",
                    )
                    return None, None
            # 最近100根数量一致性（与 file_db 现有逻辑同口径）
            if len(src_klines) >= 100 and len(klines) >= 100:
                _valid_cd = src_klines[-100:]
                _valid_src = klines[
                    (klines["date"] >= _valid_cd[0].date)
                    & (klines["date"] <= _valid_cd[-1].date)
                ]
                if len(_valid_cd) != len(_valid_src):
                    self.audit(
                        market, code, frequency, config_hash,
                        "freshness", "FAIL",
                        f"kline count mismatch [{len(_valid_cd)} != {len(_valid_src)}]",
                        "fallback_full",
                    )
                    return None, None
        except Exception as e:  # noqa: BLE001
            self.audit(
                market, code, frequency, config_hash,
                "freshness", "FAIL", f"freshness check error: {e}", "fallback_full",
            )
            return None, None
        return cd, last_fp

    def full_calc_and_save(
        self,
        market: str,
        code: str,
        frequency: str,
        cl_config: dict,
        klines: pd.DataFrame,
        config_hash: str,
    ) -> ICL:
        """
        全量计算并写库（慢路径，与现有 process_klines 行为完全一致 → 永不失真）。
        调用方需已持有 per-key 锁（或接受并发重复计算，结果幂等）。
        """
        cd = run_full_calc(code, frequency, cl_config, klines)
        self.save(market, code, frequency, config_hash, cd, klines, calc_mode="full")
        self.audit(
            market, code, frequency, config_hash,
            "full_calc", "PASS", None, "adopt_full",
        )
        return cd

    # ------------------------------------------------------------------ #
    # 增量快路径 + 防线（设计 5.2 / 4.3）
    # ------------------------------------------------------------------ #

    def _try_incremental(
        self,
        market: str,
        code: str,
        frequency: str,
        cl_config: dict,
        klines: pd.DataFrame,
        config_hash: str,
    ) -> ICL | None:
        """
        增量快路径：恢复缓存状态 → replica 快照续放（O(Δ)）→ D1 前缀守卫。
        成功返回增量结果；任何异常/守卫失败返回 None（调用方走慢路径全量重算，
        慢路径结果 = 现有全量行为，铁律自动满足）。
        """
        cd, _last_fp = self._restore_valid(
            market, code, frequency, config_hash, klines
        )
        if cd is None:
            return None
        # D1 前缀守卫：固定窗口（增量前后取相同条数）比对不可变前缀
        bis = cd.get_bis()
        xds = cd.get_xds()
        n_bis = max(len(bis) - PREFIX_GUARD_TAIL_BIS, 0)
        n_xds = max(len(xds) - PREFIX_GUARD_TAIL_XDS, 0)
        n_bizs = max(len(cd.get_bi_zss()) - PREFIX_GUARD_TAIL_ZSS, 0)
        n_xdzs = max(len(cd.get_xd_zss()) - PREFIX_GUARD_TAIL_ZSS, 0)
        fp_before = struct_fingerprint(cd, n_bis, n_xds, n_bizs, n_xdzs)
        try:
            # 引擎增量：合并新K线 + replica 快照续放，其余层按合并后数据重算
            cd.process_klines(klines)
        except Exception as e:  # noqa: BLE001
            self.audit(
                market, code, frequency, config_hash,
                "incr_calc", "FAIL", f"incr process error: {e}", "fallback_full",
            )
            self._health_fail(market, code, frequency, config_hash)
            return None
        fp_after = struct_fingerprint(cd, n_bis, n_xds, n_bizs, n_xdzs)
        if fp_after != fp_before:
            # D1 拦截：增量改动了不可变前缀（F1）→ 丢弃增量结果，回退全量
            self.audit(
                market, code, frequency, config_hash,
                "prefix_guard", "FAIL",
                f"prefix digest changed: {fp_before} -> {fp_after}",
                "fallback_full",
            )
            self._health_fail(market, code, frequency, config_hash)
            return None
        # D1 通过 → 采纳增量结果，写缓存（calc_mode=incr）
        self.save(market, code, frequency, config_hash, cd, klines, calc_mode="incr")
        self.audit(
            market, code, frequency, config_hash,
            "incr_calc", "PASS", None, "adopt_incr",
        )
        # D2 影子对账（异步）：全量重算与增量结果做全结构指纹比对
        self._schedule_shadow(
            market, code, frequency, cl_config, klines, config_hash,
            struct_fingerprint(cd),
        )
        return cd

    def _shadow_should_sample(self) -> bool:
        """D2 抽样判定：每 SHADOW_AUDIT_SAMPLE_EVERY 次调用放行一次（需持有 _shadow_guard）"""
        self._shadow_sample_count += 1
        if SHADOW_AUDIT_SAMPLE_EVERY > 1:
            return self._shadow_sample_count % SHADOW_AUDIT_SAMPLE_EVERY == 0
        return True

    def _schedule_shadow(
        self,
        market: str,
        code: str,
        frequency: str,
        cl_config: dict,
        klines: pd.DataFrame,
        config_hash: str,
        incr_fp: str,
    ):
        """
        D2 影子对账：后台低优先级全量重算，与增量结果比对。
        一致 → audit PASS + 重置失真计数；不一致 → 全量覆盖缓存 + 告警 +
        失真计数（D4：连续 N 次降级为全量）。同一 key 已有对账在跑则跳过
        （高频场景下自然形成抽样）。
        """
        if not SHADOW_AUDIT_ENABLE:
            return
        key = f"{market}|{code}|{frequency}|{config_hash}"
        with self._shadow_guard:
            if key in self._shadow_running:
                return
            # 抽样对账：每 N 次增量采纳执行 1 次（D1 前缀守卫每次都有，此处仅降 D2 复核频率）
            if not self._shadow_should_sample():
                return
            self._shadow_running.add(key)

        def _run():
            try:
                # 路由进程池：全量复核在子进程执行，不与前台计算抢 GIL
                cd_full = run_full_calc(code, frequency, cl_config, klines)
                full_fp = struct_fingerprint(cd_full)
                # 只在该条目未被后续更新覆盖时比对/覆盖（避免竞态错判）
                with self.lock(market, code, frequency, config_hash):
                    cur_fp = self._stored_last_fp(
                        market, code, frequency, config_hash
                    )
                    if cur_fp != kline_fingerprint(klines.iloc[-1]):
                        return  # 已被更新，本次对账作废
                    if full_fp != incr_fp:
                        # 失真！用全量结果覆盖缓存 + 告警 + audit 差异记录
                        self.save(
                            market, code, frequency, config_hash, cd_full, klines,
                            calc_mode="full",
                        )
                        self.audit(
                            market, code, frequency, config_hash,
                            "shadow", "FAIL",
                            f"incr fp {incr_fp} != full fp {full_fp}",
                            "fallback_full",
                        )
                        degraded = self._health_fail(
                            market, code, frequency, config_hash
                        )
                        _log = self._logger()
                        if _log is not None:
                            _log.error(
                                f"CalcCache 影子对账失真 {market} {code} {frequency}"
                                f"{'，已达降级阈值，永久走全量' if degraded else ''}"
                            )
                    else:
                        self.audit(
                            market, code, frequency, config_hash,
                            "shadow", "PASS", None, "adopt_incr",
                        )
                        self._health_pass(market, code, frequency, config_hash)
            except Exception as e:  # noqa: BLE001
                self.audit(
                    market, code, frequency, config_hash,
                    "shadow", "FAIL", f"shadow audit error: {e}", "keep_incr",
                )
            finally:
                with self._shadow_guard:
                    self._shadow_running.discard(key)

        threading.Thread(target=_run, daemon=True, name="clcalc-shadow").start()

    def _stored_last_fp(
        self, market: str, code: str, frequency: str, config_hash: str
    ) -> str | None:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT last_kline_fp FROM calc_results "
                    "WHERE market=? AND code=? AND frequency=? AND config_hash=? "
                    "AND engine_version=?",
                    (market, code, frequency, config_hash, engine_version()),
                ).fetchone()
            return row[0] if row else None
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ #
    # D4：失真计数与降级（incr_health）
    # ------------------------------------------------------------------ #

    def _health_fail(
        self, market: str, code: str, frequency: str, config_hash: str
    ) -> bool:
        """失真计数 +1；连续 >= DEGRADE_THRESHOLD 次则永久降级为全量。返回是否已降级"""
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT consecutive_fail, degraded FROM incr_health "
                    "WHERE market=? AND code=? AND frequency=? AND config_hash=?",
                    (market, code, frequency, config_hash),
                ).fetchone()
                cf = (row[0] if row else 0) + 1
                degraded = 1 if cf >= DEGRADE_THRESHOLD else (row[1] if row else 0)
                conn.execute(
                    "INSERT INTO incr_health (market, code, frequency, config_hash, "
                    "consecutive_fail, degraded, last_fail_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT (market, code, frequency, config_hash) DO UPDATE SET "
                    "consecutive_fail=excluded.consecutive_fail, "
                    "degraded=excluded.degraded, last_fail_at=excluded.last_fail_at",
                    (
                        market, code, frequency, config_hash,
                        cf, degraded, _now_str(),
                    ),
                )
            if degraded == 1:
                self.audit(
                    market, code, frequency, config_hash,
                    "health", "FAIL",
                    f"consecutive_fail {cf} >= {DEGRADE_THRESHOLD}",
                    "degraded_to_full",
                )
            return degraded == 1
        except Exception:  # noqa: BLE001
            return False

    def _health_pass(self, market: str, code: str, frequency: str, config_hash: str):
        """对账通过：重置连续失真计数（degraded 保持，需人工恢复）"""
        try:
            with self._conn() as conn:
                conn.execute(
                    "UPDATE incr_health SET consecutive_fail=0 "
                    "WHERE market=? AND code=? AND frequency=? AND config_hash=?",
                    (market, code, frequency, config_hash),
                )
        except Exception:  # noqa: BLE001, S110
            pass

    def _health_degraded(
        self, market: str, code: str, frequency: str, config_hash: str
    ) -> bool:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT degraded FROM incr_health "
                    "WHERE market=? AND code=? AND frequency=? AND config_hash=?",
                    (market, code, frequency, config_hash),
                ).fetchone()
            return bool(row and row[0] == 1)
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _logger():
        try:
            from chanlun import fun

            return fun.get_logger()
        except Exception:  # noqa: BLE001
            return None

    def update_and_get(
        self,
        market: str,
        code: str,
        frequency: str,
        cl_config: dict,
        klines: pd.DataFrame,
        config_hash: str,
    ) -> ICL:
        """
        查询入口（设计 5.2 快慢双路径）：
        新鲜 → 零计算返回；否则加锁后：增量快路径（D1 守卫）→ 失败/降级走慢路径全量。
        慢路径结果 = 现有全量行为 → 任何增量 bug 最多损失性能，不会污染数据。
        """
        cd = self.get_fresh(market, code, frequency, config_hash, klines)
        if cd is not None:
            return cd
        with self.lock(market, code, frequency, config_hash):
            # double-check：等锁期间其它线程可能已完成计算
            cd = self.get_fresh(market, code, frequency, config_hash, klines)
            if cd is not None:
                return cd
            # D4：已降级的条目直接走全量（待人工恢复）
            if not self._health_degraded(market, code, frequency, config_hash):
                cd = self._try_incremental(
                    market, code, frequency, cl_config, klines, config_hash
                )
                if cd is not None:
                    return cd
            return self.full_calc_and_save(
                market, code, frequency, cl_config, klines, config_hash
            )

    # ------------------------------------------------------------------ #
    # 写入
    # ------------------------------------------------------------------ #

    def save(
        self,
        market: str,
        code: str,
        frequency: str,
        config_hash: str,
        cd: ICL,
        klines: pd.DataFrame,
        calc_mode: str = "full",
    ):
        """计算结果 UPSERT（短事务，计算已在事务外完成）"""
        if len(klines) == 0:
            return
        last_row = klines.iloc[-1]
        struct_summary = json.dumps(
            {
                "klines": len(cd.get_klines()),
                "bis": len(cd.get_bis()),
                "xds": len(cd.get_xds()),
                "bi_zss": len(cd.get_bi_zss()),
                "xd_zss": len(cd.get_xd_zss()),
                # 买卖点挂在 BI/XD 线对象上
                "bi_mmds": sum(len(_b.line_mmds()) for _b in cd.get_bis()),
                "xd_mmds": sum(len(_x.line_mmds()) for _x in cd.get_xds()),
            }
        )
        state = pickle.dumps(cd, protocol=pickle.HIGHEST_PROTOCOL)
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO calc_results (market, code, frequency, config_hash, "
                    "engine_version, state, last_kline_dt, last_kline_fp, prefix_digest, "
                    "confirm_boundary, calc_mode, struct_summary, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT (market, code, frequency, config_hash, engine_version) "
                    "DO UPDATE SET state=excluded.state, last_kline_dt=excluded.last_kline_dt, "
                    "last_kline_fp=excluded.last_kline_fp, prefix_digest=excluded.prefix_digest, "
                    "confirm_boundary=excluded.confirm_boundary, calc_mode=excluded.calc_mode, "
                    "struct_summary=excluded.struct_summary, updated_at=excluded.updated_at",
                    (
                        market,
                        code,
                        frequency,
                        config_hash,
                        engine_version(),
                        state,
                        str(last_row["date"]),
                        kline_fingerprint(last_row),
                        None,  # prefix_digest：Phase 2 启用
                        None,  # confirm_boundary：Phase 2 启用
                        calc_mode,
                        struct_summary,
                        _now_str(),
                    ),
                )
        except Exception as e:  # noqa: BLE001
            # 写失败仅退化为缓存 miss，不影响返回结果
            print(f"CalcStore 写入缓存异常 {market} {code} {frequency} - {e}")

    def _delete_result(self, market: str, code: str, frequency: str, config_hash: str):
        try:
            with self._conn() as conn:
                conn.execute(
                    "DELETE FROM calc_results WHERE market=? AND code=? AND frequency=? "
                    "AND config_hash=?",
                    (market, code, frequency, config_hash),
                )
        except Exception:  # noqa: BLE001, S110
            pass

    # ------------------------------------------------------------------ #
    # watchlist 管理（17:01 锚点任务的计算范围）
    # ------------------------------------------------------------------ #

    def watchlist_add(
        self,
        market: str,
        code: str,
        frequencys: list[str],
        cl_config: dict | None = None,
        memo: str = "",
    ) -> bool:
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO watchlist (market, code, frequencys, cl_config, enabled, memo) "
                    "VALUES (?,?,?,?,1,?) "
                    "ON CONFLICT (market, code) DO UPDATE SET "
                    "frequencys=excluded.frequencys, cl_config=excluded.cl_config, "
                    "enabled=1, memo=excluded.memo",
                    (
                        market,
                        code,
                        json.dumps(frequencys),
                        json.dumps(cl_config or {}),
                        memo,
                    ),
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    def watchlist_del(self, market: str, code: str) -> bool:
        try:
            with self._conn() as conn:
                conn.execute(
                    "DELETE FROM watchlist WHERE market=? AND code=?", (market, code)
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    def watchlist_list(self) -> list[dict]:
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT market, code, frequencys, cl_config, enabled, memo "
                    "FROM watchlist ORDER BY market, code"
                ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        return [
            {
                "market": r[0],
                "code": r[1],
                "frequencys": json.loads(r[2]),
                "cl_config": json.loads(r[3]),
                "enabled": r[4],
                "memo": r[5],
            }
            for r in rows
        ]

    def watchlist_enabled(self) -> list[dict]:
        return [w for w in self.watchlist_list() if w["enabled"] == 1]

    def watchlist_set_enabled(self, market: str, code: str, enabled: bool) -> bool:
        try:
            with self._conn() as conn:
                conn.execute(
                    "UPDATE watchlist SET enabled=? WHERE market=? AND code=?",
                    (1 if enabled else 0, market, code),
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ #
    # meta 配置（如盘中轮询预热开关 poll_warmup）
    # ------------------------------------------------------------------ #

    def get_meta(self, key: str, default: str = "") -> str:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key=?", (key,)
                ).fetchone()
            return row[0] if row else default
        except Exception:  # noqa: BLE001
            return default

    def set_meta(self, key: str, value: str) -> bool:
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?,?) "
                    "ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ #
    # 管理页查询（Phase 3：缓存状态 / audit 查询 / 手动失效）
    # ------------------------------------------------------------------ #

    def invalidate_result(
        self, market: str, code: str, frequency: str, config_hash: str
    ) -> bool:
        """手动失效单条缓存（下次查询自动全量重建）"""
        self._delete_result(market, code, frequency, config_hash)
        self.audit(
            market, code, frequency, config_hash,
            "manual", "PASS", None, "invalidate",
        )
        return True

    def cache_entries(
        self, code: str = "", limit: int = 500
    ) -> list[dict]:
        """缓存条目状态列表（含增量健康度）"""
        try:
            with self._conn() as conn:
                sql = (
                    "SELECT r.market, r.code, r.frequency, r.config_hash, r.calc_mode, "
                    "r.engine_version, r.updated_at, r.struct_summary, "
                    "IFNULL(h.consecutive_fail, 0), IFNULL(h.degraded, 0) "
                    "FROM calc_results r "
                    "LEFT JOIN incr_health h ON r.market=h.market AND r.code=h.code "
                    "AND r.frequency=h.frequency AND r.config_hash=h.config_hash "
                )
                args: list = []
                if code:
                    sql += "WHERE r.code LIKE ? "
                    args.append(f"%{code}%")
                sql += "ORDER BY r.updated_at DESC LIMIT ?"
                args.append(limit)
                rows = conn.execute(sql, args).fetchall()
        except Exception:  # noqa: BLE001
            return []
        return [
            {
                "market": r[0],
                "code": r[1],
                "frequency": r[2],
                "config_hash": r[3],
                "calc_mode": r[4],
                "engine_version": r[5],
                "created_at": r[6],
                "struct_summary": r[7],
                "consecutive_fail": r[8],
                "degraded": r[9],
            }
            for r in rows
        ]

    def audit_query(
        self,
        code: str = "",
        check_type: str = "",
        limit: int = 500,
    ) -> list[dict]:
        """audit_log 查询（管理页排查用）"""
        try:
            with self._conn() as conn:
                sql = (
                    "SELECT id, market, code, frequency, config_hash, check_type, "
                    "result, detail, action, created_at FROM audit_log "
                    "WHERE 1=1 "
                )
                conds, args = [], []
                if code:
                    conds.append("code LIKE ?")
                    args.append(f"%{code}%")
                if check_type:
                    conds.append("check_type = ?")
                    args.append(check_type)
                if conds:
                    sql += "AND " + " AND ".join(conds) + " "
                sql += "ORDER BY id DESC LIMIT ?"
                args.append(limit)
                rows = conn.execute(sql, args).fetchall()
        except Exception:  # noqa: BLE001
            return []
        return [
            {
                "id": r[0],
                "market": r[1],
                "code": r[2],
                "frequency": r[3],
                "config_hash": r[4],
                "check_type": r[5],
                "result": r[6],
                "detail": r[7],
                "action": r[8],
                "created_at": r[9],
            }
            for r in rows
        ]


_store: CalcStore | None = None
_store_guard = threading.Lock()


def get_calc_store() -> CalcStore | None:
    """单例获取；非开源引擎返回 None（调用方走原有 pkl 路径）"""
    global _store
    if not calc_store_available():
        return None
    if _store is None:
        with _store_guard:
            if _store is None:
                try:
                    _store = CalcStore()
                except Exception as e:  # noqa: BLE001
                    print(f"CalcStore 初始化失败，回退 pkl 缓存路径 - {e}")
                    return None
    return _store
