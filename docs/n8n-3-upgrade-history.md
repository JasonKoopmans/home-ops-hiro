# n8n 2.50.7 to 3.4.5: how it went

> **Status:** historical (work done 2026-12-06 to 2026-12-23). How n8n works today is in [n8n](n8n.md). This page replaces the
> upgrade runbook; the full plan, with its log, is in Git: `git show b9f69451:docs/runbook-n8n-3-upgrade.md`.

## Timeline

| Date (UTC) | What happened |
|---|---|
| 2026-12-06 | Plan written. `Readwise Flows` retired and its history deleted |
| 2026-12-07 | Vacuum on startup merged (#1215): database 7.06 GB to 77 MB. Migration Report: 0 affected workflows |
| 2026-12-09 | Volume trimmed, rehearsal on a copy passed, #1223 and #1019 merged. 3.4.5 answered after about 2.5 minutes of outage; counts and triggers unchanged |
| 2026-12-23 | No failed upgrade in 14 days; Flux rollback restored (#1362) |

## Choices, and what was rejected

| Chosen | Rejected, and why |
|---|---|
| `3.4.5` | `3.5.x`: marked pre-release at the time, so Renovate was capped below `3.5.0` |
| Vacuum on every start | A CronJob running `VACUUM INTO` (RBAC against a Flux-managed Deployment, unrehearsed file swap); a weekly restart CronJob (Renovate restarts it often enough) |
| Keep SQLite | PostgreSQL: the structural fix, but a migration project of its own |
| `RetryOnFailure` for the soak | `remediateLastFailure: false` alone, which still rolls back between retries |
| Keep the Readwise package | Replacing it with HTTP Request nodes and a Header Auth credential: optional cleanup |

## What broke or surprised

- Sizing the database with a query over `execution_data.data` got the live pod `OOMKilled`.
- `n8n export:credentials` inside the live pod hung.
- The breaking-changes page says unverified packages stop loading. On 3.4.5 the installed one still loaded.
- The compacted file did not shrink until the WAL was checkpointed, which looked like a vacuum that did nothing.
- The first digests ran at 12:00 UTC, not 06:00: n8n's timezone is America/Chicago.

## Lessons

- Shrink the database first: the rehearsal and migration became trivial (ready in 17 seconds).
- Rehearse on a restored backup with no network egress. It did not cover outbound calls, the Content Security Policy or the editor.
- A rollback that is safe for most charts is not safe for an app that migrates its own data.

## Still open

Rows 43 and 44 of the [revisit register](revisit-register.md). The testing gotchas in [n8n](n8n.md) were not re-checked on 3.x.
