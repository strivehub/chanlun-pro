"""
中枢构建域：标准中枢（zs_type_bz）与段内中枢（zs_type_dn），
含官方增量中枢构建 _create_zs_official 与逐前缀重放用的 _process_bz_zs_official。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""


from chanlun.cl_interface import (
    ZS,
    Config,
)


class ZsMixin:
    """中枢构建域：标准中枢（zs_type_bz）与段内中枢（zs_type_dn），"""

    # ------------------------------------------------------------------ #
    # 中枢
    # ------------------------------------------------------------------ #

    def _cal_std_zss(
        self, zs_type: str, lines: list, max_line_num: int = 999
    ) -> list[ZS]:
        """
        标准中枢（官方对齐版）：
        - 中枢起点锚点由"极值追踪"决定：离开段中每创新极值的笔为进入笔，
          进入笔的下一笔才可作中枢第一笔（进入笔本身不是中枢成员）
        - 非回退离开笔可直接作新中枢第一笔；回退弹出笔不可
        - 前三段重叠区间允许边界相切（zg == zd）
        - 中枢第一笔必须与重叠区间相交
        - 数据末端的离开笔破中枢 gg/dd 才回退，否则保留（进行中状态）
        """
        zss: list[ZS] = []
        n = len(lines)
        if n < 4:
            return zss
        eps = 1e-9
        # 首中枢初始化：lines[0] 为截断线，仅其终点侧极值可信
        if lines[0].type == "up":
            ext_h: float = lines[0].high
            ext_l = None  # None 表示该侧不追踪
            rev_base, rev_w = lines[0].low, lines[0].high - lines[0].low
        else:
            ext_h = None
            ext_l = lines[0].low
            rev_base, rev_w = lines[0].high, lines[0].high - lines[0].low
        first_done = False
        cand = 1
        i = 1
        while i + 2 < n:
            l = lines[i]
            # 创新极值 → 进入笔
            brk = False
            if ext_h is not None and l.high > ext_h + eps:
                brk = True
            if ext_l is not None and l.low < ext_l - eps:
                brk = True
            if not first_done:
                # 首中枢阶段：反侧深度突破（突破幅度 > 截断线宽度）亦视为进入笔
                if lines[0].type == "up" and ext_l is None:
                    if l.low < rev_base - eps and (rev_base - l.low) > rev_w:
                        brk = True
                elif lines[0].type != "up" and ext_h is None:
                    if l.high > rev_base + eps and (l.high - rev_base) > rev_w:
                        brk = True
            if brk:
                ext_h = l.high if ext_h is None else max(ext_h, l.high)
                ext_l = l.low if ext_l is None else min(ext_l, l.low)
                cand = i + 1
                i += 1
                continue
            if i < cand:
                i += 1
                continue
            l1, l2, l3 = lines[i], lines[i + 1], lines[i + 2]
            zg = min(l1.high, l2.high, l3.high)
            zd = max(l1.low, l2.low, l3.low)
            # 边界相切也算重叠；第一笔必须与区间相交
            if (
                zg < zd - eps
                or l1.low > zg + eps
                or l1.high < zd - eps
            ):
                i += 1
                continue
            zs = ZS(
                zs_type,
                start=l1.start,
                zg=zg,
                zd=zd,
                gg=max(l1.high, l2.high, l3.high),
                dd=min(l1.low, l2.low, l3.low),
                index=len(zss),
                line_num=3,
                level=0,
            )
            zs.add_line(l1)
            zs.add_line(l2)
            zs.add_line(l3)
            j = i + 3
            while j < n and len(zs.lines) < max_line_num:
                m = lines[j]
                if m.low <= zg and m.high >= zd:
                    zs.add_line(m)
                    zs.gg = max(zs.gg, m.high)
                    zs.dd = min(zs.dd, m.low)
                    j += 1
                else:
                    break
            # 离开笔回退：最后吸收笔终点越过中枢区间则不属于中枢
            leave = False
            is_tail = j >= n
            last = zs.lines[-1]
            over = (
                (last.type == "up" and last.end.val > zg)
                or (last.type == "down" and last.end.val < zd)
            )
            if len(zs.lines) >= 4 and over:
                if not is_tail:
                    zs.lines.pop()
                    zs.gg = max(_l.high for _l in zs.lines)
                    zs.dd = min(_l.low for _l in zs.lines)
                    j -= 1
                    leave = True
                else:
                    # 数据末端：仅当离开笔创中枢新极值（破 gg/dd）才回退，
                    # 否则视为中枢延伸中的进行时状态
                    gg_prev = max(_l.high for _l in zs.lines[:-1])
                    dd_prev = min(_l.low for _l in zs.lines[:-1])
                    if (last.type == "up" and last.high > gg_prev) or (
                        last.type == "down" and last.low < dd_prev
                    ):
                        zs.lines.pop()
                        zs.gg = gg_prev
                        zs.dd = dd_prev
                        j -= 1
                        leave = True
            zs.end = lines[j - 1].end
            zs.line_num = len(zs.lines)
            if self._config["zs_cd"] == Config.ZS_CD_MORE.value:
                # 全段重叠区间
                zg2 = min(_l.high for _l in zs.lines)
                zd2 = max(_l.low for _l in zs.lines)
                zs.zg, zs.zd = zg2, zd2
                if zd2 >= zg2:
                    zs.real = False
            zs.done = j < n
            # 中枢方向：由离开段确定
            exit_line = lines[j] if j < n else None
            if exit_line is not None:
                if exit_line.type == "up" and exit_line.high > zs.zg:
                    zs.type = "up"
                elif exit_line.type == "down" and exit_line.low < zs.zd:
                    zs.type = "down"
                else:
                    zs.type = "zd"
            else:
                entry_line = lines[i - 1]
                zs.type = "up" if entry_line.type == "up" else "down"
            zss.append(zs)
            first_done = True
            if j >= n:
                break
            # 离开段极值从中枢后第一笔起追踪；
            # 非回退离开笔可作下一中枢第一笔，回退弹出笔不可
            ext_h = lines[j].high
            ext_l = lines[j].low
            cand = j + 1 if leave else j
            i = cand
        return zss

    def _cal_zss(self):
        self._bi_zss = {}
        self._xd_zss = {}
        bi_types = self._config["zs_bi_type"] or [Config.ZS_TYPE_BZ.value]
        for t in bi_types:
            if t == Config.ZS_TYPE_BZ.value:
                self._bi_zss[t] = self._cal_std_zss("bi", self._bis)
            elif t == Config.ZS_TYPE_DN.value:
                # 段内中枢：每个线段内部重新计算标准中枢
                dn_zss: list[ZS] = []
                for xd in self._xds:
                    s_idx = xd.start_line.index
                    e_idx = xd.end_line.index
                    seg_bis = self._bis[s_idx : e_idx + 1]
                    for zs in self._cal_std_zss("bi", seg_bis):
                        zs.index = len(dn_zss)
                        dn_zss.append(zs)
                self._bi_zss[t] = dn_zss
            # 方向中枢 / 分类中枢：MVP 不支持，get_bi_zss 返回空列表
        xd_types = self._config["zs_xd_type"] or [Config.ZS_TYPE_BZ.value]
        for t in xd_types:
            if t == Config.ZS_TYPE_BZ.value:
                self._xd_zss[t] = self._cal_std_zss("xd", self._xds)
            elif t == Config.ZS_TYPE_DN.value:
                # 线段的段内中枢：按走势段（MVP 无）划分，退化为标准中枢
                self._xd_zss[t] = self._cal_std_zss("xd", self._xds)

    @staticmethod
    def _zs_line_hl(_l):
        """线中枢区间（官方 _line_get_zs_hl）"""
        return [_l.zs_high, _l.zs_low]

    def _create_zs_official(self, zs_type: str, zs, lines: list,
                            max_line_num: int = 999):
        """
        官方 create_zs（replica 1932-2004 忠实移植）：
        初始交集取 lines[1..3]（lines[0] 不参与），成员=从 lines[0] 起
        与交集重叠的全部线；zs 传入时为原地扩展，返回 None 表示失败
        """
        if len(lines) <= 3:
            return None
        v104 = []
        v105 = False
        v106 = self._xd_cross_qujian(self._zs_line_hl(lines[1]),
                                     self._zs_line_hl(lines[2]))
        if v106 is None:
            return None
        v106 = self._xd_cross_qujian([v106["max"], v106["min"]],
                                     self._zs_line_hl(lines[3]))
        if v106 is None:
            return None
        for v107 in lines:
            v108 = self._zs_line_hl(v107)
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
        v110 = max(self._zs_line_hl(l)[0] for l in v104)
        v111 = min(self._zs_line_hl(l)[1] for l in v104)
        v113 = self._zs_line_hl(v104[-1])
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
            zs.gg = max(self._zs_line_hl(l)[0] for l in v104[1:-1])
            zs.dd = min(self._zs_line_hl(l)[1] for l in v104[1:-1])
        else:
            zs.end = v104[-1].end
            zs.gg = max(self._zs_line_hl(l)[0] for l in v104[1:])
            zs.dd = min(self._zs_line_hl(l)[1] for l in v104[1:])
        # 中枢方向：首尾线同向且满足位置关系才设方向，否则 zd
        if zs.lines[0].type == zs.lines[-1].type:
            v115 = self._zs_line_hl(zs.lines[0])
            v116 = self._zs_line_hl(zs.lines[-1])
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

    def _process_bz_zs_official(self, lines: list, zss: list, zs_type: str):
        """
        官方 _process_bz_zs（replica 1843-1871 忠实移植）：
        无中枢时从 lines[-4:] 创建；否则扩展末中枢，失败则删除末中枢；
        然后从末中枢成员末端起循环后缀创建新中枢
        """
        if len(lines) < 4:
            return True
        if len(zss) == 0:
            v9 = self._create_zs_official(zs_type, None, lines[-4:])
            if v9:
                zss.append(v9)
            return True
        v10 = zss[-1]
        v118 = lines[v10.lines[0].index:]
        v250 = self._create_zs_official(zs_type, v10, v118)
        if v250 is None:
            del zss[-1]
            if len(zss) == 0:
                return True
            v10 = zss[-1]
        v211 = lines[v10.lines[-1].index:]
        if len(v211) < 4:
            return True
        for v5 in range(len(v211)):
            v120 = self._create_zs_official(zs_type, None, v211[v5:])
            if v120:
                v120.index = zss[-1].index + 1
                zss[-1].done = True
                zss.append(v120)
                break
        return True

    def create_dn_zs(
        self,
        zs_type: str,
        lines: list,
        max_line_num: int = 999,
        zs_include_last_line: bool = True,
    ) -> list[ZS]:
        """
        创建段内中枢（官方 create_dn_zs，replica 2007-2021）：
        lines[i:] 后缀循环，创建成功则跳过成员数-1
        """
        v7 = []
        i = 0
        while i < len(lines):
            v118 = lines[i:]
            if len(v118) == 0:
                break
            v119 = self._create_zs_official(
                zs_type or "bi", None, v118, max_line_num=max_line_num)
            if v119 is None:
                i += 1
                continue
            v7.append(v119)
            i += max(len(v119.lines) - 1, 1)
        return v7
