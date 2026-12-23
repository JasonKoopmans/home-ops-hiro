# Runbook: upgrading n8n from 2.50.7 to 3.4.5

> **Status:** cut over 2026-12-09 (04:27 UTC); soak passed and rollback patch removed
> 2026-12-23. Written 2026-12-06 against `ghcr.io/n8n-io/n8n:2.50.7`; the target was `3.4.4` and became `3.4.5`. The rest of *After the upgrade* may still be open. The *Log* at the bottom says what has happened; fill it in as
> you go and fix what turns out wrong.
> Renovate PR #1019 is the 2.x ➔ 3.x bump. It floats (it pointed at `3.5.3` on 2026-12-06), so read the version in its title, not in this
> doc, before merging.

Why this is a deliberate act and not a Saturday merge: every workflow and credential lives in n8n's SQLite file on the `n8n` PVC
([n8n](n8n.md)), 3.0 migrates that file forward, and the cluster's HelmRelease rolls a failed upgrade back onto the old image. Read
*What can go wrong* first.

## Target and why

- **Target `3.4.5`** (2026-12-07, not a GitHub pre-release, checked 2026-12-09). It adds two bug fixes and a report export to 3.4.4 and
  turns on native expression evaluation, lazy isolate acquisition and the compile cache by default. n8n's 3.0 breaking-changes page says *"n8n 3.0 is the
  stable release from n8n 3.4.1, released on November 26, 2026. Earlier 3.x versions were beta releases."* (checked 2026-12-06).
- **Not `3.5.x`.** n8n marks 3.5.0 to 3.5.3 as GitHub pre-releases (the "next" channel). Renovate does not see that flag, so
  `.renovaterc.json5` caps n8n below `3.5.0` until 3.5 is promoted. Remove the cap when it is (see *After the upgrade*).
- **`3.4.1` to `3.4.4` are small.** 3.4.1 is the first stable build and carries the whole beta fix list (including the larger SSRF block
  list). 3.4.2 fixes a redaction-policy check on pulled workflows (source control, not used here). 3.4.3 validates the resolved request
  target before dispatch, which touches the same outbound-request guard that Ollama and Gotenberg calls pass through, so test those
  (step 6 of *Verify*). 3.4.4 is four small fixes plus QuickJS as the editor's default expression engine, so test an expression-heavy
  workflow in the editor.
- **`n8n-mcp` already targets n8n 3.4.** Its 2.106.0 release (running in `mcp/mcp-n8n` since #1193) says *"Update n8n to 3.4 and report
  nodes n8n 3.0 removed"*. That answers the compatibility question for the MCP server; the post-upgrade check is below.

## What was checked on the live instance (checked 2026-12-06)

| Fact | Value | Consequence |
|---|---|---|
| Image | `2.50.7`, single replica, no queue mode, `Recreate` | No worker changes; downtime for the whole migration |
| Database | **`database.sqlite` is 7.06 GB** (1.68 GB of it free pages), plus a 138 MB WAL. **`execution_data` is 5.37 GB; every other table is under 2 MB.** | The migration time is the unknown that matters most (see *Rehearse*); *Phase 1b* removes most of it |
| Who owns it | **`Readwise Flows` holds 5.28 GB of it: 113 retained runs, 47 MB each on average, 140 MB at most.** The 2,000-plus Health inbox puller runs are about 2 KB each; no other workflow averages over 300 KB. 2,420 executions are retained in all, oldest 2026-11-22, so the 14-day prune works | Deleting old workflows frees no disk (they have no retained runs); saving less from this one workflow does |
| Volume | `n8n`, `longhorn` class, **15Gi, 48% used (7.3G free)** | Free space is barely larger than the database; grow the PVC first |
| Memory | Limit `2Gi`. Over the 14 days Prometheus holds, the container sat near **700 MB** (11-22 to 11-24), then **1.9 to 1.97 GiB for days** at a time (11-25 onward) until a restart dropped it to about 600 MB; the 2.50.7 pod peaked near 1.0 GiB in its first day and a half. Only one OOM kill in 14 days (restart count 1): the one from the 2026-12-06 size query, which ran inside the same container | See *Memory limit* below |
| Backups | Daily Longhorn backups completed 2026-12-04, 12-05, 12-06 (about 02:46Z) | A restore point exists; take another right before the merge |
| Storage dir | `~/.n8n/binaryData` exists (12.8 MB), `~/.n8n/storage` does not | The first-start rename works; n8n refuses to start only if both exist |
| Community node | `n8n-nodes-readwise` 0.1.0 in `~/.n8n/nodes` | 3.x defaults `N8N_UNVERIFIED_PACKAGES_ENABLED` to `false`; it may stop loading |
| Relevant env | None of `N8N_RUNNERS_TASK_TIMEOUT`, `N8N_SSRF_*`, `N8N_CONTENT_SECURITY_POLICY*`, `N8N_COMPRESSION_*`, `N8N_UNVERIFIED_PACKAGES_ENABLED`, `N8N_DEFAULT_BINARY_DATA_MODE` is set | Every 3.0 default change applies as written |
| Removed variables | None of `N8N_PRE_EXECUTE_ERROR_CREATES_EXECUTION`, `N8N_DB_PING_TIMEOUT`, `N8N_WORKFLOW_TAGS_DISABLED`, `OFFLOAD_MANUAL_EXECUTIONS_TO_WORKERS` is set | Nothing to remove |
| 2.x startup warnings | Storage rename (above), and `N8N_RUNNERS_MODE` internal runner mode "is deprecated and will be removed in a future version" | Rename is expected; the runner warning is not a 3.0 break |

## What can go wrong

1. **Flux rolls a failed upgrade back onto 2.50.7, on a database 3.x has already migrated.** The `cluster-apps` Kustomization patches
   every HelmRelease with `upgrade.strategy: RemediateOnFailure` and `upgrade.remediation: {remediateLastFailure: true, retries: 2}`
   (`kubernetes/flux/cluster/ks.yaml`), and that patch is applied after the HelmRelease's own values, so it overrides the `retries: 3`
   in `n8n/app/helmrelease.yaml` and a value set there cannot turn rollback off (same trap as Longhorn and Silo, `.renovaterc.json5`).
   If 3.4.5 migrates the file and then fails readiness (or Helm times out mid-migration), Flux reinstalls 2.50.7 against a newer schema.
   Expect n8n 2.x to refuse to start on it (not verified). The fix is a per-release patch applied before the cutover (Phase 2, step 5);
   the manual suspend in *Cutover* step 5 stays as a second line. **`remediateLastFailure: false` alone does not do it**: the
   HelmRelease CRD says remediation "is performed between each attempt", so with `retries: 2` only the last failure would be spared.
2. **The rollout outruns Helm's wait.** The migration is no longer the risk: in the rehearsal 3.4.5 was ready 17 seconds after start,
   four migrations included (*Phase 3*). The image pull is: on 2026-12-09 a restart that moved to `hiro-cmp-05` spent 2m32s pulling the
   2.50.7 image, against Helm's 5m default. `timeout: 10m` on the HelmRelease gives room (set in the cutover prep PR). A `timeout` above 10m also needs
   `waitStrategy: {name: legacy}` ([instructions](../.github/copilot-instructions.md), *How Flux Works*). Set it from the rehearsal's
   measured time, not a guess.
3. **Not enough disk.** SQLite migrations that rebuild a table can need roughly the database's size in free space, and the WAL grows too.
   This was a real risk with a 7 GB file and 7.3G free. After *Phase 1b* the PVC holds 237 MB, so it no longer is.
4. **Removed nodes fail at run time and stop activating.** A published workflow that uses one never starts its triggers. The Migration
   Report finds them, and **it only exists on 2.x**: from 3.5.0 a 3.x instance does not show it. Run it before the merge, not after.
5. **Quiet behaviour changes** (no error at upgrade): the Code node task timeout drops from 300s to 60s; the Compression node limits
   fall (2 GiB to 256 MiB, 5000 to 1000 entries); the larger SSRF block list; a Content Security Policy is enforced by default; the
   community node above may not load. Each has a step below.

## Migration Report triage (2026-12-07)

Run on 2.50.7 after the owner fixed the workflow findings: 30 workflows, **0 affected**, six instance-level rules. Each was checked
against the live instance, read-only.

| Rule | Evidence here | Action |
|---|---|---|
| `compression-node-limits-v3` | No workflow has a Compression node | None |
| `task-runner-task-timeout-v3` | In a sample of recent retained runs (not every Code-node workflow), the slowest Code node took 158 ms. The longest retained run was 71 s, in a workflow with no Code node | None; do not pin the timeout |
| `storage-path-rename-v3` | `~/.n8n/binaryData` holds only temporary files of the retired `Readwise Flows`; `~/.n8n/storage` does not exist | None; the rehearsal confirms the rename |
| `chat-hub-deprecated-v3` | One session (4 messages, last 2026-04-13) and one agent. The owner does not want it | None. `News Follow-up Chat` is a hosted Chat Trigger, not Chat Hub; check it in the rehearsal |
| `workflow-import-url-removed-v3` | The owner does not use it | None |
| `unverified-packages-v3` | `n8n-nodes-readwise` 0.1.0 (one author, only release 2025-06-23, not found on n8n's verified list) | None: the setting was dropped (see *Rehearsal correction*) |

**Rehearsal correction (2026-12-09).** The rule text and n8n's breaking-changes page say installed unverified packages stop loading.
On `3.4.5` that did not happen: with `N8N_UNVERIFIED_PACKAGES_ENABLED` unset (default `false`), the already-installed Readwise node and
credential type still loaded and ran. In the 3.4.5 code the setting was only seen gating install and update. So the line in the
HelmRelease is probably not needed to keep the workflows running; it does still decide whether the package can be reinstalled or
updated. **Decision (owner, 2026-12-09): leave it off.** #1221 added it; the cutover prep PR removed it again, so 3.4.5 starts
with the default. If the Readwise node or credential type fails to load after the cutover, set it back to `"true"` (that is the
fix) and check the log for the package.

**Why the community package stays.** It supplies two things: a Reader node, used only for its `list` operation by
`Readwise Inbox Processing` and `Todoist Todos from Readwise Tag`, and the `readwiseApi` **credential type**. HTTP Request nodes in
those two and in the `Sports` and `Tech News` digests authenticate with that type, so if the package stops loading, four active
workflows are expected to break, not two. Replacing it means a Header Auth credential (the owner types the token), repointing those
HTTP nodes and replacing the two list nodes. That is an optional cleanup after the upgrade, not a blocker; the owner chose to keep the
package (2026-12-07).

## Memory limit: does it need to grow?

Not on this evidence, and not before the cleanup. Three pods in the 14-day window climbed from about 0.7 GiB to 1.9 GiB within a day or
two of starting and then held there, which looks like memory filling up to the limit rather than a workload that needs it: working
set includes reclaimable page cache and an idle V8 heap, and none of those pods was OOM-killed. The cause is not established:
`Readwise Flows` was already running hourly during the 0.7 GiB days (its oldest retained run is 2026-11-22), so its 140 MB payloads
are a suspect, not a proven driver. Prometheus keeps about 14 days of this series, so there is no longer history to read.

The repo rule (limit about 2x the measured peak, `.github/copilot-instructions.md`) would say 4Gi, but the measured peak is the
plateau, not the demand. So: retire the workflow, compact, restart, and watch `max_over_time(container_memory_working_set_bytes{pod=~"n8n-.*",container="app"}[7d])`
for a week. If the plateau returns near 1.9 GiB without `Readwise Flows`, raise the limit to 3Gi and consider capping the heap with
`NODE_OPTIONS=--max-old-space-size`; if it stays near 1 GiB, leave 2Gi. 3.x adds the task-runner and QuickJS changes, so re-measure
after the upgrade as well.

## Phase 1: before touching anything (read-only, any day)

1. **Migration Report.** In the n8n UI, *Settings > Migration Report* (2.x only; needs 2.39 or later). Record every workflow and setting
   it lists. n8n says an empty report does not prove there is nothing, so also do step 2.
2. **Inventory by hand** in the UI, since the report does not cover all of it:
   - Workflows using Function, Function Item, Item Lists, Cron, Interval, HTML Extract, Read/Write Binary File, Read PDF, Workflow
     Trigger, the legacy OpenAI or HTTP Request Tool nodes, AI Transform, `$getPairedItem`, or `$evaluateExpression()` in a Code node
     (the full list is the *Removed nodes and helpers* section of the
     [3.0 breaking changes](https://docs.n8n.io/changelog/v30-breaking-changes)).
   - Any **Slack API** credential used by a Slack Trigger (3.x needs its signing secret, or the trigger stops activating).
   - **Gmail Trigger** nodes below version 1.4, **Edit Image** nodes at version 1 or 1.1, and any **Always Output Data** on an If or Switch.
   - Code nodes that run longer than 60 seconds (the new default timeout).
3. **Fix what steps 1 and 2 found on 2.50.7**, in the n8n UI. Migrating a node is a workflow edit on the live instance, so
   **export first** (step 4). The report can convert AI Transform nodes to Code nodes and keeps the generated code.
4. **Export workflows and credentials to a place outside Git** (an export carries credential ids; the repo is public and holds no app
   state, see *What NOT to Do* in the instructions). Credentials stay encrypted with the instance key in `~/.n8n/config`, so keep that file
   with the export.
5. **Read the Readwise community node's status.** Done: see *Migration Report triage*. The package stays, with
   `N8N_UNVERIFIED_PACKAGES_ENABLED: "true"` (Phase 2).
6. **Check for a proxy that touches the UI.** 3.x enforces a Content Security Policy that blocks scripts a proxy or CDN injects. n8n is
   served through Cloudflare, so make sure Rocket Loader and similar script injection are off for the n8n hostnames, and that no extra
   `Content-Security-Policy` header is added in front. If the editor misbehaves after the upgrade, `N8N_CONTENT_SECURITY_POLICY: "{}"`
   turns enforcement off while you find the cause.

## Phase 1b: shrink the database first (decided 2026-12-06)

The database is big because one workflow stores huge execution payloads, not because of history length or workflow count. Cleaning up
makes every later step cheaper: a rehearsal copy of 0.2 GB instead of 7 GB, a quick migration, a small backup, and no PVC growth
needed to make room for it.

> **Do not inspect the live database with a query that reads `execution_data.data`** (`length(data)`, `sum(length(data))`). SQLite loads
> each blob whole, `Readwise Flows` has blobs up to 140 MB, and the pod's memory limit is 2Gi: on 2026-12-06 such a query got n8n
> `OOMKilled` (exit 137, restart count 1, back to Ready within about a minute, "Last session crashed" in the log). Counts over
> `execution_entity` are cheap and safe. For sizes, query a copy (Phase 3 step 1), or sample a few rows.

1. **Stop the growth: retire `Readwise Flows`** (owner's decision, 2026-12-06: readable content is triaged another way now). Drop its
   execution history and deactivate it (suspend, then archive or delete once nothing needs it). Nothing else in the instance is near the
   problem. Two knock-on effects:
   - The community node `n8n-nodes-readwise` is **still used** by `Readwise Inbox Processing` and `Todoist Todos from Readwise Tag`
     (both active, checked 2026-12-06), and it also supplies the credential type the two digests use (*Migration Report triage*).
   - `Readwise Flows` is the workflow with the Ollama Text Classifier, so [n8n](n8n.md)'s *Calling local Ollama* section and the `ollama`
     NetworkPolicy allowance lose their only known caller. The `Sports` and `Tech News` digests call Anthropic, not Ollama. Re-check
     before removing anything in `default/ollama`.
2. **Remove what is dead.** Candidates, all inactive or archived (the owner decides; the MCP server cannot delete):
   - archived: the four `SPIKE … (delete after test)` workflows and `Tagging quality Check`;
   - inactive imports and experiments: `[Agent Circle's N8N Workflow] Automated AI Image Creator`, `Auto-generate and post Instagram reels
     with Veo3, OpenAI, and Blotato`, `Create a speech-to-text API with OpenAI GPT4o-mini transcribe`, `Test AI Agent`, `Tika NER Test`,
     `Readwise Experiment`, `Import Google Sheet of Links into Readwise`, `Create a Haircut Event`, `Generate Out of Office
     Placeholders`, `Generate Tasks for Team Members`, `KMS Linter`, `Planning Flows`, `Quarantine Email Processing Review`,
     `Google Drive → Gotenberg PDF offload`, `Todoist Research Agent`, `Calender Sync`, `Deals Watch`, `Ollama smoke test`
     ([n8n](n8n.md) refers to the smoke test), `RecordingAnnotator — Create Owned Artifact`.
   Export before deleting. This frees almost no disk, but every workflow removed is one fewer to check for removed nodes in
   Phase 1, and the Migration Report then only lists what you still use.
3. **Drop the `Readwise Flows` history now** rather than waiting 14 days (*Executions* in the UI, filter by that workflow, select all,
   delete). n8n soft-deletes first and removes the rows later (about an hour by default, `EXECUTIONS_DATA_HARD_DELETE_BUFFER`; not
   checked on 2.50.7), so wait before step 4 and confirm the count first (`execution_entity` counts are safe, see the warning above).
4. **Compact the file once**, with the mechanism in *Compaction on restart* below: pruning only creates free pages, so the file stays
   7 GB until a `VACUUM` rewrites it.
5. **Check** `du -sh ~/.n8n/database.sqlite` is a small fraction of 7 GB. If it is, the PVC growth in Phase 2 step 1 is optional.

## Compaction on restart (the maintenance design, 2026-12-06)

The question was whether this can run itself. SQLite gives free pages back to the filesystem only through `VACUUM`, and n8n has a
switch for it: **`DB_SQLITE_VACUUM_ON_STARTUP`** (default `false`; "a long running blocking operation and increases start-up time",
n8n's database environment-variable docs, which also point at it from the execution-data page; present in n8n's `database.config.ts` on
`main` on 2026-12-06, not confirmed on 2.50.7 itself, so check the startup log after setting it).

**Recommended: set it to `"true"` and leave it on.** n8n restarts on every image bump (Renovate merges them on Saturdays), every node
drain and every config change, so compaction rides on restarts that happen anyway. No CronJob, no RBAC to scale a Flux-managed
Deployment, no second writer on the volume.

What has to go with it, or it does harm:

- **No probe, on purpose.** The live Deployment has no liveness, readiness or startup probe (checked 2026-12-06 with
  `kubectl -n default get deploy n8n -o yaml`; an earlier draft of this runbook assumed app-template's defaults and wanted a startup
  probe). With none, nothing kills the container while `VACUUM` runs and n8n is not listening, so the vacuum takes as long as it
  needs. A startup probe would only add a kill deadline: a vacuum that outran it would be restarted and begun again. Do not add one
  for this. The cost is that Flux's Helm wait sees the pod Ready at once, so judge a restart by the n8n log (the editor answers
  again), not by the HelmRelease turning Ready.
- **Compact before it matters.** `VACUUM` works by building a compacted copy, so its cost and temporary space follow the *live* data,
  not the file size. On a 7 GB file holding 5 GB of dead `Readwise Flows` payload that is a long, disk-hungry start; after step 3 it is
  seconds. So: delete the history first, wait out the hard-delete delay, then restart with the switch on.
- **Where the space comes from.** `VACUUM` writes its temporary copy to SQLite's temp directory, which here is `/tmp` on the
  container's overlay filesystem (node ephemeral storage, not the `n8n` PVC): `TMPDIR` and `SQLITE_TMPDIR` are unset and `/var/tmp`
  does not exist in the image. On 2026-12-06 that overlay had 18.2G free on `hiro-cmp-04`, and the pod sets no ephemeral-storage
  request or limit. The copy is the size of the *live* data. The rewrite then goes through the WAL on the PVC (about the live data
  again). After step 3 both are well under 1 GB. If the switch is merged before the history is dropped, live data is about 5.4 GB:
  `/tmp` still fits, but the PVC would hold the 7 GB file plus a WAL of that size (about 12.5 GB of 15Gi), which is too tight. The
  order is not enforced by anything, so check the live-data size (counts on `execution_entity`, not `length(data)`) and the node's
  free ephemeral storage before the first run, and do not merge the switch until step 3 is done.
- **A limit on the damage.** If a workflow starts storing huge payloads again, the next restart would spend minutes vacuuming, and
  nothing bounds it (there is no probe), so the early warning has to come from the volume: the stock `KubePersistentVolumeFillingUp` rules
  (`kubernetes-storage` group, present in Prometheus on 2026-12-06) fire only when the PVC is nearly full, far past that point.
  Add an n8n-specific rule on `kubelet_volume_stats_used_bytes{persistentvolumeclaim="n8n"}` (for example above 5 GB, `severity:
  warning`) in a follow-up change, through the promtool route in `kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md`.
- **Keep the pruning settings** (`EXECUTIONS_DATA_MAX_AGE: 336`, `EXECUTIONS_DATA_PRUNE_MAX_COUNT: 10000`), and for any workflow that
  handles big payloads, set *Save successful production executions* to *Do not save*.

Considered and rejected:

| Option | Why not |
|---|---|
| CronJob that scales n8n to zero and runs `VACUUM INTO` | Needs RBAC on a Flux-managed Deployment (Flux fights the replica count), a pod sharing a ReadWriteOnce volume, and a file swap that no one has rehearsed |
| A weekly `rollout restart` CronJob to force the vacuum | Not needed while Renovate bumps n8n weekly; revisit if n8n pins or the cadence slows |
| Move n8n to PostgreSQL (the cluster has CloudNativePG) | The structural fix: no file to compact, and n8n's own advice for production. It is a migration project (export workflows and credentials, import, same encryption key), so it is a separate decision, not part of this upgrade |

**One-shot first compaction.** Order: retire `Readwise Flows`, drop its executions, wait an hour, take a Longhorn backup, merge the
change that adds `DB_SQLITE_VACUUM_ON_STARTUP: "true"` (no probe, see above), and watch `kubectl -n default logs deploy/n8n -f` and
`du -sh` on the database file afterwards. That merge is its own PR, on 2.50.7, before the 3.4.4 bump.

**Result of the first compaction (2026-12-07 03:00 UTC, which was the evening of 2026-12-06 here; #1215).** `DB_SQLITE_VACUUM_ON_STARTUP` is honoured on 2.50.7: `database.sqlite` went
from 7,060,660,224 bytes to 80,842,752 (77 MB), and the PVC from 7.2 GB used to 237 MB (2% of 14 GB). The pod was Ready in about
20 seconds and the editor answered `{"status":"ok"}` at once, so on a small database the vacuum is not noticeable. Two traps when
checking it:

- **The file shrinks a minute or two after the start, not at once.** In WAL mode the compacted pages sit in the WAL until a
  checkpoint truncates the main file. Straight after the restart `ls -l` still showed 7.06 GB and a 138 MB WAL, which looks like a
  vacuum that did nothing. A read-only `PRAGMA page_count` (19,737 pages of 4 KB, `freelist_count` 0) showed it had worked; the
  file followed within a minute.
- **n8n logs nothing about it at `N8N_LOG_LEVEL: warn`.** Judge it by the file size and `PRAGMA freelist_count`, not the log. The image
  has no `sqlite3` binary; a `node` one-liner against `.pnpm/sqlite3@5.1.7/node_modules/sqlite3` (open `OPEN_READONLY`) runs the
  pragmas safely on the live file.

## Phase 2: manifest changes that ship on 2.50.7 first

These are safe on 2.x (the variables are read now or ignored), so each can merge ahead of the upgrade and soak. No image bump.
Steps 1 to 4 are in `kubernetes/apps/default/n8n/` and `.renovaterc.json5` (one PR); step 5 is in `kubernetes/flux/` (its own PR).

1. **PVC growth: not needed.** *Phase 1b* shrank the database well below the free space, so `pvc.yaml` is unchanged.
2. **Pin nothing.** The task timeout, the Compression limits and `N8N_UNVERIFIED_PACKAGES_ENABLED` are left at the 3.x defaults
   (*Migration Report triage*; the package setting was added in #1221 and removed again before the cutover).
3. **Shrinking the database** is Phase 1b, ahead of this phase.
4. **Renovate guard.** Add an n8n `automerge: false` rule to `.renovaterc.json5` (as for Longhorn, Silo and Cilium minors), with a
   comment: n8n's migrations and re-encryption are one-way, so no unattended Saturday merge. Without it, 3.x minors and patches
   auto-merge once 3.x is on `main`.
5. **Switch off Flux's rollback for n8n.** Add a second patch to the `cluster-apps` Kustomization in
   `kubernetes/flux/cluster/ks.yaml`, next to the Longhorn one (target `name: n8n`): `spec.upgrade.strategy.name: RetryOnFailure`.
   That strategy retries a failed upgrade every 5 minutes "without applying any remediation" (helm-controller docs), so a failed 3.x
   upgrade stays on 3.x and waits for the restore instead of racing it. It is open as #1212. This is the one change here that touches
   `kubernetes/flux/`, which the instructions say to leave alone unless asked, so it is its own PR; it must be on `main` and reconciled
   before #1019 merges. Check it took effect: `kubectl -n default get hr n8n -o jsonpath='{.spec.upgrade.strategy}'`. **It is
   temporary**: it lives in the parent Kustomization (an app-local `patches:` block would be replaced by it, tested with
   `kubectl kustomize`), so every child Kustomization carries a copy of the entry, and while it is on, a bad n8n bump stays failed
   and retries instead of rolling back. Remove it in its own PR 14 days after the cutover (*After the upgrade*; tracked as
   [revisit-register](revisit-register.md) row 27). Not tested by forcing a failed upgrade.

## Phase 3: rehearse on a copy

> **The copy must have no way out.** It holds your real workflows, credentials and encryption key, and n8n activates every published
> workflow on start. With network access it would run the digests, the Todoist and Gmail flows and the Telegram alerts for real. Use a
> Docker network created with `--internal` and prove it is closed before the first start: from a container on it, a TCP connect to
> `1.1.1.1:443` and to a LAN address must fail, and `api.telegram.org` must not resolve.

1. **Copy from a Longhorn backup, never from the live pod.** Create a throwaway `Volume` in `storage` with `spec.fromBackup` set to the
   backup's `status.url` and one replica, wait for `status.restoreRequired: false`, then a `PersistentVolume`, claim and busybox pod in
   a throwaway namespace. Stream it straight into a Docker volume, so no credential file lands in a host folder:
   `kubectl exec <pod> -- tar cf - -C /data . | docker run --rm -i --user 0 -v <volume>:/d --entrypoint sh <n8n image> -c 'tar xf - -C /d && chown -R 1000:1000 /d'`.
   Delete the namespace, the `PersistentVolume` and the Longhorn volume afterwards.
2. Start the target image on that volume with the HelmRelease's env, except `N8N_PORT=5678`, `N8N_PROTOCOL=http` and
   `N8N_SECURE_COOKIE=false`, and `N8N_LOG_LEVEL=info` to see the migrations. Time it until `/healthz/readiness` answers.
3. Compare counts before and after (workflows, active, credentials, executions), and read `workflow_publication_trigger_status` for
   triggers that did not activate. A scheduled run that fails on DNS is the sign that triggers fire.
4. Import a small probe workflow and run it with `n8n execute --id=...` (with the server running, give the CLI its own
   `N8N_PORT` and `N8N_RUNNERS_BROKER_PORT`; `--rawOutput` prints nothing at `N8N_LOG_LEVEL=error`). A Code node, a few expressions, the
   Readwise node and an HTTP Request using `readwiseApi` cover the task runner, the expression engine and the community package. A DNS
   error from the last two means they loaded and reached the request.
5. For the editor, publish the port through a forwarder: a second container on the default bridge, published to `127.0.0.1` only, then
   connected to the internal network. Ports published directly on an internal network do not work.
6. Remove the containers, volumes and network. The Docker volume holds the encryption key.

**Result (2026-12-09 UTC, backup `backup-1912ceac9a0d4c94`, `3.4.5` on arm64; the cluster is amd64):**

| Check | Result |
|---|---|
| Start to ready | 17 s, 4 migrations, no restart, about 470 MiB in use after one scheduled run |
| Counts before and after | Same: 36 workflows, 11 active, 19 credentials, 2,309 executions |
| `binaryData` ➔ `storage` | Renamed (12.5 MB) |
| Triggers | 32 activated, no errors; the 10-minute puller fired and failed on DNS, which started the Error Workflow |
| Code node and expressions | Correct, including luxon time zones and `$jmespath` |
| Readwise node and `readwiseApi` | Loaded, with and without `N8N_UNVERIFIED_PACKAGES_ENABLED` |
| Metrics | `n8n_workflow_info`, `n8n_active_workflow_info` and the per-workflow event counters present |
| `News Follow-up Chat` | Unauthenticated page redirects to `/mcp-oauth/authorize`, the same as live 2.50.7 |
| Log errors | Only failed lookups of `api.n8n.io` and telemetry, as expected offline |

**Not covered:** any call that leaves the container (so credentials were not proved against their services), the SSRF guard on cluster
addresses, the Content Security Policy behind the real proxy, and clicking through the editor.

## Phase 4: cutover

Pick a quiet day, not a Saturday (the Renovate wave merges then; [runbook-renovate-prs](runbook-renovate-prs.md)) and not in a Talos or
Longhorn maintenance window. Have `kubectl` working and `task cluster:health` green first.

0. **Gate: Flux's rollback must be off for n8n. Do not merge otherwise.**
   `kubectl -n default get hr n8n -o jsonpath='{.spec.upgrade.strategy}'` must show `"name":"RetryOnFailure"`. If it shows
   `RemediateOnFailure`, the patch from Phase 2 step 5 is not live: stop. Without it, a 3.x start that fails readiness gets 2.50.7 reinstalled over
   the migrated file before the manual `suspend` in step 5 can win the race.
1. **Check #1019's title.** It must read `2.50.7 ➔ 3.4.5`. If it names another version, rebase it from the Dependency Dashboard (issue
   #1) after the cap in `.renovaterc.json5` is on `main`.
2. **Fresh backup.** Trigger a Longhorn backup of the `n8n` volume and wait for `Completed`
   (`kubectl -n storage get backups.longhorn.io -l backup-volume=n8n`). The daily one is up to 24 hours old.
3. **Merge #1019 by hand.** Flux applies it within a minute or two; do not run `flux reconcile`.
4. **Watch**, read-only: `kubectl -n default get pods -l app.kubernetes.io/name=n8n -w`, `kubectl -n default logs deploy/n8n -f`,
   `flux -n default get hr n8n`.
5. **If it is not healthy in a few minutes (or the log shows a migration error):**
   1. `flux -n default suspend hr n8n`, so remediation cannot reinstall 2.50.7 over a migrated file.
   2. Scale the Deployment to zero, restore the `n8n` volume from the backup in step 2 (Longhorn UI: restore the backup to a new volume,
      then point the PVC at it, as [lifeos-grafana](lifeos-grafana.md) describes for its PVC; this exact sequence is untested for n8n,
      so read it before the day), and set the image back to `2.50.7` in Git.
   3. Resume the HelmRelease only once Git and the volume agree.

**Result (2026-12-09 UTC).** #1019 merged 04:27:30. Flux applied it within a minute; the pod pulled the image in 1m18s (the
10m timeout from #1223 was not needed) and n8n answered `/healthz` at 04:30:53, so the outage was about 2.5 minutes. No rollback and no
restore. Counts, triggers and metrics matched the rehearsal. **Do not run the `n8n` CLI inside the live pod:** an
`n8n export:credentials` there hung for over three minutes (probably a second n8n process starting up against the live file with
`DB_SQLITE_VACUUM_ON_STARTUP`; not confirmed) and had to be killed. Run CLI checks on a copy (*Phase 3*).

## Verify

1. Pod Ready, no restarts; the log shows the storage rename once and no activation errors.
2. The UI loads and the workflow list matches the pre-upgrade export count; credentials open without a decryption error.
3. `/metrics` still serves `n8n_workflow_info`, `n8n_active_workflow_info` and the event-bus counters, and the n8n dashboard and
   `PrometheusRule-n8n` series are not empty ([n8n](n8n.md), the Error Workflow section; the `N8N_METRICS_*` variables are not covered by
   the 3.0 breaking-changes page, so this is a real check).
4. One production webhook (through `workflow-hook`), one scheduled run, and the Error Workflow (force a failure).
5. The Readwise node still loads, and one HTTP Request that uses the `readwiseApi` credential succeeds (a digest's `Save To Reader`).
   Open the `News Follow-up Chat` page and send one message.
6. **Outbound calls to cluster addresses** (the SSRF guard): the Ollama call, Gotenberg, the Postgres warehouse writes, and the MCP
   servers. If a call is blocked, add the host to `N8N_SSRF_ALLOWED_HOSTNAMES` or its range to `N8N_SSRF_ALLOWED_IP_RANGES`, and keep
   `default` in `N8N_SSRF_BLOCKED_IP_RANGES`.
7. **Claude's n8n MCP server** (`mcp/mcp-n8n`) lists and reads workflows against 3.4.5.
8. Dependents that call n8n or are called by it: `default/gotenberg`, `default/ollama`, `default/pocket-bridge`,
   `default/hermes-ai-agent`, the calendar and warehouse flows ([lifeos-calendar](lifeos-calendar.md),
   [lifeos-warehouse](lifeos-warehouse.md)) and the queue puller ([event-gateway](event-gateway.md)). Their NetworkPolicies allow only
   the n8n pod, so a changed pod label would show here as a hang.

## After the upgrade

- **Remove the rollback patch** (#1212; done 2026-12-23) 14 days after the cutover, if no n8n upgrade has failed in that time: delete the `n8n` entry
  from `kubernetes/flux/cluster/ks.yaml` and revisit-register row 27 (move it to *Closed*), in their own PR, then check
  `kubectl get hr -A -o custom-columns=NAME:.metadata.name,STRATEGY:.spec.upgrade.strategy.name` shows `RemediateOnFailure` for
  `n8n` again. Put the cutover date in the *Log* so the 14 days can be counted.
- **Docs.** Update the status line and the *n8n 2.x gotchas* in [n8n](n8n.md) (re-check each on 3.4.5: the CLI `execute` and
  `publish:workflow` behaviour, the Code node `require`, the HTTP Request `sendBody` quirk), and change the offline recipe's tag.
- **Renovate.** When 3.5 (or later) is promoted to stable (a GitHub release without the pre-release flag, and no `release-prerelease`
  marker in its body), remove the `< 3.5.0` cap so the line moves again. Keep `automerge: false` for n8n until you trust the cadence.
- **`WEBHOOK_URL`.** The 2.50.7 startup log already says to use `N8N_WEBHOOK_URL` instead (checked 2026-12-06). Switch it in a
  separate change and check one production webhook; not a 3.0 break.
- **Task runner mode.** 2.x already warns that the internal runner mode (`N8N_RUNNERS_MODE`) is deprecated. Not a 3.0 break; read
  n8n's task-runner page before a later 3.x removes it.
- **Chat Hub** is off by default in 3.x and removed in 4.0. The owner does not want it (*Migration Report triage*).
- **Readwise package (optional).** Replacing `n8n-nodes-readwise` with HTTP Request nodes and a Header Auth credential would let
  `N8N_UNVERIFIED_PACKAGES_ENABLED` go back to the default.
- Move this doc's status to **historical** and fill in the log.

## Log

| Date | Step | Result |
|---|---|---|
| 2026-12-06 | `Readwise Flows` disabled, execution history deleted, hour's wait, Longhorn backup `n8n-pre-vacuum-20261206-2046` (9.16 GB, Completed) | Done |
| 2026-12-07 03:00 UTC | #1215 merged: vacuum on startup (evening of 2026-12-06 local) | `database.sqlite` 7.06 GB to 77 MB, PVC 7.2 GB to 237 MB; 11 active workflows unchanged; 0 restarts |
| 2026-12-07 | Migration Report on 2.50.7, workflow findings fixed by the owner, instance rules triaged | 0 affected workflows; one setting needed (`N8N_UNVERIFIED_PACKAGES_ENABLED`) |
| 2026-12-09 | Longhorn volume trimmed ([gotchas-storage](gotchas-storage.md)), then backup `backup-1912ceac9a0d4c94` | Volume 9.3 GB to 1.25 GB; backup 9.16 GB to 1.34 GB |
| 2026-12-09 | Offline rehearsal on `3.4.5` (*Phase 3*) | Passed; editor click-through left to the owner |
| 2026-12-09 04:27 UTC | Prep #1223 merged (package setting dropped, 10m timeout, no Renovate automerge); backup `n8n-pre-cutover-20261209` (1.35 GB, Completed); #1019 merged at 04:27:30 | 3.4.5 live at 04:30:53, 0 restarts, 36 workflows / 11 active / 19 credentials unchanged, 32 triggers activated, Health inbox puller succeeded at 04:34:33 |
| 2026-12-09 | **Cutover date for the 14-day rule: remove the rollback patch on or after 2026-12-23** | Done 2026-12-23 |
| 2026-12-09 06:57 UTC | Soak check, 2.5 h after cutover | 0 restarts. Health inbox puller succeeded on all 21 runs; Todoist Metrics, Gmail to Obsidian and Package Delivery also succeeded. **The digests did not run at 06:00 UTC because n8n's timezone is America/Chicago: their `0 6 * * *` fires at 12:00 UTC.** First check of them is 12:00 UTC |
| 2026-12-09 12:39 UTC | First digest runs on 3.4.5 | Sports Digest and Tech News Digest both succeeded at 12:00 UTC (FreshRSS MCP, Anthropic and `readwiseApi` all worked). 0 restarts in 8 h; Health inbox puller still succeeding |
| 2026-12-23 | Soak review and rollback patch removal | Helm revisions 102 to 105 all succeeded, none failed; `n8n` HelmRelease back on `RemediateOnFailure` |
