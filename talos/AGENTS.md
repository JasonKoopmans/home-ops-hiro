# Talos (`talos/`)

> Area rules for `talos/`. Repo-wide rules are in `.github/copilot-instructions.md`; layout and commands are in `talos/README.md`.

- Talos machine configuration lives in `talos/`, rendered by [topf](https://github.com/postfinance/topf) (it replaced the archived talhelper). `talos/topf.yaml` lists the nodes and versions; patch files in `talos/all/` and `talos/control-plane/` (applied in filename order, `.tpl` files are Go templates) are merged over what topf generates. The layout and its conventions are in `talos/README.md`.
- **Do not modify Talos configs** unless the issue explicitly asks for infrastructure-level changes. Most application-level work happens only in `kubernetes/`.
- `talosVersion` and `kubernetesVersion` in `talos/topf.yaml` must be a compatible pair, and they are what `task talos:upgrade-node` and `task talos:upgrade-k8s` act on, so Git ahead of the nodes is an upgrade waiting to happen. Do not bump them as a side effect.
- Renovate tracks `talosVersion` from the GitHub releases of `siderolabs/talos` (the `ghcr.io/siderolabs/installer` image stopped at 1.13, so it cannot see 1.14 or later) and `kubernetesVersion` from the `ghcr.io/siderolabs/kubelet` image. Both PRs are merged by hand, then rolled with `task talos:upgrade-node` and `task talos:upgrade-k8s`. The whole sequence for a Talos roll (node order, what to run before the first node, per node and after the last, Longhorn and Postgres handling) is `docs/runbook-talos-rolling-upgrade.md`.
- **Every Talos or Kubernetes upgrade starts with `task longhorn:backup-all` and ends with `task longhorn:backup-prune`,** 3 days later. Nothing else deletes the snapshots and S3 backups the first one makes. When you help with an upgrade, tell the owner the prune is still due; `delete=true` always asks in a terminal, so leave that run to the owner and never script an answer to the question.
- **`talosVersion` is also the machine-config version contract** topf renders for. At 1.14 that is the full multi-document format (`KubeAPIServerConfig`, `KubeletConfig`, `KubeNodeConfig`, `KubeCoreDNSConfig`, `UnattendedInstallConfig`, `ResolverConfig`, …), and Talos rejects a config that sets the same thing in both v1alpha1 and a document. Settings the documents own go in documents; only etcd, `machine.certSANs`, `sysctls`, `files` and `time` are still v1alpha1. `talosctl upgrade` does not regenerate config, so a version bump is safe to roll, but `generate-config`, `apply-node` and bootstrapping a new node all use the new contract.
- topf emits every 1.14 default, including ones this cluster has not chosen, and omitting a document does not remove it. They are deleted explicitly with `$patch: delete`: Flannel (`KubeFlannelCNIConfig`, Cilium is the CNI) and workload isolation (`SecurityProfileConfig`, #760) in `talos/all/10-disabled-defaults.yaml`, the PodSecurity admission document in `talos/control-plane/00-cluster.yaml` (the cluster does not enforce it), and weekly `FilesystemTrimConfig` in `talos/all/09-filesystem-trim.yaml` until the Proxmox disks have `discard=on`. kube-proxy is disabled (Cilium replaces it). After any topf or Talos bump, and before any apply, run `task talos:validate` (renders every node and runs `talosctl validate --mode metal`) and read `task talos:apply-node IP=<ip> MODE=no-reboot DRY_RUN=1` for each node. There is no CI gate for `talos/`; Flux Local only builds `kubernetes/**`.
- **`talos/secrets.sops.yaml` must exist.** If topf finds no secrets file it generates a new bundle instead of failing, and a config rendered from that cannot talk to the running cluster. The Taskfile checks for it first; restore it from Git, never regenerate it.
- **Etcd encryption key.** The cluster's Secrets are encrypted under secretbox key `key2`; a config that renders any other key name leaves a node's kube-apiserver unable to decrypt them and it never becomes ready (talhelper 3.1.17 rendered `key1`; seen on hiro-cmp-01 in `try` mode, 2026-10-08). topf renders `key2` with the same secret, and `task talos:apply-node` still runs `scripts/talos-check-etcd-encryption.sh` first and refuses a config whose key differs from the node's live one. Keep that check across tool and Talos bumps.
- **Applying config is not a no-op.** Each apply restarts the kubelet and the three control-plane static pods on that node and moves the VIP if it holds it. Do one node at a time, the etcd leader (`talosctl etcd status`) last: `task talos:apply-node IP=<ip> MODE=try TIMEOUT=5m`, confirm `curl -sk https://<ip>:6443/readyz` returns 200 or 401 and the node's control-plane pods are Ready, then repeat with `MODE=no-reboot`. topf renders the config and `talosctl apply-config` applies it, because `topf apply` has no try-mode timeout.
- **A worker (`hiro-cmp-06`) gets `all/` and `worker/`, never `control-plane/`.** Its first apply is `topf apply --nodes-filter '^hiro-cmp-06$'`, which detects maintenance mode (dry-run checked 2026-12-18), because `task talos:apply-node` needs an existing machine config (`docs/runbook-talos-add-worker.md`). Never give it a `Layer2VIPConfig`.
- **Changing a node's role (demote to worker, promote) is not an `apply-config`.** The Talos 1.14 docs describe no in-place `machine.type` change; the documented path is `talosctl reset` (graceful, leaves etcd), `kubectl delete node`, then `apply-config --insecure` with the new role's config. Do not flip `role:` in `topf.yaml` and apply it to a live node. A worker's address comes from `talos/worker/01-network.yaml.tpl`, which has no VIP. Steps, quorum order and the unverified points: `docs/runbook-talos-demote-control-plane.md`.

## Checking a Talos release before rolling it

Found evaluating the 1.13 ➔ 1.14 bump (#748, 2026-10-05); the method applies to every minor.

- **A Renovate PR body quotes a stale changelog.** For a `.0` release it links the `-beta1` section of `CHANGELOG.md`. Diff against
  the real notes: `gh release view v1.14.0 -R siderolabs/talos --json body`. Here the GA notes have no "noexec on EPHEMERAL"
  section (the commit that added it was followed by `fix: drop noexec for KUBELET, EPHEMERAL and CRI`), and they add sections the
  PR body lacks: a unified `--namespace` flag, `ExtensionServiceConfig`, Secure Boot lockdown, multipath via `EtcFileConfig`.
- **Longhorn here is the v1 data engine.** Its engine binaries live at the hard-coded `/var/lib/longhorn/engine-binaries/`, on
  EPHEMERAL, not under `defaultDataPath: /var/mnt/longhorn`. A future noexec on EPHEMERAL would break it, so re-read each minor's
  GA notes and `volumeconfig/system_volumes.go` for that. A separate effect that is real in 1.14: `UserVolumeConfig`
  `mount.secure` (default `true`) now implies noexec in code (1.13: nosuid,nodev), so `/var/mnt/longhorn` goes noexec on upgrade.
  That is replica data only and nothing executes there; verify after the roll with `talosctl get volumemountstatus`.
- **etcd metrics** stay pinned to 2381 through `listen-metrics-urls`, unaffected by the 2383 move.
- **Trim.** The default `FilesystemTrimConfig` (168h) is emitted by the 1.14 contract and absent on an upgrade of an old config.
  Talos trim is the node filesystem layer and Longhorn trim (`default-jobs.yaml`) is the guest-PVC layer. The Proxmox `scsi`
  disks have no `discard=on`, so a node trim reaches no host storage (revisit-register #17).
- **Scrub.** `FilesystemScrubConfig` is off by default; when on it runs `xfs_scrub -T -v` without `-n`, so it repairs online.
- **Image cache.** The Talos image cache is static boot-media content (an IMAGECACHE partition) that the installer image does not
  carry, with no runtime pinning; Spegel is the dynamic layer. Spegel's hosts path `/etc/cri/conf.d/hosts` is kept in 1.14.
- **extraMounts.** Kubelet `extraMounts` are gone from the 1.14 multi-document config (upstream #14411); this repo uses
  `UserVolumeConfig`, so it is not exposed.
- 1.14.2 enables `CONFIG_BLK_WBT`; cmp-05's system disk was a spinning disk at about 16ms per write then, and is an SSD
  since 2026-12-26 (`docs/runbook-node-disk-slow.md`).

## Never print a rendered config

A rendered machine config (topf output, `talosctl apply-config --dry-run` diffs, anything under `clusterconfig/`) contains the API-server and aggregator CA private keys, the service-account key, the discovery cluster id and secret, the etcd secretbox `secret` and `cluster.token` (a short value that a "long base64" filter does not catch). Do not `diff`, `cat` or `yq`-print one into a session.

Line-anchored redaction does not work: a `yq 'del(.secret)'` missed a nested secret, a `sed` anchored on `^( *)key:` was defeated by the `> ` diff prefix and PEM body lines, and an unfiltered `apply-config --dry-run` diff printed the bootstrap token (2026-10-09, during the topf render test). Instead:

1. Split each config into documents (`yq -s '"d_"+(.kind // "main")+"_"+(.name // "")'` after `sort_keys(..)`) and compare `shasum` per document, printing only equal, differs or only-in-X.
2. For a differing non-secret document, print a sanitised copy: replace `[A-Za-z0-9+/=_-]{32,}` and drop lines matching `token|secret|BEGIN|END|PRIVATE`, applied **before** diffing, never as a post-filter anchored to the line start.
3. Compare secret fields by hashing the decoded value and print SAME or DIFF only.
4. Delete rendered output and `clusterconfig/` directories from the scratchpad when done. If a leak happens anyway, say so plainly and let the owner decide about rotation.

## What the topf migration taught

- **A bad config under `MODE=try` still hurts.** On 2026-10-08 talhelper's `key1` render on hiro-cmp-01 auto-reverted at +5 minutes as designed,
  but meanwhile the apiserver hammered local etcd, etcd health failed for about 5 minutes and the OOM killer hit best-effort pods twice
  (cmp-01 runs near 97% memory). Try mode bounds the outage; it does not make a wrong config free. Gate on `readyz` returning 200 within
  about 2 minutes, not on "it reverted".
- **`talosctl apply-config --dry-run` logs the same "apply config request" dmesg line as a real apply.** A watcher that counts that
  line fires on dry-runs; check the machineconfig version instead.
- **Verify from node state, not from a watcher armed beforehand,** when the owner may apply first: the baseline count already included
  their apply.
- **go-task dynamic `sh:` variables ignore the task's `dir:`.** #753's Taskfile failed with `clusterconfig/-.yaml not found` (the
  guard failed closed and nothing was applied; fixed in #754). Run the real `task` before claiming a Taskfile change works.
