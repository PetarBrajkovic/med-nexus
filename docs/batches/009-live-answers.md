# Batch 009 · S2 plan 009 · Live cited answers

Base `ef4c4d4f840f58b3f1da6b7753246c8ffa5197a0`. Included #70 `9a1d3cc` and #71 `942e9e6`. No planned assignments excluded. #72 is the separate Batch 010 browser and recovery gate.

## Follow a question

1. `frontend/src/App.tsx`, `AnswerPage.tsx` and `answer.ts`: `/answer` sends only the question to Rust. Pending requests lock the form, leaving the route cancels the request, and a failed submission leaves the question available for retry. The 195 s browser deadline allows Rust's 180 s deadline to surface first. `AnswerPanel.tsx` renders the result alongside original passages.
2. `backend/src/answer.rs` (unchanged) resolves citation metadata from MySQL. `ai-service/app/main.py` and `answer.py` run hybrid search and reranking, abstain before generation on empty or weak results, then validate a single structured MedGemma response against the numbered passages actually supplied. Invalid output is an upstream failure, not weak evidence. Only Python accepts the no-retrieval and decision evaluation switches.
3. See [answer settings and live example](../../ai-service/README.md#answers). The provisional raw cutoff is `0.0`; equality passes. `answer_tokenizer.py` counts rendered prompts against 3,584 input tokens, skipping whole passages rather than truncating. Marker validation does not establish claim support; calibration and evaluation remain for S6.

## Reproduce

Use the [Windows prerequisites and disposable stores](../s1-smoke.md) with local Ollama serving `medgemma2:e4b-q4_K_M`. In `ai-service` install requirements in a fresh venv, set `QDRANT_TEST_URL` to disposable Qdrant and run `python -m pytest -q` (138 passed). `pip check` passed. In `frontend`, `npm ci`, `npm test` (50 passed) and `npm run build` (type check and production build) passed. In `backend`, `SQLX_OFFLINE=true cargo build --locked` passed; no Rust changes or Rust test rerun.

With Rust serving the built app, ask on an empty store, then import PMID **10808977** and ask **Can tailored interventions increase mammography use among HMO women?** Under **Ask a question**, look for a marker and compare the passages with **Evidence search**. Try **What was the effect of hearing aids on tinnitus severity?** against that single abstract.

Integration used `scripts/s1-smoke/run.py` stack helpers with a temporary driver. The first browser launch failed because Git Bash converted `/answer` to a filesystem path. Excluding that argument from conversion fixed the driver. The empty request abstained, the Rust import indexed one abstract, and Edge received 200 in 5.25 s on the final run with a citation to PMID 10808977. Both displayed quotes matched Python search verbatim. The unrelated question abstained through Rust with both chunks retained. Test processes and stores were removed. This spot check does not cover following the external source, isolated Ollama outage or recovery (#72).

## Review corrections

Review of `4162c97` blocked on underfilled prompts, punctuation-only prose and the misleading abstention heading. #71 `ffcc1c3` now shows **Retrieved evidence** even for model abstentions above cutoff. #70 `78735fc` requires alphanumeric content after marker removal and replaces the byte estimate with the selected local model�s tokenizer. Both suites, frontend build, pip check and the isolated live path passed again as recorded above.

The worker measured six complete passages at 3,502 tokens; the model grouped citation markers and validation returned 503. In the overflow case, seven candidates (4,243 tokens) yielded five complete passages (3,205 tokens) and a cited 200 response. Both packed counts matched Ollama. Strict output rejection can therefore still surface as a request failure. Restart after replacing the model and recheck renderer compatibility and counts after upgrades.
