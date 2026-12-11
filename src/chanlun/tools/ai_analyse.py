import datetime
from typing import Union

from chanlun import fun
from chanlun.ai_quota import check_ai_quota, record_ai_usage
from chanlun.cl_interface import BI, ICL, XD
from chanlun.cl_utils import query_cl_chart_config, web_batch_get_cl_datas
from chanlun.db import TableByAIAnalyse, db
from chanlun.exchange import Market, get_exchange
from chanlun.tools import ai_prompts
from chanlun.tools.ai_client import request_ai_model
from chanlun.tools.ai_predict import format_recent_kline_ma_table


class AIAnalyse:
    # 提示词版本：随指令层变更递增，prompt 字段落库可追溯（单一来源见 ai_prompts）
    PROMPT_VERSION = ai_prompts.PROMPT_VERSION

    def __init__(self, market: str, user_id: int = 0):
        self.market = market
        self.user_id = user_id  # 所属用户（配额检查/流水/记录归属）
        self.ex = get_exchange(market=Market(self.market))

        # 枚举映射统一由 ai_prompts 共享层维护（属性名保留历史拼写以兼容既有引用）
        self.map_dircetion_type = ai_prompts.MAP_DIRECTION
        self.map_zs_type = ai_prompts.MAP_ZS_TYPE
        self.map_zss_direction = ai_prompts.MAP_ZSS_DIRECTION
        self.map_config_zs_type = ai_prompts.MAP_CONFIG_ZS_TYPE
        self.map_mmd_type = ai_prompts.MAP_MMD_TYPE
        self.map_bc_type = ai_prompts.MAP_BC_TYPE

    def analyse(self, code: str, frequency: str) -> dict:
        """
        获取缠论数据，生成 prompt，调用接口进行分析，并返回数据
        """
        # 配额检查（等级/有效期/次数/额度）；无 user 上下文或超限直接拒
        allowed, reason = check_ai_quota(db, self.user_id)
        if not allowed:
            return {"ok": False, "msg": reason}

        cl_config = query_cl_chart_config(self.market, code)
        stock = self.ex.stock_info(code)
        klines = self.ex.klines(code, frequency)
        cds = web_batch_get_cl_datas(self.market, code, {frequency: klines}, cl_config)
        cd = cds[0]
        try:
            user_prompt = self.prompt(cd=cd)
            system_prompt = self.system_prompt()
        except Exception as e:
            return {"ok": False, "msg": f"获取缠论当前 Prompt 异常：{e}"}

        analyse_res = self.req_llm_ai_model(user_prompt, system_prompt)

        if analyse_res["ok"]:
            # 记录数据库（完整对话留痕：system + user）
            full_prompt = (
                f"# [system]\n{system_prompt}\n\n# [user]\n{user_prompt}"
            )
            with db.Session() as session:
                record = TableByAIAnalyse(
                    market=self.market,
                    stock_code=code,
                    stock_name=stock["name"],
                    frequency=frequency,
                    model=analyse_res["model"],
                    msg=analyse_res["msg"],
                    prompt=full_prompt,
                    dt=datetime.datetime.now(),
                    user_id=self.user_id,
                )
                session.add(record)
                session.commit()
            # token 用量流水（vip 计日次 / plus_vip 计月额度）
            record_ai_usage(
                db, self.user_id, "analyse", analyse_res["model"],
                analyse_res.get("usage"),
            )

        # 透传 LLM 调用结果，失败不能谎报 ok（前端据 ok 提示"分析成功"）
        return {"ok": analyse_res["ok"], "msg": analyse_res["msg"]}

    def analyse_records(self, page: int = 1, limit: int = 20):
        """
        返回市场中历史的分析记录（支持分页）

        Args:
            page: 页码，从1开始
            limit: 每页记录数

        Returns:
            tuple: (记录列表, 总记录数)
        """
        with db.Session() as session:
            # 查询总记录数（按当前用户隔离）
            total = (
                session.query(TableByAIAnalyse)
                .filter(
                    TableByAIAnalyse.market == self.market,
                    TableByAIAnalyse.user_id == self.user_id,
                )
                .count()
            )

            # 分页查询记录
            offset = (page - 1) * limit
            records = (
                session.query(TableByAIAnalyse)
                .filter(
                    TableByAIAnalyse.market == self.market,
                    TableByAIAnalyse.user_id == self.user_id,
                )
                .order_by(TableByAIAnalyse.dt.desc())
                .offset(offset)
                .limit(limit)
                .all()
            )

        record_dicts = []
        for _r in records:
            _dr = _r.__dict__
            # 删除 _dr 中的 _sa_instance_state
            if "_sa_instance_state" in _dr.keys():
                del _dr["_sa_instance_state"]
            # 时间转换
            _dr["dt"] = fun.datetime_to_str(_dr["dt"])
            record_dicts.append(_dr)
        return record_dicts, total

    def get_line_mmds(self, line: Union[BI, XD]):
        return ai_prompts.line_mmds_text(line)

    def get_line_bcs(self, line: Union[BI, XD]):
        return ai_prompts.line_bcs_text(line)

    def system_prompt(self) -> str:
        """
        指令层：角色与分析要求（进入 system 消息）。
        """
        return (
            f"# 提示词版本：{self.PROMPT_VERSION}\n"
            "你是缠论行情分析助手。请根据给定的笔、线段、中枢数据，"
            "分析后续可能走势，并按照概率排序输出。\n"
            "**输出格式：Markdown**"
        )

    def prompt(self, cd: ICL) -> str:
        """
        数据层：当前品种/最近K线均线/最新笔/线段/中枢（进入 user 消息）。
        """
        stock_info = self.ex.stock_info(cd.get_code())
        if stock_info is None:
            raise Exception(f"股票信息获取失败 {cd.get_code()}")
        stock_name = stock_info["name"]

        # 设置数值的精度变量
        precision = ai_prompts.stock_precision(stock_info)

        k = cd.get_src_klines()[-1]
        # Markdown 格式的提示词
        prompt = "```markdown\n# 缠论技术分析\n\n"
        prompt += f"## 当前品种\n- **代码/名称**：`{cd.get_code()} - {stock_name}`\n- **数据周期**：`{cd.get_frequency()}`\n- **当前时间**：`{fun.datetime_to_str(k.date)}`\n- **最新价格**：`{round(k.c, precision)}`\n\n"

        # 最近 K 线与均线结构化数据
        prompt += "## 最近20根K线与均线表格\n\n"
        prompt += "以下表格按时间升序排列，字段包含时间、开高低收、成交量、5日均线、10日均线，可用于判断短期量价与均线结构。\n\n"
        prompt += f"{format_recent_kline_ma_table(cd.get_src_klines(), precision)}\n\n"

        # 笔数据
        bis_count = 9 if len(cd.get_bis()) >= 9 else len(cd.get_bis())
        prompt += f"## 最新的 {bis_count} 条缠论笔数据\n\n"
        prompt += "| 起始时间 | 结束时间 | 方向 | 起始值 | 完成状态 | 买点 | 背驰 |\n"
        prompt += "|:---:|:---:|:---:|:---:|:---:|:---:|:---:|\n"
        for bi in cd.get_bis()[-9:]:
            prompt += f"| {fun.datetime_to_str(bi.start.k.date)} | {fun.datetime_to_str(bi.end.k.date)} | {self.map_dircetion_type[bi.type]} | {round(bi.start.val, precision)} - {round(bi.end.val, precision)} | {bi.is_done()} | {self.get_line_mmds(bi)} | {self.get_line_bcs(bi)} |\n"
        prompt += "\n"

        # 线段数据
        xds_count = 3 if len(cd.get_xds()) >= 3 else len(cd.get_xds())
        prompt += f"## 最新的 {xds_count} 条缠论线段数据\n\n"
        prompt += "| 起始时间 | 结束时间 | 方向 | 起始值 | 完成状态 | 买点 | 背驰 |\n"
        prompt += "|:---:|:---:|:---:|:---:|:---:|:---:|:---:|\n"
        for xd in cd.get_xds()[-3:]:
            prompt += f"| {fun.datetime_to_str(xd.start.k.date)} | {fun.datetime_to_str(xd.end.k.date)} | {self.map_dircetion_type[xd.type]} | {round(xd.start.val, precision)} - {round(xd.end.val, precision)} | {xd.is_done()} | {self.get_line_mmds(xd)} | {self.get_line_bcs(xd)} |\n"
        prompt += "\n"

        # 中枢数据
        for zs_type in cd.get_config()["zs_bi_type"]:
            zss = cd.get_bi_zss(zs_type)
            if len(zss) >= 1:
                prompt += f"### 中枢信息：{self.map_config_zs_type[zs_type]}\n\n"
                if len(zss) >= 2:
                    zs_direction = cd.zss_is_qs(zss[-2], zss[-1])
                    prompt += f"- 最新两个中枢的位置关系：**{self.map_zss_direction[zs_direction]}**\n\n"
                else:
                    prompt += "- 目前只有单个中枢\n\n"
                prompt += "| 起始时间 | 结束时间 | 方向 | 最高值 | 最低值 | 高点 | 低点 | 级别 |\n"
                prompt += "|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|\n"
                for zs in zss[-2:]:
                    prompt += f"| {fun.datetime_to_str(zs.start.k.date)} | {fun.datetime_to_str(zs.end.k.date)} | {self.map_zs_type[zs.type]} | {round(zs.gg, precision)} | {round(zs.dd, precision)} | {round(zs.zg, precision)} | {round(zs.zd, precision)} | {zs.level} |\n"
                prompt += "\n"

        prompt += "> **数据说明**：中枢级别的意思，1表示是本级别，根据中枢内的线段数量计算，小于等于9表示本级别，大于1表示中枢内的线段大于9，中枢级别升级 (计算公式: `round(max([1, zs.line_num / 9]), 2)`)\n\n"
        prompt += "---\n"
        prompt += "请根据以上提供的笔/线段/中枢数据，进行分析。"
        return prompt

    def req_llm_ai_model(self, user_prompt: str, system_prompt: str) -> dict:
        """
        根据配置，调用 OpenAI 兼容的大模型服务。
        分析类输出为 Markdown 行文：适度 temperature 保留表述自然度。
        """
        return request_ai_model(
            user_prompt,
            system_prompt=system_prompt,
            temperature=0.5,
        )


if __name__ == "__main__":
    ai = AIAnalyse("a")
    print(ai.analyse("SH.000001", "d"))
    # print(ai.analyse_records())
