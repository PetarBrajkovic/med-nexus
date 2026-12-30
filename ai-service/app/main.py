import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager, closing
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from qdrant_client.http.exceptions import ApiException

from .answer import answer, score_cutoff
from .indexing import index_document
from .ollama import MODEL, OLLAMA_URL, OllamaClient, OllamaUnavailable
from .pdf import InvalidPdf, extract_upload
from .pubmed import InvalidInput, PubmedClient, PubmedUnavailable
from .qdrant import ChunkStore, IncompatibleCollection
from .schemas import (
    AnswerRequest,
    AnswerResponse,
    FetchRequest,
    FetchResponse,
    HealthResponse,
    IndexRequest,
    IndexResponse,
    PdfExtractResponse,
    ResolveRequest,
    ResolveResponse,
    SearchRequest,
    SearchResponse,
    SummarizeRequest,
    SummarizeResponse,
)
from .search import search
from .summarization import summarize

logger = logging.getLogger("mednexus")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    app.state.answer_cutoff = score_cutoff()
    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
        app.state.pubmed = PubmedClient(client)
        app.state.ollama = OllamaClient(client)
        store = ChunkStore()
        app.state.store = store
        app.state.document_writes = set()
        with closing(store.client):
            try:
                await asyncio.to_thread(store.ensure_collection)
            except ApiException:
                logger.warning("Qdrant unavailable; will retry on the next collection access")
            except IncompatibleCollection:
                logger.error("Incompatible Qdrant collection: %s", store.name)
            yield


app = FastAPI(title="MedNexus AI", lifespan=lifespan)


@app.middleware("http")
async def log_request(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("%s %s 500", request.method, request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)
    logger.info("%s %s %s", request.method, request.url.path, response.status_code)
    return response


@app.exception_handler(InvalidInput)
async def invalid_input(request: Request, exc: InvalidInput):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(PubmedUnavailable)
@app.exception_handler(OllamaUnavailable)
async def unavailable(request: Request, exc: PubmedUnavailable | OllamaUnavailable):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.post("/pubmed/resolve")
async def resolve(body: ResolveRequest, request: Request) -> ResolveResponse:
    pmids = await request.app.state.pubmed.resolve(body.root)
    return ResolveResponse(pmids=pmids)


@app.post("/pubmed/fetch")
async def fetch(body: FetchRequest, request: Request) -> FetchResponse:
    return await request.app.state.pubmed.fetch(body.pmids)


@app.post(
    "/pdf/extract",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "additionalProperties": False,
                    "properties": {"file": {"type": "string", "format": "binary"}},
                },
                "encoding": {"file": {"contentType": "application/pdf"}},
            }},
        },
    },
    responses={422: {"description": "Invalid upload or unreadable PDF"}},
)
async def extract_pdf(request: Request) -> PdfExtractResponse:
    try:
        return await extract_upload(request)
    except InvalidPdf as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


async def reachable(client: httpx.AsyncClient, url: str) -> bool:
    try:
        async with asyncio.timeout(1):
            async with client.stream("GET", url) as response:
                return response.is_success
    except (TimeoutError, httpx.RequestError):
        return False


@app.get("/health")
async def health(request: Request) -> HealthResponse:
    async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
        qdrant, ollama, model_installed = await asyncio.gather(
            reachable(client, f"{request.app.state.store.url}/healthz"),
            reachable(client, f"{OLLAMA_URL}/api/version"),
            request.app.state.ollama.model_installed(),
        )
    return HealthResponse(
        status="ok",
        qdrant=qdrant,
        ollama=ollama,
        ollama_model=MODEL,
        ollama_model_ready=ollama and model_installed,
    )


@app.exception_handler(IncompatibleCollection)
@app.exception_handler(ApiException)
async def qdrant_unavailable(request: Request, exc: ApiException | IncompatibleCollection):
    return JSONResponse({"detail": "Qdrant unavailable"}, status_code=503)


async def run_document_write[T](request: Request, ids: set[UUID], work: Callable[[], T]) -> T:
    active: set[UUID] = request.app.state.document_writes
    if not active.isdisjoint(ids):
        raise HTTPException(status_code=409, detail="A document write is already in progress")

    def release(done: asyncio.Future[T]):
        active.difference_update(ids)
        done.exception()

    finished = asyncio.get_running_loop().run_in_executor(None, work)
    active.update(ids)
    finished.add_done_callback(release)
    return await asyncio.shield(finished)


@app.post("/index", responses={409: {"description": "Document write in progress"}})
async def index(body: IndexRequest, request: Request) -> IndexResponse:
    store = request.app.state.store

    def write_batch():
        store.ensure_collection()
        return IndexResponse(results=[index_document(store, doc) for doc in body.documents])

    ids = {doc.document_id for doc in body.documents}
    return await run_document_write(request, ids, write_batch)


@app.delete(
    "/documents/{document_id}", status_code=204,
    responses={409: {"description": "Document write in progress"}},
)
async def delete_document(document_id: UUID, request: Request):
    store = request.app.state.store

    def delete_points():
        store.ensure_collection()
        store.delete(document_id)

    await run_document_write(request, {document_id}, delete_points)


@app.post("/search")
def search_chunks(body: SearchRequest, request: Request) -> SearchResponse:
    return search(request.app.state.store, body)


@app.post("/answer", response_model_exclude_unset=True)
async def answer_question(body: AnswerRequest, request: Request) -> AnswerResponse:
    state = request.app.state
    return await answer(state.store, state.ollama, body, state.answer_cutoff)


@app.post("/summarize")
async def summarize_document(body: SummarizeRequest, request: Request) -> SummarizeResponse:
    return await summarize(request.app.state.ollama, body)
