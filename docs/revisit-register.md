# Revisit Register

Index of decisions in this repo that were made **on incomplete information** and carry a trigger for
re-examination — placeholder resource limits, deliberate deferrals, and structural choices that are fine now but
have a known breaking point.

## Why this file is an index and not a home

Every entry below **lives at its source** — in the manifest comment, plan doc, or runbook where it was decided.
This file records only *where it is* and *what should make you look again*.

That constraint is the whole design. The alternative — copying the reasoning here — creates a second source of
truth that drifts. This repo already has a worked example of exactly that failure: a comment in
`prometheusrule-recording-annotator.yaml` justified an alert's shape on the grounds that its CronJob "has never
once succeeded", which was true when written and silently stopped being true (it succeeded 2026-08-13) with
nothing to catch the drift. Duplicated rationale rots; a pointer does not.

**Rule: if you find yourself explaining *why* here, you are writing in the wrong file.**

## How this gets read

The weekly review agent already reads [homelab-goals.md](homelab-goals.md) for *external* product changes. This
file is the internal counterpart: things where **our own** conditions have changed. Triggers are written to be
checkable, not aspirational — "once 14d of data exists" rather than "later".

---

## Open

| # | What | Trigger — look again when | Lives in |
|---|---|---|---|
| 1 | CNPG postgres memory + barman sidecar resource values are unmeasured guesses (postgres CPU request was measured and cut 500m → 250m on 2026-10-04; re-check its p99 at the same time) | ~14d of real workload data exists (2026-10-10) | `kubernetes/apps/database/postgres/app/cluster.yaml`, `objectstore.yaml`; [plan-cloudnative-pg.md](plan-cloudnative-pg.md) §3 |
| 2 | `postgres` `storage.size: 10Gi` is a pure placeholder — no schema existed when set | Real data volume is known (LifeOS lands) | `kubernetes/apps/database/postgres/app/cluster.yaml` |
| 3 | `shared_buffers` deliberately left at the 128MB default | Alongside #1 — tuning without a workload is guessing | [plan-cloudnative-pg.md](plan-cloudnative-pg.md) §3 |
| 4 | Restore drill proves correctness but **not real RTO** — 3 live runs so far are all against a near-empty database (151-377s recovered-in-N-s, correctness proxy only) | A real tenant has data; then read the `recovered in N s` line the drill prints | [runbook-postgres-recovery.md](runbook-postgres-recovery.md) §3 |
| 5 | Restore-drill script is ~230 lines of shell embedded in YAML — no shellcheck, no tests | It grows another meaningful step or needs branching logic → move to `containers/` + GHCR | `kubernetes/apps/database/postgres-restore-drill/app/cronjob.yaml` (header) |
| 6 | Tenant databases inherit PostgreSQL's default `CONNECT` grant to `PUBLIC` | Each new tenant `Database` CR → pair it with `REVOKE CONNECT ... FROM PUBLIC` | [runbook-postgres-recovery.md](runbook-postgres-recovery.md) §5 |
| 7 | `prometheusrule-recording-annotator.yaml` keeps a weaker failed-Job expression on a premise that is now false | Tracked in [#502](https://github.com/JasonKoopmans/home-ops-hiro/issues/502) — upgrade to the last-success-age shape | `kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-recording-annotator.yaml` |
| 9 | Cilium BGP peering never established — all LB Services actually served by L2announcement | Decision tracked in issue #498 | `kubernetes/apps/kube-system/cilium/` |
| 10 | KEDA core + HTTP add-on resource values are unmeasured guesses (chart defaults cut from ~2050m to ~130m CPU requested) | ~14d of `container_memory_working_set_bytes` exists for the `keda` namespace | `kubernetes/apps/keda/*/app/helmrelease.yaml`; [ephemeral-apps-keda.md](ephemeral-apps-keda.md) |
| 11 | freecad scale-to-zero assumes `scalingMetric.concurrency` holds a Selkies GUI session "active" — plausible mechanism, unproven | First real multi-minute freecad session left deliberately idle; if it scales down mid-use, fall back to `replicas.min: 1` | [ephemeral-apps-keda.md](ephemeral-apps-keda.md) |
| 13 | Scale-to-zero cold start can be a 1 GB image pull (15m50s measured) even though Spegel holds the blobs on three nodes and serves them on demand — suspected cmp-05 east-west networking | Before wiring freecad (larger image, same trap): the cmp-05 investigation lands, or accept a slow first request after a cold placement there | [ephemeral-apps-keda.md](ephemeral-apps-keda.md) §"The real constraint" |
| 14 | audacity's `conditionWait: 10m` / interceptor `readinessTimeout: 10m` are sized to ~2x one measured app boot (4m11s), n=1 | A handful of real cold starts have been observed; tighten or loosen from the spread | `kubernetes/apps/default/audacity/app/httpscaledobject.yaml` |
| 12 | openreel rebuilds itself (`git clone` + `pnpm build`) on every pod start, making it a poor scale-to-zero candidate | Before wiring openreel — pick: drop from pilot, long `conditionWait`, or repackage to GHCR | `kubernetes/apps/default/openreel/app/helmrelease.yaml`; [ephemeral-apps-keda.md](ephemeral-apps-keda.md) |
| 16 | `timeout` + `waitStrategy: legacy` on freecad / mcp-kubernetes are stopgaps for slow image pulls on `hiro-cmp-05` — its system disk, not the network, is now the suspect behind #13. Watched by `NodeSystemDiskWriteLatencyHigh`; Renovate (`prHourlyLimit`) and helm-controller (`--concurrent=4`) are paced so fewer pulls arrive at once. hermes-ai-agent / openreel / obsidian / recording-annotator / tika-ner / longhorn carry `legacy` too, only so their 15m/20m/30m `timeout` is real (the `poller` default capped them at 10m); that part is not a disk stopgap and stays. A cluster-wide `timeout` cannot be the default: the `cluster-apps` patch is applied after the app manifests and wins, so it would override tika-ner's 20m and longhorn's 30m; `waitStrategy` has no per-app values, so it alone is safe cluster-wide | cmp-05's `sda` write latency is back within ~3x of the other nodes (7d mean was ~16 ms vs 0.6-1.5 ms), or a cluster-wide default for these two fields lands in `cluster-apps` → drop the per-app stopgaps | `kubernetes/apps/default/freecad/app/helmrelease.yaml` (comment); the other seven point there |
| 17 | Talos `FilesystemTrimConfig` is deleted (`$patch: delete`) so topf's default 1.14 weekly node-level `fstrim` stays off — the Proxmox VM disks have no `discard=on`, so a node trim would reach no host storage, and Longhorn already trims inside its volumes | `discard=on` is set on the node VMs' `scsi` disks and node-level trim is wanted → delete the patch, or enable it per volume; also re-check, after a topf or Talos bump, whether new defaults appear (`task talos:validate` and the apply-node dry-run diff show them) | `talos/all/09-filesystem-trim.yaml` (header comment); [#750](https://github.com/JasonKoopmans/home-ops-hiro/pull/750) |
| 18 | `OpnSenseGatewayPacketLossHigh` / `OpnSenseGatewayLatencyHigh` read `ping_*` series the OPNsense Telegraf target does not export, so they cannot fire (the 2026-10-26 WAN outage raised no alert) | A probe of the WAN exists (blackbox TCP/DNS from the cluster, or Telegraf's ping input) → repoint or delete both rules and add a metrics-missing detector for the replacement | `kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-opnsense.yaml` (comment above the two rules) |
| 20 | `default/ollama` CPU request 1000m / limit 2 / `LLAMA_ARG_THREADS=2` were sized for the (slow) thinking model's measured 2.3-CPU burn and cmp-01's headroom, not for the instruct model; and whether a second replica pays off is unmeasured | The instruct model has run a real feed batch (~1 week): compare items/hour and p95 latency against backlog and arrival rate, and read CPU use and `container_cpu_cfs_throttled_periods_total`. Throttled hard with idle node CPU → loosen limit/threads; backlog not clearing → scale to 2 replicas per `docs/ollama-oom-rca.md` §"More than one replica?"; one pod idle most of the day → lower the request | `kubernetes/apps/default/ollama/app/helmrelease.yaml` (resources comment); [ollama-oom-rca.md](ollama-oom-rca.md) |
| 21 | `agents/agent-eshop` role resources (implementer/fixer 6Gi limit, 1 CPU request; reviewers 4Gi/500m; planner 2Gi/250m) are informed guesses. The one measurement: the eShopOnWeb test gate peaked at 1.2 GiB on 1 CPU (local, no Claude session) | ~10 real runs per role exist; read `container_memory_working_set_bytes` per container (`agent` and `verify`) and size at ~2x the peak | `kubernetes/apps/agents/agent-eshop/app/helmrelease.yaml` |
| 22 | `agent-claude-oauth` is a `claude setup-token` valid one year, created about 2026-10-19; nothing alerts before it lapses, and then every agent session fails with a 401 | 2027-09-19 (a month before expiry): generate, test and encrypt a new one | [agent-pipeline.md](agent-pipeline.md) § Secrets |
| 23 | Claude Code's bubblewrap sandbox is off for every role (`pipeline.sandbox: false`, agent-pipeline 0.1.3): the pods' `RuntimeDefault` seccomp profile forbids the user namespace it needs (the nodes allow them; `Unconfined` works) | Deciding whether the `agent` container should get a seccomp profile that allows user-namespace creation, trading kernel attack surface for a second boundary around model-run commands | agent-pipeline chart `values.yaml`; [gotchas-cluster.md](gotchas-cluster.md#runtimedefault-seccomp-blocks-user-namespaces-in-pods) |
| 24 | The eShopOnWeb fork's CI excludes `EndToEndTests` from the `build` check (fork PR #3): the Web app the Playwright fixture starts renders an unhandled-exception page on a plain runner. `main` on the fork still has the old workflow | Someone gives the suite its app environment (the planned `review-e2e` role), or `ai-staging` is promoted to the fork's `main` | `.github/workflows/dotnetcore.yml` in JasonKoopmans/eShopOnWeb; [agent-pipeline.md](agent-pipeline.md) |
| 25 | `thanos-query` guard values are guesses: `--store.limits.request-samples=30000000`, `request-series=500000`, `--query.max-concurrent=4`; and the pod runs `--log.level=debug` only to get the slow-query log | ~4 weeks of request log exist (2026-12-27): read `http_time_ms` and the `component=proxy` lines for the heaviest panels. Tighten `request-samples` toward the real peak, drop debug logging once tuned, and add a request-limit alert only if panels were refused | `kubernetes/apps/monitoring/thanos/app/helmrelease.yaml` (args comment); [runbook-thanos-query-memory.md](runbook-thanos-query-memory.md) |
| 26 | **Decision pending:** pre-aggregate the heavy per-container network and storage expressions of *Kubernetes / Compute Resources / Cluster* with recording rules and serve a forked, de-duplicated dashboard (stock one is chart-provisioned; no backfill; negligible rule cost) | `thanos-query` OOMKilled again, or the request log shows the same network or storage panels over 1s repeatedly, or the dashboard is routinely opened beyond ~6h. Until then the answer is a shorter range and no 10s auto-refresh | [runbook-thanos-query-memory.md](runbook-thanos-query-memory.md) § When it recurs |
| 27 | **Temporary:** Flux's upgrade rollback is switched off for the `n8n` HelmRelease (`upgrade.strategy: RetryOnFailure`) so a failed 3.x upgrade cannot reinstall 2.50.7 over a migrated database. Side effect: a bad n8n bump now stays failed and retries every 5m | On or after **2026-12-23** (14 days after the n8n 3.4.5 cutover on 2026-12-09) with no failed upgrade: remove the patch in its own PR | `kubernetes/flux/cluster/ks.yaml` (the `n8n` patch comment); [runbook-n8n-3-upgrade.md](runbook-n8n-3-upgrade.md) |
| 28 | SOPS ciphertext in this **public** repo's history is wrapped to a classical (X25519) age recipient and cannot be recalled; no emergency action was taken on the December 2026 cryptography headlines (none confirmed) | A standards body or major library names RSA, P-256 or X25519 broken or sets a deadline; decide whether new secrets use a hybrid post-quantum recipient (tooling and Flux verified 2026-12-07; a post-quantum identity must first be added beside the existing one in the controller-level age Secret); Chrome's March 2027 elliptic-curve change lands | [crypto-posture.md](crypto-posture.md) |
| 30 | The 256Mi `initResources` limit on Cilium has not been tested on a node where `cilium-dbg` is not already cached, the case that stalled at 64Mi | The next `hiro-cmp-05` reboot or Cilium version bump: the `config` init container there should finish in seconds (3 s cached, 2026-12-13). If it does, close this row | `kubernetes/apps/kube-system/cilium/app/helmrelease.yaml`; [gotchas-cluster.md](gotchas-cluster.md) |
| 31 | The `local-hostpath` `UserVolumeConfig` in `talos/all/05-machine-volumes.yaml` is commented out and, as written, selects `/dev/sda` (the install disk). It is not applied to `hiro-cmp-06`, whose `/dev/sdc` is meant for it (checked 2026-12-18) | The `local-hostpath` PR (a `/dev/sdc` selector, in `talos/worker/` unless every node has a third disk), or an owner decision to put Postgres on local storage instead of Longhorn replicas. Do not uncomment the block as is | `talos/all/05-machine-volumes.yaml`; [runbook-talos-add-worker.md](runbook-talos-add-worker.md) (*Open questions*) |
| 32 | Node disk layout is per-VM luck, not a standard: the Longhorn volume selects `/dev/sdb` by path with no size check, so it takes whichever disk Proxmox attached second (the 300 GB one is checked by hand before a first apply, 2026-12-18) | The next node is added or rebuilt, or the `local-hostpath` PR lands: move to a standard Proxmox VM template with fixed slots (`sda` OS, `sdb` Longhorn, `sdc` local) so the check becomes a template property | `talos/all/05-machine-volumes.yaml`; [runbook-talos-add-worker.md](runbook-talos-add-worker.md) (*Build the boot media*) |

## Closed

| What | Outcome |
|---|---|
| `default/pq-sops-test`, the throwaway proof that Flux decrypts a file encrypted to a post-quantum age recipient alone (old row 29) | Closed 2026-12-07 — passed: kustomize-controller v1.10.2 decrypted it and the value read back correctly. Result recorded in [crypto-posture.md](crypto-posture.md); app removed. Delete the hand-made Secret `pq-sops-test-age` in `default` once the removal has merged |
| CNPG backups unproven (no base backup had ever fired) | Closed 2026-08-25 — first backup verified, restore drill passed, now automated weekly |
| `cmp-05` undersized RAM | Closed 2026-08-23 — verified ~10.7Gi, matches the other nodes |
| Longhorn "no-backup" storage classes silently opted *in* to backups | Fixed in #311 |
| Binding `longhorn-snapshot-name-length` still `Warn` + `Audit` (old row 19) | Closed 2026-11-14 — flipped to `Deny` in #1076 after 14d with no warn/audit hits. A failed restore, clone or rebuild with "Snapshot name ... bytes" is this policy (see the binding comment); a throwaway clone and restore on 2026-11-14 passed, and the last 70-byte CR was cleared the same day (runbook: detached-volume case) |
| Longhorn `prometheus` volume left `ignored`/unpatched; 30Gi→15Gi resize never done | Closed 2026-10-28 — both premises were already false. The PVC was recreated 2026-08-21 at 15Gi on `longhorn-tsdb`, whose class sets `unmapMarkSnapChainRemoved: enabled` (live volume confirmed `enabled`, 2 replicas, healthy). Trim now runs every 6h (#889); 2-day peak `actualSize` 7.5Gi of 15Gi |

---

## Adding an entry

Add a row when a decision is **deliberately provisional** — a value you would set differently with data, a
deferral you would regret forgetting, or a structure with a known breaking point. Do not add ordinary TODOs or
anything already enforced by an alert; an alert that fires is a better reminder than a table nobody opens.

Keep the trigger falsifiable. "Revisit eventually" is not a trigger.
