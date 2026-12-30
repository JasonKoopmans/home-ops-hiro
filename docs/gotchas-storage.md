# Gotchas: Longhorn and volumes

Things that bit this cluster and will bite again. Dates are when it was observed: read the live object before trusting a
number. The class table and the rules every PVC follows are in the Storage section of
[`.github/copilot-instructions.md`](../.github/copilot-instructions.md); the trim runbook is
[runbook-longhorn-volume-trim](runbook-longhorn-volume-trim.md).

## Trim and snapshot-chain removal are two separate knobs

- A `filesystem-trim` RecurringJob is **always safe**: it unmaps blocks nothing references and cannot touch a snapshot.
- `unmapMarkSnapChainRemoved` (and the global `removeSnapshotsDuringFilesystemTrim`) is **destructive**. During a trim Longhorn
  marks the latest snapshot and all its ancestors removed, stopping at a snapshot with several children. Recurring jobs make a
  linear chain, so in the worst case a volume has no restore point until its next scheduled snapshot. In practice a short
  two-snapshot chain collapses only the older one (observed 2026-08-13: 2 ➔ 1, the newer kept).
- **Policy (owner, 2026-07-28):** chain removal is enabled per StorageClass (`longhorn-tsdb`, `longhorn-scratch` and the three
  `*-no-backup` classes), never globally. The global setting stays `false` and is stated in the HelmRelease so it reads as a
  decision. The `default` group is trim-only: measured bloat on four volumes did not justify stripping the chain from all 15.
  MinIO's snapshots are daily, retain 2.
- **Order matters:** schedule the trim before the group's next snapshot so the bare window is minutes, not a cycle (tsdb trims
  at 03:00 against a 04:15 snapshot; the snapshot-only group trims Sunday 03:00 against 05:00). Padding, not synchronisation:
  a trim that overruns reclaims less that week. Since #889 the tsdb trim runs every 6h because `actualSize` still
  sawtoothed between nightly trims; that collapses the chain each time, so the daily snapshot now lives about 5h.
- **Provision-time trap:** a class parameter is stamped onto a volume when it is provisioned. Changing the class does nothing
  for existing volumes, which stay `ignored` and follow the global setting. Patch them once:
  `kubectl -n storage patch volumes.longhorn.io <vol> --type=merge -p '{"spec":{"unmapMarkSnapChainRemoved":"enabled"}}'`.
  The volume *label* `setting.longhorn.io/remove-snapshots-during-filesystem-trim` still reads `ignored` afterwards because it
  mirrors the global setting; the spec field is what governs.
- Trim needs the `siderolabs/util-linux-tools` Talos extension (Talos ships no `fstrim`; without it the job exits 127). It is
  in place.
- To test a recurring job without waiting for cron: `kubectl -n storage create job --from=cronjob/<name> manual-<ts>`. It reuses
  the CronJob's template and leaves nothing but the Job.
- The prometheus volume sat `ignored` and bloated for weeks in 2026 because the one-time patch was never applied to it, and its
  planned right-sizing never happened until the PVC was recreated at 15Gi on 2026-08-21. Manifest and live state had drifted;
  check the live volume.

## Shrinking a volume after its files shrank (n8n, 2026-12-09)

`database.sqlite` went from 7 GB to 77 MB and `actualSize` stayed near 9 GB. Three things, in the order they bite:

- **Deleting a snapshot does not discard its blocks.** Longhorn merges them into the next one, so the size moves along the chain. A
  snapshot taken after the cleanup grew from 14 MB to 9.1 GB when the older ones were deleted. All of them have to go; the one just
  behind the volume head stays as a hidden "removed" snapshot, which trim can reach. S3 backups are not affected.
- **A pod restart does not remount the filesystem.** Deleting the pod left the CSI staging mount in place (only
  `NodeUnpublishVolume` and `NodePublishVolume`), and ext4 appears to skip block groups it already trimmed since mounting, so the next
  trim freed about 90 MB. Scale the Deployment to zero, wait for the volume to read `detached`, scale back, then trim once.
- Result: 9.3 GB to 1.25 GB, and the next backup 1.34 GB instead of 9.16 GB.

## Pre-upgrade backups stay until you prune them

`task longhorn:backup-all` makes one local snapshot and one S3 backup per volume. A recurring job's `retain` counts only what that job
made, so nothing scheduled ever removes them: by 2026-12-25, four runs had left 25 snapshots and 44 backups, and one 659 MiB snapshot
helped fill the 1 GiB Minecraft volume. **`task longhorn:backup-prune` is the other half.** Run it 3 days after each upgrade; the steps are in
[runbook-talos-rolling-upgrade](runbook-talos-rolling-upgrade.md#prune-the-pre-upgrade-backups).

- It finds them by the label `trigger-source: manual-pre-upgrade-script`. Longhorn keeps that in `spec.labels`, so `kubectl -l` cannot see it.
  Its name must match the script's format as well. `home-ops/keep=true` in `metadata.labels` protects a pair.
- A snapshot you make in the UI or by hand is never a candidate and is yours to delete. Note when it can go, next to the command that makes it.
- Expect less space back than the snapshot's size: blocks still in use move to the next snapshot. Deleting a 71 GiB MinIO snapshot on
  2026-12-25 freed 5.7 GiB per replica, took about 7 minutes, and used up to about 14 GiB **more** while it merged.
- **Count retention per volume, never per run.** A `backup-all` run can fail for some volumes, so "keep the newest two runs" is not "keep
  two backups of everything". The first version of the prune did that, and its list held the only script-made backups of the Hermes and
  Minecraft volumes. It was caught by asking, for each volume, what would be left, not by reading the list of what would go.
- **For any script that deletes, break each rule on purpose and require a test to fail**, then run it list-only against the live cluster.
  The tests are `scripts/longhorn-backup-prune.test.py`; Flux Local runs them. They use made-up objects and prove nothing about Longhorn
  itself: no real deletion had been done with the task yet (checked 2026-12-26).

## How far back you can restore

For a volume in the `default` recurring-job group (classes `longhorn`, `longhorn-1`, `longhorn-2`), checked 2026-12-28:

| Source | Kept | Reaches back |
|---|---|---|
| Local snapshot every 6 hours | 3 | about 18 hours |
| Nightly S3 backup, 02:45 UTC, detached volumes included | 3 | about 3 days |
| Weekly S3 backup, Sunday 10:00 UTC, detached volumes included (first run 2027-01-03) | 6 | 5 to 6 weeks, once six have run |
| `task longhorn:backup-all` S3 backups | newest 2 per volume, plus any labelled `home-ops/keep=true` | the last two upgrades, usually weeks |

So damage noticed after more than 3 days is undone from a weekly backup, which loses up to a week of changes, or from a pre-upgrade
backup. The `*-no-backup`,
`longhorn-tsdb` and `longhorn-scratch` classes have no S3 backup at all. The schedules are in
`kubernetes/apps/storage/longhorn-system/app/default-jobs.yaml`.

The prune uses the same 3 days for S3 backups as for snapshots, by the owner's choice (2026-12-26): it matches the nightly window, and
the owner expects to know within 3 days whether an upgrade must be undone. A separate 30-day limit was tried and dropped; the newest two
per volume already give the longer reach. The price: two `backup-all` runs for one upgrade fill both places, and the previous upgrade's
backup can then go. Use `keep=true` on a run you want to hold on to.

**What it costs** (Longhorn's own records, 2026-12-28): 46.4 GiB in S3 for 18 live volumes and two deleted ones, 22.5 GiB of it `n8n`,
mostly from three backups made before its database was compacted (8.5 GiB then, 1.3 GiB now). A backup uploads only changed blocks,
compressed; blocks are shared between backups of one volume, never between volumes. One more restore point, weeks apart, has added
about 2 to 4 GiB over all volumes. Only a `backup-prune` run or a deletion by hand removes the old `n8n` ones.

## Backups of a deleted volume stay in S3 until someone deletes them

Deleting a volume leaves its S3 backups. The nightly job no longer runs for it, so `retain` never trims them, and `backup-prune` keeps
every backup whose volume is gone, because it may be the last copy. On 2026-12-26 there were 7: four of the removed `changedetection-data`
and three of an earlier `default/grafana` volume. List them:

```bash
comm -23 \
  <(kubectl -n storage get backups.longhorn.io -o jsonpath='{range .items[*]}{.status.volumeName}{"\n"}{end}' | sort -u) \
  <(kubectl -n storage get volumes.longhorn.io -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | sort -u)
```

A backup's `.status.labels.KubernetesStatus` names the PVC it came from (scheduled backups have it, `backup-all` ones do not). Deleting a
Backup object deletes the S3 copy too, for good, so check with the owner first.

## Growing a volume is rejected against scheduled, not free, space

Longhorn's expansion webhook compares `new size + StorageScheduled` with
`StorageMaximum × OverProvisioningPercentage / 100 − StorageReserved` **per disk**. `StorageScheduled` is the sum of every
replica's requested size on that disk across every volume, not physical use, so `storageAvailable` badly overstates the
headroom. (2026-07-19: 8 unrelated replicas summed to 100.1GB on a 107.3GB disk at 100% over-provisioning; a 50 ➔ 65Gi grow was
rejected although 17.8GB was physically free.)

- Before proposing any size increase, take the most constrained disk among the volume's replicas, not the average:
  `kubectl get nodes.longhorn.io -o json` (`.status.diskStatus.<disk>`: `storageMaximum`, `storageScheduled`) and
  `kubectl -n storage get replicas.longhorn.io -l longhornvolume=<vol> -o custom-columns=NAME:.metadata.name,NODE:.spec.nodeID,DISK:.spec.diskID`.
- Over-provisioning is 150 since #361 (it was the upstream 100 before). Read the live value:
  `kubectl -n storage get settings.longhorn.io storage-over-provisioning-percentage -o jsonpath='{.value}'`. The same ceiling
  blocks *placement*: a 30Gi `longhorn-scratch` volume could not place a replica on a disk with 20Gi of headroom.
- If the ceiling is too low, move or rebuild the constrained replica onto a roomier node; do not keep guessing smaller sizes.
- **What a good online grow looks like** (n8n 10 ➔ 15Gi, 2026-10-02): about 45s from Flux apply to
  `FileSystemResizeSuccessful`, no pod restart. The PVC briefly shows `FileSystemResizePending` ("Waiting for user to
  (re-)start a pod"); for an attached Longhorn volume that clears by itself, so do not restart the workload. Verify with `df -h`
  in the pod (15Gi shows as about 14.1G) and the PVC `status.capacity`.

## A bad Longhorn manager image takes the whole cluster with it

Two multipliers turn one unstartable `longhorn-manager` image into a cluster-wide outage:

1. `longhornManager.updateStrategy.rollingUpdate.maxUnavailable` defaults to `100%`, so every manager is replaced at once.
   The HelmRelease sets `maxUnavailable: 1` (#462). Keep it: it only became right once rollback was disabled (#461), and the two
   changes are a pair. It needs the generous `spec.timeout` (30m) because image pulls serialise across five nodes.
2. `validator.longhorn.io` and `mutator.longhorn.io` are `failurePolicy: Fail`. With no manager serving
   `longhorn-admission-webhook`, every PVC and RecurringJob admission fails, including Flux dry-runs for apps that have nothing
   to do with storage. Do **not** relax the policy to work around it: that trades a visible outage for silent integrity risk.

So "half the cluster's Kustomizations went red" means check longhorn-manager first. Background:
[gotchas-flux-helm](gotchas-flux-helm.md#rollback-is-unsafe-for-charts-that-record-their-own-version).

## A patch bump can change behaviour without touching values

Chart `1.12.1` added `networkPolicies.restrictInternalTraffic`, default `true`. Five templates render on that key alone,
independent of `networkPolicies.enabled` (still `false`), so a patch bump switched NetworkPolicies on (2026-08-16). The
`longhorn-manager` policy allows only Longhorn's own pods and drops Prometheus scrapes of `:9500`.

- **Symptom:** `LonghornManagerDown` critical on all managers plus `TargetDown` while Longhorn is healthy; `/metrics` returns
  200 in 50ms from inside the pod. The tells are `context deadline exceeded` (a silent drop, not `connection refused`) and
  `scrape_duration_seconds` pinned at the 10s timeout.
- **Fix (#466):** an additive NetworkPolicy allowing the Prometheus *pods* (not the whole `monitoring` namespace: 9500 is also the
  manager REST API), and `restrictInternalTraffic: true` pinned explicitly so it is a decision. The `longhorn-webhook` policy
  declares ports with no `from:`, so it does not block the apiserver.
- **Diff chart templates, not only values, on Longhorn bumps.** `helm show values` would not have shown this.
- `LonghornManagerDown` is `up == 0` and cannot tell down from unreachable, so never use it as an inhibit source.
  `LonghornNodeNotReady` reads `longhorn_node_status`, goes absent under the same failure, and fails safe.

## Chart 1.13.1 dropped the V1 iSCSI rule from the `instance-manager` NetworkPolicy

With `restrictInternalTraffic: true` (pinned here) and an empty `networkPolicies.v1DataEngineInitiatorSourceCIDRs`, chart `1.13.1` no longer
renders the TCP/3260 ingress rule on `instance-manager` (release notes: *V1 iSCSI Rule Removed From the Default Instance Manager NetworkPolicy*,
upstream #14416). The rule had no source restriction, so any pod that could reach an instance-manager pod could log in to a volume's iSCSI
target. The change tightens that and is a Flux Local diff line, not a values change ([the comments](../.github/workflows/AGENTS.md)).

- **Why attaches should still work:** the V1 data path is kernel iSCSI initiator (on the pod's node) to the engine/target (instance-manager
  on that same node) to the replicas, which may be on any node over Longhorn's replica ports. The 3260 hop is always node-local, and a
  NetworkPolicy always allows a pod's own node. Cross-node replicas use neither 3260 nor this rule. RWX volumes reach clients over NFS from
  the share-manager pod.
- **What would break it:** a CNI or mesh that rewrites the source address of host traffic (the notes name Istio Ambient), or an initiator on
  another host connecting to the frontend. Symptom: new attaches hang, not a failed Helm upgrade; established sessions are unaffected.
  Fix: add the source CIDRs to `networkPolicies.v1DataEngineInitiatorSourceCIDRs`, or add a narrow TCP/3260 NetworkPolicy next to
  `longhorn-manager-metrics`.
- **Checked 2026-12-21 on Cilium:** after #1278 the live `instance-manager` policy had no port-based ingress rule, and a volume with
  replicas on three nodes detached from one node and attached to another and stayed `healthy` (see the next section).

## Test an attach after a Longhorn upgrade

A Helm bump can leave every existing volume attached, so "all Healthy" proves nothing about *new* attaches. Use the scratch app
`default/test` (50Mi `longhorn` PVC mounted at `/data`, `Recreate` strategy):

```sh
kubectl -n default exec deploy/test -- sh -c 'echo marker-$(date +%s) > /data/attach-test.txt; sync; cat /data/attach-test.txt'
kubectl -n default delete pod -l app.kubernetes.io/name=test --wait=false
kubectl -n default wait --for=condition=Ready pod -l app.kubernetes.io/name=test --timeout=180s
kubectl -n default exec deploy/test -- cat /data/attach-test.txt
kubectl -n default get events --field-selector involvedObject.kind=Pod | grep AttachVolume
```

Pass: `AttachVolume.Attach succeeded`, the marker reads back identical, and the Longhorn volume (the PVC `test` is volume `test-backup`) is
`attached` and `healthy` with all replicas `running`. Expect the pod to land on a different node about half the time, which also covers the
cross-node replica path. Deleting one pod of a Deployment is not an edit to a Flux-managed object.

This does **not** test the new engine: a chart bump leaves volumes on the old engine image and instance managers stay put until
[engine upgrades](#engine-upgrades-are-manual). Seen 2026-12-21: the new `engine-image` DaemonSet pods took several minutes to start
(EngineImage `deploying`, one pod `Pending`) and one manager pod was briefly 1/2 ready, all settled without action.

## Engine upgrades are manual

`concurrent-automatic-engine-upgrade-per-node-limit` is `0`, so volumes keep their old engine after a chart bump and both
`engine-image-*` DaemonSets stay (the old one cannot be removed while a volume references it). They cost 1-3Mi each, so trim
them for tidiness, never for memory. Live upgrade, verified 2026-08-17 on 21 volumes with no disruption:

```sh
kubectl -n storage patch volumes.longhorn.io <vol> --type=merge \
  -p '{"spec":{"image":"docker.io/longhornio/longhorn-engine:<ver>"}}'
```

Each volume flips in about 20s and stays attached. Go five at a time, check `.status.currentImage` and robustness between
batches, and watch `refCount` on the EngineImage CRs; the old image goes only at 0. The volume must be healthy. In zsh,
`for v in $VOLS` does not split a newline list: use `while read -r v`, or nothing is patched.

## Node and disk config is in Git

`talos/all/08-longhorn-nodeconfig.yaml` is a `KubeNodeConfig` applied to every node. It sets label
`node.longhorn.io/create-default-disk: "config"` and annotation `node.longhorn.io/default-disks-config` with one disk
(`/var/mnt/longhorn`, `allowScheduling: true`); the HelmRelease sets `createDefaultDiskLabeledNodes: true`. The disk itself is
the Talos `UserVolumeConfig` in `talos/all/05-machine-volumes.yaml`. A change is a Talos config apply (one node at a time, see
`talos/AGENTS.md`).

- The annotation fires whenever a node has **no disks**: at first registration, and again when `spec.disks` empties. It does
  not correct drift on a node that has a disk. `disk-1` on cmp-01..04 predates it; config-created disks are named
  `default-disk-*` (cmp-05).
- `storageReserved: 0` in the annotation is **ignored**. The HelmRelease value `storageReservedPercentageForDefaultDisk`
  (now `5`) wins, and a rebuilt disk came back with Longhorn's own default (15Gi on 300Gi). Verify a reserve actually sticks.
- **Recovering a disk whose backing storage was rebuilt** (cmp-05, 2026-09-11; reusable): the node reports
  `DiskFilesystemChanged` ("record diskUUID doesn't match the one on the disk") and `Schedulable=False`; `allowScheduling` is
  not the problem. Set `allowScheduling: false` on the disk (the webhook refuses to remove an enabled disk), remove the disk
  key from `spec.disks` (merge patch, value `null`), wait for `status.diskStatus` to empty (10-20s), then **let Longhorn
  rebuild it** from the annotation. An explicit re-add races the controller and is denied.
- A disk's `Schedulable` *condition* tracks capacity, not the `allowScheduling` flag: a disabled disk can report
  `Schedulable=True`. Read the spec flag.

## A shared ReadWriteOnce volume pins its users together

Seen with `qbittorrent-downloads`, which `bookshelf` also mounted until its removal (2026-12-30); `qbittorrent` is its only
user now. bookshelf had a required podAffinity to qbittorrent; qbittorrent had none. Deleting only the qbittorrent pod to
rebalance (2026-10-09) sent it to another node where the volume could not attach: `ContainerCreating` with `FailedAttachVolume
... already used by pod(s) <old qbittorrent>, bookshelf-...`, and no image pull started. For any such pair, delete the
**follower** pod too: the replacement schedules onto the leader's node (the pending pod already counts for affinity) and both
come up within about a minute. Durable options not taken: a sidecar, an RWX volume, or a descheduler-aware rule.

## A powered-off node can stay in the admission webhook's endpoints

2026-12-22: `hiro-cmp-04` was shut down (NotReady from 03:30Z), but its `longhorn-manager` pod stayed `Ready=True` and so stayed in
the `longhorn-admission-webhook` endpoints. About one call in six failed with `dial tcp <pod ip>:9502: connect: no route to host`.
It happened again on 2026-12-26: `hiro-cmp-05` was off from 18:25Z to 21:07Z while its boot disk
[moved to an SSD](runbook-node-disk-slow.md#moving-cmp-05-to-an-ssd-2026-12-26), and seven Kustomizations fired `FluxResourceNotReady`.
The node had been drained first: a drain skips DaemonSet pods, so it does not prevent this.

**Why the pod stays Ready: the node was shut down cleanly.** The kubelet reports its own node `Ready=False` on the way down, and the
node goes `Unknown` about 90 s later. kube-controller-manager marks a node's pods not-ready only when *it* sees `Ready` go from `True`
to something else in its own update (`monitorNodeHealth` in `node_lifecycle_controller.go`, read at v1.37.2). After a clean shutdown
the old value is already `False`, so it never does. Both nodes show `true`, `false`, `unknown` in `kube_node_status_condition`. By the
same code a node that loses power goes straight from `True` to `Unknown` and its pods are marked (not tested here). Only DaemonSet
pods are left behind, because they tolerate the eviction taints; on 2026-12-26 all five still read Ready 95 minutes later.

- **Looks like:** `FluxResourceNotReady` on several unrelated apps, `AdmissionWebhookRejectingContinuously`, and failed Longhorn
  snapshot jobs. Intermittent, unlike the no-manager case above. What the apps share is a PVC (the webhook checks each one), and
  `longhorn` itself fails most because it applies many `RecurringJob`s.
- **Check:** `kubectl -n storage get endpointslices -l kubernetes.io/service-name=longhorn-admission-webhook -o yaml` and look for a
  ready address whose `nodeName` is the dead node.
- **Planned shutdown of more than a few minutes:** do the fix below as soon as the node reads NotReady, before Flux trips over it.
  Untested this early: on 2026-12-22 it was done after the failures had started.
- **A shorter outage can be enough:** on 2026-12-29 the drained worker was off for under 5 minutes, and one Kustomization with a PVC
  failed its dry-run on the webhook. With the node back, `flux reconcile kustomization <name> -n <namespace>` cleared it.
- **Fix:** delete that node's manager pod (`kubectl -n storage delete pod <longhorn-manager-pod>`). It sits `Terminating` while the
  node is off, but its endpoint turns `ready: false`; 30 server-side dry-run annotates of a PVC then had no failure. If the node is
  back, there is nothing to fix: the pod gets a new address. Kustomizations that failed stay red until their next attempt (see
  [runbook-flux-not-ready](runbook-flux-not-ready.md#several-kustomizations-at-once)).
- **Expected afterwards:** DaemonSet alerts for `longhorn-manager` until the node returns or is removed. For a node that will stay
  off, see [removing a dead control-plane node](runbook-talos-demote-control-plane.md#removing-a-dead-control-plane-node): it still counts as an etcd member.

## A replica stuck "rebuilding" after an outage blocks snapshot purge, and so trim

After the 2026-10-17 all-node drop ([gotchas-cluster](gotchas-cluster.md#unexplained-all-five-nodes-dropped-within-25-seconds-2026-10-17))
the prometheus volume had one replica flagged "rebuilding" that never finished. The engine logged `Failed to start snapshot purge
before rebuilding` every 30 s, `longhorn-tsdb-trim-job` failed with `cannot purge snapshots because ... is rebuilding`, and a third
replica waited behind it (`dataLocality: best-effort` plus `replicaAutoBalance` on the `longhorn-tsdb` class had created it).

- **Why it matters:** no purge means no trim, so `actualSize` ratchets (about 20 GiB on a 15 GiB volume holding 4.6 GiB of real
  data) and `LonghornVolumeUsageHigh` fires. That alert measures `actualSize`, not fill: `test` and `thanos-compactor-data` tripped
  it with almost no data.
- **Diagnose:** when a trim fails with "is rebuilding", read `engines.longhorn.io` status before blaming the job. An empty
  `rebuildStatus` with a `modeMap` that lacks a replica means it is stuck.
- **Fix:** confirm a keeper replica is `RW`, then delete the replica flagged rebuilding (`kubectl -n storage delete
  replicas.longhorn.io <name>`). Longhorn dropped the pending third replica and built a new one on the engine's node in about
  2 minutes; the volume came back healthy with two `RW` replicas, `actualSize` fell 12.9 to 9.8 GiB, the purge errors stopped and
  the next two nightly trims succeeded.
- **Normal shape afterwards** (measured 2026-10-21, before #889 moved the trim to every 6h): a sawtooth, floor about 6.5 GiB right
  after a trim, climbing about 0.3 GiB an hour, with real filesystem use flat at 4.5-5 GiB. `LonghornVolumeUsageHigh` (85% of
  `actualSize`) fired for 1-3 hours a night and self-cleared: noise, not growth. The n8n volume shows the same ratchet.

### Second occurrence, 2026-11-14 to 11-19: four volumes, and the replica to delete is the one the error names

A node disturbance around 23:00 UTC on 2026-11-14 rebuilt replicas on several volumes. Four came out unable to purge, so both weekly
Sunday trims failed (`longhorn-snapshot-only-trim-job` 03:00, `longhorn-general-trim-job` 06:30) and `KubeJobFailed` latched for days.
The failed Job's pod is gone within minutes, so the reason is only visible by running a Job by hand and streaming the pod:
`kubectl -n storage create job --from=cronjob/<name> <name>-manual`, then `kubectl logs -f` it (macOS has no `timeout`).

- **The error names the replica to delete, by address.** `cannot purge snapshots because tcp://10.42.3.145:12979 is rebuilding`:
  map that IP:port to a replica with `replicas.longhorn.io -o wide` / `spec.replicaAddressMap` on the engine. The first guess,
  a 4th replica on `ollama` that never became healthy, was a red herring: deleting it changed nothing. The culprit was a
  replica shown `RW` in `replicaModeMap` whose `purgeStatus` entry sat at `progress: 0, state: ""` while its peers read
  `complete`. That `purgeStatus` shape is the fast tell.
- **Fix, per volume:** confirm two other replicas are `RW`, `kubectl -n storage delete replicas.longhorn.io <name>`, and wait for
  `replicaModeMap` to show 3 `RW` again (about 1-5 min on these volumes; `obsidian-config` took about 4). Then run the trim by hand.
  A replica in `WO` is mid-rebuild and does not count toward redundancy.
- **A volume that is attached but not mounted fails the whole trim Job.** `failed to find valid mountpoint` (HTTP 500 from
  `action=trimFilesystem`): Longhorn can only `fstrim` a mounted filesystem. A *detached* volume is fine: the Job logs
  `Cannot create job for <vol> volume in state detached` as a warning and skips it, which is why scaling an app to 0 normally
  needs nothing (audacity, freecad, hermes, `minecraft-pvc` were all skipped cleanly).
- **What kept `minecraft-backupdir` attached with the `minecraft` Deployment at 0:** five `snapshot-controller` tickets in its
  `volumeattachments.longhorn.io` object, one per 05:00 `longhorn-snapshot-only-job` run since 2026-11-15, never released. Healthy
  attached volumes hold only a `csi-attacher` ticket, so this was specific to that volume. Likely a loop (attached, so the daily
  snapshot runs, which adds a ticket, so it stays attached); not proven. **Fix:** `kubectl -n storage patch
  volumeattachments.longhorn.io <vol> --type merge -p '{"spec":{"attachmentTickets":null}}'`. It detached within 10 s and the
  next trim skipped it (7 volumes finished, 0 errors). If it re-attaches on its own, move the volume out of the `snapshot-only`
  group instead.
- **Manual Jobs count as failures too.** A Job created `--from=cronjob` is owned by that CronJob, so a failed test run replaces the
  last failed Job and keeps the alert latched until a later run succeeds.

## CSI snapshotter is off

`csi-snapshotter` runs at 0 replicas on purpose (`csi.snapshotterReplicaCount: "0"` in the Longhorn HelmRelease, 2026-12-30). It
serves only Kubernetes `VolumeSnapshot` objects, whose CRDs this cluster does not have. Without them its leader logged
`failed to list *v1.VolumeSnapshotContent: the server could not find the requested resource` about 9,000 times a day; the standby
pods stay quiet, so the noise moves with the leader. Longhorn's recurring snapshots and S3 backups do not use it.

- **The `"0"` must be a string.** The chart (1.13.1) drops an integer 0 and Longhorn falls back to 3 replicas.
- **To use `VolumeSnapshot` later,** install the `snapshot.storage.k8s.io` CRDs and the snapshot-controller first, both from the
  external-snapshotter release that matches the sidecar's image tag, add a `VolumeSnapshotClass`, then remove the override. The CRDs
  alone only silence the errors: without the controller no snapshot is ever taken.

## A backup job can fail on S3 lock contention, and the alert clears only on the next scheduled run

2026-10-24: the only non-Watchdog alert was `KubeJobFailed` for `longhorn-default-backup-job-<n>`. At 02:45 four backups hit
`failed to acquire lock backupstore/volumes/.../locks/*.lck ... try again later` (lock contention on the S3 backupstore); the job
ran 24 minutes and ended `BackoffLimitExceeded`. Both attempts for the `n8n` volume errored, so **n8n had no backup that night**
(its workflows live only in its database); the other volumes succeeded on retry.

- It was transient: the n8n backups completed on 10-26, 10-27 and 10-28. Check `longhorn_backup_state{volume="n8n"}` on the next
  backup night rather than retrying by hand.
- The alert stops only once the CronJob has a successful run that completed after the failed Job started
  (`prometheusrule-jobs.yaml`, compared with `kube_cronjob_status_last_successful_time`). A manual backup is not a CronJob run, so
  it does not clear it; if the next scheduled run fails too, the alert stays.
- **Again 2026-12-21** (`longhorn-default-backup-job-29963685`, 02:45Z, ran 20 min, `BackoffLimitExceeded`): lock errors on `n8n`,
  `obsidian-vault-app`, `kube-prometheus-stack-grafana` and `obsidian-config`; the job's last line was `timeout waiting for the
  backup of the snapshot ... to start`. Every attached volume still had a completed backup from the same run (retries succeeded,
  `n8n` at 03:04Z), so no restore point was lost; check `backupvolumes.longhorn.io` `lastBackupAt` per volume to be sure. The pod is
  gone by morning, so `kubectl logs` times out: read it in Loki (`{namespace="storage", pod=~"longhorn-default-backup-job-<n>.*"}`).
  `KubeJobFailed` stayed latched until the next 02:45Z run.
- **For the weekly job that wait is a week**, not a night: `KubeJobFailed` for `longhorn-default-weekly-backup-job-<n>` repeats until the
  next Sunday run succeeds. Check `lastBackupAt` per volume, then silence that alert in Alertmanager until Sunday.
- Do not confuse it with stuck snapshot CRs (names over 63 bytes can be created but never deleted):
  [runbook-longhorn-snapshot-stuck](runbook-longhorn-snapshot-stuck.md).

## Detached volumes are attached for recurring snapshot and backup jobs

`allow-recurring-job-while-volume-detached` is `true` (set in the Longhorn HelmRelease; live value confirmed 2026-12-22, after the
merge). Before the change, the 02:45 UTC backup and the 6-hourly snapshots skipped every detached volume, and nothing alerted: on
2026-12-19 `minecraft-pvc` had last been backed up on 2026-12-07, although the app had run since.
`LonghornBackupFailuresDetected` watches failed backups, not missing ones, so list stale volumes (below) after any change here.

- **A workload can wait to start** while a job holds its volume (backup 02:45 UTC, weekly backup Sunday 10:00 UTC, snapshots every 6 h at :15).
- **A node drain can wait for a job** if the job has attached a single-replica volume whose only replica is on that node
  (`node-drain-policy` guards only a last replica). No detached single-replica volume was in a snapshot or backup group on
  2026-12-22. If one is, avoid draining during the windows above.
- **Trim jobs still skip detached volumes**, so this does not cause the `failed to find valid mountpoint` failure described above.
- **To list stale volumes:** `kubectl -n storage get volumes.longhorn.io -o custom-columns='LAST:.status.lastBackupAt,STATE:.status.state,PVC:.status.kubernetesStatus.pvcName' | sort`.
  Volumes in a no-backup class also show old or empty dates, which is expected.

## A running backup has no `volumeName` yet: find it by label

A `backups.longhorn.io` object left empty `.status.volumeName` while it was `InProgress` (2026-10-30, the 80 GB `minio` volume), so
`-o jsonpath` filters on `.status.volumeName` reported "no backup" for a backup that was 10% done. The volume is on the
**label** `backup-volume=<pv name>` from creation; `.status.state` and `.status.progress` (percent) are filled in as it runs:

```sh
kubectl -n storage get backups.longhorn.io -l backup-volume=<pv name>
```

The backup read from one replica at about 0.4% a minute (roughly four hours for 80 GB), so start a pre-change backup the evening
before. It needs a snapshot to read from; that one was made in the Longhorn UI (volume, snapshot, Back Up). Creating a `Backup`
object by hand was not tried.

## `longhorn_volume_robustness` is one series per state

It carries one series per (volume, state) with values 0 or 1. Healthy is `count by (state) (longhorn_volume_robustness == 1)`;
degraded is `max_over_time(longhorn_volume_robustness{state=~"degraded|faulted"}[40m]) == 1`. A bare count of `state==1` series is not
"N of N healthy" (a volume scaled to zero shows `unknown`, which is expected), and one scrape can miss a manager's volumes (a dip
from 27 to 23), so look back over a window.

## Guest disk errors do not prove the hypervisor pool is healthy

2026-09-06: the Proxmox host `vm05` had its ZFS pool `d4xSAS` **DEGRADED**: one member with thousands of read, write and checksum
errors, and 8 permanent data errors ZFS could not repair because the pool was a 4-disk stripe with no redundancy. `zpool status -v`
named the damaged object, `d4xSAS/vm-104-disk-0`, which is inside cmp-05's Longhorn disk. The chain: cmp-05 (VMID 104) `scsi1` is
`data-200:vm-104-disk-0` (300G), storage `data-200` is pool `d4xSAS`, and the guest sees it as `sdb` with the Longhorn partition.
etcd and the system state are on `scsi0` (`vdisk01`, lvmthin), which is why the node survived and the pool could be rebuilt without
rebuilding the node. Resolved 2026-09-11: drive replaced, pool rebuilt.

- **Guest-side `/dev/sdX` I/O errors in Talos are almost always iSCSI/Longhorn churn**; the virtio disks stay clean. That exonerates
  the guest and says nothing about the pool. Check `zpool status` before concluding the hardware is fine (getting this backwards
  cost a full cycle).
- Host `/dev/sdh` and guest `sdh` are unrelated devices that share a letter.
- `smartd` logs only threshold breaches. For SAS the real wear signal is "Elements in grown defect list", and Proxmox reports the
  **WWN in the `serial` field**, which will not match the label on the drive. Track drives by WWN: the letters all shuffled after
  the rebuild. One drive still carries 12 grown defects, unchanged across 127 power-on hours (2026-09-11): stable, not progressive,
  a low-priority watch item. The API path (there is no MCP tool for it): `/api2/json/nodes/<node>/disks/zfs/<pool>`, `/disks/list` and
  `/disks/smart?disk=/dev/sdX`.
- **A temperature taken during a fault is not a baseline.** Six of eight drives read 61-70 C against a 65 C trip point while the
  pool was failing and Longhorn was retrying against it; at idle after the rebuild they read 36-47 C. Re-read at idle before calling
  it a cooling defect.
- Disk state (healthy, degraded, failing) and the alerts on the Proxmox SMART metrics: [storage-health](storage-health.md).
