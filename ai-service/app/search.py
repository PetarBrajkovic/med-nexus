from threading import Lock

from fastembed.rerank.cross_encoder import TextCrossEncoder
from qdrant_client import models

from .embeddings import get_models
from .qdrant import ChunkStore
from .schemas import SearchChunk, SearchRequest, SearchResponse

_reranker: TextCrossEncoder | None = None
_load_lock = Lock()


def get_reranker() -> TextCrossEncoder:
    global _reranker
    with _load_lock:
        if _reranker is None:
            _reranker = TextCrossEncoder(model_name="BAAI/bge-reranker-base")
        return _reranker


def retrieve(store: ChunkStore, body: SearchRequest) -> list[models.ScoredPoint]:
    limit = max(20, body.top_k)
    encoders = get_models()
    vectors = {}
    if body.retrieval in ("dense", "hybrid"):
        vectors["dense"] = next(encoders.dense.query_embed(body.query)).tolist()
    if body.retrieval in ("sparse", "hybrid"):
        bm25 = next(encoders.sparse.query_embed(body.query))
        vectors["sparse"] = models.SparseVector(
            indices=bm25.indices.tolist(), values=bm25.values.tolist()
        )
    return store.query(vectors, limit)


def search(store: ChunkStore, body: SearchRequest) -> SearchResponse:
    store.ensure_collection()
    points = retrieve(store, body)
    if body.rerank and points:
        scores = get_reranker().rerank(body.query, [p.payload["text"] for p in points])
    else:
        scores = (p.score for p in points)
    chunks = [
        SearchChunk(**point.payload, score=score)
        for point, score in zip(points, scores, strict=True)
    ]
    if body.rerank:
        chunks.sort(key=lambda chunk: chunk.score, reverse=True)
    return SearchResponse(chunks=chunks[:body.top_k])
