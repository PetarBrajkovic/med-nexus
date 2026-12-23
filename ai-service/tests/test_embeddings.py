from math import sumprod

from qdrant_client.models import SparseVector

from app.embeddings import embed_chunks, get_models


def test_models_are_reused():
    assert get_models() is get_models()


def test_dense_similarity():
    embeddings = embed_chunks([
        "Metformin lowers blood sugar in patients with type 2 diabetes.",
        "Metformin reduces blood glucose levels in people with diabetes.",
        "The orchestra played a symphony at the concert hall.",
    ])
    anchor, similar, unrelated = [embedding.dense for embedding in embeddings]
    assert all(len(embedding.dense) == 384 for embedding in embeddings)
    assert sumprod(anchor, similar) > sumprod(anchor, unrelated)


def test_bm25_produces_qdrant_sparse_vectors_with_term_weights():
    single, repeated = embed_chunks(["insulin", "insulin insulin"])
    assert isinstance(single.sparse, SparseVector)
    assert len(single.sparse.indices) == len(single.sparse.values) == 1
    assert single.sparse.indices == repeated.sparse.indices
    assert 0 < single.sparse.values[0] < repeated.sparse.values[0]
