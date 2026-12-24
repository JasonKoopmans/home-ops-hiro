# Priority classes

Every workload names a class. A class decides who is scheduled first, who may evict whom to get scheduled, and weighs in which pod
goes first when a node runs out of memory. It does **not** change CPU share: the CPU request does that.

It also sets how generously the workload is sized: the weekly rightsizer job picks its percentile and look-back by class
([plan-rightsizing](plan-rightsizing.md), *Tiers*). A new or renamed class must be added to `TIER_OF_CLASS` in
`kubernetes/apps/monitoring/rightsizer/app/rules.py`; one it does not know counts as `homelab-standard`, without an error.

## Choosing

Ask what breaks, and for whom, if this pod is killed or cannot start.

| Class | Value | Use it for |
|---|---|---|
| `homelab-critical` | 1000000 | What applications stand on: databases, object storage, ingress and DNS, monitoring |
| `homelab-apps` | 100000 | Applications that matter |
| `homelab-standard` | 0 | Everything else. **The usual answer.** Backups and database jobs are never lower than this |
| `homelab-low` | -100 | Safe to kill at any moment: a server that runs until stopped, never a Job. It evicts nothing, is evicted first, and **can stay Pending** on a full node |
| `homelab-unclassified` | 0 | **Never choose it.** It is the global default: a pod that names no class gets it, so `kubectl get pods` shows what nobody decided |

`system-node-critical` and `system-cluster-critical` (built into Kubernetes) and `longhorn-critical` (from the Longhorn chart) rank
above all of these. They are for the node, cluster and storage layers, not for applications.

An editor with unsaved work (`audacity`, `kdenlive`, `freecad`) is `homelab-standard`, not `homelab-low`.

## Who is in which class

| Class | Workloads |
|---|---|
| `system-node-critical` | `cilium`, `cilium-envoy`, `network/kube-multus-ds` |
| `system-cluster-critical` | `kube-apiserver`, controller-manager, scheduler, `cilium-operator`, `coredns`, `spegel`, `metrics-server`, the Flux controllers, `flux-operator`, `cert-manager`, its `cainjector` and `webhook` |
| `longhorn-critical` | every Longhorn component, its recurring jobs included |
| `homelab-critical` | `postgres`, `cloudnative-pg`, `barman-cloud` (MariaDB when it is brought back); `minio`, `recording-annotator-minio`; `envoy-gateway`, `envoy-internal`, `envoy-external`, `cloudflare-tunnel`, `cloudflare-dns`, `k8s-gateway`; everything in `monitoring` |
| `homelab-apps` | `recording-annotator-app`, `n8n`, `obsidian`, `lifeos/grafana` |
| `homelab-low` | `ollama`, `minecraft`, `mcp-n8n`, `mcp-postgres`, `mcp-playwright`, `mcp-grafana-lifeos`, `echo`, `test`, `metube`, `qbittorrent`, `prowlarr` |
| `homelab-standard` | everything not listed above, all app CronJobs included |

The other MCP servers are `homelab-standard`: `mcp-freshrss` because n8n calls it for scheduled briefings, the rest because they
are used for diagnosis. MariaDB runs at 0 and has no class yet: give it `homelab-critical` when it is brought back.

The Knative Serving pods that the operator creates stay `homelab-unclassified`: `KnativeServing` has no field for a class
(checked 2026-12-23).

## Setting it

It is a Pod field, so init containers and sidecars need nothing of their own. Where it goes depends on the chart, and a key the
chart does not know is **ignored without an error** (the KEDA HTTP add-on takes one per component and drops a top-level one), so
**render the chart and check the pod template**.

Keys verified by rendering (2026-12-23 and 12-24; check again after a major chart bump):

| Workload | Key or method |
|---|---|
| app-template apps | `defaultPodOptions.priorityClassName`. It covers every controller, so where one release has an app and CronJobs in different classes (`recording-annotator`), set `controllers.<name>.pod.priorityClassName` on each instead |
| `coredns`, `cloudnative-pg`, `minio`, `recording-annotator-minio`, `cloudflare-dns`, `k8s-gateway`, `flux-operator`, `blackbox-exporter`, `keda-core` | top-level `priorityClassName` |
| `lifeos/grafana` | `priorityClassName`, and `imageRenderer.priorityClassName` |
| `envoy-gateway` controller | `deployment.priorityClassName` |
| Envoy proxies | `EnvoyProxy` `spec.provider.kubernetes.envoyDeployment.pod.priorityClassName` |
| `cert-manager`, `cainjector`, `webhook` | `global.priorityClassName` |
| `kube-prometheus-stack` | `priorityClassName` under each of `prometheus.prometheusSpec`, `alertmanager.alertmanagerSpec`, `prometheusOperator`, `grafana`, `kube-state-metrics`, `prometheus-node-exporter` |
| `alloy` | `controller.priorityClassName` |
| `loki` | `global.priorityClassName` **and** `chunksCache.priorityClassName` **and** `resultsCache.priorityClassName` |
| `keda-http-add-on` | `operator`, `scaler` and `interceptor`, each `.priorityClassName` |
| `reloader` | `reloader.deployment.priorityClassName` |
| `minecraft` | `extraPodSpec.priorityClassName` |
| `postgres` | `Cluster` `spec.priorityClassName` |
| raw CronJob | `spec.jobTemplate.spec.template.spec.priorityClassName` |
| vendored or chart-generated manifests (`barman-cloud`, `kube-multus-ds`, `notification-controller` via `flux-instance`) | a kustomize patch adding `/spec/template/spec/priorityClassName`; never edit the vendored file |
| `knative-operator`, `agent-eshop` (no chart key) | `postRenderers`, same patch |
| a Knative `Service` of ours | `priorityClassName`, allowed by `kubernetes.podspec-priorityclassname` in `knativeserving.yaml` |

CI cannot catch a misspelled class: the pod is rejected when it is created, and a `Recreate` app stays down. This should list only
classes that exist:

```bash
grep -rhoE 'priorityClassName: *[^ ]+|value: *homelab-[a-z-]+' kubernetes | sort | uniq -c
```

The alert `PodWithoutPriorityClass` catches a pod left unclassified for 24 hours. It never sees a Job shorter than that, so set the
class on every new CronJob by hand.

## What a class does when a node runs short

Kubernetes never moves a pod or scales a workload down to make room. It **deletes** the pod; its controller creates a new one,
which lands where there is room or stays Pending, and nothing moves back (no descheduler).

| Path | Who is picked | Time the pod gets |
|---|---|---|
| Drain (node maintenance) | every pod on the node | its grace period |
| Preemption (a higher-class pod fits nowhere) | lower-class pods on one node | its grace period |
| Node-pressure eviction or OOM kill | first the pods using more than they **requested**, then by class | none |
| Node failure | every pod | none |

So a class does not protect a pod whose memory request is far below what it uses. A busy CPU never evicts anything. A move restarts
the app, and an RWO volume detaches and reattaches: a minute or more of downtime. A Pending `homelab-low` pod alerts
(`KubePodNotReady`), which is wanted.

## Rules that keep it safe

- **Nothing installed before Flux names a `homelab-*` class.** `bootstrap/helmfile.d/01-apps.yaml` installs cilium, coredns,
  spegel, cert-manager and Flux before the classes exist, so those use built-in classes only. This must print nothing:

  ```bash
  grep -rn 'homelab-' kubernetes/apps/{cert-manager,flux-system,kube-system/cilium,kube-system/coredns,kube-system/spegel}
  ```

  Everything else needs no `dependsOn`: a pod naming a class that is not there yet is refused and tried again.
- **Remove references before removing a class.**
- **`value` and `preemptionPolicy` cannot be changed in place.** Changing one needs `kustomize.toolkit.fluxcd.io/force: enabled` on
  the object.
