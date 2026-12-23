# Trimming Prometheus metrics

Most series in this Prometheus are read by nothing (81% on 2026-12-23). Each one costs memory, disk and Thanos storage. This is the
periodic job that removes the large ones. History and measurements:
[issue 358](https://github.com/JasonKoopmans/home-ops-hiro/issues/358).

## When to run it

- Head series is 15% above the last row of *Reviews* below: `prometheus_tsdb_head_series > 1.15 * <last value>`.
- After a kube-prometheus-stack upgrade, or one of another chart with many metrics (Cilium, Longhorn, Envoy Gateway): upgrades add names.

## Run it

```bash
KUBECONFIG=<path-to-kubeconfig> scripts/prometheus-unread-metrics.py
```

Read-only. It counts series by metric name, then removes every name that a loaded rule or a `grafana_dashboard` ConfigMap mentions.
It cannot see Explore queries, the Prometheus MCP server, n8n, or a dashboard saved only in Grafana's database. On 2026-12-23 every
dashboard in the monitoring Grafana came from a ConfigMap, and the LifeOS Grafana had no Prometheus datasource.

## What to cut

- **Only unread names with 500 series or more.** The thousands of smaller ones are not worth a rule each.
- **`_bucket` first.** Keep `_sum` and `_count` when you can, so rates and averages still work.
- **Keep what you would reach for in an incident**, even unread, and write it under *Kept on purpose*.
- **Search `docs/` for the name.** A query written in a runbook or plan is a reader the script cannot see (its last column shows these).
- **The owner approves the list** before anything is dropped. Samples not scraped are gone for good; removing the rule only restores
  the series from then on. History already in Thanos stays.

## Where a drop goes

Add an anchored name (or alternation) to a `drop` rule on the job that exports it, with a comment: series count, date, what you checked.

| `job` | Values key or file |
|---|---|
| `apiserver` | `kubeApiServer.serviceMonitor.metricRelabelings` in the kube-prometheus-stack HelmRelease |
| `kube-scheduler`, `kube-controller-manager` | `kubeScheduler` / `kubeControllerManager`, same key |
| `kubelet` | `kubelet.serviceMonitor`: `metricRelabelings`, `probesMetricRelabelings`, and `cAdvisorMetricRelabelings` for `container_*`. Setting a key replaces the chart's default list, so restate it |
| `kube-state-metrics`, `node-exporter`, monitoring Grafana | that subchart's ServiceMonitor values, same HelmRelease |
| `grafana` (LifeOS) | `kubernetes/apps/lifeos/grafana/app/helmrelease.yaml` |
| `cilium-agent`, `cilium-operator`, `cilium-envoy` | `serviceMonitor` blocks in `kubernetes/apps/kube-system/cilium/app/helmrelease.yaml` |
| `longhorn-backend` | `kubernetes/apps/storage/longhorn-system/app/servicemonitor.yaml` |
| `network/envoy-proxy` | `kubernetes/apps/network/envoy-gateway/app/podmonitor.yaml` |
| `database/postgres` | `kubernetes/apps/database/postgres/app/podmonitor.yaml` |

After the merge, run the script again: the dropped names are gone, and `prometheus_tsdb_head_series` falls within a few hours.

## Kept on purpose

Unread by the script, not to be dropped. Do not propose these again without a new reason.

| Metric | Why |
|---|---|
| `container_memory_total_active_file_bytes` | the memory sizing queries subtract it from the working set |

## Reviews

| Date | Head series | Unread | Done |
|---|---|---|---|
| 2026-12-23 | 317,284 | 254,778 series in 4,674 names | |
