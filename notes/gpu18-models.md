# MedNexus #18 / #13 — compact models for 8 GiB

Compare two recent general models first (about 5.5 GB of downloads). Keep the medical model separate. No local performance or quality claims until measured.

| Exact Ollama tag | Download | Why |
|---|---:|---|
| [granite4.2:3b-q4_K_M](https://ollama.com/library/granite4.2/tags) | 2.2 GB | Text-only baseline; IBM targets RAG and structured JSON. |
| [qwen3.5:4b-q4_K_M](https://ollama.com/library/qwen3.5/tags) | 3.3 GB | Compact general alternative. [Qwen 4](https://ollama.com/library/qwen4/tags) is too large for full GPU residency here. |
| [medgemma2:e4b-q4_K_M](https://ollama.com/library/medgemma2/tags) | 6.6 GB | Optional. [Google](https://developers.google.com/health-ai-developer-foundations/medgemma) specifically trained it to ground answers in supplied references and cite them. Review [HAI-DEF terms](https://developers.google.com/health-ai-developer-foundations/terms) before use. Not clinical validation. |

[Gemma 4 E2B](https://ollama.com/library/gemma4/tags) adds 4.6 GB without testing medical specialization. [MedGemma 1.5 4B](https://ollama.com/library/medgemma1.5/tags) is a 3.3 GB fallback if the latest medical model spills, not a default download.

From the repo root run `python data/gpu18/run.py`. Optional `python data/gpu18/run.py --medical` tests only the third model. This revises the original #18 shortlist. The [local generate API](https://docs.ollama.com/api/generate) replaces CLI verbose output for fixed settings and machine-readable timings. Each model gets one separate warm-up and one timed six-abstract prompt. Compare actual token counts as tokenizers differ. [Context](https://docs.ollama.com/context-length) is 4096 including 512 reserved output tokens. Require 100% GPU in `ps.txt`; Ollama VRAM is not peak whole-card usage. Review the four hazard ratios, intervals, endpoint wording and citations against the prompt. One question cannot establish general quality, abstention or summarization accuracy. Test those separately before final selection. Do not infer a fixed number of BGE chunks from LLM token counts.
