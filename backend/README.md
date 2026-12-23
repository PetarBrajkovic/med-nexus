# MedNexus backend

Rust API service (axum + sqlx + MySQL 8.4).

## Database setup (once)

Create a dedicated MySQL user and database (never use `root` for the app). In `mysql -u root -p`:

```sql
CREATE DATABASE mednexus;
CREATE USER 'mednexus'@'localhost' IDENTIFIED BY '<password>';
GRANT ALL PRIVILEGES ON mednexus.* TO 'mednexus'@'localhost';
GRANT ALL PRIVILEGES ON `\_sqlx\_test\_%`.* TO 'mednexus'@'localhost';
```

The last grant lets `#[sqlx::test]` create and drop its per-test databases (`_sqlx_test_<hash>`) and nothing else.

Then copy `.env.example` to `.env` and set:

```text
DATABASE_URL=mysql://mednexus:<password>@localhost:3306/mednexus
```

Migrations in `migrations/` run automatically at startup; already-applied ones are skipped.

## sqlx-cli

```sh
cargo install sqlx-cli --version 0.9.1 --no-default-features --features mysql,rustls
```

- `cargo sqlx prepare` — after changing any `query!`/`query_as!`, refresh `.sqlx/` (needs the database) and commit it.
- `cargo sqlx migrate add <name>` — new migration. Never edit one that has already been applied and shared.
- `cargo sqlx database reset` — drop, recreate and migrate the local database (development only).

## Building without a database

`.sqlx/` holds the cached query metadata, so `cargo build` works offline. Force it with `SQLX_OFFLINE=true`.

## Checks

```sh
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

`cargo test` needs MySQL running and `DATABASE_URL` set: the repository tests run against real, throwaway databases.

## Browser evidence search (#63)

Send `POST /api/search` with `Content-Type: application/json`. Both fields are
required: `query` must contain non-whitespace text and `top_k` must be an integer
from 1 through 20. Extra fields, including `retrieval` and `rerank`, are rejected.

```json
{"query":"metformin gestational diabetes","top_k":8}
```

`200 OK` returns `results` in retrieval order. Each entry is one chunk, so a
single document can appear more than once. Display `text` verbatim as plain text.

```json
{
  "results": [
    {
      "document_id": "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44",
      "title": "Metformin in gestational diabetes",
      "pmid": "12345678",
      "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
      "journal": "Example Journal",
      "year": 2020,
      "text": "The trial compared metformin with insulin.",
      "section": "Abstract",
      "score": 0.87
    }
  ]
}
```

`journal`, `year` and `section` can be `null`. Without a PMID, both `pmid` and
`url` are `null`. Chunks missing their MySQL document are omitted, not replaced.
No matches is a success: `{"results":[]}`.

`422` for invalid input:

```json
{"error":{"code":"bad_request","message":"Invalid request."}}
```

`502` when the AI service returns a server error:

```json
{"error":{"code":"ai_failure","message":"The AI service could not complete the request."}}
```

Other failures use the same envelope: `422` (`ai_rejected`), `502`
(`ai_unavailable`, `ai_invalid_response`), `504` (`ai_timeout`) or `500`
(`internal_error`). Unknown `/api` paths return JSON `404` (`not_found`).
Outside `/api`, browser navigation serves existing files first and falls back
to `index.html` for SPA routes.
