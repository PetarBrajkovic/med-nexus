import asyncio
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app import pubmed
from app.main import app
from app.schemas import ResolveByQuery

FIXTURES = Path(__file__).parent / "fixtures" / "pubmed"


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    async def reject(self, request):
        pytest.fail("Real HTTP transport forbidden")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject)


@pytest.fixture
def upstream(monkeypatch):
    monkeypatch.setenv("NCBI_EMAIL", "contact@example.org")
    monkeypatch.setenv("NCBI_TOOL", "test_tool")
    monkeypatch.delenv("NCBI_API_KEY", raising=False)
    monkeypatch.setenv("LOG_LEVEL", "info")
    expected = []
    actual = []
    replies = []

    def expect(utility, params, reply, status=200):
        url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{utility}.fcgi"
        form = {
            "db": ["pubmed"],
            "tool": ["test_tool"],
            "email": ["contact@example.org"],
            **params,
        }
        expected.append(("POST", url, form))
        replies.append((reply, status))

    def send(request):
        params = parse_qs(request.content.decode())
        actual.append((request.method, str(request.url), params))
        reply, status = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(status, content=(FIXTURES / reply).read_bytes())

    transport = httpx.MockTransport(send)
    factory = partial(httpx.AsyncClient, transport=transport)
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    yield expect
    assert actual == expected


def test_search(upstream, monkeypatch, caplog):
    monkeypatch.setenv("NCBI_API_KEY", "test-key")
    params = {
        "term": ["plants & iron"],
        "retmax": ["4"],
        "retmode": ["json"],
        "api_key": ["test-key"],
    }
    upstream("esearch", params, "search.json")
    with TestClient(app) as client:
        body = {"query": "plants & iron", "max_results": 4}
        response = client.post("/pubmed/resolve", json=body)
    assert response.json() == {"pmids": ["31", "12", "4"]}
    assert "POST /pubmed/resolve 200" in caplog.text
    assert "test-key" not in caplog.text
    assert "plants" not in caplog.text


def test_search_rejects_query_errors_even_with_ids(upstream):
    query = "iron[unknownfield]"
    params = {"term": [query], "retmax": ["100"], "retmode": ["json"]}
    upstream("esearch", params, "search_invalid_field.json")
    with TestClient(app) as client:
        response = client.post("/pubmed/resolve", json={"query": query})
    assert response.status_code == 422
    assert response.json() == {"detail": "PubMed rejected the search query"}


@pytest.mark.parametrize("extra", [{}, {"similar_per_pmid": 0}])
def test_local_resolution(upstream, extra):
    with TestClient(app) as client:
        body = {"pmids": ["31", "12", "31"], **extra}
        response = client.post("/pubmed/resolve", json=body)
        assert response.json() == {"pmids": ["31", "12"]}


def test_no_email(upstream, monkeypatch):
    monkeypatch.delenv("NCBI_EMAIL")
    with TestClient(app) as client:
        body = {"pmids": ["31"]}
        assert client.post("/pubmed/resolve", json=body).status_code == 200
        assert client.post("/pubmed/fetch", json=body).status_code == 503


def test_neighbors_in_seed_order(upstream):
    params = {
        "id": ["31", "12", "5"], "dbfrom": ["pubmed"],
        "linkname": ["pubmed_pubmed"], "retmode": ["xml"],
    }
    upstream("elink", params, "links.xml")
    with TestClient(app) as client:
        body = {"pmids": ["31", "12", "31", "5"], "similar_per_pmid": 2}
        response = client.post("/pubmed/resolve", json=body)
    assert response.json() == {"pmids": ["31", "12", "5", "4", "7", "9"]}


def test_fetch(upstream):
    params = {"id": ["31,99,12,4,10,20"], "retmode": ["xml"], "rettype": ["abstract"]}
    upstream("efetch", params, "articles.xml")
    with TestClient(app) as client:
        body = {"pmids": ["31", "99", "12", "4", "10", "20"]}
        response = client.post("/pubmed/fetch", json=body)
    assert response.json() == {
        "documents": [
            {
                "pmid": "31", "title": "Iron absorption", "journal": "Nutrition",
                "abstract": "METHODS: We measured iron levels.\nRESULTS: No change.",
                "year": 1997, "authors": [], "mesh_terms": [],
            },
            {
                "pmid": "12", "title": "Growth of Arabidopsis under CO2 enrichment.",
                "abstract": "Growth increased.", "journal": "Plant Biology", "year": 2021,
                "authors": ["Smith J", "Plant Study Group"],
                "mesh_terms": ["Plants", "Carbon Dioxide"],
            },
            {
                "pmid": "4", "title": "Editorial", "journal": None, "abstract": None,
                "year": None, "authors": [], "mesh_terms": [],
            },
            {
                "pmid": "20", "title": "Plant physiology", "journal": None,
                "abstract": None, "year": 2020, "authors": [], "mesh_terms": [],
            },
        ],
        "missing": ["99", "10"],
    }


@pytest.mark.parametrize("endpoint, body", [
    ("resolve", {"pmids": ["12"], "query": "plants"}),
    ("resolve", {"pmids": ["12,13"]}),
    ("fetch", {"pmids": ["1"] * 201}),
    ("fetch", {"pmids": ["bad"]}),
])
def test_bad_input(upstream, endpoint, body, caplog):
    with TestClient(app) as client:
        response = client.post(f"/pubmed/{endpoint}", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]
    assert f"POST /pubmed/{endpoint} 422" in caplog.text


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("offline"), httpx.ReadTimeout("late"), 503, 429, 200, 400,
])
def test_pubmed_errors(upstream, failure, caplog):
    params = {"term": ["iron"], "retmax": ["100"], "retmode": ["json"]}
    if isinstance(failure, int):
        upstream("esearch", params, "down.json", failure)
    else:
        upstream("esearch", params, failure)
    with TestClient(app) as client:
        response = client.post("/pubmed/resolve", json={"query": "iron"})
    expected = 422 if failure == 400 else 503
    assert response.status_code == expected
    assert response.json()["detail"]
    assert f"POST /pubmed/resolve {expected}" in caplog.text


def test_fetch_unreadable_response(upstream):
    params = {"id": ["31"], "retmode": ["xml"], "rettype": ["abstract"]}
    upstream("efetch", params, "down.json")
    with TestClient(app) as client:
        response = client.post("/pubmed/fetch", json={"pmids": ["31"]})
    assert response.status_code == 503
    assert response.json()["detail"]


def test_bug_logged_not_exposed(upstream, monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "warning")
    params = {"id": ["31"], "retmode": ["xml"], "rettype": ["abstract"]}
    upstream("efetch", params, RuntimeError("private diagnostic"))
    with TestClient(app) as client:
        client.get("/docs")
        response = client.post("/pubmed/fetch", json={"pmids": ["31"]})
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "GET /docs" not in caplog.text
    assert "POST /pubmed/fetch 500" in caplog.text
    assert "Traceback" in caplog.text
    assert "private diagnostic" in caplog.text


@pytest.mark.parametrize("key, rate", [("", 3), ("test-key", 10)])
def test_concurrent_rate_limit(monkeypatch, key, rate):
    monkeypatch.setenv("NCBI_EMAIL", "contact@example.org")
    monkeypatch.setenv("NCBI_API_KEY", key)
    now = 0.0
    starts = []
    sleep = asyncio.sleep

    async def advance(delay):
        nonlocal now
        await sleep(0)
        now += delay

    def send(request):
        starts.append(now)
        return httpx.Response(200, content=(FIXTURES / "search.json").read_bytes())

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            client = pubmed.PubmedClient(http)
            query = ResolveByQuery(query="iron")
            await asyncio.gather(*(client.resolve(query) for _ in range(rate + 1)))

    monkeypatch.setattr(pubmed, "monotonic", lambda: now)
    monkeypatch.setattr(asyncio, "sleep", advance)
    asyncio.run(exercise())
    assert starts == pytest.approx([i / rate for i in range(rate + 1)])
