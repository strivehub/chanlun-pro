# -*- coding: utf-8 -*-
"""Web 鉴权工具（供 create_app 内路由复用）。"""

import datetime
from functools import wraps

from flask import jsonify, session
from flask_login import current_user, login_required

# 敏感操作二次认证有效时长（分钟）：期间内输过密码即可免重复输入
REAUTH_VALID_MINUTES = 5


def admin_required(view):
    """
    管理员权限装饰器：叠加在 login_required 之上。

    - 未登录：交给 login_required 处理（401/重定向登录页）
    - 已登录但非 admin：统一 JSON 403（系统设置等接口均为 AJAX 调用）
    """

    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not (
            current_user.is_authenticated
            and getattr(current_user, "role", "") == "admin"
        ):
            return jsonify({"status": "error", "message": "需要管理员权限"}), 403
        return view(*args, **kwargs)

    return wrapped


def reauth_required(view):
    """
    敏感操作二次认证装饰器：须在 admin_required 之后（叠加使用）。

    要求管理员在 REAUTH_VALID_MINUTES 分钟内通过 /admin/reauth 验证过密码，
    否则返回 401 + action=reauth_required，由前端弹密码框重新认证后重试。
    """

    @wraps(view)
    def wrapped(*args, **kwargs):
        reauth_dt = session.get("admin_reauth_dt")
        if reauth_dt is not None:
            try:
                elapsed = (
                    datetime.datetime.now()
                    - datetime.datetime.strptime(reauth_dt, "%Y-%m-%d %H:%M:%S")
                ).total_seconds()
                if elapsed <= REAUTH_VALID_MINUTES * 60:
                    return view(*args, **kwargs)
            except (TypeError, ValueError):
                pass
        return (
            jsonify({
                "status": "error",
                "message": "敏感操作需要二次认证，请输入登录密码确认身份",
                "action": "reauth_required",
            }),
            401,
        )

    return wrapped
