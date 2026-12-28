import asyncio
import json

import httpx
import pytest

from app.ollama import MODEL, OllamaClient, OllamaUnavailable

COMPLETION = {
    "model": MODEL,
    "done": True,
    "done_reason": "stop",
    "response": "Synthetic answer.",
    "prompt_eval_count": 3584,
}


def generate(handler, **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OllamaClient(client).generate("Synthetic prompt", **kwargs)

    return asyncio.run(run())


@pytest.mark.parametrize("output_format", [None, "json", {"type": "object"}])
def test_generation_options_and_response(output_format):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == "http://127.0.0.1:11434/api/generate"
        expected = {
            "model": "medgemma2:e4b-q4_K_M",
            "prompt": "Synthetic prompt",
            "stream": False,
            "think": False,
            "truncate": False,
            "shift": False,
            "options": {"num_ctx": 4096, "num_predict": 512, "temperature": 0, "seed": 42},
        }
        if output_format is not None:
            expected["format"] = output_format
        assert json.loads(request.content) == expected
        return httpx.Response(200, json=COMPLETION)

    assert generate(handle, output_format=output_format) == "Synthetic answer."
    assert len(requests) == 1


@pytest.mark.parametrize(
    "completion",
    [
        b"not JSON",
        b'{"error":"upstream diagnostics"}',
        json.dumps({**COMPLETION, "response": "\t"}).encode(),
        json.dumps({**COMPLETION, "done": 1}).encode(),
        json.dumps({**COMPLETION, "prompt_eval_count": 3585}).encode(),
        json.dumps({**COMPLETION, "model": "another-model"}).encode(),
    ],
)
def test_invalid_generation_response(completion):
    with pytest.raises(OllamaUnavailable, match="^Ollama returned no valid complete generation$"):
        generate(lambda request: httpx.Response(200, content=completion))


@pytest.mark.parametrize("fields", [{"done": False}, {"done_reason": "length"}])
def test_incomplete_generation(fields):
    with pytest.raises(OllamaUnavailable, match="^Ollama generation did not finish normally$"):
        generate(lambda request: httpx.Response(200, json={**COMPLETION, **fields}))


@pytest.mark.parametrize(
    "status, message",
    [(404, "Selected Ollama model is not installed"), (503, "Ollama rejected generation")],
)
def test_generation_status_error(status, message):
    with pytest.raises(OllamaUnavailable, match=f"^{message}$"):
        generate(lambda request: httpx.Response(status, text="upstream diagnostics"))


@pytest.mark.parametrize(
    "error, message",
    [(httpx.ConnectError, "Ollama unreachable"), (httpx.ReadTimeout, "Ollama generation timed out")],
)
def test_generation_transport_error(error, message):
    def handle(request):
        raise error("upstream diagnostics")

    with pytest.raises(OllamaUnavailable, match=f"^{message}$"):
        generate(handle)


def test_generation_deadline(monkeypatch):
    monkeypatch.setattr("app.ollama.GENERATION_TIMEOUT", 0.01)

    async def handle(request):
        await asyncio.Event().wait()

    with pytest.raises(OllamaUnavailable, match="^Ollama generation timed out$"):
        generate(handle)
