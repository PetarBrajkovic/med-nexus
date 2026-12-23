import asyncio
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .pubmed import InvalidInput, PubmedClient, PubmedUnavailable
from .schemas import (
    FetchRequest,
    FetchResponse,
    HealthResponse,
    ResolveRequest,
    ResolveResponse,
)

logger = logging.getLogger("mednexus")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
        app.state.pubmed = PubmedClient(client)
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
async def unavailable(request: Request, exc: PubmedUnavailable):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.post("/pubmed/resolve")
async def resolve(body: ResolveRequest, request: Request) -> ResolveResponse:
    pmids = await request.app.state.pubmed.resolve(body.root)
    return ResolveResponse(pmids=pmids)


@app.post("/pubmed/fetch")
async def fetch(body: FetchRequest, request: Request) -> FetchResponse:
    return await request.app.state.pubmed.fetch(body.pmids)


async def reachable(client: httpx.AsyncClient, url: str) -> bool:
    try:
        async with asyncio.timeout(1):
            async with client.stream("GET", url) as response:
                return response.is_success
    except (TimeoutError, httpx.RequestError):
        return False


@app.get("/health")
async def health() -> HealthResponse:
    async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
        qdrant, ollama = await asyncio.gather(
            reachable(client, "http://127.0.0.1:6333/healthz"),
            reachable(client, "http://127.0.0.1:11434/api/version"),
        )
    return HealthResponse(status="ok", qdrant=qdrant, ollama=ollama)
