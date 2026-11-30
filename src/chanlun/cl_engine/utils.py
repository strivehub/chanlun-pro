"""
通用工具域：配置读取（'0'/'1' 布尔语义）、线高低点区间设置。

方法自 chanlun.cl_opensource.CL 原样搬迁（2026-11-30 重构），零行为变更；
跨域调用经 self 由组合类 chanlun.cl_opensource.CL 解析，本模块不依赖其它 Mixin。
"""



class UtilsMixin:
    """通用工具域：配置读取（'0'/'1' 布尔语义）、线高低点区间设置。"""

    def _cfg_bool(self, key: str, default=False) -> bool:
        """配置布尔解析：官方 query config 值为字符串 '0'/'1'（'0' 是 truthy，
        直接 truthiness 判断会误启用——xd_allow_split_zs_kz='0' 曾致线段多拆
        18 样本 0.875 vs 0.9704，tests/xd_hybrid_30m.py）"""
        v = self._config.get(key, default)
        if isinstance(v, str):
            return v.strip().lower() not in ("0", "false", "no", "off", "")
        return bool(v)

    def _set_line_highlow(self, line, qj_config: str):
        """
        按区间配置设置线（笔/段）的 high/low
        """
        if qj_config in ("bi_qj_dd", "xd_qj_dd", "zsd_qj_dd"):
            line.high = max(line.start.val, line.end.val)
            line.low = min(line.start.val, line.end.val)
        elif qj_config in ("bi_qj_ck", "xd_qj_ck", "zsd_qj_ck"):
            cks = self._cl_klines[line.start.k.index : line.end.k.index + 1]
            if cks:
                line.high = max(ck.h for ck in cks)
                line.low = min(ck.l for ck in cks)
            else:
                line.high = max(line.start.val, line.end.val)
                line.low = min(line.start.val, line.end.val)
        else:  # 原始K线区间
            srcs = self._klines[line.start.k.k_index : line.end.k.k_index + 1]
            if srcs:
                line.high = max(k.h for k in srcs)
                line.low = min(k.l for k in srcs)
            else:
                line.high = max(line.start.val, line.end.val)
                line.low = min(line.start.val, line.end.val)
