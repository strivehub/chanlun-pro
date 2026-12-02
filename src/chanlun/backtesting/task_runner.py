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


class TaskCancelled(Exception):
    """回测循环中检测到任务被取消"""


def backtest_pkl_file(task_id: str):
    """任务结果 pkl 文件路径"""
    pkl_dir = get_data_path() / "backtest"
    if pkl_dir.is_dir() is False:
        pkl_dir.mkdir(parents=True)
    return pkl_dir / f"task_{task_id}.pkl"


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
        _progress = (
            round(state["count"] / state["total"] * 100, 2)
            if state["total"] > 0
            else 0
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
        strategy_cls = STRATEGY_REGISTRY[_config["strategy_id"]]["cls"]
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

        _update_task(
            task_id,
            state=TASK_STATE_SUCCESS,
            progress=100,
            progress_msg="回测完成",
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
