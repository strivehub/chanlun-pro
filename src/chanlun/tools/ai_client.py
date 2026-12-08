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
_PROVIDER_DEFAULT_URLS = {
    "deepseek": "https://api.deepseek.com",
    "siliconflow": "https://api.siliconflow.cn/v1/",
}


def resolve_ai_config(config_module=config) -> AIConfig:
    provider = getattr(config_module, "AI_PROVIDER", "").strip().lower()
    api_url = getattr(config_module, "AI_API_URL", "").strip()
    api_key = getattr(config_module, "AI_API_KEY", "").strip()
    model = getattr(config_module, "AI_MODEL", "").strip()
    if api_url == "" and provider in _PROVIDER_DEFAULT_URLS:
        api_url = _PROVIDER_DEFAULT_URLS[provider]
    return AIConfig(provider=provider, api_url=api_url, api_key=api_key, model=model)


def request_ai_model(
    prompt: str,
    *,
    config_module=config,
    client_factory=openai.OpenAI,
    response_format: dict[str, Any] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    system_prompt: str | None = None,
    timeout: float = 120.0,
    max_retries: int = 1,
) -> dict:
    """
    调用 OpenAI 兼容的大模型服务。

    system_prompt: 角色与任务约束等放入 system 消息（指令遵循优于 user 内嵌）
    timeout: 单次请求超时（秒）。默认 120s——LLM 推理通常 30-60s，
        openai 客户端默认 600s 会在网络异常时长占调用线程，必须收紧
    max_retries: 客户端内的网络层重试次数（默认 1，避免重复计费放大延迟）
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

        response = client.chat.completions.create(**kwargs)
        message = response.choices[0].message
        content = message.content or ""
        refusal = getattr(message, "refusal", None)
        if content == "" and refusal is not None:
            return {
                "ok": False,
                "msg": f"**[OpenAI API 错误]**: {refusal}",
                "model": ai_config.model,
            }
        return {"ok": True, "msg": content, "model": ai_config.model}
    except openai.OpenAIError as oe:
        return {
            "ok": False,
            "msg": f"**[OpenAI API 错误]**: {str(oe)}",
            "model": ai_config.model,
        }
    except Exception as e:
        return {
            "ok": False,
            "msg": f"**[系统异常]**: {str(e)}",
            "model": ai_config.model,
        }
