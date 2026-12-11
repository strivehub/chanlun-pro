"""
AI 调用任务化管理（AI 改造 C 项，弥补差距：同步阻塞 WSGI 线程）

- 原问题：/ai/predict、/ai/analyse 在 Flask 请求线程内同步调用大模型
  （openai 默认 600s 超时），10 线程的 WSGI 池会被少量 AI 请求饿死。
- 方案：AITaskManager 用 ThreadPoolExecutor(2) 承载 AI 调用，路由只负责
  提交任务返回 task_id，前端轮询 GET /ai/task/<id> 获取结果。
- 任务表为内存 dict（含锁），完成后保留 TTL 清理时间窗，超时自动回收。
"""

import threading
import time
import uuid

from concurrent.futures import ThreadPoolExecutor


# 任务完成后的保留时长（秒），过期由下次提交/查询触发清理
TASK_TTL_SECONDS = 600
# AI 专用线程池大小：并发限制，防止刷接口拖垮服务
MAX_AI_WORKERS = 2


class AITaskManager:
    """AI 任务管理器：提交-轮询模式的轻量任务表"""

    def __init__(self, max_workers: int = MAX_AI_WORKERS, ttl: int = TASK_TTL_SECONDS):
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ai-task"
        )
        self._tasks: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._ttl = ttl

    def _cleanup_locked(self):
        """清理过期任务（须持锁调用）"""
        now = time.time()
        expired = [
            tid
            for tid, t in self._tasks.items()
            if t["done"] and now - t["finished_at"] > self._ttl
        ]
        for tid in expired:
            del self._tasks[tid]

    def submit(self, func, *args, user_id=None) -> str:
        """
        提交任务，立即返回 task_id。
        func 抛出的任何异常都会被封装为 {"ok": False, "msg": ...} 结果。
        user_id：任务归属，查询时校验，防止跨用户凭 task_id 读取他人 AI 结果。
        """
        task_id = uuid.uuid4().hex
        with self._lock:
            self._cleanup_locked()
            self._tasks[task_id] = {
                "done": False,
                "result": None,
                "created_at": time.time(),
                "finished_at": None,
                "user_id": user_id,
            }

        def _run():
            try:
                result = func(*args)
            except Exception as e:  # noqa: BLE001
                result = {"ok": False, "msg": f"AI 任务执行异常：{e}"}
            with self._lock:
                t = self._tasks.get(task_id)
                if t is None:  # 已被清理，丢弃结果
                    return
                t["done"] = True
                t["result"] = result
                t["finished_at"] = time.time()

        self._executor.submit(_run)
        return task_id

    def get(self, task_id: str, user_id=None) -> dict:
        """
        查询任务状态。
        返回 {"state": "running"} 或 {"state": "done", "result": ...}，
        任务不存在（已清理/非法 id）返回 {"state": "not_found"}。
        传 user_id 时校验归属，跨用户访问按不存在处理。
        """
        with self._lock:
            self._cleanup_locked()
            t = self._tasks.get(task_id)
            if t is None:
                return {"state": "not_found"}
            if (
                user_id is not None
                and t.get("user_id") is not None
                and t["user_id"] != user_id
            ):
                return {"state": "not_found"}
            if not t["done"]:
                return {"state": "running"}
            return {"state": "done", "result": t["result"]}


# 进程级单例：路由与测试共用
ai_task_manager = AITaskManager()
