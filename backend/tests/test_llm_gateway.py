"""模型网关的行为测试：不触网，只验证配置校验与确定性解码参数。"""

import pytest
from django.conf import settings as django_settings

from apps.agent.services import llm


def _creds(**over):
    cfg = dict(django_settings.LLM)
    cfg.update({"base_url": "https://example.test/v1", "api_key": "k", "model": "m"})
    cfg.update(over)
    return cfg


def test_missing_credentials_names_every_absent_key(settings):
    settings.LLM = _creds(base_url=None, api_key=None, model=None)
    with pytest.raises(llm.LLMNotConfigured) as excinfo:
        llm.ensure_configured()
    message = str(excinfo.value)
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        assert name in message


def test_partial_credentials_report_only_missing(settings):
    settings.LLM = _creds(api_key="")
    with pytest.raises(llm.LLMNotConfigured, match="LLM_API_KEY"):
        llm.ensure_configured()


def test_chat_fails_before_any_request_when_unconfigured(settings, monkeypatch):
    """无凭据必须显式失败，不得静默返回空答案冒充结果。"""
    settings.LLM = _creds(model=None)
    called = []
    monkeypatch.setattr(llm.litellm, "completion", lambda **kw: called.append(kw), raising=True)
    with pytest.raises(llm.LLMNotConfigured):
        llm.chat([{"role": "user", "content": "hi"}])
    assert called == []


def test_embed_requires_embedding_model(settings, monkeypatch):
    settings.LLM = _creds(embedding_model=None)
    called = []
    monkeypatch.setattr(llm.litellm, "embedding", lambda **kw: called.append(kw), raising=True)
    with pytest.raises(llm.LLMNotConfigured, match="LLM_EMBEDDING_MODEL"):
        llm.embed(["a"])
    assert called == []


def test_decoding_is_deterministic(settings):
    """温度固定为 0 且带 seed，否则同一配置的重跑无法比对。"""
    settings.LLM = _creds()
    kwargs = llm._base_kwargs()
    assert kwargs["temperature"] == 0.0
    assert isinstance(kwargs["seed"], int)


def test_usage_maps_tokens_and_unknown_cost(settings):
    class FakeUsage:
        prompt_tokens = 120
        completion_tokens = 34

    class FakeResponse:
        usage = FakeUsage()

    settings.LLM = _creds()
    usage = llm._usage_of(FakeResponse(), "model-not-in-cost-map")
    assert usage.input_tokens == 120
    assert usage.output_tokens == 34
    assert usage.total_tokens == 154
    # 无法计价的模型应记为未知，而不是 0
    assert usage.cost_micros is None
