# Runbook: adding a Talos worker node (`hiro-cmp-06`)

> **Status: in progress.** `hiro-cmp-06` was added on 2026-12-18 by following this page (first apply with `topf apply`, owner-run); the
> first-join checks are in the Log. The ISO build step is the owner's and the other session's, and what auto-balance does to replicas over the
> next day is not yet recorded. Anything marked **UNVERIFIED** is read from docs or inferred; fix this page the first time it is wrong and
> keep the log at the bottom current.

The VM is a Proxmox guest, 3 vCPU / 16 GiB, a **virtio-blk** machine whose disks are addressed by **serial**, never by hypervisor name
(this repo is public; no hypervisor names, addresses or storage names go in it): serial `OS` (`/dev/vda`, ~150 GB) is the Talos install disk
(`talos/node/hiro-cmp-06/11-install-disk.yaml`), serial `LONGHORN` (`/dev/vdb`, ~268 GB, about 250 GiB) is the Longhorn user volume (`talos/node/hiro-cmp-06/05-machine-volumes.yaml`). The other nodes use `/dev/sda` and `/dev/sdb` from `talos/all/`. A third disk is not configured: see *Open questions*.

What a worker is, here: topf applies `talos/all/` then `talos/worker/` (not `control-plane/`). So it has no etcd, no apiserver,
controller-manager or scheduler, no VIP (`Layer2VIPConfig` is only valid on control-plane nodes), and no `NoSchedule` taint to
remove. `talos/worker/01-network.yaml.tpl` carries its static address and gateway; its MAC and IP are in `talos/topf.yaml`.

## Before you start

1. **Merge the PR, then `git pull --ff-only`.** Flux runs `origin/main`, and the tasks below read `talos/topf.yaml` from your tree.
2. **`task talos:validate`** (renders every node, runs `talosctl validate --mode metal`; all six passed on 2026-12-18, run in the repo's
   devcontainer image `jdxcode/mise:2026.12.6-debian` with the tools from `.mise.toml`). It needs `topf` and `talosctl` on the PATH,
   `talos/secrets.sops.yaml` and the age key. Never print or diff a rendered config (`talos/AGENTS.md`, *Never print a rendered config*).
3. **The address is free and the MAC is the VM's.** `192.168.25.26` is in no manifest and did not answer ping on 2026-12-18. Cilium's
   LB pool (`kubernetes/apps/kube-system/cilium/app/networks.yaml`) is the whole `192.168.25.0/24`, so `.26` is inside it, exactly as
   `.21` to `.25` are. That is harmless only while every `LoadBalancer` Service pins its address with `lbipam.cilium.io/ips` (the three
   that exist do: k8s-gateway, both envoy gateways, `.100` to `.102`, checked 2026-12-18). An unpinned `LoadBalancer` Service could be
   handed any free address in the /24, `.26` included. Also check `.26` is not in the router's dynamic DHCP pool for other clients. A reservation that binds `.26` to this VM's MAC is fine and is what makes `topf apply` work (step 2).
   Confirm the MAC in the VM's hardware tab against `data.mac` for `hiro-cmp-06`.
4. **Quiet things first** if you are cautious: `task cluster:health` for a baseline. Adding a node touches nothing on the other five.

## Disk serial convention

Every new Talos VM gets a Proxmox `serial=` on each disk, named for the disk's **role, never the node**: `OS` (Talos install disk),
`LONGHORN` (the Longhorn user volume), `LOCAL-HP` (the future `local-hostpath` volume). Short, uppercase, hyphens allowed; Proxmox's
exact length limit was not confirmed. Serials need to be unique only within a VM, so the same three names repeat on every node, which
is what lets one selector (`disk.serial == 'LONGHORN' && !system_disk`) live in `talos/all/` later. A VM that lacks a serial matches
nothing, so the volume does not provision and nothing claims the wrong disk. The fleet (hiro-cmp-01 to -05) is not converted yet:
revisit-register row 33. `hiro-cmp-06` carries its selectors in `talos/node/hiro-cmp-06/` (written from the VM's real `talosctl get disks` output, 2026-12-18), and the existing nodes keep `/dev/sdX`.

## 1. Build the boot media

The VM needs a Talos ISO in maintenance mode. Use the same schematic and version as the other nodes, so the extensions match:

- Schematic: `talos/schematic.yaml`. Its ID is what topf derives for the installer image; Image Factory returns the ID for a
  schematic file with `curl -sX POST --data-binary @talos/schematic.yaml https://factory.talos.dev/schematics`.
- Version: `talosVersion` in `talos/topf.yaml` (v1.14.7 on 2026-12-18). Do not bump it for this.
- ISO URL shape: `https://factory.talos.dev/image/<schematic-id>/<talosVersion>/metal-<arch>.iso`. **UNVERIFIED:** use the
  architecture the Proxmox VM runs (the other nodes' `talosctl -n <ip> version` shows it).

**Derive the URL when you need it; do not copy one from this page or from a prompt.** Version, schematic and architecture all change
(a Talos bump, an edited `talos/schematic.yaml`, a different VM type), and a stale ISO gives a node the wrong version or missing
extensions (Longhorn needs `iscsi-tools` and `util-linux-tools`). Derivation, in this order:

```bash
ver=$(yq '.talosVersion' talos/topf.yaml)
id=$(curl -sX POST --data-binary @talos/schematic.yaml https://factory.talos.dev/schematics | jq -r .id)
arch=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')   # amd64 on 2026-12-18
echo "https://factory.talos.dev/image/${id}/${ver}/metal-${arch}.iso"
curl -sI "https://factory.talos.dev/image/${id}/${ver}/metal-${arch}.iso" | head -1   # expect 200
```

Dated example only (2026-12-18: v1.14.7, amd64, schematic `c23d1653...4fe8d6a`): it is not an instruction. After the node boots,
`talosctl -n <boot-ip> -e <boot-ip> version --insecure` must report the tag you derived.

Attach the ISO to the VM and boot it. The console should show the Talos maintenance screen with an address from DHCP.
Which address it shows decides how you apply (step 2). With a router reservation binding the MAC to `192.168.25.26`, it boots on `.26` and `topf apply` works as written. Without one it shows some other DHCP address, `<boot-ip>`: note it (or find it in the router's lease table by the MAC), and use the `--insecure` fallback in step 2, since the static address only arrives with the config.

Check the disks the node sees before you apply anything (maintenance mode answers `--insecure`):

```bash
talosctl -n <boot-ip> -e <boot-ip> get disks --insecure
```

On the booted VM (2026-12-18, Talos v1.14.7) `get disks` showed `vda` ~150 GB serial `OS` and `vdb` ~268 GB serial `LONGHORN`, so the
selectors in `talos/node/hiro-cmp-06/` match `disk.serial == "OS"` (install) and `disk.serial == 'LONGHORN' && !system_disk` (volume).
**Re-check the SERIAL and SIZE columns before applying**: `vdb` must be the ~268 GB `LONGHORN` disk. A disk without a serial matches
nothing, so the volume does not provision rather than claiming the wrong disk. This VM is virtio-blk because Talos did not report serials for
`scsi-hd`; the other nodes' `/dev/sdX` paths from `all/` do not match it, which is why the node override exists.

## 2. First apply

**Per-node disk selectors** (`talos/node/hiro-cmp-06/`, applied after `worker/`, written from the real serials 2026-12-18). Rendered and `task talos:validate`'s script passed for all six nodes, with no node contacted: `hiro-cmp-06` renders the serial selectors, `hiro-cmp-05` still renders `/dev/sda` and `/dev/sdb`. **A node-level `UserVolumeConfig` `longhorn` patch must restate `minSize: 10GiB` and `grow: true`**: with only `diskSelector`, `talosctl validate` fails with `UserVolumeConfig/longhorn: min size or max size is required`. The `UnattendedInstallConfig` override needs only `provisioning.diskSelector.match`. Check rendered values per document without printing the config (`yq` the selector only).

`task talos:apply-node` **cannot do this one**: its precondition `talosctl --nodes {{.IP}} get machineconfig` needs a node that already
has a machine config, and a node in maintenance mode has none. `topf apply` can: it detects maintenance mode itself. Verified
2026-12-18 with `topf apply --dry-run` against the booted VM (topf 0.6.2): it logged `all nodes are in maintenance stage. ignoring the
post-apply checks`, showed the full config as a diff against nothing, and applied nothing. topf reaches the node at the `ip` in
`talos/topf.yaml` (`192.168.25.26`), so the VM must already answer there. **Precondition:** a router reservation for the VM's MAC at `192.168.25.26`, or the apply fails or hangs with no clear reason. On 2026-12-18 `hiro-cmp-06` got `.26` from a router reservation for its MAC (owner-confirmed), and the `topf apply` dry-run reached it there. If the booted VM shows a different address, use the fallback below.

```bash
cd talos
topf apply --dry-run --nodes-filter '^hiro-cmp-06$'
topf apply --nodes-filter '^hiro-cmp-06$'
```

The first command is the read-only check; the second asks for confirmation and applies. Leave `--auto-bootstrap` off (a worker
joins an existing cluster). Do not paste the dry-run diff anywhere: it holds the discovery cluster ID, and everything else it
redacts is only as safe as topf's redaction.

Fallback if `topf apply` misbehaves on a maintenance-mode node (the manual route, not needed so far):

```bash
cd talos
topf render --nodes-filter '^hiro-cmp-06$' --output clusterconfig
talosctl apply-config --insecure --nodes <boot-ip> --file clusterconfig/hiro-cmp-06.yaml
```

- `--insecure` (fallback only) is required because the node has no client certificates yet. No `--mode`: a new node installs and reboots.
- After the config applies, the node installs to the `OS` disk (`/dev/vda`), reboots and comes back on `192.168.25.26`.
- **No bootstrap.** A worker joins the existing cluster; `task bootstrap:talos` and `--auto-bootstrap` are for a new cluster and must
  not be run here.
- A rendered file (fallback route) holds the cluster secrets in plaintext. Do not print it. Delete `talos/clusterconfig/hiro-cmp-06.yaml` when
  the node is up (the directory is gitignored, but the file is still there).
- `hiro-cmp-06` is already applied with the disk schedulable (owner decision, below). Only for a **later** worker where that is not wanted: do not apply before the Longhorn step below.

### Keeping the Longhorn disk unschedulable until the hardware is ready

`talos/all/08-longhorn-nodeconfig.yaml` gives every node the annotation `node.longhorn.io/default-disks-config` with
`allowScheduling: true`, and Longhorn builds a node's disk from it **at first registration** (`docs/gotchas-storage.md`, *Node
and disk config is in Git*). So a plain first apply registers `hiro-cmp-06` with a schedulable disk, and Longhorn can place or
rebalance replicas on it at once.

**Decision (owner, 2026-12-18, after the auto-balance point was raised): accept schedulable on join.** It is not passive:
`replicaAutoBalance: best-effort` is set on the Longhorn HelmRelease and on every StorageClass (checked 2026-12-18), so as soon as the
node registers Longhorn may start moving **existing** replicas onto its single disk, with no gate. Expect that after the first apply:
watch replica rebuilds and node load (`docs/gotchas-storage.md`), and expect a Postgres instance may land on the node. The options
below are kept for a later worker where schedulable on join is not wanted; they no longer apply to `hiro-cmp-06`, which has joined. To keep a new node's disk out, use option A **before** that node's first apply (B has a race window,
and the first rebalance can start inside it). Either way, confirm the size check in step 1 passed first. Two ways to keep it out; prefer A.

- **A. Register it unschedulable.** For a later worker, before its first apply, add a temporary per-node override that sets the same annotation with
  `allowScheduling: false`, as `talos/node/hiro-cmp-06/08-longhorn-nodeconfig.yaml` (topf applies `node/<host>/` last, per
  `talos/README.md`):

  ```yaml
  ---
  apiVersion: v1alpha1
  kind: KubeNodeConfig
  annotations:
    node.longhorn.io/default-disks-config: '[{"path": "/var/mnt/longhorn", "allowScheduling": false, "storageReserved": 0}]'
  ```

  Keep it uncommitted, or commit it and delete it in the PR that opens the disk. **UNVERIFIED:** that the annotation value is replaced
  rather than rejected by the merge, and that `task talos:validate` accepts it; run validate with the file in place and, after the
  node registers, read `spec.disks.*.allowScheduling` on the Longhorn node (below). Because the annotation only fires when the node
  has no disks, deleting the file later does not turn scheduling on by itself: that is step B.
- **B. Patch it the moment the node registers.** Race-prone (there is a window), so do it immediately:

  ```bash
  kubectl -n storage get nodes.longhorn.io hiro-cmp-06 -o jsonpath='{range .spec.disks.*}{.path}{" "}{.allowScheduling}{"\n"}{end}'
  kubectl -n storage patch nodes.longhorn.io hiro-cmp-06 --type merge -p '{"spec":{"disks":{"default-disk-<id>":{"allowScheduling":false}}}}'
  ```

  The disk key is generated (`default-disk-<id>`): read it from the first command, which also prints the flag.

Either way, check that **no replica landed there**:

```bash
kubectl -n storage get replicas.longhorn.io -o custom-columns='NODE:.spec.nodeID,VOL:.spec.volumeName' --no-headers | grep -c hiro-cmp-06
```

It should print `0`. `Schedulable=True` in the disk's *conditions* is not the flag: it tracks capacity. Read the spec
(`docs/gotchas-storage.md`).

**When you say the hardware is ready:** set `allowScheduling` to `true` on the disk with the same patch, then watch the spread
(`kubectl -n storage get replicas.longhorn.io ... | sort | uniq -c`). Existing volumes do not move by themselves except through
`replica-auto-balance`; new volumes and rebuilds will start using the disk. Delete the override file if you used A.

## 3. Post-join checks

Wait for the node to appear, then, in order:

```bash
kubectl get node hiro-cmp-06 -o wide
kubectl get node hiro-cmp-06 --show-labels | tr ',' '\n' | grep -E 'control-plane|longhorn'
```

- `Ready`, `INTERNAL-IP 192.168.25.26`, and **no** `node-role.kubernetes.io/control-plane` label (that label also keeps CoreDNS off it,
  on purpose: `kubernetes/apps/kube-system/coredns/app/helmrelease.yaml`). The `node.longhorn.io/create-default-disk=config` label
  should be present.
- **Cilium.** The agent is a DaemonSet pod and a new node pulls its images cold. Watch it reach `Ready`; a stuck `Init` has bitten
  a Cilium roll before (`docs/gotchas-cluster.md`, *A Cilium upgrade times out with one agent stuck in `Init`*, and
  `docs/revisit-register.md` old row 30, closed 2026-12-26, which named a node where `cilium-dbg` is not cached as the untested case, so this is that case):

  ```bash
  kubectl -n kube-system get pods -o wide --field-selector spec.nodeName=hiro-cmp-06
  ```

  Expect `cilium-*` and `cilium-envoy-*` `Running`. Then check pod networking from the node: a pod scheduled there reaches
  `10.43.0.1:443` (the incident in `docs/gotchas-cluster.md`, 2026-08-25, was exactly that failing on one node).
- **Talos.** The node is not in your `talosconfig` `nodes` list, but a control-plane endpoint can reach it:

  ```bash
  talosctl -n 192.168.25.26 -e 192.168.25.21 version --short
  talosctl -n 192.168.25.26 -e 192.168.25.21 get volumemountstatus
  talosctl -n 192.168.25.26 -e 192.168.25.21 service
  ```

  `volumemountstatus` must list the `longhorn` user volume mounted at `/var/mnt/longhorn` on `/dev/vdb`, and `EPHEMERAL` on `/dev/vda`.
  On 1.14 the user volume is mounted `noexec`: that is expected and only replica data lives there (`talos/AGENTS.md`).
  `service` must show no `etcd`, `apid` and `kubelet` running.
- **Longhorn.** The node object exists, the disk is `Ready`, scheduling is what you chose, and the instance-manager and manager
  pods are up:

  ```bash
  kubectl -n storage get nodes.longhorn.io hiro-cmp-06 -o wide
  kubectl -n storage get pods -o wide --field-selector spec.nodeName=hiro-cmp-06
  ```

  A `DiskFilesystemChanged` condition means the disk carried an old Longhorn filesystem: recover it as in `docs/gotchas-storage.md`.
- **Cluster.** `task cluster:health`, and the Prometheus stack's node-level alerts stay quiet for 15 minutes (`KubeNodeNotReady`,
  `LonghornNodeNotReady`, `NodeExporterDown`). Note the node is 3 vCPU / 16 GiB, unlike the others (about 11.8 GiB): allocatable CPU
  and memory change and the node request alerts are computed per node.
- **Servers outside the cluster that check their proxy.** Envoy reaches them from the node's own address. From a pod on the new node, run
  the check in [runbook-add-app](runbook-add-app.md) (*Routing a server outside the cluster*) against Home Assistant; a 400 means its
  `trusted_proxies` lacks this node, and requests would fail only when they pass through it.

## 4. After it is up

- Delete `talos/clusterconfig/hiro-cmp-06.yaml`, and any `node/hiro-cmp-06/` override you do not intend to keep.
- Detach the ISO in Proxmox so a reboot does not boot maintenance mode. **UNVERIFIED** whether a boot-order change is needed: Talos
  installed to `/dev/vda` should be ahead of an empty optical drive; check on the first reboot.
- Update the node tables in `.github/copilot-instructions.md` (done in the PR with the Git change, but the CPU and memory numbers
  there are the VM's spec, not measured) and the roll order in `docs/runbook-talos-rolling-upgrade.md`, which puts the worker first.
- Day-two changes to it use the normal path: `task talos:apply-node IP=192.168.25.26 MODE=try TIMEOUT=5m` (it has a machine
  config now, so the precondition passes) and `task talos:upgrade-node IP=192.168.25.26`. `apply-node` runs
  `scripts/talos-check-etcd-encryption.sh` first; it reads the apiserver's `encryptionconfig.yaml` from the node, which a worker does
  not have, so the script now skips when the rendered config's `machine.type` is `worker`. Checked 2026-12-18 against a
  freshly rendered worker config (topf 0.6.2, no node contacted): it printed the skip line and exited 0. Still run `DRY_RUN=1` first.

## No task needed for the first apply

`topf apply --nodes-filter '^hiro-cmp-06$'` already handles a node in maintenance mode (see *First apply*), so the `apply-new-node` task proposed earlier is dropped. Day-two applies keep using `task talos:apply-node`.

## Open questions

- **A third disk (`LOCAL-HP`).** The plan is a single-drive disk for `local-hostpath`. It is not on this VM yet and no volume is configured for it: there is no consumer in this cluster today (`local-path` is not a storage class, and the `local-hostpath` `UserVolumeConfig` in `talos/all/05-machine-volumes.yaml` is commented out and selects `/dev/sda`, the install disk). When it is added, select it by `disk.serial == 'LOCAL-HP'` in `talos/node/hiro-cmp-06/`, in the separate local-hostpath PR. A further unallocated disk belongs to other VMs and Talos must not see it.
- **Schedulable on day one**: decided yes (2026-12-18), see *Keeping the Longhorn disk unschedulable*.
- **Where Postgres instances may run.** CloudNativePG's `podAntiAffinityType: required` spreads three instances over distinct nodes
  and nothing pins them to control planes, so one can land on the worker (and its node's longhorn disk is single). Decide whether
  that is wanted before opening the disk.

## Log

| Date | What | Notes |
|---|---|---|
| 2026-12-18 | Disks checked on the booted VM (virtio-blk, so `vda`/`vdb`, not `sda`/`sdb`); `talos/node/hiro-cmp-06/` written with serial selectors | `OS` ~150 GB, `LONGHORN` ~268 GB (~250 GiB). Dry-run of `topf apply` against the node in maintenance mode: it detected maintenance, showed the full config, applied nothing. |
| 2026-12-18 | First apply: `topf apply --nodes-filter '^hiro-cmp-06$'` (owner ran it) | Owner accepted the Longhorn disk schedulable on join. |
| 2026-12-18 | First-join baseline, read about 3 minutes after the node joined | Node Ready, no control-plane label. Cilium, cilium-envoy, Spegel, Alloy, node-exporter and Multus Running, 0 restarts. Longhorn `instance-manager` up in ~2 min; Longhorn node and its one disk Ready and Schedulable (268 GB, 263 GB free). 0 replicas moved onto it yet, 23 volumes healthy. No stuck pods. |
| 2026-12-18 | `longhorn-manager` on the node restarted once about 2 min after starting | Last log line was a fatal on the `default-replica-count` setting: "the object has been modified" (two writers on one Longhorn setting at first start). It recovered on the restart. Seen once; not yet a known pattern. Worth a look if it repeats on the next new node. |
| 2026-12-18 | Disk write latency right after boot | `vda` ~51 ms, `vdb` ~5.6 ms (5-minute mean, during image unpacking). A boot burst, not a baseline. Compare: cmp-05 15.8 ms is its normal; the fast nodes are 0.6 to 1.5 ms. **Re-read `vda` after a day or two** (`rate(node_disk_write_time_seconds_total{device="vda",instance="192.168.25.26:9100"}[1h]) / rate(node_disk_writes_completed_total{...}[1h])`). `NodeSystemDiskWriteLatencyHigh` covers `vda` once #1263 merges. |
| | | |
