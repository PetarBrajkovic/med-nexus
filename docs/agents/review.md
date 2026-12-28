# Independent batch review

Use a fresh context in the integration worktree. Read only: no edits, commits, delegation or issue changes. Confirm the supplied base and candidate SHAs and inspect `git diff BASE_SHA CANDIDATE_SHA` including new tests. Read the actual tickets, callers, ADRs, [implementation standards](implementation.md#programming-principles) and test evidence.

Check every acceptance item against implementation and tests. Trace cross-service payloads, failures and retries. Look for regressions, unsafe data handling, missing verification, mock behavior in production, duplication and unnecessary complexity. Review the combined behavior even where individual suites pass.

Return the reviewed SHA, pass or block, findings ordered by severity with file:line, impact and a concrete correction, plus coverage gaps and residual risks. Do not claim unrun checks passed. On correction verify the changed range and affected interactions before clearing blockers.
