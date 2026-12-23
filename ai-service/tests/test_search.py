from statistics import median
from time import perf_counter
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from qdrant_client import models
from qdrant_client.http.exceptions import ResponseHandlingException

from app.main import app
from app.search import get_reranker

QUESTION = "What is the antidote for an opioid overdose?"
ANTIDOTE = "Naloxone is used to reverse the effects of narcotics."
DRUG = "Dapagliflozin was evaluated in adults with chronic kidney disease."
HEART = "Myocardial infarction is caused by obstruction of a coronary artery."
CORPUS = [
    ANTIDOTE,
    "Opioid overdose mortality increased during the study period.",
    "Drug overdose surveillance identified a rise in opioid use.",
    "Opioid overdose prevention programs target high-risk communities.",
    "Researchers mapped regional trends in fatal opioid overdose.",
    "Opioid overdose deaths were recorded by county.",
    "An opioid overdose can cause respiratory depression.",
    "Drug overdose admissions were reviewed retrospectively.",
    "Vitamin K reverses the anticoagulant effects of warfarin.",
    HEART,
    DRUG,
    "Asthma symptoms include wheezing and cough.",
    "Migraines may be accompanied by nausea.",
    "Bone density decreases in osteoporosis.",
    "Glaucoma can cause vision loss.",
    "Anemia is characterized by low hemoglobin levels.",
    "Smoking increases the risk of lung cancer.",
    "Vaccination reduces the incidence of measles.",
    "Influenza is a viral infection.",
    "Auditory thresholds were measured by audiometry.",
    "Topical corticosteroids are used for eczema.",
]


def test_search_offline(monkeypatch):
    with TestClient(app) as client:
        store = app.state.store
        monkeypatch.setattr(store, "ensure_collection", Mock())
        failure = ResponseHandlingException(ConnectionError("offline"))
        monkeypatch.setattr(store.client, "query_points", Mock(side_effect=failure))
        response = client.post("/search", json={"query": QUESTION, "top_k": 5})
    assert response.status_code == 503
    assert response.json() == {"detail": "Qdrant unavailable"}


def search(client, query, top_k, **options):
    body = {"query": query, "top_k": top_k, **options}
    response = client.post("/search", json=body)
    assert response.status_code == 200, response.text
    return response.json()["chunks"]


@pytest.mark.parametrize("top_k, limit", [(5, 20), (50, 50)])
def test_hybrid_pool_and_fusion_score(monkeypatch, top_k, limit):
    payload = {"document_id": str(uuid4()), "chunk_index": 2, "text": HEART, "page": 3}
    point = models.ScoredPoint(id=1, version=1, score=0.25, payload=payload)
    query = Mock()
    query.return_value.points = [point]
    with TestClient(app) as client:
        store = app.state.store
        monkeypatch.setattr(store, "ensure_collection", Mock())
        monkeypatch.setattr(store.client, "query_points", query)
        chunks = search(client, QUESTION, top_k, rerank=False)
    assert chunks == [{**payload, "section": None, "score": 0.25}]
    query.assert_called_once()
    args = query.call_args.kwargs
    assert args["query"].fusion == models.Fusion.RRF
    assert args["limit"] == limit
    dense, sparse = args["prefetch"]
    assert (dense.using, sparse.using) == ("dense", "sparse")
    assert dense.limit == sparse.limit == limit
    assert set(sparse.query.values) == {1.0}


@pytest.mark.qdrant
def test_search_corpus(collection):
    documents = [
        {"document_id": str(uuid4()), "pages": [{"text": text, "section": "Abstract"}]}
        for text in CORPUS
    ]
    with TestClient(app) as client:
        assert search(client, QUESTION, 5) == []
        response = client.post("/index", json={"documents": documents})
        assert all(result["status"] == "indexed" for result in response.json()["results"])
        for mode, query, expected in [
            ("sparse", "Dapagliflozin", DRUG),
            ("dense", "Why do people have heart attacks?", HEART),
        ]:
            for retrieval in (mode, "hybrid"):
                chunks = search(client, query, 1, retrieval=retrieval, rerank=False)
                assert chunks[0]["text"] == expected
        assert search(client, "the", 1, retrieval="sparse") == []
        fused = search(client, QUESTION, 20, rerank=False)
        rank = [chunk["text"] for chunk in fused].index(ANTIDOTE) + 1
        assert rank > 5
        ranked = search(client, QUESTION, 5)
        assert len(ranked) == 5
        assert ranked[0] == {
            "document_id": documents[0]["document_id"],
            "chunk_index": 0,
            "text": ANTIDOTE,
            "page": None,
            "section": "Abstract",
            "score": pytest.approx(next(get_reranker().rerank(QUESTION, [ANTIDOTE])), abs=0.001),
        }
        assert get_reranker() is get_reranker()
        assert len(search(client, QUESTION, len(CORPUS))) == len(CORPUS)
        print(f"Naloxone rank {rank} -> 1; score {fused[rank - 1]['score']} -> {ranked[0]['score']}")
        measure_latency(client)


def measure_latency(client):
    timings = {False: [], True: []}
    for _ in range(5):
        for rerank, samples in timings.items():
            start = perf_counter()
            chunks = search(client, QUESTION, 5, rerank=rerank)
            samples.append(round((perf_counter() - start) * 1000, 2))
            assert len(chunks) == 5
            assert (chunks[0]["text"] == ANTIDOTE) == rerank
    for rerank, samples in timings.items():
        print(f"rerank={rerank}: {samples} ms, median {median(samples)} ms")
