import os
import sys
from pathlib import Path
from types import SimpleNamespace

# 与其他测试一致：必须在 import chanlun 之前设置引擎并注入 src 路径
os.environ.setdefault("CL_ENGINE", "opensource")
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import openai  # noqa: E402

from chanlun.tools.ai_client import request_ai_model, resolve_ai_config  # noqa: E402


class FakeMessage:
    def __init__(self, content="AI response", refusal=None):
        self.content = content
        self.refusal = refusal


class FakeCompletions:
    def __init__(self, message=None):
        self.kwargs = None
        self.message = message or FakeMessage()

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(choices=[SimpleNamespace(message=self.message)])


class FakeClient:
    def __init__(self, api_key, base_url, timeout=None, max_retries=None):
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.chat = SimpleNamespace(completions=FakeCompletions())


def make_cfg(api_key="key", model="model-a"):
    return SimpleNamespace(
        AI_PROVIDER="deepseek",
        AI_API_URL="https://example.test/v1",
        AI_API_KEY=api_key,
        AI_MODEL=model,
    )


def test_resolve_ai_config_prefers_unified_config_and_provider_url():
    cfg = SimpleNamespace(
        AI_PROVIDER="deepseek",
        AI_API_URL="",
        AI_API_KEY="deepseek-key",
        AI_MODEL="deepseek-chat",
    )

    ai_config = resolve_ai_config(cfg)

    assert ai_config.provider == "deepseek"
    assert ai_config.api_url == "https://api.deepseek.com"
    assert ai_config.api_key == "deepseek-key"
    assert ai_config.model == "deepseek-chat"


def test_resolve_ai_config_uses_siliconflow_default_url():
    cfg = SimpleNamespace(
        AI_PROVIDER="siliconflow",
        AI_API_URL="",
        AI_API_KEY="sf-key",
        AI_MODEL="Pro/deepseek-ai/DeepSeek-V3",
    )

    ai_config = resolve_ai_config(cfg)

    assert ai_config.api_url == "https://api.siliconflow.cn/v1/"


def test_request_ai_model_uses_openai_compatible_client():
    clients = []

    def client_factory(**kwargs):
        client = FakeClient(**kwargs)
        clients.append(client)
        return client

    result = request_ai_model(
        "hello",
        config_module=make_cfg(),
        client_factory=client_factory,
        response_format={"type": "json_object"},
        temperature=0.2,
        max_tokens=2048,
    )

    assert result == {"ok": True, "msg": "AI response", "model": "model-a"}
    assert clients[0].api_key == "key"
    assert clients[0].base_url == "https://example.test/v1"
    assert clients[0].chat.completions.kwargs == {
        "model": "model-a",
        "messages": [{"role": "user", "content": "hello"}],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": 2048,
    }
    # 默认超时/重试：120s / 1（防止 openai 默认 600s 长占线程）
    assert clients[0].timeout == 120.0
    assert clients[0].max_retries == 1


def test_request_ai_model_reports_missing_config():
    cfg = SimpleNamespace(
        AI_PROVIDER="siliconflow",
        AI_API_URL="",
        AI_API_KEY="",
        AI_MODEL="",
    )

    result = request_ai_model("hello", config_module=cfg)

    assert result["ok"] is False
    assert "未正确配置" in result["msg"]
    assert result["model"] == ""


def test_timeout_and_retries_override_passed_to_factory():
    clients = []

    def client_factory(**kwargs):
        client = FakeClient(**kwargs)
        clients.append(client)
        return client

    request_ai_model(
        "hello",
        config_module=make_cfg(),
        client_factory=client_factory,
        timeout=33.0,
        max_retries=2,
    )

    assert clients[0].timeout == 33.0
    assert clients[0].max_retries == 2


def test_system_message_injected_first_when_provided():
    clients = []

    def client_factory(**kwargs):
        client = FakeClient(**kwargs)
        clients.append(client)
        return client

    request_ai_model(
        "user-data",
        config_module=make_cfg(),
        client_factory=client_factory,
        system_prompt="你是缠论分析助手",
    )

    msgs = clients[0].chat.completions.kwargs["messages"]
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"] == "你是缠论分析助手"
    assert msgs[1]["role"] == "user"
    assert msgs[1]["content"] == "user-data"


def test_no_system_message_without_param():
    clients = []

    def client_factory(**kwargs):
        client = FakeClient(**kwargs)
        clients.append(client)
        return client

    request_ai_model("user-data", config_module=make_cfg(), client_factory=client_factory)

    msgs = clients[0].chat.completions.kwargs["messages"]
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"


def test_refusal_wrapped_as_error():
    client = FakeClient(api_key="k", base_url="u")
    client.chat.completions.message = FakeMessage(content="", refusal="不合规")

    res = request_ai_model(
        "u", config_module=make_cfg(), client_factory=lambda **kw: client
    )
    assert res["ok"] is False
    assert "不合规" in res["msg"]


def test_openai_error_wrapped():
    def client_factory(**kwargs):
        raise openai.OpenAIError("connect fail")

    res = request_ai_model(
        "u", config_module=make_cfg(), client_factory=client_factory
    )
    assert res["ok"] is False
    assert "OpenAI API 错误" in res["msg"]


def test_unexpected_error_wrapped():
    def client_factory(**kwargs):
        raise RuntimeError("boom")

    res = request_ai_model(
        "u", config_module=make_cfg(), client_factory=client_factory
    )
    assert res["ok"] is False
    assert "系统异常" in res["msg"]
