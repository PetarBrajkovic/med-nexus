# Orchestrate one batch

## Select

1. Confirm permission for child model calls and repository changes. A batch request authorizes only the top-level orchestrator to dispatch workers, replacements and independent reviewers throughout that batch, including repeated corrections. Planning alone does not authorize dispatch. Confirm a clean, current main with these instructions committed. Record its SHA, existing worktrees and the next unused batch number. Stop on unrelated edits or an outstanding integration; never stash or reset human work.
2. Read #7 and query `gh issue list -m "S1: search slice" --state open --limit 100 --json number,title,body,blockedBy,assignees`. Use the current milestone from #7 when it changes. Check comments for selected issues. Exclude assigned tickets, open blockers and missing prerequisites. Apply explicit IDs or user priorities, then map order. Skip overlapping write sets (including shared routers, manifests, lockfiles and docs) and shared mutable test resources. Report why fewer tasks fit rather than bypassing a dependency. Default to three workers; a requested N caps this batch, not the reviewer.
3. Show issue, role, owner paths, model, effort and checks. Recheck availability and claim each with `gh issue edit N --add-assignee @me`. Create sibling worktrees from the same base, e.g. `git worktree add -b batch/001/52 ../mn-001-52 BASE_SHA`. Verify branch and base. Use isolated local configs, ports and disposable test stores; ignored secrets and environments do not follow Git. Never put secrets in prompts or logs.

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

For a failed assignment or review blocker, **continue without asking for retry permission**. There is no fixed attempt limit. Only the top-level orchestrator dispatches children; workers and reviewers report back and never delegate.

1. Record the failure and inspect the last attempt. Once the previous worker stops, assign a fresh worker the same branch, ownership and model settings, with the evidence, prior attempts and a concrete next check. Preserve existing work.
2. Verify the fix, reintegrate it, rerun affected checks and update the handoff. Dispatch a fresh independent reviewer on the new candidate. Repeat until checks and review pass.
3. If progress stalls, change the approach rather than repeating an identical attempt. Escalate only when a decision, missing prerequisite or permission outside the batch is needed. Keep scope, architecture, tests and explicit resource limits intact.

The loop ends at the [human approval gate](integration.md), not at an automatic merge, issue closure or push.
