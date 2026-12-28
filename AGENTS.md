# MedNexus — agent instructions

Read `docs/PLAN.md` (scope) and `docs/adr/` (decisions) first.

Agents write all code and tests, including Python and eval. ADR 0006 replaces per-task lessons. Use `docs/GLOSSARY.md` for domain terms and `docs/api-contract.md` for service boundaries. Use live integrations in the app; fakes belong only in tests.

**Every task and batch:** apply the [faculty-project acceptance bar](docs/agents/implementation.md#acceptance-bar) and [dispatch budget](docs/agents/orchestration.md#recovery-loop), including on resume.

Before writing, testing, refactoring, reviewing or teaching code (including snippets and quick explanations), apply the [programming principles](docs/agents/implementation.md#programming-principles).

- **Orchestrate / run the next N tasks:** follow [orchestration](docs/agents/orchestration.md). Only the parent dispatches children or changes GitHub state. See [issue tracker](docs/agents/issue-tracker.md).
- **Implement or test one assignment:** read [implementation](docs/agents/implementation.md). Commit only your work on the assigned branch. Never include human work in progress.
- **Review a batch:** follow [review](docs/agents/review.md). **Combine, verify or land it:** follow [integration](docs/agents/integration.md). Require explicit human approval before merging to main or closing delivered issues.
- **Teach or walk through code on request:** read [teaching](docs/agents/teaching.md) and [implementation](docs/agents/implementation.md). Teaching is separate from delivery.
