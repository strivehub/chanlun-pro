"""
自选备注 AI 分析（天才交易员视角）+ 自增强闭环

- 功能：备注编辑器内点"AI分析"，结合多周期缠论数据、当前节气、用户备注，
  以"AI专家+天才交易员"视角给出帮用户盈利/减亏的操作建议。
- 自增强两层闭环：
  ① 历史注入：每次分析把该标的最近 5 条历史分析 + 对账结论注入 prompt，
     让模型对照"自己上次怎么说的、实际结果如何"修正本次判断；
  ② 实际差距对账：落库记录（LLM 末尾 JSON 决策块为结构化锚点）由定时任务
     用日线 K 线对账：止损打穿 → invalid / 目标达到 → hit，
     60 天仍未分胜负 → undecided 定格，写回 verified/verify_result。
- 级联擦除：用户删除自选标的且该标的不再属于任何分组时，该 (market, code)
  的全部备注分析记录一并删除（见 zixuan.del_stock 调用
  delete_memo_all_group_analyses）。
- 跨组共享：备注与 AI 分析记录按标的同步/共享——历史查询与自增强注入
  忽略 zx_group（备注保存时由 zixuan.memo_stock 全组同步写入）。
"""

import datetime
import json
import re
import threading
import time
from typing import Optional

from chanlun import fun
from chanlun.base import Market
from chanlun.cl_utils import query_cl_chart_config, web_batch_get_cl_datas
from chanlun.exchange import get_exchange
from chanlun.tools import jieqi
from chanlun.tools.ai_client import request_ai_model
from chanlun.tools.ai_prompts import PROMPT_VERSION

# 历史注入条数（自增强输入：最近 N 次分析 + 对账结论）
HISTORY_INJECT_COUNT = 5
# 对账用K线周期（日线基准，已确认）
VERIFY_FREQUENCY = "d"
# 对账失效期（天）：到期未分胜负 → undecided 定格
VERIFY_EXPIRY_DAYS = 60

# 合法决策枚举（LLM 末尾 JSON 决策块的 decision 字段）
DECISIONS = ("buy", "hold", "reduce", "sell", "wait")
DIRECTIONS = ("up", "down", "range")

# msg 末尾的结构化决策锚点（prompt 中要求 LLM 按此输出）
DECISION_JSON_HINT = (
    '```json\n{"decision":"buy|hold|reduce|sell|wait",'
    '"direction":"up|down|range","entry":价格,"stop_loss":价格,"target":价格}\n```'
)

_DECISION_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


class AIMemoAnalyse:
    """自选备注 AI 分析（单市场）"""

    PROMPT_VERSION = PROMPT_VERSION

    def __init__(self, market: str, user_id: int = 0):
        self.market = market
        self.user_id = user_id  # 所属用户（配额检查/流水/记录归属）
        self.ex = get_exchange(market=Market(self.market))
        self.log = fun.get_logger()

    # ---------- 节气 ----------

    @staticmethod
    def current_jieqi(now: Optional[datetime.datetime] = None) -> Optional[dict]:
        """
        当前所处节气：最近一个日期 <= today 的节气。
        年初（1月上旬）可能落在上年 12 月的节气，需回看上年。
        """
        now = now or datetime.datetime.now()
        today = now.date()
        candidates = jieqi.jieqi_dates(today.year)
        if today.month <= 2:
            candidates = jieqi.jieqi_dates(today.year - 1) + candidates
        past = [t for t in candidates if t["date"] <= today.strftime("%Y-%m-%d")]
        return past[-1] if past else None

    # ---------- 结构化决策解析（纯函数，可单测） ----------

    @staticmethod
    def extract_decision(msg: str) -> dict:
        """
        解析 msg 末尾 ```json {...}``` 决策块。
        返回 {"decision","direction","entry","stop_loss","target","raw"}；
        无决策块或字段非法时对应字段为 None（decision 不在枚举内则 None）。
        """
        res = {
            "decision": None,
            "direction": None,
            "entry": None,
            "stop_loss": None,
            "target": None,
            "raw": None,
        }
        if not msg:
            return res
        matches = _DECISION_BLOCK_RE.findall(msg)
        if not matches:
            return res
        try:
            data = json.loads(matches[-1])
        except ValueError:
            return res
        if not isinstance(data, dict):
            return res
        res["raw"] = data
        decision = str(data.get("decision", "")).strip().lower()
        res["decision"] = decision if decision in DECISIONS else None
        direction = str(data.get("direction", "")).strip().lower()
        res["direction"] = direction if direction in DIRECTIONS else None
        for key in ("entry", "stop_loss", "target"):
            try:
                v = data.get(key)
                res[key] = float(v) if v is not None else None
            except (TypeError, ValueError):
                res[key] = None
        return res

    @staticmethod
    def strip_decision_block(msg: str) -> str:
        """展示版：剥离末尾 JSON 决策块（留痕用原文，展示给用户去噪）"""
        if not msg:
            return msg
        return _DECISION_BLOCK_RE.sub("", msg).rstrip()

    # ---------- 对账判定（纯函数，可单测） ----------

    @staticmethod
    def judge_memo(
        decision: Optional[str],
        direction: Optional[str],
        stop_loss: Optional[float],
        target: Optional[float],
        klines: list,
        analyse_dt: datetime.datetime,
        now: Optional[datetime.datetime] = None,
    ) -> dict:
        """
        单条备注分析记录对账判定（日线K线基准）。
        返回 {"state": pending/done, "result": hit/invalid/undecided, "detail": str}
        - 多头观点（decision=buy/hold/reduce 且方向向上）：低点打穿止损→invalid；高点达到目标→hit
        - 空头观点（decision=sell 或方向向下）：高点回到止损→invalid；低点达到目标→hit
        - 无关键位：undecided 定格（无可对账锚点）
        - 60 天到期仍未分胜负：undecided 定格
        """
        now = now or datetime.datetime.now()
        expired = (now - analyse_dt).days >= VERIFY_EXPIRY_DAYS

        if stop_loss is None and target is None:
            return {"state": "done", "result": "undecided", "detail": "无关键价位，无可对账锚点"}

        short_bias = decision == "sell" or direction == "down"
        for k in klines:
            if short_bias:
                if stop_loss is not None and k.h >= stop_loss:
                    return {"state": "done", "result": "invalid", "detail": f"高点回到止损价（{k.h} >= {stop_loss}）"}
                if target is not None and k.l <= target:
                    return {"state": "done", "result": "hit", "detail": f"低点达到目标价（{k.l} <= {target}）"}
            else:
                if stop_loss is not None and k.l <= stop_loss:
                    return {"state": "done", "result": "invalid", "detail": f"低点打穿止损价（{k.l} <= {stop_loss}）"}
                if target is not None and k.h >= target:
                    return {"state": "done", "result": "hit", "detail": f"高点触及目标价（{k.h} >= {target}）"}

        if expired:
            return {"state": "done", "result": "undecided", "detail": f"超过 {VERIFY_EXPIRY_DAYS} 天未分胜负，定格 undecided"}
        return {"state": "pending", "result": "undecided", "detail": "尚未分出胜负"}

    # ---------- prompt 构建 ----------

    def system_prompt(self) -> str:
        return (
            f"# 提示词版本：{self.PROMPT_VERSION}\n"
            "你是一位融合东方缠论与西方技术分析的 AI 专家，同时也是一名纪律严明的天才交易员。\n"
            "你的唯一目标：帮助用户盈利、减少亏损。你必须诚实，不确定时直说不确定，绝不为了讨好用户而捏造确定性。\n\n"
            "## 交易纪律（必须遵守）\n"
            "1. 只做有盈亏比的机会：建议必须给出具体的入场价、止损价、目标价，且盈亏比明显大于 1 才值得操作；\n"
            "2. 止损是你的生命线：任何不带止损建议的进攻性建议都是失败的回答；\n"
            "3. 多周期共振：不同周期信号冲突时必须指出，并降级为观望（wait）而非强行给方向；\n"
            "4. 尊重用户的笔记：用户备注中的买入逻辑、成本、关注点是重要上下文，如果用户已持仓，围绕『何时走、何时扛』给建议；\n"
            "5. 对照历史：如果提供了你过去对该标的的分析与对账结果，必须直面过去的对错，修正本次判断，不允许无视；\n"
            "6. 节气仅作市场情绪的时间背景参考，不可作为买卖的主要依据。\n\n"
            "## 输出要求\n"
            "**输出格式：Markdown**，结构如下：\n"
            "1. **多周期结构速览**（每个分析周期 1-2 句：方向、关键位置）\n"
            "2. **买卖点与风险**（缠论视角：中枢/背驰/一二三买点的当下位置）\n"
            "3. **给用户的操作建议**（结合笔记与持仓情况，决策必须可执行）\n"
            "4. **风险提示**（最可能让本次判断失败的因素）\n\n"
            "最后必须追加一个结构化决策块（供系统对账用，严格按此格式）：\n"
            f"{DECISION_JSON_HINT}\n"
            "字段说明：decision 五选一 buy/hold/reduce/sell/wait；direction 三选一 up/down/range；"
            "entry/stop_loss/target 为具体价格数字（观望可只给 stop_loss/target 留空 null）。"
        )

    def _frequency_prompt(self, frequency: str, code: str) -> str:
        """单周期缠论数据段（复用 AIAnalyse.prompt 数据层）"""
        from chanlun.tools.ai_analyse import AIAnalyse

        cl_config = query_cl_chart_config(self.market, code)
        klines = self.ex.klines(code, frequency)
        cds = web_batch_get_cl_datas(self.market, code, {frequency: klines}, cl_config)
        cd = cds[0]
        return AIAnalyse(self.market).prompt(cd=cd)

    def _history_prompt(self, code: str, group_name: str) -> str:
        """自增强第①层：最近 N 条历史分析 + 对账结论注入（按标的跨组共享，忽略 zx_group）"""
        from chanlun.db import TableByAIMemoAnalyse, db

        res = ""
        try:
            with db.Session() as session:
                records = (
                    session.query(TableByAIMemoAnalyse)
                    .filter(
                        TableByAIMemoAnalyse.market == self.market,
                        TableByAIMemoAnalyse.stock_code == code,
                        TableByAIMemoAnalyse.user_id == self.user_id,
                    )
                    .order_by(TableByAIMemoAnalyse.dt.desc())
                    .limit(HISTORY_INJECT_COUNT)
                    .all()
                )
                if records:
                    res = (
                        f"## 你过去对该标的的分析（最近 {len(records)} 次，含对账结果，"
                        "作为自增强输入请直面历史对错）\n\n"
                        "| 分析时间 | 周期 | 决策 | 方向 | 入场 | 止损 | 目标 | 对账结果 |\n"
                        "|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|\n"
                    )
                    for r in records:
                        verify = r.verify_result or "待对账"
                        res += (
                            f"| {fun.datetime_to_str(r.dt)} | {r.frequencys} "
                            f"| {r.decision or '-'} | {r.direction or '-'} "
                            f"| {r.entry if r.entry is not None else '-'} "
                            f"| {r.stop_loss if r.stop_loss is not None else '-'} "
                            f"| {r.target if r.target is not None else '-'} "
                            f"| {verify} |\n"
                        )
                    res += "\n"
        except Exception as e:  # noqa: BLE001
            self.log.error(f"备注AI分析历史注入查询失败 {code}：{e}")
        return res

    def build_user_prompt(
        self, code: str, memo: str, frequencies: list[str], group_name: str
    ) -> str:
        stock_info = self.ex.stock_info(code)
        if stock_info is None:
            raise Exception(f"股票信息获取失败 {code}")
        stock_name = stock_info["name"]

        prompt = f"# 备注AI分析：{code} - {stock_name}\n\n"

        # 当前节气（时间背景）
        jq = self.current_jieqi()
        if jq:
            prompt += f"## 当前所处节气\n`{jq['name']}`（{jq['date']}）\n\n"

        # 用户备注（分析时实时快照）
        memo = (memo or "").strip()
        if memo:
            prompt += "## 用户备注（用户自己的笔记，分析必须结合这些信息）\n"
            prompt += f"```\n{memo}\n```\n\n"

        # 历史注入（自增强第①层）
        prompt += self._history_prompt(code, group_name)

        # 多周期缠论数据（已确认：用户勾选、最多 3 项）
        for f in frequencies:
            prompt += f"\n# ===== 周期：{f} =====\n"
            prompt += self._frequency_prompt(f, code) + "\n"

        prompt += "---\n"
        prompt += (
            "请综合以上多周期缠论数据、用户备注、历史分析对照，"
            "以帮用户盈利、减少亏损为目标，按系统指令的输出结构给出操作建议，"
            "并在最后追加 JSON 决策块。"
        )
        return prompt

    # ---------- 主入口 ----------

    def memo_analyse(
        self, code: str, memo: str, frequencies: list[str], group_name: str
    ) -> dict:
        """
        备注AI分析主入口（由 ai_task_manager 任务化调用）。
        返回 {"ok", "msg"（展示版，已剥离JSON块）, "record_id"}
        """
        from chanlun.db import TableByAIMemoAnalyse, db
        from chanlun.ai_quota import check_ai_quota, record_ai_usage

        # 配额检查（等级/有效期/次数/额度）；无 user 上下文或超限直接拒
        allowed, reason = check_ai_quota(db, self.user_id)
        if not allowed:
            return {"ok": False, "msg": reason}

        # 先去重再截断到 3 项（超传兜底），为空回退默认日线
        frequencies = list(dict.fromkeys(f for f in (frequencies or []) if f))[:3]
        frequencies = frequencies or ["d"]

        try:
            user_prompt = self.build_user_prompt(
                code, memo, frequencies, group_name
            )
            system_prompt = self.system_prompt()
        except Exception as e:
            return {"ok": False, "msg": f"构建分析上下文异常：{e}"}

        res = request_ai_model(
            user_prompt,
            system_prompt=system_prompt,
            temperature=0.3,
        )
        if not res["ok"]:
            return {"ok": False, "msg": res["msg"]}

        msg = res["msg"]
        d = self.extract_decision(msg)
        stock_info = self.ex.stock_info(code)
        stock_name = stock_info["name"] if stock_info else code

        with db.Session() as session:
            record = TableByAIMemoAnalyse(
                market=self.market,
                zx_group=group_name,
                stock_code=code,
                stock_name=stock_name,
                frequencys=",".join(frequencies),
                memo=(memo or "").strip(),
                dt=datetime.datetime.now(),
                model=res["model"],
                # 完整留痕：system+user 与含 JSON 决策块的完整回复
                prompt=f"# [system]\n{system_prompt}\n\n# [user]\n{user_prompt}",
                msg=msg,
                prompt_version=self.PROMPT_VERSION,
                decision=d["decision"],
                direction=d["direction"],
                entry=d["entry"],
                stop_loss=d["stop_loss"],
                target=d["target"],
                user_id=self.user_id,
            )
            session.add(record)
            session.commit()
            record_id = record.id

        # token 用量流水（vip 计日次 / plus_vip 计月额度）
        record_ai_usage(db, self.user_id, "memo", res["model"], res.get("usage"))

        return {
            "ok": True,
            "msg": self.strip_decision_block(msg),
            "record_id": record_id,
        }

    # ---------- 历史记录查询 ----------

    def memo_history(
        self, code: str, group_name: str, limit: int = 20
    ) -> list[dict]:
        """该标的的历史分析记录（前端历史弹窗用；按标的跨组共享，忽略 zx_group）"""
        from chanlun.db import TableByAIMemoAnalyse, db

        with db.Session() as session:
            records = (
                session.query(TableByAIMemoAnalyse)
                .filter(
                    TableByAIMemoAnalyse.market == self.market,
                    TableByAIMemoAnalyse.stock_code == code,
                    TableByAIMemoAnalyse.user_id == self.user_id,
                )
                .order_by(TableByAIMemoAnalyse.dt.desc())
                .limit(limit)
                .all()
            )
            data = []
            for r in records:
                data.append(
                    {
                        "id": r.id,
                        "dt": fun.datetime_to_str(r.dt),
                        "frequencys": r.frequencys,
                        "decision": r.decision,
                        "direction": r.direction,
                        "entry": r.entry,
                        "stop_loss": r.stop_loss,
                        "target": r.target,
                        # 展示版剥离 JSON 决策块
                        "msg": self.strip_decision_block(r.msg or ""),
                        "verified": r.verified,
                        "verify_result": r.verify_result,
                        "verify_dt": fun.datetime_to_str(r.verify_dt)
                        if r.verify_dt
                        else None,
                    }
                )
        return data

    # ---------- 对账（自增强第②层） ----------

    def memo_verify_pending(self, limit: int = 100) -> dict:
        """批量对账本市场未决的备注分析记录（日线K线基准）"""
        from chanlun.db import TableByAIMemoAnalyse, db
        from chanlun.tools.ai_verify import AIPredictionVerifier

        stats = {"checked": 0, "calibrated": 0, "still_pending": 0, "skipped": 0}
        now = datetime.datetime.now()
        verifier = AIPredictionVerifier(self.market)
        with db.Session() as session:
            records = (
                session.query(TableByAIMemoAnalyse)
                .filter(TableByAIMemoAnalyse.market == self.market)
                .filter(
                    (TableByAIMemoAnalyse.verified.is_(None))
                    | (TableByAIMemoAnalyse.verified == "pending")
                )
                .order_by(TableByAIMemoAnalyse.dt.desc())
                .limit(limit)
                .all()
            )
            for record in records:
                stats["checked"] += 1
                try:
                    after = verifier._load_after_klines(
                        record.stock_code, VERIFY_FREQUENCY, record.dt
                    )
                except Exception as e:  # noqa: BLE001
                    self.log.error(
                        f"备注AI分析对账拉取K线失败 {record.stock_code}：{e}"
                    )
                    stats["skipped"] += 1
                    continue

                result = self.judge_memo(
                    record.decision,
                    record.direction,
                    record.stop_loss,
                    record.target,
                    after,
                    record.dt,
                    now,
                )
                if result["state"] == "pending":
                    record.verified = "pending"
                    stats["still_pending"] += 1
                    continue
                record.verified = "done"
                record.verify_result = result["result"]
                record.verify_dt = now
                stats["calibrated"] += 1
            session.commit()
        return stats


def delete_memo_analyses(
    market: str, zx_group: str, code: str, user_id: int = None
) -> int:
    """
    级联擦除：删除自选标的时清掉该 (market, zx_group, code) 的全部备注分析记录。
    user_id 非 None 时仅删该用户的记录（多用户隔离），None 表示不过滤。
    返回删除条数。用户要求"所有涉及的信息都擦除"（AI 自增强数据的隐私边界）。
    """
    from chanlun.db import TableByAIMemoAnalyse, db

    with db.Session() as session:
        q = session.query(TableByAIMemoAnalyse).filter(
            TableByAIMemoAnalyse.market == market,
            TableByAIMemoAnalyse.zx_group == zx_group,
            TableByAIMemoAnalyse.stock_code == code,
        )
        if user_id is not None:
            q = q.filter(TableByAIMemoAnalyse.user_id == user_id)
        deleted = q.delete()
        session.commit()
    return deleted


def delete_memo_all_group_analyses(
    market: str, code: str, user_id: int = None
) -> int:
    """
    全组擦除：标的不再属于任何分组时，清掉该 (market, code) 的全部备注分析记录
    （含历史组名下的记录——AI 分析跨组共享后，隐私擦除须按标的整清）。
    user_id 非 None 时仅删该用户的记录（不同用户自选同一标的时互不影响），
    None 表示不过滤。返回删除条数。
    """
    from chanlun.db import TableByAIMemoAnalyse, db

    with db.Session() as session:
        q = session.query(TableByAIMemoAnalyse).filter(
            TableByAIMemoAnalyse.market == market,
            TableByAIMemoAnalyse.stock_code == code,
        )
        if user_id is not None:
            q = q.filter(TableByAIMemoAnalyse.user_id == user_id)
        deleted = q.delete()
        session.commit()
    return deleted


def verify_memo_all_pending(limit: int = 200) -> dict:
    """对有备注分析记录的所有市场执行批量对账（定时任务入口）"""
    from chanlun.db import TableByAIMemoAnalyse, db

    log = fun.get_logger()
    with db.Session() as session:
        markets = [
            row[0]
            for row in session.query(TableByAIMemoAnalyse.market).distinct().all()
            if row[0]
        ]
    total = {}
    for mk in markets:
        try:
            analyser = AIMemoAnalyse(mk)
            stats = analyser.memo_verify_pending(limit=limit)
            if stats["checked"] > 0:
                log.info(
                    f"备注AI分析对账完成 {mk}：检查 {stats['checked']}，"
                    f"校准 {stats['calibrated']}，未决 {stats['still_pending']}，"
                    f"跳过 {stats['skipped']}"
                )
            total[mk] = stats
        except Exception as e:  # noqa: BLE001
            log.error(f"备注AI分析对账失败 {mk}：{e}")
            total[mk] = {"error": str(e)}
    return total


def start_memo_verify_tasks(scheduler, startup_delay_seconds: int = 150) -> None:
    """
    备注分析对账定时挂载：每小时执行一次 + 启动后延迟执行一次。
    与 ai_verify.start_verify_tasks 分开挂载（独立 cron id，互不阻塞）。
    """
    scheduler.add_job(
        verify_memo_all_pending,
        "cron",
        minute=25,
        id="ai_memo_verify",
        name="备注AI:校准对账(每小时)",
        max_instances=1,
        coalesce=True,
    )

    def _startup_verify():
        time.sleep(startup_delay_seconds)
        try:
            verify_memo_all_pending()
        except Exception as e:  # noqa: BLE001
            fun.get_logger().error(f"备注AI分析对账启动执行异常：{e}")

    threading.Thread(
        target=_startup_verify, daemon=True, name="ai-memo-verify-startup"
    ).start()


if __name__ == "__main__":
    _a = AIMemoAnalyse("a")
    print(_a.memo_analyse("SH.000001", "测试备注", ["d"], "默认分组"))
