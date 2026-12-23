import asyncio

import httpx
from fastapi import FastAPI

from .schemas import HealthResponse

app = FastAPI(title="MedNexus AI")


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
