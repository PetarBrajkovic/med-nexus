import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas import (
    FetchRequest,
    FetchResponse,
    HealthResponse,
    IndexRequest,
    IndexResponse,
    ResolveRequest,
    ResolveResponse,
    SearchRequest,
    SearchResponse,
)

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "api-contract.md"
DOCUMENT = "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44"


@pytest.mark.parametrize(
    "endpoint, models",
    [
        ("GET /health", [HealthResponse]),
        ("POST /pubmed/resolve", [ResolveRequest, ResolveRequest, ResolveResponse]),
        ("POST /pubmed/fetch", [FetchRequest, FetchResponse]),
        ("POST /index", [IndexRequest, IndexResponse]),
        ("POST /search", [SearchRequest, SearchRequest, SearchResponse]),
    ],
)
def test_contract_examples(endpoint, models):
    contract = CONTRACT.read_text(encoding="utf-8")
    section = contract.split(f"### `{endpoint}`\n")[1].split("\n### ")[0]
    section = section.replace("6f1c2a9e-...", DOCUMENT)
    section = section.replace("0b7e...", "0b7e0000-0000-4000-8000-000000000000")
    examples = section.split("```json\n")[1:]
    for model, block in zip(models, examples, strict=True):
        data = json.loads(block.split("```")[0])
        parsed = model.model_validate(data)
        assert parsed.model_dump(mode="json", exclude_unset=True) == data


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"query": "diabetes", "pmids": ["21645374"]},
        {"query": ""},
        {"query": "  "},
        {"query": "diabetes", "similar_per_pmid": 10},
        {"pmids": []},
        {"pmids": [" "]},
        {"pmids": ["21645374"], "max_results": 1},
    ],
)
def test_invalid_resolve(data):
    with pytest.raises(ValidationError):
        ResolveRequest.model_validate(data)


def test_fetch_batch_limit_does_not_apply_to_resolve():
    pmids = [str(i) for i in range(1, 202)]
    ResolveRequest.model_validate({"pmids": pmids})
    FetchRequest(pmids=pmids[:200])
    with pytest.raises(ValidationError):
        FetchRequest(pmids=pmids)


def test_search_defaults_and_limits():
    request = SearchRequest(query="diabetes", top_k=8)
    assert request.retrieval == "hybrid"
    assert request.rerank is True
    with pytest.raises(ValidationError):
        SearchRequest(query="  ", top_k=8)
    with pytest.raises(ValidationError):
        SearchRequest(query="diabetes", top_k=2**32)


@pytest.mark.parametrize("status", ["indexed", "failed"])
def test_index_result_requires_count_or_error(status):
    with pytest.raises(ValidationError):
        IndexResponse(results=[{"document_id": DOCUMENT, "status": status}])
