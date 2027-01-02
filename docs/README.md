# Docs map

Start here. Do not read `docs/` wholesale: it is about 500KB, and most of it matters only for one task. Find the row you need, open that file.

Rules that apply to every change live in [`.github/copilot-instructions.md`](../.github/copilot-instructions.md) (imported by `CLAUDE.md`).
Rules for one area live beside it in a nested `AGENTS.md` (listed under *Area instructions* below) and load when you work there.
This folder holds the long form: runbooks, designs and evidence. A fact has **one home**: if a rule is in the instructions, a doc links
to it instead of restating it, and `docs/revisit-register.md` is the model (an index that points at where each decision lives).

## Words we use for context

"Memory" meant two different things here, so use these terms:

| Term | Means | Who can see it |
|---|---|---|
| **Repo knowledge** | Anything committed here that an agent or person reads, in four tiers: *instructions* (`CLAUDE.md`, `.github/copilot-instructions.md`; always loaded), *area rules* (nested `AGENTS.md`; loaded when you work there), *docs* (this folder; read by lookup), *skills* (`.claude/skills/`; loaded on demand) | Every agent, Copilot, CI and review, every machine, and the public |
| **Local memory** | Notes in an agent's per-machine memory folder, indexed by its `MEMORY.md` | One agent on one machine |

- **Promote** a note: condense its durable facts into the right tier of repo knowledge, then retire the local copy. A fact has one home.
- **Retire** a note: delete it after promotion, with a `.tgz` backup of the memory folder kept beside it first.
- **What stays local:** private or sensitive details (the repo is public, so no tokens, chat or account IDs, local paths or the literal
  domain), personal working preferences, and artifacts Flux does not apply (the test: does Flux apply it? if not, it stays out of the repo).
- **Picking the tier:** a rule that applies to every change goes in the instructions; one that applies to one directory goes in that
  directory's `AGENTS.md`; evidence, runbooks and incident lessons go in a doc with a row below; a repeatable procedure goes in a skill.
- **After a change**, the `capture-knowledge` skill (`.claude/skills/`) is the check for what still needs recording.

## Status vocabulary

| Status | Meaning |
|---|---|
| **live** | Follow it as written; keep it current when the system changes |
| **reference** | Describes how something works today; read before changing that thing |
| **design** | Why it is built this way, with open items; the manifests are the truth if they differ |
| **in progress** | A procedure or rollout not finished; check the banner at the top |
| **historical** | Done. Kept for the reasoning. Do not follow it as a procedure |

New docs: name them `runbook-<topic>`, `incident-<topic>`, `plan-<topic>`, `spike-<topic>` or `<app-or-area>` for reference, and put a
`> **Status:** ...` banner under the title when the doc is not **live** or **reference**. Add a row here in the same PR.

## Retiring a finished plan

A one-off plan or migration runbook is retired once the work is done and its soak or register row is closed. Reusable runbooks stay.
End every new plan with a "retire this doc" step.

1. Move facts that still matter to their one home (area doc, gotchas, `AGENTS.md`).
2. Move follow-ups still open to [revisit-register](revisit-register.md), or drop them on purpose.
3. Replace the plan with `<topic>-history.md`, status **historical**: what was done, choices and rejected options, what broke,
   lessons, and `git show <sha>:<path>` for the full plan. Use a commit on `main` (branch commits do not survive a squash merge).
4. Repoint every reference to the old file (`git grep <name>`).

## Doing a routine task

| Doc | Use it when | Status |
|---|---|---|
| [runbook-add-app](runbook-add-app.md) | Adding an application: namespace group, chart source, `kustomization.yaml`, registering it. Also routing a hostname to a VM or device outside the cluster | live |
| [public-exposure](public-exposure.md) | Making an app reachable from the internet, or a PR failing on the public hostname allowlist: choosing its protection, what the check cannot see | live |
| [priority-classes](priority-classes.md) | Choosing a workload's priority class (every workload names one), who is in which class, where it is set and what keeps bootstrap safe | live |
| [node-placement](node-placement.md) | Pinning an app to a node or moving one, or changing a node: what each node offers (AVX, etcd, disks), which rule to use, the CPU label plan, and the 2027-01-09 review of the rules written for the old disk of `hiro-cmp-05` | reference |
| [runbook-remove-app](runbook-remove-app.md) | Removing an application: the two-phase GitOps removal, PVC data, shared-resource watchouts | live |
| [runbook-renovate-prs](runbook-renovate-prs.md) | Merging Renovate PRs around a maintenance window, paired chart PRs, the CRDs-first Prometheus upgrade order, the updates that never auto-merge, checking that Renovate tracks a chart | live |
| [runbook-review-dependency-pr](runbook-review-dependency-pr.md) | Judging whether a version bump is safe to merge (bundled versions, upstream issues, testing with real values), then watching it land with `scripts/flux-rollout-check.sh` | live |
| [runbook-prometheus-cardinality](runbook-prometheus-cardinality.md) | Trimming Prometheus metrics, or a query that comes back empty: what is unread, what was asked for and is not collected, what to cut and where the drop rule goes | live |
| [runbook-local-render](runbook-local-render.md) | Rendering or schema-checking manifests with flux-local and kubeconform in Docker, including from a worktree; sizing memory requests and limits from data (rule, exceptions, queries) | live |
| [runbook-alert-rule-testing](runbook-alert-rule-testing.md) | Writing or changing a PrometheusRule: promtool unit tests, mutation testing, listing what already alerts and verifying a merged rule | live |
| [runbook-talos-add-worker](runbook-talos-add-worker.md) | Adding `hiro-cmp-06`, the first worker: ISO from the schematic, first apply with `topf apply` (`apply-node` cannot), post-join checks, the Longhorn disk (schedulable on join, owner decision); executed 2026-12-18, follow-up pending | in progress |
| [runbook-talos-rolling-upgrade](runbook-talos-rolling-upgrade.md) | Rolling a Talos release across the five nodes (four control-plane, one worker, which goes first): node order (etcd leader, API VIP, Postgres primary), what to run before the first node, per node and after the last, Longhorn maintenance mode, the slow cmp-05; scaling big-volume workloads to zero first (and the StatefulSet PVC-retention trap), rolling without `task`/`topf`; pruning the pre-upgrade backups 3 days later (`task longhorn:backup-prune`); first roll logged 2026-12-19 | live |

## An alert fired or something is broken

| Doc | Use it when | Status |
|---|---|---|
| [runbook-flux-not-ready](runbook-flux-not-ready.md) | `FluxResourceNotReady`: a Kustomization/HelmRelease/source is stuck, or several are at once | live |
| [runbook-thanos-query-memory](runbook-thanos-query-memory.md) | `PodMemoryRestartedWhileHot` on `thanos-query`, a Grafana dashboard that times out, or a long query that returns too little or too low: why heavy dashboards OOM it, the guards, the slow-query log, how downsampled data changes instant queries and peaks, profiling safely, testing a Query flag locally | live |
| [runbook-talos-demote-control-plane](runbook-talos-demote-control-plane.md) | Demoting a control-plane node to a worker (or promoting): reset, etcd quorum, VIP, Longhorn, topf layout, the etcd scrape list; what is unverified; removing a dead node | live |
| [runbook-host-updates](runbook-host-updates.md) | A `Maintenance...` alert: a host waiting for a reboot, a router upgrade, a failed or stale update run, host update metrics stale or missing | live |
| [runbook-node-disk-slow](runbook-node-disk-slow.md) | `NodeSystemDiskWriteLatencyHigh`, or the etcd fsync alerts | live |
| [storage-health](storage-health.md) | A disk, ZFS pool or thin pool alert (`HostDisk*`, `HostZfs*`, `HostLvm*`), the `storage-health` dashboard, or changing a SMART threshold: where each number comes from | reference |
| [runbook-longhorn-volume-trim](runbook-longhorn-volume-trim.md) | `instance-manager` CPU pegged, Prometheus rule groups missing evaluations, bloated Longhorn volumes | live |
| [runbook-longhorn-snapshot-stuck](runbook-longhorn-snapshot-stuck.md) | `AdmissionWebhookRejectingContinuously` on `validator.longhorn.io`: a Snapshot CR that cannot be deleted | live |
| [runbook-control-plane-logs](runbook-control-plane-logs.md) | Reading kube-controller-manager / apiserver logs, finding the leader, with only the read-only MCPs | live |
| [runbook-kcm-nil-spec-volume](runbook-kcm-nil-spec-volume.md) | Once-a-minute `nil spec for volume` in KCM logs (harmless, self-clears) | live |
| [runbook-postgres-recovery](runbook-postgres-recovery.md) | How to recover PostgreSQL, and how the weekly restore drill proves backups | live |
| [postgres-failure-modes](postgres-failure-modes.md) | What breaks, what self-heals and what needs a human on the CNPG cluster | reference |

## Gotchas by area

Things that bit this cluster and will bite again: what happens, why, what to do. Read the one for the area you are changing.

| Doc | Covers |
|---|---|
| [gotchas-flux-helm](gotchas-flux-helm.md) | Rollback on one-way charts, dead per-app `upgrade:` blocks, hook Jobs that stall an upgrade, upgrades failing while a node is down, what static validation cannot catch, a chart value of `0` or `false` that is dropped, a Service that loses its TCP or UDP port when both share a number, chart schemas Helm 4.3.3 rejects, PVC growth, chart sources, private images, app-template resource naming, orphaning a stray HelmRelease, upgrades starting apps scaled to 0 by hand |
| [gotchas-storage](gotchas-storage.md) | Trim versus snapshot-chain removal, pruning the backups an upgrade leaves behind (`task longhorn:backup-prune`), how far back you can restore, backups of deleted volumes, a replica stuck rebuilding, backup S3 lock contention, the robustness metric shape, hypervisor pool faults behind guest disk errors, why a volume grow is rejected, manager-outage amplifiers, a powered-off node failing admission webhook calls (`no route to host`), silent chart changes, a dropped iSCSI NetworkPolicy rule (1.13.1), the post-upgrade attach test, engine upgrades, node and disk config, shared RWO volumes, why the CSI snapshotter is off (no `VolumeSnapshot` support) |
| [gotchas-observability](gotchas-observability.md) | Alertmanager routing, alerts that cannot clear on their own, PodMonitor ports, node request alerts, Loki and Alloy (including how to find a pod's logs and what labels they carry, and the log level names each source uses), Thanos, known monitoring blind spots |
| [gotchas-cluster](gotchas-cluster.md) | Dormant BGP, a Multus restart letting pods start without their secondary network, the `Database` CRD clash, the 50-image cap on `node.status.images`, a node rebuilt with less RAM, one node's pods unable to reach ClusterIPs, a rare `503` with flag `UC` from the gateway, the two nodes that hide AVX (exit code 132, `ContainerIllegalInstruction`), a Cilium upgrade stuck on one agent's init container (memory limit smaller than the binary), CoreDNS `autopath` versus `toFQDNs`, network policy seeing pods and identities rather than Services or node IPs, Cilium dropping (not rejecting) blocked egress so clients hang, `RuntimeDefault` seccomp blocking user namespaces, the unexplained all-node drop, high CPU on a 2-CPU node, the 2026-11-14 etcd defrag (per member, followers first, leader last), a mass restart taking one API server down |
| [ollama-oom-rca](ollama-oom-rca.md) | 2026-11-06 Ollama OOMKills: thinking model on CPU, llama-server prompt cache, CPU saturation; fixes and n8n settings |

## Storage, backup and the Silo swap

| Doc | Use it when | Status |
|---|---|---|
| [backup-recovery](backup-recovery.md) | Backup and recovery of `recording-annotator` (its dedicated Silo/MinIO instance and index) | reference |
| [minio-exit-assessment](minio-exit-assessment.md) | Why MinIO was replaced, the options ruled out and why, what the swap established, and the 6-12 month migration target still open | design |
| [silo-minio-index](silo-minio-index.md) | Entry point for everything Silo/MinIO: tasks, the four decision records (`decision-silo-*`), and where the swap history lives | reference |
| [silo-operations](silo-operations.md) | Bumping the Silo or `mc` pin on `storage/minio` and `storage/recording-annotator-minio`: snapshot, suspend, merge, resume one at a time, verify, mirror dry-run; worked example 2026-12-20 | reference |
| [silo-qualification](silo-qualification.md) | Evidence behind swapping both MinIO instances to Silo; re-run `scripts/silo-qualify/` after any pin change | reference |
| [event-2026-10-31-silo-swap-recording-annotator](event-2026-10-31-silo-swap-recording-annotator.md) | Event log: the dedicated RecordingAnnotator instance swap, 2026-10-30/31, soak cleanup merged 2026-11-04. Live procedure: silo-operations | historical |
| [event-2026-10-31-silo-swap-shared](event-2026-10-31-silo-swap-shared.md) | Event log: the shared `storage/minio` (Thanos + Loki) swap, 2026-10-31 (#900), soak cleanup merged 2026-11-04. Live procedure: silo-operations | historical |
| [incident-thanos-compactor-disk-pressure](incident-thanos-compactor-disk-pressure.md) | The July 2026 compactor eviction loop and MinIO ghost-block loop; resolved 2026-07-19 | historical |
| [ephemeral-apps-keda](ephemeral-apps-keda.md) | Apps that sleep at 0 and wake on a request (audacity, gotenberg, kroki, metube, rsvp-reader, tika-ner, and the prowlarr and qbittorrent stack): wiring another one, calling one from inside the cluster, keeping one awake, proving it live; what to do when a `Keda...` or `BookStackAwakeTooLong` alert fires | design |

## Changing a platform component

| Doc | Read before | Status |
|---|---|---|
| [k8s-gateway](k8s-gateway.md) | Touching internal split-horizon DNS, or a hostname that resolves to the wrong address on the LAN (its upstream moved to Codeberg; 4.x renders old values silently) | reference |
| [crd-upgrade-check](crd-upgrade-check.md) | Bumping `helmrelease-crds.yaml` (kube-prometheus-stack, mariadb-operator); what the CI check does not verify | reference |
| [kubescape-exceptions](kubescape-exceptions.md) | Editing `security/kubescape-exceptions.json` or reading Security Scan output | reference |
| [crypto-posture](crypto-posture.md) | Reacting to a "cryptography is broken" headline, touching certificate key types or SOPS/age recipients, or weighing in-cluster encryption: what we use, what we decided, what would change it | reference |
| [gotenberg-egress-policy](gotenberg-egress-policy.md) | Touching Gotenberg's network policy: why this service gets an egress policy | reference |
| [revisit-register](revisit-register.md) | Looking for a decision made on incomplete information (placeholder limits, deferrals) and its trigger | live |
| [plan-plex-dashboard](plan-plex-dashboard.md) | Building the Plex Grafana view and its collectors, or diagnosing Plex playback: what is collected, the gaps, traps in the container's metrics, symptom-to-query guide | design |
| [plan-cloudnative-pg](plan-cloudnative-pg.md) | The CNPG design, phases and open items | design |
| [cpu-priority-history](cpu-priority-history.md) | Why the priority classes and memory sizing rule exist: choices, what broke, where the full plan is in Git | historical |
| [plan-rightsizing](plan-rightsizing.md) | A weekly in-cluster KRR job that opens a few small pull requests a month to keep requests matched to real use: tiers, rules, limits on the repair path, two numbers to watch, KRR and Thanos traps | live, report-only |
| [spike-talhelper-replacement](spike-talhelper-replacement.md) | Why `talos/` moved from talhelper to topf. Layout today: [`talos/README.md`](../talos/README.md) | historical |

## Apps and integrations

| Doc | Read before | Status |
|---|---|---|
| [agent-pipeline](agent-pipeline.md) | Running or debugging the Claude Code agents in `agents`: secrets and their rotation (setup-token truncation trap), running one step by hand, reading a run, probe pods for a stalled step, what the pilot hit | reference |
| [mcp-onboarding](mcp-onboarding.md) | Adding or debugging an MCP server: the contract every server shares (`mcp` namespace, port 3000, auth phases, egress policy), known traps, per-server notes (proxmox, n8n, grafana, the SSE-only postgres) | reference |
| [n8n](n8n.md) | Touching n8n: what lives only in its database (workflows, the Telegram Error Workflow), testing a workflow offline, one-way database upgrades and rehearsing one, compaction, testing gotchas, the daily Todoist inbox triage and what it depends on, forms and Edit Image, calling local Ollama from the Text Classifier | reference |
| [n8n-3-upgrade-history](n8n-3-upgrade-history.md) | How n8n went from 2.50.7 to 3.4.5: timeline, choices and rejected options, what broke, lessons, and where the full plan is in Git | historical |
| [spike-local-llm-hosting](spike-local-llm-hosting.md) | Why local models run as CPU Ollama for n8n classification, why a Hermes-class model does not fit the current hosts, what would change that, plan for a Mac Pro 6,1 as a seventh host (GPU limits, image generation) | design |
| [runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md) | Turning a 2013 Mac Pro (dual FirePro) into a Proxmox host with a GPU VM that serves an LLM: what to buy, scripts in `scripts/mac-pro-llm/`, checks after each step, undo | reference |
| [local-llm](local-llm.md) | Calling or changing the LLM on the Mac Pro (`https://llm.${SECRET_DOMAIN}/v1`): per-app keys, how the gateway reaches a server outside the cluster, sorting text into fixed categories, traps | reference |
| [local-llm-history](local-llm-history.md) | How the LLM on the Mac Pro came to be: timeline, choices and rejected options, what broke, lessons from the agent loop that built it, what is still open or deliberately not done | historical |
| [book-acquisition](book-acquisition.md) | Adding an app that searches for or downloads books: why Bookshelf was removed, the options not taken, what it left behind | historical |
| [event-gateway](event-gateway.md) | Anything on the phone / Power Automate to Cloudflare Queue to n8n path: why it pulls, the Queues limits it depends on | reference |
| [pocket-bridge](pocket-bridge.md) | The Hey Pocket to RecordingAnnotator to Obsidian CronJob: API constraints, dedupe design, the 2026-09-14 incident | reference |
| [recording-annotator](recording-annotator.md) | The RecordingAnnotator deployment: scoped-MinIO-user convention, `hiro-` bucket prefix, hostnames, the client API | reference |
| [lifeos-grafana](lifeos-grafana.md) | Touching the LifeOS Grafana. It is the one app where the PVC holds state Git does not | reference |
| [lifeos-dashboards](lifeos-dashboards.md) | Building or changing a LifeOS history dashboard: the repeatable panel set, date/timezone/week-boundary traps, Todoist priority and recurring-task semantics | reference |
| [lifeos-warehouse](lifeos-warehouse.md) | Changing the `lifeos` Postgres schema or what n8n writes into it; why JIT is off for that database and when to revisit it | reference |
| [lifeos-calendar](lifeos-calendar.md) | The Outlook to Google calendar mirror design (one-way, warehouse side in this repo) | design |
| [obsidian-n8n-v1-blueprint](obsidian-n8n-v1-blueprint.md) | Obsidian sync and n8n automation V1 scope: read vault files, create new files only | design |
| [minecraft](minecraft.md) | The Paper + Geyser + Floodgate server, how Bedrock players get in, why UDP 19132 has its own Service, the allowlist | reference |
| [homepage](homepage.md) | Adding, ordering or debugging a dashboard tile: which routes are discovered, why the page still looks old after a merge, a tile that appears twice | reference |
| [runbook-guacamole-cloudflare-access](runbook-guacamole-cloudflare-access.md) | The Cloudflare Access setup for Guacamole, which lives outside this repo | live |
| [homelab-goals](homelab-goals.md) | Config for the scheduled weekly review agent (what to surface from the watched feeds in `feeds/`); not cluster ops. Edit freely | live |

## Area instructions

Each is an `AGENTS.md` with a one-line `CLAUDE.md` (`@AGENTS.md`) beside it. Claude Code loads it when you read a file in that directory; read it yourself if your tool does not.

| Directory | Holds |
|---|---|
| [`talos/`](../talos/AGENTS.md) | topf, the 1.14 config contract, the apply procedure, what to check before rolling a release |
| [`kubernetes/apps/monitoring/kube-prometheus-stack/`](../kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md) | Alert rule shape, routing, promtool testing, listing what already alerts |
| [`kubernetes/apps/monitoring/alloy/`](../kubernetes/apps/monitoring/alloy/AGENTS.md) | Testing a log pipeline change before it hot-reloads cluster-wide |
| [`kubernetes/apps/lifeos/`](../kubernetes/apps/lifeos/AGENTS.md) | The one app whose PVC holds state Git lacks |
| [`.devcontainer/`](../.devcontainer/AGENTS.md) | The arm64 container, mise, when a rebuild is needed |
| [`.github/workflows/`](../.github/workflows/AGENTS.md) | What each workflow does and does not gate; rendering manifests for a linter; a red Flux Local from a chart registry outage |

## Docs outside this folder

- [`talos/README.md`](../talos/README.md): Talos config layout, topf, how to render and apply.
- [`.github/review-checklist.md`](../.github/review-checklist.md): what the Claude PR review checks against a diff.
- [`kubernetes/apps/monitoring/loki/README.md`](../kubernetes/apps/monitoring/loki/README.md), [`kubernetes/apps/default/hermes-ai-agent/README.md`](../kubernetes/apps/default/hermes-ai-agent/README.md), [`scripts/silo-qualify/README.md`](../scripts/silo-qualify/README.md): per-component notes.
- [`README.md`](../README.md): human-facing project page inherited from the cluster template. Not agent context.
