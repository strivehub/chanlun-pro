"""
AI 提示词构建共享层（AI 改造 E 项，弥补差距：ai_predict 与 ai_analyse 两套重复逻辑）

- 枚举映射（方向/中枢/买卖点/背驰）与行级数据翻译在此单一维护，
  analyse/predict 统一引用，避免两处漂移。
- PROMPT_VERSION 单一来源，两个工具类的提示词版本保持同步递增。
- 仅集中"翻译+取数"这类与具体 prompt 排版无关的逻辑；
  排版格式（Markdown 表格 vs 简洁行）仍由各工具类自行决定。
"""

from typing import Union

from chanlun.cl_interface import BI, XD

# 提示词版本：随指令层变更递增，与落库的 prompt_version 字段对应
PROMPT_VERSION = "v2.0"

# 方向：笔/线段/中枢通用（key 沿用 cl_interface 的英文枚举值）
MAP_DIRECTION = {"up": "向上", "down": "向下"}

# 中枢方向
MAP_ZS_TYPE = {"up": "上涨中枢", "down": "下跌中枢", "zd": "震荡中枢"}

# 两个中枢的位置关系（zss_is_qs 返回值）
MAP_ZSS_DIRECTION = {
    "up": "上涨趋势",
    "down": "下跌趋势",
    None: "中枢扩展",
}

# 中枢配置类型（cd.get_config()["zs_bi_type"] 的取值）
MAP_CONFIG_ZS_TYPE = {
    "zs_type_bz": "标准中枢",
    "zs_type_dn": "段内中枢",
    "zs_type_fx": "方向中枢",
    "zs_type_fl": "分类中枢",
}

# 买卖点类型（line_mmds 返回值）
MAP_MMD_TYPE = {
    "1buy": "一买",
    "1sell": "一卖",
    "2buy": "二买",
    "2sell": "二卖",
    "3buy": "三买",
    "3sell": "三卖",
    "l2buy": "类二买",
    "l2sell": "类二卖",
    "l3buy": "类三买",
    "l3sell": "类三卖",
}

# 背驰类型（line_bcs 返回值）
MAP_BC_TYPE = {
    "bi": "笔背驰",
    "xd": "线段背驰",
    "pz": "盘整背驰",
    "qs": "趋势背驰",
}

# 价格/数值的小数精度兜底
DEFAULT_PRECISION = 2


def stock_precision(stock_info: Union[dict, None]) -> int:
    """从 stock_info 推导价格精度（小数位数），缺省 2 位"""
    if not stock_info or "precision" not in stock_info.keys():
        return DEFAULT_PRECISION
    return len(str(stock_info["precision"])) - 1


def line_mmds_text(line: Union[BI, XD], sep: str = "|") -> str:
    """笔/线段的买卖点翻译为中文，去重后拼接"""
    mmds = list(set(line.line_mmds(sep)))
    return sep.join(MAP_MMD_TYPE[_m] for _m in mmds)


def line_bcs_text(line: Union[BI, XD], sep: str = "|") -> str:
    """笔/线段的背驰翻译为中文，去重后拼接"""
    bcs = list(set(line.line_bcs(sep)))
    return sep.join(MAP_BC_TYPE[_b] for _b in bcs)
