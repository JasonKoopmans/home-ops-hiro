# Runbook: thanos-query memory and heavy dashboards

> Written after `thanos-query` was OOMKilled twice on 2026-11-29. The guards below are in the HelmRelease; their *values* are guesses
> until the request log has been read (revisit-register #25). The recording-rule option under *When it recurs* is a pending decision
> (revisit-register #26), not built.

Use it when `PodMemoryRestartedWhileHot` fires for `thanos-query`, when a Grafana dashboard times out or half-loads, or before you
change anything about Thanos Query's limits.

## What it looks like

- `kubectl -n monitoring get pod -l app.kubernetes.io/controller=query` shows restarts, and `lastState.terminated.reason` is
  `OOMKilled` (exit 137). Previous-container logs are gone (`unable to retrieve container logs`), so the crash itself leaves no query
  behind. That is why the request log below exists.
- Memory is **not a slow climb**. The pod idled at about 37Mi for 3.5 days, then crossed the 1Gi limit inside one 30s scrape. A
  `max_over_time` over 14d shows the crest only on the pod that died; the scrape cannot sample a spike that short.
- Grafana panels time out or show only some visuals. Queries are queued or dying, not slow because the data is large.

## Why: memory is concurrency times query size

Query Thanos holds each running query's samples in memory, and Grafana sends a dashboard's panels all at once. Measured on the live pod
(checked 2026-11-29, v0.42.5, one query at a time, `stats=all`):

| Query (heaviest kind: `rate()` over per-interface cadvisor series, `sum by (namespace)`) | Result |
|---|---|
| 1h range, 15s step | 0.1-0.26s, +5-15Mi, ~1.3M engine samples |
| 24h range, 345s step | 0.9-1.6s, +45-60Mi (~20 bytes per engine sample) |
| Ten of them in parallel at 24h | **OOM-killed the pod** (reproduced; see the warning below) |

- "Engine samples" (`totalQueryableSamples`) is what the PromQL engine evaluates: series x steps x window. It stays flat as the range
  grows when the step grows with it, so it is **not** the number the store limit compares against.
- "Fetched samples" is what Query pulls from Prometheus and the Store Gateway: series x range / scrape interval. For the network
  panels about 691 live series (checked 2026-11-29) x 2,880 per 24h is ~2M, so ~14M for 7d. Series from pods that churned within the
  range add to it. This is a computed floor, not a measurement.
- `--query.auto-downsampling` only reads the 5m tier at a step of 25m or more. A 7d view with a step under 25m reads raw blocks.
  The panels' 1m minimum step makes a 24h view 1,440 steps, so the real dashboard costs more than the 250-step profile above.

### The dashboard that triggered it

*Kubernetes / Compute Resources / Cluster* is the stock kube-prometheus-stack dashboard (provisioned from the chart, not in this
repo). As found 2026-11-29:

- `refresh: 10s` and a default range of 1h. At 1h the whole dashboard takes about 2s one query at a time, so the default is fine.
- ~50 queries per load; about 23 are the heavy network and storage ones. Many are **duplicates across panels** (the *Current Network
  Usage* and *Current Storage IO* tables repeat the expressions of the bandwidth, packet, IOPS and throughput panels).
- Each panel returns 12 series (one per namespace), about 100KB. The data returned is small; the cost is scanning ~700 raw
  per-interface and per-container series to produce it.
- It is built for "what is the cluster doing now" (an hour or a few). A range of days or weeks is outside its design and is what
  OOM-killed the pod (a very long window was requested on 2026-11-29).

## Guards in place

All in `kubernetes/apps/monitoring/thanos/app/helmrelease.yaml` (the manifest comment carries the same reasoning):

| Setting | Effect | Value basis |
|---|---|---|
| `--query.max-concurrent=4` (default 20) | Excess queries queue (queue time counts against the 2m `--query.timeout`) | 4 x ~66Mi leaves headroom; measured |
| `--store.limits.request-samples=30000000` | One store request over the cap fails that query instead of killing the pod | Guess, set above the computed 7d floor of ~14M |
| `--store.limits.request-series=500000` | Stops a match-everything selector | Guess; Prometheus head ~316k series (checked 2026-11-29) |
| `GOMEMLIMIT=850MiB` | The GC works harder before the 1Gi cgroup limit | 85% of the limit |
| `--log.level=debug` + `--request.logging-config` | Slow-query log (below); the matchers also feed the metrics report ([runbook-prometheus-cardinality](runbook-prometheus-cardinality.md)) | Thanos logs 2xx requests at debug only |

Limits apply per store request, not per whole query, and memory is bounded mainly by concurrency and `GOMEMLIMIT`, not by the sample
limit. Four concurrent 7d fine-step queries could still approach 1Gi. The memory limit itself stays 1Gi: raising it only lets the next
query use more.

## Finding the query that did it

The pod's own logs are lost on an OOM kill, so read the request log in Loki, ahead of time:

```logql
{namespace="monitoring", pod=~"thanos-query.*"} |= "finished call" | logfmt | http_time_ms > 1000
```

- A `finished call` line has `http_time_ms`, the path and the request id. Grafana sends queries as **POST**, so the query text is not
  logged.
- The `component=proxy` debug line beside it carries the metric matchers and `min_time`/`max_time` of each store request. That
  identifies the panel by its metric name and the range by its width.
- A query refused by `--store.limits.*` surfaces as an error on the Grafana panel (not verified against the live pod; the limits are
  new). Ask whether the panel is wrong or the limit is too tight before raising it.

## Profiling a query safely

One query at a time, against a port-forward, with `stats=all`:

```bash
kubectl -n monitoring port-forward svc/thanos-query 19090:10902
curl -s --data-urlencode 'query=<promql>' -d start=<unix> -d end=<unix> -d step=<s> -d stats=all \
  http://127.0.0.1:19090/api/v1/query_range
```

Read `data.stats.samples.totalQueryableSamples` and watch `process_resident_memory_bytes` on `/metrics` while it runs.

> **Do not fire several heavy queries at once to "simulate the dashboard".** Ten at 24h OOM-killed production Query on 2026-11-29
> (a second time that day). Test concurrency on a throwaway container with the same image, or not at all.

## When it recurs

In order of cost:

1. **Shorten the range and stop the auto-refresh** on the dashboard. A provisioned dashboard cannot be saved from the UI, so this is
   the picker and the URL (`&refresh=`). Costs nothing and is what most recurrences need.
2. Read the request log for the repeat offender and decide whether the panel or the limits are wrong.
3. **Pre-aggregate with recording rules** (revisit-register #26): one rule per heavy expression (`sum by (namespace) (rate(...))`),
   panels read ~12 series instead of ~700. Needs a forked dashboard (the stock one is chart-provisioned; disabling the chart's
   dashboards removes all of them), has no backfill, and the evaluation cost is negligible. Do it when the log shows the same panels
   repeatedly, not before.
4. Raise the memory limit last, and only with a measured peak (the sizing rule, about 2x the peak, is under *Resource Requests &
   Limits* in `.github/copilot-instructions.md`).
