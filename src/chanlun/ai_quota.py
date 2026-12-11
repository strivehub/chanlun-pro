# -*- coding: utf-8 -*-
"""AI 调用配额三重检查与用量流水。

- check_ai_quota: 等级 / 有效期 / 次数 / 额度 四层判定（admin 不限）
- record_ai_usage: AI 调用成功后落 cl_token_usage 流水
    （vip 按流水行数计日次、plus_vip 按 total_tokens 计自然月额度，
     服务商不返回 usage 时仍记一行、tokens 为 0，保证次数口径一致）
"""

import datetime


def check_ai_quota(db, user_id: int) -> tuple[bool, str]:
    """
    AI 调用前的配额检查。

    :return: (是否放行, 拒绝原因)
    规则：
    - user_id 无效 / 用户不存在 / 停用 → 拒
    - admin → 不限
    - 有效期：expiry_dt 非空且已过 → 拒（各等级通用）
    - vip：当天已调用过（流水行数 >= 1）→ 拒
    - plus_vip：本月 total_tokens >= token_quota（或未配额度）→ 拒
    - free：试用期内不限次
    """
    if not user_id or user_id <= 0:
        return False, "缺少用户上下文，禁止调用 AI"
    user = db.user_get(user_id)
    if user is None:
        return False, "用户不存在，禁止调用 AI"
    if not user.is_active:
        return False, "账号已停用，禁止调用 AI"
    if user.role == "admin":
        return True, ""

    now = datetime.datetime.now()
    if user.expiry_dt is not None and now > user.expiry_dt:
        return False, f"您的账号已于 {user.expiry_dt:%Y-%m-%d} 到期，请联系管理员续期"

    level = (user.level or "").lower()
    if level == "vip":
        if db.token_usage_daily_count(user_id) >= 1:
            return False, "VIP 等级每天仅可调用 1 次 AI，请明天再试"
        return True, ""
    if level == "plus_vip":
        quota = int(user.token_quota or 0)
        if quota <= 0:
            return False, "当前未配置 token 月额度，请联系管理员"
        if db.token_usage_month_tokens(user_id) >= quota:
            return False, f"本月 token 额度（{quota}）已用完，请联系管理员充值"
        return True, ""
    # free：试用期内不限次
    return True, ""


def record_ai_usage(db, user_id: int, biz_type: str, model: str, usage: dict | None):
    """AI 调用成功后落 cl_token_usage 流水。usage 为 ai_client 返回的 dict 或 None。"""
    if not user_id or user_id <= 0:
        return False
    usage = usage or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or 0)
    db.token_usage_add(
        user_id, biz_type, model, prompt_tokens, completion_tokens, total_tokens
    )
    return True
