# MedNexus after S1 — proposed GitHub backlog

Draft only, based on main `b1a72a8`, [map #7](https://github.com/PetarBrajkovic/med-nexus/issues/7), #13–18 and #55–59. S1 has zero open issues; its milestone is still open. The next expected handoff is 008. Numbers below are forecasts, not reservations. A failed smoke check can add a repair batch, as happened in 006–007.

## How to run a session

The human manually starts the parent with `openai-codex/gpt-6.3-astra` at medium. Opening request:

> Orchestrate the next batch from GitHub.

Before relying on this short request, set the child default in `docs/agents/orchestration.md` to `openai-codex/gpt-6.2-sol` at medium for every worker, retry and fresh reviewer. No substitutions. This draft does not change the active defaults. #13 chooses the separate local Ollama model used by MedNexus.

One parent handles GitHub, selection, separate worktrees, integration, evidence and `docs/batches/NNN-*.md`. Each bullet is **one issue → one worker**, including tests. Same batch means eligible to overlap, not required to overlap. Maximum three workers, plus a new reviewer after integration. Recheck native blockers, claims, comments, shared files, ports, stores and GPU before dispatch. Serialize competing work. No nested delegation. Use the repo recovery limit and explicit candidate approval per `docs/agents/`. Resolve unrelated working-tree changes with the owner before delivery; never stash them automatically.

## Publication proposal

- Keep #7 as map and #55–59 as refinement tickets, not five giant implementation assignments. Preserve their existing blockers. After approval, add the roadmap to #7. Planning and issue creation can happen now. Proposed split: agree the browser contract and publish S2 children under #7; keep P13 blocked by #13, P14 by P13 and W2 by the completed integrations. R22 and F4 can start once the contract is agreed and #7 explicitly activates them independently of #55. Keep the existing refinement chain unless separately approved. Use milestone `S2: answer slice`, `wayfinder:task`, backlog and applicable track labels. Check available labels before filing. Link native blockers using actual issue IDs. Replace the map's S1 dispatch section only when switching milestones; preserve its history.
- Each GitHub body follows #49 or #54: role, exclusive paths, goal, interface, testable checklist, checks and references. Set model/effort once in the dispatch instructions and repeat in each brief. Do not pre-assign workers. Publish later tickets just before each milestone under ADR 0006, after checking paths against landed code. Do not close milestones or tickets as a side effect of planning.
- #18 remains human-assisted: confirm the 3060 Ti and driver, benchmark the same warm ~3k-token prompt on all four listed models, record prompt/generation speeds and GPU residency. #13 records model tag(s), quantization, context and chunk budget. If hardware is unavailable, ask before changing the benchmark plan. An alternative is to activate the S1-only evaluation work below with explicit approval; do not silently skip blockers.

## S2 — cited answers (#55), detailed ticket drafts

Proposed browser contract for #55 approval: `POST /api/answer` takes the question, not eval switches. Return the answer, findings, enriched original passages and abstention per `docs/api-contract.md`. Freeze the browser JSON examples and errors in #55 before parallel work. Use a provisional configurable cutoff until evaluation; do not claim calibration yet.

### 008 — foundations after contract approval; P13 also requires #13

- **P13 · Python runtime — connect local Ollama and expose health.** Own `ai-service/app/{ollama,main,schemas}.py`, runtime settings/dependencies and corresponding tests. Define typed `/answer` models and a bounded generation interface per #13. Check selected model readiness, timeout, malformed response and offline behavior. Verify real generation and that search remains usable during an Ollama outage. No answer route yet.
- **R22 · Rust API — serve enriched answers.** Own `backend/src/{answer,routes,lib,error}.rs`, `backend/src/python/`, necessary DB reads and Rust tests. Use a per-call 180 s deadline, not a global timeout increase. Resolve IDs to titles, PMIDs and links without reordering markers or altering quotes. Test answered, abstained, invalid evidence, timeout and upstream errors with wiremock. Browser input cannot turn retrieval off or enable evaluation flags.
- **F4 · Solid — render an answer and its sources.** Own `frontend/src/AnswerPanel.tsx`, component styles, types and component tests only. Render direct answer, findings, numbered references, original passage, location, score and link where available. Test repeated references, no invented links, abstention without stale evidence, accessible navigation and persistent decision-support disclaimer. No fixture route or app-shell edits.

### 009 — two workers, after approved foundations

- **P14 · Python generation — implement `/answer`** (P13). Own `ai-service/app/{answer,main,schemas}.py` and answer tests. Reuse hybrid search and reranking; abstain before generation for empty/weak evidence. Budget numbered passages and make one local call for a supported query. Validate references against supplied chunks; build quotes from originals, never model text. Reject malformed or unsupported references safely. Test threshold boundaries, no-call abstention, `use_retrieval=false`, `decision=true`, model failure and valid numbered findings. Run a live local check.
- **F5 · Solid integration — ask from the live app** (R22, F4). Own `frontend/src/` answer client, page, navigation and related tests. Call Rust only. Check pending state, duplicate submissions, timeout, retry, stale responses, abstention and preserved search. Use isolated test responses only in tests. Real full-stack proof belongs to W2.

### 010 — one independent verifier

- **W2 · Wiring — prove cited answers in the browser** (P14, R22, F5). Own `scripts/s2-smoke/` and README runbook only. Start disposable services including Ollama, import known abstracts, ask a supported question, compare each displayed quote and ID to retrieved originals, follow a source, demonstrate abstention and an Ollama outage with search still working. Restore services, record latency, model, commands and outcomes. Report product defects separately. No passing gate with missing live checks.

Each ticket runs its affected suite: Python pytest, Rust fmt/clippy/tests, Solid tests/build. Integration repeats affected checks together. Reference #13, #49, #54, ADR 0002 and the service contract. **Cutoff: usable cited-answer demo, not the complete app.**

## Later waves — provisional issues, not dispatch briefs

Each section starts after its predecessor's live gate and refinement ticket, except evaluation as noted. Arrows in parentheses name direct prerequisites. Separate shared router, migration, manifest and navigation edits by wave.

### S3: PDF upload (#56)

Decide page/section boundaries versus fixed windows on representative permitted PDFs; confirm abstracts skip summarization. State explicitly that uploads enter the shared library (#14), not private storage. No patient data or OCR.

**011**
- **P15 · Extraction** — pypdf `/pdf/extract`, page provenance, unreadable and image-only failures.
- **R23 · Storage** — bounded multipart upload, safe UUID file paths, pending row, job and section-summary migration; verify cleanup on failure.
- **F6 · Upload form** — file validation, shared-library warning, progress and failure components.

**012**
- **P16 · Summaries** (P15, P13) — bounded hierarchical `/summarize`; preserve page/section provenance through indexing, never cite summaries.
- **R24 · Ingest** (R23, P15) — Rust worker drives extraction, indexing and summarization per contract, persists summaries and exposes status/readback. Verify restart/retry without duplicate points.
- **F7 · Upload page** (F6, R23) — live upload, poll, retry and summary display against agreed API.

**013**
- **W3 · Verification** (P16, R24, F7) — upload a multipage PDF, verify original page citations and saved summary after restart; reject unreadable input cleanly.

### S4: auth (#57)

**014**
- **R25 · Identity** — users, attribution FKs, Argon2, case-insensitive email, first-admin seed, registration and credential checks.
- **P17 · Index deletion** — idempotent Qdrant document deletion with isolation tests.
- **F8 · Account forms** — login/register components and validation, no credential storage.

**015**
- **R26 · Sessions and access** (R25) — tower-sessions/MySQL, login/logout/me, rotation, rolling expiry, role lookup, Origin checks and route guards. Verify 401/403, multipart and attribution.
- **F9 · Session UI** (F8) — live login, logout, session restoration, redirects and role-aware navigation.

**016**
- **R27 · Administration** (R26, P17) — promotion and admin-only deletion across MySQL, files and Qdrant, with recoverable partial failures.
- **F10 · Admin page** (F9) — promotion and deletion controls, confirmation and failure feedback.

**017**
- **W4 · Verification** (R27, F10) — two accounts, shared evidence, rejected cross-origin writes, immediate role changes, logout and deletion across stores.

### S5: history + audit (#58)

**018**
- **R28 · History** — own history migration, repository and owner-only snapshot/list/read/delete API; verify cross-user denial.
- **R29 · Audit store** — separate migration and isolated append/read module, no FKs or shared router edits. Test retention and exclusion of credentials and question text. Preallocate migration versions and isolate DBs; serialize if module registration overlaps.
- **F11 · History UI** — list, reopen immutable evidence snapshots and delete own entries.

**019**
- **R30 · Event wiring** (R28, R29) — persist search/answer history, record agreed events including failed logins and admin actions, expose admin-only audit reads.
- **F12 · Audit UI** (F11, R29) — admin log and navigation, access-denied behavior.

**020**
- **W5 · Verification** (R30, F12) — verify owner isolation, snapshot after source deletion, retained audit after history deletion and no sensitive audit payloads. **Cutoff: complete core application.**

### Evaluation (#59, #17) — separate milestone

**021** (can move ahead of S2 with a map change; requires S1 only)
- **E01 · Dataset** — seeded PubMedQA tune/report manifests, 100 held-out golds per split, reproducible IDs.
- **E02 · Retrieval scoring** — test document rank collapse, Recall@1/3/5/10, MRR and missing gold on known examples.
- **E03 · Run storage** — versioned config, raw JSONL, metrics, resumable writes and duplicate protection.

**022**
- **E04 · Corpus** (E01) — build isolated import manifest with ten neighbors per seed; remove all held-out golds even if reintroduced as neighbors. Use real Rust import, verify actual contents and freeze corpus IDs.
- **E05 · Retrieval runner** (E02, E03) — Python `/search` ablations, read-only UUID→PMID lookup, exclude held-outs from retrieval scores.
- **E06 · Answer runner** (E03, W2) — paired RAG/no-RAG decisions, fixed seed and temperature, accuracy both ways, macro-F1, abstention and seeded manual-label CSV.

**023**
- **E07 · Experiments** (E04–06) — tune only the abstention threshold on tune data, freeze settings, run report split and preserve reproducible results. One hardware owner.
- **E08 · Statistics** (E02, E03, E06) — offline paired bootstrap intervals, McNemar comparisons and table generation tested against known data.

**024**
- **E09 · Evidence report** (E07, E08, human labels) — score ~50 manually reviewed answers by finding, regenerate tables from saved runs, document limitations including title overlap and imperfect negative examples. No LLM judge. Review redistribution permissions before committing artifacts. **Cutoff: thesis evidence ready.**

**025 — final reproducibility gate** (W5, E09)
- **W6 · Release verification** — clean Windows setup, demo script, full regression and reproducible evaluation tables; record system versions, timings, limitations and remaining risks. **Cutoff: software and evaluation complete; thesis prose follows separately.**

Not assumed: streaming, PMC OA expansion, licensed guidelines or Docker Compose. Revisit explicitly rather than silently adding them to the release gate.
