# -*- coding: utf-8 -*-
"""
用户认证服务（web 登录共用，独立可测）。

职责：
- 密码校验：werkzeug PBKDF2 哈希
- 防爆破：同一用户名连续失败 5 次锁定 10 分钟（进程内存，重启清零可接受）
- 登录 IP 限制：近 30 天成功登录的不同 IP 数不超过 max_login_ips，超出拒绝
- 操作日志：成功(login) / 失败(login_denied) 均落 cl_user_logs，
  IP 数限制统计依赖成功登录日志（user_login_ips 按此去重）

统一错误提示"用户名或密码错误"，不区分用户名不存在与密码错误，避免账号枚举。
"""

import datetime
import threading

from werkzeug.security import check_password_hash

# 防爆破状态：{username: (连续失败次数, 锁定截止 datetime 或 None)}
_FAIL_LOCK: dict = {}
_LOCK = threading.Lock()

MAX_FAILS = 5
LOCK_SECONDS = 600
IP_WINDOW_DAYS = 30

_WRONG_PWD_MSG = "用户名或密码错误"


def _now():
    return datetime.datetime.now()


def login_lock_seconds(username: str, now=None) -> int:
    """当前用户名剩余锁定秒数，0 表示未锁定。"""
    now = now or _now()
    with _LOCK:
        state = _FAIL_LOCK.get(username)
        if not state:
            return 0
        fails, lock_until = state
        if lock_until is None:
            return 0
        remain = (lock_until - now).total_seconds()
        if remain <= 0:
            _FAIL_LOCK.pop(username, None)
            return 0
        return int(remain)


def _record_fail(username: str):
    """记录一次登录失败；达到 MAX_FAILS 次进入锁定。"""
    now = _now()
    with _LOCK:
        state = _FAIL_LOCK.get(username)
        fails = (state[0] if state else 0) + 1
        lock_until = (
            now + datetime.timedelta(seconds=LOCK_SECONDS) if fails >= MAX_FAILS else None
        )
        _FAIL_LOCK[username] = (fails, lock_until)


def _clear_fail(username: str):
    with _LOCK:
        _FAIL_LOCK.pop(username, None)


def reset_lock_state():
    """清空防爆破状态（测试用）。"""
    with _LOCK:
        _FAIL_LOCK.clear()


def check_ip_limit(db, user, ip: str):
    """
    登录 IP 数限制检查。

    近 IP_WINDOW_DAYS 天成功登录过的不同 IP 记为已占用名额；
    当前 IP 已在名单内直接放行，为全新 IP 且名额已满则拒绝。
    :return: (ok: bool, msg: str)
    """
    if not ip:
        return True, ""
    ips = db.user_login_ips(user.id, days=IP_WINDOW_DAYS)
    if ip in ips:
        return True, ""
    max_ips = user.max_login_ips or 0
    if max_ips and len(ips) >= max_ips:
        return False, (
            f"登录 IP 数已达上限（{max_ips} 个），当前 IP {ip} 无权限，请联系管理员"
        )
    return True, ""


def authenticate(db, username: str, password: str, ip: str = "") -> dict:
    """
    认证入口。

    :param db: chanlun.db 的 DB 实例（依赖注入便于测试）
    :return: {"ok": True, "user": <TableByUser 行>}
             {"ok": False, "msg": "提示信息", "action": "missing"|"inactive"|
              "locked"|"wrong_pwd"|"ip_limit"}
    """
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        return {"ok": False, "msg": "请输入用户名和密码", "action": "missing"}

    # 防爆破：锁定期间一律拒绝
    lock_seconds = login_lock_seconds(username)
    if lock_seconds > 0:
        return {
            "ok": False,
            "msg": f"失败次数过多，账号已临时锁定，请 {lock_seconds} 秒后重试",
            "action": "locked",
        }

    user = db.user_get_by_name(username)
    if user is None:
        return {"ok": False, "msg": _WRONG_PWD_MSG, "action": "wrong_pwd"}

    if not user.is_active:
        db.user_log_add(user.id, username, "login_denied", "账号已停用", ip=ip)
        return {"ok": False, "msg": "账号已停用，请联系管理员", "action": "inactive"}

    if not check_password_hash(user.pwd_hash, password):
        _record_fail(username)
        rest = MAX_FAILS - _current_fails(username)
        db.user_log_add(user.id, username, "login_denied", "密码错误", ip=ip)
        if login_lock_seconds(username) > 0:
            return {
                "ok": False,
                "msg": f"失败次数过多，账号已临时锁定 {LOCK_SECONDS // 60} 分钟",
                "action": "locked",
            }
        return {
            "ok": False,
            "msg": _WRONG_PWD_MSG + (f"（再错 {rest} 次将临时锁定）" if rest > 0 else ""),
            "action": "wrong_pwd",
        }

    # 登录 IP 数限制（当前 IP 不占已用名额：从成功日志统计，未写入前检查）
    ok, msg = check_ip_limit(db, user, ip)
    if not ok:
        db.user_log_add(user.id, username, "login_denied", "登录IP数超上限", ip=ip)
        return {"ok": False, "msg": msg, "action": "ip_limit"}

    _clear_fail(username)
    db.user_log_add(user.id, username, "login", "登录成功", ip=ip)
    return {"ok": True, "user": user}


def _current_fails(username: str) -> int:
    with _LOCK:
        state = _FAIL_LOCK.get(username)
        return state[0] if state else 0
