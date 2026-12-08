"""
乾卦六爻周期标注（纯提示层）

从缠论笔 / 线段两级结构分别推导六爻阶段状态机，输出阶段切换事件：
  潜(底背驰) → 见(1/2买) → 惕(中枢构筑震荡) → 或(突破中枢创新高)
  → 飞(3买确认) → 亢(顶背驰 / 3卖，周期闭合)

规则要点（与需求确认稿一致）：
- 只进不退；唯一降级 或→惕（突破失败回落中枢）
- 潜/见 阶段出现 3 买可直接跳爻至飞（V 型强走势）
- 亢触发即闭周期，此后重新从潜判定
- 亢为警报：宁敏勿钝（顶背驰 / 3卖 兜底）

本模块为纯提示层：不进任何交易触发逻辑、不进 AI 决策链。
所有异常在 qian_stages 入口捕获并返回空列表，绝不影响图表主数据。
"""

import datetime

from chanlun import fun

# 买卖点分组（与 cl_interface 的 line_mmds 取值一致）
BUY_MMD = ("1buy", "2buy", "l2buy")
THREE_BUY_MMD = ("3buy", "l3buy")
SELL_MMD = ("3sell", "l3sell")


def _zs_confirm_date(zs) -> datetime.datetime:
    """
    中枢的"确认时刻"：第三根被包含线的终点（三线重叠方成中枢）。
    ZS.start 是第一根被包含线的起点，早于见龙事件 → 按起点处理会导致
    惕/或永远追不上（真实数据零触发）。以确认时刻进入时间流，
    保证"见（买点确认）→ 惕（中枢构筑）"的先后次序成立。
    """
    try:
        _lines = getattr(zs, "lines", None) or []
        if len(_lines) >= 3:
            return _lines[2].end.k.date
    except Exception:  # noqa: BLE001
        pass
    return zs.end.k.date if getattr(zs, "end", None) else zs.start.k.date


def _level_events(level_name: str, lines: list, zss: list) -> list[dict]:
    """
    单级别（笔或线段）六爻状态机。

    参数：
    - lines：该级别的缠论线列表（按时间升序），使用 type/line_bcs/line_mmds/start/end 接口
    - zss：该级别的中枢列表（按时间升序），使用 start/end/zg/zd 接口

    返回事件列表（按时间升序）：
    [{"points": {"time": int, "price": float}, "yao": "潜", "level": "bi", "text": "潜龙勿用·底背驰"}, ...]
    """
    events = []
    # None=坤/空(未入乾周期)，潜/见/惕/或/飞 为驻留态；亢即时闭合无驻留
    state = None
    # 触发"惕"的支撑中枢（中枢归属唯一）
    cur_zs = None

    def _add(dt, price, yao, reason):
        # text 为成语短语+原因（成语本身含爻名，不再重复加爻名前缀）
        events.append(
            {
                "points": {"time": fun.datetime_to_int(dt), "price": float(price)},
                "yao": yao,
                "level": level_name,
                "text": reason,
            }
        )

    # 统一时间流：线按起点日期；中枢按确认时刻（第三根包含线终点），
    # 同刻中枢先行（确认即转入惕，随后离开线判突破或跃）
    stream = [(l.start.k.date, 0, "line", l) for l in lines]
    stream += [(_zs_confirm_date(z), -1, "zs", z) for z in zss]
    stream.sort(key=lambda v: (v[0], v[1]))

    for _dt, _order, kind, obj in stream:
        # ---------- 中枢 ----------
        if kind == "zs":
            if state in ("见", "惕", "或"):
                # 中枢上移判定：新中枢整体高于当前支撑中枢
                if cur_zs is None or obj.zd > cur_zs.zd:
                    if state == "见":
                        state = "惕"
                        _add(obj.start.k.date, obj.zg, "惕", "终日乾乾·中枢构筑")
                    elif state == "或":
                        # 或跃回落中枢：唯一允许的降级 或→惕
                        state = "惕"
                        _add(obj.start.k.date, obj.zg, "惕", "或跃回落·退回中枢")
                    cur_zs = obj
            continue

        # ---------- 线（笔/线段） ----------
        up = obj.type == "up"
        try:
            bcs = obj.line_bcs("|")
        except Exception:  # noqa: BLE001
            bcs = []
        try:
            mmds = obj.line_mmds("|")
        except Exception:  # noqa: BLE001
            mmds = []
        buys = [m for m in mmds if m in BUY_MMD]
        t_buys = [m for m in mmds if m in THREE_BUY_MMD]
        sells = [m for m in mmds if m in SELL_MMD]

        # 亢龙有悔（周期闭合）：
        # ① 3卖兜底：仅 惕/或/飞 成熟态中触发；坤境/空态的 3 卖是熊市延续，
        #    潜/见 底部区的 3 卖是反弹失败，均不发乾卦警报（防空态噪音，
        #    且避免抢跑中枢确认事件导致 惕/或 零触发）；含或/飞中的尖顶反转
        # ② 惕/或/飞态中上涨线顶背驰 → 生长力衰竭即闭合；
        #    潜/见态反弹笔的盘整背驰不闭合（等待中枢确认推进到惕）
        if sells and state in ("惕", "或", "飞"):
            _add(obj.end.k.date, obj.end.val, "亢", "亢龙有悔·3卖兜底")
            state = None
            cur_zs = None
            continue
        if up and bcs and state in ("惕", "或", "飞"):
            _add(obj.end.k.date, obj.end.val, "亢", "亢龙有悔·顶背驰")
            state = None
            cur_zs = None
            continue

        if state is None:
            # 潜龙勿用：下跌线底背驰（每次底背驰刷新一个潜锚点）
            if (not up) and bcs:
                _add(obj.end.k.date, obj.end.val, "潜", "潜龙勿用·底背驰")
                state = "潜"
                # 新周期：清空上一周期的支撑中枢
                cur_zs = None
            continue

        if state == "潜":
            if t_buys:
                # 跳爻：潜直接 3 买 → 飞（V 型强走势）
                _add(obj.end.k.date, obj.end.val, "飞", "飞龙在天·3买跳爻")
                state = "飞"
            elif buys:
                _add(obj.end.k.date, obj.end.val, "见", "见龙在田·买点确认")
                state = "见"
            continue

        if state == "见":
            if t_buys:
                _add(obj.end.k.date, obj.end.val, "飞", "飞龙在天·3买")
                state = "飞"
            continue

        if state == "惕":
            if t_buys:
                # 或跃成功 → 飞龙
                _add(obj.end.k.date, obj.end.val, "飞", "飞龙在天·3买确认")
                state = "飞"
            elif up and cur_zs is not None and obj.end.val > cur_zs.zg:
                # 离开中枢创新高：进入或跃窗口
                _add(obj.end.k.date, obj.end.val, "或", "或跃在渊·突破中枢")
                state = "或"
            continue

        if state == "或":
            if t_buys:
                _add(obj.end.k.date, obj.end.val, "飞", "飞龙在天·3买确认")
                state = "飞"
            elif (not up) and cur_zs is not None and obj.end.val < cur_zs.zg:
                # 跃而复渊：跌破中枢上沿 → 降级回惕
                _add(obj.end.k.date, obj.end.val, "惕", "或跃回落·跌回中枢")
                state = "惕"
            continue

        # state == "飞"：等待顶背驰/3卖闭合（上方已处理）
    return events


def qian_stages(cd, config: dict) -> list[dict]:
    """
    乾卦六爻标注主入口：笔级 + 线段级两级事件（按时间升序合并）。

    参数：
    - cd：缠论计算结果（cl_interface.ICL）
    - config：图表配置 dict（取 zs_bi_type / zs_xd_type 中枢类型列表）

    返回：[{"points": {"time","price"}, "yao", "level": "bi"|"xd", "text"}, ...]
    任何异常返回 []（纯提示层，不影响主数据）。
    """
    events = []
    try:
        bi_zss = []
        for zs_type in config.get("zs_bi_type") or []:
            bi_zss.extend(cd.get_bi_zss(zs_type))
        xd_zss = []
        for zs_type in config.get("zs_xd_type") or []:
            xd_zss.extend(cd.get_xd_zss(zs_type))
        events.extend(_level_events("bi", cd.get_bis(), bi_zss))
        events.extend(_level_events("xd", cd.get_xds(), xd_zss))
        events.sort(key=lambda e: e["points"]["time"])
    except Exception:  # noqa: BLE001
        return []
    return events
