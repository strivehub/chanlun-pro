"""
策略注册表：为 Web 回测面板提供「策略ID -> 策略类」的映射与展示元数据

新增策略到面板的步骤：
1. 在 src/chanlun/strategy/ 下实现 Strategy 子类；
2. 在本文件 STRATEGY_REGISTRY 中注册一项（id 唯一、写清 memo 与适用市场）。

预留扩展：后续如需参数化策略，可在注册项中增加 params_schema，
前端按 schema 自动渲染参数表单（对齐声明式策略 META 思路）。
"""

from chanlun.backtesting.base import Strategy
from chanlun.strategy.strategy_a_3mmd import StrategyA3mmd
from chanlun.strategy.strategy_a_d_mmd_test import StrategyADMMDTest
from chanlun.strategy.strategy_a_single_all_mmd import StrategyASingleAllMmd
from chanlun.strategy.strategy_a_xd_trade_model import StrategyAXDTradeModel
from chanlun.strategy.strategy_bc import StrategyBc
from chanlun.strategy.strategy_custom_level_mla import StrategyCustomLevelMLA
from chanlun.strategy.strategy_demo import StrategyDemo
from chanlun.strategy.strategy_futures_xd_mmd import StrategyFuturesXDMMD
from chanlun.strategy.strategy_futures_xd_zs import StrategyFuturesXDZS
from chanlun.strategy.strategy_last_zs_3mmd import StrategyLastZs3mmd
from chanlun.strategy.strategy_multiple_zs_mmds import StrategyMultipleZsMMDS
from chanlun.strategy.strategy_son_level_1mmd import StrategySonLevel1MMD
from chanlun.strategy.strategy_xd_mmd import StrategyXDMMD
from chanlun.strategy.strategy_zs_tupo import StrategyZSTupo
from chanlun.strategy.strategy_zsd_xd_bi_1mmd import StrategyZsdXdBi1MMD

# 任意股票类市场
_STOCK_MARKETS = ["a", "hk", "us"]
_ALL_MARKETS = ["a", "hk", "us", "futures", "fx", "currency"]

STRATEGY_REGISTRY: dict[str, dict] = {
    "a_single_all_mmd": {
        "name": "全部笔买卖点（基础测试）",
        "cls": StrategyASingleAllMmd,
        "memo": "所有笔的买卖点信号全部触发，适合先观察各买点的基础胜率与盈亏比",
        "markets": _STOCK_MARKETS,
        "freqs_min": 1,  # 单周期
    },
    "a_3mmd": {
        "name": "三类买卖点策略",
        "cls": StrategyA3mmd,
        "memo": "依据三类买卖点进行交易（参考知乎专栏文章策略）",
        "markets": _STOCK_MARKETS,
        "freqs_min": 2,  # 高低两个周期，如 d + 30m
        "freqs_hint": "前两个周期：高级别（如 d） + 低级别（如 30m）",
    },
    "a_d_mmd": {
        "name": "A股日线买卖点",
        "cls": StrategyADMMDTest,
        "memo": "沪深A股，日线级别的买卖点策略",
        "markets": ["a"],
        "freqs_required": ["w", "d"],  # 周线看结构 + 日线找买点，前两个周期必须依次为 w、d
        "freqs_hint": "必须勾选 w + d（周线取结构，日线找买卖点）",
    },
    "a_xd_trade_model": {
        "name": "线段交易模型（多周期）",
        "cls": StrategyAXDTradeModel,
        "memo": "多周期线段交易模型，推荐周期组合 d/30m/5m",
        "markets": ["a"],
        "freqs_required": ["d", "30m", "5m"],
        "freqs_hint": "必须勾选 d + 30m + 5m（日线定线段、30m 段内定位、5m 找精确买点）",
    },
    "xd_mmd": {
        "name": "线段买卖点",
        "cls": StrategyXDMMD,
        "memo": "沪深线段级别的买卖点策略",
        "markets": ["a"],
        "freqs_min": 1,
    },
    "bc": {
        "name": "笔段双级别背驰",
        "cls": StrategyBc,
        "memo": "笔和线段双级别背驰策略，单周期",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
        "freqs_hint": "单周期，但需要足够长窗口长出线段中枢（日线建议 3 年以上）",
    },
    "zs_tupo": {
        "name": "中枢突破",
        "cls": StrategyZSTupo,
        "memo": "中枢突破策略（仿B站视频策略）",
        "markets": _ALL_MARKETS,
        "freqs_min": 2,  # 高低两个周期，如 d + 30m
        "freqs_hint": "前两个周期：高级别（如 30m 做中枢） + 低级别（如 d 数天数）",
    },
    "last_zs_3mmd": {
        "name": "最后中枢三类买卖点",
        "cls": StrategyLastZs3mmd,
        "memo": "基于最后一个笔中枢形成的三类买卖点交易，并用线段与强弱分析过滤",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
    },
    "multiple_zs_mmds": {
        "name": "多中枢多买卖点",
        "cls": StrategyMultipleZsMMDS,
        "memo": "多个中枢类型并同时出现买卖点的策略",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
    },
    "son_level_1mmd": {
        "name": "次级别一类买卖点",
        "cls": StrategySonLevel1MMD,
        "memo": "次级别（低级别）出现一类买卖点时交易，多周期",
        "markets": _ALL_MARKETS,
        "freqs_min": 2,  # 高级别 + 至少一个低级别
        "freqs_hint": "第一个周期为高级别，其余为低级别（如 d + 30m）",
    },
    "zsd_xd_bi_1mmd": {
        "name": "走势段线段笔一买",
        "cls": StrategyZsdXdBi1MMD,
        "memo": "走势段、线段、笔三类结构共振的一类买卖点策略，单周期",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
    },
    "custom_level_mla": {
        "name": "自定义级别多级别分析",
        "cls": StrategyCustomLevelMLA,
        "memo": "通过低级别K线合成高级别K线，多级别分析判断高级别笔是否完成",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
    },
    "futures_xd_mmd": {
        "name": "期货线段买卖点",
        "cls": StrategyFuturesXDMMD,
        "memo": "期货线段级别买卖点策略",
        "markets": ["futures"],
        "freqs_min": 2,  # 高低两个周期
        "freqs_hint": "前两个周期：高级别（线段买卖点） + 低级别（形态背驰确认）",
    },
    "futures_xd_zs": {
        "name": "期货中枢操作法",
        "cls": StrategyFuturesXDZS,
        "memo": "期货中枢操作法策略",
        "markets": ["futures"],
        "freqs_min": 1,
    },
    "demo": {
        "name": "策略示例（Demo）",
        "cls": StrategyDemo,
        "memo": "策略编写示例，仅作参考",
        "markets": _ALL_MARKETS,
        "freqs_min": 1,
    },
}


def strategy_info_list() -> list[dict]:
    """前端新建任务表单用的策略元数据列表"""
    return [
        {
            "id": _id,
            "name": _info["name"],
            "memo": _info["memo"],
            "markets": _info["markets"],
            "freqs_required": _info.get("freqs_required"),
            "freqs_min": _info.get("freqs_min", 1),
            "freqs_hint": _info.get("freqs_hint", ""),
        }
        for _id, _info in STRATEGY_REGISTRY.items()
    ]


def check_strategy_freqs(strategy_id: str, frequencys: list) -> tuple[bool, str]:
    """
    校验策略周期需求。

    - freqs_required：前 N 个周期必须依次等于该列表（策略按固定下标取周期数据），
      后面额外勾选的小周期不影响；
    - freqs_min：周期数量下限。

    frequencys 需按「由大到小」排列（Web 表单保证此顺序）。
    """
    info = STRATEGY_REGISTRY.get(strategy_id)
    if info is None:
        return False, f"策略不存在 : {strategy_id}"
    required = info.get("freqs_required")
    if required is not None and list(frequencys[: len(required)]) != list(required):
        return (
            False,
            f"策略 [{info['name']}] 需要周期组合 {' + '.join(required)}"
            + (f"（{info.get('freqs_hint', '')}）" if info.get("freqs_hint") else "")
            + f"，当前选择：{','.join(frequencys)}",
        )
    _min = info.get("freqs_min", 1)
    if len(frequencys) < _min:
        return (
            False,
            f"策略 [{info['name']}] 至少需要 {_min} 个周期"
            + (f"（{info.get('freqs_hint', '')}）" if info.get("freqs_hint") else "")
            + f"，当前选择：{','.join(frequencys)}",
        )
    return True, ""


def check_strategy_usable(strategy_id: str, market: str) -> tuple[bool, str]:
    """校验策略在指定市场是否可用"""
    if strategy_id not in STRATEGY_REGISTRY:
        return False, f"策略不存在 : {strategy_id}"
    info = STRATEGY_REGISTRY[strategy_id]
    if market not in info["markets"]:
        return False, f"策略 [{info['name']}] 不支持 {market} 市场"
    return True, ""
