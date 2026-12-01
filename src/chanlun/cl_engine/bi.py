"""
笔计算域：默认桥接 cl_bi_replica 增量状态机（官方黑盒逆向复刻），
映射失败时回退静态笔算法。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""

import pandas as pd

from chanlun.cl_interface import (
    BI,
    CLKline,
    FX,
    Config,
)


def _noop_none(*_a, **_k):
    """replica 桩函数：模块级具名（lambda 不可 pickle，会破坏 CL 状态持久化）"""
    return None


def _noop_false(*_a, **_k):
    return False


def _noop_true(*_a, **_k):
    return True


class BiMixin:
    """笔计算域：默认桥接 cl_bi_replica 增量状态机（官方黑盒逆向复刻），"""

    # ------------------------------------------------------------------ #
    # 笔
    # ------------------------------------------------------------------ #

    def _valid_bi(self, f1: FX, f2: FX) -> bool:
        """
        判断两个分型是否构成一笔
        """
        # 价格方向合理性
        if f1.type == "di" and f2.val <= f1.val:
            return False
        if f1.type == "ding" and f2.val >= f1.val:
            return False
        # 分型包含关系检查（默认 fx_bh_yes 全部接受）
        fx_bh = self._config["fx_bh"]
        if fx_bh == Config.FX_CD_NO.value:
            # 顶底分型不可重叠
            if f1.type == "ding":
                if f2.high(self._config["fx_qj"], self._config["fx_qy"]) < f1.low(
                    self._config["fx_qj"], self._config["fx_qy"]
                ):
                    return False
            else:
                if f2.low(self._config["fx_qj"], self._config["fx_qy"]) > f1.high(
                    self._config["fx_qj"], self._config["fx_qy"]
                ):
                    return False
        bi_type = self._config["bi_type"]
        if bi_type == Config.BI_TYPE_OLD.value:
            # 老笔：顶底分型不共用缠论K线，且分型之间至少一根独立缠论K线
            if f2.klines[0].index - f1.klines[-1].index < 2:
                return False
        elif bi_type == Config.BI_TYPE_NEW.value:
            # 新笔：顶底分型不共用缠论K线，且分型之间至少5根原始K线
            if f2.klines[0].index - f1.klines[-1].index < 1:
                return False
            if f2.k.klines[0].index - f1.k.klines[0].index + 1 < 5:
                return False
        elif bi_type == Config.BI_TYPE_JDB.value:
            # 简单笔：分型之间至少5根原始K线
            if f2.k.klines[0].index - f1.k.klines[0].index + 1 < 5:
                return False
        elif bi_type == Config.BI_TYPE_DD.value:
            # 顶底成笔
            pass
        return True

    def _cal_bis(self):
        """笔计算：默认走 CORE 增量状态机复刻（chanlun.cl_bi_replica，官方黑盒逆向
        2024-12-27 版 process_bi 全套：多级确认+回滚+标准/特殊拆分）。

        静态判据构造已证无法复现官方语义（34 变体全负、TP/FP 特征同分布，
        见 tests/bi_30m_diag_report.md）；replica 增量笔在最差 30m 样本上
        0.913 vs 静态 0.792（tests/tolerance_ceiling.md）。
        配置 bi_algo=static 可切回旧静态构造。

        周期默认（2026-11-28 std_split 回溯拆分修复后全周期统一）：
        replica 增量笔全周期全面占优——18 样本 30m 五指标全 ≥97%、
        100 股 30m 笔 0.9991、40 样本 d/w 离线 replica 碾压静态
        （d: bis 1.0000/xds 0.9630/zss 1.0000/mmd 0.9941 vs static 0.9481/0.9086/0.8869/0.9092；
        w: 0.9989/0.9752/1.0000/1.0000 vs 0.9535/0.8926/0.7609/0.8421，
        tests/bi_dw_cascade_ab.py）。此前"d/w 维持静态"结论系 std_split
        回溯拆分 bug 所致（replica 修复前 d/w 笔 0.896/0.877 落败，修复后反转）。
        显式配置 bi_algo=static 保留静态构造回退。
        """
        algo = self._config.get("bi_algo", "replica")
        if algo != "replica":
            return self._cal_bis_static()
        if len(self._klines) < 3:
            self._bis = []
            return
        from chanlun import cl_bi_replica as _rep

        df = pd.DataFrame(
            {
                "date": [k.date for k in self._klines],
                "open": [k.o for k in self._klines],
                "high": [k.h for k in self._klines],
                "low": [k.l for k in self._klines],
                "close": [k.c for k in self._klines],
                "volume": [k.a for k in self._klines],
            }
        )
        rcfg = dict(self._config)
        rcfg.update(
            {
                # 开启 replica 原生线段状态机（逐K线、v20 事件驱动），
                # _cal_xds 直接映射其最终 xds——18 样本离线 + 3 实时样本
                # 原生线段 100% 命中官方（tests/xd_event_vs_native.py），
                # 而本地逐笔前缀重放仅 97%（漏 v20 事件的中间态拆分）
                "__cal_xd": 1,
                "__cal_xd_zss": 0,
                "__cal_xd_mmd": 0,
                "__cal_zsd": 0,
                "__cal_zsd_zss": 0,
                "__cal_zsd_mmd": 0,
                "__cal_qsd": 0,
                "__cal_qsd_zss": 0,
                "__cal_qsd_mmd": 0,
            }
        )
        # 真增量：replica 快照续放（设计方案 5.2）。replica 是逐K线事件驱动状态机，
        # 其 process_klines 契约为"删除最后一根已处理K线并重放"——对已有实例只喂
        # 尾部K线即 O(Δ) 增量，等价性由 calc_cache 等价性门禁（≥50 样本）保证。
        cfg_sig = tuple(sorted((k, str(v)) for k, v in rcfg.items()))
        rcl = getattr(self, "_rep_cl", None)
        if (
            rcl is not None
            and getattr(self, "_rep_cl_cfg_sig", None) == cfg_sig
            and len(rcl.src_klines) > 0
            and len(df) >= len(rcl.src_klines)
            and (df["date"] == rcl.src_klines[-1]["t"]).any()
        ):
            # 续放：从最后一根已处理K线开始喂（replica 会删它并连同新K线重放）
            tail_df = df[df["date"] >= rcl.src_klines[-1]["t"]]
            rcl.process_klines(tail_df)
        else:
            rcl = _rep.CL(code=self._code, frequency=self._frequency, config=rcfg)
            # 笔构造不依赖 zs/mmd/MACD 指标（拆分逻辑中的调用是输出侧副作用），置空加速
            # 必须用模块级具名函数：lambda 不可 pickle，会导致 CL 对象序列化失败
            # （web 查询缓存从未落盘的直接根因，见 缠论计算缓存与增量更新设计方案.md）
            rcl.process_idx = _noop_none
            rcl.process_zs = _noop_false
            rcl.process_mmd = _noop_true
            rcl.process_klines(df)
            self._rep_cl = rcl
            self._rep_cl_cfg_sig = cfg_sig

        # replica 笔端点 -> 本地 FX 对象（ck/fx 层与官方 100% 对齐，按时间+类型映射）
        fx_by_key = {(pd.Timestamp(fx.k.date), fx.type): fx for fx in self._fxs}
        ck_by_date = {pd.Timestamp(ck.date): ck for ck in self._cl_klines}
        ck_by_kidx: dict[int, CLKline] = {}
        for ck in self._cl_klines:
            for rk in ck.klines:
                ck_by_kidx[rk.index] = ck
        map_fail = 0

        def map_fx(rfx) -> FX | None:
            nonlocal map_fail
            key = (pd.Timestamp(rfx.k.date), rfx.type)
            if key in fx_by_key:
                return fx_by_key[key]
            ck = ck_by_date.get(key[0]) or ck_by_kidx.get(rfx.k.k_index)
            if ck is None:
                map_fail += 1
                return None
            prev_ck = self._cl_klines[ck.index - 1] if ck.index > 0 else ck
            nfx = FX(
                rfx.type,
                ck,
                [prev_ck, ck, None],
                ck.h if rfx.type == "ding" else ck.l,
                index=len(self._fxs),
                done=rfx.done,
            )
            self._fxs.append(nfx)
            fx_by_key[key] = nfx
            return nfx

        zs_types = self._config["zs_bi_type"] or [Config.ZS_TYPE_BZ.value]
        bis: list[BI] = []
        for rbi in rcl.bis:
            f1, f2 = map_fx(rbi.start), map_fx(rbi.end)
            if f1 is None or f2 is None:
                continue
            _type = "up" if f1.type == "di" else "down"
            bi = BI(
                start=f1,
                end=f2,
                _type=_type,
                index=len(bis),
                default_zs_type=zs_types[0],
            )
            self._set_line_highlow(bi, self._config["bi_qj"])
            bis.append(bi)
        if map_fail > 0:
            # 端点映射失败（ck 层分叉）——回退静态构造，保证输出完整
            return self._cal_bis_static()
        for bi in bis:
            bi.zs_high, bi.zs_low = bi.high, bi.low
        self._bis = bis

    def _cal_bis_static(self):
        self._rep_cl = None  # 静态笔无 replica 实例，_cal_xds 走前缀重放
        fxs = self._fxs
        bi_fxs: list[FX] = []
        for fx in fxs:
            if not bi_fxs:
                bi_fxs.append(fx)
                continue
            last = bi_fxs[-1]
            if fx.type == last.type:
                # 同类型分型，保留更极端的（严格比较：相等极值保留先出现的分型，
                # 与官方引擎行为一致）
                if (fx.type == "ding" and fx.val > last.val) or (
                    fx.type == "di" and fx.val < last.val
                ):
                    bi_fxs[-1] = fx
                continue
            if self._valid_bi(last, fx):
                bi_fxs.append(fx)
            # 无效则跳过：后续若出现更极端的同向分型会替换 last，被跳过的分型自然被包含

        # 尾部临时端点（对齐官方引擎）：最后一根缠论K线突破末端分型时，
        # 将最后一笔延伸到最新极值；或距末端分型足够远且整体反向时，追加一笔到最新极值。
        # 官方 12/12 抽验样本的最后一笔终点均为最后一根缠论K线的极值。
        if bi_fxs and len(self._cl_klines) >= 2:
            end_k = self._cl_klines[-1]
            last = bi_fxs[-1]
            last_detected_k = self._fxs[-1].k if self._fxs else None
            tail_fx: FX | None = None
            if last.type == "ding" and end_k.h > last.k.h:
                tail_fx = FX(
                    "ding", end_k, [self._cl_klines[-2], end_k, None],
                    end_k.h, index=len(self._fxs), done=False,
                )
                bi_fxs[-1] = tail_fx
            elif (
                last.type == "ding"
                and end_k.index - last.k.index >= 4
                and end_k.l < last.k.l
                and end_k.h < last.k.h
                and (last_detected_k is None or last.k.index != last_detected_k.index)
            ):
                tail_fx = FX(
                    "di", end_k, [self._cl_klines[-2], end_k, None],
                    end_k.l, index=len(self._fxs), done=False,
                )
                bi_fxs.append(tail_fx)
            elif last.type == "di" and end_k.l < last.k.l:
                tail_fx = FX(
                    "di", end_k, [self._cl_klines[-2], end_k, None],
                    end_k.l, index=len(self._fxs), done=False,
                )
                bi_fxs[-1] = tail_fx
            elif (
                last.type == "di"
                and end_k.index - last.k.index >= 4
                and end_k.h > last.k.h
                and end_k.l > last.k.l
                and (last_detected_k is None or last.k.index != last_detected_k.index)
            ):
                tail_fx = FX(
                    "ding", end_k, [self._cl_klines[-2], end_k, None],
                    end_k.h, index=len(self._fxs), done=False,
                )
                bi_fxs.append(tail_fx)
            if tail_fx is not None:
                self._fxs.append(tail_fx)

        bis: list[BI] = []
        zs_types = self._config["zs_bi_type"] or [Config.ZS_TYPE_BZ.value]
        for i in range(len(bi_fxs) - 1):
            f1, f2 = bi_fxs[i], bi_fxs[i + 1]
            _type = "up" if f1.type == "di" else "down"
            bi = BI(
                start=f1,
                end=f2,
                _type=_type,
                index=len(bis),
                default_zs_type=zs_types[0],
            )
            self._set_line_highlow(bi, self._config["bi_qj"])
            bis.append(bi)
        # zs_qj 中枢区间高低（MVP 与笔区间一致）
        for bi in bis:
            bi.zs_high, bi.zs_low = bi.high, bi.low
        self._bis = bis
