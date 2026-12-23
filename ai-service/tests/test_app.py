import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.__main__ import bind_address
from app.main import app


def test_binding(monkeypatch):
    monkeypatch.delenv("AI_HOST", raising=False)
    monkeypatch.delenv("AI_PORT", raising=False)
    assert bind_address() == ("127.0.0.1", 8000)
    monkeypatch.setenv("AI_HOST", "::1")
    monkeypatch.setenv("AI_PORT", "8040")
    assert bind_address() == ("::1", 8040)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "localhost"])
def test_rejects_non_loopback_or_hostname(monkeypatch, host):
    monkeypatch.setenv("AI_HOST", host)
    with pytest.raises(ValueError):
        bind_address()


def test_published_routes():
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 200
        paths = client.get("/openapi.json").json()["paths"]
        assert "post" in paths["/pubmed/resolve"]
        assert "post" in paths["/pubmed/fetch"]
        assert "get" in paths["/health"]


@pytest.mark.parametrize(
    "qdrant, ollama, expected",
    [
        (200, 200, (True, True)),
        ("offline", "offline", (False, False)),
        (503, 200, (False, True)),
        (200, "hang", (True, False)),
    ],
)
def test_health(monkeypatch, qdrant, ollama, expected):
    responses = {
        "http://127.0.0.1:6333/healthz": qdrant,
        "http://127.0.0.1:11434/api/version": ollama,
    }

    async def send(self, request):
        assert request.method == "GET"
        result = responses.pop(str(request.url))
        if result == "offline":
            raise httpx.ConnectError("refused")
        if result == "hang":
            await asyncio.sleep(2)
            result = 200
        return httpx.Response(result)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with TestClient(app) as client:
        response = client.get("/health")
    assert not responses
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "qdrant": expected[0],
        "ollama": expected[1],
    }
