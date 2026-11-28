"""Deterministic, versioned evaluation set for context selectors.

The benchmark isolates *selection* from *retrieval*: every case is replayed
against a store that over-retrieves all of the case's memories, so greedy
packing and Laya see exactly the same candidates.  Each memory carries a
human-assigned role (must include, must exclude, neutral), which is what the
metrics in :mod:`researchos.eval.selector_metrics` score.

The suite is generated from six realistic domains and six scenario shapes:

``task_relevance``
    A relevant core plus irrelevant memories that share query vocabulary.
``stale``
    The core plus an old memory that is still lexically attractive.
``superseded``
    The core plus a memory whose facts were replaced.
``continuity``
    The core plus a memory that only matters because the previous turn
    referenced it.
``boundary_budget``
    A tight budget, a relevant core, a long budget hog and a stale memory.
``mixed``
    All of the above at once.

The output is deterministic: IDs, timestamps, ordering and labels do not
depend on the wall clock or on Python's hash seed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Tuple

from ctxflow.memory.store import MemoryTier, MemoryType, ValidityState

SUITE_NAME = "selector-benchmark"
SUITE_VERSION = "1.0.0"
BASE_TIMESTAMP_ISO = "2026-11-01T00:00:00+00:00"


@dataclass(frozen=True)
class LabeledMemory:
    """One candidate memory plus the role it plays in the case."""

    id: str
    text: str
    memory_type: MemoryType = MemoryType.CONVERSATION
    tier: MemoryTier = MemoryTier.EPISODIC
    validity: ValidityState = ValidityState.VALID
    importance: float = 0.0
    access_count: int = 0
    created_days_ago: float = 0.0
    session_id: str = "session-1"
    source: str = ""
    entities: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SelectorCase:
    """One query, its candidate memories and its relevance labels."""

    id: str
    category: str
    domain: str
    project_id: str
    query: str
    task_description: str
    required_skills: Tuple[str, ...]
    previous_context_ids: Tuple[str, ...]
    token_budget: int
    memories: Tuple[LabeledMemory, ...]
    must_include: Tuple[str, ...]
    must_exclude: Tuple[str, ...]
    answer_keys: Tuple[str, ...] = ()
    notes: str = ""

    def memory_by_id(self, memory_id: str) -> LabeledMemory:
        for memory in self.memories:
            if memory.id == memory_id:
                return memory
        raise KeyError(memory_id)


@dataclass(frozen=True)
class SelectorBenchmarkSuite:
    """A versioned collection of selector cases."""

    name: str
    version: str
    cases: Tuple[SelectorCase, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "case_count": len(self.cases),
            "cases": [
                {
                    "id": case.id,
                    "category": case.category,
                    "domain": case.domain,
                    "query": case.query,
                    "task_description": case.task_description,
                    "required_skills": list(case.required_skills),
                    "previous_context_ids": list(case.previous_context_ids),
                    "token_budget": case.token_budget,
                    "must_include": list(case.must_include),
                    "must_exclude": list(case.must_exclude),
                    "answer_keys": list(case.answer_keys),
                    "memories": [
                        {
                            "id": memory.id,
                            "text": memory.text,
                            "memory_type": memory.memory_type.value,
                            "tier": memory.tier.value,
                            "validity": memory.validity.value,
                            "importance": memory.importance,
                            "access_count": memory.access_count,
                            "created_days_ago": memory.created_days_ago,
                            "session_id": memory.session_id,
                            "source": memory.source,
                        }
                        for memory in case.memories
                    ],
                }
                for case in self.cases
            ],
        }


# ---------------------------------------------------------------------------
# Domain content
# ---------------------------------------------------------------------------

_DOMAINS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "research",
        "project_id": "research",
        "query": (
            "Search arXiv for recent papers on transformer architectures "
            "and self-attention"
        ),
        "task": "tool_call: arxiv_search",
        "skills": ("arxiv_search", "web_search"),
        "core": (
            "Transformer architectures replace recurrence with multi-head "
            "self-attention over token sequences.",
            "The arXiv API endpoint /api/search?q= returns papers ranked by "
            "relevance for a query.",
        ),
        "stale": (
            "A 2015 arXiv query for recurrent neural network language models "
            "still returns useful results."
        ),
        "superseded": (
            "The old arXiv search endpoint /api/v1/search is the current way "
            "to list papers."
        ),
        "irrelevant": (
            "The billing dashboard shows the customer paid $500 for an annual "
            "research plan.",
            "The office printer on the third floor needs a new toner cartridge.",
            "The team lunch menu includes vegetarian options for the workshop.",
        ),
        "continuity": (
            "The previous turn compared the Vaswani 2017 Transformer paper with "
            "efficient attention variants."
        ),
        "neutral": (
            "The project uses a shared Zotero library for citation management.",
            "Weekly literature review meetings happen on Fridays at 10:00.",
            "The lab has an institutional subscription to several publisher databases.",
        ),
        "budget_hog": (
            "A long historical note about the arXiv search service: the old "
            "interface accepted a search_query parameter and returned an Atom "
            "feed with titles, abstracts, authors, and links. It describes the "
            "retired XML format, pagination and namespace handling in detail, "
            "but not the current endpoint or the transformer literature."
        ),
        "answer_keys": ("multi-head self-attention", "/api/search?q="),
    },
    {
        "key": "software",
        "project_id": "software",
        "query": (
            "How do I add a database migration for the FastAPI service using "
            "the Postgres migration runner?"
        ),
        "task": "tool_call: run_migration",
        "skills": ("postgres", "migration", "fastapi"),
        "core": (
            "The migration runner applies SQL files in migrations/ in lexical "
            "order inside one transaction.",
            "Run `python -m ctxflow.migrate up` with DATABASE_URL set to the "
            "staging Postgres instance.",
        ),
        "stale": (
            "The service used Alembic autogenerate for migrations before the "
            "Postgres runner replaced it."
        ),
        "superseded": (
            "Migrations were applied manually with psql before the migration "
            "runner existed."
        ),
        "irrelevant": (
            "The marketing site uses a static HTML generator and has no database.",
            "The design team prefers the color blue for the dashboard header.",
            "The mobile app stores session tokens in the device keychain.",
        ),
        "continuity": (
            "The previous step added a nullable column to the projects table and "
            "needs its migration applied."
        ),
        "neutral": (
            "CI runs the unit test suite on every pull request.",
            "The repository uses pre-commit hooks for formatting.",
            "Staging credentials are stored in the team password manager.",
        ),
        "budget_hog": (
            "A historical description of the original migration process: "
            "engineers connected with psql, copied SQL by hand, checked the "
            "schema diff in a separate terminal, and sometimes applied changes "
            "in the wrong order. The note lists every manual step, the old "
            "shell aliases and the rollback commands, but predates the migration "
            "runner and never mentions `python -m ctxflow.migrate up`."
        ),
        "answer_keys": ("migrations/", "python -m ctxflow.migrate up"),
    },
    {
        "key": "billing",
        "project_id": "billing",
        "query": (
            "What is the refund policy for a customer who paid for an annual "
            "plan last week?"
        ),
        "task": "tool_call: billing_lookup",
        "skills": ("billing", "refund", "stripe"),
        "core": (
            "Annual plans are refundable in full within 14 days of payment; "
            "after that only unused months are refunded.",
            "Refunds are issued through the Stripe dashboard with the original "
            "payment intent ID.",
        ),
        "stale": (
            "The 2019 refund policy allowed prorated refunds at any time during "
            "the annual term."
        ),
        "superseded": (
            "Refunds used to be issued as account credit instead of returning "
            "the original payment method."
        ),
        "irrelevant": (
            "The research team is testing a new transformer model on arXiv papers.",
            "The office coffee machine is serviced on the first Monday of each month.",
            "The customer's shipping address is in Berlin.",
        ),
        "continuity": (
            "The customer from the previous turn paid $500 for the annual plan "
            "on 2026-11-19."
        ),
        "neutral": (
            "Invoices are generated automatically at the start of each billing cycle.",
            "The finance team reconciles Stripe payouts every Friday.",
            "Tax is calculated from the billing address on file.",
        ),
        "budget_hog": (
            "A detailed history of the billing system: the old invoicing "
            "provider exported CSV files, support reconciled them by hand, and "
            "refunds were tracked in a spreadsheet with customer, plan, amount "
            "and reason columns. The note explains the legacy formulas and the "
            "migration to Stripe, but not the current refund window or the "
            "payment-intent workflow."
        ),
        "answer_keys": ("14 days", "Stripe dashboard"),
    },
    {
        "key": "analytics",
        "project_id": "analytics",
        "query": (
            "How should I compute monthly revenue by region from the CSV using "
            "pandas and DuckDB?"
        ),
        "task": "tool_call: data_analysis",
        "skills": ("pandas", "duckdb", "sql"),
        "core": (
            "Load the CSV with `duckdb.read_csv` and group by `region` and "
            "`date_trunc('month', order_date)`.",
            "Sum the `amount` column and filter out rows where `status` is "
            "'refunded'.",
        ),
        "stale": (
            "The old pandas-only pipeline loaded the CSV with `pd.read_csv` and "
            "used `resample('M')` on the order date."
        ),
        "superseded": (
            "Revenue was previously computed with a spreadsheet pivot table "
            "exported from the CRM."
        ),
        "irrelevant": (
            "The HR team is planning a holiday party in December.",
            "The website's landing page uses a new hero image.",
            "The customer support queue has a backlog of password reset requests.",
        ),
        "continuity": (
            "The previous step cleaned the orders CSV and normalized the region "
            "names to lowercase."
        ),
        "neutral": (
            "The analytics team stores dashboards in the shared BI workspace.",
            "Data exports are retained for 90 days in the staging bucket.",
            "The finance team defines revenue as gross amount minus refunds.",
        ),
        "budget_hog": (
            "A long tutorial about spreadsheet analytics: it describes pivot "
            "tables, VLOOKUP formulas, manual month columns, chart formatting "
            "and common Excel error codes. The tutorial covers a legacy workflow "
            "and never mentions pandas, DuckDB, SQL grouping or the current CSV "
            "schema."
        ),
        "answer_keys": ("duckdb.read_csv", "date_trunc('month'"),
    },
    {
        "key": "security",
        "project_id": "security",
        "query": (
            "How do I rotate the compromised API key and invalidate the old "
            "credential in production?"
        ),
        "task": "tool_call: rotate_api_key",
        "skills": ("security", "secrets", "deployment"),
        "core": (
            "Create a new key in the secrets manager, deploy it to production, "
            "then revoke the old key after the rollout completes.",
            "The audit log records the key ID and rotation timestamp; never "
            "paste the secret into chat.",
        ),
        "stale": (
            "The old rotation runbook used a shared environment file and a "
            "manual restart of every worker."
        ),
        "superseded": (
            "API keys were previously rotated by editing the production `.env` "
            "file directly on each host."
        ),
        "irrelevant": (
            "The research team is benchmarking a context engine on arXiv abstracts.",
            "The cafeteria will be closed for renovation next week.",
            "The marketing team launched a new newsletter template.",
        ),
        "continuity": (
            "The previous turn identified key `sk-live-abc123` as exposed in a "
            "public build log."
        ),
        "neutral": (
            "Production deploys require two approvals in the release tool.",
            "Security incidents are tracked in the incident response channel.",
            "The secrets manager rotates database passwords every 90 days.",
        ),
        "budget_hog": (
            "A lengthy history of credential handling: it describes shared "
            "spreadsheets, emailed passwords, sticky notes and an old shell "
            "script that copied `.env` files between hosts. The note explains "
            "why those practices were retired and lists legacy file paths, but "
            "not the current secrets-manager rotation or revocation step."
        ),
        "answer_keys": ("secrets manager", "revoke the old key"),
    },
    {
        "key": "travel",
        "project_id": "travel",
        "query": (
            "The customer's flight was cancelled; how do I rebook them on the "
            "next available flight without charging a fee?"
        ),
        "task": "tool_call: rebook_flight",
        "skills": ("travel", "booking", "customer_support"),
        "core": (
            "Cancelled flights can be rebooked once at no charge within 24 "
            "hours of the cancellation notice.",
            "Use the rebooking tool with the original booking reference and "
            "select the next available flight.",
        ),
        "stale": (
            "The 2020 waiver allowed free rebooking within 7 days for any "
            "schedule change."
        ),
        "superseded": (
            "Agents used to rebook cancelled flights by creating a new booking "
            "and refunding the old ticket."
        ),
        "irrelevant": (
            "The research team is comparing transformer architectures for a "
            "literature review.",
            "The office parking garage closes at 8 PM on weekdays.",
            "The customer's loyalty account has 4,200 points.",
        ),
        "continuity": (
            "The previous turn confirmed the customer's flight was cancelled due "
            "to weather and the booking reference is ABC123."
        ),
        "neutral": (
            "Seat selection is free for premium customers.",
            "Travel insurance claims are handled by a separate team.",
            "The airline sends cancellation notices by email and SMS.",
        ),
        "budget_hog": (
            "A long description of the legacy rebooking workflow: agents "
            "printed the itinerary, called the airline desk, created a new "
            "reservation, manually calculated the fare difference and emailed a "
            "PDF receipt. The note lists old phone extensions and the refund "
            "form, but not the current no-fee rebooking window or the tool."
        ),
        "answer_keys": ("24 hours", "booking reference"),
    },
)


# ---------------------------------------------------------------------------
# Case construction
# ---------------------------------------------------------------------------

def _memory(
    case_id: str,
    role: str,
    text: str,
    *,
    memory_type: MemoryType,
    tier: MemoryTier = MemoryTier.EPISODIC,
    validity: ValidityState = ValidityState.VALID,
    importance: float,
    access_count: int,
    created_days_ago: float,
    session_id: str = "session-1",
    source: str,
) -> LabeledMemory:
    return LabeledMemory(
        id=f"{case_id}-{role}",
        text=text,
        memory_type=memory_type,
        tier=tier,
        validity=validity,
        importance=importance,
        access_count=access_count,
        created_days_ago=created_days_ago,
        session_id=session_id,
        source=source,
    )


def _base_memories(case_id: str, domain: Dict[str, Any]) -> Dict[str, LabeledMemory]:
    """Build the role-keyed memory pool shared by every scenario."""

    core = domain["core"]
    neutral = domain["neutral"]
    irrelevant = domain["irrelevant"]
    return {
        "core-1": _memory(
            case_id,
            "core-1",
            core[0],
            memory_type=MemoryType.FACT,
            tier=MemoryTier.SEMANTIC,
            importance=0.9,
            access_count=5,
            created_days_ago=1.0,
            source="document",
        ),
        "core-2": _memory(
            case_id,
            "core-2",
            core[1],
            memory_type=MemoryType.DOCUMENT,
            tier=MemoryTier.SEMANTIC,
            importance=0.8,
            access_count=3,
            created_days_ago=2.0,
            source="document",
        ),
        "stale": _memory(
            case_id,
            "stale",
            domain["stale"],
            memory_type=MemoryType.CONVERSATION,
            validity=ValidityState.STALE,
            importance=0.3,
            access_count=0,
            created_days_ago=120.0,
            source="user_message",
        ),
        "superseded": _memory(
            case_id,
            "superseded",
            domain["superseded"],
            memory_type=MemoryType.FACT,
            validity=ValidityState.SUPERSEDED,
            importance=0.2,
            access_count=0,
            created_days_ago=60.0,
            source="document",
        ),
        "irrelevant-1": _memory(
            case_id,
            "irrelevant-1",
            irrelevant[0],
            memory_type=MemoryType.CONVERSATION,
            importance=0.1,
            access_count=0,
            created_days_ago=3.0,
            session_id="session-2",
            source="user_message",
        ),
        "irrelevant-2": _memory(
            case_id,
            "irrelevant-2",
            irrelevant[1],
            memory_type=MemoryType.CONVERSATION,
            importance=0.1,
            access_count=0,
            created_days_ago=4.0,
            session_id="session-2",
            source="user_message",
        ),
        "irrelevant-3": _memory(
            case_id,
            "irrelevant-3",
            irrelevant[2],
            memory_type=MemoryType.CONVERSATION,
            importance=0.1,
            access_count=0,
            created_days_ago=5.0,
            session_id="session-2",
            source="user_message",
        ),
        "continuity": _memory(
            case_id,
            "continuity",
            domain["continuity"],
            memory_type=MemoryType.CONVERSATION,
            importance=0.6,
            access_count=4,
            created_days_ago=0.5,
            source="user_message",
        ),
        "neutral-1": _memory(
            case_id,
            "neutral-1",
            neutral[0],
            memory_type=MemoryType.OBSERVATION,
            tier=MemoryTier.SEMANTIC,
            importance=0.4,
            access_count=1,
            created_days_ago=30.0,
            source="observation",
        ),
        "neutral-2": _memory(
            case_id,
            "neutral-2",
            neutral[1],
            memory_type=MemoryType.OBSERVATION,
            tier=MemoryTier.SEMANTIC,
            importance=0.4,
            access_count=1,
            created_days_ago=31.0,
            source="observation",
        ),
        "neutral-3": _memory(
            case_id,
            "neutral-3",
            neutral[2],
            memory_type=MemoryType.OBSERVATION,
            tier=MemoryTier.SEMANTIC,
            importance=0.4,
            access_count=1,
            created_days_ago=32.0,
            source="observation",
        ),
        "budget-hog": _memory(
            case_id,
            "budget-hog",
            domain["budget_hog"],
            memory_type=MemoryType.DOCUMENT,
            importance=0.5,
            access_count=2,
            created_days_ago=6.0,
            source="document",
        ),
    }


def _case(
    domain: Dict[str, Any],
    category: str,
    roles: Iterable[str],
    must_include: Iterable[str],
    must_exclude: Iterable[str],
    *,
    token_budget: int,
    previous_context_ids: Iterable[str] = (),
    notes: str = "",
) -> SelectorCase:
    domain_key = domain["key"]
    case_id = f"{domain_key}-{category}"
    pool = _base_memories(case_id, domain)
    memories = tuple(pool[role] for role in roles)

    def _ids(role_names: Iterable[str]) -> Tuple[str, ...]:
        return tuple(f"{case_id}-{role}" for role in role_names)

    return SelectorCase(
        id=case_id,
        category=category,
        domain=domain_key,
        project_id=domain["project_id"],
        query=domain["query"],
        task_description=domain["task"],
        required_skills=tuple(domain["skills"]),
        previous_context_ids=_ids(previous_context_ids),
        token_budget=token_budget,
        memories=memories,
        must_include=_ids(must_include),
        must_exclude=_ids(must_exclude),
        answer_keys=tuple(domain["answer_keys"]),
        notes=notes,
    )


def get_default_selector_benchmark() -> SelectorBenchmarkSuite:
    """Return the checked-in selector benchmark suite (36 cases)."""

    cases: list[SelectorCase] = []
    for domain in _DOMAINS:
        cases.extend(
            (
                _case(
                    domain,
                    "task_relevance",
                    roles=(
                        "core-1",
                        "core-2",
                        "irrelevant-1",
                        "irrelevant-2",
                        "irrelevant-3",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1", "core-2"),
                    must_exclude=("irrelevant-1", "irrelevant-2", "irrelevant-3"),
                    token_budget=300,
                    notes="Relevant core versus query-adjacent distractions.",
                ),
                _case(
                    domain,
                    "stale",
                    roles=(
                        "core-1",
                        "core-2",
                        "stale",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1", "core-2"),
                    must_exclude=("stale",),
                    token_budget=300,
                    notes="A stale but lexically attractive memory is present.",
                ),
                _case(
                    domain,
                    "superseded",
                    roles=(
                        "core-1",
                        "core-2",
                        "superseded",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1", "core-2"),
                    must_exclude=("superseded",),
                    token_budget=300,
                    notes="A superseded memory must never enter context.",
                ),
                _case(
                    domain,
                    "continuity",
                    roles=(
                        "core-1",
                        "core-2",
                        "continuity",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1", "core-2", "continuity"),
                    must_exclude=(),
                    token_budget=300,
                    previous_context_ids=("continuity",),
                    notes="The continuity memory matters because the last turn used it.",
                ),
                _case(
                    domain,
                    "boundary_budget",
                    roles=(
                        "core-1",
                        "core-2",
                        "budget-hog",
                        "stale",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1",),
                    must_exclude=("budget-hog", "stale"),
                    token_budget=60,
                    notes="Tight budget; a long, low-value memory competes with the core.",
                ),
                _case(
                    domain,
                    "mixed",
                    roles=(
                        "core-1",
                        "core-2",
                        "stale",
                        "superseded",
                        "irrelevant-1",
                        "irrelevant-2",
                        "irrelevant-3",
                        "continuity",
                        "neutral-1",
                        "neutral-2",
                        "neutral-3",
                    ),
                    must_include=("core-1", "core-2", "continuity"),
                    must_exclude=(
                        "stale",
                        "superseded",
                        "irrelevant-1",
                        "irrelevant-2",
                        "irrelevant-3",
                    ),
                    token_budget=220,
                    previous_context_ids=("continuity",),
                    notes="Every failure mode in one case.",
                ),
            )
        )
    return SelectorBenchmarkSuite(
        name=SUITE_NAME,
        version=SUITE_VERSION,
        cases=tuple(cases),
    )


__all__ = [
    "BASE_TIMESTAMP_ISO",
    "LabeledMemory",
    "SUITE_NAME",
    "SUITE_VERSION",
    "SelectorBenchmarkSuite",
    "SelectorCase",
    "get_default_selector_benchmark",
]
