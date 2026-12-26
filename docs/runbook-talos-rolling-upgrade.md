# Runbook: rolling a Talos release across the five nodes

For a `talosVersion` bump in `talos/topf.yaml` (first written for v1.14.5 ➔ v1.14.7, 2026-11-25), rolled one node at a time with
`task talos:upgrade-node`. A Kubernetes bump is `task talos:upgrade-k8s` and is not covered here; step 1 of *Before the first node*
tells you whether you need one. **Its backups are the same:** do step 6 before it and [the prune](#prune-the-pre-upgrade-backups) after it.

**What has been exercised.** The read-only commands below (role lookups, `status`, dry runs) were run against the live cluster on
2026-11-25. The roll itself was run once, v1.14.7 ➔ v1.14.8 on 2026-12-19 UTC, **without `topf` or `task`** (neither was installed on
the Mac that drove it): see *Upgrading a node without `topf` or `task`*, *Scaling workloads to zero first* and the *Roll log*. The `topf upgrade` path below is still unexercised; the statements about it
come from reading topf's docs page ([upgrade](https://postfinance.github.io/topf/main/commands/upgrade/)), not from running it;
`topf upgrade --help` is the check.

## What a roll does to the cluster

- **Four nodes are control-plane nodes and etcd members; `hiro-cmp-06` is a worker.** Quorum is 3 of the four members, so one
  control-plane node out is the limit and two out loses quorum (`hiro-cmp-04` was removed on 2026-12-23). Never start a control-plane node while another is still out. The worker
  has no etcd member, no apiserver and no VIP, so it does not count toward quorum and cannot be the etcd leader or VIP holder; it can
  hold Longhorn replicas and, if one is ever scheduled there, a Postgres instance (check `task pg:status`).
- **`topf upgrade` on one node** (topf docs, defaults): pulls the installer image from Image Factory (the node needs egress),
  installs it, cordons and drains the Kubernetes node (`--drain` is `true`, `--drain-timeout` is `5m`), reboots with kexec, waits
  `--stabilization-duration` (`30s`) for the node to stay ready, then uncordons. It asks for confirmation per node. It skips a node
  whose version and schematic already match `topf.yaml`. If the drain fails it aborts with the node left cordoned and nothing
  rebooted. Talos 1.13 and later checks etcd health server-side, so `--force` does nothing here.
- **It does not wait for Longhorn or Postgres.** Nothing between nodes checks volume health or replication; the 30 s is only
  "the node stayed ready". The gate between nodes is `task node:predrain` for the next node, run by you.
- **`--delete-if-eviction-fails` is not exposed by the task, and should stay that way.** It deletes pods with DELETE instead of
  EVICT, which bypasses the PodDisruptionBudgets that protect the Postgres primary and Longhorn's instance managers.
- **Longhorn during the drain.** `nodeDrainPolicy: allow-if-replica-is-stopped` means a drain does not evict replicas. Volumes
  with one replica (the three Postgres instances, thanos-compactor, metube) are down until their node is back; volumes with two
  (Prometheus, Loki, the recording-annotator MinIO, the shared MinIO) run on one copy meanwhile. Nothing can relocate either.
  `task longhorn:maintenance` stops Longhorn from rebuilding the three-replica volumes elsewhere while the node is out, with one gap
  (next bullet).
- **Maintenance mode does not stop locality rebuilds.** All 29 Longhorn volumes have `spec.dataLocality: best-effort` (checked
  2026-11-25), which makes Longhorn keep a replica on the node where a volume's pod runs. When a drain reschedules a pod onto
  another node, that node gets a new replica and a rebuild, whatever the three maintenance settings say. Seen on cmp-01 on
  2026-11-25: replicas rebuilt with maintenance on. The cause is diagnosed from the volume specs, not isolated by a test, and what
  Longhorn does with the extra replica afterwards has not been observed. It adds a copy, it does not remove one, but it costs
  rebuild I/O. The task does not cover this: making `longhorn:maintenance` save, disable and restore per-volume `dataLocality` is
  an open follow-up, and `scripts/longhorn-replica-evict.sh` already patches that field on attached volumes. Check the count with
  `kubectl -n storage get volumes.longhorn.io -o custom-columns='LOCALITY:.spec.dataLocality' --no-headers | sort | uniq -c`.
- **Postgres during the drain.** Draining the primary's node makes CloudNativePG switch over first
  ([postgres-failure-modes §2](postgres-failure-modes.md)). The instance on a rebooting node is down for the whole reboot.

## Order

Read the three roles live before every node (commands under *For each node*). Then:

0. **`hiro-cmp-06` (the worker) first**, once it has joined and is healthy. It has none of the three roles, and nothing about its
   reboot touches etcd, so it is the cheapest rehearsal of the sequence. Skip this step until it exists in the cluster
   ([runbook-talos-add-worker](runbook-talos-add-worker.md)); a node that is in `topf.yaml` but not yet joined makes the commands
   below fail against `192.168.25.26`.
1. Control-plane nodes with **none** of the three roles (etcd leader, API VIP holder, a Postgres instance) go next, lightest Longhorn load first.
2. Then the VIP holder and nodes with a Postgres **replica**.
3. The Postgres **primary's** node after at least one replica node is done, and move the primary yourself first (step B2), onto an
   instance on an already-upgraded node, so it moves once. Left to the drain it would go to whichever replica is most advanced,
   possibly on a node still to be upgraded, which costs a second switchover.
4. The **etcd leader last**, so leadership changes once, onto an upgraded node.

The three roles cannot all be last, so the leader gets that place and the VIP (a few seconds of API blips, retry) and the primary
(one switchover) take the rest. Node names map to IPs: `hiro-cmp-01` to `-06` are `192.168.25.21` to `.26` (`-06` is the worker; there is no `-04`/`.24` since 2026-12-23).

**Example, 2026-11-25** (a snapshot, not a rule; re-read before using): etcd leader cmp-03, VIP cmp-02, Postgres primary cmp-05
with replicas on cmp-02 and cmp-03, so cmp-01, cmp-04, cmp-02, cmp-05, cmp-03. Replicas / attached Longhorn volumes per node that
day: cmp-01 5/3, cmp-04 16/4, cmp-02 16/5, cmp-05 22/9, cmp-03 14/3.

**cmp-05 is the slow one.** Its system disk (`/var`: image store, kubelet, etcd) is one spinning SAS disk, about 16 ms mean write
latency and a ~50 ms p99 etcd WAL fsync against 1-2 ms and 4-15 ms elsewhere; it is fine alone and collapses under parallel image
pulls, which is exactly what a node returning from reboot does. Expect its reboot-to-Ready to be the longest and
`NodeSystemDiskWriteLatencyHigh` to fire. Its Longhorn data disk is a different, healthy disk. Do not restart containerd or the
kubelet or delete pods to speed it up. Measurements and what is under it: [runbook-node-disk-slow](runbook-node-disk-slow.md)
(*What normal looks like*, *Facts that are easy to get wrong*).

## Before the first node

Once, from a shell with the repo's mise environment (`KUBECONFIG`, `TALOSCONFIG`, `SOPS_AGE_KEY_FILE` set; tools on the PATH):

```bash
export IPS=192.168.25.21,192.168.25.22,192.168.25.23,192.168.25.25,192.168.25.26
export CP_IPS=192.168.25.21,192.168.25.22,192.168.25.23,192.168.25.25                 # etcd commands: a worker has no etcd
```

**1. The target is merged and the versions are what you think.**

```bash
git pull --ff-only
grep -E '^(talosVersion|kubernetesVersion):' talos/topf.yaml
talosctl -n $IPS version --short | grep -E 'NODE|Tag' | paste - - | awk '{print $2, $4}'
kubectl get nodes -o wide
```

Every node (six, once `hiro-cmp-06` has joined) should print the old Talos tag, and the kubelet version in `kubectl get nodes` should equal `kubernetesVersion`. If it
does not, `task talos:upgrade-k8s` is a separate job: do it after the Talos roll, not interleaved. On 2026-11-25 all five nodes (there was no worker yet) were
on v1.14.5 and the kubelets already on v1.37.2, so only Talos needed rolling.

**2. Read the release notes** for every release between the running tag and the target (method and traps:
[talos/AGENTS.md](../talos/AGENTS.md), *Checking a Talos release before rolling it*):

```bash
gh release view v1.14.6 -R siderolabs/talos --json body --jq .body
gh release view v1.14.7 -R siderolabs/talos --json body --jq .body
```

**3. Render check and dry run.** `talosctl upgrade` does not regenerate config, so this is a sanity check on the contract, not a gate.

```bash
task talos:validate
task talos:upgrade-node IP=192.168.25.21 DRY_RUN=1
topf upgrade --help | grep -E 'drain|stabilization|confirm'
```

The dry run should say the node goes from the running version to the target. The `--help` check is the one that confirms the topf
defaults quoted above.

**4. Baseline.** Find out what is already wrong, so the roll does not get blamed for it.

```bash
task cluster:health
task pg:status
```

`task pg:status` shows the primary and the node of each instance: all three `Ready`, a recent base backup. Run
`kubectl cnpg version` too: step B2 needs the `kubectl-cnpg` plugin, and `unknown command "cnpg" for "kubectl"` means it is not
installed (install it below). Look at what already fires (Alertmanager or Grafana). High CPU *requests* on a node (cmp-03 had 87%
on 2026-11-25) no longer alert until 95% ([gotchas-observability](gotchas-observability.md), *Node request alerts*).

**Installing `kubectl-cnpg`.** On 2026-11-25 it was in neither the Mac shell nor the devcontainer, and it is not in `.mise.toml`.
Match the operator's version (`kubectl -n database get deploy cloudnative-pg -o jsonpath='{.spec.template.spec.containers[0].image}'`
printed an image ending in `:1.30.2`). In the arm64 devcontainer, as root, for 1.30.2:

```bash
mkdir -p /tmp/cnpg && cd /tmp/cnpg && curl -sSfLO https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v1.30.2/kubectl-cnpg_1.30.2_linux_arm64.tar.gz && tar -xzf kubectl-cnpg_1.30.2_linux_arm64.tar.gz && install -m 0755 kubectl-cnpg /usr/local/bin/kubectl-cnpg && cd - && kubectl cnpg version
```

The release page lists a build for each OS and architecture, plus `.sig` files if you want to verify the download. The asset name
was read from the release, but the tarball layout (a top-level `kubectl-cnpg`) was not checked: `tar -tzf` shows it. A devcontainer
rebuild removes a binary installed this way; adding the plugin to `.mise.toml` or the devcontainer would keep it, and has not been done.

**5. Record the Longhorn spread** so you can compare after the roll:

```bash
kubectl -n storage get replicas.longhorn.io -o custom-columns='NODE:.spec.nodeID' --no-headers | sort | uniq -c
kubectl -n storage get volumes.longhorn.io -o custom-columns='NODE:.status.currentNodeID' --no-headers | sort | uniq -c
```

**6. Prune the last upgrade's backups, then take fresh ones.** Nothing else removes what `backup-all` leaves, so clear what an earlier
upgrade left behind first, the day before if you can: merging snapshots loads the disks and needs extra space while it runs (up to
about 14 GiB for a 71 GiB snapshot, 2026-12-25). Rules: [Prune the pre-upgrade backups](#prune-the-pre-upgrade-backups).

```bash
task longhorn:backup-prune delete=true
```

**Go on only when it ends with `All snapshot merges are finished.`** (or had nothing to delete). After `STOPPED` or `STILL MERGING`,
wait and run it again.

The nightly job runs at 2:45 AM; this makes the S3 copy minutes old.

```bash
task longhorn:backup-all
```

Postgres has its own continuous WAL archive and base backups to S3 (`task pg:status` lists them).

**7. Quiet Longhorn.** Check what it would do, then do it. `mode=status` afterwards shows `Maintenance: ON`.

```bash
task longhorn:maintenance mode=on dry_run=true
```

```bash
task longhorn:maintenance mode=on
```

This does not stop the locality rebuilds described under *What a roll does to the cluster*: expect some, and watch for them in
step D of each node.

**8. Alerts.** A normal reboot is back before the usual `for:` windows run out (`LonghornNodeNotReady`, `LonghornManagerDown`,
`LonghornVolumeUnhealthy`, `NodeExporterDown` 10 m; `PostgresReplicationDegraded` 15 m, from the rule files; the stock
`KubeNodeNotReady` and `KubeNodeUnreachable` are 15 m upstream, not read from this cluster), so a silence is optional. Make one for
a node you expect to take longer than about 10 minutes (cmp-05), or if you do not want the pages. A `label=node=<name>` scopes
only alerts that carry a `node` label, so leave it off for the Longhorn and Postgres alerts. Keep the id it prints.

```bash
task alerts:silence matcher="KubeNodeNotReady|KubeNodeUnreachable|LonghornNodeNotReady|LonghornManagerDown|LonghornVolumeUnhealthy|NodeExporterDown|PostgresReplicationDegraded|NodeSystemDiskWriteLatencyHigh" duration=60m comment="Rolling Talos v1.14.7, hiro-cmp-05"
```

**9. Hold still.** Do not start in Saturday's Renovate wave ([runbook-renovate-prs](runbook-renovate-prs.md)), merge nothing for the
window, and in particular no Longhorn chart bump while maintenance is on.

## For each node

Take `<name>` and `<ip>` from the order you settled on (`hiro-cmp-01` is `192.168.25.21`, and so on).

**For `hiro-cmp-06` (the worker):** skip A (it holds no role), run B (`task node:predrain node=hiro-cmp-06`; the script treats a
non-control-plane node as having no etcd to check), skip B2 unless `task pg:status` shows an instance there, then C and D. In D
the `readyz` curl does not apply (there is no apiserver on a worker); `etcd status` against `$CP_IPS` should still show the same five
members.

**A. Re-read the three roles.** Any of them can have moved since the last node.

```bash
talosctl -n $CP_IPS etcd status | awk 'NR>1 && $2==$8 {print "etcd leader:", $1}'
for ip in 21 22 23 25; do   # control-plane nodes only: the VIP is never on a worker
  talosctl -n 192.168.25.$ip get addresses | grep -q '192.168.25.20/32' && echo "API VIP: 192.168.25.$ip"; done
task pg:status
```

If the node you planned is now the etcd leader and is not the last one, either swap it with a later node or use `forfeit=true` in B.

**B. Gate.** It checks that every other node is Ready, etcd is healthy with one agreed leader that is not this node, no
zero-disruption PodDisruptionBudget covers the node, every attached Longhorn volume is healthy, and where the Postgres primary is.
A `BLOCK` means stop. What it printed for each node on 2026-11-25 (read-only runs):

- Every node: a `WARN` that the Longhorn instance-manager PDB reads 0 until the node is cordoned. Expected.
- cmp-02, cmp-03, cmp-04 and cmp-05: a `WARN` that the node holds the only replica of a volume and "their pods stay down until
  the node is back". Expected: those are the single-replica volumes.
- The etcd leader (cmp-03): `BLOCK ... is the etcd leader`. Use `forfeit=true` below.
- The Postgres primary's node (cmp-05): `BLOCK PDB database/postgres-primary allows 0 disruptions`, plus a `WARN` that the drain
  forces a failover. Do step B2 first.

```bash
task node:predrain node=<name>
```

For the last node, or any node that holds the leader, move leadership off first (this is the only thing the task changes):

```bash
task node:predrain node=<name> forfeit=true
```

`forfeit-leadership` takes no target: raft picks any other member as the successor, so you cannot choose it, and forfeiting again
only to steer it is a second leader change. If cmp-05 wins, the leader sits on the slowest disk until the next election (see
*Order*); that works, so take it. Leadership can also move back on its own, so re-read the leader (the first command of step A)
right before step C, and forfeit again only if the node you are about to upgrade has it.

**B2. Only if the node holds the Postgres primary:** move the primary off it first, to an instance on an already-upgraded node,
then run the gate again. The gate's `BLOCK` is the static PDB; it should let go once CloudNativePG switches over, but whether a
cordon triggers that switchover has not been observed here ([postgres-failure-modes §5](postgres-failure-modes.md)), so do not
leave it to the drain.

```bash
kubectl cnpg promote postgres <instance-on-an-upgraded-node> -n database
task pg:status
task node:predrain node=<name>
```

`pg:status` must show the primary on the other node and all three instances `Ready` before you go on. Install the plugin first
(*Before the first node*, step 4). Without it there is an untested fallback: `kubectl cordon <name>`, watch `task pg:status` for a couple of minutes, and if the primary has not moved
`kubectl uncordon <name>` and install the plugin instead.

**C. Run it.** It asks for confirmation, then drains (up to 5 minutes), installs, reboots, waits 30 s and uncordons. In a second
terminal, `kubectl get nodes -w` shows the node go `SchedulingDisabled`, `NotReady`, `Ready`.

```bash
task talos:upgrade-node IP=<ip>
```

**D. Verify the node.** All of these before you touch the next one.

```bash
kubectl get node <name>
talosctl -n <ip> version --short | grep -E 'NODE|Tag'
curl -sk -o /dev/null -w '%{http_code}\n' https://<ip>:6443/readyz
talosctl -n $CP_IPS etcd status
```

The node must be `Ready` and not `SchedulingDisabled`, on the new tag, `readyz` must answer 200 or 401, and `etcd status` must show five
members agreeing on one leader with nothing in `ERRORS`. Then storage, Postgres and scheduling:

```bash
task longhorn:maintenance mode=status
task pg:status
kubectl get pods -A --field-selector=status.phase=Pending
```

Wait until no volume reads `degraded` (the `unknown` ones are detached volumes, five on 2026-11-25), all three Postgres instances
are `Ready`, and nothing is stuck `Pending`. A volume whose pod moved while the node was out may also be rebuilding a locality
replica on its new node, even with maintenance on; wait for that too.

**E. Next node.** Its `task node:predrain` in step B is the gate: it refuses while a volume is still resyncing.

Notes for particular nodes:

- **The VIP holder** (cmp-02 on 2026-11-25): `kubectl` and `flux` against `192.168.25.20` hang for a few seconds while the VIP moves.
  Retry. After it is back, re-read the VIP holder in step A: it may have landed on a node still to be upgraded.
- **The Postgres primary's node** (cmp-05 on 2026-11-25): step B2 moves the primary first, so the drain finds only a replica and
  the write gap is the switchover, not the drain. If the drain still waits on `postgres-primary`, the primary is back on this
  node: stop and re-read the roles. Background: [postgres-failure-modes §2](postgres-failure-modes.md).
- **cmp-05**: the longest reboot, the heaviest drain (22 replicas, 9 attached volumes, thanos-compactor on its only replica) and the
  node-disk alert; see *Order*. Pods may land on cmp-01, which was near 97% memory in the 2026-10-08 incident (talos/AGENTS.md).
- **The last node**: `forfeit=true` in B, so leadership moves once, onto an upgraded node.

## Upgrading a node without `topf` or `task`

Used on 2026-12-19 because `mise`, `task`, `topf` and `yq` were absent on the driving Mac. The installer image is the one in the node's
own config with the tag changed, so the schematic is unchanged. Read it without printing the config (a positive match prints only that
string; see *Never print a rendered config* in [talos/AGENTS.md](../talos/AGENTS.md)):

```bash
talosctl -n <ip> get machineconfig -o yaml | grep -o -E 'factory\.talos\.dev/[a-z-]*/[0-9a-f]{64}:v[0-9.]+' | sort -u
talosctl -n <ip> upgrade --image factory.talos.dev/metal-installer/<schematic-id>:<new-tag> --wait --timeout 25m
```

This `talosctl` drains and uncordons the node itself (the output ended `waiting for node to become Ready`, `uncordoning node`,
`node uncordoned`), so a node you cordoned and drained earlier ends up uncordoned. It does not check Longhorn or Postgres.

Other things that differ on a Mac with only `kubectl`, `talosctl` and Docker:

- `scripts/cluster-healthcheck.sh` needs bash 4 (`local -A`) and fails on macOS bash 3.2 with `debug: unbound variable`. Run it in the
  devcontainer; otherwise check nodes, Flux, Pending pods and volume robustness by hand.
- `scripts/longhorn-backup-all.sh`, `longhorn-maintenance.sh`, `node-predrain-check.sh` and `alertmanager-silence.sh` run on bash 3.2.
  `node-predrain-check.sh --node <name> --forfeit-etcd` is the script form of `task node:predrain ... forfeit=true`. The silence script
  needs a `jq` on the PATH (a Docker-backed wrapper script worked; a shell alias does not reach scripts).
- `kubectl cnpg` was not installed. It was downloaded for one session (`kubectl-cnpg_1.30.2_darwin_arm64.tar.gz`, 22 MB, from the
  CloudNativePG release matching the operator) and run from a scratch directory. Installing it is still an open item (step 4).

## Scaling workloads to zero first

Longhorn rebuilds a replica for every volume that was attached while its node went down. A volume that is **detached** has nothing
to rebuild: `offline-replica-rebuilding` is false (checked 2026-12-19), so its replicas just sit stopped until the volume is attached
again. Scaling the writers of the big volumes to zero before the roll removed the biggest "replication wave" (the 99 GB MinIO
volume), and the roll then needed only small serial rebuilds (about 1.4 GB n8n and a few tiny volumes, one at a time under the
maintenance limit of 1, a few minutes per node).

What was scaled down on 2026-12-19, in this order, with the reason. Record the original replica counts first.

| Order | Workload | Volume | Why |
|---|---|---|---|
| 1 | `thanos-compactor`, `thanos-storegateway`, `thanos-query` | 30 GB scratch (compactor) | They only use MinIO; the compactor is batch work |
| 2 | `loki` and its two caches | 10 GB | Loki's object store is MinIO. **See the warning below** |
| 3 | `minio` | 120 GB (99 GB used), 2 replicas | The largest rebuild by far |
| 4 | `ollama`, `obsidian`, `qbittorrent`, `metube` | 8 GB, 5+20 GB, 4 GB, 20 GB | Large, non-critical, 3 replicas (metube 1) |

Kept running on purpose: **Postgres** (CloudNativePG handles it; step B2), **n8n** (event path, 3 replicas, small) and Prometheus
(scaling it blinds the alerts that watch the roll).

- **Check `persistentVolumeClaimRetentionPolicy` on every StatefulSet before scaling it to 0.** `loki` had `whenScaled: Delete`
  (the chart default; the two Loki caches have `Retain`), so scaling it to 0 **deleted its PVC and the Longhorn volume**. The Loki
  HelmRelease now sets `singleBinary.persistence.whenScaled: Retain`, but any other chart's StatefulSet may have the same default. The class is `longhorn-tsdb`:
  no backups. Loki came back with an empty volume and lost whatever had not been flushed to MinIO (up to about 2 hours; the flush on
  shutdown also raced MinIO going down, because MinIO was scaled to 0 seconds after Loki). Before scaling a StatefulSet:
  `kubectl get sts -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,SCALED:.spec.persistentVolumeClaimRetentionPolicy.whenScaled'`.
  For Loki, `POST /flush` and wait for the bucket to stop growing first, or leave it running (a 0.2 GB volume is cheap to rebuild).
- **Wait for each StatefulSet's pod to be gone before scaling what it writes to.** Scale consumers first, then wait, then MinIO.
- **Flux does not undo the scale.** No HelmRelease here sets `driftDetection` (checked 2026-12-19), so helm-controller leaves a
  scaled-down Deployment alone until the release changes; this is another reason to merge nothing during the window.
- **Restore in reverse:** `minio` first (wait for `rollout status`), then Loki and its caches, then Thanos, then the rest. Do it
  before `mode=off` (the order used on 2026-12-19; the other order was not tried). CronJobs that depend on a scaled workload fail
  until it is back (`pocket-bridge` failed its Obsidian preflight while `obsidian` was at 0); they recover on the next run.

## After the last node

```bash
task longhorn:maintenance mode=off
task longhorn:maintenance mode=status
```

`status` must read `Maintenance: OFF` with `600`, `best-effort` and `5` back. If a longhorn-manager pod restarted during the roll,
read `replica-auto-balance` in particular ([the task's notes](../Taskfile.yaml) and the script header say why).

```bash
talosctl -n $IPS version --short | grep -E 'NODE|Tag' | paste - - | awk '{print $2, $4}'
kubectl get nodes
talosctl -n $CP_IPS etcd status
task cluster:health
task pg:status
kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A --no-headers | grep -v True
```

All five on the target tag, all `Ready` and schedulable, four etcd members on one leader (it will not be the one that led before),
cluster health clean, Postgres 3/3, and the last command printing nothing. Compare the Longhorn spread with step 5; with
`replica-auto-balance` back on, a little movement afterwards is it catching up, not a fault.

Then end the silence if you made one, and hold merges until `mode=off` is confirmed:

```bash
task alerts:silence:list
```

```bash
task alerts:silence:expire id=<silence-id>
```

Then fill in the *Roll log* below and anything this runbook got wrong. The roll itself is finished here, and merges can resume. One
task is left, for 3 days later: put the prune below in your task list now, and leave its line in the roll log open until it is done.

## Prune the pre-upgrade backups

**Part of every upgrade that ran `task longhorn:backup-all`** (Talos, Kubernetes, Longhorn), done 3 days after it. It does not hold
anything up. Step 6 leaves a local snapshot and an S3 backup per volume, and no recurring job removes them: they stay until this task
runs. List, then delete (it lists again and asks):

```bash
task longhorn:backup-prune
```

```bash
task longhorn:backup-prune delete=true
```

- **What it keeps.** Snapshots and S3 backups for 3 days, and always the newest two `backup-all` S3 backups of each volume, whatever
  their age. Nightly backups and ones labelled to keep are extra. Also any backup whose volume is gone, was recreated since, or has no later completed backup.
- **What it never touches:** scheduled snapshots, and anything made in the Longhorn UI or by hand, `pre-silo-*` included
  ([silo-operations](silo-operations.md)). Those are yours to delete.
- **To keep one of its backups for good,** label it: `kubectl -n storage label backups.longhorn.io <name> home-ops/keep=true` (this
  protects the snapshot of the same name too). For a run that is not a routine pre-upgrade backup, use `task longhorn:backup-all keep=true`.
- **It refuses while a backup or restore runs,** because they compete for the same S3 locks. Avoid 02:45 to 03:15 UTC.
- **"Completed" is Longhorn's word.** Nothing here test-restores a backup.
- Short on disk and sure you will not go back? `max_age_days=0` takes them right away. The newest two S3 backups of each volume still
  cover the roll.
- **Detached volumes are skipped**, and `backup-all` has twice left some of them with a snapshot but no backup (2026-11-25 and 2026-12-19,
  cause not known, [#1451](https://github.com/JasonKoopmans/home-ops-hiro/issues/1451)). `detached=true unbacked=true` includes them; a volume without a later Completed backup is still left alone. Deleting
  a snapshot of a detached volume has not been tried with this task: Longhorn may finish it only when the volume next attaches
  ([runbook-longhorn-snapshot-stuck](runbook-longhorn-snapshot-stuck.md)).

## If it goes wrong

- **The drain times out or fails.** topf aborts: the node is cordoned, nothing was rebooted. Find the blocker with
  `task node:predrain node=<name>` and `kubectl get pdb -A`. To stop, `kubectl uncordon <name>`. To retry, fix the blocker and run the
  task again (the node still differs from `topf.yaml`, so it should be picked up; not yet exercised). Do not add `--delete-if-eviction-fails`.
- **A node does not come back Ready.** Do not touch another node. Look at the console (Proxmox: cmp-05 is VM 104 on host vm05, and
  the Proxmox MCP's `get_vms` finds the others), then `talosctl -n <ip> dmesg | tail -50` and `talosctl -n <ip> service`. Three of four etcd members keep quorum, with none to spare. If it
  will be back within the hour, leave maintenance on; if it will not, run `mode=off` so Longhorn rebuilds its replicas elsewhere.
  `talosctl rollback` reverts a node to the previous install, but has not been tried here: read its help first.
- **A Postgres instance does not rejoin** after its node is back, or `PostgresReplicationDegraded` fires (15 m): `task pg:status`,
  [postgres-failure-modes](postgres-failure-modes.md), [runbook-postgres-recovery](runbook-postgres-recovery.md).
- **A volume stays degraded long after the node returned:** [gotchas-storage](gotchas-storage.md) (*a replica stuck rebuilding*),
  and check `task longhorn:maintenance mode=status` is still what you set.
- **Pods stuck `Pending` after a drain:** the other four nodes are out of requestable CPU (cmp-03 is the tight one). Look at
  [gotchas-observability](gotchas-observability.md), *Node request alerts*, before touching anything.

## Roll log

Fill in on each roll: what was run, how long each node took end to end, and anything that differed from this page.

**2026-12-19 UTC, v1.14.7 ➔ v1.14.8**, driven from a Mac with `kubectl`,
`talosctl` and Docker only (no `task`, `topf` or `mise`). Prep ran about 00:05 to 00:20 UTC (backups, maintenance on, silence, scale-downs; the backup script reported 12 of 17 `default`-group
volumes done, and the 5 that failed are the detached ones, reason not logged); the nodes took roughly the next two and a half hours. Per-node
start and ready times were not written down, so the table has order and notes only; record them next time.

Roles at the start: etcd leader cmp-03, API VIP cmp-04, Postgres primary `postgres-1` on cmp-02 (replicas cmp-01 and cmp-03). Order:
cmp-06 (worker, rehearsal), cmp-05 (no role), cmp-01 (replica), cmp-04 (VIP), cmp-02 (primary, moved first), cmp-03 (leader and
VIP last, leadership forfeited first). The VIP moved on each shutdown of its holder (cmp-04 ➔ cmp-02 ➔ cmp-03 ➔ cmp-05) and answered
200 within about a minute every time.

| Date | Release | Node | Notes |
|---|---|---|---|
| 2026-12-19 | v1.14.8 | hiro-cmp-06 | Held the only replica of the (detached) metube volume. |
| 2026-12-19 | v1.14.8 | hiro-cmp-05 | The drain retried about 30 s on the Longhorn instance-manager PDB, then went through. |
| 2026-12-19 | v1.14.8 | hiro-cmp-01 | `postgres-2` down for the outage (single replica). Three small volumes rebuilt one at a time afterwards. |
| 2026-12-19 | v1.14.8 | hiro-cmp-04 | Held the API VIP. |
| 2026-12-19 | v1.14.8 | hiro-cmp-02 | Primary moved first with `kubectl cnpg promote postgres postgres-2` (about 30 s switchover). |
| 2026-12-19 | v1.14.8 | hiro-cmp-03 | `--forfeit-etcd` moved leadership to cmp-04. Eight small volumes rebuilt serially, a few minutes. |

Pre-upgrade backups pruned: **not yet** (checked 2026-12-25).

After the roll: all six nodes on v1.14.8, five etcd members on one leader (cmp-04), every attached volume healthy, Postgres 3/3,
Flux all Ready, maintenance off with `600`, `best-effort` and `5` back.

What went wrong, in order of cost:

- **Loki's volume was deleted** by scaling the StatefulSet to 0 (see *Scaling workloads to zero first*). Loki restarted on an empty
  10 GiB volume; the history in MinIO was not affected. Queried 2026-12-25: logs from
  2026-12-11 (the 14-day retention) onward are there, except that 22:00 to 00:00 UTC thins out (chunks not yet flushed) and 00:00 to
  about 02:45 UTC, while Loki was down, is almost empty.
- **The silence vanished.** `alertmanager-silence.sh --expire` returned HTTP 404 and `--list` was empty about 2.8 hours into a 4-hour
  silence, so it probably did not survive an Alertmanager pod move during a drain (not verified). Do not rely on a silence lasting
  the whole roll; the `for:` windows in step 8 are the real protection.
- **`pocket-bridge` jobs failed** (Obsidian preflight) while `obsidian` was scaled to 0. Self-healing.
- **Tooling gaps** on the driving machine: no `task`/`topf`/`mise`, bash 3.2 for the health check, no `kubectl-cnpg`.
