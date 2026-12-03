"""
回测任务子进程执行器：可视化回测面板的任务真正执行体

设计要点（见《可视化回测面板设计方案.md》ADR）：
1. 本模块必须放在 chanlun 包内：spawn 子进程会重新 import 目标函数所在模块，
   cl_app 依赖 app.py 的 sys.path hack，子进程入口放 chanlun 包内才保证可导入；
2. 引擎零侵入：通过 BackTest.run(loop_callback_fun) 的每根K线回调上报进度，
   并在回调中轮询 DB 检测取消请求（run 的回调异常未被捕获，直接中断循环）；
3. DB 只存配置与摘要指标，完整结果通过 BackTest.save() 落 pkl 文件。
"""

import datetime
import json
import time
import traceback

from chanlun import fun
from chanlun.backtesting.backtest import BackTest
from chanlun.backtesting.strategy_registry import STRATEGY_REGISTRY
from chanlun.config import get_data_path

# 任务状态常量（与 db.TableByBacktestTask.state 对应）
TASK_STATE_WAITING = "待运行"
TASK_STATE_RUNNING = "运行中"
TASK_STATE_SUCCESS = "已完成"
TASK_STATE_FAIL = "失败"
TASK_STATE_CANCEL = "已取消"
TASK_STATE_INTERRUPT = "已中断"

# 进度上报间隔（秒）
_PROGRESS_INTERVAL = 2

# 数据同步阶段占整个任务进度的百分比（回测循环映射到剩余区间）
_DATA_PHASE_PERCENT = 10.0


class TaskCancelled(Exception):
    """回测循环中检测到任务被取消"""


def backtest_pkl_file(task_id: str):
    """任务结果 pkl 文件路径"""
    pkl_dir = get_data_path() / "backtest"
    if pkl_dir.is_dir() is False:
        pkl_dir.mkdir(parents=True)
    return pkl_dir / f"task_{task_id}.pkl"


def _backtest_log_file(day: datetime.date):
    """回测引擎日志文件路径（按天新建、按月归档：logs/YYYY-MM/my_backtest.YYYY-MM-DD.log）"""
    _d = day.strftime("%Y-%m")
    return (
        fun.get_log_path()
        / _d
        / f"my_backtest.{day.strftime('%Y-%m-%d')}.log"
    )


def _update_task(task_id: str, **kwargs):
    """更新任务表字段"""
    from chanlun.db import db
    from chanlun.db import TableByBacktestTask

    with db.Session() as session:
        task = (
            session.query(TableByBacktestTask)
            .filter(TableByBacktestTask.id == task_id)
            .first()
        )
        if task is None:
            return
        for _k, _v in kwargs.items():
            setattr(task, _k, _v)
        session.commit()


def _make_progress_cb(task_id: str):
    """
    构造回测循环进度回调：

    - 计数器 / 总循环数 = 执行百分比（总循环数来自
      bt.datas.loop_datetime_list[bt.next_frequency]，run 开始后即可用）；
    - 每 _PROGRESS_INTERVAL 秒写库一次（节流）；
    - 每次写库时轮询任务状态，若已被父进程置为「已取消」则抛 TaskCancelled，
      异常沿 run() 的回调调用点直接传播，中断回测循环。
    """
    state = {"count": 0, "total": 0, "last_ts": 0.0}

    def _cb(bt: BackTest):
        state["count"] += 1
        _now = time.time()
        if _now - state["last_ts"] < _PROGRESS_INTERVAL:
            return
        state["last_ts"] = _now

        from chanlun.db import db
        from chanlun.db import TableByBacktestTask

        with db.Session() as session:
            task = (
                session.query(TableByBacktestTask)
                .filter(TableByBacktestTask.id == task_id)
                .first()
            )
            _state = task.state if task is not None else None
        if _state == TASK_STATE_CANCEL:
            raise TaskCancelled(task_id)

        if state["total"] == 0:
            _loop_dts = bt.datas.loop_datetime_list.get(bt.next_frequency)
            if _loop_dts:
                state["total"] = len(_loop_dts)
        # 回测循环映射到总进度的后段（前段为数据同步阶段）
        _loop_percent = (
            state["count"] / state["total"] * 100 if state["total"] > 0 else 0
        )
        _progress = round(
            _DATA_PHASE_PERCENT
            + _loop_percent * (100 - _DATA_PHASE_PERCENT) / 100,
            2,
        )
        _update_task(task_id, progress=_progress)

    return _cb


def _task_summary(bt: BackTest) -> dict:
    """
    从回测结果提取摘要指标写库（trade 模式取真实指标，signal 模式为引擎默认 0）；
    胜率 / 平仓笔数从 trader.results（按买卖点分类的胜负统计）汇总，两种模式通用。
    """
    summary = {}
    try:
        res = bt.result(is_print=False)
        for _k in [
            "total_return",
            "annual_return",
            "max_ddpercent",
            "sharpe_ratio",
            "total_fee",
        ]:
            _v = res.get(_k)
            summary[_k] = float(_v) if _v is not None else None
    except Exception as e:  # noqa: BLE001
        # 摘要提取失败不影响任务完成状态（pkl 中仍有完整结果）
        bt.log.error(f"提取回测摘要指标异常：{e}")
        bt.log.error(traceback.format_exc())

    try:
        win_num = sum(_r["win_num"] for _r in bt.trader.results.values())
        loss_num = sum(_r["loss_num"] for _r in bt.trader.results.values())
        summary["trade_num"] = win_num + loss_num
        summary["win_rate"] = (
            round(win_num / (win_num + loss_num) * 100, 2)
            if (win_num + loss_num) > 0
            else None
        )
    except Exception as e:  # noqa: BLE001
        bt.log.error(f"汇总买卖点胜负统计异常：{e}")
        bt.log.error(traceback.format_exc())
    return summary


def _sync_kline_data(task_id: str, config: dict) -> list[str]:
    """
    回测执行前的数据准备阶段：检测本地K线缺口 -> 在线下载补齐 -> sqlite 入库。

    - 进度占任务总进度的前段（0 -> _DATA_PHASE_PERCENT）；
    - progress_msg 实时写库，页面「状态/进度」可看到当前正在下载哪个标的/周期；
    - 在线无数据（如区间超出在线源范围）不失败，标注后继续回测；
    - 下载异常重试后仍失败则抛出，任务置「失败」。
    :return: 警告信息列表（如"在线无数据"标注，写入任务完成时的 progress_msg）
    """
    from chanlun.kline_sync import (
        KlineSyncer,
        SYNC_EMPTY,
        SYNC_HIT,
        SYNC_UNREACHABLE,
        SYNC_UPDATED,
    )

    _tz_start = fun.str_to_datetime(config["start_datetime"])
    _tz_end = fun.str_to_datetime(config["end_datetime"])
    # 数据起点 = 上市日期：不做任何固定天数的区间前移，
    # 上市以来历史补齐由 kline_sync.sync 阶段1 负责（锚点+标记文件，每 code+freq 一次），
    # 这里只负责回测窗口本身的同步
    _codes = list(dict.fromkeys([config["base_code"]] + list(config["codes"])))
    _freqs = list(config["frequencys"])

    _jobs = [(_c, _f) for _c in _codes for _f in _freqs]
    _total = len(_jobs)
    _step_percent = _DATA_PHASE_PERCENT / _total if _total > 0 else 0
    _syncer = KlineSyncer(config["market"])
    _warnings: list[str] = []

    for _i, (_code, _freq) in enumerate(_jobs):
        _update_task(
            task_id,
            progress=round(_i * _step_percent, 2),
            progress_msg=f"检查K线数据（{_i + 1}/{_total}）：{_code} {_freq}",
        )
        try:
            _res, _num = _syncer.sync(
                _code,
                _freq,
                _tz_start,
                _tz_end,
                progress_cb=lambda _m, _i=_i: _update_task(
                    task_id,
                    progress=round(_i * _step_percent, 2),
                    progress_msg=f"数据准备（{_i + 1}/{_total}）：{_m}",
                ),
            )
        except Exception as e:  # noqa: BLE001
            raise Exception(
                f"下载K线数据失败：{_code} {_freq}，{e}"
            ) from e  # noqa: TRY002
        if _res == SYNC_EMPTY:
            _warnings.append(f"{_code} {_freq} 在线无该区间数据")
            _msg = f"在线无数据，跳过：{_code} {_freq}"
        elif _res == SYNC_UPDATED:
            _msg = f"已更新 {_num} 根：{_code} {_freq}"
        elif _res == SYNC_HIT:
            _msg = f"本地数据已完整：{_code} {_freq}"
        elif _res == SYNC_UNREACHABLE:
            _warnings.append(f"{_code} {_freq} 在线数据源不可达")
            _msg = f"网络不可达，跳过：{_code} {_freq}"
        else:
            _msg = f"暂不支持自动更新：{_code} {_freq}"
            _warnings.append(f"{_code} {_freq} 市场不支持自动更新")
        _update_task(
            task_id,
            progress=round((_i + 1) * _step_percent, 2),
            progress_msg=f"数据准备（{_i + 1}/{_total}）：{_msg}",
        )

    # 基准代码各周期本地数据校验：回测循环时间列表取自 base_code 各周期数据，
    # 任一周期本地无数据则循环空转（任务"完成"但0交易），提前失败给出明确指引
    ex_db = _syncer._local_ex()
    _base_missing = []
    for _f in _freqs:
        _bk = ex_db.klines(
            config["base_code"],
            _f,
            start_date=_tz_start.strftime("%Y-%m-%d"),
            end_date=_tz_end.strftime("%Y-%m-%d"),
        )
        if _bk is None or len(_bk) == 0:
            _base_missing.append(_f)
    if _base_missing:
        raise Exception(  # noqa: TRY002
            "基准代码 {} 在回测区间无 {} 数据（回测循环依赖基准代码的各周期数据，"
            "缺失将导致回测空转）。baostock 不提供指数分钟级K线，分钟级回测请将"
            "基准代码改为有分钟数据的标的（如标的本身），或去掉分钟周期".format(
                config["base_code"], "、".join(_base_missing)
            )
        )
    return _warnings


def run_backtest_task(task_id: str):
    """
    回测任务执行体（由 BacktestTasks 在 spawn 子进程中调用）

    流程：加载任务配置 -> 注册表实例化策略 -> BackTest 执行（带进度/取消回调）
    -> save() 落 pkl -> 摘要写库 -> 状态置「已完成」。
    """
    from chanlun.db import db
    from chanlun.db import TableByBacktestTask

    with db.Session() as session:
        task = (
            session.query(TableByBacktestTask)
            .filter(TableByBacktestTask.id == task_id)
            .first()
        )
        if task is None:
            raise Exception(f"回测任务不存在：{task_id}")  # noqa: TRY002
        if task.state == TASK_STATE_CANCEL:
            return True
        _config = {
            "task_name": task.task_name,
            "strategy_id": task.strategy_id,
            "mode": task.mode,
            "market": task.market,
            "base_code": task.base_code,
            "codes": json.loads(task.codes),
            "frequencys": json.loads(task.frequencys),
            "start_datetime": task.start_datetime,
            "end_datetime": task.end_datetime,
            "init_balance": task.init_balance,
            "fee_rate": task.fee_rate,
            "max_pos": task.max_pos,
            "buy_delay_mode": task.buy_delay_mode,
            "stop_loss_pct": task.stop_loss_pct,
            "take_profit_pct": task.take_profit_pct,
            "max_hold_days": task.max_hold_days,
            "cl_config": json.loads(task.cl_config),
        }
        _pkl_file = task.pkl_file

    if _config["strategy_id"] not in STRATEGY_REGISTRY:
        _update_task(
            task_id,
            state=TASK_STATE_FAIL,
            err_msg=f"策略不存在：{_config['strategy_id']}",
            finish_dt=datetime.datetime.now(),
        )
        return False

    _update_task(
        task_id,
        state=TASK_STATE_RUNNING,
        progress=0,
        progress_msg="开始执行回测",
        err_msg=None,
    )

    _st = time.time()
    try:
        # 数据准备阶段：检测缺口 -> 在线下载补齐 -> sqlite 入库（进度 0~10%）
        _sync_warnings = _sync_kline_data(task_id, _config)

        strategy_cls = STRATEGY_REGISTRY[_config["strategy_id"]]["cls"]
        # 记录回测日志位置：run() 期间引擎会吞掉策略异常仅记日志（backtest.py
        # 对每个 code 的执行包了 except），跑完后统计增量中的"异常"行数，
        # 有则告警，避免"策略bug被吞 -> 完成+全0指标"误导用户
        # 日志文件按天新建、按月归档（logs/YYYY-MM/my_backtest.YYYY-MM-DD.log）
        _log_start_day = datetime.date.today()
        _log_file = _backtest_log_file(_log_start_day)
        _log_pos = _log_file.stat().st_size if _log_file.is_file() else 0
        bt = BackTest(
            {
                "mode": _config["mode"],
                "market": _config["market"],
                "base_code": _config["base_code"],
                "codes": _config["codes"],
                "frequencys": _config["frequencys"],
                "start_datetime": _config["start_datetime"],
                "end_datetime": _config["end_datetime"],
                "init_balance": _config["init_balance"],
                "fee_rate": _config["fee_rate"],
                "max_pos": _config["max_pos"],
                "cl_config": _config["cl_config"],
                "strategy": strategy_cls(),
                "buy_delay_mode": _config["buy_delay_mode"] or "confirm_next",
                "stop_loss_pct": _config.get("stop_loss_pct"),
                "take_profit_pct": _config.get("take_profit_pct"),
                "max_hold_days": _config.get("max_hold_days"),
                "save_file": _pkl_file,
            }
        )
        bt.info()
        bt.run(loop_callback_fun=_make_progress_cb(task_id))

        summary = _task_summary(bt)

        # 完整结果落 pkl（save 内部会再次 strategy.clear()，无碍）
        bt.save()

        # 完成消息：数据同步阶段有警告（在线无数据等）时附注，便于区分"无数据"与"无信号"
        # 引擎吞掉的策略异常（backtest.py 循环内 except 只记日志）也统计告警
        # 任务跨天时日志切换到了新日期文件，需要把新旧两个文件都统计上
        _warns = list(_sync_warnings)
        _err_cnt = 0
        for _lf, _from_pos in [
            (_log_file, _log_pos),
            (
                _backtest_log_file(datetime.date.today()),
                0 if datetime.date.today() != _log_start_day else None,
            ),
        ]:
            if _from_pos is None or not _lf.is_file():
                continue
            with open(_lf, encoding="utf-8", errors="replace") as _f:
                _f.seek(_from_pos)
                _err_cnt += sum(
                    1
                    for _line in _f
                    if " 异常" in _line or "执行记录持仓信息" in _line
                )
        if _err_cnt > 0:
            _warns.append(f"策略执行捕获 {_err_cnt} 条异常，请检查日志")
        _finish_msg = "回测完成"
        if _warns:
            _finish_msg += "（注意：" + "；".join(_warns[:3]) + "）"

        _update_task(
            task_id,
            state=TASK_STATE_SUCCESS,
            progress=100,
            progress_msg=_finish_msg,
            elapsed=round(time.time() - _st, 2),
            finish_dt=datetime.datetime.now(),
            **summary,
        )
        return True

    except TaskCancelled:
        _update_task(
            task_id,
            state=TASK_STATE_CANCEL,
            progress_msg="任务已取消",
            elapsed=round(time.time() - _st, 2),
            finish_dt=datetime.datetime.now(),
        )
        return False

    except Exception as e:  # noqa: BLE001
        _err = f"{e}"
        try:
            from chanlun.db import db as _db

            with _db.Session() as session:
                _task = (
                    session.query(TableByBacktestTask)
                    .filter(TableByBacktestTask.id == task_id)
                    .first()
                )
                _task.state = TASK_STATE_FAIL
                _task.err_msg = f"{_err}\n{traceback.format_exc()[-2000:]}"
                _task.elapsed = round(time.time() - _st, 2)
                _task.finish_dt = datetime.datetime.now()
                session.commit()
        except Exception:  # noqa: BLE001
            pass
        raise
