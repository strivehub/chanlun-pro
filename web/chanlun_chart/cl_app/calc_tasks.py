"""
缠论计算缓存定时任务（CalcScheduler，设计方案 Phase 1 / Phase 3）

- 交易日 17:01 全量锚点：对 watchlist 中启用的 (market, code, frequencys) 逐条全量重算
  并覆盖 CalcStore 缓存。幂等性：无新K线（最后一根指纹未变且缓存为全量模式）时跳过，
  非交易日执行自动退化为 no-op。
- 盘中增量预热（Phase 3，默认关闭）：每 5 分钟扫描 watchlist 高频周期（5m/30m），
  有新K线时走增量路径预热缓存，让盘中查询尽量命中零计算路径。
  开关存于 CalcStore meta 表（key=poll_warmup，管理页可切换）。
- 启动预热（服务启动后执行一次）：对 watchlist + 自选股票按常用周期预热缓存，
  让用户打开页面即命中暖路径（免首次 3~4 分钟全量计算等待）。
  独立守护线程执行（分钟级任务，不能走 scheduler 的 TornadoExecutor 卡 ioloop）。
"""

import datetime
import hashlib
import threading
import time

from chanlun import fun, kline_cache
from chanlun.base import Market
from chanlun.calc_cache import get_calc_store
from chanlun.cl_interface import Config
from chanlun.cl_utils import query_cl_chart_config
from chanlun.exchange import get_exchange
from chanlun.file_db import fdb
from chanlun.tools.klines_tool import klines_to_heikin_ashi_klines
from chanlun.zixuan import ZX_GROUP_ALL, ZiXuan

# 盘中预热只处理高频周期（日线由 17:01 锚点覆盖）
POLL_WARMUP_FREQS = ("5m", "15m", "30m", "60m")

# 启动预热：预热的市场范围与自选股票的预热周期
STARTUP_WARMUP_MARKETS = ("a",)
STARTUP_WARMUP_FREQS = ("d", "30m")
# 服务就绪后延迟（秒）：避开启动期的资源竞争
STARTUP_WARMUP_DELAY_SECONDS = 30


def _config_hash(cl_config: dict) -> str:
    """与 file_db.get_web_cl_data 完全同口径的缓存键"""
    unique_md5_str = (
        f"{[f'{k}:{v}' for k, v in cl_config.items() if k in fdb.config_keys]}"
    )
    unique_md5_str += f"cl_update_date:{fdb.cl_update_date}"
    return hashlib.md5(unique_md5_str.encode("UTF-8")).hexdigest()


class CalcTasks:
    """缠论计算缓存定时任务：17:01 全量锚点 + 盘中增量预热"""

    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.log = fun.get_logger()
        self.calc_store = get_calc_store()
        if self.calc_store is None:
            return
        scheduler.add_job(
            self.daily_anchor_job,
            "cron",
            hour=17,
            minute=1,
            id="clcalc_daily_anchor",
            name="缠论计算:交易日17:01全量锚点",
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            self.poll_warmup_job,
            "cron",
            minute="*/5",
            id="clcalc_poll_warmup",
            name="缠论计算:盘中增量预热(每5分钟)",
            max_instances=1,
            coalesce=True,
        )
        # 启动预热：独立守护线程（分钟级计算任务，不能走 TornadoExecutor 卡 ioloop）
        threading.Thread(
            target=self._startup_warmup_thread,
            daemon=True,
            name="clcalc-startup-warmup",
        ).start()

    def _startup_warmup_thread(self):
        """启动预热线程：延迟后对 watchlist + 自选股票做一次缓存预热"""
        time.sleep(STARTUP_WARMUP_DELAY_SECONDS)
        try:
            self.startup_warmup_job()
        except Exception as e:  # noqa: BLE001
            self.log.error(f"缠论计算启动预热异常：{e}")

    def startup_warmup_job(self):
        """
        启动预热：watchlist 启用条目（含各自 frequencys）+ 各市场自选股票
        （STARTUP_WARMUP_FREQS 周期）逐条预热。已新鲜的幂等跳过；过期走增量，
        缓存缺失则后台全量补齐，用户查询即可命中暖路径。
        """
        if self.calc_store is None:
            return
        # 汇总预热目标：market/code/freq 去重
        targets: dict[tuple, dict] = {}
        for w in self.calc_store.watchlist_enabled():
            for freq in w["frequencys"]:
                targets[(w["market"], w["code"], freq)] = {
                    "cl_config": w["cl_config"] or None,
                }
        for mk in STARTUP_WARMUP_MARKETS:
            try:
                # 多用户：预热所有用户各自的自选标的（按代码去重合入 targets）
                from chanlun.db import db as _db

                _uids = [0] + [_u.id for _u in _db.user_list()]
                for _uid in _uids:
                    zx = ZiXuan(mk, user_id=_uid)
                    # "全部"虚拟分组按代码去重聚合所有自选，一次取全
                    for s in zx.zx_stocks(ZX_GROUP_ALL):
                        for freq in STARTUP_WARMUP_FREQS:
                            targets.setdefault((mk, s["code"], freq), {"cl_config": None})
            except Exception as e:  # noqa: BLE001
                self.log.error(f"缠论计算启动预热获取自选失败 {mk}：{e}")
        if len(targets) == 0:
            self.log.info("缠论计算启动预热：无预热目标（watchlist/自选均为空），跳过")
            return
        s_time = time.time()
        ok_nums = skip_nums = fail_nums = 0
        self.log.info(f"缠论计算启动预热开始：共 {len(targets)} 个目标")
        for (market, code, freq), t in targets.items():
            try:
                cl_config = t["cl_config"] or query_cl_chart_config(market, code)
                config_hash = _config_hash(cl_config)
                klines = self._fetch_klines(market, code, freq, cl_config)
                if klines is None:
                    skip_nums += 1
                    continue
                if (
                    self.calc_store.get_fresh(market, code, freq, config_hash, klines)
                    is not None
                ):
                    skip_nums += 1  # 已新鲜 → 幂等跳过
                    continue
                # 增量优先（快路径），缓存缺失自动全量兜底（进程池执行）
                self.calc_store.update_and_get(
                    market, code, freq, cl_config, klines, config_hash
                )
                self.calc_store.audit(
                    market, code, freq, config_hash,
                    "startup_warmup", "PASS", None, "adopt_incr",
                )
                ok_nums += 1
            except Exception as e:  # noqa: BLE001
                fail_nums += 1
                self.log.error(f"缠论计算启动预热失败 {market} {code} {freq}：{e}")
        msg = (
            f"缠论计算启动预热完成：预热 {ok_nums}，跳过 {skip_nums}，"
            f"失败 {fail_nums}，耗时 {time.time() - s_time:.1f}s"
        )
        if fail_nums > 0:
            self.log.error(msg)
        else:
            self.log.info(msg)

    def _fetch_klines(self, market: str, code: str, frequency: str, cl_config: dict):
        """拉取K线并做与查询路径同口径的转换，空数据返回 None"""
        ex = get_exchange(Market(market))
        klines = kline_cache.klines(market, ex, code, frequency)
        if klines is None or len(klines) == 0:
            return None
        if cl_config.get("kline_type") == Config.KLINE_TYPE_HEIKIN_ASHI.value:
            klines = klines_to_heikin_ashi_klines(klines)
        if cl_config.get("kline_type") == Config.KLINE_TYPE_HEIKIN_ASHI_3.value:
            klines = klines_to_heikin_ashi_klines(klines, 3)
        return klines

    def _calc_one(
        self,
        market: str,
        code: str,
        frequency: str,
        cl_config: dict,
        force_full: bool = False,
        audit_type: str = "daily_anchor",
    ) -> str:
        """
        单条 (code, freq) 锚点计算，返回 skip / ok / fail
        幂等：缓存新鲜（最后一根指纹一致）且为全量模式 → skip；
        force_full=True（管理页手动全量）跳过新鲜度检查无条件全量重算
        """
        klines = self._fetch_klines(market, code, frequency, cl_config)
        if klines is None:
            return "skip"

        config_hash = _config_hash(cl_config)
        if not force_full:
            cd = self.calc_store.get_fresh(
                market, code, frequency, config_hash, klines
            )
            if cd is not None:
                # 无新K线（非交易日 / 数据未更新 / 已计算过）→ 幂等跳过
                return "skip"
        self.calc_store.full_calc_and_save(
            market, code, frequency, cl_config, klines, config_hash
        )
        self.calc_store.audit(
            market, code, frequency, config_hash,
            audit_type, "PASS", None, "adopt_full",
        )
        return "ok"

    @staticmethod
    def _in_trading_hours(now: datetime.datetime) -> bool:
        """粗粒度盘中时段判断（周一至周五 9:15-11:45 / 13:00-15:15）"""
        if now.weekday() >= 5:
            return False
        t = now.time()
        return (
            datetime.time(9, 15) <= t <= datetime.time(11, 45)
            or datetime.time(13, 0) <= t <= datetime.time(15, 15)
        )

    def poll_warmup_job(self):
        """
        盘中增量预热：每 5 分钟扫描 watchlist 高频周期，有新K线走增量路径
        （D1/D2/D4 防线齐全，慢路径自动兜底全量）。默认关闭，管理页可开启。
        """
        if self.calc_store is None:
            return
        if self.calc_store.get_meta("poll_warmup", "0") != "1":
            return  # 默认关闭：no-op
        if not self._in_trading_hours(datetime.datetime.now()):
            return
        watchlist = self.calc_store.watchlist_enabled()
        if len(watchlist) == 0:
            return
        s_time = time.time()
        ok_nums = skip_nums = fail_nums = 0
        for w in watchlist:
            market, code = w["market"], w["code"]
            cl_config = w["cl_config"] or query_cl_chart_config(market, code)
            for freq in w["frequencys"]:
                if freq not in POLL_WARMUP_FREQS:
                    continue
                config_hash = _config_hash(cl_config)
                try:
                    klines = self._fetch_klines(market, code, freq, cl_config)
                    if klines is None:
                        skip_nums += 1
                        continue
                    if (
                        self.calc_store.get_fresh(
                            market, code, freq, config_hash, klines
                        )
                        is not None
                    ):
                        skip_nums += 1  # 无新K线 → 幂等跳过
                        continue
                    # 增量预热（快路径增量；守卫失败/降级自动走全量兜底）
                    self.calc_store.update_and_get(
                        market, code, freq, cl_config, klines, config_hash
                    )
                    self.calc_store.audit(
                        market, code, freq, config_hash,
                        "poll_warmup", "PASS", None, "adopt_incr",
                    )
                    ok_nums += 1
                except Exception as e:  # noqa: BLE001
                    fail_nums += 1
                    self.log.error(f"缠论计算盘中预热失败 {market} {code} {freq}：{e}")
                    self.calc_store.audit(
                        market, code, freq, config_hash,
                        "poll_warmup", "FAIL", str(e), "keep_old_cache",
                    )
        msg = (
            f"缠论计算盘中预热完成：预热 {ok_nums}，跳过 {skip_nums}，"
            f"失败 {fail_nums}，耗时 {time.time() - s_time:.1f}s"
        )
        if fail_nums > 0:
            self.log.error(msg)
        else:
            self.log.info(msg)
        job_id = "clcalc_poll_warmup"
        if job_id in self.scheduler.my_task_list:
            self.scheduler.my_task_list[job_id]["update_dt"] = fun.datetime_to_str(
                datetime.datetime.now()
            )
            self.scheduler.my_task_list[job_id]["state"] = msg

    def daily_anchor_job(self):
        """17:01 锚点任务：逐票串行全量重算，失败重试一次"""
        if self.calc_store is None:
            return
        watchlist = self.calc_store.watchlist_enabled()
        if len(watchlist) == 0:
            self.log.info("缠论计算锚点任务：watchlist 为空，跳过")
            return
        s_time = time.time()
        ok_nums = skip_nums = fail_nums = 0
        fail_infos = []
        for w in watchlist:
            market, code = w["market"], w["code"]
            # watchlist 未单独配置缠论参数时，使用标的当前的图表配置
            cl_config = w["cl_config"] or query_cl_chart_config(market, code)
            for freq in w["frequencys"]:
                try:
                    res = self._calc_one(market, code, freq, cl_config)
                except Exception as e:  # noqa: BLE001
                    # 失败重试一次
                    try:
                        res = self._calc_one(market, code, freq, cl_config)
                    except Exception as e2:  # noqa: BLE001
                        self.log.error(
                            f"缠论计算锚点失败 {market} {code} {freq}：{e2}"
                        )
                        self.calc_store.audit(
                            market, code, freq, _config_hash(cl_config),
                            "daily_anchor", "FAIL", str(e2), "keep_old_cache",
                        )
                        res = "fail"
                if res == "ok":
                    ok_nums += 1
                elif res == "skip":
                    skip_nums += 1
                else:
                    fail_nums += 1
                    fail_infos.append(f"{market}:{code}:{freq}")
        msg = (
            f"缠论计算锚点任务完成：全量 {ok_nums}，跳过 {skip_nums}，"
            f"失败 {fail_nums}"
            + (f"（{','.join(fail_infos)}）" if fail_infos else "")
            + f"，耗时 {time.time() - s_time:.1f}s"
        )
        if fail_nums > 0:
            self.log.error(msg)
        else:
            self.log.info(msg)
        # 更新任务面板状态（与 xuangu/backtest tasks 同模式）
        job_id = "clcalc_daily_anchor"
        if job_id in self.scheduler.my_task_list:
            self.scheduler.my_task_list[job_id]["update_dt"] = fun.datetime_to_str(
                datetime.datetime.now()
            )
            self.scheduler.my_task_list[job_id]["state"] = msg
