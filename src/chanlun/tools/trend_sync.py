# -*- coding: utf-8 -*-
"""
合率（趋势一致性）计算

定义：统计窗口内，标的与基准指数在相同交易日的涨跌方向对比——
- 同涨 / 同跌 / 同平盘：一致
- 方向相反（一涨一跌）：不一致
- 停牌等单侧缺失的交易日：不进分母
- 收盘价 vs 前收盘（对齐序列的前一根）判定方向，窗口首根无前收盘跳过

四项方向概率（分母按基准指数方向拆分）：
- 上涨合率：大盘上涨日中，标的同涨的概率
- 涨异概率：大盘上涨日中，标的下跌的概率
- 下跌合率：大盘下跌日中，标的同跌的概率
- 跌异概率：大盘下跌日中，标的上涨的概率
上述四项的分母只统计标的当日有涨跌方向的样本；标的平盘日不计入四项，
但平盘日仍计入总合率 rate（同平盘视为一致）。

窗口：日线 1 年、周线 2 年、月线 5 年；标的上市不足窗口的按上市日起算。
基准映射（仅 A 股）：
- 沪市主板（60 开头）→ 上证指数 SH.000001
- 科创板（68 开头）→ 科创50 SH.000688
- 深市主板（00 开头）→ 深证成指 SZ.399001
- 创业板（30 开头）→ 创业板指 SZ.399006
其余沪市标的（ETF/基金/指数等）对比上证，深市标的对比深证成指；
四个基准指数自身不显示（返回 None）。
"""

import datetime
import logging

import pandas as pd

log = logging.getLogger(__name__)

# 窗口周期：frequency -> 回看年数
HELI_WINDOWS = {"d": 1, "w": 2, "m": 5}

# 基准指数元信息
BENCHMARK_INFO = {
    "SH.000001": "上证指数",
    "SH.000688": "科创50",
    "SZ.399001": "深证成指",
    "SZ.399006": "创业板指",
}


def benchmark_code(market: str, code: str) -> str | None:
    """
    返回标的对应的基准指数代码；无基准可比时返回 None。

    仅支持 A 股市场（market == "a"）。
    """
    if market != "a":
        return None
    c = code.upper()
    if not (c.startswith("SH.") or c.startswith("SZ.")):
        return None
    num = c[3:]
    # 四个基准指数自身：不与自己比对
    if c in BENCHMARK_INFO:
        return None
    if c.startswith("SH."):
        if num.startswith("68"):
            return "SH.000688"
        return "SH.000001"
    # 深市
    if num.startswith("30"):
        return "SZ.399006"
    return "SZ.399001"


def _directions(df: pd.DataFrame) -> dict:
    """
    将K线 DataFrame 转为 {日期str: 方向} 字典。
    方向：1=涨、-1=跌、0=平（收盘价 vs 前一根收盘价；首根无前收盘跳过）。
    """
    if df is None or len(df) < 2:
        return {}
    closes = df["close"].astype(float).tolist()
    dates = [str(d)[:10] for d in df["date"].tolist()]
    out = {}
    for i in range(1, len(dates)):
        if closes[i] > closes[i - 1]:
            out[dates[i]] = 1
        elif closes[i] < closes[i - 1]:
            out[dates[i]] = -1
        else:
            out[dates[i]] = 0
    return out


def calc_heli(
    symbol_klines: pd.DataFrame,
    benchmark_klines: pd.DataFrame,
    frequency: str,
) -> dict | None:
    """
    计算标的与基准的合率。

    :return: {"rate": 0.83, "num": 244, "years": 1,
              "up_rate": 0.72, "down_rate": 0.68,
              "up_diff_rate": 0.28, "down_diff_rate": 0.32,
              "up_num": 126, "down_num": 118,
              "benchmark": "SH.000001", "benchmark_name": "上证指数"}
             无基准 / 数据不足时返回 None
    """
    years = HELI_WINDOWS.get(frequency)
    if years is None or symbol_klines is None or len(symbol_klines) < 2:
        return None
    if benchmark_klines is None or len(benchmark_klines) < 2:
        return None

    try:
        # 窗口截止日：最后一根K线日期往前推 years 年（不足窗口按上市日起算）
        last_date = str(symbol_klines.iloc[-1]["date"])[:10]
        y, m, d = (int(x) for x in last_date.split("-"))
        try:
            start = datetime.date(y - years, m, d)
        except ValueError:  # 2/29 等边界
            start = datetime.date(y - years, m, d - 1)
        start_str = start.isoformat()

        sym_dirs = _directions(symbol_klines)
        bench_dirs = _directions(benchmark_klines)

        total = 0
        same = 0
        up_same = 0
        down_same = 0
        up_diff = 0
        down_diff = 0
        for d_str, s_dir in sym_dirs.items():
            if d_str < start_str:
                continue
            b_dir = bench_dirs.get(d_str)
            if b_dir is None:
                continue  # 基准停牌/未上市：不进分母
            total += 1
            if s_dir == b_dir:
                same += 1  # 同涨/同跌/同平盘均算一致

            # 四项方向概率：仅统计标的有涨跌方向的样本
            if s_dir == 0:
                continue
            if b_dir == 1:
                if s_dir == 1:
                    up_same += 1
                else:
                    up_diff += 1
            elif b_dir == -1:
                if s_dir == -1:
                    down_same += 1
                else:
                    down_diff += 1

        if total < 2:
            return None
        up_num = up_same + up_diff
        down_num = down_same + down_diff

        def _rate(value, count):
            return round(value / count, 4) if count else None

        return {
            "rate": round(same / total, 4),
            "num": total,
            "years": years,
            "up_rate": _rate(up_same, up_num),
            "down_rate": _rate(down_same, down_num),
            "up_diff_rate": _rate(up_diff, up_num),
            "down_diff_rate": _rate(down_diff, down_num),
            "up_num": up_num,
            "down_num": down_num,
        }
    except Exception as e:  # noqa: BLE001
        log.error(f"合率计算异常：{e}")
        return None


# 按自然日记忆缓存：{(code, frequency): (缓存日str, 结果)}
_HELI_CACHE: dict = {}


def heli_for(market: str, ex, code: str, frequency: str) -> dict | None:
    """
    tv_history 等调用方的便捷入口：映射基准 → 拉取标的与基准K线 → 计算合率。
    标的与基准K线均按 frequency 自行拉取（走 kline_cache，命中为毫秒级），
    不接收调用方传入的 klines——图表开启低级别升级展示时（如日线由30m转）
    传入数据与 frequency 不匹配，直接使用会算错涨跌方向。
    结果按 (code, frequency) 当日缓存。

    :param ex: get_exchange(Market(market)) 的返回值
    """
    bench = benchmark_code(market, code)
    if bench is None:
        return None
    cache_key = (code, frequency)
    today = datetime.date.today().isoformat()
    cached = _HELI_CACHE.get(cache_key)
    if cached and cached[0] == today:
        return cached[1]

    from chanlun import kline_cache

    result = None
    try:
        symbol_klines = kline_cache.klines(market, ex, code, frequency)
        bench_klines = kline_cache.klines(market, ex, bench, frequency)
        result = calc_heli(symbol_klines, bench_klines, frequency)
        if result is not None:
            result["benchmark"] = bench
            result["benchmark_name"] = BENCHMARK_INFO[bench]
    except Exception as e:  # noqa: BLE001
        log.error(f"合率数据获取/计算异常 {code} vs {bench}：{e}")

    _HELI_CACHE[cache_key] = (today, result)
    return result
