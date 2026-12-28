import asyncio
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, StrictBool, StrictStr, StringConstraints, ValidationError

OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "medgemma2:e4b-q4_K_M"
CONTEXT_TOKENS = 4096
OUTPUT_TOKENS = 512
INPUT_TOKENS = CONTEXT_TOKENS - OUTPUT_TOKENS
GENERATION_TIMEOUT = 150


class OllamaUnavailable(Exception):
    pass


class _Tag(BaseModel):
    name: StrictStr


class _Catalog(BaseModel):
    models: list[_Tag]


class _Completion(BaseModel):
    model: Literal[MODEL]
    done: StrictBool
    done_reason: StrictStr
    response: Annotated[str, StringConstraints(pattern=r"\S")]
    prompt_eval_count: Annotated[int, Field(strict=True, gt=0, le=INPUT_TOKENS)]


class OllamaClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def model_installed(self) -> bool:
        try:
            async with asyncio.timeout(1):
                response = await self.client.get(f"{OLLAMA_URL}/api/tags", timeout=1)
                response.raise_for_status()
                catalog = _Catalog.model_validate_json(response.content)
        except (TimeoutError, httpx.HTTPError, ValidationError):
            return False
        return any(tag.name == MODEL for tag in catalog.models)

    async def generate(
        self, prompt: str, *, output_format: Literal["json"] | dict | None = None
    ) -> str:
        payload = {
            "model": MODEL,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "truncate": False,
            "shift": False,
            "options": {
                "num_ctx": CONTEXT_TOKENS,
                "num_predict": OUTPUT_TOKENS,
                "temperature": 0,
                "seed": 42,
            },
        }
        if output_format is not None:
            payload["format"] = output_format
        try:
            async with asyncio.timeout(GENERATION_TIMEOUT):
                response = await self.client.post(
                    f"{OLLAMA_URL}/api/generate",
                    json=payload,
                    timeout=httpx.Timeout(GENERATION_TIMEOUT, connect=2),
                )
                response.raise_for_status()
        except (TimeoutError, httpx.TimeoutException):
            raise OllamaUnavailable("Ollama generation timed out") from None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise OllamaUnavailable("Selected Ollama model is not installed") from None
            raise OllamaUnavailable("Ollama rejected generation") from None
        except httpx.RequestError:
            raise OllamaUnavailable("Ollama unreachable") from None

        try:
            completion = _Completion.model_validate_json(response.content)
        except ValidationError:
            raise OllamaUnavailable("Ollama returned no valid complete generation") from None
        if not completion.done or completion.done_reason != "stop":
            raise OllamaUnavailable("Ollama generation did not finish normally")
        return completion.response
