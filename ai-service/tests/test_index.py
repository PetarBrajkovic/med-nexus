from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from qdrant_client import models

from app.chunking import CHUNK_OVERLAP, CHUNK_SIZE
from app.embeddings import get_models
from app.main import app


@pytest.mark.qdrant
def test_startup_creates_hybrid_collection(collection):
    db, name = collection
    with TestClient(app) as client:
        assert client.get("/health").json()["qdrant"] is True
        info = db.get_collection(name)
        dense = info.config.params.vectors["dense"]
        assert dense.size == 384
        assert dense.distance == models.Distance.COSINE
        assert info.config.params.sparse_vectors["sparse"].modifier == models.Modifier.IDF
        assert info.payload_schema["document_id"].data_type == models.PayloadSchemaType.KEYWORD


def document(*pages):
    return {"document_id": str(uuid4()), "pages": list(pages)}


def test_offline_startup_and_index():
    doc = document({"text": "Evidence"})
    with TestClient(app) as client:
        response = client.post("/index", json={"documents": [doc]})
        assert response.status_code == 503
        assert response.json() == {"detail": "Qdrant unavailable"}


@pytest.mark.qdrant
def test_index_mixed_batch_stores_verbatim_chunks_and_both_vectors(collection):
    db, name = collection
    empty = document({"text": ""}, {"text": " \n"})
    first = {"text": " Title\n\nOriginal  abstract. ", "section": "Abstract"}
    second = {"text": "Clinical evidence.", "page": 2}
    doc = document(first, second)
    with TestClient(app) as client:
        response = client.post("/index", json={"documents": [empty, doc]})
        assert response.status_code == 200
        assert response.json() == {"results": [
            {"document_id": empty["document_id"], "status": "failed", "error": "empty text"},
            {"document_id": doc["document_id"], "status": "indexed", "chunk_count": 2},
        ]}
    points, _ = db.scroll(name, with_vectors=True)
    points.sort(key=lambda p: p.payload["chunk_index"])
    assert [p.payload for p in points] == [
        {"document_id": doc["document_id"], "chunk_index": 0, "page": None, **first},
        {"document_id": doc["document_id"], "chunk_index": 1, "section": None, **second},
    ]
    for point in points:
        assert len(point.vector["dense"]) == 384
        assert point.vector["sparse"].indices


@pytest.mark.qdrant
def test_restart_preserves_other_document_and_retry_replaces_long_text(collection):
    db, name = collection
    doc = document({"text": "blood " * 450})
    other = document({"text": "Unrelated evidence"})
    with TestClient(app) as client:
        response = client.post("/index", json={"documents": [doc, other]})
        assert response.json()["results"][0]["chunk_count"] == 2
    with TestClient(app) as client:
        assert db.count(name).count == 3
        doc["pages"] = [{"text": "Replacement"}]
        response = client.post("/index", json={"documents": [doc]})
        assert response.json()["results"][0]["chunk_count"] == 1
    points, _ = db.scroll(name)
    assert sorted(p.payload["text"] for p in points) == ["Replacement", "Unrelated evidence"]


@pytest.mark.qdrant
def test_delete_is_scoped_and_idempotent(collection):
    db, name = collection
    doc = document({"text": "First page"}, {"text": "Second page"})
    other = document({"text": "Preserve me"})
    with TestClient(app) as client:
        response = client.post("/index", json={"documents": [doc, other]})
        assert response.status_code == 200
        assert db.count(name).count == 3
        for _ in range(2):
            response = client.delete(f"/documents/{doc['document_id']}")
            assert response.status_code == 204
            assert response.content == b""
            points, _ = db.scroll(name)
            assert [p.payload["document_id"] for p in points] == [other["document_id"]]


@pytest.mark.qdrant
def test_incompatible_collection_is_not_modified(collection):
    db, name = collection
    db.create_collection(name, vectors_config={
        "dense": models.VectorParams(size=384, distance=models.Distance.DOT),
    })
    with TestClient(app) as client:
        response = client.delete(f"/documents/{uuid4()}")
        assert response.status_code == 503
    info = db.get_collection(name)
    assert info.config.params.vectors["dense"].distance == models.Distance.DOT
    assert "document_id" not in info.payload_schema


@pytest.mark.qdrant
def test_search_returns_overlapping_original_chunks_with_page_provenance(collection):
    first = "blood " * 350 + "fever " * 50 + "cough " * 60
    last = "The safety analysis recorded a persistent rash."
    doc = document(
        {"page": 1, "section": "Methods", "text": first},
        {"page": 2, "section": None, "text": ""},
        {"page": 3, "section": None, "text": last},
    )
    with TestClient(app) as client:
        indexed = client.post("/index", json={"documents": [doc]})
        assert indexed.status_code == 200
        assert indexed.json()["results"][0]["chunk_count"] == 3
        response = client.post("/search", json={"query": "fever blood rash", "top_k": 5})
        assert response.status_code == 200
    chunks = sorted(response.json()["chunks"], key=lambda chunk: chunk["chunk_index"])
    assert [chunk["chunk_index"] for chunk in chunks] == [0, 1, 2]
    assert [chunk["document_id"] for chunk in chunks] == [doc["document_id"]] * 3
    assert [(chunk["page"], chunk["section"]) for chunk in chunks] == [
        (1, "Methods"), (1, "Methods"), (3, None),
    ]
    assert [chunk["text"] for chunk in chunks] == [
        ("blood " * 350 + "fever " * 50).rstrip(), "fever " * 50 + "cough " * 60, last,
    ]
    head, tail = chunks[0]["text"], chunks[1]["text"]
    assert head.split()[-CHUNK_OVERLAP:] == tail.split()[:CHUNK_OVERLAP]
    tokenizer = get_models().tokenizer
    assert all(len(tokenizer.encode(c["text"], add_special_tokens=False).ids) <= CHUNK_SIZE for c in chunks)
