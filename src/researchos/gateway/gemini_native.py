"""Native Gemini adapter over the ``google-genai`` SDK.

:class:`GeminiNativeClient` exposes the small slice of the OpenAI client that
:class:`~researchos.gateway.model.ModelGateway` uses
(``client.chat.completions.create(**kwargs)`` and ``close()``), so retries,
pacing, fallbacks and usage accounting stay in one place. Responses are
returned as OpenAI-shaped mappings; SDK errors are re-raised as
:class:`GeminiAPIError` carrying an HTTP-style ``status_code`` that the
gateway's provider-agnostic error classification understands.

The SDK is imported lazily: install it with ``pip install -e ".[gemini]"``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

# OpenAI ``reasoning_effort`` -> Gemini ``thinking_level``. Gemini 3+/4 models
# always think; "none"/"minimal" map to the lowest level they accept.
_THINKING_LEVELS = {
    "none": "LOW",
    "minimal": "LOW",
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
    "xhigh": "XHIGH",
}
_AUTH_MARKERS = ("api_key_invalid", "api key not valid", "api key expired")


class GeminiAPIError(RuntimeError):
    """A Gemini API failure with an HTTP-style ``status_code``."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _wrap_error(exc: BaseException) -> BaseException:
    """Translate a ``google.genai`` API error; leave transport errors alone.

    Timeouts and connection failures keep their own class so the gateway's
    name-based retry classification still applies.
    """

    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        return exc
    message = str(exc)
    if any(marker in message.lower() for marker in _AUTH_MARKERS):
        code = 401
    return GeminiAPIError(message, status_code=code)


def split_messages(messages: Sequence[Mapping[str, Any]]) -> Tuple[str, str]:
    """Join OpenAI-style messages into ``(system_instruction, user_text)``."""

    system: List[str] = []
    user: List[str] = []
    for message in messages:
        content = str(message.get("content") or "")
        if not content:
            continue
        (system if message.get("role") == "system" else user).append(content)
    return "\n\n".join(system), "\n\n".join(user)


def build_config(
    *,
    system: str,
    temperature: Optional[float],
    max_tokens: Optional[int],
    response_format: Optional[Mapping[str, Any]] = None,
    reasoning_effort: Optional[str] = None,
    include_thoughts: bool = False,
) -> Dict[str, Any]:
    """A ``GenerateContentConfig`` mapping for one request."""

    config: Dict[str, Any] = {}
    if system:
        config["system_instruction"] = system
    if temperature is not None:
        config["temperature"] = temperature
    if max_tokens:
        config["max_output_tokens"] = int(max_tokens)
    if response_format:
        config["response_mime_type"] = "application/json"
        if response_format.get("type") == "json_schema":
            schema = (response_format.get("json_schema") or {}).get("schema")
            if schema:
                config["response_json_schema"] = schema
    thinking: Dict[str, Any] = {}
    if reasoning_effort:
        thinking["thinking_level"] = _THINKING_LEVELS.get(reasoning_effort, reasoning_effort)
    if include_thoughts:
        thinking["include_thoughts"] = True
    if thinking:
        config["thinking_config"] = thinking
    return config


def _get(value: Any, name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _parts(response: Any) -> List[Any]:
    candidates = _get(response, "candidates") or []
    if not candidates:
        return []
    content = _get(candidates[0], "content")
    return list(_get(content, "parts") or [])


def response_text(response: Any) -> Tuple[str, str]:
    """``(answer_text, thought_text)`` of a response or stream chunk."""

    answer: List[str] = []
    thoughts: List[str] = []
    for part in _parts(response):
        text = _get(part, "text")
        if not isinstance(text, str) or not text:
            continue
        (thoughts if _get(part, "thought") else answer).append(text)
    if not answer and not thoughts:
        text = _get(response, "text")
        if isinstance(text, str):
            answer.append(text)
    return "".join(answer), "".join(thoughts)


def response_usage(response: Any) -> Optional[Dict[str, Optional[int]]]:
    """OpenAI-style usage from Gemini ``usage_metadata`` (thinking counts as completion)."""

    meta = _get(response, "usage_metadata")
    if meta is None:
        return None
    prompt = _get(meta, "prompt_token_count")
    candidates = _get(meta, "candidates_token_count")
    thoughts = _get(meta, "thoughts_token_count")
    total = _get(meta, "total_token_count")
    completion = None
    if candidates is not None or thoughts is not None:
        completion = int(candidates or 0) + int(thoughts or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


class _Completions:
    def __init__(self, owner: "GeminiNativeClient") -> None:
        self._owner = owner

    def create(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        response_format: Optional[Mapping[str, Any]] = None,
        reasoning_effort: Optional[str] = None,
        stream: bool = False,
        **_: Any,
    ) -> Any:
        system, user = split_messages(messages)
        config = build_config(
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            reasoning_effort=reasoning_effort,
            include_thoughts=stream,
        )
        models = self._owner.models
        if not stream:
            try:
                response = models.generate_content(model=model, contents=user, config=config)
            except Exception as exc:
                raise _wrap_error(exc) from exc
            text, _thoughts = response_text(response)
            return {
                "choices": [{"message": {"role": "assistant", "content": text}}],
                "usage": response_usage(response),
            }

        try:
            chunks = iter(models.generate_content_stream(model=model, contents=user, config=config))
            # Pull the first chunk now so request errors surface here, where the
            # gateway retries them, rather than mid-iteration.
            first = next(chunks, None)
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return _openai_chunks(first, chunks)


def _openai_chunks(first: Any, rest: Iterator[Any]) -> Iterator[Dict[str, Any]]:
    def convert(chunk: Any) -> Dict[str, Any]:
        text, thoughts = response_text(chunk)
        delta: Dict[str, Any] = {}
        if text:
            delta["content"] = text
        if thoughts:
            delta["reasoning"] = thoughts
        out: Dict[str, Any] = {"choices": [{"delta": delta}] if delta else []}
        usage = response_usage(chunk)
        if usage is not None:
            out["usage"] = usage
        return out

    if first is None:
        return
    yield convert(first)
    try:
        for chunk in rest:
            yield convert(chunk)
    except Exception as exc:
        raise _wrap_error(exc) from exc


class GeminiNativeClient:
    """OpenAI-client-shaped wrapper around ``google.genai.Client``.

    ``sdk_client`` lets tests inject a fake exposing ``models.generate_content``
    and ``models.generate_content_stream``.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str],
        timeout_s: float = 20.0,
        base_url: Optional[str] = None,
        sdk_client: Any = None,
    ) -> None:
        if sdk_client is None:
            sdk_client = self._build_sdk_client(api_key, timeout_s, base_url)
        self._sdk = sdk_client
        self.chat = SimpleNamespace(completions=_Completions(self))

    @staticmethod
    def _build_sdk_client(api_key: Optional[str], timeout_s: float, base_url: Optional[str]) -> Any:
        try:
            from google import genai
        except ImportError as exc:  # pragma: no cover - depends on extras
            from researchos.gateway.model import ModelConfigError

            raise ModelConfigError(
                "The 'google-genai' package is required for the 'gemini-native' "
                "provider. Install it with `pip install -e \".[gemini]\"`, or use "
                "RESEARCHOS_MODEL_PROVIDER=gemini (OpenAI-compatible endpoint)."
            ) from exc
        http_options: Dict[str, Any] = {"timeout": int(timeout_s * 1000)}
        if base_url:
            http_options["base_url"] = base_url
        return genai.Client(api_key=api_key, http_options=http_options)

    @property
    def models(self) -> Any:
        return self._sdk.models

    def close(self) -> None:
        close = getattr(self._sdk, "close", None)
        if callable(close):
            close()


__all__ = [
    "GeminiAPIError",
    "GeminiNativeClient",
    "build_config",
    "response_text",
    "response_usage",
    "split_messages",
]
