"""
自研开源缠论计算引擎（与加密核心相互独立）

依据公开的缠论理论与本仓库明文接口契约（cl_interface.py）实现，不依赖
pyarmor_runtime_005445 与加密核心模块。

启用方式：
    设置环境变量 CL_ENGINE=opensource ，src/chanlun/cl.py 分发器会转而导入本模块；
    不设置时行为完全不变（仍走加密核心路径）。

实现范围（MVP）：
    * K线包含关系合并（缠论K线，含缺口标记）
    * 顶底分型识别（支持 fx_qy / fx_qj 区间配置）
    * 笔：老笔 / 新笔 / 简单笔 / 顶底成笔（fx_bh 默认全接受，另支持 fx_cd_no）
    * 线段：官方黑盒逆向算法（process_up_line 增量状态机 + 段内中枢合法性检查拆分）
    * 中枢：标准中枢（zs_type_bz）与段内中枢（zs_type_dn），zs_cd 前三段/全段重叠
    * 买卖点：一 / 二 / 三类买卖点（按默认配置开关）及类二 / 类三买卖点
    * 背驰：盘整背驰 / 趋势背驰（MACD 柱力度比较）
    * MACD 指标：dif / dea / hist，按原始K线索引对齐

未实现（接口保留，返回空值，不报错）：
    * 走势段 / 趋势段 / 走势段中枢 / 趋势段中枢 / 最后中枢倒推
    * 笔拆分（重叠K拆分）/ 递归级别

计算策略：
    process_klines 将传入K线与已存储K线按时间合并（传入的优先）后重算。
    笔/线段层走 replica 状态机快照续放（对已有实例只喂尾部K线，O(Δ) 真增量），
    缠论K线/分型/中枢/指标/买卖点层按合并后全量数据重算；
    增量与全量的等价性由 tests 等价性门禁与 calc_cache 影子对账守护。
"""

import datetime
import pickle

import numpy as np
import pandas as pd

from chanlun.cl_interface import (
    BI,
    BC,
    CLKline,
    FX,
    ICL,
    Kline,
    MMD,
    TZXL,
    XD,
    XLFX,
    ZS,
    Config,
    compare_ld_beichi,
    query_macd_ld,
    user_custom_mmd,
)

# 域实现拆分至 chanlun.cl_engine 包（2026-11-30 重构，方法整段原样搬迁，零行为变更）
from chanlun.cl_engine.bi import BiMixin
from chanlun.cl_engine.idx import IdxMixin
from chanlun.cl_engine.klines import KLinesMixin
from chanlun.cl_engine.mmd import MmdMixin
from chanlun.cl_engine.utils import UtilsMixin
from chanlun.cl_engine.xd import XdMixin
from chanlun.cl_engine.zs import ZsMixin

# 默认配置与 web 端 query_cl_chart_config 的默认值保持一致
DEFAULT_CONFIG: dict = {
    "kline_qk": "none",
    "judge_zs_qs_level": "1",
    "kline_type": "kline_default",
    "fx_qy": "fx_qy_three",
    "fx_qj": "fx_qj_k",
    "fx_bh": "fx_bh_yes",
    "bi_type": "bi_type_old",
    "bi_bzh": "bi_bzh_yes",
    "bi_qj": "bi_qj_dd",
    "bi_fx_cgd": "bi_fx_cgd_yes",
    "xd_qj": "xd_qj_dd",
    "zsd_qj": "zsd_qj_dd",
    "xd_allow_bi_pohuai": "yes",
    # 线段拆分规则（官方黑盒默认值）
    "xd_allow_split_no_highlow": True,
    "xd_allow_split_zs_kz": False,
    "xd_allow_split_zs_more_line": True,
    "xd_allow_split_zs_no_direction": True,
    "xd_zs_max_lines_split": 11,
    "zs_bi_type": ["zs_type_bz"],
    "zs_xd_type": ["zs_type_bz"],
    "zs_qj": "zs_qj_dd",
    "zs_cd": "zs_cd_three",
    "zs_wzgx": "zs_wzgx_gd",
    "idx_macd_fast": 12,
    "idx_macd_slow": 26,
    "idx_macd_signal": 9,
    # 买卖点开关
    "cl_mmd_cal_qs_1mmd": "1",
    "cl_mmd_cal_qs_not_lh_2mmd": "1",
    "cl_mmd_cal_1mmd_not_lh_2mmd": "1",
    "cl_mmd_cal_not_in_zs_3mmd": "1",
}

class CL(
    UtilsMixin,
    KLinesMixin,
    BiMixin,
    XdMixin,
    ZsMixin,
    MmdMixin,
    IdxMixin,
    ICL,
):
    """
    自研开源缠论计算引擎
    """

    def __init__(
        self,
        code: str,
        frequency: str,
        config: dict | None = None,
        start_datetime: datetime.datetime | None = None,
    ):
        self._code = code
        self._frequency = frequency
        self._config: dict = dict(DEFAULT_CONFIG)
        if config is not None:
            self._config.update(config)
        self._start_datetime = start_datetime

        self._klines: list[Kline] = []
        self._cl_klines: list[CLKline] = []
        self._fxs: list[FX] = []
        self._bis: list[BI] = []
        self._xds: list[XD] = []
        self._bi_zss: dict[str, list[ZS]] = {}
        self._xd_zss: dict[str, list[ZS]] = {}
        self._idx: dict = {}

    # ------------------------------------------------------------------ #
    # 数据输入
    # ------------------------------------------------------------------ #

    def process_klines(self, klines: pd.DataFrame):
        """
        计算k线缠论数据，可增量多次调用。
        传入K线与已存储K线按时间合并（传入的优先），然后重算：
        笔/线段层 replica 快照续放（真增量 O(Δ)），其余层按合并后数据重算。
        重复已计算的K线会自动跳过，最后一根K线会进行更新。

        返回 self，与官方引擎的链式调用契约保持一致
        （如 backtest_klines.py 中 `cl.CL(...).process_klines(klines)` 的用法）。
        """
        if klines is None or len(klines) == 0:
            return self
        df = klines.copy()
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date")

        stored: dict[datetime.datetime, Kline] = {k.date: k for k in self._klines}
        for _, row in df.iterrows():
            d = row["date"].to_pydatetime()
            stored[d] = Kline(
                0,
                d,
                float(row["high"]),
                float(row["low"]),
                float(row["open"]),
                float(row["close"]),
                float(row["volume"]),
            )
        ks = [stored[d] for d in sorted(stored.keys())]
        for i, k in enumerate(ks):
            k.index = i
        self._klines = ks

        self._cal_cl_klines()
        self._cal_fxs()
        self._cal_bis()
        self._cal_xds()
        self._cal_zss()
        # MACD 指标须先于买卖点计算（背驰判断依赖指标数组）
        self._cal_idx()
        self._cal_mmds()
        return self

    # ------------------------------------------------------------------ #
    # ICL 接口实现
    # ------------------------------------------------------------------ #

    def get_code(self) -> str:
        return self._code

    def get_frequency(self) -> str:
        return self._frequency

    def get_config(self) -> dict:
        return self._config

    def get_src_klines(self) -> list[Kline]:
        return self._klines

    def get_klines(self) -> list[Kline]:
        if self._config.get("kline_type") == Config.KLINE_TYPE_CHANLUN.value:
            return self._cl_klines
        return self._klines

    def get_cl_klines(self) -> list[CLKline]:
        return self._cl_klines

    def get_idx(self) -> dict:
        return self._idx

    def get_fxs(self) -> list[FX]:
        return self._fxs

    def get_bis(self) -> list[BI]:
        return self._bis

    def get_xds(self) -> list[XD]:
        return self._xds

    def get_zsds(self) -> list[XD]:
        # 走势段：MVP 未实现
        return []

    def get_qsds(self) -> list[XD]:
        # 趋势段：MVP 未实现
        return []

    def get_bi_zss(self, zs_type: str | None = None) -> list[ZS]:
        if zs_type is None:
            zs_type = (self._config["zs_bi_type"] or [Config.ZS_TYPE_BZ.value])[0]
        return self._bi_zss.get(zs_type, [])

    def get_xd_zss(self, zs_type: str | None = None) -> list[ZS]:
        if zs_type is None:
            zs_type = (self._config["zs_xd_type"] or [Config.ZS_TYPE_BZ.value])[0]
        return self._xd_zss.get(zs_type, [])

    def get_zsd_zss(self) -> list[ZS]:
        return []

    def get_qsd_zss(self) -> list[ZS]:
        return []

    def get_last_bi_zs(self) -> ZS | None:
        # 最后中枢倒推：MVP 未实现
        return None

    def get_last_xd_zs(self) -> ZS | None:
        return None
