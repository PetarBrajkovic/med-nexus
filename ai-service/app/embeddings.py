from copy import deepcopy
from dataclasses import dataclass
from threading import Lock

from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client.models import SparseVector


@dataclass(frozen=True)
class ChunkEmbedding:
    dense: list[float]
    sparse: SparseVector


class _Models:
    def __init__(self):
        self.dense = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        self.sparse = SparseTextEmbedding(model_name="Qdrant/bm25")
        self.tokenizer = deepcopy(self.dense.model.tokenizer)
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()


_models: _Models | None = None
_load_lock = Lock()


def get_models() -> _Models:
    global _models
    with _load_lock:
        if _models is None:
            _models = _Models()
        return _models


def embed_chunks(chunks: list[str]) -> list[ChunkEmbedding]:
    models = get_models()
    dense = models.dense.embed(chunks)
    sparse = models.sparse.embed(chunks)
    return [
        ChunkEmbedding(
            dense=vector.tolist(),
            sparse=SparseVector(indices=bm25.indices.tolist(), values=bm25.values.tolist()),
        )
        for vector, bm25 in zip(dense, sparse, strict=True)
    ]
