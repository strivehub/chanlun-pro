# -*- coding: utf-8 -*-
"""
服务端登录会话管理（web 层共用，独立可测）。

判定依据：cl_login_sessions 服务端会话登记表（session 安全加强的地基）。
- 闲置超时：SESSION_IDLE_MINUTES（默认 120，滑动窗口，每次请求刷新 last_active_dt）
- 绝对超时：SESSION_ABSOLUTE_HOURS（默认 12，自会话创建起计）
- 服务器重启登出：启动时清空会话表（见 cl_app/__init__.py create_app）
- 单点登录：新登录踢掉该用户旧会话（新 session_id 之外全删）
- 记住我：默认不勾选（关闭浏览器即登出）；勾选后 remember cookie 有效期
  REMEMBER_ME_DAYS（默认 7）天，且仍受闲置/绝对超时约束

管理员（role == "admin"）豁免：闲置超时、绝对超时、单点登录踢旧会话。
"""

import secrets

from chanlun import config

# 会话 id 长度（hex 字符数）
SESSION_ID_LEN = 64


def new_session_id() -> str:
    return secrets.token_hex(SESSION_ID_LEN // 2)


def _idle_minutes() -> int:
    return int(getattr(config, "SESSION_IDLE_MINUTES", 120) or 0)


def _absolute_hours() -> float:
    return float(getattr(config, "SESSION_ABSOLUTE_HOURS", 12) or 0)


def remember_days() -> int:
    return int(getattr(config, "REMEMBER_ME_DAYS", 7) or 7)


def is_admin(role: str) -> bool:
    return (role or "") == "admin"


def check_session(row, role: str, now=None, session_id: str = "") -> dict:
    """
    校验一条服务端会话是否有效。

    :param row: cl_login_sessions 行（db.session_get 返回；None 表示会话不存在）
    :param role: 当前用户角色（admin 豁免闲置/绝对超时）
    :param now: 当前时间（测试注入）
    :return: {"ok": True}
             {"ok": False, "reason": "missing"|"mismatch"|"idle"|"absolute", "msg": "..."}
    """
    import datetime

    now = now or datetime.datetime.now()
    if row is None:
        return {"ok": False, "reason": "missing", "msg": "会话已失效，请重新登录"}
    if session_id and row.session_id != session_id:
        return {"ok": False, "reason": "mismatch", "msg": "会话已失效，请重新登录"}

    if is_admin(role):
        return {"ok": True}

    idle_min = _idle_minutes()
    if idle_min > 0 and row.last_active_dt is not None:
        idle_seconds = (now - row.last_active_dt).total_seconds()
        if idle_seconds > idle_min * 60:
            return {
                "ok": False,
                "reason": "idle",
                "msg": f"已超过 {idle_min} 分钟无操作，请重新登录",
            }

    abs_hours = _absolute_hours()
    if abs_hours > 0 and row.created_dt is not None:
        live_seconds = (now - row.created_dt).total_seconds()
        if live_seconds > abs_hours * 3600:
            return {
                "ok": False,
                "reason": "absolute",
                "msg": f"登录已超过 {abs_hours:g} 小时，请重新登录",
            }

    return {"ok": True}
