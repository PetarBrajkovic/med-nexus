# Implementation and walkthrough

## Writing code and tests

- Prefer readable code the human can explain over cleverness or fewer lines.
- Start with a concrete implementation of the current task. Leave future features for their own tasks.
- Extract an abstraction when it removes real duplication or hides complexity the caller would otherwise handle.
- When simplifying, preserve behavior and test coverage.
- No code comments (including doc comments) unless the human asks for one. Explanations belong in the lesson and the walkthrough, not in the code.

## Walking through the diff

Walk through the uncommitted diff one file at a time. Start with the caller, explain the problem each new abstraction solves, and highlight the tests that protect the behavior. Pause for the human before moving to the next file.
