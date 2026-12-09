"""Shared test isolation.

The model gateway resolves its configuration from the environment and the
project ``.env``. A developer's local provider settings must not change what
the suite exercises, so every test starts with model configuration cleared and
the project ``.env`` ignored.

Tests that need a gateway inject ``ModelGateway(..., client=FakeClient())`` or
pass ``create_app(model_gateway=...)``; they never call a live provider.
"""

from __future__ import annotations

import pytest

MODEL_ENV_VARS = (
    "RESEARCHOS_MODEL_ENABLED",
    "RESEARCHOS_MODEL_PROVIDER",
    "RESEARCHOS_MODEL_ID",
    "RESEARCHOS_MODEL_BASE_URL",
    "RESEARCHOS_MODEL_API_KEY",
    "RESEARCHOS_MODEL_TIMEOUT_S",
    "RESEARCHOS_MAX_RETRIES",
    "RESEARCHOS_MODEL_REASONING_EFFORT",
    "RESEARCHOS_MODEL_MAX_TOKENS",
    "RESEARCHOS_MODEL_FALLBACKS",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "NVIDIA_API_KEY",
    "OPENROUTER_API_KEY",
    "HF_TOKEN",
)

DATABASE_ENV_VARS = (
    "RESEARCHOS_GRAPH_BACKEND",
    "RESEARCHOS_MEMORY_ENABLED",
    "DB_HOST",
    "DB_PORT",
    "DB_NAME",
    "DB_USER",
    "DB_PASSWORD",
)


@pytest.fixture(autouse=True)
def isolate_model_environment(monkeypatch, tmp_path):
    """Clear model env vars and ignore the project .env for every test."""
    # ``researchos.api.server`` calls ``load_dotenv`` at import time. Import it
    # here first so that side effect happens *before* the cleanup below, even
    # when a test imports the server lazily from inside a fixture.
    import researchos.api.server  # noqa: F401

    for name in MODEL_ENV_VARS + DATABASE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    # ``create_app()`` without an injected workspace persists to
    # RESEARCHOS_DATA_DIR (default ``.researchos_data`` in the working
    # directory); keep test writes out of the developer's real workspace.
    monkeypatch.setenv("RESEARCHOS_DATA_DIR", str(tmp_path / "researchos_data"))
    # Deterministic, model-free claim embeddings unless a test opts into BGE.
    monkeypatch.setenv("RESEARCHOS_CLAIM_EMBEDDER", "hash")
    monkeypatch.setenv("RESEARCHOS_CLAIM_VERIFIER", "rules")
    monkeypatch.setenv("RESEARCHOS_CLAIM_VECTOR_STORE", "memory")
    monkeypatch.delenv("RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD", raising=False)
    monkeypatch.delenv("RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD", raising=False)
    from researchos.claim_similarity import set_claim_similarity
    from researchos.source_text import set_source_texts

    set_claim_similarity(None)
    set_source_texts(None)

    # Keep the suite hermetic: no live arXiv/Semantic Scholar/OpenAlex calls and
    # no ``uvx`` subprocess spawn. Tests that exercise those paths inject a fake
    # client or a fake provider function.
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")

    try:
        import dotenv
    except ImportError:  # pragma: no cover - dotenv is a core dependency
        return

    # ``researchos.gateway.model`` imports dotenv_values lazily at call time,
    # so patching the module attribute is enough to keep a local .env out of
    # the suite.
    monkeypatch.setattr(dotenv, "dotenv_values", lambda *args, **kwargs: {})
