# Batch 008 · S2 plan 008 · Answer boundaries

Base `ac81d54cfc71e0dbc46a3257001d97ce19d1fb2b`. All three assignments included:
#67 `5f05790`, #68 `024a37b`, #69 `c800db8`. No other issues included.

## Follow one answer

1. `ai-service/app/ollama.py`, `main.py` and `schemas.py`: `/health` checks the exact installed tag separately from Ollama reachability. This does not prove the runner is warm. The client requests `medgemma2:e4b-q4_K_M`, 4096 context, 512 output, seed 42, temperature zero, thinking off. Its 150 s deadline leaves time inside Rust's 180 s answer deadline, not a guarantee for slow retrieval.
2. `backend/src/answer.rs` and `python/{mod,contract}.rs`: the browser supplies only `question`. Rust requests retrieval and eight candidates, checks references and enriches citations in one database lookup. Missing cited documents fail the response rather than silently changing what a marker means. Other calls retain 60 s. See the [shared examples](https://github.com/PetarBrajkovic/med-nexus/issues/68#issuecomment-8151551013).
3. `frontend/src/answer.ts` and `AnswerPanel.tsx`: markers identify citations; document UUID plus chunk index identifies the original passage. The panel focuses evidence on activation and separates weak evidence from request errors. It does not fetch data.

## Reproduce and check

Use the Windows prerequisites and isolated stores in [the S1 runbook](../s1-smoke.md), with local Ollama serving the #13 tag. In `ai-service`, install requirements into a fresh venv, set `QDRANT_TEST_URL` to disposable Qdrant, then run `python -m pytest -q` (96 passed). Run `python -m app` with `QDRANT_URL` pointing there and inspect `/health` for `ollama_model_ready`. The worker also generated a synthetic sleep-trial sentence locally in 0.62 s; this is not a quality or latency benchmark. One earlier worker search test returned 503; two repeats and integration passed.

In `backend` use `SQLX_OFFLINE=true` and a disposable `DATABASE_URL` with [test grants](../../backend/README.md). `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo build --locked` and `cargo test --locked` passed (68 tests). For answered and abstained examples run `cargo test --test http answer_` (wiremock). In `frontend`, `npm ci`, `npm test` (35 passed) and `npm run build` including type checking passed. The worker checked Tab/Enter on repeated references in an isolated Edge render.

Integration used the S1 stack helpers with disposable MySQL and Qdrant. Rust served HTML, both health endpoints reported ready, empty search returned 200 and an evaluation switch returned 422 `bad_request`. A valid question currently returns 422 `ai_rejected` because Python `/answer` is not registered. Test processes and stores were removed.

**Not yet end to end:** #70 owns passage budgeting, generation, grounding and the Python route; #71 owns live Solid requests and navigation. #72 verifies the browser path, abstention and recovery. No live cited answer or accuracy claim in this batch.

## Review corrections

The initial review blocked on uncited findings and incomplete contract examples. #68 `9a32b9a` rejects empty finding references with 502 before any lookup. #67 `26c9bb9` aligns the health and answer examples in `docs/api-contract.md` with the wire format and checks them without repairing their data. Rust fmt, Clippy, build, all 68 Rust and 96 Python tests and the isolated live checks passed again; frontend was unchanged.

The second review cleared both original findings. #69 `94bcb5b` fixes link rendering on browsers without `URL.parse`; the frontend rerun passed 38 tests and the production build. The regression simulates the missing API in jsdom.

With explicit authorization for another correction, #68 `13ce4e9` addressed the [two remaining findings](https://github.com/PetarBrajkovic/med-nexus/issues/68#issuecomment-8151947663). The question must be a JSON object; a positional array returned 422 `bad_request` on the live stack and made no upstream request in the Wiremock test. Omitting `answer` now fails with 502 `ai_invalid_response` instead of becoming an abstention; an explicit null remains valid for abstention. Run `cargo test --test http answer_` to see both regressions.

After the next review, the owner authorized #68 `bb46c78`. Rust now requires objects for the upstream answer and its individual findings, citations and chunks, without changing search decoding. Wiremock regressions verify that positional arrays and blank finding text return 502 `ai_invalid_response`, while explicit-null abstentions still succeed.

Final combined rerun: 205 passed (71 Rust, 96 Python, 38 Solid), Rust fmt, Clippy, locked build, frontend type check and production build passed. The isolated health, HTML, search and rejection checks passed again and disposable stores were removed.
