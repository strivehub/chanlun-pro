# -*- coding: utf-8 -*-
"""我的账户（登录用户本人可见）：等级 / 到期日 / 额度 / token 用量流水。"""

from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from chanlun.db import db

me_bp = Blueprint("me", __name__, url_prefix="/me",
                  template_folder="templates")


def _dt_str(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""


@me_bp.route("/", methods=["GET"])
@login_required
def me_page():
    user = db.user_get(current_user.user_id)
    if user is None:
        return render_template("me.html", has_user=False)
    info = {
        "username": user.username,
        "role": user.role,
        "level": user.level,
        "is_active": bool(user.is_active),
        "token_quota": int(user.token_quota or 0),
        "max_login_ips": int(user.max_login_ips or 0),
        "start_dt": _dt_str(user.start_dt),
        "expiry_dt": _dt_str(user.expiry_dt),
        "daily_count": db.token_usage_daily_count(user.id),
        "month_calls": db.token_usage_month_count(user.id),
        "month_tokens": db.token_usage_month_tokens(user.id),
    }
    return render_template("me.html", has_user=True, me=info,
                           current_uid=user.id)


@me_bp.route("/usage", methods=["GET"])
@login_required
def me_usage():
    try:
        page = max(1, int((request.args.get("page") or "1").strip()))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = min(100, max(1, int((request.args.get("limit") or "20").strip())))
    except (TypeError, ValueError):
        limit = 20
    data, total = db.token_usage_list(current_user.user_id, page=page, limit=limit)
    return {"code": 0, "msg": "", "count": total, "data": data}
