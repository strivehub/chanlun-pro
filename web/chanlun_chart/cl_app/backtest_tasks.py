"""
可视化回测面板：回测任务父进程管理器

职责（见《可视化回测面板设计方案.md》）：
1. add_task：校验策略/市场 -> 写 DB（待运行）-> APScheduler date job 立即调度；
2. _run_job：在调度线程中 spawn 子进程执行 chanlun.backtesting.task_runner.run_backtest_task
   并 join 等待（对齐 xuangu 长任务占用 executor 线程的模式）；
   并发限流 MAX_RUNNING_TASKS=2（线程锁保护检查与启动的原子性）；
3. cancel_task：DB 置「已取消」+ 子进程 terminate 双保险
   （子进程进度回调中也会轮询到取消状态并优雅退出）；
4. rerun_task / del_task：复制配置重跑 / 删除任务与 pkl 文件；
5. 重启自愈：__init__ 将上次服务退出时遗留的 待运行/运行中 任务标记为「已中断」。
"""

import datetime
import json
import multiprocessing
import threading
import time
import traceback
import uuid
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler

from chanlun import fun
from chanlun.backtesting.strategy_registry import (
    check_strategy_freqs,
    check_strategy_usable,
)
from chanlun.backtesting.task_runner import (
    TASK_STATE_CANCEL,
    TASK_STATE_FAIL,
    TASK_STATE_INTERRUPT,
    TASK_STATE_RUNNING,
    TASK_STATE_WAITING,
    backtest_pkl_file,
    run_backtest_task,
)
from chanlun.db import TableByBacktestTask, db

log = fun.get_logger()


class BacktestTasks(object):
    # 最大同时运行的回测任务数（每个任务一个 spawn 子进程）
    MAX_RUNNING_TASKS = 2
    # 并发限流等待间隔（秒）
    _WAIT_INTERVAL = 5

    def __init__(self, scheduler: BackgroundScheduler):
        self.scheduler = scheduler
        # task_id -> multiprocessing.Process
        self._processes: dict[str, multiprocessing.Process] = {}
        # 保护 并发计数检查 与 子进程启动 的原子性
        self._lock = threading.Lock()
        # 服务重启自愈：上次遗留的运行中/待运行任务标记为已中断
        self._restart_recovery()

    def _restart_recovery(self):
        try:
            with db.Session() as session:
                tasks = (
                    session.query(TableByBacktestTask)
                    .filter(
                        TableByBacktestTask.state.in_(
                            [TASK_STATE_WAITING, TASK_STATE_RUNNING]
                        )
                    )
                    .all()
                )
                for _t in tasks:
                    _t.state = TASK_STATE_INTERRUPT
                    _t.progress_msg = "服务重启导致任务中断，可重新运行"
                    _t.finish_dt = datetime.datetime.now()
                session.commit()
        except Exception as e:  # noqa: BLE001
            log.error(f"回测任务重启自愈异常：{e}")

    def _running_count(self):
        """当前存活的任务子进程数量（顺带清理已退出的进程记录）"""
        for _tid in list(self._processes.keys()):
            if not self._processes[_tid].is_alive():
                self._processes.pop(_tid, None)
        return len(self._processes)

    def _run_job(self, task_id: str):
        """
        APScheduler job 执行体：等待并发空位 -> spawn 子进程 -> join 等待结束
        """
        try:
            with db.Session() as session:
                task = (
                    session.query(TableByBacktestTask)
                    .filter(TableByBacktestTask.id == task_id)
                    .first()
                )
                _state = task.state if task is not None else None
            if _state == TASK_STATE_CANCEL:
                # 任务在排队期间已被取消
                return True

            # 并发限流：等待运行中的任务少于上限
            while True:
                with self._lock:
                    if self._running_count() < self.MAX_RUNNING_TASKS:
                        break
                time.sleep(self._WAIT_INTERVAL)

            with self._lock:
                p = multiprocessing.get_context("spawn").Process(
                    target=run_backtest_task,
                    args=(task_id,),
                    name=f"backtest_task_{task_id}",
                )
                p.start()
                self._processes[task_id] = p

            p.join()

            with self._lock:
                self._processes.pop(task_id, None)

            # 兜底自愈：子进程硬崩溃（如 spawn 导入失败）未能自己写状态时，
            # 由父进程将遗留的 待运行/运行中 状态标记为失败
            with db.Session() as session:
                task = (
                    session.query(TableByBacktestTask)
                    .filter(TableByBacktestTask.id == task_id)
                    .first()
                )
                if task is not None and task.state in (
                    TASK_STATE_WAITING,
                    TASK_STATE_RUNNING,
                ):
                    task.state = TASK_STATE_FAIL
                    task.err_msg = "子进程异常退出，未产生回测结果"
                    task.finish_dt = datetime.datetime.now()
                    session.commit()
            return True
        except Exception as e:  # noqa: BLE001
            log.error(f"回测任务 {task_id} 调度执行异常：{e}")
            log.error(traceback.format_exc())
            return False

    @staticmethod
    def _query_task(session, task_id: str, user_id: int = None):
        """按任务 id 查询；传 user_id 时仅匹配本人任务（None 不过滤，供内部调度用）"""
        _q = session.query(TableByBacktestTask).filter(
            TableByBacktestTask.id == task_id
        )
        if user_id is not None:
            _q = _q.filter(TableByBacktestTask.user_id == user_id)
        return _q.first()

    def add_task(
        self,
        task_name: str,
        strategy_id: str,
        mode: str,
        market: str,
        base_code: str,
        codes: list,
        frequencys: list,
        start_datetime: str,
        end_datetime: str,
        init_balance: float,
        fee_rate: float,
        max_pos: int,
        buy_delay_mode: str,
        cl_config: dict,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
        max_hold_days: int | None = None,
        user_id: int = 0,
    ) -> tuple[bool, str, str]:
        """
        新建回测任务：校验 -> 写 DB（待运行）-> 立即调度执行
        返回：(是否成功, 提示信息, 任务id)
        user_id：任务归属用户（ISO-R3，个人私有）
        """
        if mode not in ("trade", "signal"):
            return False, "回测模式必须是 trade 或 signal", ""
        ok, msg = check_strategy_usable(strategy_id, market)
        if not ok:
            return False, msg, ""
        if not codes:
            return False, "回测代码不能为空", ""
        if not frequencys:
            return False, "回测周期不能为空", ""
        ok, msg = check_strategy_freqs(strategy_id, frequencys)
        if not ok:
            return False, msg, ""

        task_id = uuid.uuid4().hex
        try:
            with db.Session() as session:
                session.add(
                    TableByBacktestTask(
                        id=task_id,
                        task_name=task_name or f"{strategy_id} 回测",
                        strategy_id=strategy_id,
                        mode=mode,
                        market=market,
                        base_code=base_code,
                        codes=json.dumps(codes, ensure_ascii=False),
                        frequencys=json.dumps(frequencys, ensure_ascii=False),
                        start_datetime=start_datetime,
                        end_datetime=end_datetime,
                        init_balance=init_balance,
                        fee_rate=fee_rate,
                        max_pos=max_pos,
                        buy_delay_mode=buy_delay_mode,
                        stop_loss_pct=stop_loss_pct,
                        take_profit_pct=take_profit_pct,
                        max_hold_days=max_hold_days,
                        cl_config=json.dumps(cl_config, ensure_ascii=False),
                        user_id=user_id,
                        state=TASK_STATE_WAITING,
                        progress=0,
                        progress_msg="排队等待执行",
                        pkl_file=str(backtest_pkl_file(task_id)),
                        create_dt=datetime.datetime.now(),
                    )
                )
                session.commit()

            self.scheduler.add_job(
                func=self._run_job,
                args=(task_id,),
                trigger="date",
                next_run_time=datetime.datetime.now(),
                id=f"backtest_task_{task_id}",
                name=f"回测任务:{task_name or strategy_id}",
            )
            return True, "任务已创建", task_id
        except Exception as e:  # noqa: BLE001
            log.error(f"创建回测任务异常：{e}")
            log.error(traceback.format_exc())
            return False, f"创建回测任务异常：{e}", ""

    def cancel_task(self, task_id: str, user_id: int = None) -> tuple[bool, str]:
        """
        取消任务：DB 置「已取消」（待运行/运行中）+ terminate 存活的子进程
        传 user_id 时仅允许操作本人任务（ISO-R3，非本人按"任务不存在"处理）
        """
        with db.Session() as session:
            task = self._query_task(session, task_id, user_id)
            if task is None:
                return False, "任务不存在"
            if task.state not in (TASK_STATE_WAITING, TASK_STATE_RUNNING):
                return False, f"任务状态为【{task.state}】，无需取消"
            task.state = TASK_STATE_CANCEL
            task.progress_msg = "任务已取消"
            task.finish_dt = datetime.datetime.now()
            session.commit()

        with self._lock:
            p = self._processes.get(task_id)
            if p is not None and p.is_alive():
                p.terminate()
        return True, "任务已取消"

    def rerun_task(self, task_id: str, user_id: int = None) -> tuple[bool, str, str]:
        """
        重新运行：复制原任务配置新建任务（保留原任务记录）
        传 user_id 时仅允许重跑本人任务，且新任务归属同一用户（ISO-R3）
        """
        with db.Session() as session:
            task = self._query_task(session, task_id, user_id)
            if task is None:
                return False, "任务不存在", ""
            _params = {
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
                "user_id": task.user_id,
            }
        return self.add_task(**_params)

    def del_task(self, task_id: str, user_id: int = None) -> tuple[bool, str]:
        """
        删除任务记录与其 pkl 结果文件（运行中/排队中的任务需先取消）
        传 user_id 时仅允许删除本人任务（ISO-R3）
        """
        with db.Session() as session:
            task = self._query_task(session, task_id, user_id)
            if task is None:
                return False, "任务不存在"
            if task.state in (TASK_STATE_WAITING, TASK_STATE_RUNNING):
                return False, "任务正在执行，请先取消再删除"
            _pkl_file = task.pkl_file
            session.delete(task)
            session.commit()

        if _pkl_file:
            try:
                Path(_pkl_file).unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001
                log.error(f"删除回测结果文件异常：{e}")
        return True, "任务已删除"
