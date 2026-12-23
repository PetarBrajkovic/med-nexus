from .chunking import chunk_text
from .embeddings import embed_chunks
from .qdrant import ChunkStore
from .schemas import Failed, Indexed, IndexDocument, IndexResult


def index_document(store: ChunkStore, document: IndexDocument) -> IndexResult:
    document_id = document.document_id
    chunks = [
        {
            "document_id": str(document_id),
            "text": text,
            "page": page.page,
            "section": page.section,
        }
        for page in document.pages
        if page.text.strip()
        for text in chunk_text(page.text)
    ]
    if not chunks:
        return Failed(document_id=document_id, status="failed", error="empty text")

    vectors = embed_chunks([chunk["text"] for chunk in chunks])
    store.replace(document_id, chunks, vectors)
    return Indexed(document_id=document_id, status="indexed", chunk_count=len(chunks))
