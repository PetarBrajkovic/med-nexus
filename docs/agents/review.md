# Independent batch review

Use a fresh context in the integration worktree. Use the [pinned acceptance bar](implementation.md#acceptance-bar). Read only: no edits, commits, delegation or issue changes. Confirm the supplied base and candidate SHAs and inspect `git diff BASE_SHA CANDIDATE_SHA` including new tests. Read the actual tickets, callers, ADRs, [implementation standards](implementation.md#programming-principles) and test evidence.

Check every acceptance item against implementation and tests. Trace cross-service payloads, failures and retries. Look for regressions, unsafe data handling, missing verification, mock behavior in production, duplication and unnecessary complexity. Review the combined behavior even where individual suites pass.

Return the SHA and PASS or BLOCK. Group all blockers in one report, each with criterion, file:line, concrete evidence, impact and smallest correction. Separate optional notes; PASS with limitations when no blocker remains. Do not claim unrun checks passed.

**Correction recheck replaces the full review above.** Inspect only the prior findings, fix range, affected interactions and updated check evidence. Report unresolved blockers and regressions introduced by the fix. Do not reopen accepted areas or broaden the test matrix.
