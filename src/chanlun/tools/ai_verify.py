"""
AI 预测校准对账闭环（AI 改造 D 项，弥补差距：预测结果无消费者，模型好坏无从评估）

- 原问题：cl_ai_predictions 表只写不读（前端"显示AI预测"外），
  预测对错无人跟踪，提示词迭代无校准数据支撑。
- 方案：预测落库后，后台加载预测时间之后的真实K线做对账：
  - 向上分类：K线高点先触及任一目标价 → hit；低点先击穿 invalid_price → invalid
  - 向下分类：镜像判断（低点触及目标价 / 高点击穿 invalid_price）
  - 震荡分类或无失效价：仅做失效价判断，其余保持 undecided
  - 到达 expiry_dt（最后预测点时间）仍未分出胜负 → undecided 定格
- 结果落回 cl_ai_predictions 的 verified/verify_result 列，
  按小时批量对账 + 启动后延迟执行一次。
"""

import datetime
import json
import threading
import time
from typing import Optional

import pandas as pd

from chanlun import fun, kline_cache
from chanlun.base import Market
from chanlun.cl_interface import Kline
from chanlun.exchange import get_exchange


class AIPredictionVerifier:
    """单市场 AI 预测校准器"""

    def __init__(self, market: str):
        self.market = market
        self.ex = get_exchange(market=Market(market))
        self.log = fun.get_logger()

    # ---------- 纯判定逻辑（可单测） ----------

    @staticmethod
    def calc_expiry(payload: dict) -> Optional[datetime.datetime]:
        """计算预测失效时间：预测数据中所有点/位的最晚 unix 时间戳"""
        max_ts = 0
        for item in payload.get("complete_classification", {}).get("classes", []):
            for bi in item.get("bis", []):
                for pt in bi.get("points", []):
                    if "time" in pt:
                        max_ts = max(max_ts, int(pt["time"]))
            for level in item.get("levels", []):
                if "time" in level:
                    max_ts = max(max_ts, int(level["time"]))
        if max_ts <= 0:
            return None
        return datetime.datetime.fromtimestamp(max_ts)

    @staticmethod
    def _judge_class(cls_item: dict, klines: list[Kline]) -> dict:
        """
        单个分类判定。klines 为预测时间之后的真实K线（升序）。
        返回 {"state": hit/invalid/undecided, "detail": ...}
        """
        invalid_price = cls_item.get("invalid_price")
        direction = cls_item.get("direction", "range")
        if invalid_price is None or len(klines) == 0:
            return {"state": "undecided", "detail": "无失效价或暂无后续K线"}

        # 目标价集合：分类内所有预测点位价格
        targets = [pt["price"] for bi in cls_item.get("bis", []) for pt in bi["points"]]
        targets += [lv["price"] for lv in cls_item.get("levels", [])]
        if len(targets) == 0:
            return {"state": "undecided", "detail": "分类内无预测点位"}

        if direction == "up":
            up_targets = [t for t in targets if t > klines[0].o]
            for k in klines:
                if k.l <= invalid_price:
                    return {"state": "invalid", "detail": f"低点击穿失效价（{k.l} <= {invalid_price}）"}
                if up_targets and k.h >= min(up_targets):
                    return {"state": "hit", "detail": f"高点触及目标价（{k.h} >= {min(up_targets)}）"}
        elif direction == "down":
            down_targets = [t for t in targets if t < klines[0].o]
            for k in klines:
                if k.h >= invalid_price:
                    return {"state": "invalid", "detail": f"高点击穿失效价（{k.h} >= {invalid_price}）"}
                if down_targets and k.l <= max(down_targets):
                    return {"state": "hit", "detail": f"低点触及目标价（{k.l} <= {max(down_targets)}）"}
        else:
            # 震荡分类：失效价语义不明确，不做击穿判断
            pass
        return {"state": "undecided", "detail": "尚未分出胜负"}

    @classmethod
    def judge(
        cls,
        payload: dict,
        klines: list[Kline],
        expiry: Optional[datetime.datetime],
        now: Optional[datetime.datetime] = None,
    ) -> dict:
        """
        整条预测记录判定。
        返回 {"state": pending/done, "classes": {key: judgment}}：
        - pending：未到失效时间且尚有分类未分胜负（下次对账继续）
        - done：全部分类已分胜负，或已过失效时间（undecided 定格）
        """
        now = now or datetime.datetime.now()
        classes = payload.get("complete_classification", {}).get("classes", [])
        judged = {}
        for item in classes:
            judged[item.get("key", "?")] = cls._judge_class(item, klines)

        all_decided = all(j["state"] in ("hit", "invalid") for j in judged.values())
        expired = expiry is not None and now >= expiry
        state = "done" if (all_decided or expired) else "pending"
        return {"state": state, "classes": judged}

    # ---------- 落库对账 ----------

    def _load_after_klines(
        self, code: str, frequency: str, after_dt: datetime.datetime
    ) -> Optional[list[Kline]]:
        """加载 after_dt 之后（不含）的真实K线，返回 list[Kline]；无数据返回空列表"""
        ex = getattr(self, "_cached_ex", None)
        if ex is None:
            ex = self.ex
            self._cached_ex = ex
        df = kline_cache.klines(self.market, ex, code, frequency)
        if df is None or len(df) == 0:
            return []
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
        # 时区统一：带时区的去掉 tz 保留本地壁挂时间，与 DB 中的 naive datetime 可比
        if df["date"].dt.tz is not None:
            df["date"] = df["date"].dt.tz_localize(None)
        df = df.sort_values("date")
        df = df[df["date"] > pd.Timestamp(after_dt)]
        klines = []
        for i, (_, row) in enumerate(df.iterrows()):
            klines.append(
                Kline(
                    index=i,
                    date=row["date"].to_pydatetime(),
                    h=float(row["high"]),
                    l=float(row["low"]),
                    o=float(row["open"]),
                    c=float(row["close"]),
                    a=float(row.get("volume", 0) or 0),
                )
            )
        return klines

    def verify_pending(self, limit: int = 100) -> dict:
        """批量校准本市场所有未决预测记录，返回统计"""
        from chanlun.db import TableByAIPrediction, db

        stats = {"checked": 0, "calibrated": 0, "still_pending": 0, "skipped": 0}
        now = datetime.datetime.now()
        with db.Session() as session:
            records = (
                session.query(TableByAIPrediction)
                .filter(TableByAIPrediction.market == self.market)
                .filter(
                    (TableByAIPrediction.verified.is_(None))
                    | (TableByAIPrediction.verified == "pending")
                )
                .order_by(TableByAIPrediction.dt.desc())
                .limit(limit)
                .all()
            )
            for record in records:
                stats["checked"] += 1
                try:
                    payload = json.loads(record.predictions)
                except (TypeError, ValueError):
                    payload = None
                if not payload:
                    # 数据损坏：直接定格为 done，避免反复重试坏记录
                    record.verified = "done"
                    record.verify_dt = now
                    record.verify_result = json.dumps(
                        {"state": "done", "classes": {}, "error": "predictions 数据损坏"},
                        ensure_ascii=False,
                    )
                    stats["calibrated"] += 1
                    continue

                expiry = record.expiry_dt
                if expiry is None:
                    expiry = self.calc_expiry(payload)

                # 预测时间之后的真实K线（走统一读路径，返回 list[Kline]）
                try:
                    after = self._load_after_klines(
                        record.stock_code, record.frequency, record.dt
                    )
                except Exception as e:  # noqa: BLE001
                    self.log.error(
                        f"AI预测校准拉取K线失败 {record.stock_code} {record.frequency}：{e}"
                    )
                    stats["skipped"] += 1
                    continue

                result = self.judge(payload, after, expiry, now)
                if result["state"] == "pending":
                    record.verified = "pending"
                    stats["still_pending"] += 1
                    continue
                record.verified = "done"
                record.verify_dt = now
                result["verified_at"] = fun.datetime_to_str(now)
                record.verify_result = json.dumps(result, ensure_ascii=False)
                stats["calibrated"] += 1
            session.commit()
        return stats


def verify_all_pending(limit: int = 200) -> dict:
    """对有预测记录的所有市场执行批量校准（定时任务入口）"""
    from chanlun.db import TableByAIPrediction, db

    log = fun.get_logger()
    with db.Session() as session:
        markets = [
            row[0]
            for row in session.query(TableByAIPrediction.market).distinct().all()
            if row[0]
        ]
    total = {}
    for mk in markets:
        try:
            verifier = AIPredictionVerifier(mk)
            stats = verifier.verify_pending(limit=limit)
            if stats["checked"] > 0:
                log.info(
                    f"AI预测校准对账完成 {mk}：检查 {stats['checked']}，"
                    f"校准 {stats['calibrated']}，未决 {stats['still_pending']}，"
                    f"跳过 {stats['skipped']}"
                )
            total[mk] = stats
        except Exception as e:  # noqa: BLE001
            log.error(f"AI预测校准对账失败 {mk}：{e}")
            total[mk] = {"error": str(e)}
    return total


def start_verify_tasks(scheduler, startup_delay_seconds: int = 120) -> None:
    """
    定时任务挂载：每小时对账一次 + 启动后延迟执行一次。
    （对账为分钟级批量任务，不能走 scheduler 的 TornadoExecutor 卡 ioloop，
    故启动首跑放独立守护线程。）
    """
    scheduler.add_job(
        verify_all_pending,
        "cron",
        minute=5,
        id="ai_prediction_verify",
        name="AI预测:校准对账(每小时)",
        max_instances=1,
        coalesce=True,
    )

    def _startup_verify():
        time.sleep(startup_delay_seconds)
        try:
            verify_all_pending()
        except Exception as e:  # noqa: BLE001
            fun.get_logger().error(f"AI预测校准对账启动执行异常：{e}")

    threading.Thread(
        target=_startup_verify, daemon=True, name="ai-verify-startup"
    ).start()
