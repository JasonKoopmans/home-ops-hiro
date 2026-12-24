# CPU priority tiers, request right-sizing and contention alerting

> **Status:** in progress (see *Progress*). Reviewed for unattended execution, with the owner's answers folded in (2026-12-23). Live figures are
> from 2026-12-23.

## Goal

CPU use is far below CPU requests, so the request warning is noise. Accept that, warn on real contention instead, and make sure that when a
node runs short (mostly of memory) the things that matter are the last to suffer.

### Done means

1. `NodeCpuRequestsHigh` is not loaded in Prometheus, and no doc or comment still tells a reader to expect it.
2. `NodeCpuContention` is loaded, was tested with `promtool` (result in its PR), and is inactive.
3. Every running pod names a class, the one the tables below give it. None is `homelab-unclassified`, except the Knative Serving pods the
   operator creates, which cannot take one (PR 11).
4. Every request and limit in the PR tables is applied, and two weeks later none of those containers has been OOM-killed.
5. A bootstrap from Git still works: nothing installed before Flux names a class that Flux creates.
6. `docs/priority-classes.md` exists, adding an app asks for a class, and `PodWithoutPriorityClass` is loaded and inactive.
7. `ollama` is at 0 replicas. KEDA is a separate track with its own done list.

## Decisions

| # | Decision | State |
|---|---|---|
| D1 | The implementor opens PRs; the owner merges all of them | decided |
| D2 | Memory: request is 45-day P90 plus 10%, limit is 1.5 to 2.0 times the 45-day peak | decided |
| D3 | Postgres: accept the in-place restart, about 13 seconds without writes; keep `primaryUpdateMethod: restart` | recommended |
| D4 | Every workload names a class. `homelab-standard` is the chosen default; `homelab-unclassified` is given automatically, and alerts | decided |
| D5 | KEDA: `HTTPScaledObject` like `audacity`, no Service aliases, internet traffic may wake `rsvp-reader` | assumed |
| D6 | The Longhorn engine upgrade is its own task | decided |
| D7 | `hiro-cmp-04` is retired (its own session) before PR 4 and PR 7 | done 2026-12-23 (#1351) |

**D3, when it happens:** any change to the Postgres pods (image, resources, a parameter that needs a restart, an operator update such as
Renovate's) restarts the replicas, then the primary in place. It took 3 minutes until `smartShutdownTimeout: 0` (#1312); the first roll
after that, on 12-22, took 13 seconds. A switchover would shorten it little and cannot be combined with an image and config change.

## For the implementor

### Kickoff

A document cannot grant permissions, so the owner starts the session with them, for example:

> Execute docs/plan-cpu-priority.md. Create branches, push and open PRs; I merge all of them. You may run `flux reconcile` and server-side
> dry-runs. Stop and ask when the plan says so.

### May and may not

- **May:** read-only `kubectl` and `flux`, `flux reconcile` (with `--reset` for a failed release), Grafana MCP (GET), Thanos queries, n8n
  read calls, local renders in Docker, `kubectl apply --dry-run=server`.
- **May not:** `apply`, `delete`, `edit`, `patch`, `scale` or `rollout restart` anything for real; change n8n workflows or other app state;
  touch `talos/` or Longhorn settings; push to `main`; merge any PR.

### Tools

Operators use the devcontainer. These notes are for an agent on the owner's Mac (tried 2026-12-23):

- Set `KUBECONFIG` to the main checkout's file by absolute path (`CLAUDE.md`, *Cluster access*). Without it, stop.
- **Do not rely on `task`.** Its preconditions test the kubeconfig path unquoted and in the current checkout, so `task reconcile` and
  `task cluster:health` fail in a worktree or under a path with a space. `task pg:status` works.
- **The health scripts need bash 4** and macOS has 3.2, so `cluster-healthcheck.sh` and `envoy-healthcheck.sh` fail. Use the commands below.
- `kustomize` and `shellcheck` are not installed: use `kubectl kustomize` and Docker (`CLAUDE.md`). `helm`, `flux` and `gh` are.
- The Kubernetes MCP cannot list PriorityClasses; use `kubectl`.

### Before every PR

1. `git fetch`, branch from `origin/main`, and check `gh pr list --state open` for overlap.
2. Health. Each should print nothing:

   ```bash
   kubectl get nodes
   kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
   flux get kustomizations -A --status-selector ready=false
   flux get helmreleases -A --status-selector ready=false
   kubectl get volumes.longhorn.io -n storage -o json |
     jq -r '.items[] | select(.status.robustness=="degraded" or .status.robustness=="faulted") | .metadata.name'
   ```

3. Note what is firing (`ALERTS{alertstate="firing"}`), to compare afterwards.
4. Re-run the sizing queries (appendix) for the containers in this PR.

### Ready for the owner

1. `Flux Local Success` passes (`main` requires it), and the Flux Local diff shows only what the PR is for.
2. Changed charts are rendered and the class is on the pod template (*Where each class is set*).
3. Every class name is real. CI cannot catch a typo, and the pod is then rejected. This prints nothing today:

   ```bash
   grep -rhoE 'priorityClassName: *[^ ]+|value: *homelab-[a-z-]+' kubernetes | sort | uniq -c
   ```

4. Give the owner the PR link, what it restarts and how to undo it. Ask for a merge on any day but Saturday (Renovate's wave), then end
   the turn. PRs that depend on nothing unmerged may be open together.

### After every merge

- `flux -n flux-system reconcile kustomization flux-system --with-source`, then every Kustomization and HelmRelease Ready.
- Classes match the tables, and nothing new is Pending after 10 minutes:

  ```bash
  kubectl get pods -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,CLASS:.spec.priorityClassName,PHASE:.status.phase
  ```

- After 30 minutes, no alert fires that did not fire before, and no container has a new `OOMKilled` last state.
- Record the PR in *Progress* (in the next PR).

### Stop and ask

- A gate fails and the cause is not clearly in your own change.
- A preflight check prints something.
- A new pod is Pending for 10 minutes, a HelmRelease rolls back, a volume degrades or a container is OOM-killed.
- Fresh data moves a request or limit more than half away from the table (smaller drift: use the new figure and say so in the PR), or a chart
  no longer has the key given here.
- Something would need a change to the live cluster that Git cannot express.

### Rollback

Open a revert PR for the owner. **Remove references before removing a class:** a pod naming a missing class is rejected, so a `Recreate` app
would stay down. A PriorityClass's `value` and `preemptionPolicy` cannot be changed in place; changing one needs
`kustomize.toolkit.fluxcd.io/force: enabled` on the object.

### Progress

| PR | Scope | State |
|---|---|---|
| 1 | Remove the request warning | merged, #1359 (2026-12-23) |
| 2 | Contention alert | merged, #1359 (2026-12-23) |
| 3 | Classes, bootstrap, docs | merged, #1360 (2026-12-23) |
| 4 | System-tier gaps | merged, #1361 (2026-12-23) |
| 5 | `homelab-low`, park Ollama | merged, #1366 (2026-12-23) |
| 6 | `homelab-apps` | merged, #1369 (2026-12-23) |
| 7 | Monitoring | merged, #1371 (2026-12-24); Prometheus request still to set from 14 days of data, from 2027-01-06 |
| 8 | Network, certificates, Flux | merged, #1372 (2026-12-24) |
| 9 | Data | merged, #1373 (2026-12-24) |
| 10 | `agent-eshop` requests | merged, #1374 (2026-12-24) |
| 11 | Everything else, and the unclassified alert | merged, #1375 (2026-12-24) |

Order: 1 and 2 first or any time (they edit one file, so one PR is fine); 3 before 4 to 9 and 11; **5 before 6 to 9**, because parking
Ollama frees memory; 11 last.

## Facts (checked 2026-12-23)

| Fact | Value |
|---|---|
| CPU requested, all nodes | about 9.4 cores, against about 2.3 cores of summed 7-day p95 use |
| Fits with the largest node lost? | Yes. Running pods request 32.4 GiB and 9.2 cores now, about 25.2 and 7.7 after this plan; at least 41 GiB and 10.8 cores remain |
| Highest memory requests per node | 71% on `cmp-01`, 70% on `cmp-05` (Prometheus moved to `cmp-06` with #1353); about 63% and 61% after this plan |
| `kube-apiserver` (static pod) | requests 512Mi; daily peaks 1.1 to 2.3 GiB over four weeks (3.2 in mid-November), so up to 1.8 GiB per control-plane node is invisible to the scheduler |
| OOM-killed in the last 45 days | `n8n` (at 2Gi), `thanos-query` (at 1Gi), `mcp-freshrss`, the LifeOS image renderer, `changedetection` |
| CPU wait (PSI), 7-day p95 per Talos node | 8% to 23%, highest on the 2-CPU nodes |
| `NodeCpuRequestsHigh` on `hiro-cmp-03` | firing about 8 of the last 14 days |
| `hiro-cmp-04` | removed from the cluster 2026-12-23 (#1351). Figures here exclude it |

Node clock ceilings (turbo, not sustained): `cmp-01`, `-02` 3.3 GHz; `-03` 3.0; `-05` 3.7; `-06` 3.6.

## How the two knobs work

- **CPU request** is the guaranteed share when a node is busy. The scheduler never lets requests on a node pass 100%. Use above the request
  is already allowed wherever there is no CPU limit.
- **PriorityClass** decides who is scheduled first, who can evict whom to get scheduled, and weighs in eviction under node pressure. It does
  not change CPU share.
- **etcd is not a Pod.** Talos runs it as a system service, so no class applies and no request accounts for it. `kube-apiserver`,
  `kube-controller-manager` and `kube-scheduler` are static pods already in `system-cluster-critical`.

## Tiers

### All classes

| Class | Value | Comes from |
|---|---|---|
| `system-node-critical` | 2000001000 | built into Kubernetes |
| `system-cluster-critical` | 2000000000 | built into Kubernetes |
| `longhorn-critical` | 1000000000 | Longhorn chart, `priority-class` setting |
| `homelab-critical` | 1000000 | new: what applications stand on |
| `homelab-apps` | 100000 | new: applications that matter |
| `homelab-standard` | 0 | new: ordinary, and someone decided so |
| `homelab-unclassified` | 0 | new, `globalDefault: true`: nobody decided |
| `homelab-low` | -100 | new, `preemptionPolicy: Never`: safe to kill at any moment |

The first three are all that existed, and nothing documented them. `longhorn-critical` uses the highest value a user-defined class may have,
so nothing of ours outranks storage.

**The two zero classes behave exactly like having no class today.** A pod that names no class gets the global default's name written into it
at admission (checked in the Kubernetes v1.37.2 source), so `kubectl get pods` shows what nobody decided. Only new pods are affected.

**Already protected, no change:** apiserver, controller-manager, scheduler, `cilium`, `cilium-envoy`, `cilium-operator`, `spegel`,
`metrics-server`, Flux `helm-controller`, `kustomize-controller`, `source-controller`, and every Longhorn component.

**System-tier gaps:** `kube-system/coredns` gets `system-cluster-critical`; `network/kube-multus-ds` gets `system-node-critical`. What
bootstrap installs before Flux exists (`cert-manager`, `cainjector`, `webhook`, `flux-operator`) and `notification-controller` get
`system-cluster-critical` (PR 3, step 2). That ranks them above storage; they are small, and the other three Flux controllers already are.

### `homelab-critical`

| Area | Workloads |
|---|---|
| Database | `postgres`, `cloudnative-pg`, `barman-cloud`; MariaDB when it is brought back (its operator is at 0) |
| Object storage | `minio`, `recording-annotator-minio` |
| Ingress and DNS | `envoy-gateway`, `envoy-internal`, `envoy-external`, `cloudflare-tunnel`, `cloudflare-dns`, `k8s-gateway` |
| Monitoring | everything in `monitoring` |

### `homelab-apps`

`recording-annotator-app`, `n8n`, `obsidian`, `lifeos/grafana`.

### `homelab-standard`

Everything not listed elsewhere. **Backups and database jobs must never be `homelab-low`,** so all app CronJobs are here. Also: `freshrss`,
KEDA, Knative, `reloader`, `homepage`, `scanner-files`, `cloudbeaver`, `lifeos/grafana-image-renderer`, and the editors `audacity`,
`kdenlive`, `freecad` (an eviction loses unsaved work).

### `homelab-low`

`ollama` (parked), `minecraft` (accepted), `mcp-n8n`, `mcp-postgres`, `mcp-playwright`, `mcp-grafana-lifeos`, `echo`, `test`, `metube`,
`qbittorrent`, `prowlarr`.

A `homelab-low` pod never evicts another, is the first to be evicted by a higher tier, and **can stay Pending** when a node is full.
**Nothing here is a Job:** every member is a server that runs until stopped, so an eviction interrupts it.

### The MCP servers

| Server | Called by | Class |
|---|---|---|
| `mcp-freshrss` | **n8n** (news digest, briefing engine, follow-up chat), Claude | standard: scheduled briefings need it |
| `mcp-proxmox`, `mcp-grafana-monitoring`, `mcp-kubernetes`, `mcp-prometheus` | Claude, for diagnosis | standard |
| `mcp-n8n`, `mcp-postgres`, `mcp-playwright`, `mcp-grafana-lifeos` | Claude, on demand | `homelab-low` |

Checked against all 12 active n8n workflows and the repo's manifests: only `mcp-freshrss` has an in-cluster caller.

### Making the choice stick

1. **The name.** Every running pod shows its class, including pods from operators, Renovate updates and agents.
2. **An alert** on `homelab-unclassified` (PR 11).
3. **Repo knowledge** (PR 3): the instructions, the add-app runbook and the `add-app` skill ask for a class.

A Claude Code hook would cover one agent on one machine, so it is not used. A CI check on rendered manifests is possible later, but would
miss pods that operators create.

## Where each class is set

Verified 2026-12-23 by rendering each chart with marker values (versions as pinned that day).

| Workload | File | Key or method |
|---|---|---|
| app-template apps: `cloudflare-tunnel`, `thanos`, `renovate-exporter`, `n8n`, `obsidian`, `ollama`, `mcp-*`, `echo`, `test`, `metube`, `qbittorrent`, `prowlarr` | `helmrelease.yaml` | `defaultPodOptions.priorityClassName` |
| `recording-annotator` | `helmrelease.yaml` | `controllers.app.pod.priorityClassName` for the app, the same key under each CronJob controller for `homelab-standard`. **Not** `defaultPodOptions` |
| `coredns`, `cloudnative-pg`, `minio`, `recording-annotator-minio`, `cloudflare-dns`, `k8s-gateway`, `flux-operator`, `blackbox-exporter`, `lifeos/grafana` | `helmrelease.yaml` | `priorityClassName` |
| `envoy-gateway` controller | `helmrelease.yaml` | `deployment.priorityClassName` |
| Envoy proxies | `envoy.yaml` (`EnvoyProxy`) | `spec.provider.kubernetes.envoyDeployment.pod.priorityClassName` |
| `cert-manager`, `cainjector`, `webhook` | `helmrelease.yaml` | `global.priorityClassName` |
| `notification-controller` | `flux-instance` `helmrelease.yaml` | a patch under `instance.kustomize.patches` (below) |
| `kube-prometheus-stack` | `helmrelease.yaml` | `priorityClassName` under each of `prometheus.prometheusSpec`, `alertmanager.alertmanagerSpec`, `prometheusOperator`, `grafana`, `kube-state-metrics`, `prometheus-node-exporter` |
| `alloy` | `helmrelease.yaml` | `controller.priorityClassName` |
| `loki` | `helmrelease.yaml` | `global.priorityClassName` (Loki and gateway) **and** `chunksCache.priorityClassName` **and** `resultsCache.priorityClassName` |
| `minecraft` | `helmrelease.yaml` | `extraPodSpec.priorityClassName`; grace period `terminationGracePeriodSeconds` |
| `postgres` | `cluster.yaml` | `spec.priorityClassName` |
| `barman-cloud` | `database/cloudnative-pg/app/kustomization.yaml` | add to the existing patch; leave the vendored manifest |
| `kube-multus-ds` | `network/multus/app/kustomization.yaml` | a patch; leave the vendored `install.yaml` |
| everything else (PR 11) | | app-template as above; a raw CronJob at `spec.jobTemplate.spec.template.spec.priorityClassName`; other charts and operators: render and check |

```yaml
# flux-instance values, appended to instance.kustomize.patches
- patch: |
    - op: add
      path: /spec/template/spec/priorityClassName
      value: system-cluster-critical
  target:
    kind: Deployment
    name: notification-controller
```

## Sizing rule (memory)

- **Data:** working set **minus active file cache** (`container_memory_total_active_file_bytes`), 45 days, the busiest replica (appendix).
  The kernel gives cache back before it kills anything. Counting it made Prometheus look like a 2.6 GiB process; it needs 1.6.
- **Check that the window is one workload.** Compare P90 and peak over the last 14 days with the 45-day figures. If either differs by more
  than about a third, find out why (upgrade, configuration, a retired automation, a restarted cache) before choosing which to use. Never
  switch on a version number alone: 29 of the 48 containers below changed version inside the window, 4 changed behaviour, and two of those
  4 had no version change (checked 2026-12-23).
- **Request:** P90 plus 10%, rounded up to 16Mi.
- **Limit:** between 1.5 and 2.0 times the peak. Inside the band, keep it. Outside, set 1.75 times the peak rounded up to 64Mi. A lowered
  limit also stays at least 1.5 times the **working-set** peak, so the binary and its cache still fit, and never goes below 128Mi. A
  container with no limit today gets none.
- **Before lowering a limit,** check the size of the binary in the image (`ls -lL`); the limit stays well above it (`.github/copilot-instructions.md`).
- **After an OOM kill** the sampled peak is a floor: the peak is at least the limit that was in force when the kill happened.
- **The repair path keeps its limits.** An exception to D2: never lower a memory limit on what Flux needs to apply a fix, which is
  `flux-operator` and the four controllers (1Gi, only their requests change), `coredns`, `cilium` and `kube-multus-ds`. The same goes for
  `cert-manager`'s webhook and `longhorn-manager`: their webhooks fail closed and their Kustomizations hold objects they validate, so
  while one is down its own fix cannot apply. No table below lowers any of these, but the band rule alone would. Gateways, the tunnel and
  `k8s-gateway` are not on the path: Flux polls GitHub every minute and `coredns` forwards to public resolvers (checked 2026-12-23).
- **The two Envoy proxies keep their 1Gi limit** (`envoy-external`, `envoy-internal`), though Flux does not need them: all traffic into
  the services goes through them. Only their requests change.
- **Never below what the process is configured to hold.** The Loki caches run `memcached -m 768` and `-m 256`, so their limits stay.

What follows from it:

- The kubelet ranks eviction on the working set, cache included, so a pod with much cache reads as above its request. Among those, lower
  classes go first.
- The sharpest cuts: `postgres` 768 to 200Mi per instance (peak 496), Envoy proxies 256 to 64Mi.
- Lowering a limit frees no capacity and can only add OOM kills. It is here because the band is two-sided; revert it at the first kill.
- In total the tables below remove about 2.5 GiB of requests, and parking Ollama frees 4 GiB more.

## The PRs

Table figures are **MiB per container**, measured 2026-12-23.

### PR 1: remove the request warning

- Delete the `NodeCpuRequestsHigh` rule from `prometheusrule-storage-and-hosts.yaml`. Keep `NodeCpuRequestsCritical` and the memory rules.
  `KubeCPUOvercommit` is already loaded and covers "a node's loss no longer fits".
- Update what names it: `gotchas-observability.md` (*Node request alerts*; also recheck the Cilium sentence, `cilium-agent` now has its own
  100m request), `runbook-talos-rolling-upgrade.md`, `runbook-talos-add-worker.md`, and a comment in `default/ollama`'s HelmRelease. Find
  them with `grep -rn NodeCpuRequests docs kubernetes`.
- Done when the rule is gone from Prometheus.

### PR 2: contention alert

Add to the same file:

```yaml
- alert: NodeCpuContention
  expr: |
    (
      rate(node_pressure_cpu_waiting_seconds_total{job="node-exporter"}[15m])
      * on (instance) group_left (nodename) node_uname_info{job="node-exporter"}
    ) > 0.5
  for: 30m
  labels:
    severity: warning
  annotations:
    summary: Node has tasks waiting for CPU
    description: Node {{ $$labels.nodename }} has had tasks waiting for CPU {{ $$value | humanizePercentage }} of the time for 30 minutes.
```

**Backtest, already run** (90 days of 5-minute data):

| Threshold, held 30 min | Would have fired |
|---|---|
| 0.5 | `cmp-01` on 11-06 (about 17 hours, three spells); `cmp-01` on 11-14 (evening, short); `cmp-04` once on 10-17 (all nodes dropped) |
| 0.4 | the same, and six short spells on `cmp-04`, since removed |

On 11-06 the existing CPU alerts fired for only about 95 minutes. So 0.5 held for 30 minutes catches the known episode and is quiet
otherwise; no load test is needed. The existing CPU alerts stay.

The shipped expression wraps this in `sum by (instance, nodename)`, so a node-exporter rollout does not restart the 30
minutes (`kube-prometheus-stack/AGENTS.md`, *Keep the `for:` clock stable*). `max by` is not enough: each pod covers only
part of the 15-minute window (found by the `promtool` test).

Remaining work: add the rule, a `promtool` test that fails when the rule is broken on purpose, and a server-side dry-run
(`kube-prometheus-stack/AGENTS.md`, *Verifying a rule*).

### PR 3: classes, bootstrap, docs

1. New app `kubernetes/apps/kube-system/priority-classes/` (canonical `ks.yaml`, `app/kustomization.yaml`, `app/priorityclasses.yaml`),
   registered in the `kube-system` group. Every object carries `kustomize.toolkit.fluxcd.io/prune: disabled`:

   ```yaml
   ---
   apiVersion: scheduling.k8s.io/v1
   kind: PriorityClass
   metadata:
     name: homelab-critical
     annotations:
       kustomize.toolkit.fluxcd.io/prune: disabled
   value: 1000000
   globalDefault: false
   description: Infrastructure that applications stand on.
   ---
   apiVersion: scheduling.k8s.io/v1
   kind: PriorityClass
   metadata:
     name: homelab-apps
     annotations:
       kustomize.toolkit.fluxcd.io/prune: disabled
   value: 100000
   globalDefault: false
   description: Applications that matter.
   ---
   apiVersion: scheduling.k8s.io/v1
   kind: PriorityClass
   metadata:
     name: homelab-standard
     annotations:
       kustomize.toolkit.fluxcd.io/prune: disabled
   value: 0
   globalDefault: false
   description: Ordinary workloads, chosen deliberately.
   ---
   apiVersion: scheduling.k8s.io/v1
   kind: PriorityClass
   metadata:
     name: homelab-unclassified
     annotations:
       kustomize.toolkit.fluxcd.io/prune: disabled
   value: 0
   globalDefault: true
   description: No one has chosen a class. See docs/priority-classes.md.
   ---
   apiVersion: scheduling.k8s.io/v1
   kind: PriorityClass
   metadata:
     name: homelab-low
     annotations:
       kustomize.toolkit.fluxcd.io/prune: disabled
   value: -100
   preemptionPolicy: Never
   globalDefault: false
   description: Safe to kill at any moment.
   ```

2. **Classes and bootstrap: no script.** A pod that names no class is fine. A pod that names a class that does not exist yet is refused
   (`no PriorityClass with name … was found`, reproduced with a server dry run), and its controller tries again. For everything Flux
   applies, that settles by itself once `priority-classes` has reconciled, so no `dependsOn` is needed. The exception is what
   `bootstrap/helmfile.d/01-apps.yaml` installs before Flux exists, with the values from the same HelmReleases: if `flux-operator` named
   a `homelab-*` class, Flux would never start and so never create it. Those charts use built-in classes, which every cluster has. This
   must print nothing:

   ```bash
   grep -rn 'homelab-' kubernetes/apps/{cert-manager,flux-system,kube-system/cilium,kube-system/coredns,kube-system/spegel}
   ```

3. `docs/priority-classes.md` (live: the tables above and how to choose), with a row in `docs/README.md`.
4. One line each in `.github/copilot-instructions.md` (*Resource Requests & Limits*), `runbook-add-app.md` and the `add-app` skill: give
   every new workload a class, per `docs/priority-classes.md`.

**Do not start PR 4 until `kubectl get priorityclass` shows the five.**

### PR 4: system-tier gaps

`coredns` and `kube-multus-ds`. Multus is part of pod networking and rolls one node at a time.
Afterwards every multus pod is Ready and `kubectl get events -A` shows no new `FailedCreatePodSandBox`.

### PR 5: `homelab-low`, and park Ollama

- Class on every member.
- `minecraft`: class, CPU request 500m to 200m, memory request 4096 to 3456Mi (P90 3135; the 5Gi limit is in the band),
  `terminationGracePeriodSeconds: 90` so the world saves. Ask for the merge when nobody is playing:
  `kubectl logs -n default deploy/minecraft -c minecraft --since=2h | grep -E 'joined the game|left the game'`.
- `ollama`: `replicas: 0`, CPU request 1000m to 100m (for when it returns), dated comment, keep the PVC. First look for callers:

  ```bash
  kubectl logs -n default deploy/ollama -c app --since=168h | grep -E 'POST +"/(api/(generate|chat|embed)|v1/)'
  ```

  Known on 2026-12-23: one manual n8n test on 12-22 (that workflow now calls `trashcan-ai`) and one call from inside the pod on 12-19. A
  newer call: stop and ask. Update revisit register #35. Leave the two inactive n8n workflows that use it alone and tell the owner. For the
  record: `qwen3:4b` here wrote 5 tokens/s with 4k context, `trashcan-ai` writes 17 to 20 with 16k (`local-llm.md`).
- Watch the roll: a pod that sits `Terminating` for the whole 30 s ignores SIGTERM. Record it; do not lengthen its grace period.

### PR 6: `homelab-apps`

Class on all four. CPU: `n8n` request 50m to 150m.

| Container | P90 | Peak | Request | Limit |
|---|---|---|---|---|
| `n8n` (last 14 days) | 688 | 807 | 512 to 768 | 2048 to 1472 |
| `obsidian` | 411 | 536 | 512 to 464 | 4096 to 2048 (1344 by the rule; raised in review) |
| `lifeos/grafana` | 253 | 293 | 128 to 288 | keep |
| `lifeos/grafana` sidecar | 81 | 97 | 32 to 96 | 128 to 192 |
| `recording-annotator-app` | 155 | 320 | 256 to 176 | keep |
| `mcp-freshrss` (standard; P90 of last 14 days) | 268 | 547, OOM | 128 to 304 | 768 to 960 |

`n8n` uses the last 14 days: a very large automation that accumulated assets has been retired (owner, 2026-12-23), and it accounts for the
earlier 1.9 GiB spikes and the OOM kill on 12-06.

`mcp-freshrss` was OOM-killed on 12-06 under its former 384Mi limit (#1199 raised it to 768). The 547 peak was measured after that, so
960 is 1.75 times it.

### PR 7: monitoring

**Measure Prometheus again before setting its request.** #1352 removed about 55,000 of its series on 2026-12-23, so the figure in the
table below is probably high: apply the sizing rule to data from after that date, once there are 14 days.

**Also drop five histograms** that no rule or dashboard reads ([issue 358](https://github.com/JasonKoopmans/home-ops-hiro/issues/358)), 55,652 of Prometheus's 260,000 active series by `count({__name__=~"..."})`, mostly the first three below (checked 2026-12-23, after
#1352, which did not touch them). In the
`metricRelabelings` drop rules: `apiserver_watch_events_dispatch_duration_seconds_bucket`, `apiserver_storage_list_duration_seconds_bucket`
and `apiserver_watch_cache_initialization_duration_seconds_bucket` under `kubeApiServer`; `scheduler_plugin_execution_duration_seconds_bucket`
under `kubeScheduler`; `informer_processing_latency_seconds_bucket` under both and `kubeControllerManager`. Afterwards
`prometheus_tsdb_head_series` falls within a few hours.
How to check a drop is safe and how to see what was lost: `runbook-prometheus-cardinality.md`.

Class on everything in `monitoring`, and:

| Container | P90 | Peak | Request | Limit |
|---|---|---|---|---|
| `prometheus` | 1648 | 1951 | 1536 to 1824 | keep |
| Grafana | 320 | 368 | 128 to 368 | keep |
| Grafana sidecars (one key, use the larger) | 82 | 100 | 64 to 96 | keep |
| Prometheus operator | 31 | 37 | 32 to 48 | keep |
| `alertmanager` | 22 | 24 | 64 to 32 | 256 to 128 |
| `kube-state-metrics` | 34 | 119 | 64 to 48 | keep |
| `alloy` | 117 | 135 | 128 to 144 | keep |
| `alloy` config-reloader | 7 | 8 | 50 to 16 | keep |
| `loki` | 165 | 482, later 612 | 256 to 192 | keep (896 by the earlier peak) |
| `loki` rules sidecar | 72 | 74 | 64 to 80 | keep |
| chunks cache | 333 | 379 | 512 to 368 | keep (cache size) |
| results cache | 12 | 12 | 64 to 16 | keep (cache size) |
| `thanos-query` | 29 | 1016, OOM at 1024 | 128 to 48 | 1024 to 1792 |
| `thanos-storegateway` | 89 | 990 | 256 to 112 | 1024 to 1792 |
| `thanos-compactor` | 36 | 216 | 128 to 48 | keep |

`node-exporter` and `blackbox-exporter` requests go from 32 to 16Mi; `renovate-exporter`, the Loki gateway and the cache exporters stay. `thanos-sidecar` and the reloaders next to Prometheus and Alertmanager have no
request today: add one where the chart has a key. Afterwards: no new `up == 0` target, rules loaded, Loki receiving logs.

### PR 8: network, certificates, Flux

Class: `homelab-critical` on the ingress and DNS rows; `system-cluster-critical` on the certificate rows, `flux-operator` and
`notification-controller` (the other three controllers have it). Envoy proxy CPU request 100m to 50m (7-day p99 is under 6m).

| Container | P90 | Peak | Request | Limit |
|---|---|---|---|---|
| `envoy-gateway` | 122 | 184 | 256 to 144 | 1024 to 448 |
| `envoy-external` proxy | 44 | 44 | 256 to 64 | keep |
| `envoy-internal` proxy | 52 | 77 | 256 to 64 | keep |
| `cloudflare-tunnel` | 21 | 25 | 64 to 32 | 256 to 128 |
| `cloudflare-dns` | 25 | 32 | 64 to 32 | keep |
| `k8s-gateway` | 23 | 25 | 64 to 32 | keep |
| `cert-manager` | 30 | 36 | 128 to 48 | 256 to 192 (the binary is 91Mi) |
| `cainjector` | 73 | 76 | 64 to 80 | keep |
| cert-manager `webhook` | 16 | 18 | 64 to 32 | keep |
| `flux-operator` | 182 | 201 | 64 to 208 | keep |
| `helm-controller` | 92 | 160 | 64 to 112 | keep |
| `kustomize-controller` | 103 | 246 | 64 to 128 | keep |
| `source-controller` | 88 | 300 | 64 to 112 | keep |
| `notification-controller` | 28 | 29 | 64 to 32 | keep |

For Flux, leave the limits and the shared *Increase the memory limits* patch alone. Set each request per controller, beside the CPU
request patches in the `flux-instance` HelmRelease (`flux-operator` has its own values).

`cloudflare-tunnel` has one replica, so outside access drops briefly. Afterwards: both Gateways in `network` are Programmed, one
internal and one external hostname from `kubectl get httproute -A` answer `curl` (302 and 200 on 2026-12-23), certificates still Ready.

### PR 9: data

Class on `postgres`, `cloudnative-pg`, `barman-cloud`, `minio`, `recording-annotator-minio`.

| Container | P90 | Peak | Request | Limit |
|---|---|---|---|---|
| `postgres` | 104 | 496 | 768 to 200 | 2048 to 1024 |
| barman sidecar (`ObjectStore`) | 24 | 144 | 128 to 32 | 512 to 320 |
| `cloudnative-pg` | 55 | 64 | 128 to 64 | 512 to 192 |
| `barman-cloud` | 16 | 20 | 64 to 32 | 256 to 192 (the binary is 79Mi) |
| `minio` | 528 | 677 | 256 to 592 | keep |
| `recording-annotator-minio` | 126 | 158 | 128 to 144 | 512 to 384 |

`postgres` asks for 200Mi where the rule gives 128Mi (owner's choice, 2026-12-23): headroom above its 128MB `shared_buffers`.

Postgres restarts (D3): replicas, then the primary, about 13 seconds without writes. The resources change is what triggers it; CloudNativePG's
list of triggers does not name the class. `minio` is `Recreate`: a short Loki and Thanos gap. Preflight also `task pg:status`; afterwards the
same, the Postgres pods show the class, a Thanos and a Loki query answer, and recent n8n executions succeed.

### PR 10: `agent-eshop`

`roles.implementer.resources.requests` and `roles.fixer.resources.requests` to `{cpu: 250m, memory: 1Gi}`; limits stay. The old 1 CPU and
2Gi were guesses; October 2026 runs averaged under 0.3 cores and 0.8 GB. It is suspended, so there is no 45-day data.

### PR 11: everything else

1. `homelab-standard` on every workload no other PR covers, CronJobs included. The `knative-operator` chart's two Deployments take it
   through `postRenderers`. The pods that operator creates cannot: `KnativeServing` has no field for a class (live CRD, 1.23.0, checked
   2026-12-23). They stay `homelab-unclassified`, which ranks the same as standard; the alert leaves `knative-serving` out, and
   `docs/priority-classes.md` says why. `knative-smoke` can take one once `kubernetes.podspec-priorityclassname` is enabled under
   `spec.config.features` in `knativeserving.yaml`. For any other workload with no way to set a class, stop and ask.
2. Apply the sizing rule to the other containers whose memory this repo sets. **Not Cilium, Longhorn or the static control-plane pods.** List
   each change in the PR.
3. Add the alert, once the first part is live:

   ```yaml
   - alert: PodWithoutPriorityClass
     expr: |
       count by (namespace, workload) (
         label_replace(
           last_over_time(kube_pod_info{priority_class=~"|homelab-unclassified", namespace!="knative-serving"}[10m])
           and on (namespace, pod) (last_over_time(kube_pod_status_phase{phase=~"Running|Pending"}[10m]) == 1),
           "workload", "$$1", "created_by_name", "(.*?)(-[bcdfghjklmnpqrstvwxz2456789]{6,10})?"
         )
       ) > 0
     for: 24h
     labels:
       severity: warning
     annotations:
       summary: Workload has no chosen priority class
       description: '{{ $$labels.workload }} in {{ $$labels.namespace }} runs without a chosen class. See docs/priority-classes.md.'
   ```

   `workload` is the owner with any ReplicaSet hash removed, and the 10-minute lookback bridges the gap of a `Recreate` rollout: without
   either, every rollout restarts the 24 hours. PR 11 carries the `promtool` test: replace a ReplicaSet half way, with a few minutes
   missing, and expect the alert after 24 hours. Jobs shorter than that are never seen, so label CronJobs by hand (step 1).

### Close-out

Set the status line to done and the `docs/README.md` row to match. Two weeks later a session must check: OOM kills, the sizing queries,
preemptions (`scheduler_preemption_victims_sum`), Pending pods, and firings of the new and memory alerts. Schedule it, or tell the owner it
is due.

## What eviction does

Kubernetes never moves a pod or scales a workload down to make room. It **deletes** the pod; its controller creates a new one, which lands on
any node with room, or stays Pending.

| Path | Trigger | Who is picked | Time the pod gets |
|---|---|---|---|
| Drain | node upgrade or maintenance | every pod on the node | its grace period |
| Preemption | a higher-class pod fits on no node | lower-class pods on one node | its grace period |
| Node-pressure eviction or out-of-memory kill | a node short of memory or disk | first pods using more than they requested, then by class | none (only hard thresholds are set) |
| Node shutdown without a drain | power-off | every pod | 20 s for ordinary pods |
| Node failure | unreachable for 5 minutes | every pod | none |

- **A busy CPU never evicts anything.** Pods just get a share in proportion to their requests.
- **Nothing moves back.** No descheduler is installed.
- `preemptionPolicy: Never` only stops `homelab-low` pods evicting others. They can still be evicted.
- A stop is: `preStop` hook, SIGTERM, then SIGKILL after the grace period. A long grace period costs only when an app ignores SIGTERM. It does
  not reduce how often pods are moved; spare room does.
- A move restarts the app. A RWO volume detaches and reattaches, so expect a minute or more of downtime.
- A Pending `homelab-low` pod alerts (`KubePodNotReady`, 15 minutes), which is kept. That rule skips Job pods: a stuck Job raises
  `KubeJobFailed` at its deadline, or `KubeJobNotCompleted` after 12 hours.
- So far (90 days, as metrics recorded): 2 pods preempted, 2 evicted.

## Jobs, init containers and sidecars

A class belongs to the whole Pod, so init containers and sidecars need no setting of their own.

| What | Class today | Plan |
|---|---|---|
| Longhorn recurring jobs, 8 CronJobs | `longhorn-critical` | no change |
| CNPG `postgres-nightly` backup | no Job: it runs through the Postgres pod's sidecar | follows the `Cluster` |
| CNPG instance Jobs (initdb, join) | none present | expected to take the `Cluster` class; not verified |
| App CronJobs (`mcp-postgres-grants`, `postgres-restore-drill`, `pocket-bridge`, four `recording-annotator-*`, `calendar-purge`, `warehouse-schema`) | none | `homelab-standard` |
| `agents/agent-eshop-*`, 4 suspended CronJobs | none | `homelab-standard`: `backoffLimit: 0`, so one eviction loses the run and what it spent |
| Bootstrap and chart hook Jobs | none | leave; they run once, and the alert ignores finished pods |

The scheduler reserves one **effective** request per Pod: the larger of (main containers plus native sidecars) and (the largest init
container). Right-size against that. `agent-eshop` is the only case where an init container dominates.

## KEDA for lightly used apps (separate track)

Not needed for the priority goal; start any time after PR 5, one PR per app. Candidates: `tika-ner`, `gotenberg`, `kroki`, `metube`,
`rsvp-reader`. The owner scales these to 0 by hand and reconciles bring them back; KEDA puts that intent in Git. Follow
`ephemeral-apps-keda.md`, including its cold-start and image-pull notes.

**What keeps an app awake:** requests in flight through the HTTP interceptor (an open websocket counts), not an open browser tab. Work that
outlives the request needs a second signal: our own `ScaledObject` (annotate the `HTTPScaledObject` with
`httpscaledobject.keda.sh/skip-scaledobject-creation: "true"`) with an `external-push` trigger
(`scalerAddress: keda-add-ons-http-external-scaler.keda:9090`) and a `metrics-api` or `prometheus` trigger. That a workload stays active
while **any** trigger is active is general KEDA behaviour, not confirmed for this pairing: `metube` proves it.

| Order | App | Readiness probe today | Stay-awake signal | Watch for |
|---|---|---|---|---|
| 1 | `kroki` | **none, add first** | none needed | pilot |
| 2 | `rsvp-reader` | **none, add first** | none needed | public route; scale on concurrency |
| 3 | `gotenberg` | yes | none needed | NetworkPolicy must admit the interceptor |
| 4 | `tika-ner` | yes | none needed | image pulls have taken 20 minutes |
| 5 | `metube` | **none, add first** | `metrics-api` on `GET /history`, `valueLocation: queue.#`; verify the endpoint live | fallback: `prometheus` on received bytes |

Checked 2026-12-23: nothing polls these apps (no Homepage `siteMonitor`, no blackbox probe), and the volume alert already ignores detached
volumes. Move each `route:` to an `httproute.yaml` in two commits, and `dependsOn` the add-on. **Done** when the app scales to 0 when idle,
wakes on a request, stays up through a long job, and **returns to 0 after a Helm upgrade**.

## Out of scope and follow-ups

- **Longhorn engine upgrade.** All volumes still run the v1.13.0 engine (`concurrent-automatic-engine-upgrade-per-node-limit` is 0, checked
  2026-12-23), so old instance-managers stay on `cmp-01`, `-02`, `-03`, `-06` and reserve CPU twice.
- **Retiring `hiro-cmp-04`:** done in its own session (#1351).
- **AI services:** image generation bake-off against the trashcan (the cluster has no image server), batch workloads, KEDA for Ollama.
- **Proxmox and Talos VM tuning study.**
- **CPU speed classes:** clock ceilings differ by about 25%; instruction sets and the VM CPU type were not checked. If it matters, label
  nodes and use preferred node affinity.
- **Talos reservations:** nothing reserves CPU for etcd. A `talos/` change; measure first.
- **Unused custom types:** 76 of 151 have no objects, among them all 12 of the MariaDB operator, which is at 0 replicas. Each still costs
  apiserver memory: about 4.3 MiB per type (measured 2026-12-23 on an idle test apiserver), so MariaDB's 12 are worth about 70 MiB per
  apiserver. Removing an operator's types is the owner's call.
- **Control-plane requests** belong to #1353 (merged 2026-12-23): `kube-apiserver` 1792Mi with `GOGC=50`, Prometheus preferring
  `hiro-cmp-06`. Its `talos/` half is not applied yet (checked 2026-12-23: the apiservers still request 512Mi and use 1 to 2 GiB); applying
  it is not this plan's job. Once applied, with the tables here every node stays at or under about 75% memory requests (projected).

## Appendix: queries

Thanos, through the Grafana datasource `thanos` or the `thanos-query` Service. At the time these needed
`max_source_resolution=5m`, or anything older than the raw tier silently dropped out. `thanos-query` now defaults to it for instant queries
([runbook-thanos-query-memory](runbook-thanos-query-memory.md), *Long-window instant queries*); passing it is harmless.
`W` below is the pod-name regex that groups restarted pods:
`^(.*?)(-[a-f0-9]{6,10}-[a-z0-9]{5}|-[a-z0-9]{5}|-[0-9]+)?$`

```promql
# M: memory the kernel cannot give back (working set without active file cache)
(max by (namespace, pod, container) (container_memory_working_set_bytes{container!="", container!="POD"})
 - max by (namespace, pod, container) (container_memory_total_active_file_bytes{container!="", container!="POD"}))

# P90 MiB per container, busiest replica, 45 days
quantile_over_time(0.9, (max by (namespace, w, container) (label_replace(M, "w", "$1", "pod", "W")))[45d:5m]) / 1048576

# peak MiB: the larger of these two
max by (namespace, w, container) (label_replace(max_over_time(M[45d:5m]), "w", "$1", "pod", "W")) / 1048576
max by (namespace, w, container) (label_replace(
  max_over_time(container_memory_rss{container!="", container!="POD"}[45d]), "w", "$1", "pod", "W")) / 1048576

# working-set peak MiB, the floor for a lowered limit
max by (namespace, w, container) (label_replace(
  max_over_time(container_memory_working_set_bytes{container!="", container!="POD"}[45d]), "w", "$1", "pod", "W")) / 1048576

# OOM kills in the window (then compare with the limit in force at the time)
max_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}[45d]) > 0

# contention backtest: each point returned is a moment the rule would be firing
min_over_time(
  (max by (instance) (rate(node_pressure_cpu_waiting_seconds_total{job="node-exporter"}[15m])))[30m:5m]
) > 0.5
```

Run the backtest as a range query (90 days, 15-minute step).
