"""The native Gemini adapter, exercised through ModelGateway with a fake SDK."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from researchos.gateway import ModelCallError, ModelConfig, ModelGateway, ModelRequestTooLargeError
from researchos.gateway.gemini_native import GeminiNativeClient


def part(text, thought=False):
    return SimpleNamespace(text=text, thought=thought)


def gen_response(*parts, prompt=10, candidates=4, thoughts=2, total=16):
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=list(parts)))],
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt,
            candidates_token_count=candidates,
            thoughts_token_count=thoughts,
            total_token_count=total,
        ),
    )


class FakeAPIError(Exception):
    """Shape of ``google.genai.errors.APIError``: an int ``code``."""

    def __init__(self, code, message):
        super().__init__(f"{code} {message}")
        self.code = code


class FakeModels:
    def __init__(self, results=(), stream_results=()):
        self.results = list(results)
        self.stream_results = list(stream_results)
        self.calls = []

    def _next(self, pool):
        result = pool.pop(0) if len(pool) > 1 else pool[0]
        if isinstance(result, BaseException):
            raise result
        return result

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        return self._next(self.results)

    def generate_content_stream(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config, "stream": True})
        chunks = self._next(self.stream_results)
        return iter(chunks)


def native_gateway(models, **overrides):
    cfg = ModelConfig(
        provider="gemini-native",
        model_id="gemini-4-hydrogen",
        base_url="https://generativelanguage.googleapis.com",
        api_key="k",
        max_retries=1,
        reasoning_effort="low",
        **overrides,
    )
    client = GeminiNativeClient(api_key="k", sdk_client=SimpleNamespace(models=models))
    return ModelGateway(cfg, client=client, sleep=lambda _s: None)


def test_complete_maps_request_and_usage_and_drops_thoughts():
    models = FakeModels([gen_response(part("hmm", thought=True), part("Answer"))])
    gateway = native_gateway(models)

    assert gateway.complete("question", system="be precise") == "Answer"

    call = models.calls[0]
    assert call["model"] == "gemini-4-hydrogen"
    assert call["contents"] == "question"
    assert call["config"]["system_instruction"] == "be precise"
    assert call["config"]["thinking_config"] == {"thinking_level": "LOW"}
    assert call["config"]["max_output_tokens"] == gateway.config.max_tokens
    usage = gateway.usage()
    # Thinking tokens count as completion tokens.
    assert (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]) == (10, 6, 16)


def test_complete_json_uses_response_json_schema():
    models = FakeModels([gen_response(part('{"ok": true}'))])
    gateway = native_gateway(models, json_schema=True)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}

    assert gateway.complete_json("q", schema=schema) == {"ok": True}
    config = models.calls[0]["config"]
    assert config["response_mime_type"] == "application/json"
    assert config["response_json_schema"] == schema


def test_stream_yields_thoughts_as_reasoning():
    chunks = [gen_response(part("plan", thought=True)), gen_response(part("Hel")), gen_response(part("lo"))]
    gateway = native_gateway(FakeModels(stream_results=[chunks]))

    assert list(gateway.stream("q")) == [("reasoning", "plan"), ("content", "Hel"), ("content", "lo")]
    assert gateway.usage()["calls"] == 1


def test_rate_limit_is_retried_then_succeeds():
    models = FakeModels([FakeAPIError(429, "RESOURCE_EXHAUSTED"), gen_response(part("ok"))])
    gateway = native_gateway(models)

    assert gateway.complete("q") == "ok"
    assert gateway.usage()["retries"] == 1


def test_invalid_key_disables_gateway():
    models = FakeModels([FakeAPIError(400, "INVALID_ARGUMENT. API key not valid. Please pass a valid API key.")])
    gateway = native_gateway(models)

    with pytest.raises(ModelCallError):
        gateway.complete("q")
    with pytest.raises(ModelCallError, match="authentication"):
        gateway.complete("q")
    assert len(models.calls) == 1


def test_oversized_input_is_request_too_large():
    models = FakeModels([FakeAPIError(
        400, "The input token count (2000000) exceeds the maximum number of tokens allowed (1048576).")])
    gateway = native_gateway(models)

    with pytest.raises(ModelRequestTooLargeError):
        gateway.complete("q")
