"""
可视化回测面板：REST API 路由

设计见《可视化回测面板设计方案.md》4.5 API 清单：
- 任务列表/新建/取消/重跑/删除（操作转发给 BacktestTasks）
- 结果查询（result/positions/orders/equity_chart/kline）：按需从 pkl 文件
  BackTest().load() 恢复完整回测对象后提取（ADR2：DB 只存摘要）
- 所有 JSON 输出前过 _json_safe（NaN/inf/np 类型清洗，防前端解析崩溃）
"""

import json
import math
import os

from flask import render_template, request
from flask_login import current_user, login_required

from chanlun import fun
from chanlun.backtesting.backtest import BackTest
from chanlun.backtesting.strategy_registry import strategy_info_list
from chanlun.cl_utils import query_cl_chart_config
from chanlun.db import TableByBacktestTask, db

log = fun.get_logger()

# 市场默认基准代码（新建任务未指定 base_code 时使用）
_DEFAULT_BASE_CODES = {
    "a": "SH.000001",
    "hk": "HK.00700",
    "us": "AAPL",
    "futures": "KQ.m@SHFE.rb",
    "currency": "BTC/USDT",
}

# 买卖点中文名（与引擎 result() 中的映射保持一致）
_MMD_NAMES = {
    "1buy": "一类买点",
    "2buy": "二类买点",
    "l2buy": "类二类买点",
    "3buy": "三类买点",
    "l3buy": "类三类买点",
    "down_bi_bc_buy": "下跌笔背驰",
    "down_xd_bc_buy": "下跌线段背驰",
    "down_pz_bc_buy": "下跌盘整背驰",
    "down_qs_bc_buy": "下跌趋势背驰",
    "1sell": "一类卖点",
    "2sell": "二类卖点",
    "l2sell": "类二类卖点",
    "3sell": "三类卖点",
    "l3sell": "类三类卖点",
    "up_bi_bc_sell": "上涨笔背驰",
    "up_xd_bc_sell": "上涨线段背驰",
    "up_pz_bc_sell": "上涨盘整背驰",
    "up_qs_bc_sell": "上涨趋势背驰",
}

# 持仓明细表返回列（顺序即前端展示顺序）
_POSITION_COLUMNS = [
    "code",
    "mmd",
    "type",
    "open_datetime",
    "open_msg",
    "price",
    "close_datetime",
    "close_price",
    "close_msg",
    "amount",
    "profit",
    "profit_rate",
    "max_profit_rate",
    "max_loss_rate",
    "fee",
]


def _json_safe(obj):
    """
    递归清洗成可安全 JSON 序列化的结构：
    NaN/inf -> None；numpy 标量 -> python 标量；DataFrame/datetime -> 转换
    """
    if obj is None:
        return None
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    if isinstance(obj, (int, float, str, bool)):
        # numpy 标量（np.float64 等）是 int/float 的子类或可安全落入这里
        try:
            if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
                return None
        except Exception:  # noqa: BLE001
            return None
        return obj
    if hasattr(obj, "item"):
        # numpy 标量
        try:
            return _json_safe(obj.item())
        except Exception:  # noqa: BLE001
            return None
    if isinstance(obj, dict):
        return {str(_k): _json_safe(_v) for _k, _v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(_v) for _v in obj]
    # datetime 等其它类型统一转字符串
    return str(obj)


def _task_brief(t: TableByBacktestTask) -> dict:
    """任务行 -> 列表 JSON（不含大字段）"""
    return {
        "id": t.id,
        "task_name": t.task_name,
        "strategy_id": t.strategy_id,
        "mode": t.mode,
        "market": t.market,
        "base_code": t.base_code,
        "codes": json.loads(t.codes) if t.codes else [],
        "frequencys": json.loads(t.frequencys) if t.frequencys else [],
        "start_datetime": t.start_datetime,
        "end_datetime": t.end_datetime,
        "init_balance": t.init_balance,
        "fee_rate": t.fee_rate,
        "max_pos": t.max_pos,
        "buy_delay_mode": t.buy_delay_mode,
        "state": t.state,
        "progress": t.progress,
        "progress_msg": t.progress_msg,
        "total_return": t.total_return,
        "annual_return": t.annual_return,
        "max_ddpercent": t.max_ddpercent,
        "sharpe_ratio": t.sharpe_ratio,
        "win_rate": t.win_rate,
        "total_fee": t.total_fee,
        "trade_num": t.trade_num,
        "elapsed": t.elapsed,
        "err_msg": t.err_msg,
        "create_dt": fun.datetime_to_str(t.create_dt) if t.create_dt else "",
        "finish_dt": fun.datetime_to_str(t.finish_dt) if t.finish_dt else "",
    }


def _get_task(task_id: str, user_id: int = None) -> TableByBacktestTask | None:
    """按任务 id 取任务行；传 user_id 时仅匹配本人任务（ISO-R3，跨用户按不存在处理）"""
    with db.Session() as session:
        _q = session.query(TableByBacktestTask).filter(
            TableByBacktestTask.id == task_id
        )
        if user_id is not None:
            _q = _q.filter(TableByBacktestTask.user_id == user_id)
        return _q.first()


def _load_bt(task: TableByBacktestTask) -> BackTest:
    """从 pkl 文件恢复完整回测对象（每次请求按需加载，无状态）"""
    bt = BackTest()
    bt.load(task.pkl_file)
    return bt


def _risk_params(params) -> tuple:
    """表单风控参数：空/非法值 -> None（不启用）"""
    def _f(name):
        v = (params.get(name) or "").strip()
        if not v:
            return None
        try:
            return float(v)
        except ValueError:
            return None

    def _i(name):
        v = (params.get(name) or "").strip()
        if not v:
            return None
        try:
            v = float(v)
            return int(v) if v == int(v) else None
        except ValueError:
            return None

    return _f("stop_loss_pct"), _f("take_profit_pct"), _i("max_hold_days")


def _extra_metrics(bt: BackTest) -> dict:
    """
    轻量扩展指标（B 轻量版）：
    - excess_return 超额收益：总收益 - 基准收益
    - profit_factor 盈亏比：盈利单利润和 / 亏损单亏损和
    - avg_hold_days 平均持仓天数：已平仓持仓的自然日均值
    """
    # 注意：excess_return 不在此计算（由调用方用 total/base_return 求差），避免覆盖
    metrics = {"profit_factor": None, "avg_hold_days": None}
    try:
        df = bt.positions()
        if df is not None and len(df) > 0:
            profits = df["profit"].astype(float)
            win_sum = profits[profits > 0].sum()
            loss_sum = abs(profits[profits < 0].sum())
            if loss_sum > 0:
                metrics["profit_factor"] = round(win_sum / loss_sum, 2)
            elif win_sum > 0:
                metrics["profit_factor"] = None  # 无亏损单，盈亏比无意义
            open_dt = df["open_datetime"]
            close_dt = df["close_datetime"]
            held = [
                (c - o).days
                for o, c in zip(open_dt, close_dt)
                if o is not None and c is not None
            ]
            if held:
                metrics["avg_hold_days"] = round(sum(held) / len(held), 1)
    except Exception as e:  # noqa: BLE001
        log.error(f"计算扩展指标异常：{e}")
    return metrics


def _mmd_stats(bt: BackTest) -> list[dict]:
    """买卖点分类统计（从 trader.results 汇总，trade/signal 模式通用）"""
    rows = []
    for _mmd, _r in bt.trader.results.items():
        _win, _loss = _r["win_num"], _r["loss_num"]
        _win_balance, _loss_balance = _r["win_balance"], _r["loss_balance"]
        _total = _win + _loss
        if _total == 0:
            continue
        rows.append(
            {
                "mmd": _mmd,
                "name": _MMD_NAMES.get(_mmd, _mmd),
                "trade_num": _total,
                "win_num": _win,
                "loss_num": _loss,
                "win_rate": round(_win / _total * 100, 2),
                "win_balance": _win_balance,
                "loss_balance": _loss_balance,
                "net_profit": _win_balance - _loss_balance,
                "profit_ratio": (
                    round(_win_balance / _loss_balance, 2) if _loss_balance > 0 else None
                ),
            }
        )
    rows.sort(key=lambda r: r["trade_num"], reverse=True)
    return rows


def register_backtest_task_routes(app, backtest_tasks):
    """
    注册可视化回测面板路由

    :param app: Flask app
    :param backtest_tasks: BacktestTasks 实例（create_app 中创建）
    """

    @app.route("/backtest_task")
    @login_required
    def backtest_task_page():
        """回测面板页"""
        return render_template("backtest_task.html")

    @app.route("/backtest_task/strategys")
    @login_required
    def backtest_task_strategys():
        """策略注册表（新建任务表单用）"""
        return _json_safe({"ok": True, "strategys": strategy_info_list()})

    @app.route("/backtest_task/list")
    @login_required
    def backtest_task_list():
        """任务列表（按创建时间倒序）"""
        with db.Session() as session:
            tasks = (
                session.query(TableByBacktestTask)
                .filter(TableByBacktestTask.user_id == current_user.user_id)  # ISO-R3
                .order_by(TableByBacktestTask.create_dt.desc())
                .limit(500)
                .all()
            )
            rows = [_task_brief(t) for t in tasks]
        return _json_safe({"ok": True, "tasks": rows})

    @app.route("/backtest_task/add", methods=["POST"])
    @login_required
    def backtest_task_add():
        """新建回测任务"""
        params = request.form
        market = params.get("market", "a")
        try:
            codes = json.loads(params.get("codes", "[]"))
            frequencys = json.loads(params.get("frequencys", "[]"))
        except json.JSONDecodeError as e:
            return _json_safe({"ok": False, "msg": f"codes/frequencys JSON 解析失败：{e}"})
        if isinstance(codes, str):
            codes = [c.strip() for c in codes.replace("，", ",").split(",") if c.strip()]
        if isinstance(frequencys, str):
            frequencys = [
                f.strip() for f in frequencys.replace("，", ",").split(",") if f.strip()
            ]

        cl_config_str = params.get("cl_config", "").strip()
        if cl_config_str:
            try:
                cl_config = json.loads(cl_config_str)
            except json.JSONDecodeError as e:
                return _json_safe({"ok": False, "msg": f"缠论配置 JSON 解析失败：{e}"})
        else:
            # 未指定则使用市场级默认缠论配置
            cl_config = query_cl_chart_config(market, "----")

        base_code = params.get("base_code", "").strip()
        if not base_code:
            base_code = _DEFAULT_BASE_CODES.get(market, codes[0] if codes else "")

        stop_loss_pct, take_profit_pct, max_hold_days = _risk_params(params)
        try:
            ok, msg, task_id = backtest_tasks.add_task(
                task_name=params.get("task_name", "").strip(),
                strategy_id=params.get("strategy_id", ""),
                mode=params.get("mode", "trade"),
                market=market,
                base_code=base_code,
                codes=codes,
                frequencys=frequencys,
                start_datetime=params.get("start_datetime", ""),
                end_datetime=params.get("end_datetime", ""),
                init_balance=float(params.get("init_balance", 1000000)),
                fee_rate=float(params.get("fee_rate", 0.0005)),
                max_pos=int(params.get("max_pos", 5)),
                buy_delay_mode=params.get("buy_delay_mode", "confirm_next"),
                cl_config=cl_config,
                stop_loss_pct=stop_loss_pct,
                take_profit_pct=take_profit_pct,
                max_hold_days=max_hold_days,
                user_id=current_user.user_id,  # ISO-R3：任务归属当前用户
            )
        except (TypeError, ValueError) as e:
            return _json_safe({"ok": False, "msg": f"参数格式错误：{e}"})
        return _json_safe({"ok": ok, "msg": msg, "task_id": task_id})

    @app.route("/backtest_task/cancel/<task_id>", methods=["POST"])
    @login_required
    def backtest_task_cancel(task_id):
        ok, msg = backtest_tasks.cancel_task(task_id, user_id=current_user.user_id)
        return _json_safe({"ok": ok, "msg": msg})

    @app.route("/backtest_task/rerun/<task_id>", methods=["POST"])
    @login_required
    def backtest_task_rerun(task_id):
        ok, msg, new_task_id = backtest_tasks.rerun_task(
            task_id, user_id=current_user.user_id
        )
        return _json_safe({"ok": ok, "msg": msg, "task_id": new_task_id})

    @app.route("/backtest_task/del/<task_id>", methods=["POST"])
    @login_required
    def backtest_task_del(task_id):
        ok, msg = backtest_tasks.del_task(task_id, user_id=current_user.user_id)
        return _json_safe({"ok": ok, "msg": msg})

    # ------------------------------------------------------------------ #
    # 结果查询（按需 load pkl）
    # ------------------------------------------------------------------ #

    @app.route("/backtest_task/result/<task_id>")
    @login_required
    def backtest_task_result(task_id):
        """指标总览：卡片指标 + 买卖点分类统计"""
        task = _get_task(task_id, user_id=current_user.user_id)  # ISO-R3
        if task is None:
            return _json_safe({"ok": False, "msg": "任务不存在"})
        if task.state != "已完成":
            return _json_safe({"ok": False, "msg": f"任务状态为【{task.state}】，无结果"})
        try:
            bt = _load_bt(task)
            res = bt.result(is_print=False)
        except Exception as e:  # noqa: BLE001
            log.error(f"加载回测结果异常 {task_id}：{e}")
            return _json_safe({"ok": False, "msg": f"加载回测结果异常：{e}"})

        # 标量指标卡片（去掉 start_date/end_date 等非卡片字段）
        summary = {
            "mode": res.get("mode"),
            "init_balance": res.get("init_balance"),
            "end_balance": res.get("end_balance"),
            "total_return": res.get("total_return"),
            "annual_return": res.get("annual_return"),
            "max_ddpercent": res.get("max_ddpercent"),
            "sharpe_ratio": res.get("sharpe_ratio"),
            "return_drawdown_ratio": res.get("return_drawdown_ratio"),
            "base_return": res.get("base_return"),
            "total_fee": res.get("total_fee"),
        }
        # B 轻量版扩展指标：超额收益/盈亏比/平均持仓天数
        _tr = res.get("total_return")
        _br = res.get("base_return")
        if _tr is not None and _br is not None:
            summary["excess_return"] = round(_tr - _br, 2)
        summary.update(_extra_metrics(bt))
        return _json_safe(
            {
                "ok": True,
                "task": _task_brief(task),
                "summary": summary,
                "mmd_stats": _mmd_stats(bt),
            }
        )

    @app.route("/backtest_task/positions/<task_id>")
    @login_required
    def backtest_task_positions(task_id):
        """持仓明细（服务端分页）"""
        task = _get_task(task_id, user_id=current_user.user_id)  # ISO-R3
        if task is None:
            return _json_safe({"ok": False, "msg": "任务不存在"})
        if task.state != "已完成":
            return _json_safe({"ok": False, "msg": f"任务状态为【{task.state}】，无结果"})
        page = max(int(request.args.get("page", 1)), 1)
        size = min(max(int(request.args.get("size", 20)), 1), 200)
        code = request.args.get("code") or None
        try:
            bt = _load_bt(task)
            df = bt.positions(code=code)
        except Exception as e:  # noqa: BLE001
            log.error(f"加载回测持仓异常 {task_id}：{e}")
            return _json_safe({"ok": False, "msg": f"加载回测持仓异常：{e}"})

        total = len(df)
        start = (page - 1) * size
        rows = df.iloc[start : start + size].to_dict(orient="records")
        # 统一列顺序，缺失列补 "--"
        for _r in rows:
            for _col in _POSITION_COLUMNS:
                _r.setdefault(_col, "--")
        rows = [{_k: _r.get(_k) for _k in _POSITION_COLUMNS} for _r in rows]
        return _json_safe(
            {"ok": True, "total": total, "page": page, "size": size, "rows": rows}
        )

    @app.route("/backtest_task/orders/<task_id>")
    @login_required
    def backtest_task_orders(task_id):
        """订单明细"""
        task = _get_task(task_id, user_id=current_user.user_id)  # ISO-R3
        if task is None:
            return _json_safe({"ok": False, "msg": "任务不存在"})
        if task.state != "已完成":
            return _json_safe({"ok": False, "msg": f"任务状态为【{task.state}】，无结果"})
        try:
            bt = _load_bt(task)
            df = bt.orders()
        except Exception as e:  # noqa: BLE001
            log.error(f"加载回测订单异常 {task_id}：{e}")
            return _json_safe({"ok": False, "msg": f"加载回测订单异常：{e}"})
        rows = df.to_dict(orient="records")
        return _json_safe({"ok": True, "total": len(rows), "rows": rows})

    @app.route("/backtest_task/equity_chart/<task_id>")
    @login_required
    def backtest_task_equity_chart(task_id):
        """资金曲线 echarts option（引擎 backtest_charts 直出）"""
        task = _get_task(task_id, user_id=current_user.user_id)  # ISO-R3
        if task is None:
            return _json_safe({"ok": False, "msg": "任务不存在"})
        if task.state != "已完成":
            return _json_safe({"ok": False, "msg": f"任务状态为【{task.state}】，无结果"})
        try:
            bt = _load_bt(task)
            chart = bt.backtest_charts()
            # 引擎 backtest_charts 直接返回 dump_options() 的 JSON 字符串；
            # Jupyter/VSCode 环境下返回 render_notebook() 对象，需再 dump
            if isinstance(chart, str):
                options = json.loads(chart)
            else:
                options = json.loads(chart.dump_options())
        except Exception as e:  # noqa: BLE001
            log.error(f"加载回测资金曲线异常 {task_id}：{e}")
            return _json_safe({"ok": False, "msg": f"加载回测资金曲线异常：{e}"})
        return _json_safe({"ok": True, "options": options})

    @app.route("/backtest_task/kline/<task_id>/<code>/<frequency>")
    @login_required
    def backtest_task_kline(task_id, code, frequency):
        """K线复核：引擎 show_charts 的 echarts option 包一层 HTML 直出（K线缠论图+订单标注）"""
        task = _get_task(task_id, user_id=current_user.user_id)  # ISO-R3
        if task is None:
            return "任务不存在", 404
        if task.state != "已完成":
            return f"任务状态为【{task.state}】，无结果", 400
        try:
            bt = _load_bt(task)
            render = bt.show_charts(code, frequency)
        except Exception as e:  # noqa: BLE001
            log.error(f"加载回测K线异常 {task_id} {code} {frequency}：{e}")
            return f"加载回测K线异常：{e}", 500

        # render_charts 的返回形态：配置了 to_file 时为 HTML 文件路径；
        # 默认（to_file 为空）为 dump_options() 的 JSON 字符串
        if hasattr(render, "dump_options"):  # Jupyter/VSCode 环境下的 notebook 对象
            render = render.dump_options()
        if isinstance(render, str) and render.strip().startswith("{"):
            return (
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<script src='/static/echarts.min.js'></script>"
                "<style>html,body{margin:0;padding:0;width:100%;height:100%;background:#fff}"
                "#chart{width:100%;height:100vh}</style></head><body>"
                "<div id='chart'></div><script>"
                "var chart=echarts.init(document.getElementById('chart'));"
                f"chart.setOption({render});"
                "window.addEventListener('resize',function(){chart.resize()});"
                "</script></body></html>"
            )
        if isinstance(render, str) and render.endswith(".html") and os.path.exists(render):
            with open(render, "r", encoding="utf-8") as f:
                return f.read()
        return f"K线渲染返回了未识别的内容：{str(render)[:200]}", 500
