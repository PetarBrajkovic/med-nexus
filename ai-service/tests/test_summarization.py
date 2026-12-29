import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from tokenizers import Tokenizer, models

from app.answer_tokenizer import prompt_tokens
from app.main import app
from app.ollama import INPUT_TOKENS, MODEL
from app.summarization import MAP_PREFIX

DOCUMENT = "95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3"


@pytest.fixture
def service(monkeypatch):
    vocab = {f"<0x{byte:02X}>": byte for byte in range(256)}
    tokenizer = Tokenizer(models.BPE(vocab, [], byte_fallback=True))
    load = AsyncMock(return_value=tokenizer)
    monkeypatch.setattr("app.summarization.get_prompt_tokenizer", load)
    model = AsyncMock(side_effect=lambda prompt, index: {"response": f"Generated summary {index}."})
    prompts = []

    async def generate(self, request):
        assert request.url.path == "/api/generate"
        payload = json.loads(request.content)
        prompt = payload.pop("prompt")
        assert payload == {
            "model": MODEL, "stream": False, "think": False, "truncate": False, "shift": False,
            "options": {"num_ctx": 4096, "num_predict": 512, "temperature": 0, "seed": 42},
        }
        count = prompt_tokens(tokenizer, prompt)
        assert count <= INPUT_TOKENS
        prompts.append(prompt)
        completion = await model(prompt, len(prompts))
        return httpx.Response(200, json={
            "model": MODEL, "done": True, "done_reason": "stop", "prompt_eval_count": count,
            **completion,
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", generate)
    with TestClient(app) as client:
        yield client, tokenizer, load, model, prompts


def post(client, *sections):
    return client.post("/summarize", json={"document_id": DOCUMENT, "sections": [
        {"title": title, "text": text} for title, text in sections
    ]})


def test_maps_nonempty_pages_in_order_and_reduces_without_reusing_original_as_summary(service):
    client, _, load, _, prompts = service
    response = post(client, ("Page 1", "Original evidence."), ("Page 2", " \n"), ("Page 3", "More evidence."))
    assert response.status_code == 200
    assert response.json() == {
        "section_summaries": [
            {"title": "Page 1", "summary": "Generated summary 1."},
            {"title": "Page 3", "summary": "Generated summary 2."},
        ],
        "document_summary": "Generated summary 3.",
    }
    load.assert_awaited_once()
    first, second, reduce = prompts
    assert first.endswith("Page 1\n\nOriginal evidence.")
    assert second.endswith("Page 3\n\nMore evidence.")
    assert reduce.endswith("Generated summary 1.\n\n---\n\nGenerated summary 2.")


@pytest.mark.parametrize("sections", [(), (("Page 1", "\n \t"),), ((" ", "Evidence"),)])
def test_rejects_empty_document_or_blank_title_before_loading_model(service, sections):
    client, _, load, _, prompts = service
    response = post(client, *sections)
    assert response.status_code == 422
    load.assert_not_awaited()
    assert not prompts


@pytest.mark.parametrize("extra", [0, 1])
def test_exact_rendered_context_limit_and_lossless_oversize_split(service, extra):
    client, tokenizer, _, _, prompts = service
    prefix = MAP_PREFIX + "Methods\n\n"
    overhead = prompt_tokens(tokenizer, prefix + "x") - 1
    text = "x" * (INPUT_TOKENS - overhead + extra)
    assert prompt_tokens(tokenizer, prefix + text) == INPUT_TOKENS + extra
    response = post(client, ("Methods", text))
    assert response.status_code == 200
    inputs = [prompt[len(MAP_PREFIX):] for prompt in prompts if prompt.startswith(MAP_PREFIX)]
    assert len(inputs) == 1 + extra
    assert "".join(inputs) == "Methods\n\n" + text
    assert response.json()["section_summaries"] == [
        {"title": "Methods", "summary": f"Generated summary {1 + 2 * extra}."}
    ]


def test_long_unicode_section_is_mapped_in_order_and_document_reduction_has_multiple_levels(service):
    client, _, _, model, prompts = service
    model.side_effect = lambda prompt, index: {"response": f"S{index:02} " + "a" * 470}
    text = "\n".join(f"Paragraph {i} with original β-blocker evidence." for i in range(600))
    sections = [("Methods", text), *((f"Page {i}", f"Evidence on page {i}.") for i in range(2, 18))]
    response = post(client, *sections)
    assert response.status_code == 200
    section_result = response.json()["section_summaries"]
    assert [s["title"] for s in section_result] == [title for title, _ in sections]
    first_reduce = next(i for i, prompt in enumerate(prompts) if not prompt.startswith(MAP_PREFIX))
    assert first_reduce > 7
    assert "".join(prompt[len(MAP_PREFIX):] for prompt in prompts[:first_reduce]) == f"Methods\n\n{text}"
    doc_reductions = [i for i, p in enumerate(prompts, 1) if "into one document summary" in p]
    assert len(doc_reductions) > 1
    first_groups = [prompts[i - 1].split("\n\nSummaries:\n", 1)[1] for i in doc_reductions[:-1]]
    assert "\n\n---\n\n".join(first_groups).split("\n\n---\n\n") == [s["summary"] for s in section_result]
    assert all(f"S{i:02} " in prompts[-1] for i in doc_reductions[:-1])
    assert response.json()["document_summary"].startswith(f"S{doc_reductions[-1]:02} ")


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("private diagnostics"),
    httpx.ReadTimeout("private diagnostics"),
    {"response": " \n"},
    {"prompt_eval_count": INPUT_TOKENS + 1},
    {"done_reason": "length"},
])
def test_model_failures_in_reduction_return_503_without_partial_summaries(service, failure):
    client, _, _, model, prompts = service
    model.side_effect = [{"response": "Mapped evidence."}, failure]
    response = post(client, ("Page 1", "Original evidence."))
    assert response.status_code == 503
    assert set(response.json()) == {"detail"}
    assert "private diagnostics" not in response.text
    assert len(prompts) == 2


def test_reduction_fails_instead_of_looping_if_model_outputs_cannot_be_combined(service):
    client, _, _, model, prompts = service
    model.side_effect = None
    model.return_value = {"response": "x" * 1800}
    response = post(client, ("Page 1", "Evidence."), ("Page 2", "More evidence."))
    assert response.status_code == 503
    assert response.json() == {"detail": "Generated summaries cannot be combined within the input budget"}
    assert len(prompts) == 2
