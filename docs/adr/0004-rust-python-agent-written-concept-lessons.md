<!-- Resolved in https://github.com/PetarBrajkovic/med-nexus/issues/60 -->
# Rust API, Python AI; agent-written code, concept lessons per task

The API service is **Rust** (replacing the original Java 21 + Spring Boot plan) and the AI service stays **Python**; the architecture is otherwise unchanged. Rust was chosen because the author wants to learn it. The code in both services, tests included, is **written by the AI coding agent**. The author's learning focuses on system design and concepts rather than syntax and library APIs: every task opens with a lesson, and the agent's diff is walked through and approved before it is committed. Python is the exception at the start: the author, new to Python, hand-codes P01–P03 (the agent writes their tests), and the agent takes over from P04.

## Considered options

- **Hand-code both services, the agent only reviews and teaches** (the original ADR 0001 for R01–R06). Dropped: writing every test and refactor by hand became tedious and pulled attention onto syntax instead of the design the thesis is about.
- **Java 21 + Spring Boot** for the API service. Dropped in favour of Rust, for the learning goal.

## Consequences

- AI assistance is recorded here only. It is not a topic for the thesis document or the presentations.
- Tasks are sized as one lesson (one system-design idea) rather than one syntax concept.
- Lesson progress is tracked in `docs/LEARNING.md`; hand experiments go in the gitignored `playground/`.
