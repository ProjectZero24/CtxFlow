"""Budget one chat turn against the model's real context window.

The budget is the provider's context window minus the reply reserve, the
fixed prompt scaffolding and a safety margin. That input budget is split
between conversation, durable memory, evidence and (for deep research)
subagent findings. Shares depend on the turn's route, and any share a section
cannot use flows to the sections that still have demand (water-filling), so a
1M-token model can carry whole papers while a 10k model gets summaries.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Mapping, Optional

from researchos.gateway.model import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_MAX_OUTPUT_TOKENS,
    estimate_tokens,
)

# System prompt, allowed-ID list, section headers and untrusted-content markers.
PROMPT_SCAFFOLD_TOKENS = 1_024
SAFETY_MARGIN = 0.03
# A request over the provider's per-request/TPM limit is rejected outright, so
# it keeps a wider margin for tokenizer drift than the context window does.
REQUEST_LIMIT_MARGIN = 0.10
MIN_INPUT_TOKENS = 256

SECTIONS = ("conversation", "memory", "evidence", "findings")

ROUTE_SHARES: Dict[str, Dict[str, float]] = {
    "conversation": {"conversation": 0.60, "memory": 0.05, "evidence": 0.35, "findings": 0.0},
    "research": {"conversation": 0.15, "memory": 0.20, "evidence": 0.65, "findings": 0.0},
    "deep_research": {"conversation": 0.10, "memory": 0.10, "evidence": 0.60, "findings": 0.20},
}


@lru_cache(maxsize=1)
def _encoder() -> Any:
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")
    except Exception:  # noqa: BLE001 - tokenizer is optional
        return None


def count_tokens(text: str) -> int:
    """Token count with tiktoken when installed, else the 4-chars/token estimate."""

    if not text:
        return 0
    encoder = _encoder()
    if encoder is None:
        return estimate_tokens(text)
    return len(encoder.encode(text, disallowed_special=()))


def _env_int(env: Mapping[str, str], name: str) -> Optional[int]:
    raw = str(env.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def fit_request_limit(limit: int, max_output_tokens: int) -> int:
    """Input tokens that fit one request of ``limit`` tokens (prompt + reply)."""

    margin = int(math.ceil(limit * REQUEST_LIMIT_MARGIN))
    return limit - max_output_tokens - PROMPT_SCAFFOLD_TOKENS - margin


def reduced_budget(current: int, limit: Optional[int], max_output_tokens: int) -> Optional[int]:
    """A smaller input budget after the provider rejected a request as too large.

    Uses the limit the provider stated when it gave one, and always shrinks by
    at least a quarter so a second attempt is meaningfully smaller. ``None``
    means the prompt cannot usefully shrink further.
    """

    target = int(current * 0.75) if limit else current // 2
    if limit:
        target = min(target, fit_request_limit(limit, max_output_tokens))
    return target if target >= MIN_INPUT_TOKENS else None


def output_reserve(llm: Any) -> int:
    """Completion tokens the model is configured to reserve for its reply."""

    config = getattr(llm, "config", None)
    if config is not None and isinstance(getattr(config, "max_tokens", None), int):
        return int(config.max_tokens)
    return DEFAULT_MAX_OUTPUT_TOKENS


@dataclass(frozen=True)
class ContextProfile:
    """Token geometry of the model answering this turn."""

    context_window: int
    max_output_tokens: int
    source: str  # "model" | "env" | "default"
    input_cap: Optional[int] = None
    # Largest single request the provider accepts (its TPM allowance on rate-
    # limited tiers), when known.
    request_limit: Optional[int] = None

    @property
    def usable_input_tokens(self) -> int:
        margin = int(math.ceil(self.context_window * SAFETY_MARGIN))
        usable = self.context_window - self.max_output_tokens - PROMPT_SCAFFOLD_TOKENS - margin
        if self.request_limit:
            usable = min(usable, fit_request_limit(self.request_limit, self.max_output_tokens))
        if self.input_cap:
            usable = min(usable, self.input_cap)
        return max(MIN_INPUT_TOKENS, usable)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "usable_input_tokens": self.usable_input_tokens,
            "input_cap": self.input_cap,
            "request_limit": self.request_limit,
            "source": self.source,
        }


def resolve_profile(llm: Any = None, env: Optional[Mapping[str, str]] = None) -> ContextProfile:
    """Profile for ``llm`` (a ModelGateway or any object with ``context_window``).

    Without a model, ``RESEARCHOS_CONTEXT_WINDOW`` sizes the deterministic
    evidence path. ``RESEARCHOS_CONTEXT_MAX_INPUT_TOKENS`` optionally caps the
    prompt size (cost/latency control) regardless of the window. A model that
    reports a ``request_token_limit`` (a configured or learned TPM allowance)
    caps the prompt so one request fits under it.
    """

    values = os.environ if env is None else env
    cap = _env_int(values, "RESEARCHOS_CONTEXT_MAX_INPUT_TOKENS")
    output = output_reserve(llm)
    request_limit = getattr(llm, "request_token_limit", None) if llm is not None else None
    if not isinstance(request_limit, int) or request_limit <= 0:
        request_limit = None

    window = getattr(llm, "context_window", None) if llm is not None else None
    if isinstance(window, int) and window > output:
        return ContextProfile(window, output, "model", cap, request_limit)
    env_window = _env_int(values, "RESEARCHOS_CONTEXT_WINDOW")
    if env_window and env_window > output:
        return ContextProfile(env_window, output, "env", cap, request_limit)
    return ContextProfile(DEFAULT_CONTEXT_WINDOW, output, "default", cap, request_limit)


def allocate(
    total: int,
    route: str,
    demands: Mapping[str, Optional[int]],
) -> Dict[str, int]:
    """Split ``total`` tokens across sections by route shares, water-filling.

    ``demands`` maps a section to the tokens it could use (``None`` = no
    limit known yet). A section never gets more than its demand; what it
    leaves unused is redistributed to sections still short, in proportion to
    their shares. Sections absent from ``demands`` get nothing.
    """

    shares = ROUTE_SHARES.get(route) or ROUTE_SHARES["research"]
    active = {
        name: shares.get(name, 0.0)
        for name in demands
        if shares.get(name, 0.0) > 0 or demands[name]
    }
    for name, weight in list(active.items()):
        if weight <= 0:
            active[name] = 0.05
    allocation = {name: 0 for name in demands}
    remaining = max(0, int(total))
    open_sections = dict(active)
    while remaining > 0 and open_sections:
        weight_sum = sum(open_sections.values()) or 1.0
        grants = {
            name: int(remaining * weight / weight_sum) for name, weight in open_sections.items()
        }
        if not any(grants.values()):
            grants[next(iter(open_sections))] = remaining
        spent = 0
        for name, grant in grants.items():
            demand = demands.get(name)
            room = grant if demand is None else min(grant, max(0, demand - allocation[name]))
            allocation[name] += room
            spent += room
            if demand is not None and allocation[name] >= demand:
                open_sections.pop(name, None)
        remaining -= spent
        if spent == 0:
            break
    return allocation
