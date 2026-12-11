"""
缠论计算缓存管理页路由（设计方案 Phase 3.2）

功能：
- 监控列表（watchlist）增删改 / 启停
- 缓存条目状态列表 + 手动全量重算 / 失效
- 计算审计（audit_log）查询
- 盘中预热开关（meta: poll_warmup）
"""

from flask import render_template, request
from flask_login import login_required

from chanlun.calc_cache import get_calc_store
from chanlun.cl_utils import query_cl_chart_config

from .auth_utils import admin_required


def register_clcalc_routes(app, calc_tasks):
    """
    注册缠论计算缓存管理页路由（R4：全部收敛到 admin——
    缓存管理影响全局计算基础设施，非管理员仅可读看板数据不可操作）
    """

    @app.route("/clcalc/page")
    @login_required
    @admin_required
    def clcalc_page():
        """缓存管理页"""
        return render_template("calc_cache.html")

    @app.route("/clcalc/status")
    @login_required
    @admin_required
    def clcalc_status():
        """总览状态：CalcStore 可用性 / 预热开关 / 统计"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用（需 CL_ENGINE=opensource）"}
        caches = store.cache_entries(limit=1000)
        audits = store.audit_query(limit=2000)
        return {
            "ok": True,
            "poll_warmup": store.get_meta("poll_warmup", "0") == "1",
            "cache_count": len(caches),
            "degraded_count": sum(1 for c in caches if c["degraded"]),
            "incr_count": sum(1 for c in caches if c["calc_mode"] == "incr"),
            "audit_fail_count": sum(1 for a in audits if a["result"] == "FAIL"),
        }

    @app.route("/clcalc/caches")
    @login_required
    @admin_required  # R4：缓存管理收敛到管理员
    def clcalc_caches():
        """缓存条目状态列表（可按代码过滤）"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        code = request.args.get("code", "").strip()
        return {"ok": True, "caches": store.cache_entries(code=code, limit=500)}

    @app.route("/clcalc/audits")
    @login_required
    @admin_required  # R4：缓存管理收敛到管理员
    def clcalc_audits():
        """审计记录查询（可按代码/检查类型过滤）"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        code = request.args.get("code", "").strip()
        check_type = request.args.get("check_type", "").strip()
        return {
            "ok": True,
            "audits": store.audit_query(code=code, check_type=check_type, limit=500),
        }

    @app.route("/clcalc/watchlist_enable", methods=["POST"])
    @login_required
    @admin_required
    def clcalc_watchlist_enable():
        """watchlist 启停切换"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        market = request.form["market"]
        code = request.form["code"]
        enabled = request.form.get("enabled", "0") == "1"
        ok = store.watchlist_set_enabled(market, code, enabled)
        return {"ok": ok}

    @app.route("/clcalc/cache_invalidate", methods=["POST"])
    @login_required
    @admin_required
    def clcalc_cache_invalidate():
        """手动失效单条缓存（下次查询自动全量重建）"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        ok = store.invalidate_result(
            request.form["market"],
            request.form["code"],
            request.form["frequency"],
            request.form["config_hash"],
        )
        return {"ok": ok}

    @app.route("/clcalc/cache_full_recalc", methods=["POST"])
    @login_required
    @admin_required
    def clcalc_cache_full_recalc():
        """手动全量重算（force_full，跳过新鲜度检查）"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        market = request.form["market"]
        code = request.form["code"]
        frequency = request.form["frequency"]
        try:
            wl = {
                w["code"]: w
                for w in store.watchlist_list()
                if w["market"] == market
            }
            cl_config = (
                wl[code]["cl_config"] if wl.get(code, {}).get("cl_config")
                else query_cl_chart_config(market, code)
            )
            res = calc_tasks._calc_one(  # noqa: SLF001
                market, code, frequency, cl_config,
                force_full=True, audit_type="manual",
            )
            if res == "fail":
                return {"ok": False, "msg": "计算失败，详见审计日志"}
            return {"ok": True, "msg": "full" if res == "ok" else "skip（无K线数据）"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"计算异常：{e}"}

    @app.route("/clcalc/poll_warmup_switch", methods=["POST"])
    @login_required
    @admin_required
    def clcalc_poll_warmup_switch():
        """盘中预热开关切换（默认关闭）"""
        store = get_calc_store()
        if store is None:
            return {"ok": False, "msg": "CalcStore 未启用"}
        on = request.form.get("enabled", "0") == "1"
        ok = store.set_meta("poll_warmup", "1" if on else "0")
        return {"ok": ok}
