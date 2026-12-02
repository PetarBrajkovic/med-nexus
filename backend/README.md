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
