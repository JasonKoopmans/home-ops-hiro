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
- Instant queries have no step, so they use `--query.instant.default.max_source_resolution=5m` instead (*Long-window instant queries*
  below). On small per-container queries it lowered memory and response size, because raw samples are ten times as many.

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
| `GOMEMLIMIT=850MiB` | The GC works harder well before the cgroup limit | 85% of the 1Gi limit at the time; not changed when the limit rose to 1792Mi |
| `--log.level=debug` + `--request.logging-config` | Slow-query log (below); the matchers also feed the metrics report ([runbook-prometheus-cardinality](runbook-prometheus-cardinality.md)) | Thanos logs 2xx requests at debug only |

Limits apply per store request, not per whole query, and memory is bounded mainly by concurrency and `GOMEMLIMIT`, not by the sample
limit. Four concurrent 7d fine-step queries could still approach 1Gi. The memory limit is 1792Mi (checked 2026-12-24), 1.75 times the
1Gi at which the pod was OOM-killed. It is headroom, not a guard: a larger limit only lets the next query use more.

## Long-window instant queries

`--query.instant.default.max_source_resolution=5m` lets an instant query without `max_source_resolution` read the 5m tier. Before it,
the default was raw only, so a 90d subquery returned one to two weeks with no error or warning. An explicit parameter still wins: send
`0s` for raw. 5m is a ceiling, not a switch (v0.42.5 source, and compared through a local Query with the flag, checked 2026-12-24):

- **Recent data stays raw.** The sidecar serves raw, and the Store Gateway fills whatever has no 5m block yet from raw. Results at 2
  and 3 days old were identical with and without the flag.
- **`rate()`, `increase()`, `irate()`, `delta()`, `deriv()` and the like never go blank because of it.** Query lowers the ceiling to half
  the function's window, so `[5m]` reads raw and `[10m]` is the shortest window that reads 5m data. The reverse trap: a 90d subquery over
  `rate(x[5m])` still returns only what raw covers. Use `rate(x[10m])` or wider for long history.
- **Other `*_over_time` functions have no such cap.** On data older than about 3 days `count_over_time(x[1h])` counts 12 samples
  instead of about 120 per series, and `max_over_time(x[2m])` can return nothing. Use a window of 5m or more, or send `0s`.
- **The function around the metric picks which 5m value you get.** A 5m block keeps the minimum, maximum, sum and count of each window.
  `max(x)` and `max_over_time(x[..])` read the maximum, `min` the minimum, and `sum(x)`, `avg(x)` or a bare `x` the average. One
  `thanos-compactor` peak read 1,351 MiB through `max()` and 480 through `sum()`; raw said 1,351. For a peak, put `max` directly around
  the metric. A percentile over `max(x)` is then a percentile of 5-minute maxima, slightly high: up to 7% on five workloads.
- **For a peak, step the subquery by 5m.** `[90d:10m]` skips every other 5m value: over 7 days `n8n` read 655 MiB instead of 712 and
  `loki` 346 instead of 363. The 10-minute minimum is for the `rate()` window, not for the step of a memory query.
- **A difference of two metrics can still read low.** Working set minus active file cache subtracts the two maxima of each 5 minutes, which
  need not have happened together: `thanos-compactor` read 199 MiB where raw said 261. For the last 7 days, send `0s` and compare.

**How far back raw goes is not fixed.** Retention is 7 days, but it counts from a block's *newest* sample, so a compacted block keeps its
old days until all of it has aged out, and the Store Gateway serves it for one more day. That gives about 8 to 16 days, dropping by a week
or more at once when such a block goes (worked out from the retention code and one block marked for deletion, checked 2026-12-24). A sudden
drop is not data loss, and only the last 7 days are safe to rely on.

Check that the flag is live (over 2,000 is right, a few hundred means raw only):

```promql
count_over_time((max(container_memory_working_set_bytes{namespace="monitoring",container="loki"}))[90d:1h])
```

### Batch jobs (KRR)

KRR sends about seven small instant queries per container: three to find its pods, four over the full window. Its CPU step must be 10
minutes (`--timeframe-duration 10`) for the reason above. Replayed from a Mac port-forward, 53 containers, `[90d:600s]` (checked
2026-12-24; a replay of KRR's queries, not KRR itself):

| Parallel queries | Resolution | Wall time | Query RSS peak |
|---|---|---|---|
| 1 | 5m | 26.5s | 94Mi |
| 2 | raw only | 27.5s | 153Mi |
| 2 | 5m | 17.8s | 98Mi |
| 4 | 5m | 14.8s | 117Mi |

Use `-w 2`, and run passes one after another. Four workers save about 3s here and take every `--query.max-concurrent` slot, so
dashboards queue behind the job. Nothing else was worth changing: time spent waiting for a slot was zero, so a higher
`--query.max-concurrent` gains nothing; a repeated run was no faster (chunks are not cached), so a cache would only help repeated
reads, which a weekly job does not do; and about a third of the single-worker time was outside the server (port-forward, transfer and
JSON parsing), which is the most that running in the cluster could save.

The job itself is `monitoring/rightsizer` ([plan-rightsizing](plan-rightsizing.md)). Its first two runs in the cluster, four KRR passes and
its own queries, took 3m51s and 6m05s (2026-12-24). The cost shows on `thanos-storegateway`, not on Query: its memory rises with each run and stays
up ([revisit-register](revisit-register.md) #54).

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

### Testing a Query flag before merging it

Thanos Query keeps no state, so a local container with the new flag can read the live stores. Nothing in the cluster changes, and a query
that is too big kills the container, not production. The Store Gateway and Prometheus still do the reading, so keep the queries small. Needs
Docker Desktop (for `host.docker.internal`); use the image tag and the args from the HelmRelease.

```bash
kubectl -n monitoring port-forward svc/thanos-storegateway 19092:10901 &
kubectl -n monitoring port-forward pod/prometheus-kube-prometheus-stack-prometheus-0 19093:10901 &
docker run -d --rm --name thanos-flagtest -p 127.0.0.1:19095:10902 quay.io/thanos/thanos:v0.42.5 query \
  --http-address=0.0.0.0:10902 --query.replica-label=prometheus_replica --query.max-concurrent=4 \
  --endpoint=host.docker.internal:19092 --endpoint=host.docker.internal:19093 \
  --query.auto-downsampling <the flag to test>
curl -s http://127.0.0.1:19095/api/v1/stores   # a sidecar and a store, both with lastError null
curl -s --data-urlencode 'query=<promql>' http://127.0.0.1:19095/api/v1/query
docker stop thanos-flagtest; kill %1 %2
```

Send the same query to the live Query for the "before" value.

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
