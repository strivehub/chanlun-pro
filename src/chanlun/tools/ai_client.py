from dataclasses import dataclass
from typing import Any

import openai

from chanlun import config


@dataclass(frozen=True)
class AIConfig:
    provider: str
    api_url: str
    api_key: str
    model: str


# 各 AI 平台的默认 API URL（OpenAI 兼容格式）：
# 配置中 AI_API_URL 留空时按平台回退，避免用户只填 provider+key 时调不通
# 所有常见服务商均提供 OpenAI 兼容接口，统一走 chat/completions
_PROVIDER_DEFAULT_URLS = {
    "deepseek": "https://api.deepseek.com",
    "siliconflow": "https://api.siliconflow.cn/v1/",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    # 智谱 GLM
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    # 月之暗面 Kimi
    "kimi": "https://api.moonshot.cn/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    # 阿里通义千问
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    # 字节豆包（方舟）
    "doubao": "https://ark.cn-beijing.volces.com/api/v3",
    # 讯飞星火
    "spark": "https://spark-api-open.xf-yun.com/v1",
    # 腾讯混元
    "hunyuan": "https://api.hunyuan.cloud.tencent.com/v1",
    # 百度千帆
    "qianfan": "https://qianfan.baidubce.com/v2",
}


def _load_web_ai_settings() -> dict:
    """
    读取 web 系统设置页保存的 AI 配置（db.cache 'ai_keys'）。
    非运行环境（如部分测试场景）读取失败时按未配置处理，回退 config.py。
    """
    try:
        from chanlun.db import db

        setting = db.cache_get("ai_keys")
        return setting if isinstance(setting, dict) else {}
    except Exception:
        return {}


def resolve_ai_config(config_module=config) -> AIConfig:
    # 优先级：web 系统设置（DB，任一字段非空即整体启用，空字段按服务商默认回退）
    #         > config.py（DB 完全未配置时使用）
    setting = _load_web_ai_settings()
    vals = {k: (setting.get(k) or "").strip() for k in
            ("ai_provider", "ai_api_url", "ai_api_key", "ai_model")}
    cfg_fields = {
        "provider": getattr(config_module, "AI_PROVIDER", "").strip().lower(),
        "api_url": getattr(config_module, "AI_API_URL", "").strip(),
        "api_key": getattr(config_module, "AI_API_KEY", "").strip(),
        "model": getattr(config_module, "AI_MODEL", "").strip(),
    }
    if any(vals.values()):
        # DB 已配置：key/model 逐字段回退 config.py；
        # 但 provider 换了之后 config.py 的 URL 属于旧服务商，不可继承，
        # URL 留空时只按当前 provider 的默认地址回退
        provider = vals["ai_provider"].lower() or cfg_fields["provider"]
        api_key = vals["ai_api_key"] or cfg_fields["api_key"]
        model = vals["ai_model"] or cfg_fields["model"]
        api_url = vals["ai_api_url"]
    else:
        provider = getattr(config_module, "AI_PROVIDER", "").strip().lower()
        api_url = getattr(config_module, "AI_API_URL", "").strip()
        api_key = getattr(config_module, "AI_API_KEY", "").strip()
        model = getattr(config_module, "AI_MODEL", "").strip()
    if api_url == "" and provider in _PROVIDER_DEFAULT_URLS:
        api_url = _PROVIDER_DEFAULT_URLS[provider]
    return AIConfig(provider=provider, api_url=api_url, api_key=api_key, model=model)


def _extract_usage(response) -> dict | None:
    """从 OpenAI 兼容响应提取 token 用量；服务商未返回 usage 时容错为 None"""
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    total = getattr(usage, "total_tokens", None)
    if total is None:
        return None
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "total_tokens": total,
    }


def request_ai_model(
    prompt: str,
    *,
    config_module=config,
    client_factory=openai.OpenAI,
    response_format: dict[str, Any] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    system_prompt: str | None = None,
    timeout: float = 600.0,
    max_retries: int = 0,
) -> dict:
    """
    调用 OpenAI 兼容的大模型服务。

    system_prompt: 角色与任务约束等放入 system 消息（指令遵循优于 user 内嵌）
    timeout: 单次请求超时（秒）。Kimi K3 等推理模型可能超过 4 分钟，
        默认放宽到 600s；AI 调用已任务化，不再阻塞 web 请求线程。
    max_retries: 客户端内的网络层重试次数（默认 0）。超时重试会翻倍等待
        并可能重复计费，由任务层负责失败反馈。
    """
    ai_config = resolve_ai_config(config_module)
    if ai_config.api_key == "" or ai_config.model == "":
        return {
            "ok": False,
            "msg": "未正确配置大模型的 API key 和模型名称",
            "model": ai_config.model,
        }

    try:
        client = client_factory(
            api_key=ai_config.api_key,
            base_url=ai_config.api_url,
            timeout=timeout,
            max_retries=max_retries,
        )
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        kwargs = {
            "model": ai_config.model,
            "messages": messages,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            response = client.chat.completions.create(**kwargs)
        except (openai.BadRequestError, openai.UnprocessableEntityError):
            # 部分模型不支持可选参数（如推理型模型 Kimi K2-thinking /
            # DeepSeek-R1 不支持 temperature，o1 系列不支持非默认 temperature，
            # 部分模型不支持 response_format），服务商返回 400。
            # 优雅降级：去掉全部可选参数，以 model+messages 最小集重试一次
            minimal = {"model": ai_config.model, "messages": messages}
            if kwargs == minimal:
                raise
            response = client.chat.completions.create(**minimal)
        message = response.choices[0].message
        content = message.content or ""
        refusal = getattr(message, "refusal", None)
        if content == "" and refusal is not None:
            return {
                "ok": False,
                "msg": f"**[OpenAI API 错误]**: {refusal}",
                "model": ai_config.model,
                "usage": None,
            }
        return {
            "ok": True,
            "msg": content,
            "model": ai_config.model,
            "usage": _extract_usage(response),
        }
    except openai.OpenAIError as oe:
        return {
            "ok": False,
            "msg": f"**[OpenAI API 错误]**: {str(oe)}",
            "model": ai_config.model,
            "usage": None,
        }
    except Exception as e:
        return {
            "ok": False,
            "msg": f"**[系统异常]**: {str(e)}",
            "model": ai_config.model,
            "usage": None,
        }
