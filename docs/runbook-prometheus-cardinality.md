# Trimming Prometheus metrics, and finding missing ones

Most series in this Prometheus are read by nothing (81% on 2026-12-23). Each one costs memory, disk and Thanos storage. This is the
periodic job that removes the large ones, and the way to find a metric that was asked for but is not collected. History and
measurements: [issue 358](https://github.com/JasonKoopmans/home-ops-hiro/issues/358).

## When to run it

- Head series is 15% above *Series after* in the last row of *Reviews* below: `prometheus_tsdb_head_series > 1.15 * <that>`. It reads
  high for a few hours after a drop or a rollout, until the head block is compacted.
- After a kube-prometheus-stack upgrade, or one of another chart with many metrics (Cilium, Longhorn, Envoy Gateway): upgrades add names.
- After a diagnosis that came up empty. The query log it reads keeps 14 days, so do not wait.

## Run it

```bash
KUBECONFIG=<path-to-kubeconfig> scripts/prometheus-metrics-report.py
```

It only reads and reports; nothing is removed until a ServiceMonitor or PodMonitor changes in Git. It prints:

1. **Unread names by series count.** Every name that no loaded rule and no `grafana_dashboard` ConfigMap mentions. A `queried N times`
   note means someone asked for it anyway.
2. **Asked for, offered by a target, no series now.** Probably dropped here; consider taking it out of the drop rule. It can also be a
   metric that is only present while something is happening.
3. **Asked for, offered by no target.** A typo, a renamed metric, a collector that is off, or a scrape that stopped.

## What the script can see

"Asked for" comes from the Thanos Query request log in Loki (`--log.level=debug` on `thanos-query`; keep it on). The Prometheus and
Grafana MCP servers, Grafana Explore and dashboards all go through Thanos Query, so their names are there. Not there:

- queries sent straight to Prometheus (its UI, a port-forward, the *Prometheus Local* datasource);
- anything older than 14 days, or lost with the log. The report prints how many days it found: on 2026-12-23 it was 8 of 14, after a
  Loki upgrade lost part of the window.

On 2026-12-23 every dashboard in the monitoring Grafana came from a ConfigMap, and the LifeOS Grafana had no Prometheus datasource.

## When a query comes back empty

An empty result can mean the metric is dropped. Prometheus keeps the metadata of dropped series, so ask for it
(`/api/v1/metadata?metric=<name>`, or `get_metric_metadata` in the Prometheus MCP server). A histogram is listed under its name without
`_bucket`, `_sum` or `_count`.

- Listed but no series: find the drop rule (`grep -rn <name> kubernetes/apps`) and remove the name from it if it is wanted.
- Not listed: no target offers it. Check the name and whether the scrape is up.

Re-adding a metric only collects it from then on. Thanos still holds what was scraped before the drop (7 days raw, 90 days at 5m,
1 year at 1h).

## What to cut

- **Only unread names with 500 series or more.** The thousands of smaller ones are not worth a rule each.
- **`_bucket` first.** Keeping `_sum` and `_count` keeps rates and averages. Drop those too only when nothing reads or queries them.
- **Look at the notes column.** `queried` is a reader the rules and dashboards do not show. A file under `named in` may hold a query.
- **Keep what you would reach for in an incident**, even unread, and write it under *Kept on purpose*.
- **The owner approves the list** before anything is dropped. Samples not scraped are gone for good.

## Where a drop goes

Add the names to a `drop` rule on the job that exports them, with a comment: series count and date. Write full names separated by `|`,
with no grouping, so a search for the name finds the rule.

| `job` | Values key or file |
|---|---|
| `apiserver` | `kubeApiServer.serviceMonitor.metricRelabelings` in the kube-prometheus-stack HelmRelease |
| `kube-scheduler`, `kube-controller-manager` | `kubeScheduler` / `kubeControllerManager`, same key |
| `kubelet` | `kubelet.serviceMonitor`: `metricRelabelings`, `probesMetricRelabelings`, and `cAdvisorMetricRelabelings` for `container_*`. Setting a key replaces the chart's default list, so restate it, and compare after a chart upgrade |
| `kube-state-metrics` | `kube-state-metrics.prometheus.monitor.metricRelabelings`, same HelmRelease |
| `node-exporter` | `prometheus-node-exporter.prometheus.monitor.metricRelabelings`, same HelmRelease |
| `kube-prometheus-stack-grafana` | `grafana.serviceMonitor.metricRelabelings`, same HelmRelease |
| `grafana` (LifeOS) | `serviceMonitor.metricRelabelings` in `kubernetes/apps/lifeos/grafana/app/helmrelease.yaml` |
| `cilium-agent`, `cilium-operator`, `cilium-envoy` | `serviceMonitor` blocks in `kubernetes/apps/kube-system/cilium/app/helmrelease.yaml` |
| `longhorn-backend` | `kubernetes/apps/storage/longhorn-system/app/servicemonitor.yaml` |
| `network/envoy-proxy` | `kubernetes/apps/network/envoy-gateway/app/podmonitor.yaml` |
| `database/postgres` | `kubernetes/apps/database/postgres/app/podmonitor.yaml` |

After the merge, run the script again: the dropped names are gone, and `prometheus_tsdb_head_series` falls within a few hours.

## Kept on purpose

Unread by rules and dashboards, not to be dropped. Do not propose these again without a new reason.

| Metric | Why |
|---|---|
| `container_memory_total_active_file_bytes` | the memory sizing queries subtract it from the working set |
| `container_memory_usage_bytes`, `container_memory_max_usage_bytes`, `container_memory_events_high_total`, `container_memory_events_max_total`, `container_oom_events_total` | diagnosing memory limits and OOM kills |
| `container_pressure_*`, `container_processes`, `container_threads`, `container_start_time_seconds`, network error counters | diagnosing a slow or restarting container |
| `apiserver_resource_objects`, `apiserver_resource_size_estimate_bytes`, `apiserver_longrunning_requests` | what the apiserver holds, for control-plane memory |
| `apiserver_admission_webhook_admission_duration_seconds_bucket` | a failing or slow webhook |
| `apiserver_request_sli_duration_seconds_sum` | sits beside the SLO histogram |
| `node_scrape_collector_duration_seconds`, `node_scrape_collector_success` | which node-exporter collector broke |

## Reviews

| Date | Series before | Series after | Unread before | Done |
|---|---|---|---|---|
| 2026-12-23 | 317,284 | 261,403 | 254,778 series in 4,674 names | 66 names, about 55,400 series: apiserver, Grafana and client histograms; apiserver per-resource counters; cAdvisor kernel memory and block I/O; ReplicaSet series. Not taken: Cilium histograms (about 5,500) |
