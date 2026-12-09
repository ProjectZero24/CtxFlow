"""Document ingestors, upload routing, Crossref and identity-first dedupe."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchos.api.server import create_app
from researchos.ingest import (
    DocxIngestor,
    IngestError,
    ingest_document,
)
from researchos.persistence import ResearchWorkspace
from researchos.skills import literature_search
from researchos.skills.literature_search import (
    LiteratureSearchSkill,
    PaperResult,
    SearchStatus,
    _parse_crossref_item,
)
from researchos.skills.paper_reader import PaperReaderSkill, PaperSection

FIXTURE = Path(__file__).parent / "fixtures" / "claim_extraction_v1.json"

MARKDOWN = b"""# Sparse Retrieval Notes

## Introduction
We propose a sparse retrieval method for long documents.
See [the repo](https://example.org) for code.

```python
print("not a claim")
```

## Results
The method achieves 91% accuracy on the benchmark.

## References
Smith, J. Attention at scale. 2021
"""

HTML = b"""<html><head><title>Retrieval Study</title><script>var x = "ignored text here";</script></head>
<body><nav>Home | About</nav><h1>Retrieval Study</h1><p>Intro paragraph that is long enough to count.</p>
<h2>Results</h2><p>Latency drops by half at 32k tokens in every run.</p>
<h2>Bibliography</h2><ul><li>Lee, K. Retrieval models. 2020</li></ul></body></html>"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as test_client:
        yield test_client


# -- parsers -----------------------------------------------------------------


def test_markdown_sections_references_and_code_fences():
    result = ingest_document(MARKDOWN, "notes.md")

    assert result.status == "ok" and result.parser == "markdown"
    assert result.title == "Sparse Retrieval Notes"
    assert [s.title for s in result.sections] == ["Introduction", "Results"]
    assert "the repo for code" in result.sections[0].text
    assert "not a claim" not in result.full_text
    assert result.references == ["Smith, J. Attention at scale. 2021"]


def test_html_skips_scripts_and_navigation():
    result = ingest_document(HTML, "study.html")

    assert result.parser == "html" and result.title == "Retrieval Study"
    assert "ignored" not in result.full_text and "Home | About" not in result.full_text
    assert [s.title for s in result.sections] == ["Retrieval Study", "Results"]
    assert result.references == ["Lee, K. Retrieval models. 2020"]


def test_text_and_non_utf8_are_partial_not_silent():
    result = ingest_document("Caf\xe9 results improved by ten percent overall.".encode("latin-1"), "a.txt")
    assert result.status == "partial"
    assert any("UTF-8" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("payload", "name", "code"),
    [(b"", "a.md", "empty"), (b"a,b\n1,2", "data.csv", "tabular"), (b"x", "a.exe", "unsupported")],
)
def test_refusals_have_codes(payload, name, code):
    with pytest.raises(IngestError) as info:
        ingest_document(payload, name)
    assert info.value.code == code


def test_docx_unavailable_is_reported(monkeypatch):
    monkeypatch.setattr(DocxIngestor, "available", lambda self: False)
    with pytest.raises(IngestError) as info:
        ingest_document(b"PK\x03\x04", "paper.docx")
    assert info.value.code == "unavailable" and info.value.parser == "python-docx"


def test_parser_crash_is_structured_error():
    result = ingest_document(b"%PDF-1.4 broken", "broken.pdf")
    assert result.status == "error" and result.warnings


# -- extraction quality ----------------------------------------------------


def _fixture_pdf(spec) -> bytes:
    fitz = pytest.importorskip("fitz")
    document = fitz.open()
    for index, blocks in enumerate(spec["pages"]):
        page = document.new_page()
        y = 60
        if index == 0:
            page.insert_text((50, y), spec["title"], fontsize=18)
            y += 36
        for block in blocks:
            if "heading" in block:
                page.insert_text((50, y), block["heading"], fontsize=14)
                y += 26
            else:
                page.insert_text((50, y), block["text"], fontsize=10)
                y += 18
    payload = document.tobytes()
    document.close()
    return payload


def test_pdf_claim_extraction_meets_fixture_thresholds():
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    result = ingest_document(_fixture_pdf(spec), "fixture.pdf")
    assert result.status == "ok", result.warnings
    assert result.page_count == 2
    assert len(result.references) == spec["expected_references"]

    claims = PaperReaderSkill().extract_claims_from_sections(
        [PaperSection(title=s.title, text=s.text, page_numbers=[s.page] if s.page else []) for s in result.sections]
    )
    found, pages_ok, sections_ok = 0, 0, 0
    for expected in spec["expected_claims"]:
        match = next(
            (c for c in claims if expected["contains"] in " ".join(c.text.split())), None
        )
        if match is None:
            continue
        found += 1
        pages_ok += match.page_number == expected["page"]
        sections_ok += match.source_section == expected["section"]
    thresholds = spec["thresholds"]
    assert found / len(spec["expected_claims"]) >= thresholds["recall"]
    assert pages_ok / max(found, 1) >= thresholds["page_accuracy"]
    assert sections_ok / max(found, 1) >= thresholds["section_accuracy"]
    assert len(claims) - found <= thresholds["max_spurious"]


# -- upload route ------------------------------------------------------------


def test_upload_markdown_records_provenance_and_is_idempotent(client, tmp_path):
    files = {"file": ("notes.md", MARKDOWN, "text/markdown")}
    first = client.post("/api/papers/upload", data={"project_id": "docs"}, files=files)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["parser"] == "markdown" and body["status"] == "ok"
    assert len(body["claim_node_ids"]) >= 2

    claim = client.get(f"/api/claims/{body['claim_node_ids'][0]}", params={"project_id": "docs"}).json()
    assert claim["extraction_method"] == "heuristic_sentences"
    assert claim["extractor_version"] == "markdown@1"
    assert claim["section"] == "Introduction"
    assert claim["source_content_hash"] == body["content_hash"]

    again = client.post("/api/papers/upload", data={"project_id": "docs"}, files=files).json()
    assert again["status"] == "duplicate" and again["duplicate_of"] == body["paper_node_id"]
    upload_dir = tmp_path / "projects" / "docs" / "uploads" / body["content_hash"]
    assert (upload_dir / "original.md").read_bytes() == MARKDOWN
    nodes = client.get("/api/graph/data", params={"project_id": "docs"}).json()["nodes"]
    assert sum(1 for n in nodes if n["node_type"] == "paper") == 1


def test_upload_refusals_map_to_status_codes(client, monkeypatch):
    def post(name, payload):
        return client.post("/api/papers/upload", data={"project_id": "docs"}, files={"file": (name, payload)})

    assert post("data.csv", b"a,b\n1,2").status_code == 415
    assert "/api/datasets/upload" in post("data.csv", b"a,b\n1,2").json()["detail"]
    assert post("empty.md", b"").status_code == 400
    monkeypatch.setattr(DocxIngestor, "available", lambda self: False)
    unavailable = post("paper.docx", b"PK\x03\x04")
    assert unavailable.status_code == 422
    assert unavailable.json()["detail"]["status"] == "unavailable"
    assert client.post(
        "/api/papers/upload", data={"project_id": "../x"}, files={"file": ("a.md", MARKDOWN)}
    ).status_code == 400


def test_ingestor_capabilities_endpoint(client):
    names = {item["parser"]: item for item in client.get("/api/papers/ingestors").json()["ingestors"]}
    assert {"pymupdf", "markdown", "html", "text", "python-docx"} <= set(names)
    assert names["markdown"]["available"] is True


# -- identity dedupe ---------------------------------------------------------


def test_dedupe_merges_by_doi_then_arxiv_and_fills_fields():
    merged = LiteratureSearchSkill._dedupe(
        [
            PaperResult(title="Attention Is All You Need", arxiv_id="1706.03762v5", source="arxiv"),
            PaperResult(title="Attention is all you need.", doi="10.48550/arXiv.1706.03762", year=2017,
                        abstract="Transformers.", source="openalex"),
            PaperResult(title="A Different Title", doi="10.1000/X", source="semantic_scholar"),
            PaperResult(title="Same DOI other title", doi="https://doi.org/10.1000/x", year=2020, source="crossref"),
        ]
    )
    assert len(merged) == 2
    assert merged[0].year == 2017 and merged[0].abstract == "Transformers."
    assert merged[0].metadata["providers"] == ["arxiv", "openalex"]
    assert merged[1].metadata["providers"] == ["semantic_scholar", "crossref"]
    assert merged[1].year == 2020


def test_title_match_does_not_merge_conflicting_identifiers_or_years():
    merged = LiteratureSearchSkill._dedupe(
        [
            PaperResult(title="Survey of Retrieval", doi="10.1/a", year=2019, source="crossref"),
            PaperResult(title="Survey of Retrieval", doi="10.1/b", year=2019, source="openalex"),
            PaperResult(title="Survey of Retrieval", year=2019, source="arxiv"),
            PaperResult(title="Survey of retrieval", year=2023, arxiv_id="2301.00001", source="arxiv"),
        ]
    )
    assert len(merged) == 3
    assert merged[0].metadata["providers"] == ["crossref", "arxiv"]


def test_crossref_provider_and_all(monkeypatch, tmp_path):
    item = {
        "title": ["Retrieval <i>at</i> Scale"], "DOI": "10.1000/ABC",
        "author": [{"given": "Ada", "family": "Lovelace"}],
        "issued": {"date-parts": [[2021, 5]]}, "abstract": "<jats:p>Short abstract.</jats:p>",
        "container-title": ["Journal of Tests"], "URL": "https://doi.org/10.1000/abc",
    }
    parsed = _parse_crossref_item(item)
    assert parsed.doi == "10.1000/abc" and parsed.year == 2021
    assert parsed.authors == ["Ada Lovelace"] and parsed.abstract == "Short abstract."
    assert parsed.metadata["venue"] == "Journal of Tests"

    monkeypatch.setattr(literature_search, "_crossref_get", lambda url, timeout: {"message": {"items": [item]}})
    calls = []
    for name in ("search_arxiv_outcome", "search_semantic_scholar_outcome", "search_openalex_outcome"):
        monkeypatch.setattr(
            literature_search, name,
            lambda *a, _n=name, **k: calls.append(_n) or literature_search.ProviderOutcome(
                provider=_n, status=SearchStatus.EMPTY),
        )
    skill = LiteratureSearchSkill(cache_dir=str(tmp_path))
    only = skill.search_with_outcome("retrieval", provider="crossref")
    everything = skill.search_with_outcome("retrieval scale", provider="all")
    both = skill.search_with_outcome("retrieval other", provider="both")
    skill.close()

    assert only.status is SearchStatus.OK and only.results[0].source == "crossref"
    assert len(everything.outcomes) == 4
    assert len(both.outcomes) == 3


def test_resolve_doi_route_ingests_once(client, monkeypatch):
    monkeypatch.setattr(
        literature_search, "resolve_doi",
        lambda doi: PaperResult(title="Resolved Paper", doi="10.1000/r", year=2022,
                                abstract="Resolved papers carry abstracts with claims inside them.",
                                source="crossref", metadata={"venue": "Venue"}),
    )
    first = client.post("/api/papers/resolve-doi", json={"project_id": "doi", "doi": "10.1000/r", "ingest": True})
    assert first.status_code == 200, first.text
    ingested = first.json()["ingested"]
    assert ingested["status"] == "ok" and ingested["claim_node_ids"]

    second = client.post("/api/papers/ingest", json={"project_id": "doi", "title": "Other", "doi": "DOI:10.1000/R"})
    assert second.json()["status"] == "duplicate"
    assert second.json()["duplicate_of"] == ingested["paper_node_id"]

    monkeypatch.setattr(literature_search, "resolve_doi", lambda doi: None)
    assert client.post("/api/papers/resolve-doi", json={"doi": "10.1000/none"}).status_code == 404
    monkeypatch.setattr(literature_search, "resolve_doi", lambda doi: (_ for _ in ()).throw(ValueError("bad")))
    assert client.post("/api/papers/resolve-doi", json={"doi": "nope"}).status_code == 400
