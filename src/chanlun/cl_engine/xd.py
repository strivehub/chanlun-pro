"""
线段计算域：官方黑盒逆向 process_up_line 增量状态机移植版
（特征序列、段内中枢合法性检查与拆分）。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""

import pandas as pd

from chanlun.cl_interface import (
    FX,
    TZXL,
    XD,
    XLFX,
    ZS,
    Config,
)


class XdMixin:
    """线段计算域：官方黑盒逆向 process_up_line 增量状态机移植版"""

    # ------------------------------------------------------------------ #
    # 线段（官方黑盒逆向算法：process_up_line 全套移植）
    # ------------------------------------------------------------------ #

    def _cal_xds(self):
        """
        线段计算：replica 原生官方线段状态机（2024-12-27 版 process_up_line，
        逐K线增量、v20 事件驱动）的最终输出直接映射为本地 XD 对象。
        18 样本离线 + 3 实时样本原生线段 100% 命中官方
        （tests/xd_event_vs_native.py）；本地逐笔前缀重放仅 97%
        （漏 v20 事件中间态拆分），保留为静态笔路线兜底。
        映射失败回退 _cal_xds_prefix。
        """
        rcl = getattr(self, "_rep_cl", None)
        if rcl is not None and rcl.xds:
            if self._cal_xds_from_replica(rcl):
                return
        self._cal_xds_prefix(self._bis)

    def _cal_xds_prefix(self, full_bis):
        """逐笔前缀重放（静态笔路线 / 原生映射失败兜底）"""
        self._xds = []
        self._last_xd_end_ukey: dict = {}
        if len(full_bis) < 3:
            return
        try:
            for i in range(3, len(full_bis) + 1):
                self._bis = full_bis[:i]
                self._xd_process_up_line("bi")
        finally:
            self._bis = full_bis

    def _cal_xds_from_replica(self, rcl) -> bool:
        """
        replica 原生 xds -> 本地 XD 对象映射。
        依赖 _cal_bis 已建立 self._bis 与 rcl.bis 的 1:1 位置对应；
        线段端点/成员笔按对象身份 + 位置双路映射，特征序列分型（XLFX）
        重建为本地对象（下游仅消费 qk/done/is_line_bad 与 __str__）。
        """
        our_bis = self._bis
        if len(our_bis) != len(rcl.bis):
            return False
        fx_by_key = {(pd.Timestamp(fx.k.date), fx.type): fx for fx in self._fxs}
        ck_by_date = {pd.Timestamp(ck.date): ck for ck in self._cl_klines}
        fx_map: dict = {}
        for rbi, bi in zip(rcl.bis, our_bis):
            fx_map[id(rbi.start)] = bi.start
            fx_map[id(rbi.end)] = bi.end

        def map_fx(rfx, done=True):
            fx = fx_map.get(id(rfx))
            if fx is not None:
                return fx
            key = (pd.Timestamp(rfx.k.date), rfx.type)
            fx = fx_by_key.get(key)
            if fx is None:
                ck = ck_by_date.get(key[0])
                if ck is None:
                    return None
                prev_ck = self._cl_klines[ck.index - 1] if ck.index > 0 else ck
                fx = FX(
                    rfx.type, ck, [prev_ck, ck, None],
                    ck.h if rfx.type == "ding" else ck.l,
                    index=len(fx_by_key), done=done,
                )
                fx_by_key[key] = fx
            return fx

        def map_bi(rbi):
            idx = rbi.index
            if 0 <= idx < len(our_bis):
                return our_bis[idx]
            return None

        def map_tzxl(rtxl):
            if rtxl is None:
                return None
            line = map_bi(rtxl.line) if rtxl.line is not None else None
            pre = map_bi(rtxl.pre_line)
            if pre is None:
                return None
            t = TZXL(rtxl.bh_direction, line, pre, rtxl.line_bad, rtxl.done)
            t.max, t.min = rtxl.max, rtxl.min
            return t

        def map_xlfx(rfx):
            if rfx is None:
                return None
            xl = map_tzxl(rfx.xl)
            xls = [map_tzxl(t) for t in rfx.xls]
            if xl is None or any(t is None and rt is not None
                                 for t, rt in zip(xls, rfx.xls)):
                return None
            f = XLFX(rfx.type, xl, xls, rfx.done)
            f.qk = rfx.qk
            f.is_line_bad = rfx.is_line_bad
            if hasattr(rfx, "bh_type"):
                f.bh_type = rfx.bh_type
            return f

        xds: list[XD] = []
        default_zs_type = self._xd_default_zs_type()
        for j, rxd in enumerate(rcl.xds):
            sl = map_bi(rxd.start_line)
            el = map_bi(rxd.end_line)
            f1 = map_fx(rxd.start)
            f2 = map_fx(rxd.end)
            if sl is None or el is None or f1 is None or f2 is None:
                return False
            xd = XD(
                f1, f2, sl, el, rxd.type,
                ding_fx=map_xlfx(rxd.ding_fx), di_fx=map_xlfx(rxd.di_fx),
                index=j, default_zs_type=default_zs_type,
            )
            xd.done = rxd.done
            xd.high, xd.low = rxd.high, rxd.low
            xd.zs_high, xd.zs_low = rxd.zs_high, rxd.zs_low
            xd.is_split = rxd.is_split
            xd.not_del = rxd.not_del
            xd.not_yx = rxd.not_yx
            xds.append(xd)
        self._xds = xds
        self._last_xd_end_ukey: dict = {}
        return True

    def _xd_default_zs_type(self) -> str:
        zs_types = self._config["zs_xd_type"] or [Config.ZS_TYPE_BZ.value]
        return zs_types[0]

    @staticmethod
    def _xd_cross_qujian(qj_one, qj_two):
        """区间交叉（官方 _cross_qujian）：返回 {'max','min'} 或 None"""
        _max = min(max(qj_two[0], qj_two[1]), max(qj_one[0], qj_one[1]))
        _min = max(min(qj_two[0], qj_two[1]), min(qj_one[0], qj_one[1]))
        if _max >= _min:
            return {"max": _max, "min": _min}
        return None

    def _xd_qk_num(self, klines) -> int:
        """K线序列内缺口数量（官方 _qk_num）"""
        num = 0
        for i in range(len(klines) - 1):
            k1, k2 = klines[i], klines[i + 1]
            if self._xd_cross_qujian([k1.h, k1.l], [k2.h, k2.l]) is None:
                num += 1
        return num

    def _xd_line_ukey(self, _l) -> str:
        """线唯一键（官方 _line_ukey）"""
        ukey = (
            f"{_l.index}_{_l.start.k.date}_{_l.end.k.date}_{_l.start.val}_{_l.end.val}_"
            f"{_l.start.index}_{_l.end.index}_{_l.start.done}_{_l.end.done}_{_l.is_done()}"
        )
        if isinstance(_l, XD):
            ukey += f"__start_line__{self._xd_line_ukey(_l.start_line)}"
            ukey += f"__end_line__{self._xd_line_ukey(_l.end_line)}"
            ukey += f"__xl_ding__{self._xd_line_ukey(_l.ding_fx.xl.pre_line)}"
            ukey += f"__xl_di__{self._xd_line_ukey(_l.di_fx.xl.pre_line)}"
        return ukey

    def _xd_line_qj(self, line, qj_type):
        """线区间（官方 _line_qj）"""
        fx_qj = self._config.get("fx_qj", "fx_qj_k")
        fx_qy = self._config.get("fx_qy", "fx_qy_three")
        if qj_type in ("bi_qj_dd", "xd_qj_dd", "zsd_qj_dd"):
            return [line.ding_high(), line.di_low()]
        if qj_type in ("bi_qj_ck", "xd_qj_ck", "zsd_qj_ck"):
            return [
                max(line.start.high(fx_qj, fx_qy), line.end.high(fx_qj, fx_qy)),
                min(line.start.low(fx_qj, fx_qy), line.end.low(fx_qj, fx_qy)),
            ]
        if qj_type in ("bi_qj_k", "xd_qj_k", "zsd_qj_k"):
            return [
                max(line.start.k.h, line.end.k.h),
                min(line.start.k.l, line.end.k.l),
            ]
        raise Exception(f"区间类型错误 {qj_type}")

    def _xd_line_zs_hl(self, _l):
        """中枢用线区间（官方 _line_zs_hl）"""
        fx_qj = self._config.get("fx_qj", "fx_qj_k")
        fx_qy = self._config.get("fx_qy", "fx_qy_three")
        zs_qj = self._config.get("zs_qj", "zs_qj_dd")
        if zs_qj == "zs_qj_dd":
            return [_l.ding_high(), _l.di_low()]
        if zs_qj == "zs_qj_ck":
            return [
                max(_l.start.high(fx_qj, fx_qy), _l.end.high(fx_qj, fx_qy)),
                min(_l.start.low(fx_qj, fx_qy), _l.end.low(fx_qj, fx_qy)),
            ]
        return [max(_l.start.k.h, _l.end.k.h), min(_l.start.k.l, _l.end.k.l)]

    def _xd_process_line_hl(self, line, line_type="bi"):
        """处理并计算线（笔、线段）实际高低点（官方 _process_line_hl）"""
        if line_type == "bi":
            qj = self._xd_line_qj(line, self._config.get("bi_qj", "bi_qj_dd"))
        elif line_type == "xd":
            qj = self._xd_line_qj(line, self._config.get("xd_qj", "xd_qj_dd"))
        elif line_type in ("zsd", "qsd"):
            qj = self._xd_line_qj(line, self._config.get("zsd_qj", "zsd_qj_dd"))
        else:
            raise Exception(f"line_type 错误 {line_type}")
        line.high = qj[0]
        line.low = qj[1]
        if isinstance(line, XD):
            line.start = line.start_line.start
            line.end = line.end_line.end
        zs_hl = self._xd_line_zs_hl(line)
        line.zs_high = zs_hl[0]
        line.zs_low = zs_hl[1]
        return True

    def _xd_line_to_tzxl(self, base_lines, bh_direction, _l):
        """线转特征序列元素（官方 _xd_line_to_tzxl）"""
        return TZXL(bh_direction, _l, base_lines[_l.index - 1], False, True)

    def _xd_get_up_line_next_line(self, base_lines, up_line, is_next_line=True):
        """获取 up_line 之后的下一条线（官方 _xd_get_up_line_next_line）：
        is_next_line=True 时若首元素与线段同向则删除，False 时不删除"""
        if up_line.type == "up":
            if is_next_line:
                v211 = base_lines[up_line.ding_fx.xl.pre_line.index + 1:]
                if len(v211) == 0:
                    return []
                if v211[0].type == "up":
                    del v211[0]
                return v211
            v211 = base_lines[up_line.di_fx.xl.pre_line.index + 1:]
            if len(v211) == 0:
                return []
            return v211
        if is_next_line:
            v211 = base_lines[up_line.di_fx.xl.pre_line.index + 1:]
            if len(v211) == 0:
                return []
            if v211[0].type == "down":
                del v211[0]
            return v211
        v211 = base_lines[up_line.ding_fx.xl.pre_line.index + 1:]
        if len(v211) == 0:
            return []
        return v211

    @staticmethod
    def _xd_done_pre_xd(up_lines):
        """将 up_lines 中未完成的线段全部标记完成（官方 _xd_done_pre_xd）"""
        for up_line in up_lines:
            if up_line.done is False:
                up_line.done = True
        return True

    def _xd_cal_line_xlfx(self, lines, fx_type="ding", bh_type="no_bh",
                          no_done_fx=False, three_fx=False):
        """计算线的序列分型（官方 _xd_cal_line_xlfx）：返回 (xls, fxs)"""
        if len(lines) == 0:
            return [], []
        # 目标线类型：ding 分型看 down 线，di 分型看 up 线
        target = "up" if fx_type == "ding" else "down"
        xls = []
        for i in range(len(lines)):
            line = lines[i]
            if (fx_type == "ding" and line.type == "down") or \
                    (fx_type == "di" and line.type == "up"):
                pre_line = lines[i - 1] if i > 0 else line
                xl = TZXL(target, line, pre_line, False, True)
                if len(xls) == 0:
                    xls.append(xl)
                    continue
                pre_xl = xls[-1]
                # 包含处理：更新 pre 对象并保留
                if pre_xl.max >= xl.max and pre_xl.min <= xl.min:
                    # pre 包含 cur：合并到 pre（保留 pre 对象）
                    if target == "up":
                        if xl.max >= pre_xl.max:
                            pre_xl.line = xl.line
                            pre_xl.pre_line = xl.pre_line
                    else:
                        if xl.min <= pre_xl.min:
                            pre_xl.line = xl.line
                            pre_xl.pre_line = xl.pre_line
                    pre_xl.lines.append(line)
                    pre_xl.line_bad = xl.line_bad
                    pre_xl.update_maxmin()
                elif pre_xl.max <= xl.max and pre_xl.min >= xl.min:
                    # cur 包含 pre
                    if bh_type == "no_bh":
                        xl.line_bad = True
                        xls.append(xl)
                    else:  # bh：合并到 pre（保留 pre 对象）
                        if target == "up":
                            if xl.max >= pre_xl.max:
                                pre_xl.line = xl.line
                            if xl.max > pre_xl.max:
                                pre_xl.pre_line = xl.pre_line
                        else:
                            if xl.min <= pre_xl.min:
                                pre_xl.line = xl.line
                            if xl.min < pre_xl.min:
                                pre_xl.pre_line = xl.pre_line
                        pre_xl.lines.append(line)
                        pre_xl.line_bad = xl.line_bad
                        pre_xl.update_maxmin()
                else:
                    xls.append(xl)
        if len(xls) == 0:
            return [], []
        # 特征序列分型
        start_val = lines[0].start.val
        fxs = []
        v269 = []
        v270 = xls[0].max
        v271 = xls[0].min
        for i in range(1, len(xls)):
            pre_xl = xls[i - 1]
            now_xl = xls[i]
            v270 = max(v270, now_xl.max)
            v271 = min(v271, now_xl.min)
            if len(xls) > i + 1:
                next_xl = xls[i + 1]
            else:
                next_xl = None
                # 最后元素：no_done_fx 且 now_xl 是累积极值时才生成 done=False 分型
                if not no_done_fx:
                    continue
                if fx_type == "ding" and now_xl.max == v270:
                    pass
                elif fx_type == "di" and now_xl.min == v271:
                    pass
                else:
                    continue
            three = [pre_xl, now_xl, next_xl]
            if fx_type == "ding":
                if pre_xl.max <= now_xl.max and (next_xl is None or now_xl.max >= next_xl.max):
                    # 顶分型：前面所有元素 max 小于当前 min → 缺口
                    v276 = max(x.max for x in xls[:i])
                    v277 = v276 < now_xl.min
                    xlfx = XLFX("ding", now_xl, three, next_xl is not None)
                    xlfx.qk = v277
                    xlfx.bh_type = bh_type
                    v279 = next_xl if next_xl is not None else now_xl
                    xlfx.is_line_bad = min(x.low for x in v279.lines) < start_val
                    fxs.append(xlfx)
                    v269.append(xlfx)
            else:
                if pre_xl.min >= now_xl.min and (next_xl is None or now_xl.min <= next_xl.min):
                    # 底分型：前面所有元素 min 大于当前 max → 缺口
                    v281 = min(x.min for x in xls[:i])
                    v277 = v281 > now_xl.max
                    xlfx = XLFX("di", now_xl, three, next_xl is not None)
                    xlfx.qk = v277
                    xlfx.bh_type = bh_type
                    v279 = next_xl if next_xl is not None else now_xl
                    xlfx.is_line_bad = min(x.low for x in v279.lines) > start_val
                    fxs.append(xlfx)
                    v269.append(xlfx)
        # 主循环无分型时：three_fx 的 3 根线单元素特例
        if len(v269) == 0:
            if three_fx and len(lines) == 3 and len(xls) == 1:
                if lines[0].type == "up":
                    cond = lines[2].high == max(l.high for l in lines)
                else:
                    cond = lines[2].low == min(l.low for l in lines)
                if cond:
                    xls[0].pre_line = lines[2]
                    xlfx = XLFX(fx_type, xls[0], [xls[0]], False)
                    xlfx.qk = False
                    xlfx.bh_type = bh_type
                    fxs.append(xlfx)
        # 最后元素方向与分型目标相反且为区间最高/低点时，生成 done=False 分型
        if no_done_fx and len(lines) > 3:
            v283 = max(l.high for l in lines[1:])
            v284 = min(l.low for l in lines[1:])
            if fx_type == "ding":
                if lines[-1].type == "up" and lines[-1].high == v283:
                    v285 = TZXL("up", lines[-1], lines[-1], False, False)
                    xlfx = XLFX("ding", v285, [v285], False)
                    xlfx.qk = False
                    xlfx.bh_type = bh_type
                    fxs.append(xlfx)
            else:
                if lines[-1].type == "down" and lines[-1].low == v284:
                    v285 = TZXL("down", lines[-1], lines[-1], False, False)
                    xlfx = XLFX("di", v285, [v285], False)
                    xlfx.qk = False
                    xlfx.bh_type = bh_type
                    fxs.append(xlfx)
        return xls, fxs

    def _xd_get_next_tzfx(self, dings, dis, find_type):
        """找下一个特征分型（官方 _xd_get_next_tzfx）"""
        if find_type == "ding":
            if len(dings) == 0:
                return None
            dings = sorted(dings, key=lambda x: x.high, reverse=True)
            if len(dis) == 0:
                return dings[0]
            dis = sorted(dis, key=lambda x: x.xl.pre_line.index, reverse=True)
            for i in range(len(dings)):
                v61 = dings[i]
                v221 = dings[i + 1] if i + 1 < len(dings) else None
                v222 = True
                for v62 in dis:
                    if v62.xl.pre_line.index < v61.xl.pre_line.index:
                        if v61.xl.pre_line.index - v62.xl.pre_line.index >= 2:
                            if v61.high > v62.low:
                                if v221 is not None:
                                    if v221.xl.pre_line.index < v62.xl.pre_line.index:
                                        if v221.high > v62.low:
                                            if v62.xl.pre_line.index - v221.xl.pre_line.index >= 2:
                                                v222 = False
                                else:
                                    v222 = False
                if v222:
                    return v61
            return dings[0]
        # find_type == 'di'  # noqa: E501
        if len(dis) == 0:
            return None
        dis = sorted(dis, key=lambda x: x.low)
        if len(dings) == 0:
            return dis[0]
        dings = sorted(dings, key=lambda x: x.xl.pre_line.index, reverse=True)
        for i in range(len(dis)):
            v62 = dis[i]
            v223 = dis[i + 1] if i + 1 < len(dis) else None
            v222 = True
            for v61 in dings:
                if v61.xl.pre_line.index < v62.xl.pre_line.index:
                    if v62.xl.pre_line.index - v61.xl.pre_line.index >= 2:
                        if v61.high > v62.low:
                            if v223 is not None:
                                if v223.xl.pre_line.index < v61.xl.pre_line.index:
                                    if v223.low < v61.high:
                                        if v61.xl.pre_line.index - v223.xl.pre_line.index >= 2:
                                            v222 = False
                            else:
                                v222 = False
            if v222:
                return v62
        return dis[0]

    def _xd_get_up_line_tzxl_info(self, base_lines, up_lines, cal_type):
        """计算线段后的特征序列顶底分型（官方 _xd_get_up_line_tzxl_info）"""
        if len(up_lines) == 0:
            v171 = base_lines
            v172 = base_lines
        else:
            v64 = up_lines[-1]
            v171 = self._xd_get_up_line_next_line(base_lines, v64)
            v172 = self._xd_get_up_line_next_line(base_lines, v64, False)
        result = {"next_base_lines": v171, "line_base_lines": v172}
        if "di" in cal_type:
            v82, v83 = self._xd_cal_line_xlfx(v171, "di", "no_bh", True, True)
        else:
            v82, v83 = [], []
        if "bh_di" in cal_type:
            v90, v91 = self._xd_cal_line_xlfx(v171, "di", "bh", False, False)
        else:
            v90, v91 = [], []
        if "ding" in cal_type:
            v84, v85 = self._xd_cal_line_xlfx(v171, "ding", "no_bh", True, True)
        else:
            v84, v85 = [], []
        if "bh_ding" in cal_type:
            v92, v93 = self._xd_cal_line_xlfx(v171, "ding", "bh", False, False)
        else:
            v92, v93 = [], []
        if "line_di" in cal_type:
            v86, v87 = self._xd_cal_line_xlfx(v172, "di", "no_bh", True, True)
        else:
            v86, v87 = [], []
        if "bh_line_di" in cal_type:
            v94, v95 = self._xd_cal_line_xlfx(v172, "di", "bh", False, False)
        else:
            v94, v95 = [], []
        if "line_ding" in cal_type:
            v88, v89 = self._xd_cal_line_xlfx(v172, "ding", "no_bh", True, True)
        else:
            v88, v89 = [], []
        if "bh_line_ding" in cal_type:
            v96, v97 = self._xd_cal_line_xlfx(v172, "ding", "bh", False, False)
        else:
            v96, v97 = [], []
        result.update({
            "di": {"xls": v82, "fxs": v83},
            "bh_di": {"xls": v90, "fxs": v91},
            "ding": {"xls": v84, "fxs": v85},
            "bh_ding": {"xls": v92, "fxs": v93},
            "line_di": {"xls": v86, "fxs": v87},
            "bh_line_di": {"xls": v94, "fxs": v95},
            "line_ding": {"xls": v88, "fxs": v89},
            "bh_line_ding": {"xls": v96, "fxs": v97},
        })
        return result

    def _xd_line_get_zs_hl(self, _l):
        """线中枢区间（官方 _line_get_zs_hl）"""
        return [_l.zs_high, _l.zs_low]

    def _xd_create_zs(self, zs_type, zs, lines, max_line_num=999):
        """创建中枢（官方 create_zs 完整反编译，仅供线段合法性检查用）"""
        if len(lines) <= 3:
            return None
        v104 = []
        v105 = False
        v106 = self._xd_cross_qujian(
            self._xd_line_get_zs_hl(lines[1]), self._xd_line_get_zs_hl(lines[2]))
        if v106 is None:
            return None
        v106 = self._xd_cross_qujian(
            [v106["max"], v106["min"]], self._xd_line_get_zs_hl(lines[3]))
        if v106 is None:
            return None
        for v107 in lines:
            v108 = self._xd_line_get_zs_hl(v107)
            v109 = self._xd_cross_qujian([v106["max"], v106["min"]], v108)
            if v109:
                v104.append(v107)
                if self._config.get("zs_cd", "zs_cd_three") == "zs_cd_more":
                    v106 = v109
                if len(v104) >= max_line_num:
                    v105 = True
                    break
            else:
                v105 = True
                break
        if len(v104) < 4:
            return None
        v110 = max(self._xd_line_get_zs_hl(l)[0] for l in v104)
        v111 = min(self._xd_line_get_zs_hl(l)[1] for l in v104)
        v112 = v104[-1]
        v113 = self._xd_line_get_zs_hl(v112)
        v114 = False
        if v113[0] == v110 or v113[1] == v111:
            v114 = True
        if zs is None:
            zs = ZS(zs_type, v104[1].start, _type="zd")
        zs.start = v104[1].start
        zs.done = v105
        zs.lines = v104
        zs.zg = v106["max"]
        zs.zd = v106["min"]
        zs.line_num = len(zs.lines)
        zs.level = round(max(1, zs.line_num / 9), 2)
        if v105 or v114:
            if len(zs.lines) == 4:
                zs.end = v104[-1].end
            else:
                zs.end = v104[-2].end
            zs.gg = max(self._xd_line_get_zs_hl(l)[0] for l in v104[1:-1])
            zs.dd = min(self._xd_line_get_zs_hl(l)[1] for l in v104[1:-1])
        else:
            zs.end = v104[-1].end
            zs.gg = max(self._xd_line_get_zs_hl(l)[0] for l in v104[1:])
            zs.dd = min(self._xd_line_get_zs_hl(l)[1] for l in v104[1:])
        # 中枢方向：首尾线同向且满足位置关系才设方向，否则 zd
        if zs.lines[0].type == zs.lines[-1].type:
            v115 = self._xd_line_get_zs_hl(zs.lines[0])
            v116 = self._xd_line_get_zs_hl(zs.lines[-1])
            if zs.lines[0].type == "up":
                if v115[1] <= zs.dd and v116[0] >= zs.gg:
                    zs.type = zs.lines[0].type
                else:
                    zs.type = "zd"
            elif zs.lines[0].type == "down":
                if v115[0] >= zs.gg and v116[1] <= zs.dd:
                    zs.type = zs.lines[0].type
                else:
                    zs.type = "zd"
        else:
            zs.type = "zd"
        return zs

    def _xd_create_dn_zs(self, line_type, lines, max_line_num=999):
        """创建段内中枢（官方 create_dn_zs：lines[i:] 后缀循环）"""
        v7 = []
        i = 0
        while i < len(lines):
            v118 = lines[i:]
            if len(v118) == 0:
                break
            v119 = self._xd_create_zs(line_type, None, v118, max_line_num=max_line_num)
            if v119 is None:
                i += 1
                continue
            v7.append(v119)
            i += max(len(v119.lines) - 1, 1)
        return v7

    def _xd_zss_is_qs(self, one_zs, two_zs):
        """中枢趋势判断（官方 zss_is_qs）"""
        if one_zs.lines[-1].type != two_zs.lines[-1].type:
            return None
        if self._config.get("judge_zs_qs_level"):
            if one_zs.level != two_zs.level:
                return None
        if one_zs.zg < two_zs.zd:
            v147 = "up"
        elif one_zs.zd > two_zs.zg:
            v147 = "down"
        else:
            return None
        wzgx = self._config.get("zs_wzgx", "zs_wzgx_gd")
        if wzgx == "zs_wzgx_zgd":
            if v147 == "up" and two_zs.zd <= one_zs.zg:
                return None
            if v147 == "down" and two_zs.zg >= one_zs.zd:
                return None
        elif wzgx == "zs_wzgx_zggdd":
            if v147 == "up" and two_zs.zd <= one_zs.gg:
                return None
            if v147 == "down" and two_zs.zg >= one_zs.dd:
                return None
        elif wzgx == "zs_wzgx_gd":
            if v147 == "up" and two_zs.dd <= one_zs.gg:
                return None
            if v147 == "down" and two_zs.gg >= one_zs.dd:
                return None
        else:
            raise Exception("中枢类型配置错误")
        return v147

    def _xd_check_xd_is_ok(self, base_lines, up_line, lines):
        """检查给定的线列表能否组成线段（官方 _xd_check_xd_is_ok）"""
        if len(lines) in (1, 3, 5):
            return True, [], [], ""
        if len(lines) % 2 == 0:
            return False, [], [], ""
        v7 = self._xd_create_dn_zs("bi", lines)
        v200 = []
        v201 = []
        if self._cfg_bool("xd_allow_split_zs_more_line", True):
            v202 = max(self._config.get("xd_zs_max_lines_split", 11), 9)
            for zs in v7:
                if len(zs.lines) >= v202:
                    v200.append(f"段内中枢线段超过{v202}")
                    v201.extend(zs.lines)
        if self._cfg_bool("xd_allow_split_zs_no_direction", True):
            for i in range(1, len(v7)):
                v203 = v7[i - 1]
                v204 = v7[i]
                # 后中枢区间完全低于/高于前中枢（zg/zd 不重叠反向）→ 段内不同向中枢拆分
                if up_line.type == "up" and v204.zg < v203.zd:
                    v200.append("段内不同向中枢拆分")
                    v201.extend(v203.lines)
                    v201.extend(v204.lines)
                elif up_line.type == "down" and v204.zd > v203.zg:
                    v200.append("段内不同向中枢拆分")
                    v201.extend(v203.lines)
                    v201.extend(v204.lines)
        if self._cfg_bool("xd_allow_split_zs_kz", False):
            for i in range(1, len(v7)):
                v203 = v7[i - 1]
                v204 = v7[i]
                if self._xd_zss_is_qs(v203, v204) is not None:
                    continue
                v200.append("中枢扩展")
                v201.extend(v203.lines)
                v201.extend(v204.lines)
        if self._cfg_bool("xd_allow_split_no_highlow", True):
            if len(lines) >= 9:
                v205 = max(l.high for l in lines)
                v206 = min(l.low for l in lines)
                # 线段的起始/结束分型是否为最高最低（非标准线段）
                if up_line.type == "up":
                    cond = up_line.start.val != v206 or up_line.end.val != v205
                else:
                    cond = up_line.start.val != v205 or up_line.end.val != v206
                if cond:
                    v200.append("非标准线段（起始非最高最低）")
                    v201.extend(lines)
        if len(v200) == 0:
            return True, [], [], ""
        v201 = sorted(set(v201), key=lambda l: l.index)
        v208 = "/".join(sorted(set(v200), reverse=False))
        # 返回：up 线（high 降序），down 线（low 升序），原因
        return False, sorted([l for l in v201 if l.type == "up"],
                             key=lambda l: l.high, reverse=True), \
                  sorted([l for l in v201 if l.type == "down"],
                         key=lambda l: l.low), v208

    def _xd_add_up_line(self, base_line_type, base_lines, up_lines, default_zs_type,
                        up_line_type, up_line, tzxlfx, tzxls, is_split,
                        not_del=False, not_yx=False):
        """新增一个线段（官方 _xd_add_up_line）"""
        if tzxlfx is None:
            return False
        if up_lines[-1].index != up_line.index:
            raise Exception("up_lines 最后一个与 up_line 不一致")
        if up_line.end_line.index >= base_lines[-1].index:
            return False
        v173 = base_lines[up_line.end_line.index + 1]
        v174 = tzxlfx.xl.pre_line
        if v174.index < v173.index:
            return False
        v175 = XD(
            v173.start, v174.end, v173, v174,
            "up" if tzxlfx.type == "ding" else "down",
            tzxlfx if tzxlfx.type == "ding" else up_line.ding_fx,
            up_line.di_fx if tzxlfx.type == "ding" else tzxlfx,
            up_line.index + 1,
            default_zs_type,
        )
        v175.is_split = is_split
        v175.tzxls = tzxls
        v175.done = tzxlfx.done and tzxlfx.qk is False
        v175.not_del = not_del
        v175.not_yx = not_yx
        self._xd_process_line_hl(v175, up_line_type)
        if v175.end.index <= v175.start.index:
            raise Exception("线段 end 不大于 start")
        if v175.high < v175.low:
            return False
        up_lines.append(v175)
        # 中枢与买卖点在 process_klines 流程中于线段之后统一计算
        self._xd_check_and_split_up_line(base_line_type, base_lines, up_lines,
                                         default_zs_type, up_line_type, v175)
        return v175

    def _xd_update_tzfx(self, base_line_type, base_lines, up_lines, up_line_type,
                        default_zs_type, up_line, tzxls, tzxlfx, is_split):
        """更新线段的特征序列对象（官方 _xd_update_tzfx）"""
        v173 = up_line.start_line
        v174 = tzxlfx.xl.pre_line
        if tzxlfx.done is False:
            if tzxlfx.type == "ding":
                v176 = [l for l in base_lines[v174.index:]
                        if l.index >= v174.index and l.type == "up" and l.high >= v173.low]
                v176 = sorted(v176, key=lambda l: l.high, reverse=True)
            else:
                v176 = [l for l in base_lines[v174.index:]
                        if l.index >= v174.index and l.type == "down" and l.low <= v173.high]
                v176 = sorted(v176, key=lambda l: l.low)
            v174 = v176[0]
        if v174.index < v173.index:
            raise Exception("特征序列 pre_line 在 start_line 之前")
        if up_line.type == "up" and v174.high < v173.low:
            raise Exception("up 线段特征序列 high 小于 start_line.low")
        if up_line.type == "down" and v174.low > v173.high:
            raise Exception("down 线段特征序列 low 大于 start_line.high")
        up_line.end_line = v174
        up_line.end = v174.end
        if up_line.type == "up":
            up_line.ding_fx = tzxlfx
        else:
            up_line.di_fx = tzxlfx
        up_line.tzxls = tzxls
        up_line.done = tzxlfx.done and tzxlfx.qk is False
        up_line.is_split = is_split
        self._xd_process_line_hl(up_line, up_line_type)
        # 中枢与买卖点在 process_klines 流程中于线段之后统一计算
        if up_line.start_line.type != up_line.end_line.type:
            raise Exception("start_line 与 end_line 类型不一致")
        self._xd_check_and_split_up_line(base_line_type, base_lines, up_lines,
                                         default_zs_type, up_line_type, up_line)
        return up_line

    def _xd_split_optimal_hl_ll(self, base_lines, split_up_line, line_ups, line_downs):
        """线段查找最优分割线（官方 _xd_split_optimal_hl_ll）"""
        if not (len(line_downs) >= 3 or len(line_ups) >= 3):
            return (None, None)
        v212 = base_lines[split_up_line.start_line.index: split_up_line.end_line.index + 1]
        v213 = max(l.high for l in v212)
        v214 = min(l.low for l in v212)
        if split_up_line.high != v213 or split_up_line.low != v214:
            if split_up_line.type == "up":
                for v182 in line_downs:
                    for v181 in line_ups:
                        if v182.index > v181.index and v182.end.val < v181.end.val:
                            return (v181, v182)
            elif split_up_line.type == "down":
                for v181 in line_ups:
                    for v182 in line_downs:
                        if v181.index > v182.index and v181.end.val > v182.end.val:
                            return (v181, v182)
            return (None, None)

        def diff_val(hl, ll):
            v217 = 0
            if split_up_line.type == "up":
                v218 = base_lines[split_up_line.start_line.index: hl.index + 1]
                v219 = base_lines[hl.index + 1: ll.index + 1]
                v220 = base_lines[ll.index + 1: split_up_line.end_line.index + 1]
                v217 += v218[0].low - min(l.low for l in v218)
                v217 += max(l.high for l in v218) - v218[-1].high
                v217 += max(l.high for l in v219) - v219[0].high
                v217 += v219[-1].low - min(l.low for l in v219)
                v217 += v220[0].low - min(l.low for l in v220)
                v217 += max(l.high for l in v220) - v220[-1].high
            else:
                v218 = base_lines[split_up_line.start_line.index: ll.index + 1]
                v219 = base_lines[ll.index + 1: hl.index + 1]
                v220 = base_lines[hl.index + 1: split_up_line.end_line.index + 1]
                v217 += max(l.high for l in v218) - v218[0].high
                v217 += v218[-1].low - min(l.low for l in v218)
                v217 += v219[0].low - min(l.low for l in v219)
                v217 += max(l.high for l in v219) - v219[-1].high
                v217 += max(l.high for l in v220) - v220[0].high
                v217 += v220[-1].low - min(l.low for l in v220)
            return v217

        v215 = []
        if split_up_line.type == "up":
            for v182 in line_downs:
                for v181 in line_ups:
                    if v182.index - v181.index >= 2 \
                            and v181.index - split_up_line.start_line.index >= 2 \
                            and split_up_line.end_line.index - v182.index >= 2 \
                            and v182.end.val < v181.end.val:
                        v215.append({"hl": v181, "ll": v182,
                                     "diff_val": diff_val(v181, v182)})
        elif split_up_line.type == "down":
            for v181 in line_ups:
                for v182 in line_downs:
                    if v181.index - v182.index >= 2 \
                            and v182.index - split_up_line.start_line.index >= 2 \
                            and split_up_line.end_line.index - v181.index >= 2 \
                            and v181.end.val > v182.end.val:
                        v215.append({"hl": v181, "ll": v182,
                                     "diff_val": diff_val(v181, v182)})
        if len(v215) == 0:
            return (None, None)
        v215 = sorted(v215, key=lambda x: x["diff_val"])
        return (v215[0]["hl"], v215[0]["ll"])

    def _xd_check_and_split_up_line(self, base_line_type, base_lines, up_lines,
                                    default_zs_type, up_line_type, up_line):
        """检查并分割线段（官方 _xd_check_and_split_up_line）"""
        if len(up_lines) <= 1:
            return False
        v177, v178, v179, v180 = self._xd_check_xd_is_ok(
            base_lines, up_line,
            base_lines[up_line.start_line.index: up_line.end_line.index + 1])
        if v177:
            return False
        v181, v182 = self._xd_split_optimal_hl_ll(base_lines, up_line, v178, v179)
        if v181 is None or v182 is None:
            return False
        del up_lines[-1]
        up_lines[-1].not_del = True
        up_lines[-1].not_yx = True
        self._xd_done_pre_xd(up_lines)
        if up_line.type == "up":
            v183 = self._xd_line_to_tzxl(base_lines, "up", base_lines[v181.index - 1])
            v184 = self._xd_line_to_tzxl(base_lines, "up", base_lines[v181.index + 1])
            v185 = XLFX("ding", v184, [v183, v184, None], True)
            v185.bh_type = up_line.ding_fx.bh_type
            v186 = self._xd_add_up_line(base_line_type, base_lines, up_lines,
                                        default_zs_type, up_line_type,
                                        up_lines[-1], v185, [v183, v184, None],
                                        v180, False, False)
            if v186 is False:
                return True
            if up_lines[-1].type != "up":
                return True
            v187 = base_lines[up_lines[-1].end_line.index + 1:]
            v188, v189 = self._xd_cal_line_xlfx(v187, "di", "no_bh", True, True)
            if len(v189) > 0 and v189[0].xl.pre_line.low <= v182.low:
                v190 = v189[0]
                v191 = v188
            else:
                v192 = self._xd_line_to_tzxl(base_lines, "down", base_lines[v182.index - 1])
                v193 = self._xd_line_to_tzxl(base_lines, "down", base_lines[v182.index + 1])
                v191 = [v192, v193, None]
                v190 = XLFX("di", v193, v191, False)
                v190.bh_type = up_line.ding_fx.bh_type
            v194 = base_lines[v190.xl.pre_line.index + 1:]
            v195, v196 = self._xd_cal_line_xlfx(v194, "ding", "no_bh", True, True)
            v197 = False
            if len(v196) > 0 and v196[0].xl.pre_line.high == min(l.high for l in v194):
                v190.done = True
                v197 = True
            self._xd_add_up_line(base_line_type, base_lines, up_lines,
                                 default_zs_type, up_line_type,
                                 up_lines[-1], v190, v191, v180, False, v197)
        elif up_line.type == "down":
            v192 = self._xd_line_to_tzxl(base_lines, "down", base_lines[v182.index - 1])
            v193 = self._xd_line_to_tzxl(base_lines, "down", base_lines[v182.index + 1])
            v190 = XLFX("di", v193, [v192, v193, None], True)
            v190.bh_type = up_line.di_fx.bh_type
            v186 = self._xd_add_up_line(base_line_type, base_lines, up_lines,
                                        default_zs_type, up_line_type,
                                        up_lines[-1], v190, [v192, v193, None],
                                        v180, False, False)
            if v186 is False:
                return True
            if up_lines[-1].type != "down":
                return True
            v187 = base_lines[up_lines[-1].end_line.index + 1:]
            v188, v189 = self._xd_cal_line_xlfx(v187, "ding", "no_bh", True, True)
            if len(v189) > 0 and v189[0].xl.pre_line.high >= v181.high:
                v185 = v189[0]
                v199 = v188
            else:
                v183 = self._xd_line_to_tzxl(base_lines, "up", base_lines[v181.index - 1])
                v184 = self._xd_line_to_tzxl(base_lines, "up", base_lines[v181.index + 1])
                v199 = [v183, v184, None]
                v185 = XLFX("ding", v184, v199, False)
                v185.bh_type = up_line.di_fx.bh_type
            v194 = base_lines[v185.xl.pre_line.index + 1:]
            v195, v196 = self._xd_cal_line_xlfx(v194, "di", "no_bh", True, True)
            v197 = False
            if len(v196) > 0 and v196[0].xl.pre_line.low == min(l.low for l in v194):
                v190.done = True
                v197 = True
            self._xd_add_up_line(base_line_type, base_lines, up_lines,
                                 default_zs_type, up_line_type,
                                 up_lines[-1], v185, v199, v180, not_yx=v197)
        return True

    def _xd_process_up_line(self, base_line_type):
        """线段增量计算主流程（官方 process_up_line）"""
        if base_line_type == "bi":
            v54, v55, v56 = self._xds, "xd", self._bis
            v57 = self._xd_default_zs_type()
        else:
            raise Exception(f"base_line_type 错误 {base_line_type}")
        if len(v56) < 3:
            return False
        if len(v54) == 0:
            # 首线段：从特征序列分型创建
            v58 = self._xd_get_up_line_tzxl_info(v56, [], cal_type=["di", "ding"])
            v59 = sorted(v58["di"]["fxs"], key=lambda f: f.low)
            v60 = sorted(v58["ding"]["fxs"], key=lambda f: f.high, reverse=True)
            for v61 in v60:
                for v62 in v59:
                    if v61.high >= v62.low:
                        if abs(v61.xl.pre_line.index - v62.xl.pre_line.index) >= 2:
                            if v61.xl.pre_line.index > v62.xl.pre_line.index:
                                v63 = XD(v62.xl.line.start, v61.xl.pre_line.end,
                                         v62.xl.line, v61.xl.pre_line, "up",
                                         v61, v62, 0, v57)
                                v63.done = v61.done is True
                                v63.tzxls = v58["ding"]["xls"]
                                v54.append(v63)
                                return True
                            v63 = XD(v61.xl.line.start, v62.xl.pre_line.end,
                                     v61.xl.line, v62.xl.pre_line, "down",
                                     v61, v62, 0, v57)
                            v63.done = v62.done is True
                            v63.tzxls = v58["di"]["xls"]
                            v54.append(v63)
                            return True
        if len(v54) == 0:
            return False
        self._xd_process_line_hl(v54[-1], v55)
        v64 = v54[-1]
        # 优化检查：状态无变化则跳过
        if self._config.get("__cal_xd_youhua", "1"):
            if v64.end_line.index <= v56[-1].index and \
                    self._xd_line_ukey(v64.end_line) == self._xd_line_ukey(v56[v64.end_line.index]):
                v65 = self._xd_get_up_line_tzxl_info(
                    v56, v54, cal_type=["di", "ding", "line_di", "line_ding"])
                v66 = False
                if len(v65["di"]["fxs"]) != 0 or len(v65["ding"]["fxs"]) != 0:
                    v66 = True
                if len(v65["line_ding"]["fxs"]) > 0:
                    if v64.type == "up" and str(v64.ding_fx) != str(v65["line_ding"]["fxs"][-1]):
                        v66 = True
                if len(v65["line_di"]["fxs"]) > 0:
                    if v64.type == "down" and str(v64.di_fx) != str(v65["line_di"]["fxs"][-1]):
                        v66 = True
                if v66 is False:
                    return False
        # 删除失效的最后线段
        while True:
            if len(v54) == 0:
                break
            v64 = v54[-1]
            if v64.not_del:
                break
            if v64.is_done() is False and v64.is_qk() is False:
                del v54[-1]
                continue
            if v64.is_split != "":
                del v54[-1]
                continue
            if v64.end_line.index > v56[-1].index:
                del v54[-1]
                continue
            if self._xd_line_ukey(v64.end_line) != self._xd_line_ukey(v56[v64.end_line.index]):
                del v54[-1]
                continue
            if v64.ding_fx.get_last_xl().line.index > v56[-1].index:
                del v54[-1]
                continue
            if v64.di_fx.get_last_xl().line.index > v56[-1].index:
                del v54[-1]
                continue
            if v64.start.val != v56[v64.start_line.index].start.val:
                del v54[-1]
                continue
            if v64.end.val != v56[v64.end_line.index].end.val:
                del v54[-1]
                continue
            break
        if len(v54) == 0:
            return True
        # 主循环
        v46 = 0
        v67 = None
        while True:
            v46 += 1
            if v46 > 50:
                raise Exception(
                    f"{self._code}-{self._frequency} {base_line_type}，"
                    f"时间：{self._klines[-1].date}")
            if len(v54) == 0:
                break
            if len(v54) >= 2:
                if v54[-1].is_done():
                    self._xd_done_pre_xd(v54)
                if v54[-2].is_split != "" and v54[-2].is_done() is False:
                    v54[-2].done = True
            v64 = v54[-1]
            v64.start = v64.start_line.start
            v64.end = v64.end_line.end
            v69 = self._xd_line_ukey(v54[-1])
            # 未完成线段缺口确认
            for v70 in v54[::-1]:
                if v70.is_done():
                    continue
                if v70.type == "up" and v70.is_qk() and v70.is_done() is False:
                    _, v71 = self._xd_cal_line_xlfx(
                        self._xd_get_up_line_next_line(v56, v70), "di", "bh", False, False)
                    if len(v71) > 0:
                        v70.done = True
                elif v70.type == "down" and v70.is_qk() and v70.is_done() is False:
                    _, v72 = self._xd_cal_line_xlfx(
                        self._xd_get_up_line_next_line(v56, v70), "ding", "bh", False, False)
                    if len(v72) > 0:
                        v70.done = True
            if v69 != self._xd_line_ukey(v54[-1]):
                continue
            v64 = v54[-1]
            if v64.end_line.index > v56[-1].index or \
                    self._xd_line_ukey(v64.end_line) != self._xd_line_ukey(v56[v64.end_line.index]):
                del v54[-1]
                continue
            # 笔破坏检查
            if self._config.get("xd_allow_bi_pohuai", "yes") != "no":
                v73 = True
                if v64.end_line.index - v64.start_line.index <= 2 and len(v54) >= 2:
                    if v54[-2].is_qk() and v54[-1].is_done() is False:
                        v73 = False
                v74 = v56[v64.end_line.index + 1:]
                if v73:
                    if v56[-1].index >= v64.end_line.index + 1:
                        if v64.type == "up" and v74[0].end.val < v64.start.val:
                            v75 = self._xd_qk_num(
                                self._klines[v74[0].start.k.k_index:
                                             v74[0].end.k.k_index + 1]) > 0
                            if self._config.get("xd_allow_bi_pohuai") == "yes" or \
                                    (self._config.get("xd_allow_bi_pohuai") == "yes_qk" and v75):
                                self._xd_done_pre_xd(v54)
                                v58 = self._xd_get_up_line_tzxl_info(
                                    v56, v54, cal_type=["di", "ding"])
                                v76 = self._xd_get_next_tzfx(
                                    v58["ding"]["fxs"], v58["di"]["fxs"], "di")
                                if v76 is not None and v76.low <= v74[0].low:
                                    self._xd_add_up_line(
                                        base_line_type, v56, v54, v57, v55,
                                        v54[-1], v76, v58["di"]["xls"], "笔破坏")
                                else:
                                    v77 = TZXL("down", v74[0], v74[0], True, False)
                                    v78 = XLFX("di", v77, [v77, v77, None], False)
                                    v78.is_line_bad = True
                                    v79 = self._xd_add_up_line(
                                        base_line_type, v56, v54, v57, v55,
                                        v54[-1], v78, [v77], "笔破坏")
                                    if v79 is not False and v79.index == v54[-1].index:
                                        v58 = self._xd_get_up_line_tzxl_info(
                                            v56, v54, cal_type=["di", "ding"])
                                        if len(v58["ding"]["fxs"]) > 0 and \
                                                v58["ding"]["fxs"][0].done:
                                            v54[-1].done = True
                                            v54[-1].not_del = True
                                            v54[-1].not_yx = True
                                            v80 = self._xd_get_next_tzfx(
                                                v58["ding"]["fxs"], v58["di"]["fxs"], "ding")
                                            if v80 is not None:
                                                self._xd_add_up_line(
                                                    base_line_type, v56, v54, v57, v55,
                                                    v54[-1], v80, v58["ding"]["xls"],
                                                    "笔破坏")
                        elif v64.type == "down" and v74[0].end.val > v64.start.val:
                            v75 = self._xd_qk_num(
                                self._klines[v74[0].start.k.k_index:
                                             v74[0].end.k.k_index + 1]) > 0
                            if self._config.get("xd_allow_bi_pohuai") == "yes" or \
                                    (self._config.get("xd_allow_bi_pohuai") == "yes_qk" and v75):
                                self._xd_done_pre_xd(v54)
                                v58 = self._xd_get_up_line_tzxl_info(
                                    v56, v54, cal_type=["di", "ding"])
                                v80 = self._xd_get_next_tzfx(
                                    v58["ding"]["fxs"], v58["di"]["fxs"], "ding")
                                if v80 is not None and v80.high >= v74[0].high:
                                    self._xd_add_up_line(
                                        base_line_type, v56, v54, v57, v55,
                                        v54[-1], v80, v58["ding"]["xls"], "笔破坏")
                                else:
                                    v77 = TZXL("up", v74[0], v74[0], True, False)
                                    v81 = XLFX("ding", v77, [v77, v77, None], False)
                                    v81.is_line_bad = True
                                    v79 = self._xd_add_up_line(
                                        base_line_type, v56, v54, v57, v55,
                                        v54[-1], v81, [v77], "笔破坏")
                                    if v79 is not False and v79.index == v54[-1].index:
                                        v58 = self._xd_get_up_line_tzxl_info(
                                            v56, v54, cal_type=["di", "ding"])
                                        if len(v58["di"]["fxs"]) > 0 and \
                                                v58["di"]["fxs"][0].done:
                                            v54[-1].done = True
                                            v54[-1].not_del = True
                                            v54[-1].not_yx = True
                                            v76 = self._xd_get_next_tzfx(
                                                v58["ding"]["fxs"], v58["di"]["fxs"], "di")
                                            if v76 is not None:
                                                self._xd_add_up_line(
                                                    base_line_type, v56, v54, v57, v55,
                                                    v54[-1], v76, v58["di"]["xls"],
                                                    "笔破坏")
            if v69 != self._xd_line_ukey(v54[-1]):
                continue
            # 更新特征分型
            v65 = self._xd_get_up_line_tzxl_info(
                v56, v54,
                cal_type=["di", "ding", "line_di", "line_ding",
                          "bh_di", "bh_ding", "bh_line_di", "bh_line_ding"])
            v82, v83 = v65["di"]["xls"], v65["di"]["fxs"]
            v84, v85 = v65["ding"]["xls"], v65["ding"]["fxs"]
            v86, v87 = v65["line_di"]["xls"], v65["line_di"]["fxs"]
            v88, v89 = v65["line_ding"]["xls"], v65["line_ding"]["fxs"]
            v90, v91 = v65["bh_di"]["xls"], v65["bh_di"]["fxs"]
            v92, v93 = v65["bh_ding"]["xls"], v65["bh_ding"]["fxs"]
            v94, v95 = v65["bh_line_di"]["xls"], v65["bh_line_di"]["fxs"]
            v96, v97 = v65["bh_line_ding"]["xls"], v65["bh_line_ding"]["fxs"]
            # up 未完成线段的 ding_fx 更新
            if v64.type == "up" and v64.done is False:
                for v61 in v89:
                    if v61.xl.pre_line.index == v64.ding_fx.xl.pre_line.index:
                        v64.ding_fx = v61
                        v64.done = v61.qk is False and v61.done
            if v64.type == "down" and v64.done is False:
                for v62 in v87:
                    if v62.xl.pre_line.index == v64.di_fx.xl.pre_line.index:
                        v64.di_fx = v62
                        v64.done = v62.qk is False and v62.done
            if v69 != self._xd_line_ukey(v54[-1]):
                continue
            # 特征分型延伸
            v98 = self._xd_get_next_tzfx(v89, v83, "ding") if len(v89) > 0 else None
            if v64.type == "up" and v64.not_yx is False:
                if v98 is not None and \
                        v98.xl.pre_line.end.val > v64.ding_fx.xl.pre_line.end.val and \
                        v98.xl.pre_line.end.k.date > v64.ding_fx.xl.pre_line.end.k.date:
                    self._xd_update_tzfx(base_line_type, v56, v54, v55, v57,
                                         v64, v88, v98, v64.is_split)
            v99 = self._xd_get_next_tzfx(v85, v87, "di") if len(v87) > 0 else None
            if v64.type == "down" and v64.not_yx is False:
                if v99 is not None and \
                        v99.xl.pre_line.end.val < v64.di_fx.xl.pre_line.end.val and \
                        v99.xl.pre_line.end.k.date > v64.di_fx.xl.pre_line.end.k.date:
                    self._xd_update_tzfx(base_line_type, v56, v54, v55, v57,
                                         v64, v86, v99, v64.is_split)
            if v69 != self._xd_line_ukey(v54[-1]):
                continue
            # 新线段确认
            if v64.type == "up" and len(v83) > 0:
                v76 = self._xd_get_next_tzfx(v93, v83, "di")
                self._xd_add_up_line(base_line_type, v56, v54, v57, v55,
                                     v54[-1], v76, v82, "")
            elif v64.type == "down" and len(v85) > 0:
                v80 = self._xd_get_next_tzfx(v85, v91, "ding")
                self._xd_add_up_line(base_line_type, v56, v54, v57, v55,
                                     v54[-1], v80, v84, "")
            # 收尾：ukey 无变化则退出
            v64 = v54[-1]
            v100 = self._xd_line_ukey(v64)
            if v100 == v67:
                break
            v67 = v100
        if len(v54) == 0:
            return True
        ukey = self._xd_line_ukey(v54[-1])
        if ukey != self._last_xd_end_ukey.get(base_line_type):
            self._last_xd_end_ukey[base_line_type] = ukey
            return True
        return False

