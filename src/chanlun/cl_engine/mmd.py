"""
买卖点与背驰域：一/二/三类买卖点（含类二/类三）、盘整/趋势背驰、
逐前缀重放官方增量买卖点流程。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""


from chanlun.cl_interface import (
    ZS,
    Config,
    compare_ld_beichi,
    query_macd_ld,
    user_custom_mmd,
)


class MmdMixin:
    """买卖点与背驰域：一/二/三类买卖点（含类二/类三）、盘整/趋势背驰、"""

    # ------------------------------------------------------------------ #
    # 买卖点与背驰
    # ------------------------------------------------------------------ #

    def _cal_mmds(self):
        """
        官方买卖点/背驰（replica process_mmd 逐前缀重放）：
        官方引擎在每根K线上增量调用 process_zs + process_mmd，只重算最后一条线；
        批量引擎等价复现 = 对每个线前缀 lines[:i] 重放一次官方增量中枢
        （_process_bz_zs 状态机，试探性创建/扩展/删除）与官方判据。
        重放结束后的中枢状态即官方最终中枢，回写供图表输出。
        """
        bi_types = self._config["zs_bi_type"] or [Config.ZS_TYPE_BZ.value]
        zss = self._replay_mmds(self._bis, "bi", bi_types)
        if zss is not None:
            for t in bi_types:
                if t == Config.ZS_TYPE_BZ.value:
                    self._bi_zss[t] = zss
        xd_types = self._config["zs_xd_type"] or [Config.ZS_TYPE_BZ.value]
        zss = self._replay_mmds(self._xds, "xd", xd_types)
        if zss is not None:
            for t in xd_types:
                if t == Config.ZS_TYPE_BZ.value:
                    self._xd_zss[t] = zss

    def _cfg_mmd_bool(self, key: str, default: bool = True) -> bool:
        """cl_mmd_cal_* 配置转 bool（官方 __init__ bool(int(...)) 语义）"""
        v = self._config.get(key)
        if v is None:
            return default
        if isinstance(v, str):
            return v in ("1", "true", "True")
        return bool(v)

    def _replay_mmds(self, lines: list, line_type: str, zs_types: list):
        """
        官方增量中枢 + 买卖点逐前缀重放。
        中枢状态 zss_state 跨前缀演化（对象原地扩展/删除，与官方一致），
        返回最终中枢状态（None 表示线数不足）。
        """
        n = len(lines)
        for l in lines:
            l.mmds = []
            l.bcs = []
            l.zs_type_mmds = {}
            l.zs_type_bcs = {}
        if n < 3:
            return None
        zss_state: list = []
        for i in range(3, n + 1):
            prefix = lines[:i]
            # 官方 process_zs（len>=4 才构造）
            self._process_bz_zs_official(prefix, zss_state, line_type)
            v121 = prefix[-1]
            # 官方每次调用先清空最后一条线再重算（所有中枢类型一起）
            v121.bcs = []
            v121.mmds = []
            v121.zs_type_mmds = {}
            v121.zs_type_bcs = {}
            for t in zs_types:
                v7 = [zs for zs in zss_state if zs.real]
                v121.zs_type_mmds[t] = []
                v121.zs_type_bcs[t] = []
                self._process_mmd_official(prefix, v7, t, line_type)
        return zss_state

    def _process_mmd_official(
        self, lines: list, zss: list, zs_type: str, line_type: str
    ):
        """
        官方 process_mmd 忠实移植（replica 2333-2513，单线型单中枢类型）：
        只计算最后一条线 v121 的背驰与买卖点
        """
        v123 = lines
        if len(v123) == 0:
            return False
        v7 = [zs for zs in zss if zs.real]
        if len(v7) == 0 or len(v123) < 3:
            return True
        v103 = zs_type
        v121 = v123[-1]
        v10 = v7[-1]
        v125 = None
        if len(v7) >= 2:
            v125 = self.zss_is_qs(v7[-2], v10)

        # 线的背驰
        v121.add_bc(
            line_type, None, v123[-3], [],
            self.beichi_line(v123[-3], v121), zs_type=v103,
        )
        # 盘整背驰
        v126, v127 = self.beichi_pz(v10, v121)
        if v126:
            v121.add_bc("pz", v10, v127, [], v126, zs_type=v103)
        # 趋势背驰
        v128, v129 = self.beichi_qs(v123, v7, v121)
        if v128:
            v121.add_bc("qs", v10, None, v129, v128, zs_type=v103)

        # 趋势一卖/一买（两中枢趋势）
        if self._cfg_mmd_bool("cl_mmd_cal_qs_1mmd"):
            for v130 in v121.zs_type_bcs[v103]:
                if v130.type == "qs" and v130.bc:
                    if v121.type == "up":
                        v121.add_mmd("1sell", v130.zs, v103, msg="两中枢趋势一卖")
                    if v121.type == "down":
                        v121.add_mmd("1buy", v130.zs, v103, msg="两中枢趋势一买")

        # 非趋势，三卖/三买后背驰一买/一卖
        if self._cfg_mmd_bool("cl_mmd_cal_not_qs_3mmd_1mmd") and v125 is None:
            v131 = v123[v121.index - 1]
            for v132 in v131.get_mmds(v103):
                if v121.type == "down" and v132.name == "3sell" \
                        and v132.zs.lines[0].type == "down" \
                        and v121.bc_exists([line_type], v103):
                    v121.add_mmd("1buy", v10, v103, msg="非趋势，三卖后背驰一买")
                if v121.type == "up" and v132.name == "3buy" \
                        and v132.zs.lines[0].type == "up" \
                        and v121.bc_exists([line_type], v103):
                    v121.add_mmd("1sell", v10, v103, msg="非趋势，三买后背驰一卖")

        # 趋势，三卖/三买后背驰一买/一卖
        if self._cfg_mmd_bool("cl_mmd_cal_qs_3mmd_1mmd") and v125 is not None:
            v131 = v123[v121.index - 1]
            for v132 in v131.get_mmds(v103):
                if v125 == "down" and v121.type == "down" and v132.name == "3sell" \
                        and v132.zs.lines[0].type == "down" \
                        and v121.bc_exists([line_type], v103):
                    v121.add_mmd("1buy", v10, v103, msg="趋势，三卖后背驰一买")
                if v125 == "up" and v121.type == "up" and v132.name == "3buy" \
                        and v132.zs.lines[0].type == "up" \
                        and v121.bc_exists([line_type], v103):
                    v121.add_mmd("1sell", v10, v103, msg="趋势，三买后背驰一卖")

        # 趋势二卖/二买（v125 有趋势方向时）
        if v125 is not None:
            v133 = v123[-3]
            v131 = v123[-2]
            if v125 == "up" and v10.lines[0].type == "up" and v121.type == "up":
                if self._cfg_mmd_bool("cl_mmd_cal_qs_not_lh_2mmd"):
                    if len(v10.lines) >= 7 and v133.high == v10.gg \
                            and v133.high > v121.high:
                        v121.add_mmd("2sell", v10, v103, msg="趋势后，不创新高后的二卖")
                if self._cfg_mmd_bool("cl_mmd_cal_qs_bc_2mmd"):
                    if len(v10.lines) >= 7 and v133.high == v10.gg \
                            and v121.bc_exists([line_type], v103):
                        v121.add_mmd("2sell", v10, v103, msg="趋势后，新高后的背驰二卖")
                if self._cfg_mmd_bool("cl_mmd_cal_3mmd_not_lh_bc_2mmd"):
                    if v131.mmd_exists(["3buy"], v103):
                        if v133.high > v121.high or v121.bc_exists([line_type], v103):
                            v121.add_mmd(
                                "2sell", v10, v103,
                                msg="趋势后，三买后不创新高或背驰的二卖",
                            )
            if v125 == "down" and v10.lines[0].type == "down" and v121.type == "down":
                if self._cfg_mmd_bool("cl_mmd_cal_qs_not_lh_2mmd"):
                    if len(v10.lines) >= 7 and v133.low == v10.dd \
                            and v133.low < v121.low:
                        v121.add_mmd("2buy", v10, v103, msg="趋势后，不创新低后的二买")
                if self._cfg_mmd_bool("cl_mmd_cal_qs_bc_2mmd"):
                    if len(v10.lines) >= 7 and v133.low == v10.dd \
                            and v121.bc_exists([line_type], v103):
                        v121.add_mmd("2buy", v10, v103, msg="趋势后，新低后的背驰二买")
                if self._cfg_mmd_bool("cl_mmd_cal_3mmd_not_lh_bc_2mmd"):
                    if v131.mmd_exists(["3sell"], v103):
                        if v133.low < v121.low or v121.bc_exists([line_type], v103):
                            v121.add_mmd(
                                "2buy", v10, v103,
                                msg="趋势后，三卖后不创新高或背驰的二买",
                            )

        # 一买/一卖后，不创新低/高的二买/二卖
        if self._cfg_mmd_bool("cl_mmd_cal_1mmd_not_lh_2mmd"):
            v133 = v123[-3]
            for v132 in v133.get_mmds(v103):
                if v132.name == "1buy" and v121.type == "down" and v121.low > v133.low:
                    v121.add_mmd("2buy", v132.zs, v103, msg="一类买点后，不创新低二买")
                if v132.name == "1sell" and v121.type == "up" and v121.high < v133.high:
                    v121.add_mmd("2sell", v132.zs, v103, msg="一类卖点后，不创新高二卖")

        # 三买/三卖创新高不背驰，小转大二卖/二买信号
        if self._cfg_mmd_bool("cl_mmd_cal_3mmd_xgxd_not_bc_2mmd"):
            if len(v123) > 4:
                v134 = v123[-4]
                v133 = v123[-3]
                for v132 in v134.get_mmds(v103):
                    if v132.name == "3buy" and v121.type == "up" \
                            and v121.high < v133.high \
                            and compare_ld_beichi(
                                v133.get_ld(self), v121.get_ld(self), v121.type) \
                            and not v133.mmd_exists(["1sell"], v103):
                        v121.add_mmd(
                            "2sell", v132.zs, v103,
                            msg="三类买点创新高不背驰产生一卖，小转大二卖信号",
                        )
                    if v132.name == "3sell" and v121.type == "down" \
                            and v121.low > v133.low \
                            and compare_ld_beichi(
                                v133.get_ld(self), v121.get_ld(self), v121.type) \
                            and not v133.mmd_exists(["1buy"], v103):
                        v121.add_mmd(
                            "2buy", v132.zs, v103,
                            msg="三类卖点创新低不背驰产生一买，小转大二买信号",
                        )

        # 中枢外三买/三卖（小于9段）
        if self._cfg_mmd_bool("cl_mmd_cal_not_in_zs_3mmd"):
            v135 = [zs for zs in v7 if zs.real and zs.done
                    and len(zs.lines) < 9
                    and zs.lines[-1].end.index == v121.start.index]
            for v136 in v135:
                if v136.lines[-1].index + 1 == v121.index:
                    if v121.type == "up" and v121.high < v136.zd:
                        v121.add_mmd(
                            "3sell", v136, v103,
                            msg="中枢下方(小于9段)，向上段不高于中枢低点后的三卖",
                        )
                    if v121.type == "down" and v121.low > v136.zg:
                        v121.add_mmd(
                            "3buy", v136, v103,
                            msg="中枢上方(小于9段)，向下段不低于中枢高点后的三买",
                        )

        # 中枢外三买/三卖（大于等于9段）
        if self._cfg_mmd_bool("cl_mmd_cal_not_in_zs_gt_9_3mmd"):
            v135 = [zs for zs in v7 if zs.real and zs.done
                    and len(zs.lines) >= 9
                    and zs.lines[-1].end.index == v121.start.index]
            for v136 in v135:
                if v136.lines[-1].index + 1 == v121.index:
                    if v121.type == "up" and v121.high < v136.zd:
                        v121.add_mmd(
                            "3sell", v136, v103,
                            msg="中枢下方(大于9段)，向上段不高于中枢低点后的三卖",
                        )
                    if v121.type == "down" and v121.low > v136.zg:
                        v121.add_mmd(
                            "3buy", v136, v103,
                            msg="中枢上方(大于9段)，向下段不低于中枢高点后的三买",
                        )

        # 用户自定义买卖点（cl_interface 官方明文，类二/类三）
        user_custom_mmd(self, v121, v123, v103, v7)
        return True

    def beichi_line(self, pre_line, now_line) -> bool:
        """线的背驰（官方 beichi_line：同向+双创极值+力度衰减）"""
        if pre_line.type != now_line.type:
            return False
        if pre_line.type == "up":
            if now_line.high < pre_line.high or now_line.low < pre_line.low:
                return False
        elif pre_line.type == "down":
            if now_line.low > pre_line.low or now_line.high > pre_line.high:
                return False
        try:
            return compare_ld_beichi(
                pre_line.get_ld(self), now_line.get_ld(self), now_line.type
            )
        except Exception:  # noqa: BLE001
            return False

    def _lines_level_ld(self, lines: list):
        """线的级别与力度（官方 _lines_level_ld）"""
        if len(lines) == 0:
            return (None, None)
        if lines[0].type != lines[-1].type:
            return (None, None)
        v226 = max([l.high for l in lines])
        v227 = min([l.low for l in lines])
        if lines[0].type == "up" and lines[0].low != v227:
            return (None, None)
        if lines[0].type == "down" and lines[0].high != v226:
            return (None, None)
        if lines[-1].type == "up" and lines[-1].high != v226:
            return (None, None)
        if lines[-1].type == "down" and lines[-1].low != v227:
            return (None, None)
        if len(lines) == 1:
            return (1, query_macd_ld(self, lines[0].start, lines[-1].end))
        v228 = 0
        v229 = [lines[1].high, lines[1].low]
        for v107 in lines:
            if self._xd_cross_qujian(v229, [v107.high, v107.low]) is not None:
                v228 += 1
        return (
            int(v228 / 3),
            query_macd_ld(self, lines[0].start, lines[-1].end),
        )


    def _cal_mmds_of_lines(
        self, lines: list, zss: list[ZS], zs_type: str, line_type: str
    ):
        """
        计算指定线列表（笔 or 线段）的买卖点与背驰
        """
        n = len(lines)
        if n == 0:
            return
        # 笔/线段背驰：当前线相对前一同向线创新极值，且 MACD 柱面积力度衰减
        # （对照官方引擎标注实证：新极值+方向对应柱面积衰减可覆盖官方全部笔背驰）
        for k in range(2, n):
            line = lines[k]
            prev = lines[k - 2]
            new_ext = (
                line.low < prev.low if line.type == "down" else line.high > prev.high
            )
            if not new_ext:
                continue
            try:
                if compare_ld_beichi(
                    prev.get_ld(self), line.get_ld(self), line.type
                ):
                    line.add_bc(line_type, None, prev, [], True, zs_type)
            except Exception:  # noqa: BLE001
                continue

        # 盘整背驰：中枢离开段突破中枢区间，与进入段同向且力度衰减
        for zs in zss:
            entry_idx = zs.lines[0].index - 1
            exit_idx = zs.lines[-1].index + 1
            if entry_idx < 0 or exit_idx >= n:
                continue
            entry, exit_line = lines[entry_idx], lines[exit_idx]
            if entry.type != exit_line.type:
                continue
            if exit_line.type == "up" and exit_line.high <= zs.zg:
                continue
            if exit_line.type == "down" and exit_line.low >= zs.zd:
                continue
            bc, cmp_line = self.beichi_pz(zs, exit_line)
            if bc and cmp_line is not None:
                exit_line.add_bc("pz", zs, cmp_line, [], True, zs_type)

        for k, line in enumerate(lines):
            if line.type == "down":
                self._cal_buy_mmd(lines, zss, zs_type, k, line)
            else:
                self._cal_sell_mmd(lines, zss, zs_type, k, line)
            # 类二 / 类三买卖点（基于已计算出的二三类买卖点推导）
            self._cal_l23_mmd(lines, zs_type, line_type, k, line)

    @staticmethod
    def _nearest_zs(zss: list[ZS], k: int):
        """
        当前线之前、与其相邻的最近一个中枢（中枢最后一笔为前一笔或前两笔）
        官方三类买卖点只使用最近中枢，不使用任意历史中枢
        """
        zs = None
        for _zs in zss:
            if _zs.real and k - 2 <= _zs.lines[-1].index <= k - 1:
                if zs is None or _zs.lines[-1].index > zs.lines[-1].index:
                    zs = _zs
        return zs

    @staticmethod
    def _zs_formed(zss: list[ZS], k: int):
        """
        当前线之前已形成的最近一个中枢（第三根成员线在当前线之前），
        含仍在延伸中的中枢；官方一/二类买卖点使用该中枢（截断 gg/dd）
        """
        zs = None
        for _zs in zss:
            if _zs.real and _zs.lines[0].index + 2 <= k:
                zs = _zs
        return zs

    def _cal_l23_mmd(
        self, lines: list, zs_type: str, line_type: str, k: int, line
    ):
        """
        类二 / 类三买卖点（参照 cl_interface.user_custom_mmd 官方语义）：
        * 类二：前一同向线出现二类买卖点后，与其重叠（最近四段形成唯一中枢）且不创二类买卖点线的高/低点
        * 类三：前一同向线出现三类买卖点后，与其重叠（最近四段形成唯一中枢）且不破三类买卖点中枢边界，力度并较前一同向线衰减
        """
        if k < 3:
            return
        pre_same = lines[k - 2]  # 前一同向线
        window = lines[k - 3 : k + 1]  # 前一同向线的前一段到当前线，共四段
        existed = line.line_mmds(zs_type)
        for mmd in pre_same.get_mmds(zs_type):
            if (
                line.type == "down"
                and mmd.name == "2buy"
                and line.low > pre_same.low
                and "l2buy" not in existed
            ):
                new_zss = self.create_dn_zs(line_type, window)
                if len(new_zss) != 1:
                    continue
                line.add_mmd(
                    "l2buy",
                    new_zss[0],
                    zs_type,
                    msg="二买后，重叠中枢后，不创二买低点，形成类二买",
                )
                existed = line.line_mmds(zs_type)
            elif (
                line.type == "up"
                and mmd.name == "2sell"
                and line.high < pre_same.high
                and "l2sell" not in existed
            ):
                new_zss = self.create_dn_zs(line_type, window)
                if len(new_zss) != 1:
                    continue
                line.add_mmd(
                    "l2sell",
                    new_zss[0],
                    zs_type,
                    msg="二卖后，重叠中枢后，不创二卖高点，形成类二卖",
                )
                existed = line.line_mmds(zs_type)
            elif (
                line.type == "down"
                and mmd.name == "3buy"
                and line.low > mmd.zs.zg
                and "l3buy" not in existed
                and compare_ld_beichi(
                    pre_same.get_ld(self), line.get_ld(self), "down"
                )
            ):
                new_zss = self.create_dn_zs(line_type, window)
                if len(new_zss) != 1:
                    continue
                line.add_mmd(
                    "l3buy",
                    new_zss[0],
                    zs_type,
                    msg="三买后，重叠中枢后，不创三买低点，形成类三买",
                )
                existed = line.line_mmds(zs_type)
            elif (
                line.type == "up"
                and mmd.name == "3sell"
                and line.high < mmd.zs.zd
                and "l3sell" not in existed
                and compare_ld_beichi(
                    pre_same.get_ld(self), line.get_ld(self), "up"
                )
            ):
                new_zss = self.create_dn_zs(line_type, window)
                if len(new_zss) != 1:
                    continue
                line.add_mmd(
                    "l3sell",
                    new_zss[0],
                    zs_type,
                    msg="三卖后，重叠中枢后，不创三卖高点，形成类三卖",
                )
                existed = line.line_mmds(zs_type)

    def _cal_buy_mmd(self, lines: list, zss: list[ZS], zs_type: str, k: int, line):
        cfg = self._config
        # 三类买点：最近一个真实中枢（末笔为前一笔或前两笔），前一笔向上
        # 突破中枢 zg，本笔回调最低点不回到中枢内（高于 zg）
        if cfg.get("cl_mmd_cal_not_in_zs_3mmd") == "1" and k >= 2:
            pre = lines[k - 1]
            if pre.type == "up":
                zs = self._nearest_zs(zss, k)
                if zs is not None and pre.high > zs.zg and line.low > zs.zg:
                    line.add_mmd(
                        "3buy",
                        zs,
                        zs_type,
                        msg="回调不进中枢，三类买点",
                    )
        # 一类买点（官方实证反推，8 纯净样本网格最优变体）：
        # 中枢 = 当前线之前已形成的最近中枢（lines[0].index+2 <= k，含进行中）；
        # 当前线不能是该中枢成员；dd 截断至当前线；
        # 跌破下沿含等号（line.low <= dd_k）；进入段须与当前线同向；
        # 双背驰：进入段面积比 < 0.7 且前同向笔面积比 < 1.0
        if cfg.get("cl_mmd_cal_qs_1mmd") == "1" and k >= 2 and (
            lines[k - 2].type == "down"
        ):
            new_ext = line.low < lines[k - 2].low
            zs = self._zs_formed(zss, k)
            if zs is not None and new_ext:
                member = any(l.index == k for l in zs.lines)
                if not member:
                    zsl = [l for l in zs.lines if l.index <= k]
                    dd_k = min(l.low for l in zsl)
                    if line.low <= dd_k:
                        entry_idx = zs.lines[0].index - 1
                        entry = lines[entry_idx] if entry_idx >= 0 else None
                        if entry is not None and entry.type == line.type:
                            r_entry = self._ld_bc_ratio(entry, line)
                            # 官方实证（18 结构全对样本）：1B 仅要求进入段
                            # 面积比 < 0.7，不受前同向笔面积比阻断（r_pre
                            # 达 12 仍标注，如 000153_d bi51/53/79）
                            if r_entry is not None and r_entry < 0.7:
                                line.add_mmd(
                                    "1buy",
                                    zs,
                                    zs_type,
                                    msg="跌破中枢创新低，进入段力度衰减，一类买点",
                                )
                                line.add_bc(
                                    "qs", zs, entry, [entry], True, zs_type
                                )
        # 二类买点：一类买点后下一次回调不创新低
        if cfg.get("cl_mmd_cal_1mmd_not_lh_2mmd") == "1" and k >= 2:
            pre_down = lines[k - 2]
            if (
                pre_down.type == "down"
                and "1buy" in pre_down.line_mmds(zs_type)
                and line.low > pre_down.low
                and "2buy" not in line.line_mmds(zs_type)
            ):
                # 找一类买点对应的中枢
                for mmd in pre_down.get_mmds(zs_type):
                    if mmd.name == "1buy":
                        line.add_mmd(
                            "2buy",
                            mmd.zs,
                            zs_type,
                            msg="一买后回调不创新低，二类买点",
                        )
                        break
        # 独立二类买点 rule_b（官方实证反推，18 结构全对样本网格最优）：
        # 中枢恰在前一步形成（lines[0].index == k-3，前同向笔即中枢第二线），
        # 前同向笔跌破中枢形成时刻的 zd（含等号），本笔不创新低，
        # 且本笔较前同向笔 MACD 柱面积衰减（比 < 1.0）
        if cfg.get("cl_mmd_cal_qs_1mmd") == "1" and k >= 2 and (
            lines[k - 2].type == "down"
        ):
            pre_same = lines[k - 2]
            zs = self._zs_formed(zss, k)
            if (
                zs is not None
                and zs.lines[0].index == k - 3
                and pre_same.low <= zs.zd
                and line.low > pre_same.low
                and "2buy" not in line.line_mmds(zs_type)
                and "2buy" not in pre_same.line_mmds(zs_type)
            ):
                r_pre = self._ld_bc_ratio(pre_same, line)
                if r_pre is not None and r_pre < 1.0:
                    line.add_mmd(
                        "2buy",
                        zs,
                        zs_type,
                        msg="前同向笔破新形成中枢下沿后本笔缩量企稳，二类买点",
                    )

    def _cal_sell_mmd(self, lines: list, zss: list[ZS], zs_type: str, k: int, line):
        cfg = self._config
        # 三类卖点：最近一个真实中枢，前一笔向下跌破中枢 zd，
        # 本笔反弹最高点不回到中枢内（低于 zd）
        if cfg.get("cl_mmd_cal_not_in_zs_3mmd") == "1" and k >= 2:
            pre = lines[k - 1]
            if pre.type == "down":
                zs = self._nearest_zs(zss, k)
                if zs is not None and pre.low < zs.zd and line.high < zs.zd:
                    line.add_mmd(
                        "3sell",
                        zs,
                        zs_type,
                        msg="反弹不进中枢，三类卖点",
                    )
        # 一类/二类卖点（官方实证反推，8 纯净样本网格最优变体）：
        # 中枢 = 当前线之前已形成的最近中枢（含进行中）；当前线不能是中枢成员；
        # gg 截断至当前线；突破上沿含等号（line.high >= gg_k）；
        # 进入段须与当前线同向；进入段面积比 < 0.7 -> 一类卖点，
        # 且前同向笔面积比 < 1.0 时同笔加标二类卖点（官方共标实证）
        if cfg.get("cl_mmd_cal_qs_1mmd") == "1" and k >= 2 and (
            lines[k - 2].type == "up"
        ):
            new_ext = line.high > lines[k - 2].high
            zs = self._zs_formed(zss, k)
            if zs is not None and new_ext:
                member = any(l.index == k for l in zs.lines)
                if not member:
                    zsl = [l for l in zs.lines if l.index <= k]
                    gg_k = max(l.high for l in zsl)
                    if line.high >= gg_k:
                        entry_idx = zs.lines[0].index - 1
                        entry = lines[entry_idx] if entry_idx >= 0 else None
                        if entry is not None and entry.type == line.type:
                            r_entry = self._ld_bc_ratio(entry, line)
                            # 官方实证（18 结构全对样本网格最优）：1S 进入段
                            # 面积比阈值 0.5（比买侧更严，抑制假阳性）
                            if r_entry is not None and r_entry < 0.5:
                                line.add_mmd(
                                    "1sell",
                                    zs,
                                    zs_type,
                                    msg="突破中枢创新高，进入段力度衰减，一类卖点",
                                )
                                line.add_bc(
                                    "qs", zs, entry, [entry], True, zs_type
                                )
                                r_pre = self._ld_bc_ratio(lines[k - 2], line)
                                if (
                                    r_pre is not None
                                    and r_pre < 1.0
                                    and "2sell" not in line.line_mmds(zs_type)
                                ):
                                    line.add_mmd(
                                        "2sell",
                                        zs,
                                        zs_type,
                                        msg="一卖同笔前同向笔力度亦衰减，二类卖点",
                                    )
        # 二类卖点：一卖后下一次反弹不创新高
        if cfg.get("cl_mmd_cal_1mmd_not_lh_2mmd") == "1" and k >= 2:
            pre_up = lines[k - 2]
            if (
                pre_up.type == "up"
                and "1sell" in pre_up.line_mmds(zs_type)
                and line.high < pre_up.high
                and "2sell" not in line.line_mmds(zs_type)
            ):
                for mmd in pre_up.get_mmds(zs_type):
                    if mmd.name == "1sell":
                        line.add_mmd(
                            "2sell",
                            mmd.zs,
                            zs_type,
                            msg="一卖后反弹不创新高，二类卖点",
                        )
                        break
        # 独立二类卖点 rule_b（官方实证反推，18 结构全对样本网格最优）：
        # 中枢恰在前一步形成（lines[0].index == k-3，前同向笔即中枢第二线），
        # 前同向笔突破中枢形成时刻的 zg（含等号），本笔不创新高，
        # 且本笔较前同向笔 MACD 柱面积衰减（比 < 1.0）
        if cfg.get("cl_mmd_cal_qs_1mmd") == "1" and k >= 2 and (
            lines[k - 2].type == "up"
        ):
            pre_same = lines[k - 2]
            zs = self._zs_formed(zss, k)
            if (
                zs is not None
                and zs.lines[0].index == k - 3
                and pre_same.high >= zs.zg
                and line.high < pre_same.high
                and "2sell" not in line.line_mmds(zs_type)
                and "2sell" not in pre_same.line_mmds(zs_type)
            ):
                r_pre = self._ld_bc_ratio(pre_same, line)
                if r_pre is not None and r_pre < 1.0:
                    line.add_mmd(
                        "2sell",
                        zs,
                        zs_type,
                        msg="前同向笔破新形成中枢上沿后本笔缩量滞涨，二类卖点",
                    )

    def _ld_beichi(self, entry, now_line) -> bool:
        """
        力度背驰（官方单判据）：只比较 MACD 柱面积
        - 向下线：绿柱面积之和衰减
        - 向上线：红柱面积之和衰减
        与官方 compare_ld_beichi 保持一致，无 DIF 判据
        """
        try:
            one_ld = entry.get_ld(self)
            two_ld = now_line.get_ld(self)
        except Exception:  # noqa: BLE001
            return False
        return compare_ld_beichi(one_ld, two_ld, now_line.type)

    def _ld_bc_ratio(self, one, now_line):
        """
        MACD 柱面积比 now/one（官方一类买卖点实证判据）：
        向下线比绿柱面积，向上线比红柱面积；one 面积<=0 或异常返回 None
        """
        try:
            one_ld = one.get_ld(self)
            two_ld = now_line.get_ld(self)
        except Exception:  # noqa: BLE001
            return None
        hist_key = "up_sum" if now_line.type == "up" else "down_sum"
        a1 = one_ld["macd"]["hist"][hist_key]
        a2 = two_ld["macd"]["hist"][hist_key]
        if a1 <= 0:
            return None
        return a2 / a1

    def beichi_pz(self, zs: ZS, now_line) -> tuple[bool, object]:
        """
        盘整背驰（官方 beichi_pz）：当前线须为中枢最后一根成员线，
        中枢有方向，当前线突破中枢成员极值，与中枢第一根成员线比较力度
        """
        if zs.lines[-1].index != now_line.index:
            return (False, None)
        if zs.type not in ("up", "down"):
            return (False, None)
        if now_line.type == "up":
            if now_line.high < max([l.high for l in zs.lines]):
                return (False, None)
        elif now_line.type == "down":
            if now_line.low > min([l.low for l in zs.lines]):
                return (False, None)
        try:
            v137 = compare_ld_beichi(
                zs.lines[0].get_ld(self), now_line.get_ld(self), now_line.type
            )
        except Exception:  # noqa: BLE001
            return (False, None)
        return (v137, zs.lines[0])

    def beichi_qs(
        self, lines: list, zss: list[ZS], now_line
    ) -> tuple[bool, list]:
        """
        趋势背驰（官方 beichi_qs）：最后两中枢构成趋势，当前线突破最后
        中枢极值，两段级别一致（可选），段级别 MACD 面积力度衰减
        """
        if len(zss) < 2:
            return (False, [])
        v138 = zss[-2]
        v139 = zss[-1]
        v140 = self.zss_is_qs(v138, v139)
        if v140 is None:
            return (False, [])
        if now_line.type != v139.lines[0].type:
            return (False, [])
        if now_line.type == "up" and now_line.high <= v139.gg:
            return (False, [])
        if now_line.type == "down" and now_line.low >= v139.dd:
            return (False, [])
        v141 = lines[v138.lines[-1].index: v139.lines[1].index]
        v142 = lines[v139.lines[-1].index: now_line.index + 1]
        v143, v144 = self._lines_level_ld(v141)
        v145, v146 = self._lines_level_ld(v142)
        if v143 is None or v144 is None or v145 is None or v146 is None:
            return (False, [])
        if self._cfg_mmd_bool("judge_zs_qs_level"):
            if v143 != v145:
                return (False, [])
        try:
            v137 = compare_ld_beichi(
                {"macd": v144}, {"macd": v146}, now_line.type
            )
        except Exception:  # noqa: BLE001
            return (False, [])
        return (v137, v141)

    def zss_is_qs(self, one_zs: ZS, two_zs: ZS) -> str | None:
        """
        中枢趋势判断（官方 zss_is_qs，按 zs_wzgx 配置比较）
        """
        if one_zs.lines[-1].type != two_zs.lines[-1].type:
            return None
        if self._cfg_mmd_bool("judge_zs_qs_level"):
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
        else:
            # zs_wzgx_gd（默认）
            if v147 == "up" and two_zs.dd <= one_zs.gg:
                return None
            if v147 == "down" and two_zs.gg >= one_zs.dd:
                return None
        return v147
