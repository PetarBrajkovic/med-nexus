# Batch 010 · S2 plan 010 · Browser verification

Base `dac57da781574d2a01349298f0690497e9a315c0`. #72 `c501ff5bf3ae2c8b5d4df27ba15ba6ff85c1fb5b` only; no exclusions or application changes. **External article confirmation pending.**

## Reproduce and trace

Follow the [Windows runbook](../../README.md#s2-browser-smoke-cited-answers-and-ollama-recovery). Start with `scripts/s2-smoke/verify.py` (`checks`, `originals`, `cited_answer`, `unavailable`). Edge drives the Rust-served UI. The verifier compares each quote to Qdrant by document UUID and chunk index, checks citation metadata against MySQL and clicks markers to verify focus. `test_run.py` covers reordered citations, wrong links, altered text, model paths and outage port isolation.

The S1 stack owns disposable processes and stores. `start-ai.ps1` and `start_ai.py` launch real Python with its Ollama URL redirected to a private server on port 21434. Copying the selected model costs temporary disk space but avoids modifying the user's model cache or stopping their server. Ollama 0.40.16, `medgemma2:e4b-q4_K_M` (disposable digest prefix `9f2540124fb2`), 4096 context, 3584 input, 512 output. These are wiring checks, not accuracy or performance estimates. Calibration remains for S6.

## Evidence

Integration: 50 frontend tests, production build, `pip check`, offline locked Rust build, three verifier tests and `git diff --check` passed. Worker also reported 138 Python tests with disposable Qdrant and Rust formatting passed. No Rust database suite rerun. An initial parent invocation used the obsolete filename `run.py`; the documented `verify.py --headed` ran as follows:

- Indexed PMIDs 10808977 and 21645374 in 3.47 s. Supported answer HTTP 200 in 9.55 s. Four verbatim quotes and six marker targets verified; [1] led to chunk 0 of PMID 10808977.
- Edge followed the [source](https://pubmed.ncbi.nlm.nih.gov/10808977/) (canonical URL, HTTP 200 in 0.41 s). PubMed still showed a challenge after 15.44 s. Both worker and integration runs exited 1 on this check alone. Confirm the displayed article title and PMID in a regular browser before completing #72.
- Weak evidence abstained in 1.06 s with four passages, best raw score -10.195 below provisional 0.0. With disposable Ollama stopped, the answer failed with 502 `ai_failure` in 3.11 s without stale evidence; search returned the expected PMID in 1.09 s.
- Restart took 2.11 s. Retrying the retained question returned 200 in 7.82 s with all quote and marker checks repeated successfully. Owned processes, stores and listeners were removed. S3 follows the S2 gate.
