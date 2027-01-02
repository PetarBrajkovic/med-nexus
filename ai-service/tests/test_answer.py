import asyncio
import json
import re
import string
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app.answer import fit_chunks
from app.answer_tokenizer import build_tokenizer, get_prompt_tokenizer, prompt_tokens
from app.main import app
from app.ollama import INPUT_TOKENS, MODEL, OllamaUnavailable
from app.schemas import SearchChunk, SearchRequest, SearchResponse

QUESTION = {"question": "What did the trial measure?", "top_k": 8}
DOC = UUID("6f1c2a9e-4702-4a8f-a650-a61b84d36d5b")
ORIGINAL = "Participants recorded their total sleep duration each day.\nThe trial lasted one week."
GENERATED = {
    "answer": "The trial measured sleep duration [1].",
    "key_findings": [{"text": "Sleep time was recorded daily.", "citations": [1]}],
}


EVIDENCE = {
    "evidence_available": True, "decision": "maybe",
    "answer": {"text": "The trial measured sleep duration.", "citations": [1]},
    "key_findings": GENERATED["key_findings"],
}


def chunk(index=3, text=ORIGINAL, score=0.5):
    return SearchChunk(document_id=DOC, chunk_index=index, text=text, page=2, section="Methods", score=score)


@pytest.fixture
def metadata():
    specials = ["<bos>", "<|turn>", "<turn|>"]
    byte_tokens = [f"<0x{value:02X}>" for value in range(256)]
    normal = list(string.ascii_letters + string.digits + "[]\n▁") + ["aa"]
    info = {
        "model": "gemma4", "add_bos_token": True, "add_space_prefix": False,
        "tokens": specials + byte_tokens + normal,
        "token_type": [3] * len(specials) + [6] * len(byte_tokens) + [1] * len(normal),
        "merges": ["a a"],
    }
    return {
        "renderer": "gemma4-small", "template": "{{ .Prompt }}",
        "template_source": "renderer_parser",
        "model_info": {f"tokenizer.ggml.{key}": value for key, value in info.items()},
    }


@pytest.fixture
def tokenizer(metadata):
    return build_tokenizer(httpx.Response(200, json=metadata))


def test_counts_rendered_model_tokens(tokenizer):
    assert prompt_tokens(tokenizer, "aa") == 17
    assert prompt_tokens(tokenizer, "aa   \n\u3000") == 17
    assert prompt_tokens(tokenizer, "aa\x1c") == 18
    assert prompt_tokens(tokenizer, "a a") == 19
    assert prompt_tokens(tokenizer, "𐀀") == 20


def test_tokenizer_metadata_is_loaded_once_and_cached(monkeypatch, metadata):
    monkeypatch.setattr("app.answer_tokenizer._tokenizer", None)
    show = Mock(side_effect=[httpx.Response(503), httpx.Response(200, json=metadata)])

    async def load():
        async with httpx.AsyncClient(transport=httpx.MockTransport(show)) as client:
            with pytest.raises(OllamaUnavailable, match="answer tokenizer unavailable"):
                await get_prompt_tokenizer(client)
            first = await get_prompt_tokenizer(client)
            assert await get_prompt_tokenizer(client) is first

    asyncio.run(load())
    assert show.call_count == 2
    request = show.call_args.args[0]
    assert (request.method, request.url.path) == ("POST", "/api/show")
    assert json.loads(request.content) == {"model": MODEL, "verbose": True}


@pytest.mark.parametrize("change", [
    {"renderer": "gemma4"}, {"system": "Injected system turn"}, {"model_info": {}},
])
def test_unsupported_tokenizer_metadata_fails_closed(metadata, change):
    with pytest.raises(OllamaUnavailable, match="unsupported answer tokenizer metadata"):
        build_tokenizer(httpx.Response(200, json={**metadata, **change}))


@pytest.fixture
def service(monkeypatch, tokenizer):
    monkeypatch.setenv("ANSWER_SCORE_CUTOFF", "0.5")
    retrieve = Mock(return_value=SearchResponse(chunks=[chunk()]))
    generate = AsyncMock(return_value=json.dumps(GENERATED))
    monkeypatch.setattr("app.answer.search", retrieve)
    monkeypatch.setattr("app.answer_tokenizer._tokenizer", tokenizer)
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.ollama, "generate", generate)
        yield client, retrieve, generate


def post(client, **options):
    return client.post("/answer", json={**QUESTION, **options})


@pytest.mark.parametrize("scores", [[], [0.4999], [-2.4, -3.0]])
def test_abstention_keeps_weak_chunks_and_skips_generation(service, scores):
    client, retrieve, generate = service
    chunks = [chunk(index=i, score=score) for i, score in enumerate(scores)]
    retrieve.return_value = SearchResponse(chunks=chunks)
    response = post(client, decision=True)
    assert response.status_code == 200
    assert response.json() == {
        "abstained": True, "reason": "insufficient_evidence", "answer": None,
        "key_findings": [], "citations": [], "decision": None,
        "chunks": [item.model_dump(mode="json") for item in chunks],
    }
    generate.assert_not_awaited()


@pytest.mark.parametrize("score", [0.5, 0.5001])
def test_boundary_calls_hybrid_rerank_and_returns_original_chunk(service, score):
    client, retrieve, generate = service
    original = chunk(score=score)
    retrieve.return_value = SearchResponse(chunks=[original])
    response = post(client)
    assert response.status_code == 200
    assert response.json() == {
        **GENERATED, "abstained": False, "chunks": [original.model_dump(mode="json")],
        "citations": [{"marker": 1, "document_id": str(DOC), "chunk_index": 3}],
    }
    retrieve.assert_called_once_with(app.state.store, SearchRequest(
        query=QUESTION["question"], top_k=8, retrieval="hybrid", rerank=True,
    ))
    generate.assert_awaited_once()
    prompt = generate.await_args.args[0]
    assert QUESTION["question"] in prompt
    assert f"[1]\n{ORIGINAL}\n" in prompt
    assert "decision" not in generate.await_args.kwargs["output_format"]["properties"]


def test_budget_counts_rendered_tokens_and_packs_whole_chunks_in_rank_order(tokenizer):
    def count(prompt):
        return prompt_tokens(tokenizer, prompt)

    prefix = "Instructions and question\n"
    overhead = count(f"{prefix}\n[1]\n") + 1
    exact_text = "x" * (INPUT_TOKENS - overhead)
    oversized = chunk(index=0, text=exact_text + "x")
    exact = chunk(index=1, text=exact_text)
    prompt, supplied = fit_chunks(prefix, [oversized, exact, chunk(index=2)], count)
    assert count(prompt) == INPUT_TOKENS
    assert prompt == f"{prefix}\n[1]\n{exact_text}\n"
    assert supplied == [exact]


def test_prompt_caps_at_seven_even_when_more_fit(tokenizer):
    chunks = [chunk(index=i, text="aa " * 110 + "aa" * 100) for i in range(8)]
    prompt, supplied = fit_chunks("Question\n", chunks, lambda text: prompt_tokens(tokenizer, text))
    assert supplied == chunks[:7]
    assert len(prompt.encode()) > INPUT_TOKENS
    assert "[7]" in prompt
    assert "[8]" not in prompt
    assert prompt_tokens(tokenizer, f"{prompt}\n[8]\n{chunks[7].text}\n") <= INPUT_TOKENS


def test_oversized_question_is_rejected_before_search(service):
    client, retrieve, generate = service
    response = post(client, question="é" * INPUT_TOKENS)
    assert response.status_code == 422
    retrieve.assert_not_called()
    generate.assert_not_awaited()


def test_does_not_generate_if_only_weak_chunks_fit(service):
    client, retrieve, generate = service
    chunks = [chunk(text="x" * INPUT_TOKENS), chunk(index=4, score=0.4999)]
    retrieve.return_value = SearchResponse(chunks=chunks)
    response = post(client)
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["chunks"] == [item.model_dump(mode="json") for item in chunks]
    generate.assert_not_awaited()


def test_citations_resolve_by_supplied_identity_not_retrieval_position(service):
    client, retrieve, generate = service
    chunks = [chunk(text="x" * INPUT_TOKENS), chunk(index=8), chunk(index=1)]
    retrieve.return_value = SearchResponse(chunks=chunks)
    generate.return_value = json.dumps({
        "answer": "Sleep time was recorded [2].",
        "key_findings": [{"text": "The trial ran for one week.", "citations": [1]}],
    })
    response = post(client)
    assert response.status_code == 200
    assert response.json()["citations"] == [
        {"marker": 1, "document_id": str(DOC), "chunk_index": 8},
        {"marker": 2, "document_id": str(DOC), "chunk_index": 1},
    ]
    assert response.json()["chunks"] == [item.model_dump(mode="json") for item in chunks[1:]]


@pytest.mark.parametrize("output", [
    "{invalid",
    json.dumps({**GENERATED, "chunks": [{"text": "Forged quotation"}]}),
    json.dumps({**GENERATED, "answer": "No markers."}),
    json.dumps({**GENERATED, "answer": "[1]."}),
    json.dumps({**GENERATED, "answer": "Good citation [1] and bad [2]."}),
    json.dumps({**GENERATED, "answer": "Invalid marker [0] or [01]."}),
    json.dumps({**GENERATED, "answer": "Good [1] and malformed [1, 2]."}),
    json.dumps({**GENERATED, "answer": None}),
    json.dumps({**GENERATED, "key_findings": [{"text": "Finding", "citations": []}]}),
    json.dumps({**GENERATED, "key_findings": [{"text": "...?!", "citations": [1]}]}),
    json.dumps({**GENERATED, "key_findings": [{"text": "[1]—", "citations": [1]}]}),
    json.dumps({**GENERATED, "key_findings": [{"text": "Finding", "citations": [2]}]}),
    json.dumps({**GENERATED, "key_findings": [{"text": "Finding", "citations": ["1"]}]}),
    json.dumps({**GENERATED, "key_findings": [{"text": "Finding [2]", "citations": [1]}]}),
])
def test_malformed_model_output_is_service_failure_without_retry(service, output):
    client, _, generate = service
    generate.return_value = output
    response = post(client)
    assert response.status_code == 503
    assert set(response.json()) == {"detail"}
    generate.assert_awaited_once()


@pytest.mark.parametrize("score", [0.49, 0.5])
def test_tokenizer_outage_blocks_generation_but_not_weak_abstention(service, monkeypatch, score):
    client, retrieve, generate = service
    retrieve.return_value = SearchResponse(chunks=[chunk(score=score)])
    monkeypatch.setattr("app.answer.get_prompt_tokenizer", AsyncMock(side_effect=OllamaUnavailable("offline")))
    response = post(client)
    if score < 0.5:
        assert response.status_code == 200
        assert response.json()["abstained"] is True
    else:
        assert response.status_code == 503
        assert response.json() == {"detail": "offline"}
    generate.assert_not_awaited()


def test_ollama_failure_has_service_error_shape(monkeypatch, tokenizer):
    async def unavailable(self, request):
        raise httpx.ConnectError("upstream diagnostics must not be forwarded")

    monkeypatch.setattr("app.answer_tokenizer._tokenizer", tokenizer)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unavailable)
    with TestClient(app) as client:
        response = post(client, use_retrieval=False)
    assert response.status_code == 503
    assert response.json() == {"detail": "Ollama unreachable"}


def test_ollama_error_is_not_abstention(service):
    client, _, generate = service
    generate.side_effect = OllamaUnavailable("Ollama generation timed out")
    response = post(client)
    assert response.status_code == 503
    assert response.json() == {"detail": "Ollama generation timed out"}
    generate.assert_awaited_once()


def test_search_error_is_not_abstention(service):
    client, retrieve, generate = service
    retrieve.side_effect = ResponseHandlingException(ConnectionError("offline"))
    response = post(client)
    assert response.status_code == 503
    assert response.json() == {"detail": "Qdrant unavailable"}
    generate.assert_not_awaited()


@pytest.mark.parametrize("decision", ["yes", "no", "maybe"])
def test_eval_without_retrieval(service, decision):
    client, retrieve, generate = service
    output = {
        "answer": "Sleep duration.",
        "key_findings": [{"text": "Sleep was measured.", "citations": []}],
        "decision": decision,
    }
    generate.return_value = json.dumps(output)
    response = post(client, use_retrieval=False, decision=True)
    assert response.status_code == 200
    assert response.json() == {**output, "abstained": False, "chunks": [], "citations": []}
    retrieve.assert_not_called()
    generate.assert_awaited_once()
    assert "Numbered evidence" not in generate.await_args.args[0]
    assert "decision" in generate.await_args.kwargs["output_format"]["properties"]


def test_eval_without_retrieval_rejects_fake_citations(service):
    client, retrieve, generate = service
    response = post(client, use_retrieval=False)
    assert response.status_code == 503
    retrieve.assert_not_called()
    generate.assert_awaited_once()


@pytest.mark.parametrize("decision", [None, "unknown"])
def test_eval_answer_requires_valid_decision(service, decision):
    client, _, generate = service
    generate.return_value = json.dumps({**EVIDENCE, "decision": decision})
    assert post(client, decision=True).status_code == 503


@pytest.mark.parametrize("output", [
    {"answer": "null", "key_findings": [], "decision": "maybe"},
    {**GENERATED, "answer": "yes", "decision": "yes"},
])
def test_eval_rejects_uncited_verdict_or_quoted_null(service, output):
    client, _, generate = service
    generate.return_value = json.dumps({"evidence_available": True, **output})
    response = post(client, decision=True)
    assert response.status_code == 503
    assert response.json()["detail"] == "Ollama returned malformed answer JSON"
    generate.assert_awaited_once()


@pytest.mark.parametrize("output", [
    {"evidence_available": False, "answer": "Uncited"},
    {"evidence_available": False, "decision": "no"},
    {"evidence_available": 0},
    {"evidence_available": True},
    {k: v for k, v in EVIDENCE.items() if k != "evidence_available"},
])
def test_inconsistent_evidence_decision_is_not_an_abstention(service, output):
    client, _, generate = service
    generate.return_value = json.dumps(output)
    assert post(client, decision=True).status_code == 503
    generate.assert_awaited_once()


def test_no_rag_decision_keeps_null_abstention(service):
    client, _, generate = service
    generate.return_value = '{"answer":null,"key_findings":[],"decision":null}'
    response = post(client, decision=True, use_retrieval=False)
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["decision"] is None


def test_model_may_abstain_with_available_evidence(service):
    client, _, generate = service
    generate.return_value = '{"evidence_available":false}'
    response = post(client, decision=True)
    assert response.status_code == 200
    assert response.json() == {
        "abstained": True, "reason": "insufficient_evidence", "answer": None,
        "key_findings": [], "citations": [], "decision": None,
        "chunks": [chunk().model_dump(mode="json")],
    }
    generate.assert_awaited_once()


def test_finding_marker_redundant_with_citations_is_rendered_once(service):
    client, _, generate = service
    generate.return_value = json.dumps({
        **GENERATED, "key_findings": [{"text": "Sleep time was recorded daily [1].", "citations": [1]}],
    })
    response = post(client)
    assert response.status_code == 200
    assert response.json()["key_findings"] == GENERATED["key_findings"]


def test_eval_with_retrieval_returns_decision_and_citations(service):
    client, retrieve, generate = service
    generate.return_value = json.dumps(EVIDENCE)
    response = post(client, decision=True)
    assert response.status_code == 200
    assert response.json()["decision"] == "maybe"
    assert response.json()["answer"] == "The trial measured sleep duration. [1]"
    schema = generate.await_args.kwargs["output_format"]["$defs"]
    assert schema["CitedClaim"]["properties"]["citations"]["items"]["enum"] == [1]
    assert schema["SupportedDecision"]["properties"]["key_findings"]["maxItems"] == 2
    assert response.json()["citations"] == [
        {"marker": 1, "document_id": str(DOC), "chunk_index": 3},
    ]
    retrieve.assert_called_once()
    generate.assert_awaited_once()


@pytest.mark.parametrize("claim", [
    {"text": "Measured", "citations": []}, {"text": "Measured", "citations": [0]},
    {"text": "Measured", "citations": [2]}, {"text": "Measured", "citations": [True]},
    {"text": "Measured [1, 2]", "citations": [1]}, {"text": "...", "citations": [1]},
])
@pytest.mark.parametrize("field", ["answer", "key_findings"])
def test_reject_invalid_structured_claim(service, claim, field):
    client, _, generate = service
    generate.return_value = json.dumps({**EVIDENCE, field: claim if field == "answer" else [claim]})
    assert post(client, decision=True).status_code == 503
    generate.assert_awaited_once()


def test_eval_rag_claim_grammar_limits_plain_json_text(service):
    client, _, generate = service
    generate.return_value = json.dumps(EVIDENCE)
    assert post(client, decision=True).status_code == 200
    generate.assert_awaited_once()
    schema = generate.await_args.kwargs["output_format"]
    pattern = schema["$defs"]["CitedClaim"]["properties"]["text"]["pattern"]
    assert re.fullmatch(pattern, "Participants’ measurements improved by 5%.")
    assert re.fullmatch(pattern, "x" * 220)
    for invalid in (
        "", "x" * 221, 'Claim", "key_findings": {"text": "Finding', "Claim [1]", "Claim\\q",
        *(f"Claim{chr(i)}" for i in range(32)),
    ):
        assert not re.fullmatch(pattern, invalid)


def test_unescaped_claim_quote_remains_service_error(service):
    client, _, generate = service
    generate.return_value = json.dumps(EVIDENCE).replace(
        EVIDENCE["answer"]["text"], 'The trial measured "sleep duration".',
    )
    response = post(client, decision=True)
    assert response.status_code == 503
    assert response.json() == {"detail": "Ollama returned malformed answer JSON"}
    generate.assert_awaited_once()


def test_render_model_sources_as_separate_markers(service):
    client, retrieve, generate = service
    retrieve.return_value = SearchResponse(chunks=[chunk(), chunk(index=4)])
    generate.return_value = json.dumps({
        **EVIDENCE, "answer": {"text": "Measured duration", "citations": [2, 1]},
    })
    response = post(client, decision=True)
    assert response.status_code == 200
    assert response.json()["answer"] == "Measured duration [2][1]"
    assert [(c["marker"], c["chunk_index"]) for c in response.json()["citations"]] == [(1, 3), (2, 4)]
