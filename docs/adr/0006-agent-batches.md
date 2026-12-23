# Deliver reviewed batches and teach from working software

ADR 0004 coupled every task to a lesson, a walkthrough and individual approval, with P01–P03 reserved for hand coding. This delayed usable software across the three services. Agents now write all code and tests, including Python and evaluation; the human approves a reviewed batch before it reaches main and studies completed work on demand.

Rust remains the API language for the author's learning goals, with Python for AI. The architecture and thesis scope are unchanged. Preserve the distinction between implementation assistance and the thesis subject.

## Consequences

One orchestrator schedules independent issues inside the current milestone. Each worker owns one deliverable in an isolated worktree. A fresh reviewer checks the combined diff, not just individual reports. A short batch handoff preserves design reasoning for later teaching without making education a delivery gate. Refine later milestones when they approach rather than planning the entire thesis up front.
