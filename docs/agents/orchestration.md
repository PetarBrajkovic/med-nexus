# Orchestrate one batch

## Select

1. Confirm permission for child model calls and repository changes. A batch request authorizes only the top-level orchestrator to dispatch workers, replacements and independent reviewers throughout that batch, within the [dispatch budget](#recovery-loop). Planning alone does not authorize dispatch. Confirm a clean, current main with these instructions committed. Record its SHA, existing worktrees and the next unused batch number. Stop on unrelated edits or an outstanding integration; never stash or reset human work.
2. Read #7 and query `gh issue list -m "S1: search slice" --state open --limit 100 --json number,title,body,blockedBy,assignees`. Use the current milestone from #7 when it changes. Check comments for selected issues. Exclude assigned tickets, open blockers and missing prerequisites. Apply explicit IDs or user priorities, then map order. Skip overlapping write sets (including shared routers, manifests, lockfiles and docs) and shared mutable test resources. Report why fewer tasks fit rather than bypassing a dependency. Default to three workers; a requested N caps this batch, not the reviewer.
3. Pin the [acceptance bar](implementation.md#acceptance-bar) in each brief and reuse it for review. Show issue, role, owner paths, model, effort and checks. Recheck availability and claim each with `gh issue edit N --add-assignee @me`. Create sibling worktrees from the same base, e.g. `git worktree add -b batch/001/52 ../mn-001-52 BASE_SHA`. Verify branch and base. Use isolated local configs, ports and disposable test stores; ignored secrets and environments do not follow Git. Never put secrets in prompts or logs.

## Dispatch

Use `openai-codex/gpt-6.3-astra` with `medium` thinking for every role unless overridden for this run or assignment. Check `pi --list-models gpt-6.3-astra` and `pi --help` for the requested settings. Report any unavailable model, effort or permission and stop affected work. Never silently substitute. An already running parent cannot change its own model by launching a child.

Prefer authorized native delegation with explicit cwd and settings. Otherwise use ordinary Pi from each worktree. Roles are task briefs, not installed named profiles. Respect local delegation rules. Example argument layout:

```sh
pi -p --no-session --no-mcp --tools bash \
  --model openai-codex/gpt-6.3-astra --thinking medium "$brief"
```

Launch independent processes concurrently with argument arrays, one literal brief each, no eval. Save separate private logs and exit statuses outside the repo. Monitor existing processes, never relaunch to check progress. Shell access is not a sandbox. Each child starts fresh: give it the issue, role, paths, branch, base, contracts, commands, reporting requirements and relevant instruction path. Forbid recursion, GitHub writes and main changes. Use `docs/agents/implementation.md` for workers and `docs/agents/review.md` for the separate reviewer.

## Collect

Check exits, reports, commit ranges, owned paths and worktree status. Continue independent work, retain successful branches, block dependents and report unresolved problems with resume paths. Release claims for abandoned tasks only after recording their status. Follow [integration](integration.md) with the successful independent subset; explicitly identify anything excluded.

## Recovery loop

**Hard dispatch budget per task or batch, including resumes.** For N selected tickets: N initial workers, at most one corrective worker per ticket, one full independent review and one focused independent recheck (at most 2N + 2 child runs). Replacements, crashes and failed starts count. Record counts, SHAs, checks and unresolved items in the private batch log; summarize in the handoff. Recover counts before resuming. Never reset by renaming, splitting or restarting work. Only an explicit human override increases the budget.

1. The parent triages findings against the [pinned acceptance bar](implementation.md#acceptance-bar). Advisory findings never trigger dispatch. Collect all blockers together. A failed initial worker may use its correction slot before integration; it gets no second slot after review.
2. Without asking permission, dispatch one consolidated correction per affected ticket with a slot left. Preserve its branch. Send only relevant evidence and checks. Rerun affected checks only; reuse unchanged results. Keep logs private and read summaries or failure excerpts, not full transcripts.
3. After the full review, use at most one focused recheck of the combined fixes. No new full review or search for unrelated edge cases. Stop earlier on a repeated failure with no new evidence. Report progress at each gate.
4. At the cap, stop model calls automatically. Record optional work as deferred. For genuine unresolved blockers, preserve branches, record the failure and next check, keep affected issues open and dependents blocked. Present only an independently verified clean subset if available; otherwise report blocked, never pass by exhaustion. Do not ask for retry decisions or start another batch. The [human approval gate](integration.md) still applies to landing.
