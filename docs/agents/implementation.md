# Implementation and walkthrough

## Acceptance bar

Build a working faculty-project demo, not exhaustive production hardening. Before dispatch, pin the ticket’s explicit requirements, one representative success, common failures, relevant boundaries and required checks. Use the same bar when drafting tickets, implementing and reviewing. Broad wording like “malformed PDF” calls for representative cases, not every encoding or possible corruption. Prefer a documented supported subset and clear errors over building another parser.

Block only for a demonstrable unmet requirement on supported inputs, a failed or missing required check, a real regression, or a credible material security, privacy, data-loss or evidence-integrity risk. Never waive explicit safety requirements. Give the criterion, evidence and impact. Record rare variants, speculative risks, polish and future integration needs as non-blocking limitations in the handoff. Do not silently expand scope, weaken tests or file a ticket for every suggestion.

## Programming principles

Use these defaults across languages. They draw on Jonathan Blow’s [data-oriented design](https://www.youtube.com/watch?v=ZHqFrNyLlpA) and Casey Muratori’s [semantic compression](https://caseymuratori.com/blog_0015).

1. **Start with one real case.** Identify the input, required output and constraints. Write the simplest complete path that meets them, including failure handling. Leave hypothetical extensions for later.
2. **Organize around the work.** Choose data by what operations read and change together. Prefer plain records, functions and composition over modeling every noun as a class. Make ownership, mutation, I/O and execution order easy to trace.
3. **Compress shared decisions.** Let similar code coexist while you learn what varies. Extract the rule that must change in sync, not lines that merely look alike. Keep each case’s unique behavior visible at the call site.
4. **Make abstractions earn their place.** For a few known cases, start with a branch or match. Use a class, trait or interface when it protects an invariant, isolates a real dependency or handles actual variation. Keep useful existing boundaries. Replacing every method with a free function is not the goal.
5. **Account for cost.** Look for repeated queries, copies, allocations and per-item calls where a batch would work. Choose layout for the access pattern. Measure representative workloads before claiming a speedup; label unmeasured expectations as hypotheses.

**Check before delivery or review:** Trace one case from input to result. For each new layer, name what callers no longer need to know or what error it prevents. Simplify layers without a concrete benefit. Reviewers should point to a specific cost or risk, not flag syntax alone.

**When teaching:** Start with the concrete operation. Let the learner predict what data changes. When introducing an abstraction, show the repetition, failure or cost that motivates it and what the simpler alternative would do. For a quick answer, use just the relevant trade-off.

## Writing code and tests

- Prefer readable code the human can explain over cleverness or fewer lines.
- When simplifying, preserve behavior and test coverage.
- No code comments (including doc comments) unless the human asks for one. Explanations belong in the lesson and the walkthrough, not in the code.

## One assignment

Confirm the assigned worktree, branch, base SHA, issue, ownership and acceptance checks. Read the ticket and relevant callers before editing. Report a conflicting contract or need for another worker's files to the parent rather than expanding scope. Never dispatch children or update shared planning documents, GitHub or main.

Run only the assigned ticket checks, inspect the diff and stage only owned paths. Commit on the assigned branch. Return SHA, changed paths, acceptance evidence with commands and outcomes, skipped checks, demo steps, design trade-offs and remaining risks. If blocked, preserve work and report the exact failure. The parent owns integration and the batch handoff.
