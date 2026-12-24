# CPU priority tiers and request right-sizing: how it went

> **Status:** historical (work done 2026-12-23 to 2026-12-24). How it works today is in [priority-classes](priority-classes.md) and
> [runbook-local-render](runbook-local-render.md) (*Sizing memory from data*). This page replaces the plan; the full plan, with its
> tables, is in Git: `git show 0122e36a:docs/plan-cpu-priority.md`.

## Why

CPU use was far below CPU requests (about 2.3 cores used of 9.4 requested), so the request warning was noise. The answer was to
drop it, warn on real contention, and make sure that a node short of memory drops the least important things first.

## Timeline

| Date (UTC) | What merged |
|---|---|
| 12-23 | #1359 request warning removed, `NodeCpuContention` added; #1360 the classes; #1361 system-tier gaps; #1366 `homelab-low`, Ollama parked; #1369 `homelab-apps` |
| 12-24 | #1371 monitoring; #1372 network, certificates, Flux; #1373 data; #1374 `agent-eshop`; #1375 everything else and `PodWithoutPriorityClass`; #1379 `bookshelf` parked |

## Choices, and what was rejected

| Chosen | Rejected, and why |
|---|---|
| Every workload names a class, with `homelab-unclassified` as the global default | A Claude Code hook (one agent, one machine); a CI check on rendered manifests (misses operator-created pods) |
| Memory request P90 plus 10%, limit 1.5 to 2.0 times peak | Sizing on working set alone, which counts file cache |
| No memory limit cuts in the last batch | Many of those apps sat idle or parked, so their peaks said little |
| Postgres restarts in place (about 13 s without writes) | A switchover: little gain, and it cannot be combined with an image and config change |
| Contention alert at PSI 0.5 for 30 minutes, backtested on 90 days | 0.4: added short spells with no real episode behind them |

## What broke or surprised

- The last batch restarted almost everything at once; `cmp-05`'s API server was unready for about six minutes.
- Helm upgrades started apps that had been scaled to 0 by hand; `bookshelf` could not schedule and its release failed.
- The P90 rule gave 16Mi to apps that use hundreds of MiB when working. Review caught it.
- A class key the chart does not know is ignored silently (KEDA HTTP add-on).
- Review caught limits too close to the binary size (`cert-manager`, `barman-cloud`) and comments left describing old values.

## Still open

Rows 45 to 50 in the [revisit register](revisit-register.md). KEDA scale-to-zero was a separate track:
[ephemeral-apps-keda](ephemeral-apps-keda.md) (*Next candidates*).

**Dropped on purpose:** an image-generation bake-off and batch AI workloads (see [local-llm](local-llm.md)), KEDA for the parked
Ollama, a Proxmox and Talos VM tuning study, and CPU speed classes (clock ceilings differ about 25%; no need seen).
