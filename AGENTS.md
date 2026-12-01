# MedNexus — agent instructions

Read `PLAN.md` (scope) and `docs/adr/` (decisions) first.

## Roles

The agent writes the code: `backend/` (Rust), `ai-service/` (Python), `eval/`, and `frontend/` (TypeScript compiled with plain `tsc`, no framework, no bundler). That includes all tests, cleanup, refactoring and optimisation. The human focuses on system design and concepts, not syntax. See ADR 0004.

**Exception:** the human hand-codes Python tasks P01–P03. The agent writes only their tests and reviews and teaches. From P04 on, the agent codes Python too.

## Task loop

Every backlog task runs in three steps:

1. **Lesson first.** Teach the system-design idea behind the task plus any Rust/Python concepts new to the human (use `teaching-philosophy`, terminal-style with inline mermaid). Offer short snippets to try in the gitignored `playground/` when something is new. Update `docs/LEARNING.md` afterwards.
2. **Implement.** Write the code and tests, then run the tests. Do not commit yet.
3. **Walkthrough.** Walk the human through the uncommitted diff: why it's shaped this way, plus any tests worth noting. Commit and close the issue only after the human approves.

Never commit the human's uncommitted work in progress along with your own.

## Code style

No code comments (including doc comments) unless the human asks for one. Explanations belong in the lesson and the walkthrough, not in the code.

## Agent skills

### Issue tracker

Issues live on GitHub (`PetarBrajkovic/med-nexus`), driven by the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: `GLOSSARY.md` + `docs/adr/` at the repo root.
