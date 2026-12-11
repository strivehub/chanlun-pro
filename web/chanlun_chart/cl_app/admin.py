# -*- coding: utf-8 -*-
"""用户管理后台（仅 admin）。

- /admin            管理页（用户管理 + 操作日志两个 Tab）
- /admin/users      用户列表（含今日 AI 次数 / 本月 token 用量）
- /admin/user/add   创建用户（admin 建号制，无自助注册）
- /admin/user/update 更新用户（等级/额度/有效期/启停/改密等）
- /admin/user/del   删除用户（admin 角色禁止删除）
- /admin/logs       操作日志分页查询（支持关键字筛选）
- /admin/online     在线用户（会话表视图，过期标记）
- /admin/user/export 用户列表 CSV 导出
- /admin/user/detail 用户详情（基本信息/在线会话/日志分页/AI 用量）
- /admin/stats     顶部统计聚合（用户概览/活跃度/趋势/等级分布）

所有接口 @admin_required；管理操作落 cl_user_logs（action=admin_op，含变更前后值）。
"""

import csv
import datetime
import io

from flask import Blueprint, Response, jsonify, render_template, request, session
from flask_login import current_user
from werkzeug.security import check_password_hash

from chanlun import session_mgr
from chanlun.db import db

from .auth_utils import REAUTH_VALID_MINUTES, admin_required, reauth_required

admin_bp = Blueprint("admin", __name__, url_prefix="/admin",
                     template_folder="templates")

_LEVELS = ("free", "vip", "plus_vip")


def _ok(data=None):
    return jsonify({"status": "ok", "data": data})


def _error(message, status_code=400):
    return jsonify({"status": "error", "message": message}), status_code


def _dt_str(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""


def _parse_date(value):
    """YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS → datetime；空值返回 None"""
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(f"日期格式不正确：{value}（应为 YYYY-MM-DD）")


def _int_form(name, default=0):
    try:
        return int(request.form.get(name, "").strip() or default)
    except (TypeError, ValueError):
        return default


def _admin_op(detail: str):
    """管理操作日志留痕"""
    db.user_log_add(
        current_user.user_id, current_user.username, "admin_op", detail, ""
    )


@admin_bp.route("/", methods=["GET"])
@admin_required
def admin_page():
    return render_template("admin.html", current_uid=current_user.user_id)


@admin_bp.route("/users", methods=["GET"])
@admin_required
def admin_users():
    users = db.user_list()
    data = []
    for u in users:
        data.append(
            {
                "id": u.id,
                "username": u.username,
                "role": u.role,
                "level": u.level,
                "is_active": bool(u.is_active),
                "token_quota": int(u.token_quota or 0),
                "max_login_ips": int(u.max_login_ips or 0),
                "start_dt": _dt_str(u.start_dt),
                "expiry_dt": _dt_str(u.expiry_dt),
                "created_dt": _dt_str(u.created_dt),
                # 用量统计：今日 AI 次数 / 本月 token 消耗
                "daily_count": db.token_usage_daily_count(u.id),
                "month_tokens": db.token_usage_month_tokens(u.id),
            }
        )
    return {"code": 0, "msg": "", "count": len(data), "data": data}


@admin_bp.route("/user/add", methods=["POST"])
@admin_required
@reauth_required
def admin_user_add():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    if not username or not password:
        return _error("用户名与密码不能为空")
    level = (request.form.get("level") or "free").strip()
    if level not in _LEVELS:
        return _error(f"非法等级：{level}（应为 {'/'.join(_LEVELS)}）")
    try:
        start_dt = _parse_date(request.form.get("start_dt"))
        expiry_dt = _parse_date(request.form.get("expiry_dt"))
    except ValueError as e:
        return _error(str(e))
    user = db.user_add(
        username=username,
        password=password,
        level=level,
        token_quota=_int_form("token_quota", 0),
        max_login_ips=_int_form("max_login_ips", 3),
        start_dt=start_dt,
        expiry_dt=expiry_dt,
    )
    if user is None:
        return _error(f"用户创建失败：{username} 已存在或参数非法")
    _admin_op(f"创建用户 {username}（等级 {level}）")
    return _ok({"id": user.id, "username": user.username})


@admin_bp.route("/user/update", methods=["POST"])
@admin_required
@reauth_required
def admin_user_update():
    user_id = _int_form("user_id", 0)
    user = db.user_get(user_id)
    if user is None:
        return _error("用户不存在")
    fields = {}
    level = (request.form.get("level") or "").strip()
    if level:
        if level not in _LEVELS:
            return _error(f"非法等级：{level}")
        fields["level"] = level
    if request.form.get("token_quota") is not None:
        fields["token_quota"] = _int_form("token_quota", 0)
    if request.form.get("max_login_ips") is not None:
        fields["max_login_ips"] = _int_form("max_login_ips", 3)
    if request.form.get("is_active") is not None:
        fields["is_active"] = str(request.form.get("is_active")).strip().lower() in (
            "1", "true", "yes", "on",
        )
    password = request.form.get("password") or ""
    if password:
        if user.role == "admin" and user.id != current_user.user_id:
            return _error("不允许修改其他管理员的密码")
        fields["password"] = password
    try:
        fields["start_dt"] = _parse_date(request.form.get("start_dt"))
        fields["expiry_dt"] = _parse_date(request.form.get("expiry_dt"))
    except ValueError as e:
        return _error(str(e))
    # start/expiry 未传（值为 None）时不覆盖已有值
    fields = {
        k: v for k, v in fields.items()
        if not (k in ("start_dt", "expiry_dt") and v is None)
    }
    if not fields:
        return _error("没有需要更新的字段")
    # P4：改前快照（审计 diff 用）
    before = db.user_get(user_id)
    if not db.user_update(user_id, **fields):
        return _error("更新失败")
    after = db.user_get(user_id)
    _admin_op(f"编辑用户 {user.username}：{_diff_user(before, after, fields)}")
    return _ok()


@admin_bp.route("/user/del", methods=["POST"])
@admin_required
@reauth_required
def admin_user_del():
    user_id = _int_form("user_id", 0)
    user = db.user_get(user_id)
    if user is None:
        return _error("用户不存在")
    if user.role == "admin":
        return _error("管理员账号不允许删除")
    db.user_del(user_id)
    # 用户删除后保留其数据行与流水（可追溯），仅账号不可再登录
    _admin_op(f"删除用户 {user.username}")
    return _ok()


@admin_bp.route("/user/kick", methods=["POST"])
@admin_required
@reauth_required
def admin_user_kick():
    """强制下线：清空目标用户的全部服务端会话（其下一个请求即被登出）。"""
    user_id = _int_form("user_id", 0)
    user = db.user_get(user_id)
    if user is None:
        return _error("用户不存在")
    if user.role == "admin":
        return _error("管理员账号不允许踢下线")
    n = db.session_del_by_user(user_id)
    _admin_op(f"强制下线 {user.username}（清理 {n} 个会话）")
    return _ok({"kicked_sessions": n})


@admin_bp.route("/reauth", methods=["POST"])
@admin_required
def admin_reauth():
    """敏感操作二次认证：验证当前管理员登录密码，成功后 5 分钟内免重复输入。"""
    password = request.form.get("password") or ""
    user = db.user_get(current_user.user_id)
    if user is None or not password or not check_password_hash(user.pwd_hash, password):
        return _error("密码验证失败", 401)
    session["admin_reauth_dt"] = datetime.datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    db.user_log_add(
        current_user.user_id, current_user.username, "admin_op",
        "敏感操作二次认证通过", "",
    )
    return _ok({"valid_minutes": REAUTH_VALID_MINUTES})


@admin_bp.route("/user/freeze", methods=["POST"])
@admin_required
@reauth_required
def admin_user_freeze():
    """手动冻结/解冻：冻结时同时清空该用户服务端会话（立即强制下线）。"""
    user_id = _int_form("user_id", 0)
    user = db.user_get(user_id)
    if user is None:
        return _error("用户不存在")
    if user.role == "admin":
        return _error("管理员账号不允许冻结")
    freeze = str(request.form.get("freeze", "1")).strip() in ("1", "true", "yes", "on")
    db.user_update(user_id, is_active=not freeze)
    kicked = db.session_del_by_user(user_id) if freeze else 0
    _admin_op(
        f"{'冻结' if freeze else '解冻'}用户 {user.username}"
        + (f"（强制下线 {kicked} 个会话）" if kicked else "")
    )
    return _ok({"is_active": not freeze, "kicked_sessions": kicked})


@admin_bp.route("/logs", methods=["GET"])
@admin_required
def admin_logs():
    page = _int_param("page", 1)
    limit = _int_param("limit", 20)
    keyword = (request.args.get("keyword") or "").strip()
    action = (request.args.get("action") or "").strip()
    data, total = db.user_log_query(
        keyword=keyword or None,
        action=action or None,
        page=page,
        limit=limit,
    )
    return {"code": 0, "msg": "", "count": total, "data": data}


def _int_param(name, default):
    try:
        return int(request.args.get(name, "").strip() or default)
    except (TypeError, ValueError):
        return default


# ---------- P4：审计 diff（变更前后值） ----------

_DIFF_LABELS = {
    "level": "等级",
    "token_quota": "月token额度",
    "max_login_ips": "登录IP上限",
    "is_active": "状态",
    "start_dt": "开通时间",
    "expiry_dt": "到期时间",
    "role": "角色",
}


def _fmt_diff_val(key, value):
    if key == "is_active":
        return "启用" if value else "冻结"
    if key in ("start_dt", "expiry_dt") and isinstance(value, datetime.datetime):
        return _dt_str(value)
    return str(value) if value is not None else "未设置"


def _diff_user(before, after, fields) -> str:
    """对比改前/改后快照，产出中文化 diff 文案；密码只记“密码已修改”不落明文。"""
    parts = []
    for key in fields:
        if key == "password":
            parts.append("密码已修改")
            continue
        old_v = _fmt_diff_val(key, getattr(before, key, None))
        new_v = _fmt_diff_val(key, getattr(after, key, None))
        if old_v == new_v:
            continue
        label = _DIFF_LABELS.get(key, key)
        parts.append(f"{label}: {old_v}→{new_v}")
    return "；".join(parts) if parts else "无变化"


# ---------- P5：在线用户（会话表视图，过期标记） ----------

@admin_bp.route("/online", methods=["GET"])
@admin_required
def admin_online():
    users = {u.id: u for u in db.user_list()}
    data = []
    for row in db.session_list_all():
        u = users.get(row.user_id)
        role = u.role if u else "user"
        res = session_mgr.check_session(row, role)
        status = "在线" if res["ok"] else "已过期"
        data.append(
            {
                "session_id": row.session_id,
                "user_id": row.user_id,
                "username": row.username,
                "role": role,
                "ip": row.ip or "",
                "created_dt": _dt_str(row.created_dt),
                "last_active_dt": _dt_str(row.last_active_dt),
                "status": status,
            }
        )
    return {"code": 0, "msg": "", "count": len(data), "data": data}


# ---------- P6：用户列表 CSV 导出（UTF-8 BOM，不含敏感字段） ----------

@admin_bp.route("/user/export", methods=["GET"])
@admin_required
def admin_user_export():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["用户名", "等级", "状态", "月token额度", "本月已用", "今日次数",
         "IP上限", "开通时间", "到期时间", "创建时间"]
    )
    for u in db.user_list():
        writer.writerow(
            [
                u.username,
                "admin" if u.role == "admin" else (u.level or ""),
                "启用" if u.is_active else "冻结",
                int(u.token_quota or 0),
                db.token_usage_month_tokens(u.id),
                db.token_usage_daily_count(u.id),
                int(u.max_login_ips or 0),
                _dt_str(u.start_dt),
                _dt_str(u.expiry_dt),
                _dt_str(u.created_dt),
            ]
        )
    fname = "users_" + datetime.datetime.now().strftime("%Y%m%d") + ".csv"
    resp = Response(
        "\ufeff" + buf.getvalue(), mimetype="text/csv; charset=utf-8"
    )
    resp.headers["Content-Disposition"] = f"attachment; filename={fname}"
    return resp


# ---------- P7：用户详情（基本信息/在线会话/日志分页/AI 用量） ----------

@admin_bp.route("/user/detail", methods=["GET"])
@admin_required
def admin_user_detail():
    user_id = _int_param("user_id", 0)
    user = db.user_get(user_id)
    if user is None:
        return _error("用户不存在")
    log_page = max(_int_param("log_page", 1), 1)
    log_limit = min(max(_int_param("log_limit", 10), 1), 50)
    logs, log_total = db.user_log_query(
        user_id=user_id, page=log_page, limit=log_limit
    )
    return _ok(
        {
            "user": {
                "id": user.id,
                "username": user.username,
                "role": user.role,
                "level": user.level,
                "is_active": bool(user.is_active),
                "token_quota": int(user.token_quota or 0),
                "max_login_ips": int(user.max_login_ips or 0),
                "start_dt": _dt_str(user.start_dt),
                "expiry_dt": _dt_str(user.expiry_dt),
                "created_dt": _dt_str(user.created_dt),
            },
            "sessions": [
                {
                    "session_id": s.session_id,
                    "ip": s.ip or "",
                    "created_dt": _dt_str(s.created_dt),
                    "last_active_dt": _dt_str(s.last_active_dt),
                    "status": (
                        "在线"
                        if session_mgr.check_session(s, user.role)["ok"]
                        else "已过期"
                    ),
                }
                for s in db.session_list_by_user(user_id)
            ],
            "logs": {
                "data": logs,
                "count": log_total,
                "page": log_page,
                "limit": log_limit,
            },
            "usage": {
                "daily_count": db.token_usage_daily_count(user_id),
                "month_tokens": db.token_usage_month_tokens(user_id),
            },
        }
    )


# ---------- M2：顶部统计聚合（hAdmin 仪表盘数据源） ----------

@admin_bp.route("/stats", methods=["GET"])
@admin_required
def admin_stats():
    """用户概览 + 活跃度 + 趋势 + 等级分布，一次请求供顶部统计区渲染。"""
    now = datetime.datetime.now()
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    week_end = today0 + datetime.timedelta(days=7)

    users = db.user_list()
    users_by_id = {u.id: u for u in users}
    active = sum(1 for u in users if u.is_active)
    level_dist = {"free": 0, "vip": 0, "plus_vip": 0}
    expiring_soon = 0
    month_new = 0
    for u in users:
        if u.role == "admin":
            continue
        level_dist[u.level] = level_dist.get(u.level, 0) + 1
        if (
            u.is_active and u.expiry_dt
            and today0 <= u.expiry_dt <= week_end
        ):
            expiring_soon += 1
        if u.created_dt and u.created_dt >= month0:
            month_new += 1

    month_usage = db.token_usage_month_all()
    sessions = db.session_list_all()
    online_live = sum(
        1 for row in sessions
        if session_mgr.check_session(
            row,
            users_by_id[row.user_id].role if row.user_id in users_by_id else "user",
        )["ok"]
    )
    return _ok(
        {
            # 用户概览
            "total_users": len(users),
            "active": active,
            "frozen": len(users) - active,
            # 活跃度
            "today_calls": db.token_usage_daily_count_all(),
            "today_logins": db.user_log_count_since(today0, action="login"),
            "online_live": online_live,
            "online_sessions": len(sessions),
            "expiring_soon": expiring_soon,
            # 趋势（本月）
            "month_tokens": month_usage["tokens"],
            "month_calls": month_usage["count"],
            "month_logins": db.user_log_count_since(month0, action="login"),
            "month_new_users": month_new,
            # 等级分布（不含 admin）
            "level_dist": level_dist,
        }
    )
