# Batch 005 — Browser evidence search

#63 `4d661a344840807a70533533d8bcfaff2e8e6b84` on base
`994b6d0bbb63bd0ce465157f6d2c08479543f7f5`. #54 awaits #63 and a live
PubMed setup. No other issues included.

## Read and run

1. `frontend/src/App.tsx` registers `/search`. `SearchPage.tsx` owns a single
   request at a time. Loading replaces old evidence, errors leave none, and
   navigation aborts pending work. The disclaimer stays beside the question.
2. `frontend/src/search.ts` posts the question and a fixed eight-result limit
   to Rust, checks response shape and propagates standard API errors. See
   `backend/README.md` for the public contract. The UI preserves passage order,
   renders plain text with whitespace and links only matching PubMed URLs.
3. `frontend/src/SearchPage.test.tsx` covers evidence, failure and cancellation.
   From `frontend/` run `npm ci`, `npm test`, then `npm run build`.

Follow the Python and backend READMEs with disposable Qdrant and MySQL stores.
Start Python with `python -m app`, point Rust at it with `PYTHON_URL`, and run
`cargo run --locked` from `backend/`. Visit `/search` directly on Rust, refresh,
and ask a public literature question. Repeat after stopping only test Python.

## Verification

- Frontend: 29 tests passed; typecheck and production build passed. Rust locked
  build and Python pip check passed. No Rust or Python source changes.
- Edge on Rust 13105 with Python 18105, MySQL 8.4.11 on 13305 and Qdrant on
  16533: direct navigation, refresh and round trip via `/import` worked. The
  browser POST returned 200 and the empty state on an empty collection. With
  Python stopped it displayed the 502 `ai_unavailable` message without evidence;
  Rust stayed available. Disposable services stopped and test database removed.
- Nonempty results are covered by component tests only in this batch. Live
  PubMedQA import, retrieval and recovery belong to #54; set `NCBI_EMAIL`
  before launching Python for that check.

## Review correction

#63 `69f9acc` labels both populated and empty results with the submitted
question, even if the draft changes while waiting. Both regression cases and
the full frontend suite passed. Rebuilt and repeated the Edge checks above,
including editing the field after an empty response. The tab title is still
shared with the service status page.
