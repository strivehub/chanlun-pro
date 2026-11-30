"""
MACD 指标域：dif/dea/hist，按原始K线索引对齐。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""

import numpy as np


class IdxMixin:
    """MACD 指标域：dif/dea/hist，按原始K线索引对齐。"""

    # ------------------------------------------------------------------ #
    # MACD 指标
    # ------------------------------------------------------------------ #

    @staticmethod
    def _ema(values: np.ndarray, n: int) -> np.ndarray:
        ema = np.zeros_like(values, dtype=float)
        if len(values) == 0:
            return ema
        alpha = 2.0 / (n + 1)
        ema[0] = values[0]
        for i in range(1, len(values)):
            ema[i] = alpha * values[i] + (1 - alpha) * ema[i - 1]
        return ema

    def _cal_idx(self):
        closes = np.array([k.c for k in self._klines], dtype=float)
        if len(closes) == 0:
            self._idx = {"macd": {"dif": [], "dea": [], "hist": []}}
            return
        fast = int(self._config["idx_macd_fast"])
        slow = int(self._config["idx_macd_slow"])
        signal = int(self._config["idx_macd_signal"])
        ema_fast = self._ema(closes, fast)
        ema_slow = self._ema(closes, slow)
        dif = ema_fast - ema_slow
        dea = self._ema(dif, signal)
        hist = (dif - dea) * 2
        self._idx = {
            "macd": {
                "dif": dif.tolist(),
                "dea": dea.tolist(),
                "hist": hist.tolist(),
            }
        }
