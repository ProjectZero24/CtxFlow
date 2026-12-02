"""Single model gateway for ResearchOS.

This package is the only place in the codebase that imports a provider SDK
(``openai``, or ``google-genai`` for the ``gemini-native`` provider), and it
does so lazily so a core install without the ``llm`` extra keeps working.
Agents and skills never see a client: they receive a
plain ``(prompt, system="") -> str`` callable.

Configuration is environment-driven (see :data:`PROVIDER_PRESETS` and
:func:`load_model_config`). The feature flag ``RESEARCHOS_MODEL_ENABLED``
defaults to off, which preserves the deterministic, no-network behaviour of
``create_app()`` and the existing test suite.

Contract (MVP plan section 11/12)::

    gateway = create_model_gateway()
    if gateway is not None:
        answer = gateway.complete(prompt, system="You are ...")

    # Agents receive the callable, not the gateway:
    SynthesizerAgent(ctxflow=ctxflow, llm=gateway)
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429})
_JSON_REPAIR_SYSTEM = (
    "You repair malformed JSON. Return only one valid JSON value. "
    "Do not add prose or markdown fences."
)
_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ModelGatewayError(RuntimeError):
    """Base class for gateway failures."""


class ModelConfigError(ModelGatewayError, ValueError):
    """Invalid provider/model configuration."""


class ModelCallError(ModelGatewayError):
    """A provider call failed after the configured number of attempts."""

    def __init__(
        self,
        message: str,
        *,
        attempts: int = 0,
        last_error: Optional[BaseException] = None,
    ) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.last_error = last_error


class ModelRequestTooLargeError(ModelCallError):
    """The provider rejected a request as larger than it accepts.

    ``limit_tokens`` and ``requested_tokens`` are parsed from the provider
    message when it states them (for example Groq's tokens-per-minute 413:
    "Limit 8000, Requested 10964"), so callers can shrink the prompt to fit.
    """

    def __init__(
        self,
        message: str,
        *,
        attempts: int = 0,
        last_error: Optional[BaseException] = None,
        limit_tokens: Optional[int] = None,
        requested_tokens: Optional[int] = None,
    ) -> None:
        super().__init__(message, attempts=attempts, last_error=last_error)
        self.limit_tokens = limit_tokens
        self.requested_tokens = requested_tokens


class ModelResponseError(ModelGatewayError):
    """The provider returned a response the gateway could not use."""


# ---------------------------------------------------------------------------
# Provider presets
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ProviderPreset:
    """Connection details for one provider.

    Most providers speak the OpenAI chat-completions protocol. ``native``
    presets are served by an in-gateway adapter that exposes the same client
    surface over the provider's own SDK (see :mod:`researchos.gateway.gemini_native`).
    """

    base_url: str
    default_model: str
    api_key_env: Optional[str] = None
    requires_api_key: bool = True
    json_object: bool = True
    json_schema: bool = False
    # Extra variables accepted for the API key, checked after ``api_key_env``.
    alt_api_key_envs: Tuple[str, ...] = ()
    native: bool = False
    # Default reasoning effort sent with every call (None = provider default).
    reasoning_effort: Optional[str] = None
    # Default completion limit; reasoning models spend part of it thinking.
    default_max_tokens: Optional[int] = None


GEMINI_DEFAULT_MODEL = "gemini-4-hydrogen"
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})

PROVIDER_PRESETS: Dict[str, ProviderPreset] = {
    "gemini": ProviderPreset(
        base_url=GEMINI_OPENAI_BASE_URL,
        default_model=GEMINI_DEFAULT_MODEL,
        api_key_env="GEMINI_API_KEY",
        alt_api_key_envs=("GOOGLE_API_KEY",),
        json_object=True,
        json_schema=True,
        reasoning_effort="low",
        default_max_tokens=8_192,
    ),
    "gemini-native": ProviderPreset(
        base_url="https://generativelanguage.googleapis.com",
        default_model=GEMINI_DEFAULT_MODEL,
        api_key_env="GEMINI_API_KEY",
        alt_api_key_envs=("GOOGLE_API_KEY",),
        json_object=True,
        json_schema=True,
        native=True,
        reasoning_effort="low",
        default_max_tokens=8_192,
    ),
    "groq": ProviderPreset(
        base_url="https://api.groq.com/openai/v1",
        default_model="openai/gpt-oss-20b",
        api_key_env="GROQ_API_KEY",
        json_object=True,
        json_schema=True,
    ),
    "ollama": ProviderPreset(
        base_url="http://localhost:11434/v1",
        default_model="qwen3:8b",
        api_key_env=None,
        requires_api_key=False,
        json_object=True,
        json_schema=False,
    ),
    "nvidia": ProviderPreset(
        base_url="https://integrate.api.nvidia.com/v1",
        default_model="meta/llama-3.3-70b-instruct",
        api_key_env="NVIDIA_API_KEY",
        json_object=True,
        json_schema=False,
    ),
    "openrouter": ProviderPreset(
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-oss-20b",
        api_key_env="OPENROUTER_API_KEY",
        json_object=True,
        json_schema=False,
    ),
    "hf": ProviderPreset(
        base_url="https://router.huggingface.co/v1",
        default_model="Qwen/Qwen3-8B",
        api_key_env="HF_TOKEN",
        json_object=True,
        json_schema=False,
    ),
}

DEFAULT_PROVIDER = "gemini"


# Context windows (input + output tokens) of commonly used models, matched by
# substring of the lower-cased model id. Providers can serve a smaller window
# than the model supports, so RESEARCHOS_MODEL_CONTEXT_WINDOW always wins.
MODEL_CONTEXT_WINDOWS: Tuple[Tuple[str, int], ...] = (
    ("gemini", 1_048_576),
    ("gpt-4.1", 1_047_576),
    ("llama-4", 131_072),
    ("claude", 200_000),
    ("gpt-oss", 131_072),
    ("gpt-4o", 128_000),
    ("o3", 200_000),
    ("o4", 200_000),
    ("llama-3.3", 131_072),
    ("llama-3.1", 131_072),
    ("deepseek", 128_000),
    ("kimi", 131_072),
    ("qwen3", 32_768),
    ("qwen2.5", 32_768),
    ("mistral", 32_768),
    ("gemma", 32_768),
)
DEFAULT_CONTEXT_WINDOW = 32_768
# Ollama serves its configured num_ctx, which is far below the model maximum
# unless the operator raises it; assume a conservative window.
OLLAMA_CONTEXT_WINDOW = 8_192
DEFAULT_MAX_OUTPUT_TOKENS = 2_048


def known_context_window(provider: str, model_id: str) -> int:
    """Best-known context window for ``model_id`` served by ``provider``."""

    if provider == "ollama":
        return OLLAMA_CONTEXT_WINDOW
    lowered = model_id.lower()
    for marker, window in MODEL_CONTEXT_WINDOWS:
        if marker in lowered:
            return window
    return DEFAULT_CONTEXT_WINDOW


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Upper bound on retries after the first attempt. Three attempts is the
# documented default; ten is already generous and still bounded.
_MAX_RETRIES = 10

# Free tiers (for example Groq's 8k tokens-per-minute window) reject a call
# with a "try again in Ns" hint. Honour the hint, but keep one stalled call
# from parking the whole run: never sleep longer than this, per attempt.
_MAX_RETRY_DELAY_S = 30.0

# Pacing under a tokens-per-minute limit: the provider's rolling window, the
# longest a single call waits for room in it, the share of a per-request limit
# kept free for tokenizer drift, and the smallest completion worth requesting.
_RATE_WINDOW_S = 60.0
_MAX_PACING_WAIT_S = 60.0
_REQUEST_LIMIT_MARGIN = 0.05
MIN_COMPLETION_TOKENS = 256


@dataclass(frozen=True)
class ModelConfig:
    """Resolved gateway configuration.

    ``max_retries`` is the number of retries *after* the first attempt, so
    the default of ``2`` allows at most three attempts per call. It is capped
    at :data:`_MAX_RETRIES` so a typo cannot turn one call into an hours-long
    retry storm.
    """

    provider: str = DEFAULT_PROVIDER
    model_id: str = PROVIDER_PRESETS[DEFAULT_PROVIDER].default_model
    base_url: str = PROVIDER_PRESETS[DEFAULT_PROVIDER].base_url
    api_key: Optional[str] = None
    timeout_s: float = 20.0
    max_retries: int = 2
    temperature: float = 0.0
    max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    json_object: bool = True
    json_schema: bool = False
    # Total model context window (prompt + completion) in tokens; 0 = use the
    # known window for ``model_id``.
    context_window: int = 0
    # Provider tokens-per-minute allowance; 0 = unknown (learned from the
    # provider's rate-limit errors instead).
    tokens_per_minute: int = 0
    # Reasoning effort for thinking models (None = provider default).
    reasoning_effort: Optional[str] = None

    def __post_init__(self) -> None:
        if self.provider not in PROVIDER_PRESETS:
            raise ModelConfigError(
                "Unsupported RESEARCHOS_MODEL_PROVIDER "
                f"{self.provider!r}; expected one of "
                + ", ".join(sorted(PROVIDER_PRESETS))
            )
        if not self.model_id:
            raise ModelConfigError("RESEARCHOS_MODEL_ID must not be empty")
        if self.timeout_s <= 0:
            raise ModelConfigError("RESEARCHOS_MODEL_TIMEOUT_S must be > 0")
        if self.max_retries < 0:
            raise ModelConfigError("RESEARCHOS_MAX_RETRIES must be >= 0")
        if self.max_retries > _MAX_RETRIES:
            raise ModelConfigError(
                f"RESEARCHOS_MAX_RETRIES must be <= {_MAX_RETRIES}, "
                f"got {self.max_retries}"
            )
        if self.max_tokens <= 0:
            raise ModelConfigError("max_tokens must be > 0")
        if not 0.0 <= self.temperature <= 2.0:
            raise ModelConfigError("temperature must be between 0 and 2")
        if self.context_window < 0:
            raise ModelConfigError("RESEARCHOS_MODEL_CONTEXT_WINDOW must be >= 0")
        if self.context_window and self.context_window <= self.max_tokens:
            raise ModelConfigError(
                "RESEARCHOS_MODEL_CONTEXT_WINDOW must be larger than "
                "RESEARCHOS_MODEL_MAX_TOKENS"
            )
        if self.tokens_per_minute < 0:
            raise ModelConfigError("RESEARCHOS_MODEL_TPM must be >= 0")
        if self.reasoning_effort is not None and self.reasoning_effort not in REASONING_EFFORTS:
            raise ModelConfigError(
                "RESEARCHOS_MODEL_REASONING_EFFORT must be one of "
                + ", ".join(sorted(REASONING_EFFORTS)) + " or 'default'"
            )

    @property
    def resolved_context_window(self) -> int:
        return self.context_window or known_context_window(self.provider, self.model_id)


def _read_env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    """Return an env mapping, merging the project ``.env`` for defaults.

    An explicitly supplied mapping is used as-is so tests are isolated from
    the developer's local ``.env``.
    """

    if env is not None:
        return env

    merged: Dict[str, str] = {}
    try:
        from dotenv import dotenv_values

        merged.update(
            {key: value for key, value in dotenv_values().items() if value is not None}
        )
    except Exception:  # pragma: no cover - dotenv is a core dependency
        pass
    merged.update(os.environ)
    return merged


def model_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether the model gateway should be constructed.

    Disabled by default so ``create_app()`` stays deterministic and makes no
    network calls unless the operator opts in.
    """

    raw = _read_env(env).get("RESEARCHOS_MODEL_ENABLED", "")
    return str(raw).strip().lower() in _TRUTHY


def _parse_float(raw: Any, default: float, name: str) -> float:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ModelConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise ModelConfigError(f"{name} must be > 0, got {value}")
    return value


def _parse_int(raw: Any, default: int, name: str) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ModelConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < 0:
        raise ModelConfigError(f"{name} must be >= 0, got {value}")
    return value


def load_model_config(env: Optional[Mapping[str, str]] = None) -> ModelConfig:
    """Resolve ``RESEARCHOS_MODEL_*`` variables into a :class:`ModelConfig`.

    Recognised variables:

    ``RESEARCHOS_MODEL_PROVIDER``
        ``gemini`` (default; Gemini's OpenAI-compatible endpoint),
        ``gemini-native`` (the ``google-genai`` SDK), ``groq``, ``ollama``,
        ``nvidia``, ``openrouter`` or ``hf``. Gemini reads ``GEMINI_API_KEY``
        (or ``GOOGLE_API_KEY``).
    ``RESEARCHOS_MODEL_ID``
        Provider model id; defaults to the preset.
    ``RESEARCHOS_MODEL_REASONING_EFFORT``
        ``none``/``minimal``/``low``/``medium``/``high``/``xhigh`` for thinking
        models, or ``default`` to send nothing. Gemini presets default to
        ``low``; other providers send nothing unless set.
    ``RESEARCHOS_MODEL_TIMEOUT_S``
        Per-request timeout in seconds; default ``20``.
    ``RESEARCHOS_MODEL_MAX_TOKENS``
        Maximum completion length in tokens; default ``2048`` (``8192`` for
        Gemini, whose thinking tokens count toward the limit).
    ``RESEARCHOS_MODEL_CONTEXT_WINDOW``
        Total context window the provider serves (prompt + completion), in
        tokens. Defaults to the known window of the model id; set it when the
        provider serves a different size (for example Ollama's ``num_ctx``).
    ``RESEARCHOS_MAX_RETRIES``
        Retries after the first attempt; default ``2``.
    ``RESEARCHOS_MODEL_TPM``
        The provider's tokens-per-minute allowance (for example ``8000`` on
        Groq's free tier). Calls are paced to it and prompts sized to fit one
        request under it. Unset, the gateway learns it from the provider's
        first rate-limit or request-too-large error.
    ``RESEARCHOS_MODEL_BASE_URL`` / ``RESEARCHOS_MODEL_API_KEY``
        Optional escape hatches for self-hosted or proxied endpoints.
    """

    values = _read_env(env)
    provider = str(values.get("RESEARCHOS_MODEL_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    preset = PROVIDER_PRESETS.get(provider)
    if preset is None:
        raise ModelConfigError(
            "Unsupported RESEARCHOS_MODEL_PROVIDER "
            f"{provider!r}; expected one of " + ", ".join(sorted(PROVIDER_PRESETS))
        )

    model_id = str(values.get("RESEARCHOS_MODEL_ID") or preset.default_model).strip()
    base_url = str(values.get("RESEARCHOS_MODEL_BASE_URL") or preset.base_url).strip()
    raw_key = values.get("RESEARCHOS_MODEL_API_KEY")
    for key_env in (preset.api_key_env, *preset.alt_api_key_envs):
        if raw_key or not key_env:
            continue
        raw_key = values.get(key_env)
    api_key = str(raw_key).strip() if raw_key else None

    if preset.requires_api_key and not api_key:
        env_name = preset.api_key_env or "RESEARCHOS_MODEL_API_KEY"
        raise ModelConfigError(
            f"{env_name} must be set to use the {provider!r} provider"
        )

    # Ollama ignores the key, but the OpenAI client requires a non-empty value.
    if not preset.requires_api_key and not api_key:
        api_key = "ollama"

    raw_effort = str(values.get("RESEARCHOS_MODEL_REASONING_EFFORT") or "").strip().lower()
    if not raw_effort:
        reasoning_effort = preset.reasoning_effort
    elif raw_effort == "default":
        reasoning_effort = None
    else:
        reasoning_effort = raw_effort

    return ModelConfig(
        provider=provider,
        model_id=model_id,
        base_url=base_url,
        api_key=api_key,
        reasoning_effort=reasoning_effort,
        timeout_s=_parse_float(
            values.get("RESEARCHOS_MODEL_TIMEOUT_S"),
            20.0,
            "RESEARCHOS_MODEL_TIMEOUT_S",
        ),
        max_retries=_parse_int(
            values.get("RESEARCHOS_MAX_RETRIES"),
            2,
            "RESEARCHOS_MAX_RETRIES",
        ),
        max_tokens=_parse_int(
            values.get("RESEARCHOS_MODEL_MAX_TOKENS"),
            preset.default_max_tokens or DEFAULT_MAX_OUTPUT_TOKENS,
            "RESEARCHOS_MODEL_MAX_TOKENS",
        ),
        context_window=_parse_int(
            values.get("RESEARCHOS_MODEL_CONTEXT_WINDOW"),
            0,
            "RESEARCHOS_MODEL_CONTEXT_WINDOW",
        ),
        tokens_per_minute=_parse_int(
            values.get("RESEARCHOS_MODEL_TPM"),
            0,
            "RESEARCHOS_MODEL_TPM",
        ),
        json_object=preset.json_object,
        json_schema=preset.json_schema,
    )


# Settings that describe the primary endpoint only; a fallback provider uses
# its own preset URL, API-key variable and known context window.
_PRIMARY_ONLY_SETTINGS = (
    "RESEARCHOS_MODEL_ID",
    "RESEARCHOS_MODEL_BASE_URL",
    "RESEARCHOS_MODEL_API_KEY",
    "RESEARCHOS_MODEL_CONTEXT_WINDOW",
    "RESEARCHOS_MODEL_TPM",
    "RESEARCHOS_MODEL_REASONING_EFFORT",
)


def load_fallback_configs(env: Optional[Mapping[str, str]] = None) -> Tuple[ModelConfig, ...]:
    """Resolve ``RESEARCHOS_MODEL_FALLBACKS`` into ordered fallback configs.

    The value is a comma-separated list of ``provider`` or ``provider:model``
    entries, for example ``openrouter:openai/gpt-oss-20b,ollama:qwen3:8b``.
    Each fallback uses its provider preset's endpoint and API-key variable.
    Fallbacks are opt-in because they send the same prompt to another vendor.
    """

    values = _read_env(env)
    raw = str(values.get("RESEARCHOS_MODEL_FALLBACKS") or "").strip()
    if not raw:
        return ()
    shared = {k: v for k, v in values.items() if k not in _PRIMARY_ONLY_SETTINGS}
    configs: List[ModelConfig] = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        provider, _, model_id = entry.partition(":")
        overrides = dict(shared)
        overrides["RESEARCHOS_MODEL_PROVIDER"] = provider.strip()
        if model_id.strip():
            overrides["RESEARCHOS_MODEL_ID"] = model_id.strip()
        try:
            configs.append(load_model_config(overrides))
        except ModelConfigError as exc:
            raise ModelConfigError(f"RESEARCHOS_MODEL_FALLBACKS entry {entry!r}: {exc}") from exc
    return tuple(configs)


# ---------------------------------------------------------------------------
# Usage accounting
# ---------------------------------------------------------------------------

@dataclass
class _Stats:
    calls: int = 0
    failures: int = 0
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_calls: int = 0
    latency_ms: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "calls": self.calls,
            "failures": self.failures,
            "retries": self.retries,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "estimated_calls": self.estimated_calls,
            "latency_ms": round(self.latency_ms, 3),
        }


def _accumulate(total: _Stats, part: _Stats) -> None:
    for name in (
        "calls",
        "failures",
        "retries",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_calls",
        "latency_ms",
    ):
        setattr(total, name, getattr(total, name) + getattr(part, name))


def estimate_tokens(text: str) -> int:
    """Estimate tokens at the project's 4-characters-per-token convention."""

    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def _get_attr_or_key(value: Any, name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _response_content(response: Any) -> str:
    choices = _get_attr_or_key(response, "choices")
    if not choices:
        raise ModelResponseError("provider response contained no choices")
    message = _get_attr_or_key(choices[0], "message")
    content = _get_attr_or_key(message, "content")
    if not isinstance(content, str) or not content.strip():
        raise ModelResponseError("provider returned an empty completion")
    return content


def _response_usage(response: Any) -> Optional[Tuple[Optional[int], Optional[int], Optional[int]]]:
    usage = _get_attr_or_key(response, "usage")
    if usage is None:
        return None
    return (
        _get_attr_or_key(usage, "prompt_tokens"),
        _get_attr_or_key(usage, "completion_tokens"),
        _get_attr_or_key(usage, "total_tokens"),
    )


def _parse_json(text: str) -> Any:
    """Parse JSON, tolerating markdown fences and leading/trailing prose."""

    stripped = text.strip()
    fenced = _FENCE_RE.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()

    try:
        return json.loads(stripped)
    except json.JSONDecodeError as first_error:
        starts = [index for index in (stripped.find("{"), stripped.find("[")) if index >= 0]
        if not starts:
            raise first_error
        start = min(starts)
        end = max(stripped.rfind("}"), stripped.rfind("]"))
        if end <= start:
            raise first_error
        return json.loads(stripped[start : end + 1])


def _status_code(exc: BaseException) -> Any:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = _get_attr_or_key(getattr(exc, "response", None), "status_code")
    return status


def _is_retryable(exc: BaseException) -> bool:
    """Classify provider errors without importing the SDK."""

    if isinstance(exc, (ValueError, TypeError, KeyError, ModelConfigError)):
        return False
    if isinstance(exc, ModelResponseError):
        # Empty/obstructed completions are worth one more attempt.
        return True

    status = _status_code(exc)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS or status >= 500

    name = type(exc).__name__.lower()
    return any(
        marker in name
        for marker in (
            "timeout",
            "connection",
            "ratelimit",
            "internalserver",
            "serviceunavailable",
        )
    )


def _is_auth_error(exc: BaseException) -> bool:
    """True for a bad/missing API key (HTTP 401), which will not self-heal."""

    if _status_code(exc) == 401:
        return True
    return "authentication" in type(exc).__name__.lower()


_LIMIT_TOKENS_RE = re.compile(r"\blimit\D{0,3}(\d[\d,]*)", re.IGNORECASE)
_REQUESTED_TOKENS_RE = re.compile(r"\brequested\D{0,3}(\d[\d,]*)", re.IGNORECASE)
_TOO_LARGE_MARKERS = (
    "request too large",
    "reduce your message size",
    "request_too_large",
    # Gemini: "The input token count (N) exceeds the maximum number of tokens allowed (M)."
    "exceeds the maximum number of tokens",
)


def _token_count_in(pattern: "re.Pattern[str]", message: str) -> Optional[int]:
    match = pattern.search(message)
    if not match:
        return None
    value = int(match.group(1).replace(",", ""))
    return value if value > 0 else None


def _is_request_too_large(exc: BaseException) -> bool:
    """True when the provider rejected the request size (HTTP 413)."""

    if _status_code(exc) == 413:
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _TOO_LARGE_MARKERS)


def _tokens_per_minute_limit(exc: BaseException) -> Optional[int]:
    """The TPM allowance a rate-limit or 413 message states, if any.

    Groq reports both as "... on tokens per minute (TPM): Limit 8000, ...".
    """

    message = str(exc)
    lowered = message.lower()
    if "tokens per minute" not in lowered and "(tpm)" not in lowered:
        return None
    return _token_count_in(_LIMIT_TOKENS_RE, message)


_RETRY_AFTER_SECONDS_RE = re.compile(
    r"try again in\s+([0-9]+(?:\.[0-9]+)?)\s*(ms|s)\b", re.IGNORECASE
)
_RETRY_AFTER_HEADER_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")


def _retry_after_seconds(exc: BaseException) -> Optional[float]:
    """Best-effort rate-limit hint from a provider error, in seconds.

    Providers expose the hint either as a ``retry-after`` header (seconds) or
    inside the message, e.g. Groq's "Please try again in 18.39s".
    """

    headers = _get_attr_or_key(getattr(exc, "response", None), "headers")
    raw = _get_attr_or_key(headers, "retry-after")
    if raw is None:
        raw = _get_attr_or_key(headers, "Retry-After")
    if isinstance(raw, str) and _RETRY_AFTER_HEADER_RE.match(raw.strip()):
        return max(0.0, float(raw.strip()))

    message = str(exc)
    match = _RETRY_AFTER_SECONDS_RE.search(message)
    if not match:
        return None
    value = float(match.group(1))
    if match.group(2).lower() == "ms":
        value /= 1000.0
    return max(0.0, value)


def _retry_delay(exc: BaseException, attempt: int) -> float:
    """Backoff for one retry: provider hint when present, else exponential."""

    base = 0.25 * (2 ** attempt)
    hint = _retry_after_seconds(exc)
    if hint is None:
        return min(8.0, base)
    # A hint shorter than our own backoff is not worth trusting.
    return min(_MAX_RETRY_DELAY_S, max(base, hint))


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------

class ModelGateway:
    """One OpenAI-compatible client with retries and token accounting.

    Parameters
    ----------
    config : ModelConfig
        Resolved provider/model settings.
    client : optional
        Pre-built client, used by tests. When omitted, an ``openai.OpenAI``
        client is created lazily on the first call.
    sleep : callable, optional
        Backoff function; defaults to :func:`time.sleep`. Tests pass a no-op.
    clock : callable, optional
        Monotonic clock; defaults to :func:`time.monotonic`.
    fallbacks : sequence of ModelGateway, optional
        Gateways tried in order when this one fails a call (after its own
        retries). Streams fail over only before the first answer text.
    """

    def __init__(
        self,
        config: ModelConfig,
        *,
        client: Any = None,
        sleep: Any = None,
        clock: Any = None,
        fallbacks: Sequence["ModelGateway"] = (),
    ) -> None:
        self.config = config
        self.fallbacks: Tuple["ModelGateway", ...] = tuple(fallbacks)
        self._client = client
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._closed = False
        self._stats = _Stats()
        self._by_model: Dict[str, _Stats] = {}
        # Set after an authentication failure: retrying an invalid key on every
        # claim/tag/synthesis call would make ingestion crawl and spam the log.
        self._unavailable_reason: Optional[str] = None
        # TPM allowance reported by the provider's own rate-limit errors, and
        # the rolling one-minute ledger of [timestamp, tokens] reservations.
        self._learned_tpm: Optional[int] = None
        self._window: List[List[float]] = []

    # -- provider ---------------------------------------------------------

    def _get_client(self) -> Any:
        if self._closed:
            raise ModelGatewayError("model gateway is closed")
        if self._client is not None:
            return self._client

        with self._lock:
            if self._client is not None:
                return self._client
            if self._closed:
                raise ModelGatewayError("model gateway is closed")
            preset = PROVIDER_PRESETS.get(self.config.provider)
            if preset is not None and preset.native:
                from researchos.gateway.gemini_native import GeminiNativeClient

                self._client = GeminiNativeClient(
                    api_key=self.config.api_key,
                    timeout_s=self.config.timeout_s,
                    base_url=self.config.base_url,
                )
                return self._client
            try:
                from openai import OpenAI
            except ImportError as exc:  # pragma: no cover - depends on extras
                raise ModelConfigError(
                    "The 'openai' package is required for model calls. "
                    "Install it with `pip install -e \".[llm]\"`."
                ) from exc
            self._client = OpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
                timeout=self.config.timeout_s,
                max_retries=0,
            )
            return self._client

    def _stats_for_model(self) -> _Stats:
        return self._by_model.setdefault(self.config.model_id, _Stats())

    def _record_retry(self) -> None:
        with self._lock:
            self._stats.retries += 1
            self._stats_for_model().retries += 1

    def _record_success(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        estimated: bool,
        latency_ms: float,
    ) -> None:
        with self._lock:
            for stats in (self._stats, self._stats_for_model()):
                stats.calls += 1
                stats.prompt_tokens += prompt_tokens
                stats.completion_tokens += completion_tokens
                stats.total_tokens += total_tokens
                stats.latency_ms += latency_ms
                if estimated:
                    stats.estimated_calls += 1

    def _record_failure(self, latency_ms: float) -> None:
        with self._lock:
            for stats in (self._stats, self._stats_for_model()):
                stats.failures += 1
                stats.latency_ms += latency_ms

    # -- token-rate limits ------------------------------------------------

    @property
    def tokens_per_minute(self) -> Optional[int]:
        """The provider's TPM allowance: configured, or learned from its errors."""

        known = [value for value in (self.config.tokens_per_minute, self._learned_tpm) if value]
        return min(known) if known else None

    @property
    def request_token_limit(self) -> Optional[int]:
        """Largest single request (prompt + completion) the provider will accept.

        A request larger than the per-minute allowance is rejected outright
        (HTTP 413), so the TPM limit also bounds one request.
        """

        return self.tokens_per_minute

    def _learn_limits(self, exc: BaseException) -> None:
        limit = _tokens_per_minute_limit(exc)
        if not limit:
            return
        with self._lock:
            if self._learned_tpm is None or limit < self._learned_tpm:
                self._learned_tpm = limit
                logger.info(
                    "Model %s/%s allows %d tokens per minute; pacing and sizing to it",
                    self.config.provider,
                    self.config.model_id,
                    limit,
                )

    def _completion_limit(self, prompt_tokens: int, requested: int) -> int:
        """Shrink the completion reserve so prompt + completion fit one request."""

        limit = self.request_token_limit
        if not limit:
            return requested
        room = int(limit * (1 - _REQUEST_LIMIT_MARGIN)) - prompt_tokens
        return max(MIN_COMPLETION_TOKENS, min(requested, room))

    def _reserve(self, tokens: int) -> Optional[List[float]]:
        """Wait until ``tokens`` fit the rolling TPM window, then reserve them.

        Waits at most :data:`_MAX_PACING_WAIT_S`; after that the call goes
        ahead and the provider's own rate-limit retry takes over.
        """

        tpm = self.tokens_per_minute
        if not tpm:
            return None
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._window = [e for e in self._window if e[0] > now - _RATE_WINDOW_S]
                used = sum(e[1] for e in self._window)
                if not self._window or used + tokens <= tpm or waited >= _MAX_PACING_WAIT_S:
                    entry = [now, float(tokens)]
                    self._window.append(entry)
                    return entry
                delay = self._window[0][0] + _RATE_WINDOW_S - now
            delay = max(0.05, min(delay, _MAX_PACING_WAIT_S - waited))
            logger.info(
                "Pacing model call to %s/%s for %.1fs (%d of %d tokens/min in use)",
                self.config.provider,
                self.config.model_id,
                delay,
                used,
                tpm,
            )
            self._sleep(delay)
            waited += delay

    def _settle(self, entry: Optional[List[float]], tokens: int) -> None:
        """Replace a reservation with the tokens the call really used."""

        if entry is not None:
            with self._lock:
                entry[1] = float(max(0, tokens))

    def _call_error(self, exc: BaseException, attempts: int, kind: str) -> ModelCallError:
        if _is_request_too_large(exc):
            message = str(exc)
            limit = _token_count_in(_LIMIT_TOKENS_RE, message)
            requested = _token_count_in(_REQUESTED_TOKENS_RE, message)
            detail = (
                f"requested {requested:,} tokens, limit {limit:,}"
                if limit and requested
                else "the provider rejected the request size"
            )
            return ModelRequestTooLargeError(
                f"model request too large for {self.config.provider}/"
                f"{self.config.model_id} ({detail})",
                attempts=attempts,
                last_error=exc,
                limit_tokens=limit,
                requested_tokens=requested,
            )
        return ModelCallError(
            f"model {kind} failed after {attempts} attempt(s): {exc}",
            attempts=attempts,
            last_error=exc,
        )

    # -- fallbacks ----------------------------------------------------------

    def _with_fallbacks(self, error: ModelCallError, call: Callable[["ModelGateway"], Any]) -> Any:
        """Retry a failed call on each fallback gateway; re-raise ``error`` if all fail."""

        for gateway in self.fallbacks:
            logger.warning(
                "Model %s/%s failed (%s); falling back to %s/%s",
                self.config.provider,
                self.config.model_id,
                error,
                gateway.config.provider,
                gateway.config.model_id,
            )
            try:
                return call(gateway)
            except ModelCallError as exc:
                logger.warning(
                    "Fallback model %s/%s failed: %s",
                    gateway.config.provider,
                    gateway.config.model_id,
                    exc,
                )
        raise error

    # -- completion -------------------------------------------------------

    def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Return the model's text completion for *prompt*.

        Retries transient provider failures up to ``config.max_retries``
        times, then tries each fallback gateway. Exhausted or non-retryable
        failures raise :class:`ModelCallError` (or
        :class:`ModelRequestTooLargeError` when the request was too large).
        """

        try:
            return self._complete_once(
                prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
                response_format=response_format,
            )
        except ModelCallError as exc:
            return self._with_fallbacks(
                exc,
                lambda gateway: gateway.complete(
                    prompt,
                    system=system,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    response_format=response_format,
                ),
            )

    def _complete_once(
        self,
        prompt: str,
        *,
        system: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> str:
        """One provider's completion, with retries but without fallbacks."""

        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if self._unavailable_reason:
            raise ModelCallError(
                "model gateway disabled after an authentication failure: "
                f"{self._unavailable_reason}"
            )
        client = self._get_client()

        token_limit = self.config.max_tokens if max_tokens is None else max_tokens
        if token_limit <= 0:
            raise ValueError("max_tokens must be > 0")
        temp = self.config.temperature if temperature is None else temperature
        if not 0.0 <= temp <= 2.0:
            raise ValueError("temperature must be between 0 and 2")

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        estimated_prompt = estimate_tokens("\n".join(m["content"] for m in messages))
        token_limit = self._completion_limit(estimated_prompt, token_limit)

        kwargs: Dict[str, Any] = {
            "model": self.config.model_id,
            "messages": messages,
            "temperature": temp,
            "max_tokens": token_limit,
        }
        if self.config.reasoning_effort:
            kwargs["reasoning_effort"] = self.config.reasoning_effort
        if response_format is not None:
            kwargs["response_format"] = response_format

        reservation = self._reserve(estimated_prompt + token_limit)
        started = self._clock()
        attempts = 0
        last_error: Optional[BaseException] = None

        for attempt in range(self.config.max_retries + 1):
            attempts = attempt + 1
            try:
                response = client.chat.completions.create(**kwargs)
                content = _response_content(response)
            except Exception as exc:
                last_error = exc
                self._learn_limits(exc)
                if attempt >= self.config.max_retries or not _is_retryable(exc):
                    latency_ms = (self._clock() - started) * 1000.0
                    self._record_failure(latency_ms)
                    self._settle(reservation, 0)
                    if _is_auth_error(exc):
                        self._unavailable_reason = (
                            str(exc).strip() or type(exc).__name__
                        )
                    raise self._call_error(exc, attempts, "call") from exc

                self._record_retry()
                delay = _retry_delay(exc, attempt)
                logger.warning(
                    "Model call to %s/%s failed (attempt %d/%d): %s; retrying in %.2fs",
                    self.config.provider,
                    self.config.model_id,
                    attempts,
                    self.config.max_retries + 1,
                    exc,
                    delay,
                )
                self._sleep(delay)
                continue

            # Success -----------------------------------------------------
            usage = _response_usage(response)
            if usage is None:
                prompt_tokens = estimate_tokens(
                    "\n".join(message["content"] for message in messages)
                )
                completion_tokens = estimate_tokens(content)
                total_tokens = prompt_tokens + completion_tokens
                estimated = True
            else:
                raw_prompt, raw_completion, raw_total = usage
                estimated = raw_prompt is None or raw_completion is None
                prompt_tokens = (
                    int(raw_prompt)
                    if raw_prompt is not None
                    else estimate_tokens(
                        "\n".join(message["content"] for message in messages)
                    )
                )
                completion_tokens = (
                    int(raw_completion)
                    if raw_completion is not None
                    else estimate_tokens(content)
                )
                total_tokens = (
                    int(raw_total)
                    if raw_total is not None
                    else prompt_tokens + completion_tokens
                )

            latency_ms = (self._clock() - started) * 1000.0
            self._settle(reservation, total_tokens)
            self._record_success(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                estimated=estimated,
                latency_ms=latency_ms,
            )
            return content

        # The loop always returns or raises; this keeps type checkers happy.
        raise ModelCallError(  # pragma: no cover
            "model call failed without an attempt",
            attempts=attempts,
            last_error=last_error,
        )

    @property
    def context_window(self) -> int:
        """Total tokens (prompt + completion) every model in the chain accepts.

        The prompt is built once and may be sent to a fallback, so it is sized
        for the smallest window (Ollama, for one, silently truncates instead
        of rejecting an oversized prompt).
        """

        return min(
            gateway.config.resolved_context_window for gateway in (self, *self.fallbacks)
        )

    def stream(
        self,
        prompt: str,
        *,
        system: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Iterator[Tuple[str, str]]:
        """Yield ``(kind, text)`` chunks as the model generates them.

        ``kind`` is ``"content"`` for answer text or ``"reasoning"`` for the
        reasoning summary some providers (for example gpt-oss on Groq) stream
        alongside the answer. Transient failures are retried only before the
        first chunk arrives; a failure mid-stream raises
        :class:`ModelCallError` so the caller can keep or discard the partial
        text explicitly. A failure before any answer text arrives falls over to
        the next fallback gateway.
        """

        answered = False
        try:
            for kind, text in self._stream_once(
                prompt, system=system, max_tokens=max_tokens, temperature=temperature
            ):
                answered = answered or kind == "content"
                yield kind, text
            return
        except ModelCallError as exc:
            if answered or not self.fallbacks:
                raise
            error = exc
        for gateway in self.fallbacks:
            logger.warning(
                "Model stream from %s/%s failed (%s); falling back to %s/%s",
                self.config.provider,
                self.config.model_id,
                error,
                gateway.config.provider,
                gateway.config.model_id,
            )
            answered = False
            try:
                for kind, text in gateway.stream(
                    prompt, system=system, max_tokens=max_tokens, temperature=temperature
                ):
                    answered = answered or kind == "content"
                    yield kind, text
                return
            except ModelCallError as exc:
                if answered:
                    raise
                logger.warning(
                    "Fallback stream from %s/%s failed: %s",
                    gateway.config.provider,
                    gateway.config.model_id,
                    exc,
                )
        raise error

    def _stream_once(
        self,
        prompt: str,
        *,
        system: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Iterator[Tuple[str, str]]:
        """One provider's stream, with pre-stream retries but without fallbacks."""

        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if self._unavailable_reason:
            raise ModelCallError(
                "model gateway disabled after an authentication failure: "
                f"{self._unavailable_reason}"
            )
        client = self._get_client()
        token_limit = self.config.max_tokens if max_tokens is None else max_tokens
        if token_limit <= 0:
            raise ValueError("max_tokens must be > 0")
        temp = self.config.temperature if temperature is None else temperature

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        estimated_prompt = estimate_tokens("\n".join(m["content"] for m in messages))
        token_limit = self._completion_limit(estimated_prompt, token_limit)
        kwargs: Dict[str, Any] = {
            "model": self.config.model_id,
            "messages": messages,
            "temperature": temp,
            "max_tokens": token_limit,
            "stream": True,
        }
        if self.config.reasoning_effort:
            kwargs["reasoning_effort"] = self.config.reasoning_effort

        reservation = self._reserve(estimated_prompt + token_limit)
        started = self._clock()
        response: Any = None
        for attempt in range(self.config.max_retries + 1):
            try:
                response = client.chat.completions.create(**kwargs)
                break
            except Exception as exc:
                self._learn_limits(exc)
                if attempt >= self.config.max_retries or not _is_retryable(exc):
                    self._record_failure((self._clock() - started) * 1000.0)
                    self._settle(reservation, 0)
                    if _is_auth_error(exc):
                        self._unavailable_reason = str(exc).strip() or type(exc).__name__
                    raise self._call_error(exc, attempt + 1, "stream") from exc
                self._record_retry()
                self._sleep(_retry_delay(exc, attempt))

        content_parts: list = []
        usage: Optional[Tuple[Optional[int], Optional[int], Optional[int]]] = None
        try:
            for chunk in response:
                usage = _response_usage(chunk) or usage
                choices = _get_attr_or_key(chunk, "choices") or []
                if not choices:
                    continue
                delta = _get_attr_or_key(choices[0], "delta")
                reasoning = _get_attr_or_key(delta, "reasoning") or _get_attr_or_key(
                    delta, "reasoning_content"
                )
                if isinstance(reasoning, str) and reasoning:
                    yield "reasoning", reasoning
                text = _get_attr_or_key(delta, "content")
                if isinstance(text, str) and text:
                    content_parts.append(text)
                    yield "content", text
        except Exception as exc:
            self._learn_limits(exc)
            self._record_failure((self._clock() - started) * 1000.0)
            raise ModelCallError(
                f"model stream interrupted: {exc}", attempts=1, last_error=exc
            ) from exc

        content = "".join(content_parts)
        if not content.strip():
            self._record_failure((self._clock() - started) * 1000.0)
            raise ModelCallError("provider streamed an empty completion", attempts=1)

        prompt_text = "\n".join(message["content"] for message in messages)
        raw_prompt, raw_completion, raw_total = usage or (None, None, None)
        prompt_tokens = int(raw_prompt) if raw_prompt is not None else estimate_tokens(prompt_text)
        completion_tokens = (
            int(raw_completion) if raw_completion is not None else estimate_tokens(content)
        )
        total_tokens = int(raw_total) if raw_total is not None else prompt_tokens + completion_tokens
        self._settle(reservation, total_tokens)
        self._record_success(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated=raw_prompt is None or raw_completion is None,
            latency_ms=(self._clock() - started) * 1000.0,
        )

    def __call__(self, prompt: str, system: str = "") -> str:
        """Make the gateway usable anywhere an ``LLMCallable`` is expected."""

        return self.complete(prompt, system=system)

    def complete_json(
        self,
        prompt: str,
        *,
        system: str = "",
        schema: Optional[Dict[str, Any]] = None,
        max_tokens: Optional[int] = None,
    ) -> Any:
        """Return parsed JSON, repairing one malformed response.

        Uses provider-side JSON mode when the preset supports it, then falls
        back to parsing plus a single repair call. Schema validation is left
        to the caller; ``schema`` is only used for provider-side enforcement.
        A provider failure falls over to the next fallback gateway, which
        applies its own JSON-mode capabilities.
        """

        try:
            return self._complete_json_once(
                prompt, system=system, schema=schema, max_tokens=max_tokens
            )
        except ModelCallError as exc:
            return self._with_fallbacks(
                exc,
                lambda gateway: gateway.complete_json(
                    prompt, system=system, schema=schema, max_tokens=max_tokens
                ),
            )

    def _complete_json_once(
        self,
        prompt: str,
        *,
        system: str = "",
        schema: Optional[Dict[str, Any]] = None,
        max_tokens: Optional[int] = None,
    ) -> Any:
        response_format: Optional[Dict[str, Any]] = None
        if schema is not None and self.config.json_schema:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "schema": schema,
                    "strict": True,
                },
            }
        elif self.config.json_object:
            response_format = {"type": "json_object"}

        raw = self._complete_once(
            prompt,
            system=system,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        try:
            return _parse_json(raw)
        except json.JSONDecodeError:
            repair_prompt = (
                "The following text was supposed to be JSON but is not valid. "
                "Return only the corrected JSON value.\n\n" + raw
            )
            repaired = self._complete_once(
                repair_prompt,
                system=_JSON_REPAIR_SYSTEM,
                max_tokens=max_tokens,
                response_format=response_format,
            )
            try:
                return _parse_json(repaired)
            except json.JSONDecodeError as exc:
                raise ModelResponseError(
                    "model did not return valid JSON after one repair"
                ) from exc

    # -- observability ----------------------------------------------------

    def usage(self) -> Dict[str, Any]:
        """Return cumulative usage (tokens, latency, failures), fallbacks included."""

        totals = _Stats()
        for gateway in (self, *self.fallbacks):
            with gateway._lock:
                _accumulate(totals, gateway._stats)
        return totals.as_dict()

    def usage_by_model(self) -> Dict[str, Dict[str, Any]]:
        """Return cumulative usage keyed by model id, fallbacks included."""

        merged: Dict[str, _Stats] = {}
        for gateway in (self, *self.fallbacks):
            with gateway._lock:
                for model, stats in gateway._by_model.items():
                    _accumulate(merged.setdefault(model, _Stats()), stats)
        return {model: stats.as_dict() for model, stats in merged.items()}

    def reset_usage(self) -> None:
        """Clear all counters (useful between benchmark runs)."""

        with self._lock:
            self._stats = _Stats()
            self._by_model.clear()
        for gateway in self.fallbacks:
            gateway.reset_usage()

    def close(self) -> None:
        """Close the underlying clients, if any."""

        for gateway in self.fallbacks:
            gateway.close()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            client = self._client
            self._client = None

        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # pragma: no cover - defensive
                logger.warning("Failed to close model client", exc_info=True)


def create_model_gateway(
    env: Optional[Mapping[str, str]] = None,
) -> Optional[ModelGateway]:
    """Build a gateway when ``RESEARCHOS_MODEL_ENABLED`` is truthy.

    Returns ``None`` when the flag is off, which is the default. When the flag
    is on but the configuration is invalid, :class:`ModelConfigError` is raised
    so the operator sees the misconfiguration instead of a silent fallback.
    """

    if not model_enabled(env):
        return None
    fallbacks = tuple(ModelGateway(cfg) for cfg in load_fallback_configs(env))
    return ModelGateway(load_model_config(env), fallbacks=fallbacks)
