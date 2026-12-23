import os
from threading import Lock
from uuid import UUID, uuid5

from qdrant_client import QdrantClient, models

from .embeddings import ChunkEmbedding


class IncompatibleCollection(Exception):
    pass


def document_filter(document_id: UUID) -> models.Filter:
    return models.Filter(must=[
        models.FieldCondition(key="document_id", match=models.MatchValue(value=str(document_id)))
    ])


class ChunkStore:
    def __init__(self):
        self.write_lock = Lock()
        self.url = os.getenv("QDRANT_URL", "http://127.0.0.1:6333").rstrip("/")
        self.name = os.getenv("QDRANT_COLLECTION", "mednexus")
        self.client = QdrantClient(url=self.url, trust_env=False, check_compatibility=False)

    def ensure_collection(self):
        with self.write_lock:
            self._ensure_collection()

    def _ensure_collection(self):
        if not self.client.collection_exists(self.name):
            self.client.create_collection(
                self.name,
                vectors_config={
                    "dense": models.VectorParams(size=384, distance=models.Distance.COSINE)
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
        info = self.client.get_collection(self.name)
        params = info.config.params
        dense = params.vectors.get("dense") if isinstance(params.vectors, dict) else None
        sparse = (params.sparse_vectors or {}).get("sparse")
        index = info.payload_schema.get("document_id")
        if (
            dense is None
            or dense.size != 384
            or dense.distance != models.Distance.COSINE
            or sparse is None
            or sparse.modifier != models.Modifier.IDF
            or (index is not None and index.data_type != models.PayloadSchemaType.KEYWORD)
        ):
            raise IncompatibleCollection(self.name)
        if index is None:
            self.client.create_payload_index(
                self.name, "document_id", models.PayloadSchemaType.KEYWORD, wait=True
            )

    def query(
        self, vectors: dict[str, list[float] | models.SparseVector], limit: int
    ) -> list[models.ScoredPoint]:
        if len(vectors) == 1:
            name, vector = next(iter(vectors.items()))
            return self.client.query_points(
                self.name, query=vector, using=name, limit=limit, with_payload=True
            ).points

        prefetch = [
            models.Prefetch(query=vector, using=name, limit=limit)
            for name, vector in vectors.items()
        ]
        return self.client.query_points(
            self.name,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=limit,
            with_payload=True,
        ).points

    def replace(self, document_id: UUID, chunks: list[dict], vectors: list[ChunkEmbedding]):
        points = [
            models.PointStruct(
                id=str(uuid5(document_id, str(index))),
                vector={"dense": vector.dense, "sparse": vector.sparse},
                payload={**chunk, "chunk_index": index},
            )
            for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
        ]
        obsolete = document_filter(document_id)
        obsolete.must_not = [models.HasIdCondition(has_id=[p.id for p in points])]
        with self.write_lock:
            self.client.upsert(self.name, points, wait=True)
            self.client.delete(self.name, obsolete, wait=True)

    def delete(self, document_id: UUID):
        with self.write_lock:
            self.client.delete(self.name, document_filter(document_id), wait=True)
