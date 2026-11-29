"""Test the real LangChain client wiring with a simulated Vultr HTTP transport."""

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from virasatguide_ai_agent import providers
from virasatguide_backend.data.stories import story_key_for


class Answer(BaseModel):
    """Minimal model output schema for validating provider responses."""

    answer: str


def chat_response(content, finish_reason="stop"):
    """Produce a Vultr-style chat completion fixture."""
    return httpx.Response(200, json={
        "id": "chat-test", "object": "chat.completion", "created": 1,
        "model": providers.VULTR_CHAT_MODEL,
        "choices": [{"index": 0, "finish_reason": finish_reason,
                     "message": {"role": "assistant", "content": content}}],
    })


def mock_vultr(monkeypatch, handle):
    """Give the LangChain client an isolated HTTP transport and a dummy key."""
    class MockAsyncClient(httpx.AsyncClient):
        """Provide a real HTTPX client backed by the selected test response."""

        def __init__(self, **kwargs):
            """Install the per-test transport without changing the client type contract."""
            super().__init__(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setenv("VULTR_INFERENCE_API_KEY", "test-vultr-key")
    monkeypatch.setattr(providers.httpx, "AsyncClient", MockAsyncClient)


@pytest.mark.parametrize("structured", [False, True])
def test_langchain_calls_vultr(monkeypatch, structured):
    """Check the real outgoing request, plain narration, and schema validation."""

    def handle(request):
        """Inspect the endpoint, credential and message roles before sending the fixture."""
        assert str(request.url) == "https://api.vultrinference.com/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test-vultr-key"
        data = json.loads(request.content)
        assert data["model"] == "qwen3.8-flash-next"
        assert data["reasoning"] == {"enabled": False}
        assert data["messages"] == [{"role": "system", "content": "Answer."},
                                    {"role": "user", "content": '{"city":"Agra"}'}]
        if structured:
            assert data["response_format"]["json_schema"]["schema"] == Answer.model_json_schema()
            return chat_response('{"answer":"Taj Mahal"}')
        return chat_response("Taj Mahal")

    mock_vultr(monkeypatch, handle)
    result = asyncio.run(providers.generate("Answer.", '{"city":"Agra"}', schema=Answer if structured else None))
    assert result == (Answer(answer="Taj Mahal") if structured else "Taj Mahal")


@pytest.mark.parametrize("mode,status", [("auth", 503), ("quota", 503), ("timeout", 504),
                                           ("offline", 503), ("invalid", 502), ("truncated", 502)])
def test_provider_failures_hide_upstream_data(monkeypatch, mode, status):
    """Map provider failures and unusable completions to safe public errors."""

    def handle(request):
        """Return the provider failure for one scenario."""
        if mode == "timeout":
            raise httpx.ReadTimeout("private-transport-data")
        if mode == "offline":
            raise httpx.ConnectError("private-transport-data")
        if mode in {"auth", "quota"}:
            return httpx.Response(401 if mode == "auth" else 429, json={"error": "private-upstream-data"})
        if mode == "truncated":
            return chat_response('{"answer":"partial"}', finish_reason="length")
        return chat_response('{"unexpected":"private-response-data"}')

    mock_vultr(monkeypatch, handle)
    with pytest.raises(providers.GenerationError) as error:
        asyncio.run(providers.generate("Answer.", "Context.", schema=Answer))
    assert error.value.status_code == status
    assert "private" not in str(error.value) and "test-vultr-key" not in str(error.value)


def test_missing_and_legacy_spelled_key(monkeypatch):
    """Fail cleanly with no key and recognize the supplied mixed-case variable."""
    with pytest.raises(providers.GenerationError, match="VULTR_INFERENCE_API_KEY"):
        asyncio.run(providers.generate("Answer.", "Context."))
    monkeypatch.setenv("VULTr_INFERENCE_API_KEY", "compatible-key")
    assert providers.vultr_api_key() == "compatible-key"
    monkeypatch.setenv("VULTR_INFERENCE_API_KEY", "canonical-key")
    assert providers.vultr_api_key() == "canonical-key"


def test_story_cache_identifies_vultr_model_without_key(monkeypatch):
    """A model change invalidates the cache, while rotating a secret does not."""
    monument = {"id": 1, "name": "Taj Mahal"}
    prior = story_key_for(monument)
    monkeypatch.setenv("VULTR_INFERENCE_API_KEY", "first-test-key")
    key = story_key_for(monument)
    assert prior != key
    monkeypatch.setenv("VULTR_INFERENCE_API_KEY", "second-test-key")
    assert story_key_for(monument) == key
    monkeypatch.setattr(providers, "VULTR_CHAT_MODEL", "another-model")
    assert story_key_for(monument) != key
