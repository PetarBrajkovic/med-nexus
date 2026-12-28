import asyncio

import httpx
from tokenizers import AddedToken, Regex, Tokenizer, models, normalizers, pre_tokenizers

from .ollama import MODEL, OLLAMA_URL, OllamaUnavailable

RENDERER_WHITESPACE = (
    " \t\n\v\f\r\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)

_tokenizer: Tokenizer | None = None
_load_lock = asyncio.Lock()


def build_tokenizer(response: httpx.Response) -> Tokenizer:
    try:
        details = response.json()
        info = details["model_info"]
        if (
            details["renderer"] != "gemma4-small"
            or details["template_source"] != "renderer_parser"
            or details["template"] != "{{ .Prompt }}"
            or details.get("system") or details.get("messages")
            or info["tokenizer.ggml.model"] != "gemma4"
            or info["tokenizer.ggml.add_bos_token"] is not True
            or info["tokenizer.ggml.add_space_prefix"] is not False
            or info.get("tokenizer.ggml.add_eos_token", False) is not False
        ):
            raise ValueError("Unexpected answer prompt format")

        tokens = info["tokenizer.ggml.tokens"]
        vocab = {token: index for index, token in enumerate(tokens)}
        types = info["tokenizer.ggml.token_type"]
        merges = [tuple(pair.split(" ")) for pair in info["tokenizer.ggml.merges"]]
        specials = [token for token, kind in zip(tokens, types, strict=True) if kind in (3, 4)]
        if (
            not merges
            or not {"<bos>", "<|turn>", "<turn|>"} <= set(specials)
            or not all(f"<0x{value:02X}>" in vocab for value in range(256))
        ):
            raise ValueError("Missing answer tokenizer data")

        tokenizer = Tokenizer(models.BPE(vocab, merges, byte_fallback=True))
        tokenizer.normalizer = normalizers.Replace(" ", "▁")
        tokenizer.pre_tokenizer = pre_tokenizers.Split(Regex(r"\n+"), "isolated")
        tokenizer.add_special_tokens([AddedToken(token, normalized=False) for token in specials])
    except Exception:
        raise OllamaUnavailable("Ollama returned unsupported answer tokenizer metadata") from None
    return tokenizer


async def get_prompt_tokenizer(client: httpx.AsyncClient) -> Tokenizer:
    global _tokenizer
    async with _load_lock:
        if _tokenizer is None:
            try:
                async with asyncio.timeout(10):
                    response = await client.post(
                        f"{OLLAMA_URL}/api/show", json={"model": MODEL, "verbose": True}, timeout=5,
                    )
                    response.raise_for_status()
            except (TimeoutError, httpx.HTTPError):
                raise OllamaUnavailable("Ollama answer tokenizer unavailable") from None
            _tokenizer = await asyncio.to_thread(build_tokenizer, response)
        return _tokenizer


def prompt_tokens(tokenizer: Tokenizer, prompt: str) -> int:
    user_text = prompt.strip(RENDERER_WHITESPACE)
    rendered = f"<bos><|turn>user\n{user_text}<turn|>\n<|turn>model\n"
    return len(tokenizer.encode(rendered, add_special_tokens=False).ids)
