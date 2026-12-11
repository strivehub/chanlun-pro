import datetime
import json
import os
import secrets
import time
import traceback

import pinyin
import pytz
from apscheduler.events import (
    EVENT_ALL,
    EVENT_EXECUTOR_ADDED,
    EVENT_EXECUTOR_REMOVED,
    EVENT_JOB_ADDED,
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_MODIFIED,
    EVENT_JOB_REMOVED,
    EVENT_JOB_SUBMITTED,
    EVENT_JOBSTORE_ADDED,
    EVENT_JOBSTORE_REMOVED,
)
from apscheduler.executors.tornado import TornadoExecutor
from apscheduler.schedulers.tornado import TornadoScheduler
from flask import (
    Flask,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
)
from tzlocal import get_localzone

from chanlun import config, fun, kline_cache, session_mgr
from chanlun.base import Market
from chanlun.calc_cache import get_calc_store
from chanlun.cl_utils import (
    cl_data_to_tv_chart,
    del_cl_chart_config,
    kcharts_frequency_h_l_map,
    query_cl_chart_config,
    set_cl_chart_config,
    web_batch_get_cl_datas,
)
from chanlun.config import get_data_path
from chanlun.db import db
from chanlun.exchange import get_exchange
from chanlun.exchange.stocks_bkgn import StocksBKGN
from chanlun.tools.ai_analyse import AIAnalyse
from chanlun.tools.ai_memo import AIMemoAnalyse
from chanlun.tools.ai_predict import AITrendPredict
from chanlun.tools import jieqi as jieqi_tool
from chanlun.tools import trend_sync
from chanlun.zixuan import ZiXuan

from .admin import admin_bp
from .alert_tasks import AlertTasks
from .auth_utils import admin_required, reauth_required
from .me import me_bp
from .ai_tasks import ai_task_manager
from .backtest_routes import register_backtest_routes
from .calc_tasks import CalcTasks
from .calc_cache_routes import register_clcalc_routes
from .backtest_task_routes import register_backtest_task_routes
from .backtest_tasks import BacktestTasks
from .other_tasks import OtherTasks
from .ths_routes import register_ths_routes
from .tv_storage import tv_storage_bp
from .xuangu_tasks import XuanguTasks

# 已知的不安全密钥，禁止使用（含历史版本硬编码的密钥）
_INSECURE_SECRET_KEYS = {"cl_pro_secret_key"}
# 手动配置密钥时的最小长度要求（自动生成的密钥为 64 位十六进制字符串）
_SECRET_KEY_MIN_LENGTH = 32
# 未配置密钥时，自动生成的密钥保存到数据目录下的该文件
_SECRET_KEY_FILENAME = "secret_key"


def load_secret_key():
    """
    获取 Flask 会话签名密钥

    优先级：环境变量 CL_SECRET_KEY > config.SECRET_KEY > 自动生成
    手动配置的密钥必须为至少 32 位的高熵随机字符串，否则抛出异常终止启动
    未配置时自动生成随机密钥并持久化到数据目录，避免重启后登录状态全部失效
    """
    secret_key = os.environ.get("CL_SECRET_KEY") or getattr(config, "SECRET_KEY", "")
    secret_key = secret_key.strip() if isinstance(secret_key, str) else ""

    if secret_key:
        if (
            secret_key in _INSECURE_SECRET_KEYS
            or len(secret_key) < _SECRET_KEY_MIN_LENGTH
        ):
            raise RuntimeError(
                "配置的 SECRET_KEY 不安全，请使用至少 32 位的高熵随机字符串，可通过 "
                'python -c "import secrets; print(secrets.token_hex(32))" 生成，'
                "或将其留空由程序自动生成"
            )
        return secret_key

    # 未配置密钥，生成随机密钥并持久化，保证重启后会话仍然有效
    key_path = get_data_path() / _SECRET_KEY_FILENAME
    if key_path.is_file():
        secret_key = key_path.read_text(encoding="utf-8").strip()
        if secret_key:
            return secret_key

    secret_key = secrets.token_hex(32)
    key_path.write_text(secret_key, encoding="utf-8")
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    return secret_key


def create_app(test_config=None):
    # 任务对象
    scheduler = TornadoScheduler(timezone=pytz.timezone("Asia/Shanghai"))
    scheduler.add_executor(TornadoExecutor())
    scheduler.my_task_list = {}

    def run_tasks_listener(event):
        state_map = {
            EVENT_EXECUTOR_ADDED: "已添加",
            EVENT_EXECUTOR_REMOVED: "删除调度",
            EVENT_JOBSTORE_ADDED: "已添加",
            EVENT_JOBSTORE_REMOVED: "删除存储",
            EVENT_JOB_ADDED: "已添加",
            EVENT_JOB_REMOVED: "删除作业",
            EVENT_JOB_MODIFIED: "修改作业",
            EVENT_JOB_SUBMITTED: "运行中",
            EVENT_JOB_MAX_INSTANCES: "等待运行",
            EVENT_JOB_EXECUTED: "已完成",
            EVENT_JOB_ERROR: "执行异常",
            EVENT_JOB_MISSED: "未执行",
        }
        if event.code not in state_map:
            return
        if hasattr(event, "job_id"):
            job_id = event.job_id
            if job_id not in scheduler.my_task_list.keys():
                scheduler.my_task_list[job_id] = {
                    "id": job_id,
                    "name": "--",
                    "update_dt": fun.datetime_to_str(datetime.datetime.now()),
                    "next_run_dt": "--",
                    "state": "未知",
                }
            scheduler.my_task_list[job_id]["update_dt"] = fun.datetime_to_str(
                datetime.datetime.now()
            )
            job = scheduler.get_job(event.job_id)
            if job is not None:
                scheduler.my_task_list[job_id]["name"] = job.name
                scheduler.my_task_list[job_id]["next_run_dt"] = fun.datetime_to_str(
                    job.next_run_time
                )
            scheduler.my_task_list[job_id]["state"] = state_map[event.code]
            # print('任务更新', task_list[job_id])
        return

    scheduler.add_listener(run_tasks_listener, EVENT_ALL)
    scheduler.start()

    # 项目中的周期与 tv 的周期对应表
    frequency_maps = {
        "10s": "10S",
        "30s": "30S",
        "1m": "1",
        "2m": "2",
        "3m": "3",
        "5m": "5",
        "10m": "10",
        "15m": "15",
        "30m": "30",
        "60m": "60",
        "120m": "120",
        "3h": "180",
        "4h": "240",
        "d": "1D",
        "2d": "2D",
        "w": "1W",
        "m": "1M",
        "y": "12M",
    }

    resolution_maps = dict(zip(frequency_maps.values(), frequency_maps.keys()))

    # 各个市场支持的时间周期
    market_frequencys = {
        "a": list(get_exchange(Market.A).support_frequencys().keys()),
        "hk": list(get_exchange(Market.HK).support_frequencys().keys()),
        "fx": list(get_exchange(Market.FX).support_frequencys().keys()),
        "us": list(get_exchange(Market.US).support_frequencys().keys()),
        "futures": list(get_exchange(Market.FUTURES).support_frequencys().keys()),
        "ny_futures": list(get_exchange(Market.NY_FUTURES).support_frequencys().keys()),
        "currency": list(get_exchange(Market.CURRENCY).support_frequencys().keys()),
        "currency_spot": list(
            get_exchange(Market.CURRENCY_SPOT).support_frequencys().keys()
        ),
    }

    # 各个交易所默认的标的
    market_default_codes = {
        "a": get_exchange(Market.A).default_code(),
        "hk": get_exchange(Market.HK).default_code(),
        "fx": get_exchange(Market.FX).default_code(),
        "us": get_exchange(Market.US).default_code(),
        "futures": get_exchange(Market.FUTURES).default_code(),
        "ny_futures": get_exchange(Market.NY_FUTURES).default_code(),
        "currency": get_exchange(Market.CURRENCY).default_code(),
        "currency_spot": get_exchange(Market.CURRENCY_SPOT).default_code(),
    }

    # 各个市场的交易时间
    market_session = {
        "a": "24x7",
        "hk": "24x7",
        "fx": "24x7",
        "us": "24x7",
        "futures": "24x7",
        "ny_futures": "24x7",
        "currency": "24x7",
        "currency_spot": "24x7",
    }

    # 各个交易所的时区 统一时区
    market_timezone = {
        "a": "Asia/Shanghai",
        "hk": "Asia/Shanghai",
        "fx": "Asia/Shanghai",
        "us": "America/New_York",
        "futures": "Asia/Shanghai",
        "ny_futures": "Asia/Shanghai",
        "currency": str(get_localzone()),
        "currency_spot": str(get_localzone()),
    }

    market_types = {
        "a": "stock",
        "hk": "stock",
        "fx": "stock",
        "us": "stock",
        "futures": "futures",
        "ny_futures": "futures",
        "currency": "crypto",
        "currency_spot": "crypto",
    }

    # 记录请求次数，超过则返回 no_data
    __history_req_counter = {}
    __is_no_datas = {}

    def __set_symbol_no_data(symbol, flag):
        __is_no_datas[symbol] = flag

    def __get_symbol_no_data(symbol):
        return __is_no_datas.get(symbol, False)

    _alert_tasks = AlertTasks(scheduler)
    _alert_tasks.run()

    _xuangu_tasks = XuanguTasks(scheduler)

    _backtest_tasks = BacktestTasks(scheduler)

    _other_tasks = OtherTasks(scheduler)

    # 缠论计算缓存：交易日 17:01 全量锚点任务（开源引擎下启用）
    _calc_tasks = CalcTasks(scheduler)

    # AI 预测校准对账：每小时 + 启动后延迟执行一次
    from chanlun.tools.ai_verify import start_verify_tasks

    start_verify_tasks(scheduler)

    # 备注AI分析自增强对账（日线基准）：每小时 + 启动后延迟执行一次
    from chanlun.tools.ai_memo import start_memo_verify_tasks

    start_memo_verify_tasks(scheduler)

    __log = fun.get_logger()

    # create and configure the app
    app = Flask(__name__, instance_relative_config=True)
    app.logger.addFilter(
        lambda record: "/static/" not in record.getMessage().lower()
    )  # 过滤静态资源请求日志

    # 请求访问日志：非静态资源请求（页面/回测任务/查询等）记录到
    # logs/web_requests.log（文件）与控制台，含来源IP、方法、路径、
    # 参数摘要、状态码与耗时
    _req_log = fun.get_logger("web_requests.log")

    @app.before_request
    def _req_log_before():
        g._req_start_ts = time.time()

    @app.after_request
    def _req_log_after(resp):
        try:
            _path = request.path
            if _path.startswith("/static/"):
                return resp
            _dur_ms = (time.time() - getattr(g, "_req_start_ts", time.time())) * 1000
            _args = ""
            if request.query_string:
                _args = "?" + request.query_string.decode("utf-8")
            _info = ""
            if request.method == "POST":
                # 表单/JSON 参数摘要（隐藏密码类字段，避免敏感信息落日志）
                _params = {}
                for _k, _v in request.form.items():
                    if "pwd" in _k.lower() or "password" in _k.lower():
                        _params[_k] = "***"
                    else:
                        _params[_k] = _v
                if request.is_json:
                    try:
                        _body = request.get_json(silent=True) or {}
                        if isinstance(_body, dict):
                            for _k, _v in _body.items():
                                if isinstance(_v, (str, int, float, bool)):
                                    _params[_k] = _v
                    except Exception:  # noqa: BLE001
                        pass
                if _params:
                    _info = " " + str(_params)
                    if len(_info) > 300:
                        _info = _info[:300] + "…"
            _req_log.info(
                f"[req] {request.remote_addr} {request.method} "
                f"{_path}{_args}{_info} -> {resp.status_code} ({_dur_ms:.0f}ms)"
            )
        except Exception:  # noqa: BLE001
            pass
        return resp

    # 添加登录验证
    app.secret_key = load_secret_key()
    # 会话 Cookie 安全属性（SameSite 防 CSRF；公网 HTTPS 部署可设 SESSION_COOKIE_SECURE）
    app.config.update(
        SESSION_COOKIE_SAMESITE=getattr(config, "SESSION_COOKIE_SAMESITE", "Lax"),
        SESSION_COOKIE_SECURE=bool(getattr(config, "SESSION_COOKIE_SECURE", False)),
        REMEMBER_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_SECURE=bool(getattr(config, "SESSION_COOKIE_SECURE", False)),
    )
    # 服务器重启登出：启动时清空全部服务端会话登记
    try:
        db.session_del_all()
    except Exception:  # noqa: BLE001
        pass
    login_manager = LoginManager()  # 实例化登录管理对象
    login_manager.init_app(app)  # 初始化应用
    login_manager.login_view = "login_opt"  # 设置用户登录视图函数 endpoint

    class LoginUser(UserMixin):
        """包装 cl_users 真实用户行，供 flask_login 使用。"""

        def __init__(self, user_row) -> None:
            super().__init__()
            self.id = str(user_row.id)
            self.user_id = user_row.id
            self.username = user_row.username
            self.role = user_row.role
            self.level = user_row.level
            self.is_active_user = bool(user_row.is_active)

        @property
        def is_admin(self) -> bool:
            return self.role == "admin"

    @login_manager.user_loader
    def load_user(user_id):
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return None
        user = db.user_get(uid)
        if user is None or not user.is_active:
            return None
        return LoginUser(user)

    def _client_ip() -> str:
        """取真实客户端 IP（反向代理场景优先 X-Forwarded-For 首个）。"""
        fwd = request.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
        return request.remote_addr or ""

    @app.route("/login", methods=["GET", "POST"])
    def login_opt():
        from chanlun import session_mgr, user_auth

        emsg = ""
        if request.method == "POST":
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            remember = request.form.get("remember") == "on"
            res = user_auth.authenticate(db, username, password, ip=_client_ip())
            if res["ok"]:
                user = res["user"]
                # 服务端会话登记（超时/单点/踢下线判定依据）
                sid = session_mgr.new_session_id()
                db.session_add(sid, user.id, user.username, ip=_client_ip())
                # 单点登录：新登录踢掉该用户旧会话（管理员豁免）
                if not session_mgr.is_admin(user.role):
                    db.session_del_by_user(user.id, exclude=sid)
                session["login_sid"] = sid
                login_user(
                    LoginUser(user),
                    remember=remember,
                    duration=(
                        datetime.timedelta(days=session_mgr.remember_days())
                        if remember
                        else None
                    ),
                )
                return redirect("/")
            emsg = res["msg"]

        return render_template("login.html", emsg=emsg)

    @app.before_request
    def _check_login_session():
        """每次请求校验服务端会话：不存在/闲置超时/绝对超时则强制登出。"""
        from flask_login import logout_user

        if not current_user.is_authenticated:
            return None
        sid = session.get("login_sid", "")
        row = db.session_get(sid) if sid else None
        res = session_mgr.check_session(row, current_user.role, session_id=sid)
        if not res["ok"]:
            try:
                if row is not None:
                    db.session_del(sid)
                db.user_log_add(
                    current_user.user_id,
                    current_user.username,
                    "logout",
                    f"会话失效自动登出（{res['reason']}）",
                    ip=_client_ip(),
                )
            except Exception:  # noqa: BLE001
                pass
            logout_user()
            session.clear()
            if request.method == "GET":
                return redirect("/login")
            # AJAX 请求返回 401，由前端跳转登录页
            return {"ok": False, "msg": res["msg"], "action": "session_expired"}, 401
        # 滑动窗口：闲置超时内刷新最后活跃时间（60s 内已刷新过则跳过，减少写库）
        if row is not None and row.last_active_dt is not None:
            if (datetime.datetime.now() - row.last_active_dt).total_seconds() > 60:
                db.session_touch(sid)
        return None

    # CSRF 防护：不安全方法校验 Origin/Referer 同源（OWASP 推荐做法，
    # 与 SameSite=Lax Cookie 构成双层防护；非浏览器客户端无 Origin/Referer 放行）
    _UNSAFE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

    def _same_origin(url: str) -> bool:
        from urllib.parse import urlsplit

        try:
            netloc = urlsplit(url).netloc.lower()
        except ValueError:
            return False
        if not netloc:
            return False
        host = (request.host or "").lower()
        # 默认端口归一化（http 80 / https 443 可省略）
        def _norm(nl):
            if nl.endswith(":80"):
                return nl[:-3]
            if nl.endswith(":443"):
                return nl[:-4]
            return nl
        return _norm(netloc) == _norm(host)

    @app.before_request
    def _check_csrf_origin():
        if request.method not in _UNSAFE_METHODS:
            return None
        origin = request.headers.get("Origin")
        if origin:
            if _same_origin(origin):
                return None
            return {
                "status": "error",
                "message": "跨站请求已拦截（CSRF 防护）",
            }, 403
        referer = request.headers.get("Referer")
        if referer and not _same_origin(referer):
            return {
                "status": "error",
                "message": "跨站请求已拦截（CSRF 防护）",
            }, 403
        return None

    @app.route("/logout")
    @login_required
    def logout():
        from flask_login import current_user, logout_user

        sid = session.get("login_sid", "")
        if sid:
            try:
                db.session_del(sid)
            except Exception:  # noqa: BLE001
                pass
        try:
            db.user_log_add(
                current_user.user_id,
                current_user.username,
                "logout",
                "退出登录",
                ip=_client_ip(),
            )
        except Exception:  # noqa: BLE001
            pass
        logout_user()
        return redirect("/login")

    @app.route("/")
    @login_required
    def index_show():
        """
        首页
        """

        return render_template(
            "index.html",
            market_default_codes=market_default_codes,
            market_frequencys=market_frequencys,
            current_uid=current_user.user_id,
            current_username=current_user.username,
            current_level=current_user.level or "",
            current_is_admin=current_user.is_admin,
        )

    @app.route("/tv/config")
    @login_required
    def tv_config():
        """
        配置项
        """
        frequencys = list(
            set(market_frequencys["a"])
            | set(market_frequencys["hk"])
            | set(market_frequencys["fx"])
            | set(market_frequencys["us"])
            | set(market_frequencys["futures"])
            | set(market_frequencys["currency"])
            | set(market_frequencys["currency_spot"])
        )
        supportedResolutions = [v for k, v in frequency_maps.items() if k in frequencys]
        return {
            "supports_search": True,
            "supports_group_request": False,
            "supported_resolutions": supportedResolutions,
            "supports_marks": True,
            "supports_timescale_marks": True,
            "supports_time": False,
            "exchanges": [
                {"value": "a", "name": "沪深", "desc": "沪深A股"},
                {"value": "hk", "name": "港股", "desc": "港股"},
                {"value": "fx", "name": "外汇", "desc": "外汇"},
                {"value": "us", "name": "美股", "desc": "美股"},
                {"value": "futures", "name": "国内期货", "desc": "国内期货"},
                {"value": "ny_futures", "name": "纽约期货", "desc": "纽约期货"},
                {
                    "value": "currency",
                    "name": "数字货币(Futures)",
                    "desc": "数字货币（合约）",
                },
                {
                    "value": "currency_spot",
                    "name": "数字货币(Spot)",
                    "desc": "数字货币（现货）",
                },
            ],
        }

    @app.route("/tv/symbol_info")
    @login_required
    def tv_symbol_info():
        """
        商品集合信息
        supports_search is True 则不会调用这个接口
        """
        group = request.args.get("group")
        ex = get_exchange(Market(group))
        all_symbols = ex.all_stocks()

        info = {
            "symbol": [s["code"] for s in all_symbols],
            "description": [s["name"] for s in all_symbols],
            "exchange-listed": group,
            "exchange-traded": group,
        }
        return info

    @app.route("/tv/symbols")
    @login_required
    def tv_symbols():
        """
        商品解析
        """
        symbol: str = request.args.get("symbol")
        symbol: list = symbol.split(":")
        market: str = symbol[0].lower()
        code: str = symbol[1]

        ex = get_exchange(Market(market))
        stocks = ex.stock_info(code)

        sector = ""
        industry = ""
        if market == "a":
            try:
                gnbk = ex.stock_owner_plate(code)
                sector = " / ".join([_g["name"] for _g in gnbk["GN"]])
                industry = " / ".join([_h["name"] for _h in gnbk["HY"]])
            except Exception:
                pass

        info = {
            "name": stocks["code"],
            "ticker": f"{market}:{stocks['code']}",
            "full_name": f"{market}:{stocks['code']}",
            "description": stocks["name"],
            "exchange": market,
            "type": market_types[market],
            "session": market_session[market],
            "timezone": market_timezone[market],
            "pricescale": (
                stocks["precision"] if "precision" in stocks.keys() else 1000
            ),
            "visible_plots_set": "ohlcv",
            "supported_resolutions": [
                v for k, v in frequency_maps.items() if k in market_frequencys[market]
            ],
            "intraday_multipliers": [
                "1",
                "2",
                "3",
                "5",
                "10",
                "15",
                "20",
                "30",
                "60",
                "120",
                "240",
            ],
            "seconds_multipliers": [
                "1",
                "2",
                "3",
                "5",
                "10",
                "15",
                "20",
                "30",
                "40",
                "50",
                "60",
            ],
            "daily_multipliers": [
                "1",
                "2",
            ],
            "minmov": 1,
            "minmov2": 0,
            "has_intraday": True,
            "has_seconds": True if market in ["futures", "ny_futures"] else False,
            "has_daily": True,
            "has_weekly_and_monthly": True,
            "sector": sector,
            "industry": industry,
        }
        return info

    @app.route("/tv/search")
    @login_required
    def tv_search():
        """
        商品检索
        """
        query = request.args.get("query")
        type = request.args.get("type")
        exchange = request.args.get("exchange")
        limit = request.args.get("limit")

        ex = get_exchange(Market(exchange))
        all_stocks = ex.all_stocks()

        if exchange in ["currency", "currency_spot"]:
            res_stocks = [
                stock for stock in all_stocks if query.lower() in stock["code"].lower()
            ]
        else:
            res_stocks = [
                stock
                for stock in all_stocks
                if query.lower() in stock["code"].lower()
                or query.lower() in stock["name"].lower()
                or query.lower()
                in "".join([pinyin.get_initial(_p)[0] for _p in stock["name"]]).lower()
            ]
        res_stocks = res_stocks[0 : int(limit)]

        infos = []
        for stock in res_stocks:
            infos.append(
                {
                    "symbol": stock["code"],
                    "name": stock["code"],
                    "full_name": f"{exchange}:{stock['code']}",
                    "description": stock["name"],
                    "exchange": exchange,
                    "ticker": f"{exchange}:{stock['code']}",
                    "type": type,
                    "session": market_session[exchange],
                    "timezone": market_timezone[exchange],
                    "supported_resolutions": [
                        v
                        for k, v in frequency_maps.items()
                        if k in market_frequencys[exchange]
                    ],
                }
            )
        return infos

    @app.route("/tv/history")
    @login_required
    def tv_history():
        """
        K线柱
        """

        symbol = request.args.get("symbol")
        _from = request.args.get("from")
        _to = request.args.get("to")
        resolution = request.args.get("resolution")
        firstDataRequest = request.args.get("firstDataRequest", "false")

        _symbol_res_old_k_time_key = f"{symbol}_{resolution}"

        now_time = time.time()

        s = "ok"
        if int(_from) < 0 and int(_to) < 0:
            s = "no_data"

        if firstDataRequest == "false":
            # 判断在 5 秒内，同一个请求大于 5 次，返回 no_data
            if _symbol_res_old_k_time_key not in __history_req_counter:
                __history_req_counter[_symbol_res_old_k_time_key] = {
                    "counter": 0,
                    "tm": now_time,
                }
            else:
                if __history_req_counter[_symbol_res_old_k_time_key]["counter"] >= 5:
                    __history_req_counter[_symbol_res_old_k_time_key] = {
                        "counter": 0,
                        "tm": now_time,
                    }
                    s = "no_data"
                elif (
                    now_time - __history_req_counter[_symbol_res_old_k_time_key]["tm"]
                    <= 5
                ):
                    __history_req_counter[_symbol_res_old_k_time_key]["counter"] += 1
                    __history_req_counter[_symbol_res_old_k_time_key]["tm"] = now_time
                else:
                    __history_req_counter[_symbol_res_old_k_time_key] = {
                        "counter": 0,
                        "tm": now_time,
                    }
        else:
            __set_symbol_no_data(_symbol_res_old_k_time_key, False)

        if s == "no_data":
            __set_symbol_no_data(_symbol_res_old_k_time_key, True)

        market = symbol.split(":")[0].lower()
        code = symbol.split(":")[1]

        ex = get_exchange(Market(market))

        # 判断当前是否可交易时间
        if firstDataRequest == "false" and ex.now_trading() is False:
            __set_symbol_no_data(_symbol_res_old_k_time_key, True)
            return {"s": "no_data", "nextTime": int(now_time + (10 * 60))}

        frequency = resolution_maps[resolution]
        cl_config = query_cl_chart_config(market, code)
        frequency_low, kchart_to_frequency = kcharts_frequency_h_l_map(
            market, frequency
        )
        if (
            cl_config["enable_kchart_low_to_high"] == "1"
            and kchart_to_frequency is not None
        ):
            # 如果开启并设置的该级别的低级别数据，获取低级别数据，并在转换成高级图表展示
            # s_time = time.time()
            klines = kline_cache.klines(market, ex, code, frequency_low)
            # __log.info(f'{code} - {frequency_low} enable low to high get klines time : {time.time() - s_time}')
            # s_time = time.time()
            cd = web_batch_get_cl_datas(
                market, code, {frequency_low: klines}, cl_config
            )[0]
            # __log.info(f'{code} - {frequency_low} enable low to high get cd time : {time.time() - s_time}')
        else:
            kchart_to_frequency = None
            # s_time = time.time()
            klines = kline_cache.klines(market, ex, code, frequency)
            # __log.info(f'{code} - {frequency} get klines time : {time.time() - s_time}')
            # s_time = time.time()
            cd = web_batch_get_cl_datas(market, code, {frequency: klines}, cl_config)[0]
            # __log.info(f'{code} - {frequency} get cd time : {time.time() - s_time}')

        # 如果图表指定返回的时间太早，直接返回无数据
        if int(_to) <= fun.datetime_to_int(klines.iloc[0]["date"]):
            __set_symbol_no_data(_symbol_res_old_k_time_key, True)
            return {"s": "no_data"}

        # 将缠论数据，转换成 tv 画图的坐标数据
        # s_time = time.time()
        cl_chart_data = cl_data_to_tv_chart(
            cd, cl_config, to_frequency=kchart_to_frequency
        )
        # __log.info(f'{code} - {frequency} to tv chart data time : {time.time() - s_time}')

        # 合率（趋势一致性）：仅 A 股 日/周/月 计算，分钟周期不返回；
        # 结果按 (code, frequency) 当日缓存，切换图表不重算
        if market == "a" and frequency in ("d", "w", "m"):
            heli_info = trend_sync.heli_for(market, ex, code, frequency)
        else:
            heli_info = None

        # 根据 from_time 和 to_time 来获取对应的K线数据
        if (
            firstDataRequest == "false"
            and __get_symbol_no_data(_symbol_res_old_k_time_key) is False
        ):
            _t = cl_chart_data["t"][-10:]
            _c = cl_chart_data["c"][-10:]
            _o = cl_chart_data["o"][-10:]
            _h = cl_chart_data["h"][-10:]
            _l = cl_chart_data["l"][-10:]
            _v = cl_chart_data["v"][-10:]
            _fxs = cl_chart_data["fxs"][-5:]
            _bis = cl_chart_data["bis"][-5:]
            _xds = cl_chart_data["xds"][-5:]
            _zsds = cl_chart_data["zsds"][-5:]
            _bi_zss = cl_chart_data["bi_zss"][-5:]
            _xd_zss = cl_chart_data["xd_zss"][-5:]
            _zsd_zss = cl_chart_data["zsd_zss"][-5:]
            _bcs = cl_chart_data["bcs"][-5:]
            _mmds = cl_chart_data["mmds"][-5:]
            _qian = (cl_chart_data.get("qian_stages") or [])[-5:]
        else:
            _t = cl_chart_data["t"]
            _c = cl_chart_data["c"]
            _o = cl_chart_data["o"]
            _h = cl_chart_data["h"]
            _l = cl_chart_data["l"]
            _v = cl_chart_data["v"]
            _fxs = cl_chart_data["fxs"]
            _bis = cl_chart_data["bis"]
            _xds = cl_chart_data["xds"]
            _zsds = cl_chart_data["zsds"]
            _bi_zss = cl_chart_data["bi_zss"]
            _xd_zss = cl_chart_data["xd_zss"]
            _zsd_zss = cl_chart_data["zsd_zss"]
            _bcs = cl_chart_data["bcs"]
            _mmds = cl_chart_data["mmds"]
            _qian = cl_chart_data.get("qian_stages") or []
            __set_symbol_no_data(_symbol_res_old_k_time_key, False)

        info = {
            "s": s,
            "t": _t,
            "c": _c,
            "o": _o,
            "h": _h,
            "l": _l,
            "v": _v,
            "fxs": _fxs,
            "bis": _bis,
            "xds": _xds,
            "zsds": _zsds,
            "bi_zss": _bi_zss,
            "xd_zss": _xd_zss,
            "zsd_zss": _zsd_zss,
            "bcs": _bcs,
            "mmds": _mmds,
            "qian_stages": _qian,
            "heli": heli_info,
            "price": klines.iloc[-1]["close"] if len(klines) > 0 else 0,
            "update": (
                False if firstDataRequest == "true" else True
            ),  # 是否是后续更新数据
        }
        return info

    @app.route("/tv/jieqi")
    @login_required
    def tv_jieqi():
        """
        返回时间范围内的 24 节气（供前端在日线上以气泡标注）
        """
        _from = int(request.args.get("from"))
        _to = int(request.args.get("to"))
        return {"s": "ok", "list": jieqi_tool.jieqi_days(_from, _to)}

    @app.route("/tv/timescale_marks")
    @login_required
    def tv_timescale_marks():
        symbol = request.args.get("symbol")
        _from = int(request.args.get("from"))
        _to = int(request.args.get("to"))
        resolution = request.args.get("resolution")
        market = symbol.split(":")[0]
        code = symbol.split(":")[1]

        freq = resolution_maps[resolution]

        order_type_maps = {
            "buy": "买入",
            "sell": "卖出",
            "open_long": "买入开多",
            "open_short": "买入开空",
            "close_long": "卖出平多",
            "close_short": "买入平空",
        }
        marks = []

        # 增加订单的信息
        orders = db.order_query_by_code(market, code)
        for i in range(len(orders)):
            o = orders[i]
            _dt_int = fun.datetime_to_int(o["datetime"])
            if _from <= _dt_int <= _to:
                m = {
                    "id": i,
                    "time": _dt_int,
                    "color": (
                        "red"
                        if o["type"] in ["buy", "open_long", "close_short"]
                        else "green"
                    ),
                    "label": (
                        "B" if o["type"] in ["buy", "open_long", "close_short"] else "S"
                    ),
                    "tooltip": [
                        f"{order_type_maps[o['type']]}[{o['price']}/{o['amount']}]",
                        f"{'' if 'info' not in o else o['info']}",
                    ],
                    "shape": (
                        "earningUp"
                        if o["type"] in ["buy", "open_long", "close_short"]
                        else "earningDown"
                    ),
                }
                marks.append(m)

        # 增加其他自定义信息
        other_marks = db.marks_query(market, code)
        for i in range(len(other_marks)):
            _m = other_marks[i]
            if _m.frequency == "" or _m.frequency == freq:
                if _from <= _m.mark_time <= _to:
                    marks.append(
                        {
                            "id": f"m-{i}",
                            "time": int(_m.mark_time),
                            "color": _m.mark_color,
                            "label": _m.mark_label,
                            "tooltip": _m.mark_tooltip,
                            "shape": _m.mark_shape,
                        }
                    )

        return marks

    @app.route("/tv/marks")
    @login_required
    def tv_marks():
        symbol = request.args.get("symbol")
        _from = int(request.args.get("from"))
        _to = int(request.args.get("to"))
        resolution = request.args.get("resolution")
        market = symbol.split(":")[0]
        code = symbol.split(":")[1]

        freq = resolution_maps[resolution]

        marks = []
        price_marks = db.marks_query_by_price(market, code, start_date=_from)
        for i in range(len(price_marks)):
            _m = price_marks[i]
            if _m.frequency == "" or _m.frequency == freq:
                if _from <= _m.mark_time <= _to:
                    marks.append(
                        {
                            "id": f"m-{i}",
                            "time": int(_m.mark_time),
                            "color": _m.mark_color,
                            "text": _m.mark_text,
                            "label": _m.mark_label,
                            "labelFontColor": _m.mark_label_font_color,
                            "minSize": _m.mark_min_size,
                        }
                    )

        return marks

    @app.route("/tv/del_marks", methods=["POST"])
    @login_required
    @admin_required  # R5：全局共享 marks 的删除收敛到管理员
    def tv_del_marks():
        symbol = request.form["symbol"]
        market = symbol.split(":")[0]
        code = symbol.split(":")[1]

        db.marks_del_all_by_code(market, code)

        return {"status": "ok"}

    @app.route("/tv/time")
    @login_required
    def tv_time():
        """
        服务器时间
        """
        return fun.datetime_to_int(datetime.datetime.now())

    # 查询配置项
    @app.route("/get_cl_config/<market>/<code>")
    @login_required
    def get_cl_config(market, code: str):
        code = code.replace("__", "/")  # 数字货币特殊处理
        cl_config = query_cl_chart_config(market, code)
        cl_config["market"] = market
        cl_config["code"] = code
        return render_template("options.html", **cl_config)

    # 设置配置项
    @app.route("/set_cl_config", methods=["POST"])
    @login_required
    @admin_required
    def set_cl_config():
        market = request.form["market"]
        code = request.form["code"]
        is_del = request.form["is_del"]
        if is_del == "true":
            res = del_cl_chart_config(market, code)
            return {"ok": res}

        keys = [
            "config_use_type",
            # 个人定制配置
            "kline_qk",
            "judge_zs_qs_level",
            # K线配置
            "kline_type",
            # 分型配置
            "fx_qy",
            "fx_qj",
            "fx_bh",
            # 笔配置
            "bi_type",
            "bi_bzh",
            "bi_qj",
            "bi_fx_cgd",
            "bi_split_k_cross_nums",
            "fx_check_k_nums",
            "allow_bi_fx_strict",
            # 线段配置
            "xd_qj",
            "zsd_qj",
            "xd_zs_max_lines_split",
            "xd_allow_bi_pohuai",
            "xd_allow_split_no_highlow",
            "xd_allow_split_zs_kz",
            "xd_allow_split_zs_more_line",
            "xd_allow_split_zs_no_direction",
            # 中枢配置
            "zs_bi_type",
            "zs_xd_type",
            "zs_qj",
            "zs_cd",
            "zs_wzgx",
            # MACD 配置（计算力度背驰）
            "idx_macd_fast",
            "idx_macd_slow",
            "idx_macd_signal",
            # 买卖点计算
            "cl_mmd_cal_qs_1mmd",
            "cl_mmd_cal_not_qs_3mmd_1mmd",
            "cl_mmd_cal_qs_3mmd_1mmd",
            "cl_mmd_cal_qs_not_lh_2mmd",
            "cl_mmd_cal_qs_bc_2mmd",
            "cl_mmd_cal_3mmd_not_lh_bc_2mmd",
            "cl_mmd_cal_1mmd_not_lh_2mmd",
            "cl_mmd_cal_3mmd_xgxd_not_bc_2mmd",
            "cl_mmd_cal_not_in_zs_3mmd",
            "cl_mmd_cal_not_in_zs_gt_9_3mmd",
            # 画图配置
            "enable_kchart_low_to_high",
            "chart_show_fx",
            "chart_show_bi",
            "chart_show_xd",
            "chart_show_zsd",
            "chart_show_qsd",
            "chart_show_bi_zs",
            "chart_show_xd_zs",
            "chart_show_zsd_zs",
            "chart_show_qsd_zs",
            "chart_show_bi_mmd",
            "chart_show_xd_mmd",
            "chart_show_zsd_mmd",
            "chart_show_qsd_mmd",
            "chart_show_bi_bc",
            "chart_show_xd_bc",
            "chart_show_zsd_bc",
            "chart_show_qsd_bc",
        ]
        cl_config = {}
        for _k in keys:
            cl_config[_k] = request.form[_k]
            if _k in ["zs_bi_type", "zs_xd_type"]:
                cl_config[_k] = cl_config[_k].split(",")
            if cl_config[_k] == "":
                cl_config[_k] = "0"
            # print(f"{_k} : {cl_config[_k]}")

        res = set_cl_chart_config(market, code, cl_config)
        return {"ok": res}

    # 重置配置项（删除当前标的的独立配置）
    @app.route("/reset_cl_config", methods=["POST"])
    @login_required
    @admin_required
    def reset_cl_config():
        market = request.form["market"]
        res = del_cl_chart_config(market, "common")
        return {"ok": res}

    # 导出缠论配置（返回当前标的配置 JSON）
    @app.route("/export_cl_config", methods=["GET"])
    @login_required
    def export_cl_config():
        market = request.args.get("market")
        code = request.args.get("code")
        # 与查询接口保持一致的代码处理规则
        if code is not None:
            code = code.replace("__", "/")
        cl_config = query_cl_chart_config(market, code)
        return cl_config

    # 股票涨跌幅
    @app.route("/ticks", methods=["POST"])
    @login_required
    def ticks():
        market = request.form["market"]
        codes = request.form["codes"]
        codes = json.loads(codes)
        ex = get_exchange(Market(market))
        stock_ticks = ex.ticks(codes)
        try:
            now_trading = ex.now_trading()
            # 股本信息（仅支持的数据源，当前为 TDX A股）：用于换手率/市值计算
            stocks_size = {}
            if market == "a" and hasattr(ex, "stocks_size"):
                try:
                    stocks_size = ex.stocks_size(list(stock_ticks.keys()))
                except Exception:  # noqa: BLE001 股本获取失败不影响基础行情
                    stocks_size = {}
            res_ticks = []
            for _c, _t in stock_ticks.items():
                _size = stocks_size.get(_c) or {}
                _ltgb = _size.get("ltgb") or 0
                _zgb = _size.get("zgb") or 0
                # 换手率 % = 成交量(手)x100 / 流通股本(股) x 100
                _hsl = (
                    round(_t.volume * 100 / _ltgb * 100, 2)
                    if _ltgb > 0 and _t.volume > 0
                    else None
                )
                res_ticks.append(
                    {
                        "code": _c,
                        "price": _t.last,
                        "rate": round(float(_t.rate), 2),
                        "open": _t.open,
                        "high": _t.high,
                        "low": _t.low,
                        # 振幅 % = (最高-最低) / 昨收
                        "zf": (
                            round((_t.high - _t.low) / _t.last_close * 100, 2)
                            if _t.last_close > 0
                            else None
                        ),
                        "volume": _t.volume,  # 手
                        "amount": _t.amount,  # 元
                        "hsl": _hsl,
                        "zsz": (
                            round(_zgb * _t.last / 100000000, 2)
                            if _zgb > 0 and _t.last > 0
                            else None
                        ),  # 总市值（亿）
                        "ltsz": (
                            round(_ltgb * _t.last / 100000000, 2)
                            if _ltgb > 0 and _t.last > 0
                            else None
                        ),  # 流通市值（亿）
                    }
                )
            return {"now_trading": now_trading, "ticks": res_ticks}
        except Exception:
            traceback.print_exc()
        return {"now_trading": False, "ticks": []}

    # 获取自选组列表
    @app.route("/get_zixuan_groups/<market>")
    @login_required
    def get_zixuan_groups(market):
        zx = ZiXuan(market, user_id=current_user.user_id)
        groups = zx.get_zx_groups()
        return groups

    # 获取自选组的股票
    @app.route("/get_zixuan_stocks/<market>/<group_name>")
    @login_required
    def get_zixuan_stocks(market, group_name):
        zx = ZiXuan(market, user_id=current_user.user_id)
        stock_list = zx.zx_stocks(group_name)
        # 附加所属板块信息（本地板块数据查询，零网络请求；不支持的市场返回空）
        try:
            ex = get_exchange(Market(market))
            for _s in stock_list:
                try:
                    _bkgn = ex.stock_owner_plate(_s["code"])
                    _s["bkgn"] = [
                        _b["name"]
                        for _b in (_bkgn or {}).get("HY", [])[:6]
                        + (_bkgn or {}).get("GN", [])[:6]
                    ]
                except Exception:  # noqa: BLE001 单只失败置空
                    _s["bkgn"] = []
        except Exception:  # noqa: BLE001 板块不支持时不附加
            pass
        return {"code": 0, "msg": "", "count": len(stock_list), "data": stock_list}

    @app.route("/get_stock_zixuan/<market>/<code>")
    @login_required
    def get_stock_zixuan(market, code: str):
        code = code.replace("__", "/")  # 数字货币特殊处理
        zx = ZiXuan(market, user_id=current_user.user_id)
        zx_groups = zx.query_code_zx_names(code)
        return zx_groups

    @app.route("/zixuan_group/<market>", methods=["GET"])
    @login_required
    def zixuan_group_view(market):
        zx = ZiXuan(market, user_id=current_user.user_id)
        zx_groups = zx.get_zx_groups()
        return render_template("zixuan.html", market=market, zx_groups=zx_groups)

    @app.route("/opt_zixuan_group/<market>", methods=["POST"])
    @login_required
    def opt_zixuan_group(market):
        """
        操作自选组
        """
        opt = request.form["opt"]
        zx_group = request.form["zx_group"]
        zx = ZiXuan(market, user_id=current_user.user_id)
        if opt == "DEL":
            return {"ok": zx.del_zx_group(zx_group)}
        elif opt == "CLEAR":
            return {"ok": zx.clear_zx_stocks(zx_group)}
        elif opt == "RENAME":
            # 重命名分组（同步更新组内股票与引用该组的警报任务配置）
            new_group = request.form["new_group"]
            return {"ok": zx.rename_zx_group(zx_group, new_group)}
        elif opt == "COLOR":
            # 设置分组颜色（仅影响组名显示）
            zx_color = request.form.get("zx_color", "")
            return {"ok": zx.set_zx_group_color(zx_group, zx_color)}
        elif opt == "MOVE":
            # 上移/下移分组（调整显示顺序）
            direction = request.form.get("direction", "")
            return {"ok": zx.move_zx_group(zx_group, direction)}
        elif opt == "SORT":
            # 按给定顺序全量重排分组（拖拽/置顶/置底后的提交）
            group_order = request.form.get("group_order", "").split(",")
            return {"ok": zx.reorder_zx_groups([g for g in group_order if g])}
        else:
            return {"ok": zx.add_zx_group(zx_group)}

    @app.route("/zixuan_opt_export", methods=["GET"])
    @login_required
    def opt_zixuan_export():
        """
        导出自选组
        """
        market = request.args.get("market")
        zx_group = request.args.get("zx_group")
        zx = ZiXuan(market, user_id=current_user.user_id)
        stock_list = zx.zx_stocks(zx_group)
        output = ""
        for s in stock_list:
            output += f"{s['code']},{s['name']}\n"
        try:
            down_file = get_data_path() / "zx.txt"
            down_file.write_text(output, encoding="utf-8")
            return send_file(
                down_file, as_attachment=True, download_name=f"zixuan_{zx_group}.csv"
            )
        finally:
            try:
                os.remove(down_file)
            except Exception:
                pass

    @app.route("/zixuan_opt_import", methods=["POST"])
    @login_required
    def opt_zixuan_import():
        """
        导入自选
        """
        market = request.form["market"]
        zx_group = request.form["zx_group"]
        file = request.files["file"]
        import_file = get_data_path() / "zx_import.txt"
        file.save(import_file)
        zx = ZiXuan(market, user_id=current_user.user_id)
        ex = get_exchange(Market(market))
        import_nums = 0
        skip_nums = 0
        market_all_stocks = ex.all_stocks()
        market_all_codes = [s["code"] for s in market_all_stocks]
        with open(import_file, "r", encoding="utf-8-sig") as fp:
            lines = fp.readlines()
            # 跳过 CSV 表头行（如果第一行是 stock_code 或 code 开头）
            if lines and lines[0].strip().lower().startswith(("stock_code", "code")):
                lines = lines[1:]
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    import_infos = line.split(",")
                    if len(import_infos) >= 2:
                        code = import_infos[0].strip()
                        name = import_infos[1].strip()
                    else:
                        code = import_infos[0].strip()
                        name = ""

                    # 股票代码兼容性处理：统一前缀格式
                    # SHSE. → SH.  /  SZSE. → SZ.  (兼容旧格式)
                    # 也兼容 SH. / SZ. 格式（参考项目格式）
                    code = code.replace("SHSE.", "SH.").replace("SZSE.", "SZ.")

                    if code not in market_all_codes:
                        same_codes = [_c for _c in market_all_codes if code in _c]
                        if len(same_codes) == 1:
                            code = same_codes[0]
                        else:
                            skip_nums += 1
                            continue

                    zx.add_stock(zx_group, code, name)
                    import_nums += 1
                except Exception as e:
                    skip_nums += 1
                    print(f"导入失败: {line}, 错误: {e}")

        try:
            os.remove(import_file)
        except Exception:
            pass

        msg = f"成功导入 {import_nums} 条记录"
        if skip_nums > 0:
            msg += f"，跳过 {skip_nums} 条无法匹配的记录"
        return {"ok": True, "msg": msg}

    # 设置股票的自选组
    @app.route("/set_stock_zixuan", methods=["POST"])
    @login_required
    def set_stock_zixuan():
        market = request.form["market"]
        opt = request.form["opt"]
        group_name = request.form["group_name"]
        code = request.form["code"]
        zx = ZiXuan(market, user_id=current_user.user_id)
        if opt == "DEL":
            res = zx.del_stock(group_name, code)
        elif opt == "ADD":
            res = zx.add_stock(group_name, code, None)
        elif opt == "COLOR":
            color = request.form["color"]
            res = zx.color_stock(group_name, code, color)
        elif opt == "MEMO":
            memo = request.form["memo"]
            res = zx.memo_stock(group_name, code, memo)
        elif opt == "SORT":
            direction = request.form["direction"]
            if direction == "top":
                res = zx.sort_top_stock(group_name, code)
            else:
                res = zx.sort_bottom_stock(group_name, code)
        else:
            res = False

        return {"ok": res}

    # 警报提醒列表
    @app.route("/alert_list/<market>")
    @login_required
    def alert_list(market):
        al = _alert_tasks.task_list(market, user_id=current_user.user_id)
        al = [
            {
                "id": _l.id,
                "market": _l.market,
                "task_name": _l.task_name,
                "zx_group": _l.zx_group,
                "interval_minutes": _l.interval_minutes,
                "frequency": _l.frequency,
                "check_bi_type": _l.check_bi_type,
                "check_bi_beichi": _l.check_bi_beichi,
                "check_bi_mmd": _l.check_bi_mmd,
                "check_bi_status": _l.check_bi_status if _l.check_bi_status else "",
                "check_xd_type": _l.check_xd_type,
                "check_xd_beichi": _l.check_xd_beichi,
                "check_xd_mmd": _l.check_xd_mmd,
                "check_idx_ma_info": _l.check_idx_ma_info,
                "check_idx_macd_info": _l.check_idx_macd_info,
                "is_send_msg": _l.is_send_msg,
                "is_run": _l.is_run,
            }
            for _l in al
        ]
        return {"code": 0, "msg": "", "count": len(al), "data": al}

    # 警报编辑页面
    @app.route("/alert_edit/<market>/<id>")
    @login_required
    def alert_edit(market, id):
        alert_config = {
            "id": "",
            "market": market,
            "task_name": "",
            "zx_group": "我的关注",
            "interval_minutes": 5,
            "frequency": "5m",
            "check_bi_type": "up,down",
            "check_bi_beichi": "pz,qs",
            "check_bi_mmd": "",
            "check_bi_status": "done,td",
            "check_xd_type": "up,down",
            "check_xd_beichi": "pz,qs",
            "check_xd_mmd": "",
            "check_idx_ma_info_enable": 0,
            "check_idx_ma_info_slow": 10,
            "check_idx_ma_info_fast": 5,
            "check_idx_ma_info_cross_up": 0,
            "check_idx_ma_info_cross_down": 0,
            "check_idx_macd_info_enable": 0,
            "check_idx_macd_info_cross_up": 0,
            "check_idx_macd_info_cross_down": 0,
            "is_send_msg": 1,
            "is_run": 1,
        }
        if id != "0":
            # R1 修复：编辑页按当前用户过滤，防止跨用户读取他人警报配置（IDOR）
            _alert_config = _alert_tasks.alert_get(id, user_id=current_user.user_id)
            if _alert_config is not None:
                check_idx_ma_info = (
                    json.loads(_alert_config.check_idx_ma_info)
                    if _alert_config.check_idx_ma_info
                    else {
                        "enable": 0,
                        "slow": 10,
                        "fast": 5,
                        "cross_up": 0,
                        "cross_down": 0,
                    }
                )
                check_idx_macd_info = (
                    json.loads(_alert_config.check_idx_macd_info)
                    if _alert_config.check_idx_macd_info
                    else {
                        "enable": 0,
                        "cross_up": 0,
                        "cross_down": 0,
                    }
                )
                alert_config = {
                    "id": _alert_config.id,
                    "market": _alert_config.market,
                    "task_name": _alert_config.task_name,
                    "zx_group": _alert_config.zx_group,
                    "interval_minutes": _alert_config.interval_minutes,
                    "frequency": _alert_config.frequency,
                    "check_bi_type": _alert_config.check_bi_type,
                    "check_bi_beichi": _alert_config.check_bi_beichi,
                    "check_bi_mmd": _alert_config.check_bi_mmd,
                    "check_bi_status": (
                        _alert_config.check_bi_status
                        if _alert_config.check_bi_status
                        else ""
                    ),
                    "check_xd_type": _alert_config.check_xd_type,
                    "check_xd_beichi": _alert_config.check_xd_beichi,
                    "check_xd_mmd": _alert_config.check_xd_mmd,
                    "check_idx_ma_info_enable": check_idx_ma_info["enable"],
                    "check_idx_ma_info_slow": check_idx_ma_info["slow"],
                    "check_idx_ma_info_fast": check_idx_ma_info["fast"],
                    "check_idx_ma_info_cross_up": check_idx_ma_info["cross_up"],
                    "check_idx_ma_info_cross_down": check_idx_ma_info["cross_down"],
                    "check_idx_macd_info_enable": check_idx_macd_info["enable"],
                    "check_idx_macd_info_cross_up": check_idx_macd_info["cross_up"],
                    "check_idx_macd_info_cross_down": check_idx_macd_info["cross_down"],
                    "is_send_msg": _alert_config.is_send_msg,
                    "is_run": _alert_config.is_run,
                }

        # 获取自选组
        zx = ZiXuan(market, user_id=current_user.user_id)
        zixuan_groups = zx.zixuan_list

        # 交易所支持周期
        frequencys = get_exchange(Market(market)).support_frequencys()

        return render_template(
            "alert.html",
            zixuan_groups=zixuan_groups,
            frequencys=frequencys,
            **alert_config,
        )

    @app.route("/alert_save", methods=["POST"])
    @login_required
    def alert_save():
        check_idx_ma_infos = json.dumps(
            {
                "enable": (
                    int(request.form["check_idx_ma_info_enable"])
                    if request.form["check_idx_ma_info_enable"]
                    else 0
                ),
                "slow": (
                    int(request.form["check_idx_ma_info_slow"])
                    if request.form["check_idx_ma_info_slow"]
                    else 0
                ),
                "fast": (
                    int(request.form["check_idx_ma_info_fast"])
                    if request.form["check_idx_ma_info_fast"]
                    else 0
                ),
                "cross_up": (
                    int(request.form["check_idx_ma_info_cross_up"])
                    if request.form["check_idx_ma_info_cross_up"]
                    else 0
                ),
                "cross_down": (
                    int(request.form["check_idx_ma_info_cross_down"])
                    if request.form["check_idx_ma_info_cross_down"]
                    else 0
                ),
            }
        )
        check_idx_macd_infos = json.dumps(
            {
                "enable": (
                    int(request.form["check_idx_macd_info_enable"])
                    if request.form["check_idx_macd_info_enable"]
                    else 0
                ),
                "cross_up": (
                    int(request.form["check_idx_macd_info_cross_up"])
                    if request.form["check_idx_macd_info_cross_up"]
                    else 0
                ),
                "cross_down": (
                    int(request.form["check_idx_macd_info_cross_down"])
                    if request.form["check_idx_macd_info_cross_down"]
                    else 0
                ),
            }
        )
        alert_config = {
            "id": request.form["id"],
            "market": request.form["market"],
            "task_name": request.form["task_name"],
            "interval_minutes": int(request.form["interval_minutes"]),
            "zx_group": request.form["zx_group"],
            "frequency": request.form["frequency"],
            "check_bi_type": request.form["check_bi_type"],
            "check_bi_beichi": request.form["check_bi_beichi"],
            "check_bi_mmd": request.form["check_bi_mmd"],
            "check_bi_status": request.form["check_bi_status"],
            "check_xd_type": request.form["check_xd_type"],
            "check_xd_beichi": request.form["check_xd_beichi"],
            "check_xd_mmd": request.form["check_xd_mmd"],
            "check_idx_ma_info": check_idx_ma_infos,
            "check_idx_macd_info": check_idx_macd_infos,
            "is_send_msg": int(request.form["is_send_msg"]),
            "is_run": int(request.form["is_run"]),
        }
        alert_config["user_id"] = current_user.user_id
        _alert_tasks.alert_save(alert_config)
        return {"ok": True}

    @app.route("/alert_del/<id>")
    @login_required
    def alert_del(id):
        res = _alert_tasks.alert_del(id, user_id=current_user.user_id)
        return {"ok": res}

    @app.route("/alert_records/<market>")
    @login_required
    def alert_records(market):
        task_name = request.args.get("task_name")
        records = db.alert_record_query(
            market, task_name, user_id=current_user.user_id
        )
        rls = [
            {
                "code": _r.stock_code,
                "name": _r.stock_name,
                "frequency": _r.frequency,
                "line_type": _r.line_type,
                "msg": _r.alert_msg,
                "is_done": _r.bi_is_done,
                "is_td": _r.bi_is_td,
                "task_name": _r.task_name,
                "datetime_str": fun.datetime_to_str(_r.alert_dt),
            }
            for _r in records
        ]
        return {
            "code": 0,
            "msg": "",
            "count": len(rls),
            "data": rls,
        }

    @app.route("/jobs")
    @login_required
    def jobs():
        return render_template("jobs.html", jobs=list(scheduler.my_task_list.values()))

    @app.route("/help")
    @login_required
    def help_page():
        # 指标/符号/策略说明页（图例颜色与图表渲染同源于 chart_config.js）
        return render_template("help.html")

    @app.route("/xuangu/task_list/<market>")
    @login_required
    def xuangu_task_list(market):
        # 获取自选组
        zx = ZiXuan(market, user_id=current_user.user_id)
        zixuan_groups = zx.zixuan_list

        # 交易所支持周期
        frequencys = get_exchange(Market(market)).support_frequencys()

        # 选股配置
        xuangu_task_list = _xuangu_tasks.xuangu_task_config_list()

        # task_memo
        task_infos = {
            _k: {
                "task_memo": _v["task_memo"],
                "frequency_memo": _v["frequency_memo"],
            }
            for _k, _v in xuangu_task_list.items()
        }

        return render_template(
            "xuangu_list.html",
            market=market,
            tasks=xuangu_task_list,
            task_infos=task_infos,
            zixuan_groups=zixuan_groups,
            frequencys=frequencys,
        )

    @app.route("/xuangu/task_add", methods=["POST"])
    @login_required
    def xuangu_task_add():
        market = request.form["market"]
        task_name = request.form["task_name"]
        frequencys = request.form["frequencys"]
        src_zx_group = request.form["src_zx_group"]
        target_zx_group = request.form["target_zx_group"]
        opt_type = request.form["opt_type"]
        # 附加过滤条件（可多选，逗号分隔；不勾选为空）
        ext_filters = request.form.get("ext_filter", "")

        frequencys = frequencys.split(",")
        opt_type = opt_type.split(",")
        ext_filters = [f for f in ext_filters.split(",") if f]

        if task_name not in _xuangu_tasks.xuangu_task_config_list().keys():
            return {"ok": False, "msg": "选股任务不存在"}

        allow_freq_num = _xuangu_tasks.xuangu_task_config_list()[task_name][
            "frequency_num"
        ]
        if len(frequencys) != allow_freq_num:
            return {
                "ok": False,
                "msg": f"选股周期错误，该任务可选周期数量 : {allow_freq_num}",
            }

        run_res = _xuangu_tasks.run_xuangu(
            market,
            task_name,
            frequencys,
            opt_type,
            src_zx_group,
            target_zx_group,
            ext_filters,
            user_id=current_user.user_id,
        )

        return {
            "ok": run_res,
            "msg": "选股任务已存在，请在当前任务中查看任务" if run_res is False else "",
        }

    @app.route("/setting", methods=["GET"])
    @admin_required
    def setting():
        # 查询配置
        proxy = db.cache_get("req_proxy")
        fs_setting = db.cache_get("fs_keys")
        ai_setting = db.cache_get("ai_keys") or {}
        wx_setting = db.cache_get("wx_keys") or {}
        set_config = {
            "fs_app_id": fs_setting["fs_app_id"] if fs_setting is not None else "",
            "fs_app_secret": (
                fs_setting["fs_app_secret"] if fs_setting is not None else ""
            ),
            "fs_user_id": fs_setting["fs_user_id"] if fs_setting is not None else "",
            "proxy_host": proxy["host"] if proxy is not None else "",
            "proxy_port": proxy["port"] if proxy is not None else "",
            "ai_provider": ai_setting.get("ai_provider", ""),
            "ai_api_url": ai_setting.get("ai_api_url", ""),
            "ai_api_key": ai_setting.get("ai_api_key", ""),
            "ai_model": ai_setting.get("ai_model", ""),
            "wx_webhook_key": wx_setting.get("wx_webhook_key", ""),
        }
        return render_template("setting.html", **set_config)

    @app.route("/setting/save", methods=["POST"])
    @admin_required
    @reauth_required
    def setting_save():
        proxy = {
            "host": request.form["proxy_host"],
            "port": request.form["proxy_port"],
        }
        fs_keys = {
            "fs_app_id": request.form["fs_app_id"],
            "fs_app_secret": request.form["fs_app_secret"],
            "fs_user_id": request.form["fs_user_id"],
        }
        ai_keys = {
            "ai_provider": request.form.get("ai_provider", ""),
            "ai_api_url": request.form.get("ai_api_url", ""),
            "ai_api_key": request.form.get("ai_api_key", ""),
            "ai_model": request.form.get("ai_model", ""),
        }
        wx_keys = {
            "wx_webhook_key": request.form.get("wx_webhook_key", ""),
        }
        db.cache_set("req_proxy", proxy)
        db.cache_set("fs_keys", fs_keys)
        db.cache_set("ai_keys", ai_keys)
        db.cache_set("wx_keys", wx_keys)

        return {"ok": True}

    @app.route("/ai/analyse", methods=["POST"])
    @login_required
    def ai_analyse():
        market = request.form["market"]
        code = request.form["code"]
        frequency = request.form["frequency"]

        # AI 调用任务化：不在 WSGI 线程内同步等大模型，返回 task_id 由前端轮询
        task_id = ai_task_manager.submit(
            AIAnalyse(market, user_id=current_user.user_id).analyse,
            code,
            frequency,
            user_id=current_user.user_id,
        )
        return {"state": "running", "task_id": task_id}

    @app.route("/ai/task/<task_id>", methods=["GET"])
    @login_required
    def ai_task(task_id: str):
        # R9 修复：任务结果按归属用户校验，跨用户凭 task_id 访问按不存在处理
        # 优化超时（6e61b70a）：响应加 Cache-Control: no-store 防止轮询结果被缓存
        resp = jsonify(ai_task_manager.get(task_id, user_id=current_user.user_id))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/ai/analyse_records/<market>", methods=["GET"])
    @login_required
    def ai_analyse_records(market: str = "a"):
        # 获取分页参数
        page = request.args.get("page", 1, type=int)
        limit = request.args.get("limit", 10, type=int)

        # 调用分页查询
        ai_analyse_records, total = AIAnalyse(
            market=market, user_id=current_user.user_id
        ).analyse_records(page=page, limit=limit)
        return {
            "code": 0,
            "msg": "",
            "count": total,
            "data": ai_analyse_records,
        }

    @app.route("/ai/predict", methods=["POST"])
    @login_required
    def ai_predict():
        market = request.form["market"]
        code = request.form["code"]
        frequency = request.form["frequency"]

        # AI 调用任务化：不在 WSGI 线程内同步等大模型，返回 task_id 由前端轮询
        task_id = ai_task_manager.submit(
            AITrendPredict(market, user_id=current_user.user_id).predict,
            code,
            frequency,
            user_id=current_user.user_id,
        )
        return {"state": "running", "task_id": task_id}

    @app.route("/ai/predict_records/<market>", methods=["GET"])
    @login_required
    def ai_predict_records(market: str = "a"):
        code = request.args.get("code")
        frequency = request.args.get("frequency")
        page = request.args.get("page", 1, type=int)
        limit = request.args.get("limit", 20, type=int)

        records, total = AITrendPredict(
            market, user_id=current_user.user_id
        ).prediction_records(code=code, frequency=frequency, page=page, limit=limit)
        return {"code": 0, "msg": "", "count": total, "data": records}

    @app.route("/ai/predict_del/<market>/<int:record_id>", methods=["POST"])
    @login_required
    def ai_predict_del(market: str, record_id: int):
        return {
            "ok": AITrendPredict(
                market, user_id=current_user.user_id
            ).delete_prediction(record_id)
        }

    @app.route("/ai/memo_analyse", methods=["POST"])
    @login_required
    def ai_memo_analyse():
        market = request.form["market"]
        code = request.form["code"]
        group_name = request.form["group_name"]
        memo = request.form.get("memo", "")
        # 周期 CSV（用户勾选、最多 3 项，服务端兜底截断去重）
        frequencies = [
            f.strip() for f in request.form.get("frequencys", "d").split(",") if f.strip()
        ]

        # AI 调用任务化：不在 WSGI 线程内同步等大模型，返回 task_id 由前端轮询
        task_id = ai_task_manager.submit(
            AIMemoAnalyse(market, user_id=current_user.user_id).memo_analyse,
            code,
            memo,
            frequencies,
            group_name,
            user_id=current_user.user_id,
        )
        return {"state": "running", "task_id": task_id}

    @app.route("/ai/memo_history", methods=["GET"])
    @login_required
    def ai_memo_history():
        market = request.args["market"]
        code = request.args["code"]
        group_name = request.args["group_name"]
        limit = request.args.get("limit", 20, type=int)
        return {
            "ok": True,
            "data": AIMemoAnalyse(
                market, user_id=current_user.user_id
            ).memo_history(code, group_name, limit=limit),
        }

    @app.route("/a/bkgn_list", methods=["GET"])
    @login_required
    def a_bkgn_list():
        """
        获取沪深a股市场的板块列表
        """
        stock_bkgn = StocksBKGN()
        bkgn_infos = stock_bkgn.file_bkgns()
        all_hy_names = bkgn_infos["hys"]
        all_gn_names = bkgn_infos["gns"]

        res_bkgn_list = []
        for _hy in all_hy_names:
            res_bkgn_list.append(
                {
                    "type": "hy",
                    "bkgn_name": f"行业:{_hy}",
                    "bkgn_code": _hy,
                }
            )
        for _gn in all_gn_names:
            res_bkgn_list.append(
                {
                    "type": "gn",
                    "bkgn_name": f"概念:{_gn}",
                    "bkgn_code": _gn,
                }
            )
        return {
            "code": 0,
            "msg": "",
            "data": res_bkgn_list,
            "count": len(res_bkgn_list),
        }

    @app.route("/a/bkgn_codes", methods=["POST"])
    @login_required
    def a_bkgn_codes():
        bkgn_type = request.form["bkgn_type"]
        bkgn_code = request.form["bkgn_code"]
        stock_bkgn = StocksBKGN()

        if bkgn_type == "hy":
            codes = stock_bkgn.ths_to_tdx_codes(stock_bkgn.get_codes_by_hy(bkgn_code))
        elif bkgn_type == "gn":
            codes = stock_bkgn.ths_to_tdx_codes(stock_bkgn.get_codes_by_gn(bkgn_code))
        else:
            codes = []

        ex = get_exchange(Market.A)
        stocks = {}
        for _code in codes:
            _stock = ex.stock_info(_code)
            if _stock is not None:
                stocks[_code] = _stock

        return {"code": 0, "msg": "", "data": stocks, "count": len(stocks)}

    # 缠论计算缓存 watchlist 管理（17:01 锚点任务的计算范围）
    @app.route("/clcalc/watchlist", methods=["GET"])
    @login_required
    def clcalc_watchlist():
        _store = get_calc_store()
        if _store is None:
            return {"code": 1, "msg": "CalcStore 未启用（需 CL_ENGINE=opensource）", "count": 0, "data": []}
        return {"code": 0, "msg": "", "count": 0, "data": _store.watchlist_list()}

    @app.route("/clcalc/watchlist_add", methods=["POST"])
    @login_required
    @admin_required  # R4：缓存管理收敛到管理员
    def clcalc_watchlist_add():
        _store = get_calc_store()
        if _store is None:
            return {"ok": False, "msg": "CalcStore 未启用（需 CL_ENGINE=opensource）"}
        market = request.form["market"]
        code = request.form["code"]
        frequencys = [f for f in request.form["frequencys"].split(",") if f]
        if not frequencys:
            return {"ok": False, "msg": "请至少指定一个周期"}
        memo = request.form.get("memo", "")
        ok = _store.watchlist_add(market, code, frequencys, memo=memo)
        return {"ok": ok}

    @app.route("/clcalc/watchlist_del", methods=["POST"])
    @login_required
    @admin_required  # R4：缓存管理收敛到管理员
    def clcalc_watchlist_del():
        _store = get_calc_store()
        if _store is None:
            return {"ok": False, "msg": "CalcStore 未启用（需 CL_ENGINE=opensource）"}
        ok = _store.watchlist_del(request.form["market"], request.form["code"])
        return {"ok": ok}

    # 注册缠论计算缓存管理页路由（Phase 3）
    register_clcalc_routes(app, _calc_tasks)

    # 注册回测学习路由
    register_backtest_routes(app)

    # 注册可视化回测面板路由（回测任务管理）
    register_backtest_task_routes(app, _backtest_tasks)

    # 注册同花顺特色数据路由
    register_ths_routes(app)

    # 注册 TradingView 独立存储（布局与绘图分离）接口
    app.register_blueprint(tv_storage_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(me_bp)

    return app
