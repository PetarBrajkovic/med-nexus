import asyncio

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.__main__ import bind_address
from app.main import app, lifespan
from app.ollama import MODEL, OllamaUnavailable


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
    "qdrant, version, catalog, expected",
    [
        (200, 200, [MODEL], (True, True, True)),
        (503, 200, [MODEL], (False, True, True)),
        (200, 200, [], (True, True, False)),
        (200, 200, ["medgemma2:e4b"], (True, True, False)),
        (200, 200, "malformed", (True, True, False)),
        (200, 200, "hang", (True, True, False)),
        (200, "hang", [MODEL], (True, False, False)),
        ("offline", "offline", "offline", (False, False, False)),
    ],
)
def test_health(monkeypatch, qdrant, version, catalog, expected):
    responses = {
        "http://127.0.0.1:6333/healthz": qdrant,
        "http://127.0.0.1:11434/api/version": version,
        "http://127.0.0.1:11434/api/tags": catalog,
    }

    async def send(self, request):
        assert request.method == "GET"
        result = responses.pop(str(request.url))
        if result == "offline":
            raise httpx.ConnectError("refused")
        if result == "hang":
            await asyncio.sleep(2)
        if result == "malformed":
            return httpx.Response(200, json={"models": {"name": MODEL}})
        if isinstance(result, list):
            return httpx.Response(200, json={"models": [{"name": tag} for tag in result]})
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
        "ollama_model": MODEL,
        "ollama_model_ready": expected[2],
    }


def test_ollama_failure_has_service_error_shape(monkeypatch):
    async def unavailable(self, request):
        raise httpx.ConnectError("upstream diagnostics must not be forwarded")

    test_app = FastAPI(lifespan=lifespan)
    test_app.add_exception_handler(OllamaUnavailable, app.exception_handlers[OllamaUnavailable])

    @test_app.get("/test-generation")
    async def generate():
        return await test_app.state.ollama.generate("Synthetic prompt")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unavailable)
    with TestClient(test_app) as client:
        response = client.get("/test-generation")
    assert response.status_code == 503
    assert response.json() == {"detail": "Ollama unreachable"}
