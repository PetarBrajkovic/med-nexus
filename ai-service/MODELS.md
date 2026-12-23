# Chunking and embedding models

After the [virtual environment setup](README.md), run this from `ai-service/`
in PowerShell to download and exercise both models:

```powershell
.\.venv\Scripts\python -m pytest tests/test_chunking.py tests/test_embeddings.py
```

First use of `chunk_text` or `embed_chunks` loads both FastEmbed models once per
Python process. The first run needs network access to Hugging Face for the
`BAAI/bge-small-en-v1.5` ONNX model and tokenizer, and `Qdrant/bm25` language
files. FastEmbed caches them in `fastembed_cache` under Python's temporary
directory (normally `%TEMP%\fastembed_cache` on Windows). Set
`$env:FASTEMBED_CACHE_PATH` to a writable persistent directory before first
use to avoid downloading again after temporary files are cleared.

`app.chunking.chunk_text(text)` returns original text slices in order. It uses
an untruncated copy of BGE's tokenizer, leaving inference settings intact.
The 400-token target and 50-token overlap exclude special tokens. Both cuts
move back to word boundaries to avoid splitting WordPiece tokens. BGE's
WordPiece tokenizer limits each word to 100 characters before treating it as
one unknown token, so these adjustments still allow forward progress.

`app.embeddings.embed_chunks(chunks)` returns one result per chunk in input
order. `dense` is a 384-dimensional list for cosine search. `sparse` is a
qdrant-client `SparseVector`: FastEmbed's term indices and corresponding BM25
weights converted to Python lists. Configure the collection's sparse field
with `SparseVectorParams(modifier=Modifier.IDF)` so Qdrant applies inverse
document frequency. For search use BM25's `query_embed` (unit weights), not
its document `embed` method.
