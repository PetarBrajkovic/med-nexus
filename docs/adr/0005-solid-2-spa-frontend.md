<!-- Resolved in https://github.com/PetarBrajkovic/med-nexus/issues/61 -->
# Solid 2.0 single-page frontend, built with Vite

The frontend is a **Solid 2.0** single-page app (TypeScript, Solid Router 2.0) built with **Vite** (`@solidjs/vite-plugin`) into `frontend/dist`, which the Rust backend serves same-origin with an SPA fallback (any non-`/api` path without a file gets `index.html`). In development Vite's dev server proxies `/api` to Rust. Solid 2.0 was a Release Candidate when chosen: the API is frozen, and the risk is accepted because the UI is a thin demo and the upgrade to stable is expected to be small. Tests use Vitest + Solid Testing Library.

## Considered options

- **Plain TypeScript, `tsc`, no framework, no bundler** (the earlier plan). Dropped: the author wants to learn Solid, and the S4–S5 pages (login, history, admin) share state that a component framework handles better.
- **Solid 1.9 (stable).** Same setup with older APIs; dropped in favour of the 2.0 APIs the project would otherwise have to migrate to.
- **Multi-page app** (one small Solid app per HTML entry, no router, no Rust change). Fewer new dependencies, but every page would reload the current user and duplicate the layout.

## Consequences

- The frontend needs Node + npm (Vite, Vitest) at build time; Rust still serves only static files.
- Security stays server-side (ADR 0003): hiding admin pages in the client is cosmetic, every `/api` route enforces its role.
