# Gotchas: cluster and network

Things that bit this cluster and will bite again. Dates are when it was observed: read the live object before trusting a
number. Talos-specific release-note checks live in [`talos/AGENTS.md`](../talos/AGENTS.md).

## Cilium BGP is configured but has never peered

Found 2026-08-23 during the Cilium 1.18.13 upgrade (#485): `cilium-dbg bgp peers` showed the peer (`192.168.1.1`, OPNsense)
stuck in `active` on all five nodes with no routes either way. BGP is disabled on the router; the
`CiliumBGPClusterConfig`/`PeerConfig`/`Advertisement` resources in `kubernetes/apps/kube-system/cilium/app/networks.yaml` have
been there since the initial commit and the advertisement selector reads like unedited cluster-template scaffolding. It was never
finished on the router side; it is not a regression.

- **What serves traffic is `CiliumL2AnnouncementPolicy`** (`l2announcements.enabled: true`): `envoy-external`, `envoy-internal`
  and `k8s-gateway` all take their `EXTERNAL-IP` from the `192.168.25.0/24` pool by ARP. BGP has never been in the path.
- The BGP CRDs are inert, not failing anything: do not treat them as broken.
- Worth knowing before finishing it: with L2 announcement only one node (the ARP winner) is the ingress point per VIP, so the
  `maglev` + `dsr` load-balancer settings only help after traffic has landed on one node. BGP with ECMP on the router is what
  would spread entry across nodes.
- The finish-or-remove decision is tracked in #498 (open); read its state before assuming a direction. The BGP resources are on
  `cilium.io/v2` already (the `v2alpha1` ➔ `v2` bump landed with the Cilium 1.20 upgrade, #486).

## A Multus restart can let pods start without their secondary network

`network/kube-multus-ds` writes `/etc/cni/net.d/00-multus.conf`, which sorts ahead of Cilium's `05-cilium.conflist`. Cilium
runs with `cni.exclusive: false` so that both files can sit there (both seen on a node, 2026-12-23).

**The behaviour.** When `multus-daemon` shuts down cleanly it removes `00-multus.conf`. Until the next pod writes it again, the
container runtime should use Cilium's file. A pod created in that window gets its normal interface and **no secondary one**
(macvlan), reports `Running`, and nothing retries: delete it to get the interface. If the file is left behind instead, pod
creation on that node fails and is retried until the daemon is back. The fallback is from the v4.3.2 source and upstream's
`docs/configuration.md`; it has not been observed here.

**Why the grace period is 30s anyway** (a patch in `kubernetes/apps/network/multus/app/kustomization.yaml`). Since v4.3.1 the
daemon waits 10s after SIGTERM before it shuts down, so the vendored 10s grace period left the kubelet free to kill it before
it cleaned up. Which of the two behaviours you got was then down to timing. 30s is what upstream ships, and removing the file
is upstream's default and what builds older than v4.3.1 did. The cost is the silent case above, accepted on 2026-12-23 while
no running pod requested a secondary network.

**Revisit** when macvlan workloads come back, or when a release has `cleanupConfigOnExit` (on upstream master, not in v4.3.2,
checked 2026-12-23). Setting it to `false` in `multus-daemon-config` keeps the file, so creation fails loudly and retries.
After a Multus restart, check a macvlan pod's `k8s.v1.cni.cncf.io/network-status` annotation, not just that it is `Running`.

**The version is pinned** by tag and digest in the same `kustomization.yaml` and is merged by hand. The vendored
`install.yaml` names the floating `snapshot-thick` tag with `IfNotPresent`, and the five nodes were running three different
builds under it (2026-12-23).

## `kind: Database` belongs to two operators

CloudNativePG registers `postgresql.cnpg.io/v1` (`databases.postgresql.cnpg.io`) and mariadb-operator registers
`k8s.mariadb.com/v1alpha1` (`databases.k8s.mariadb.com`). A bare `kubectl get database` or a manifest without a full
`apiVersion` is ambiguous. Always write `apiVersion: postgresql.cnpg.io/v1` for Postgres and query with the full plural
(`kubectl get databases.postgresql.cnpg.io`), never the `database` or `db` short form. The same caution applies to
`DatabaseRole` if mariadb-operator grows an equivalent.

## `node.status.images` is capped at 50

The kubelet caps `node.status.images` at 50 entries (`nodeStatusMaxImages`). On 2026-10-30 four of five nodes reported exactly
50, and one node showed no `pgsty/silo` while `talosctl image list` showed it present. Presence in `status.images` proves the
image is there; **absence proves nothing** when the count is 50. A runbook that verified pre-pull from
`kubectl get nodes -o json` would have reported false negatives and aborted a maintenance window. Verify with the CRI view:
`talosctl --talosconfig talos/clusterconfig/talosconfig -n 192.168.25.2X image list | grep <name>` (`.21`-`.25` are
cmp-01..05). A pre-pulled image can also vanish from a node before the window through image GC, so re-check at T-0.

## High CPU on a 2-CPU node is usually I/O, not a runaway process

`hiro-cmp-03` has 2 CPU, as did `-04` until it was removed on 2026-12-23 (the node table is in `.github/copilot-instructions.md`). On 2026-07-19 `hiro-cmp-04` hit 98% CPU
(9m idle) and tripped `HostHighCpuUsage`, `NodeCPUHighUsage` and `NodeSystemSaturation` with nothing malfunctioning: no rebuilds, no
failing backups, no snapshot-chain bloat, all volumes healthy. About 60% of the CPU was kernel space (`system` 751m plus `softirq`
312m, storage and network I/O servicing) and the Longhorn `instance-manager` added about 590m in user space. The cause was the
Prometheus pod (the heaviest stateful I/O workload: TSDB writes plus scrape ingestion) being scheduled there.

- **Check CPU by mode first:** `sum by (mode) (rate(node_cpu_seconds_total{mode!="idle", instance="<ip>:9100"}[5m]))`. A `system` plus
  `softirq` heavy split with a large `instance-manager` is I/O load. The lever is placement or less I/O (scrape interval,
  retention), not more CPU requests.
- **The fix (#333):** a soft `nodeAffinity` (`preferredDuringSchedulingIgnoredDuringExecution`, weight 100, on `kubernetes.io/hostname`
  in the 3-CPU nodes, since the nodes carry no CPU-tier label) on `prometheusSpec`, plus slowing the apiserver scrape from 30s to
  60s (it was about 43% of 7.2k samples/s). Prometheus landed on cmp-02 (at 17%) and cmp-04 dropped to 71%.
- Heavy stateful I/O apps (Prometheus, and candidates like MinIO or a write-heavy database) belong on the 3- and 4-CPU nodes.
- **Longhorn replica rebalancing is not the lever:** `replica-auto-balance: best-effort` is already set cluster-wide and replica
  counts are roughly even; the hotspot follows *which* volumes and co-located pods are I/O-intense.

## Restarting many workloads at once can take `cmp-05`'s API server down

One merge that changed almost every pod template (2026-12-24, priority classes) left `kube-apiserver` on `hiro-cmp-05` unready
for about six minutes and restarted it once (exit 137); etcd WAL fsync p99 on that node reached 1 s. The other three API servers
stayed ready. The likely cause is its system disk, a spinning disk until 2026-12-26, under the pull and restart writes
([runbook-node-disk-slow](runbook-node-disk-slow.md)). Not re-tested on the SSD.
Split a change that restarts dozens of workloads into several merges.

## The API servers hold unequal memory, and their watch count tracks it

`kube-apiserver` memory follows how many long-lived WATCH requests it holds, and the in-cluster clients that open them are not
spread evenly. On 2026-12-24 (about 19:58 UTC) `hiro-cmp-01`, `-02` and `-03` held 410, 632 and 421 WATCHes and 2056, 2410 and 2233 MiB
resident; `hiro-cmp-05`'s had restarted three minutes earlier, so it has no figure. In November a side session found `hiro-cmp-02`
holding about 835 against 69 on `-01` (not re-checked). Read both per instance before a restart, a drain or a demotion
([runbook-talos-demote-control-plane](runbook-talos-demote-control-plane.md)), because the one with the most WATCHes nears its
memory first:

```promql
sum by (instance) (apiserver_longrunning_requests{verb="WATCH"})
process_resident_memory_bytes{job="apiserver"} / 1024 / 1024
```

Untested: restarting the biggest in-cluster watchers one at a time (the Flux controllers, kube-state-metrics, Longhorn manager, Alloy;
not Cilium) should move the load, and `--goaway-chance` on the API servers is the configuration route. Neither has been tried.
The memory request and `GOGC` are in [revisit-register](revisit-register.md) #42.

## A node can come back with less RAM than the others

`hiro-cmp-05` joined as the fifth control-plane node (about 2026-07-23) with roughly 5.6 GiB against 11.8 GiB on cmp-01..04, while
running etcd, the apiserver **and** Longhorn. On 2026-07-27 the kernel OOM-killer took `kube-apiserver`; the apiserver then
crashlooped because local etcd (`127.0.0.1:2379`) timed out, and the kubelet and static pods restarted (not a reboot). Three failures
tangled on one node:

- **Memory:** `SystemOOM`, then the apiserver crashloop (`PostStartHook start-service-ip-repair-controllers failed`).
- **Storage:** the iSCSI session to a Longhorn scratch volume hit `session recovery timed out after 120 secs`, then
  `rejecting I/O to offline device` and an ext4 journal abort. That is a symptom of starvation, **not** a failing disk: no SMART or
  medium-error lines and Longhorn's disk stayed ready. The volume was reproducible, so nothing was lost.
- **etcd:** health-check flaps (`context deadline exceeded`) every few hours since the node was added, with no alarms and no
  corruption: a slow member.

Lessons that outlive the incident (closed 2026-08-23, host RAM raised to 16 GiB, allocatable back to about 10.7 GiB like the rest):

- **VM RAM is a Proxmox setting that `talos/topf.yaml` cannot express**, so a rebuilt node comes back with whatever the VM has.
  After building or rebuilding a node compare `kubectl get nodes -o custom-columns=NAME:.metadata.name,MEM:.status.allocatable.memory,CPU:.status.allocatable.cpu`;
  memory should match to a few MiB.
- **Reported memory can drift down** (5.8, 4.1, 3.5, then 4.5 GiB over three weeks). The cause is **unproven**: balloon-driver reclaim
  was suspected, but on 2026-11-24 cmp-01..04 have `balloon: 0` and cmp-05 has no balloon target below its `memory` (12000 MiB), so the
  host has no mandate to reclaim from it and ballooning as configured cannot explain a drift today. The August drift coincided with
  the host being short of RAM (since raised to 16 GiB). Optional hygiene: `balloon: 0` on cmp-05 for parity (needs a VM restart).
  Kubernetes schedules against whatever the kubelet reported at its last start. Verify in Proxmox before acting.
- **Cordoning has a storage cost.** While cmp-05 was cordoned no `instance-manager` pod ran there, so no Longhorn replica could
  start on it even though it had the most free disk, and a two-replica, no-backup volume ran on a single replica for days.
- `longhorn-manager` exiting 137 with no liveness probe configured means the kernel killed it, not Kubernetes.
- Keep heavy stateful I/O off a starved control-plane node: a flapping etcd member is the real danger.

## Two nodes cordoned for 11 days: cmp-01 starved, pods restarted, requests alerts fired (2026-11-14)

`hiro-cmp-03` and `-04` sat `SchedulingDisabled` from 2026-11-03 03:04 UTC (the two taints were added 3 s apart, so a script or one
command; nothing in Git or the docs says why) until 2026-11-14 23:09 UTC. Three nodes carried a five-node cluster: memory *requests*
97-99% on cmp-01/02/05 (`NodeMemoryRequestsCritical`) against 44% and 28% on the cordoned pair. No alert named the cordon; only its
symptoms fired. Run `kubectl get nodes` before reading any node alert.

What the starved node (cmp-01) showed, all measured on 2026-11-14:

- Real memory 93-95%, page cache squeezed to about 1 GiB, `node_vmstat_pgmajfault` at 2,000-3,500/s from about 17:00 UTC (near 0
  before), system CPU 38%, `NodeMemoryMajorPagesFaults` firing.
- Talos's OOM controller SIGKILLed whole pod cgroups under `kubepods/besteffort/` five times between 11-10 and 11-14
  (`talosctl dmesg | grep -E "OOMController|Sending SIGKILL"`). The victims were `longhorn-manager` and `longhorn-csi-plugin`, which
  set no resources and so are BestEffort. This is Talos's userspace OOM controller, not a container limit, so `kubectl describe`
  shows only exit 137.
- Restarts concentrated on that one node (`engine-image` 216, `longhorn-csi-plugin` 123, `operator-webhook` 60,
  `kustomize-controller` 51, `helm-controller` 47, `keda-operator` 46): lease losses (exit 0 or 1) and liveness-probe kills (137).
  The Flux, KEDA and Longhorn controllers on it all exited within six minutes of each other (21:56-22:02 UTC). etcd read-only
  ranges on that member took 2-10 s. Prometheus was killed by its own liveness probe and Grafana's probes failed, both on cmp-01,
  so the stack that would have shown this went dark while it was happening.
- Moving six light pods off cmp-01 (n8n, Grafana, obsidian, changedetection, two MCP servers) took it from 95% to 72-76% memory
  and from 100% to 19-26% CPU within ten minutes. Major faults stayed near 2,100/s; the suspect is etcd's 566 MB mmapped database
  competing for page cache (not confirmed).

Lessons:

- **The scheduler books requests, not usage.** Prometheus requested 512Mi and averaged 1.5Gi (14d peak 2.7Gi), so cmp-01 looked
  to have room. Size requests near the 14d average, not the floor.
- **A pod with no resources anywhere is BestEffort and is the first thing the OOM controller kills.** One container with a request
  makes the pod Burstable. `longhornManager.resources` exists in chart 1.13.0; the CSI plugin and engine-image DaemonSets have no
  chart key for it.
- **Raising a DaemonSet's request needs headroom on every node.** The kubelet rejects the replacement pod (`OutOfmemory`) if the
  new request pushes a node past allocatable. cmp-05 sat at 98%, so a manager request bump there would have failed until requests
  were moved off it.
- **etcd leader history is gone within minutes.** Talos keeps only a few thousand lines of etcd log. The 24h `changes()` of
  `etcd_server_leader_changes_seen_total` showed one change seen by cmp-01 alone; the rest could not be reconstructed because
  Prometheus was down. Raft term was 117 with every member in sync.
- What set the 17:00 UTC ramp off is **not established**. It was a Saturday Renovate day (kube-prometheus-stack 93.3.0 rolled the
  monitoring pods around 22:18 UTC), which is a guess.

## After a full restart, a 2-CPU node can fill up before Longhorn starts on it (2026-12-19)

The whole cluster was started from cold at 21:41 UTC with `hiro-cmp-05` left off. Pods landed on `hiro-cmp-04` first and reserved 1860m of its 1950m
CPU. Longhorn's instance-manager asks for 98m there, so it was rejected with `OutOfcpu`. Without it no volume can attach on that node, and
six pods with volumes sat in `ContainerCreating` while the node itself read `Ready`.

- **Spot it:** `kubectl -n storage get instancemanagers.longhorn.io` shows `error` for the node, and its events say `OutOfcpu`.
- **What cleared it:** cordon the node, delete only the stuck pods so they start elsewhere, then **uncordon at once**. The instance-manager did not
  return while the node was cordoned; it was running within a minute after.
- **Starting the missing node does not fix it.** Pods never move back by themselves.
- **Avoid it:** start every node, or scale down spare apps before a planned shutdown. `NodeCpuRequestsCritical` is the warning sign.

## A rare `503` with flag `UC`: the app closed an idle connection first

**Symptom:** a request through a gateway fails now and then with a `503` within milliseconds, although the app is healthy and logs
nothing. The Envoy access log says `upstream_reset_before_response_started{connection_termination}`, flag `UC`.

**Cause:** the app closes idle connections sooner than Envoy, which keeps them for an hour by default, and a request landed on one
that was just closing. Node.js apps close after about 6s (a 5s default plus a 1s buffer), so a client that calls every 6s or so is the
likeliest to hit it. n8n's form page did (2026-12-30).

**Fix:** a `BackendTrafficPolicy` on that app's route with `connectionIdleTimeout` below the app's own limit and
`mergeType: StrategicMerge`, which keeps the Gateway's settings. Copy `kubernetes/apps/default/n8n/app/backendtrafficpolicy.yaml`.
Do not reach for a retry policy where a repeated request does harm (webhooks).

It was not worth a gateway-wide setting: the logs of all six Envoy pods held two such `503`s in six days, both n8n (2026-12-30).

**Reading the log:** each Envoy pod logs its own requests as JSON, so ask all of them. Filter on the `503` too: a WebSocket that closes
normally (`/rest/push`, `/api/websocket`) also carries `UC`.

```bash
for p in $(kubectl -n network get pods -o name | grep -E 'envoy-(ex|in)ternal'); do
  kubectl -n network logs "$p" -c envoy --since=24h | grep '"response_code":503' | grep '"response_flags":"UC"'
done
```

## Two nodes hide AVX from their pods

Software built for AVX or AVX2 dies on `hiro-cmp-05` and `hiro-cmp-06` with "illegal instruction" (exit code 132), and CPU inference that does start is
far slower. Their VM CPU type hides both features. What each node offers, how to pin an app, and why CPU type `host` helps only `hiro-cmp-05`:
[node-placement](node-placement.md).

**Example, 2026-12-29:** n8n moved from -02 to -06, and the next Edit Image step killed the whole n8n process. n8n reported "possible out-of-memory
issue", but memory was at 550 of 1472 MiB; the exit code gave it away. Drawing with n8n's bundled `@napi-rs/canvas` in a separate process crashed the
same way. Whether it needs AVX2 or only AVX was not settled. Pinned to -01 to -03, n8n runs on -02 and a real Edit Image run finished (2026-12-30).

**The alert is `ContainerIllegalInstruction`** (critical, live since 2026-12-30): one exit 132 is enough, it names the pod and node, and it clears 30
minutes after the last crash. It cannot see a pod with `restartPolicy: Never`, which includes several CronJobs: there only `KubeJobFailed` fires,
without the cause, so read the failed pod's exit code. If the node it names does show AVX, suspect a bug in the program.

**Check n8n without risking a real run**, for example after an n8n upgrade or a node change. This draws in a separate process, so a crash there does
not take n8n down. A good node prints `png bytes` and `exit 0`; `exit 132` is this problem:

```bash
kubectl -n default exec deploy/n8n -c app -- sh -c '
  D=$(find /usr/local/lib/node_modules/n8n -type d -path "*@napi-rs/canvas" | head -1)
  node -e "const c=require(process.argv[1]).createCanvas(800,400);const x=c.getContext(\"2d\");x.font=\"60px sans-serif\";x.fillText(\"TEST\",50,200);console.log(\"png bytes\",c.toBuffer(\"image/png\").length)" "$D"
  echo "exit $?"'
```

## Pods on one node cannot reach ClusterIPs: restart that node's cilium-agent

2026-08-25: pods on `hiro-cmp-05` could not reach `10.43.0.1:443` (the apiserver ClusterIP) or other nodes' IPs, while the node was
`Ready`, Cilium reported up, image pulls and external egress worked, and the apiserver answered a laptop in 0.17 s. The tell was the
cilium-agent log on that node alone (8 errors in 10 minutes against 0 elsewhere): `error retrieving resource lock
kube-system/cilium-l2announce-*` and `leaseClient.List: the server was unable to return a response in the time allotted`.

- **Separate the pod network from the node network first.** A `hostNetwork: true` pod on the node reached `192.168.25.21:6443` in
  9 ms; a normal pod pinned there with `nodeName` timed out on `https://10.43.0.1:443/healthz`. A healthy node returns `http=401`
  in milliseconds. That isolated the fault to Cilium's datapath on that node.
- **Fix:** delete the cilium-agent pod on that node (`kubectl -n kube-system delete pod <cilium pod>`; the DaemonSet recreates it).
  East-west traffic was back to baseline about 2.5 minutes after init, and the two errors in the first 3 minutes were the agent's
  own healthz not yet up. Established connections were never affected (the primary Postgres on the node kept running, 0 restarts).
- **Knock-on effects to expect:** CNPG recovery Jobs pinned to the node by single-replica PVC locality failed with
  `failed to get server groups: Get "https://10.43.0.1:443/api": dial tcp ... i/o timeout`, and CNPG does not retry that path;
  Grafana pods on the node went into BackOff. An agent that cannot hold L2 announcement leases on a node is a latent LoadBalancer risk.
- The root cause was never found: the restart cleared a stale or wedged datapath. A recurrence, on any node, is the next
  diagnostic signal. When a workload on one node fails with in-cluster connectivity errors, run this check before debugging the workload.

## A Cilium upgrade times out with one agent stuck in `Init`

2026-12-13: the upgrade that added memory limits (#1252) failed after 5 minutes with `timeout waiting for:
[DaemonSet/kube-system/cilium status: 'InProgress']`. Four agents rolled normally. The one on `hiro-cmp-05` stayed in its first init
container, `config`, for 4m43s. That container runs `cilium-dbg`, a 99 MB binary, and had a 64Mi limit. Cached file pages count toward
the limit, so the binary did not fit. The likely mechanism is that the kernel kept evicting and re-reading it from the node's slow
system disk. The limit is now 256Mi (#1255).

- **There is no OOM kill and no log line.** Compare `container_memory_usage_bytes` with the limit (it sat at 67 MB throughout) and look
  at `container_fs_reads_bytes_total` (16.9 GB). Do not use the working set: it moved between 14 and 58 MB.
- **It hurts the node as well.** etcd p99 WAL fsync on cmp-05 went from about 30 ms to about 1 s, its kube-apiserver failed liveness,
  and its control-plane static pods restarted.
- **A retry that passes proves nothing.** Flux's second attempt used the same 64Mi and succeeded in about 1 minute, probably because
  the rollback pod in between, which had no limit, had just cached the binary.
- **A longer `timeout` is not the fix.** A normal roll takes about 1 minute with cached images. `timeout: 10m` (#1254) is there for image
  pulls, and it also means a stuck agent waits 10 minutes for the rollback.
- **Decision: automatic rollback stays on for Cilium**, unlike Longhorn (`kubernetes/flux/cluster/ks.yaml`,
  `strategy: RetryOnFailure`; see [gotchas-flux-helm](gotchas-flux-helm.md#guarding-one-helmrelease-against-rollback)). Longhorn's is off
  because an upgrade migrates state that the older version refuses. Here the rollback is what recovered the node, and if a bad CNI
  release breaks pod networking, Flux may not be able to fetch a fix from Git. Read Cilium's downgrade notes before a minor bump.

## CoreDNS `autopath` breaks Cilium `toFQDNs` (removed in #853)

The agent-pipeline pods' first live run (2026-10-17, #837) could not reach `api.github.com` although their
CiliumNetworkPolicy had `toFQDNs: matchName: api.github.com`. The Corefile carried `autopath @kubernetes` from the initial
commit. For a query on the asking pod's first search domain, autopath walks the search path inside CoreDNS and answers
`api.github.com.<ns>.svc.cluster.local CNAME api.github.com` plus the A records. The resolver (glibc and musl alike) stops
there, and Cilium's DNS proxy caches the IPs under the name the pod asked for, the suffixed one. `matchName: api.github.com`
selected nothing and the connection was dropped. #851 worked around it with `ndots:1` on the agent pods; #853 removed autopath.

- **Expected behaviour now:** `<outside-name>.<ns>.svc.cluster.local` is NXDOMAIN and the resolver goes on to the bare name.
  Check from any pod: `dig api.github.com.default.svc.cluster.local` returns `status: NXDOMAIN`, not a CNAME.
- **Verified end to end on 2026-11-15:** throwaway glibc and musl pods in `default` with the default `ndots:5` and a temporary
  CNP allowing only `api.github.com`. `curl https://api.github.com` returned 200 and `https://github.com` timed out. The node's
  `cilium-dbg fqdn cache list` held only bare names (`api.github.com.`, `github.com.`), with no `*.svc.cluster.local` entries.
- **Do not add autopath back** (for example when copying a Corefile from another cluster), or every `toFQDNs` policy silently
  stops matching for pods on the default `ndots`. A `matchPattern` such as `*.github.com` would not catch the suffixed name
  either.
- **Cost of removing it was nil.** The impact review on #853 predicted about 4x the client query rate. The rate measured
  afterwards stayed at about 6.8 req/s (6h rate, 2026-11-15; NXDOMAIN went from about 0.02/s to 2.7/s), CoreDNS used about
  3 mCPU in total, and p99 was 0.84 ms.
- `ndots:1` on the agent pods (#851) stays: it saves queries, but it is no longer needed for correctness.
- `pods verified` in the kubernetes plugin was there for autopath and still keeps CoreDNS watching every pod. Switching it to
  `disabled` is possible once nothing is shown to use `*.pod.cluster.local` names; nobody has checked yet.

## Network policy matches pods and identities, not Services or node IPs

- **ClusterIPs are translated before policy is checked** (`bpf-lb-sock=false`), so a rule names the backend pods and their
  container port. Seen on 2026-12-06: `mcp-n8n` reached `n8n` through its ClusterIP under a policy that names only pods.
- **`ipBlock` and `toCIDR` do not select cluster node IPs**, which Cilium treats as the `host` and `remote-node` identities
  (`policy-cidr-match-mode` is unset, checked 2026-12-24). The API server is the control-plane nodes on 6443, so allowing it
  takes `toEntities: [kube-apiserver]`. Tested 2026-12-24 with the `mcp-kubernetes` policy: all four control-plane nodes answered on
  6443, the pod's own node included, and so did the ClusterIP. That `ipBlock` misses node IPs is Cilium's documented behaviour; it
  has not been tried here.

## Cilium drops blocked egress, so the client hangs

A pod under an egress allowlist (`NetworkPolicy` or `CiliumNetworkPolicy`) gets no reset or ICMP error for a host the policy does not allow: Cilium
drops the packets, so the client waits for its TCP timeout and retries. Tools that reach hosts besides the obvious one then look
stuck, not failed. Seen with the agent-pipeline pods ([agent-pipeline](agent-pipeline.md)), whose policy allowed NuGet's HTTPS feed:

- **NuGet package-signature revocation checks.** Installing signed packages fetches OCSP/CRL data from the certificate
  authorities over plain HTTP. With the policy, a restore installed 92 packages in 5 minutes; without it, 339 in 22 seconds,
  while all 539 HTTPS requests to `api.nuget.org` were fast either way. `NUGET_CERT_REVOCATION_MODE=offline` skips only the
  online revocation lookup; signatures are still verified.
- **Build-time downloads.** eShopOnWeb's Web project runs LibMan during `dotnet build`, fetching front-end libraries from cdnjs.
  `LibraryRestore=false` (an MSBuild property, read from the environment) skips it.

To find the host, run the same command in two throwaway pods on one node, one with the policy's labels and one without, and
compare (recipe in [agent-pipeline](agent-pipeline.md)). Then either allow the host or turn the fetch off. Cilium's
`policy-deny-response` agent option can make denied egress fail fast with ICMP instead; it is not set here and nobody has
weighed it.

Hubble is off, so both looking before and looking after happen inside the `cilium-agent` pod on the workload's node
(`kubectl -n kube-system exec <agent-pod> -c cilium-agent -- ...`):

- **What a pod connects to now**, to write a policy or check one before it applies:
  `cilium-dbg bpf ct list global | grep "OUT <pod-ip>:"`. Entries expire, so use the app while looking; a short UDP exchange
  such as a startup DNS lookup may already be gone. Worked on `mcp-proxmox`, 2026-12-24.
- **What is being dropped:** `cilium-dbg monitor --type drop`.

## `RuntimeDefault` seccomp blocks user namespaces in pods

Rootless sandboxes that create a user namespace (bubblewrap, which Claude Code's Bash sandbox uses, `unshare --user`) fail
in a pod with the `RuntimeDefault` seccomp profile: `unshare: Operation not permitted`, and bwrap's "No permissions to create
a new namespace". **The nodes are not the cause:** `/proc/sys/user/max_user_namespaces` is 11255, and the same commands
succeed in the same image with `seccompProfile: Unconfined` (probe, 2026-11-15, `runAsUser: 1000`, all capabilities dropped).
The runtime's default profile forbids creating a user namespace without privilege on purpose, since user namespaces are a
common route to kernel exploits. Enabling one for a workload means a custom `Localhost` seccomp profile, a deliberate
security decision ([revisit-register](revisit-register.md) #23).

## Unexplained: all five nodes dropped within 25 seconds (2026-10-17)

At about 02:29Z every node dropped within roughly 25 s and returned at 03:00:44Z (cmp-01) and 03:13:51-03:14:05Z (the rest). They sit
on five different Proxmox hosts; vm02-04 never rebooted, vm01's syslog was clean, `oom_kill` was 0 and the cmp VMs (104-108) were not
in a vzdump. The cause was never found. The fallout that lasted was a stuck Longhorn replica
([gotchas-storage](gotchas-storage.md#a-replica-stuck-rebuilding-after-an-outage-blocks-snapshot-purge-and-so-trim)).

## etcd was defragged by hand on 2026-11-14 (it had never been before)

Nothing defragments etcd on its own. On 2026-10-18 the database was 539 MiB on disk with 84 MiB in use; on 2026-11-14 it was
566 MB on every member with 91 MB in use (16%). The stock `etcdDatabaseHighFragmentationRatio` alert is gated on the in-use
size, so it stayed quiet below 100 MiB and will fire once real data passes that. All five members were defragged on 2026-11-14
between 23:09Z and 23:21Z; the sizes are dated observations, so re-read `talosctl etcd status` before acting on them.

| Order | Node (IP) | Started (Z) | DB SIZE before | DB SIZE after | Role |
|---|---|---|---|---|---|
| 1 | cmp-02 (`192.168.25.22`) | 23:09:41 | 566 MB | 94 MB | follower |
| 2 | cmp-04 (`192.168.25.24`) | 23:11:57 | 566 MB | 100 MB | follower; took up to 48 s (2-CPU node) |
| 3 | cmp-05 (`192.168.25.25`) | 23:14:59 | 566 MB | 105 MB | follower |
| 4 | cmp-03 (`192.168.25.23`) | 23:17:27 | 567 MB | 90 MB | leader |
| 5 | cmp-01 (`192.168.25.21`) | 23:20:56 | 566 MB | 85 MB | follower, held back until it stopped thrashing |

Right after each defrag the member's DB SIZE equalled its IN USE. Raft term stayed 117 and the leader stayed cmp-03 throughout,
`etcd alarm list` was empty and `kubectl get --raw /readyz` returned `ok` after every step, with at least 2 minutes between
members. Each run was `talosctl -e <another healthy node> -n <ip> etcd defrag`; the leader was re-read from `etcd status`
immediately before it was touched.

- **A defrag is per member.** `-n` takes one node's address and it blocks that member only (1 to 3 s on most, up to 48 s on the
  2-CPU cmp-04). Do one at a time, followers first, the leader last, and read the leader from `etcd status` rather than assuming.
  A changed leader or Raft term between steps means stop and look.
- **A memory-starved node goes last, and only once it settles.** bbolt memory-maps the whole database file, so a 566 MB file that
  holds 91 MB of live data competes for page cache with the workloads on the node. cmp-01 was at 95% memory with thousands of
  major page faults per second and etcd reads taking 2-10 s that day, so it was left until `kubectl top nodes` showed it below
  85% (77%), `rate(node_vmstat_pgmajfault[5m])` was down to about 6/s and its Prometheus pod had gone 10 minutes without a
  restart. `kubectl top` returned `<unknown>` for cmp-01 at 23:09Z, so a missing reading is itself a "not yet".
- **The effect on page-cache pressure is not shown.** cmp-01 read 77% before and 79% after a minute later, and the saving, if
  any, shows up in major faults and etcd read latency over hours. Check those before claiming the defrag fixed the starvation.
- **The file grew back to roughly 105-110 MB within minutes**, against 85-91 MB in use: at 23:21Z cmp-02, cmp-04 and cmp-05 read
  108-109 MB against 86-87 MB in use. This is most likely the compaction sawtooth (freed pages stay in the file), not
  re-fragmentation; it was not investigated further. Judge a future defrag by the DB SIZE to IN USE gap staying wide (the 566 vs 91 MB pattern), not by
  the file being larger than in use.

## `kubectl run -i --rm` can return nothing for a short-lived pod

Running an `mc` export as `kubectl run <pod> --rm -i --restart=Never ...` (2026-10-30) wrote only `pod "<pod>" deleted` to the
output file: the pod finished before `-i` attached and `--rm` removed it, so the output was lost. For anything that must be
captured, apply a Pod manifest with `restartPolicy: Never`, wait for `Succeeded`/`Failed`, then `kubectl logs <pod> > out` and
delete it. The `minio` Silo runbook's `mcpod.sh` (P7 in [event-2026-10-31-silo-swap-shared](event-2026-10-31-silo-swap-shared.md)) is a
worked example, with the root credentials read through `secretKeyRef` and never printed.
