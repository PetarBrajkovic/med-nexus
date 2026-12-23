# Implementation and walkthrough

## Writing code and tests

- Prefer readable code the human can explain over cleverness or fewer lines.
- Start with a concrete implementation of the current task. Leave future features for their own tasks.
- Extract an abstraction when it removes real duplication or hides complexity the caller would otherwise handle.
- When simplifying, preserve behavior and test coverage.
- No code comments (including doc comments) unless the human asks for one. Explanations belong in the lesson and the walkthrough, not in the code.

## One assignment

Confirm the assigned worktree, branch, base SHA, issue, ownership and acceptance checks. Read the ticket and relevant callers before editing. Report a conflicting contract or need for another worker's files to the parent rather than expanding scope. Never dispatch children or update shared planning documents, GitHub or main.

Run the ticket checks, inspect the diff and stage only owned paths. Commit on the assigned branch. Return SHA, changed paths, acceptance evidence with commands and outcomes, skipped checks, demo steps, design trade-offs and remaining risks. If blocked, preserve work and report the exact failure. The parent owns integration and the batch handoff.
