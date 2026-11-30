"""
缠论K线合并与分型识别域。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""


from chanlun.cl_interface import (
    CLKline,
    FX,
    Kline,
)


class KLinesMixin:
    """缠论K线合并与分型识别域。"""

    # ------------------------------------------------------------------ #
    # K线包含关系合并
    # ------------------------------------------------------------------ #

    def _cal_cl_klines(self):
        cks: list[CLKline] = []
        for k in self._klines:
            if not cks:
                cks.append(
                    CLKline(
                        k_index=k.index,
                        date=k.date,
                        h=k.h,
                        l=k.l,
                        o=k.o,
                        c=k.c,
                        a=k.a,
                        klines=[k],
                        index=0,
                        _n=1,
                        _q=False,
                    )
                )
                cks[-1].up_qs = None
                continue
            last = cks[-1]
            last_includes_cur = k.h <= last.h and k.l >= last.l
            cur_includes_last = k.h >= last.h and k.l <= last.l
            if last_includes_cur or cur_includes_last:
                direction = last.up_qs
                if direction is None:
                    # 首对包含：按高点比较定方向，并持久化，后续合并延续该方向
                    direction = "up" if k.h >= last.h else "down"
                    last.up_qs = direction
                self._merge_into_ck(last, k, direction, cks)
            else:
                if k.h > last.h:
                    direction = "up"
                elif k.l < last.l:
                    direction = "down"
                else:
                    direction = last.up_qs or "up"
                nk = CLKline(
                    k_index=k.index,
                    date=k.date,
                    h=k.h,
                    l=k.l,
                    o=k.o,
                    c=k.c,
                    a=k.a,
                    klines=[k],
                    index=len(cks),
                    _n=1,
                    _q=False,
                )
                nk.up_qs = direction
                # 缺口：与前一根缠论K线无重叠
                nk.q = k.l > last.h or k.h < last.l
                cks.append(nk)
        for i, ck in enumerate(cks):
            ck.index = i
        self._cl_klines = cks

    @staticmethod
    def _merge_into_ck(last: CLKline, k: Kline, direction: str, cks: list[CLKline]):
        """
        将原始K线 k 按方向合并进缠论K线 last
        向上包含：高高；向下包含：低低
        """
        if direction == "up":
            new_h = max(last.h, k.h)
            new_l = max(last.l, k.l)
            if k.h > last.h:
                last.k_index = k.index
                last.date = k.date
                last.o = k.o
                last.c = k.c
        else:
            new_h = min(last.h, k.h)
            new_l = min(last.l, k.l)
            if k.l < last.l:
                last.k_index = k.index
                last.date = k.date
                last.o = k.o
                last.c = k.c
        last.h, last.l = new_h, new_l
        last.a += k.a
        last.klines.append(k)
        last.n += 1
        if len(cks) >= 2:
            prev = cks[-2]
            last.q = last.l > prev.h or last.h < prev.l

    # ------------------------------------------------------------------ #
    # 分型
    # ------------------------------------------------------------------ #

    def _cal_fxs(self):
        cks = self._cl_klines
        fxs: list[FX] = []
        for i in range(1, len(cks) - 1):
            k1, k2, k3 = cks[i - 1], cks[i], cks[i + 1]
            if k2.h > k1.h and k2.h > k3.h:
                fxs.append(
                    FX("ding", k2, [k1, k2, k3], k2.h, index=len(fxs), done=True)
                )
            elif k2.l < k1.l and k2.l < k3.l:
                fxs.append(FX("di", k2, [k1, k2, k3], k2.l, index=len(fxs), done=True))
        # 分型高低点：统一取中间缠论K线高低点（ck 口径）。
        # 官方引擎端点价格 1476/1476 与 ck 口径一致（原始K线区域口径仅 1439/1476，
        # 37 个分歧端点全部指向 ck），且笔构造同类型竞争/成笔价值判定均基于该口径。
        # 分型定义保证中间 ck 必为三 ck 极值，故 ck+middle 与 ck+three 等价。
        for fx in fxs:
            fx.val = fx.k.h if fx.type == "ding" else fx.k.l
        # 最后一个分型的第三根缠论K线若仍是最后一根缠论K线，则其仍可能被后续K线合并，标记未完成
        if fxs and cks and fxs[-1].klines[2] is cks[-1]:
            fxs[-1].done = False
        self._fxs = fxs

