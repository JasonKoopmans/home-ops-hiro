# Runbook: a node's system disk is slow to write (`NodeSystemDiskWriteLatencyHigh`)

Symptom this addresses: a Telegram warning `NodeSystemDiskWriteLatencyHigh` with `instance: 192.168.25.2x:9100`. The alert
(`kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-node-disk.yaml`) fires when the average write
latency of the system disk (`sda`, or `vda` on `hiro-cmp-06`) over 10 minutes stays above 100 ms for 5 minutes. The system disk is the Talos disk on every node: `/var`,
which holds containerd's image store, kubelet's ephemeral storage and the etcd data. Longhorn's data disks are not
watched. It resolves on its own, about 8 minutes after the load ends (the 10-minute window has to drain).

`instance` is the node's IP: `hiro-cmp-01` to `-06` are `192.168.25.21` to `.26` (no `-04` since 2026-12-23).

## What normal looks like

Mean system-disk write latency is 0.6 to 1.6 ms on every control-plane node, and p99 etcd WAL fsync 4 to 15 ms. The alert's line is
100 ms, far above every baseline.

**`hiro-cmp-05` was the exception until 2026-12-26.** Its system disk was a spinning SAS disk (7-day mean write 15.8 ms, p99 WAL fsync
about 50 ms, and 181 s per image pull with 13 in parallel on 2026-10-03). It moved to an SSD that day, see
[Moving cmp-05 to an SSD](#moving-cmp-05-to-an-ssd-2026-12-26). Older incidents and examples below describe the spinning disk.

| cmp-05 | Spinning disk, 18:10 UTC (30 min window) | SSD, 21:30 UTC (10 min window) |
|---|---|---|
| p99 WAL fsync | 50 ms | 7.8 ms |
| p99 backend commit | 63 ms | 8.7 ms |
| Mean `sda` write | 8.9 ms (2-day mean, 2026-11-24) | 0.65 ms |

The SSD column is from a quiet cluster minutes after the move; it has not been through a pull storm yet.

## 1. Is it a pull storm?

```promql
# image pulls per node over the last hour and their mean duration
sum by (instance) (increase(kubelet_image_pull_duration_seconds_count[1h]))
sum by (instance) (increase(kubelet_image_pull_duration_seconds_sum[1h])) / sum by (instance) (increase(kubelet_image_pull_duration_seconds_count[1h]))

# pods waiting on a container to be created right now
count by (namespace) (kube_pod_container_status_waiting_reason{reason="ContainerCreating"} == 1)
```

Then look at what merged: `git log origin/main --since='3 hours ago' --format='%h %ad %s' --date=iso-strict`. A burst of
container or chart bumps is the signature; Renovate is paced to 4 PRs an hour (`prHourlyLimit`) and helm-controller to 4
concurrent upgrades, so a storm now means something else started the rollouts (a Flux restart that re-reconciled
everything, a chart bump touching every app-template release, a node drain).

**Worked example, 2026-12-21 (#1284, app-template 5.3.0 to 5.4.0).** One merge re-rendered 36 HelmReleases at once (the 38 PR files
were tag bumps in `ocirepository.yaml`). Merged 13:35Z; Flux applied it within a minute. Observed on cmp-05:

- etcd p99 backend commit went from 60 ms to 1.0-1.6 s between 13:38Z and about 13:45Z, back at 61 ms by 13:46Z (165 ms at 13:48Z).
  The other four members stayed at 4-15 ms. The same shape as #1245 (1.4 s for about three minutes).
- `kube-apiserver`, `kube-controller-manager` and `kube-scheduler` on cmp-05 were recreated (static pods, no restart count; age
  6 min at 13:45Z). Their start-up, liveness and readiness probes returned 500 for about three minutes, then passed. The other four
  nodes were untouched and `/readyz` passed when checked at 13:45Z. No etcd alert was firing at 13:50Z (not checked in between).
- Two releases failed on the default 5 m Helm timeout and rolled back to 5.3.0: `bookshelf` (volume attach about 2 min, then a 51 s
  pull of a 140 MB image) and `guacamole` (17 s `guacd` pull). Flux retried both and they upgraded on 5.4.0 (`bookshelf` v13,
  `guacamole` v8) without help. Neither needed `--reset`.
- `loki-sc-rules` restarted once (its Secret-watch thread died while the API was slow, then it crashed on a sidecar bug,
  `'Thread' object has no attribute 'terminate'`); Loki itself did not restart.
- Total: all 36 releases on 5.4.0 about 9 minutes after the merge, with the control plane recovered. Nothing was lost.

Take-away: expect a 5 to 10 minute etcd stall on cmp-05 and a retry or two on apps whose pods land there. Do not intervene in that
window (section 3). It is not evidence of a bad chart.

## 2. What it is doing to the cluster

- **Rollouts on that node are slow and can time out.** Check `FluxResourceNotReady`, and
  [runbook-flux-not-ready.md](runbook-flux-not-ready.md) section 3 for a HelmRelease that gave up before its pods came up.
- **Its etcd member slows down.** p99 fsync and backend commit per member (the stock alerts `etcdHighFsyncDurations`,
  0.5 s warning and 1 s critical, and `etcdHighCommitDurations` read the same series):

  ```promql
  histogram_quantile(0.99, sum by (instance, le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket{job="kube-etcd"}[5m])))
  histogram_quantile(0.99, sum by (instance, le) (rate(etcd_disk_backend_commit_duration_seconds_bucket{job="kube-etcd"}[5m])))
  ```

  A follower on a slow disk does not stop the API: the leader commits with the other members. Check which one leads with
  `etcd_server_is_leader{job="kube-etcd"} == 1` (it was hiro-cmp-03 on 2026-10-05). A *leader* on the slow disk would
  slow every write.

## 3. What to do

Mostly wait; the node recovers when the pulls finish. Meanwhile:

- Hold further merges. Pausing Renovate from its Dependency Dashboard is enough.
- Do not restart containerd or kubelet, or delete pods, to "speed it up": it forces more pulls on the same disk.
- A HelmRelease that stalled during the storm needs a spec change or `flux reconcile hr <name> -n <ns> --reset --force`
  once the disk has recovered (runbook-flux-not-ready.md section 4).

## 4. It fired and nothing was rolling out

Find who is writing. cadvisor sees containers only; etcd and Talos' own services are not among them, so also compare the
node's total:

```promql
topk(10, sum by (namespace, pod) (rate(container_fs_writes_bytes_total{instance="192.168.25.25:10250", container!=""}[10m])))
rate(node_disk_written_bytes_total{job="node-exporter", device="sda", instance="192.168.25.25:9100"}[10m])
```

If nothing in the cluster explains it, the problem is below the VM: the Proxmox datastore behind `scsi0` (`vdisk01` on vm05
for cmp-05 until 2026-12-26, now `vm05-ssd`) or the host's disks.

## What is already in place, and what is not

In place: Renovate `prHourlyLimit: 4`, helm-controller `--concurrent=4`, longer HelmRelease `timeout` plus
`waitStrategy: legacy` on freecad and mcp-kubernetes, and `legacy` alone on hermes-ai-agent,
obsidian, recording-annotator and tika-ner so their existing timeouts apply (revisit-register #16), etcd scraped with an
allowlist, `EtcdMetricsMissing` for the scrape going blind.

Not in place, deliberately or for now: a cap on parallel pulls for cmp-05 (kubelet `maxParallelImagePulls`, a Talos change),
and a soft taint steering new pods off cmp-05. Both were ideas for the spinning disk.

## Levers still open, and ones not worth pulling

Ranked as of 2026-10-09, **before the SSD move on 2026-12-26 that was the real fix**. Levers 1 and 2 worked around the spinning disk:
do not pull them unless the alert fires on the SSD.

1. **Cap parallel pulls on cmp-05 only:** kubelet `maxParallelImagePulls: 2` (`serializeImagePulls: false` stays; it has been
   deliberate since the initial commit, `talos/all/01-machine-kubelet.yaml`). A Talos node patch, so it needs an explicit ask
   (`talos/AGENTS.md`). Untested: compare the pull-duration p90 on the next batch.
2. **Soft-steer pods off cmp-05:** a `PreferNoSchedule` taint, or soft anti-affinity on the big-image apps (precedent: #333). The
   other nodes had about 3.8 cores unrequested and cmp-03 was at 82% CPU (2026-10-04), so they cannot absorb everything.
3. **`waitStrategy: legacy` plus the default `timeout` cluster-wide** in `cluster-apps` (`kubernetes/flux/` needs an explicit OK).
   The five HelmReleases on `timeout: 15m/20m` already carry per-app `legacy` (#752).

Not worth it: `discard_unpacked_layers` (same write volume), Spegel (the writes still land on `sda`), more CPU or RAM (it is
iowait, not CPU), and GC tuning for cmp-05 (137 GiB `/var` at 60%, while the other nodes sit near the 75% trigger on 47.8 GiB).

## Moving cmp-05 to an SSD (2026-12-26)

`scsi0` and `efidisk0` of VM 104 moved from `vdisk01` to `vm05-ssd`, an LVM-thin pool (231 GiB) on a used SanDisk X400 256 GB
(`SD8SB8U256G1122`, serial `170247802686`, 10,480 power-on hours, no reallocated or uncorrectable sectors; the wear level was not read).
`scsi1` (Longhorn) stayed on `data-200`. No Talos change, no etcd membership change. VM down 18:25 to 21:08 UTC, most of it hardware
surprises; the last Longhorn rebuild (`minio`) finished at 21:29.

Sequence: Longhorn maintenance on (`--interval 14400`), `node:predrain`, `kubectl drain`, `talosctl shutdown`, `qm set 104 --onboot 0`,
hardware, thin pool, `qm disk move` with the VM **off** (a live copy would compete with etcd), `discard=on,ssd=1`, start, uncordon,
`qm set 104 --onboot 1`, maintenance off once every volume was healthy. Do not skip `--onboot 1`: without it cmp-05 stays down after the
next reboot of vm05, and etcd runs on 3 of 4 members with no spare.

- **Missing from that sequence: delete cmp-05's `longhorn-manager` pod once the node reads NotReady.** The drain leaves it, its address
  stayed in the Longhorn admission webhook, and seven Kustomizations went not Ready during the move. Steps, and what is untested:
  [gotchas-storage](gotchas-storage.md#a-powered-off-node-can-stay-in-the-admission-webhooks-endpoints).
- **Never boot the old copy.** `unused0` and `unused2` on VM 104 are the pre-move disks. etcd has moved on, so starting from them would
  bring back a member with stale state. Delete them (not `unused1`) once the SSD has proved itself.
- **vm05 has no free onboard SATA port.** The SSD is on the SAS controller, on the connector of the removed `vdisk02` disk (serial `6TB1R2AW`).
- **A reused SSD may still boot.** This one held vm04's Proxmox and the host came up as `vm04` on `.14`, with two volume groups named
  `pve`. Fix: `vgrename` the SSD's group by UUID, boot the real disk, then wipe. Wiping it in another machine first avoids all of it.
- **Trim before creating the pool, never after:** `blkdiscard` erases the LVM labels. The empty pool had to be cleared with `dmsetup remove` and recreated.
- **Identify disks by serial.** The host's `sdX` letters changed on every boot.

## Facts that are easy to get wrong

> The hardware bullets below dated 2026-11-24 describe vm05 **before** the SSD move, and its `sdX` letters are long out of date.
> On 2026-12-26 the two SATA disks were ZFS pools `media-small` (WDC 1 TB) and `media-big` (ST4000DM004), not `data-050` and `data-020`.

- **Hardware (Proxmox vm05, VM 104):** `scsi0` is `sda` 140G on `vm05-ssd` (on `vdisk01` until 2026-12-26); `scsi1` is Longhorn `sdb` 300G on `data-200` (a ZFS SAS
  stripe, 3.7 ms in the storm). Longhorn's data disks on cmp-05 were fine. cmp-05's `/var` is 137.8 GiB against 47.8 GiB on the others.
- **What is under it, confirmed 2026-11-24** from `lsblk`/`pvs`/`lvs` the owner ran on the vm05 host (Intel i3-6100, 15.4 GiB RAM,
  ~1.08 GiB of host swap in use). This replaces the earlier "unknown media":
  - `sdf`, one **EH0146FAWJB 146 GB SAS, spinning**: VG `vdisk01`, holding only cmp-05's `scsi0` (LV `vm-104-disk-1`, 140G
    virtual, 79.14% allocated). The pool is 143.75 GB (the 133.88 quoted before was GiB, same pool) and **82.76% full**
    (118.97 GB; 77.5% on 2026-10-04). It is smaller than the 140 GiB virtual disk, so the pool can fill before the guest's disk
    does, and a full thin pool corrupts guests.
  - `sda`, **Kingston SA400 120G SATA SSD**, the only SSD in the host: VG `pve` = root (also the `local` dir storage, ~37 GiB),
    swap (~7.5 GiB, so host swap is on the SSD) and the `data` thin pool = storage `local-lvm` (49.7 GiB, empty).
  - Empty or unused spinning disks, none faster than `vdisk01`: `sdd` (same EH0146FAWJB, VG `vdisk02`) and `sdb` (WDC WD10EZEX 1 TB
    SATA, VG `data-050`, 980 GB lvmthin).
  - `sdk`, **ST4000DM004 4 TB SATA, a desktop SMR model**: VG `data-020` (3.97 TB lvmthin), holding cmp-05's `scsi3` (3500G
    virtual, 0% written). SMR disks degrade under sustained random writes: check before Longhorn uses it.
  - Six more EH0146FAWJB SAS disks (`sdc`, `sde`, `sdg`-`sdj`) are not LVM PVs; zvols `zd0` (50G) and `zd16` (300G) show they back
    ZFS pools `data-100` (`scsi2` 50G) and `data-200` (`scsi1` 300G). **Which disks form which pool is inferred from pool sizes
    (unverified; `zpool status` not run).**
- **cmp-05 was the only control-plane node whose etcd disk was spinning, until 2026-12-26.** Proxmox API, 2026-11-24: cmp-01..04 have `scsi0` 50G with
  `ssd=1` (cmp-01/02 on storage `SSD`, cmp-03/04 on `vmdisks`), `balloon: 0`, `cpu: host`. cmp-05 (VM 104, created later, qemu
  11.0.2) has `scsi0` 140G on `vdisk01`, no `ssd` flag, no `balloon` key, `cpu: x86-64-v2-AES`, `virtio-scsi-single` with iothread.
- **Measured 2026-11-24** (node-exporter, 2-day mean of `sda`, a different window from the 7-day figures above): write 0.56 / 1.57 /
  0.73 / 0.78 ms on the other four nodes against **8.9 ms on cmp-05**; read 0.27-0.33 ms against **22.4 ms**. This is what the
  guest sees, so it is consistent with a spinning disk but is not proof; the host's `lsblk` is the proof.
- **etcd runs on every control-plane node** (four since 2026-12-23), and the leader was hiro-cmp-03 on 2026-10-04, so cmp-05's slow
  disk does not gate commits while the other three members are up (quorum is 3). Quiet-cluster baseline (2026-10-05): p99 WAL fsync 51 ms on cmp-05 against 4-15 ms, backend commit
  63 ms against 4-16 ms.
- **Why pods land on cmp-05 is unproven.** 12 of the 30 pods created 00:20-00:45Z on 2026-10-03 did (cmp-03 10, the rest 2-3), but
  cmp-05 holds a normal share of pods (41 against 28-44) and the highest memory requests (83%), so default LeastAllocated scoring
  should not favour it. Recreate replacements returning to the node they vacated is the likelier cause (unchecked). The claim that
  the scheduler piles pods there for the most free CPU is weakly supported.
- **Control-plane impact of a storm is unmeasured:** the apiserver request histograms returned no data when this was checked.
- **Before blaming the network for a slow pull on this node, query `sda` write latency and utilisation first** (the 2026-08-30
  audacity pull, 15m50s, was blamed on east-west networking; its disk metrics were never checked).

## What the alert cannot see

- Any device other than the system disk (`sda`, or `vda` on `hiro-cmp-06`), including Longhorn's data disks (`sdb`, `vdb`).
- Latency below the VM (the hypervisor's own disks are `job="integrations/unix"` and are not covered).
- A node whose node-exporter is down: the series vanish and the alert cannot fire (`NodeExporterDown` covers that).
