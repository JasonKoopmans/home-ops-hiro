# Node placement: which node an app may run on, and why

> **Status:** reference. The nodes differ in CPU features, etcd membership and disks. Read this before pinning an app to a node, or
> moving one.

Most apps need no rule: let the scheduler choose. Every rule shrinks where an app can start after a node loss.

## What the nodes offer

Checked 2026-12-30. CPU counts and memory are in `.github/copilot-instructions.md` (*Cluster Details*).

| Node | Physical CPU (Proxmox host) | VM CPU type | AVX / AVX2 in pods | etcd | System disk | System disk write: 3-day mean, highest 10 minutes |
|---|---|---|---|---|---|---|
| `hiro-cmp-01` | i5-8400T (`vm01`) | `host` | yes / yes | yes | SSD | 0.5 ms, 4.7 ms |
| `hiro-cmp-02` | i5-8400T (`vm02`) | `host` | yes / yes | yes | SSD | 1.5 ms, 2.9 ms |
| `hiro-cmp-03` | i5-7400T (`vm03`) | `host` | yes / yes | yes | SSD | 0.7 ms, 1.2 ms |
| `hiro-cmp-05` | i3-6100 (`vm05`) | `x86-64-v2-AES` | no / no | yes | SSD since 2026-12-26 | 0.6 ms, 0.8 ms |
| `hiro-cmp-06` | i5-3470 (`vm06`) | `x86-64-v2-AES` | no / no | no (worker) | SSD | 4.8 ms, 36 ms |

- **`hiro-cmp-06` has the slowest system disk now, although it is an SSD.** `local-lvm` on `vm06` is the host's only SSD (APS-SL3N-512) and also
  holds Proxmox itself. The cause of the gap is not known. It is far below the 100 ms alert and no etcd member depends on it.
- **Longhorn data sits on a separate disk:** SSD on -01 to -03, spinning SAS on -05 (`data-200`) and -06 (`sas-stripe`). The system disk numbers say
  nothing about it.

## Choosing a rule

| The app needs | Use | Do not use |
|---|---|---|
| AVX or AVX2, or it crashes | A **required** node affinity (see *CPU features*) | A preference: it lands on the wrong node one day |
| To stay away from etcd (bursts of CPU or disk) | `node-role.kubernetes.io/control-plane` with `DoesNotExist`, **preferred**. Required only if it may stay down when the one worker is down | The hostname of the current worker |
| A fast system disk (large images, much scratch space) | A preference by hostname, dated | A required rule: disks get replaced |
| More CPU, or speed only | A preference | A required rule |

- **Write the reason, the date and a link in the comment above the rule.** Keep the measurements in one doc, not in each manifest.
- **Require something only after a crash or a documented need.**
- **No list of pinned apps is kept here, because it would go stale.** Search instead:

  ```bash
  git grep -nE 'hiro-cmp-0[0-9]|nodeAffinity|nodeSelector|avoidNodes' -- kubernetes/apps
  ```

## When a node changes

New disk, CPU type, memory or role: run `git grep -n '<node>'` over the whole repository and settle every mention in the same PR (still true, changed, or
history), and update the table above. This was missed when `hiro-cmp-05` moved to an SSD, so rules written for its old disk outlived it.

## CPU features

The symptom, the alert and a safe test are in [gotchas-cluster](gotchas-cluster.md#two-nodes-hide-avx-from-their-pods).

**How likely:** one container died of an illegal instruction in the 45 days to 2026-12-29 (n8n). It can hide until someone uses one feature.
Suspect AI, image and video tools, and databases that ask for AVX (MongoDB 5 and later). Most other software does not need it or checks first.

**VM CPU types.** Changing one needs a full VM stop and start.

| Type | Gives | Costs |
|---|---|---|
| `host` | Everything the chip has | Live migration is safe only between near-identical CPUs. That matters little here: Kubernetes moves the pods |
| `x86-64-v2-AES` | Live migration between all these hosts | Hides AVX and AVX2 |
| `x86-64-v3` | AVX2, with migration among `vm01`, `vm02`, `vm03` and `vm05` | Cannot run on `vm06` |

**The plan** (discussed with the owner 2026-12-30; none of it is applied yet):

1. **Now:** apps that need AVX2 name `hiro-cmp-01`, `-02` and `-03`, as n8n does.
2. **At the next planned maintenance of `hiro-cmp-05`:** set its CPU type to `host`. That makes four of five nodes AVX2-capable. It is an etcd member, so
   etcd has no spare while it is down. Check `/proc/cpuinfo` in a pod afterwards, then add it to the lists.
3. **When a second app needs AVX2:** replace the hostnames with one node label, `cpu-level/x86-64-v3: "true"`, set in `talos/` on the nodes that have it
   (x86-64-v3 is the standard level that includes AVX2). Apps require the label; a new node joins by carrying it.

`hiro-cmp-06` stays as it is: `host` would give it AVX but not AVX2, because the i5-3470 has none.

**Rejected:** Node Feature Discovery, which detects features and labels nodes by itself. It is one more component on every node, for five nodes that rarely
change. Look again if nodes come and go often, or if a GPU joins the cluster.

## Review on 2027-01-09: rules written for the old disk of `hiro-cmp-05`

Its system disk was slow until 2026-12-26, and several rules and stopgaps exist only for that. By 2027-01-09 the new disk will have two weeks of data and at
least one Saturday Renovate wave, which is the image-pull load it had not seen when it was moved.

1. **Measure** all five nodes over 7 days: the mean and the highest 10-minute average of system disk writes, and p99 etcd WAL fsync per member. Include
   the hours of the 2027-01-02 wave, and say if it was too small to be a test.

   ```promql
   1000 * sum by (instance) (increase(node_disk_write_time_seconds_total{device=~"sda|vda",instance=~"192.168.25.*"}[7d]))
     / sum by (instance) (increase(node_disk_writes_completed_total{device=~"sda|vda",instance=~"192.168.25.*"}[7d]))
   ```

   ```promql
   1000 * histogram_quantile(0.99, sum by (instance, le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket[7d])))
   ```

2. **Pass** means `hiro-cmp-05` is within about 3 times the other control-plane nodes and `NodeSystemDiskWriteLatencyHigh` did not fire for it. If it fails,
   keep the rules, record the numbers in [runbook-node-disk-slow](runbook-node-disk-slow.md) and set a new date.
3. **If it passes, go through every mention** (`git grep -n 'cmp-05'`) and remove or re-justify each rule. Known on 2026-12-30:

   | Where | Written because |
   |---|---|
   | `agents/agent-eshop` (`avoidNodes`) | Slow cold pulls |
   | `default/ollama` | Slow cold pulls. It needs the AVX2 nodes for speed as well, so -05 waits for CPU type `host` |
   | `lifeos/grafana` renderer | Chromium bursts raised etcd commit time on -05. The disk was part of it, but the contention with etcd may remain: test it |
   | `freecad`, `mcp-kubernetes` (`timeout`, `waitStrategy`) | Slow pulls: register row 16 says which others stay |

4. **Decide whether `kdenlive`, Prometheus and the renderer should prefer `hiro-cmp-05` over `hiro-cmp-06`** (the owner's question, 2026-12-30). For: -05 has more
   CPU and the faster system disk. Against: -05 runs etcd and has the least memory (about 9.4Gi, 61% requested on 2026-12-29, against 28% of
   about 15.5Gi on -06), and Prometheus writes mostly to its Longhorn volume, not the system disk. Compare Longhorn disk latency (`sdb`, `vdb`) too.
5. **Close out in the same PR:** update or close rows 13 and 16 of the [revisit register](revisit-register.md), leave the old measurements only in
   [runbook-node-disk-slow](runbook-node-disk-slow.md), refresh the table at the top, and delete this section.
