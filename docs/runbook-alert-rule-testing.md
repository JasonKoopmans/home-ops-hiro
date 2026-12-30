# Runbook: testing an alert rule, and checking what already alerts

> **Status:** live. The rules for writing an alert (shape, routing, clearing) are in
> [`kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md`](../kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md); this
> page is the long form of its *Verifying a rule* and *Listing what already alerts* sections.

CI only renders the manifest. `promtool check rules`, kubeconform and flux-local all passed a rule whose expression would have
**errored on every evaluation** in production (PR #695); only a unit test caught it. Write `promtool test rules` scenarios for any
non-trivial rule before opening the PR.

## The trap that only a unit test caught

`increase({__name__=~"a_total|b_total"}[30m])` drops the metric name, so the sibling counters of one pod share an identical label
set and evaluation fails with `vector cannot contain metrics with the same labelset`. Write one `sum by (...) (increase(m[W])) > 0`
term per counter, joined with `or`, and filter `> 0` **before** the `or`: `or` keeps the left side on a label clash, so a left-hand 0
would hide a right-hand failure.

## Recipe

There is no promtool on the Mac, but `prom/prometheus:latest` ships it.

1. Extract `.spec` from the PrometheusRule YAML and `.replace("$$", "$")` (Flux post-build does this before the operator sees it;
   the raw file fails a server dry-run with `bad character U+0024 '$'`).
2. `docker run --rm -v "$PWD:/pt" -w /pt --entrypoint promtool prom/prometheus:latest check rules rules.yml`
3. For tests, strip `annotations` from the rule copy (promtool compares annotations exactly; the labels are what matter).
4. Generate the test YAML with a script (PyYAML, `$$` to `$`, strip annotations): 1m `interval`, a cumulative helper for counter
   samples, and explicit per-minute tokens (`1`, `_`, `stale`) instead of the `1x45` shorthand, whose off-by-one is easy to get
   wrong. Cover: healthy for 12h; one blip (must **not** fire); sustained (fires at `for`, then clears); a pod replaced mid-window
   (the dead series must not alert); an eviction loop (a new pod every 30m); each `absent()` branch with the pod ready, not ready
   and gone; and two components broken giving one alert each. Evaluate each alert's pending, firing and resolved edges at explicit
   `eval_time`s.
5. **Mutation-test the suite.** Copy the rules, break one property (`for`, the window, drop `sum by`, drop `unless`, remove a
   gate, remove `keep_firing_for`), rerun, and require a failure. A generator script that rebuilds rules and tests from the
   manifests and loops the mutations makes this cheap (13 of 13 caught on both #695 and #736). A suite that cannot fail proves
   nothing. **Run mutations only after the unchanged rules pass:** against a failing suite every mutation looks caught. Committed
   examples: `scripts/plex-rules.test.py`, `scripts/keda-rules.test.py`, `scripts/disk-health-rules.test.py`,
   `scripts/pod-crash-rules.test.py`.
6. `kubectl apply --dry-run=server -f -` on the new PodMonitor, ServiceMonitor or PrometheusRule validates against the live CRDs and
   the operator's admission webhook and persists nothing (substitute `$$` first). Run it against an existing repo rule file once as
   a control, to prove the harness works.

### Backtesting on stored data

Check that the window holds the workload **as it behaves now**. A 96h backtest of the book-stack awake rule (2026-12-29) reported a
longest awake run of 16.5h; most of it was from before KEDA, when two of the apps were always on. The stack's real history was
about a day. Plot the input series first, find the change that started the current behaviour, and say how much history follows it.

### Proving routing and message text

Unit tests stop at the labels. For a change to `alertmanagerconfig.yaml`, or a new alert that depends on a route, do this without
reading the live Alertmanager Secret (it holds the bot token):

- **Route:** `amtool` cannot read the `AlertmanagerConfig` resource. Copy its route tree into a plain Alertmanager config
  (`groupBy` becomes `group_by`, each matcher becomes `name="value"` or `name=~"value"`), with receivers as name-only stubs. Then run
  `amtool config routes test --config.file=am.yml alertname=X severity=warning ...` (image `prom/alertmanager`, entrypoint `sh`),
  once on `origin/main`'s tree and once on yours, for the new alert **and** a sample of existing ones.
- **Message:** put the receiver's `message` between `{{ define "d" }}` and `{{ end }}` in a file, write the sample alerts as JSON
  (`{"alerts": [{"status": "firing", "labels": {...}, "annotations": {}, "startsAt": "..."}], "groupLabels": {...}}`), and run
  `amtool template render --template.glob=d.tmpl --template.text='{{ template "d" . }}' --template.data=data.json`.

### Test-writing traps

- **A series that ends needs a trailing `stale` marker.** Otherwise the 5-minute lookback keeps it visible and fakes an overlap.
- **An `absent()` rule is true in every test with no matching series at all**, so a test about HelmReleases showed a false
  `FluxMetricsMissing`. Give each test a sibling series.
- **`count(x == 1) > 0` and `>= 0` are the same expression**, because `count()` of an empty vector returns nothing, not 0. That
  mutation survives legitimately; mutate the gate by removing it.
- **A rate window longer than `for` makes `for` mostly decorative.** Once a burst lifts a 10m average past the threshold it stays
  there for most of the next ten minutes, so say that in the comment instead of claiming `for` filters blips.
- **Window against `for`, a reusable pattern:** `increase(x[W]) > 0` with `for` greater than W means one blip stays true for W and
  never fires, while a failure that recurs on every retry loop stays continuously true. Pick W above the retry cadence and `for`
  above W, and test both sides.
- **"This container died in the last N minutes": use the crash time, not the restart counter.** kube-state-metrics exports
  `kube_pod_container_status_last_terminated_timestamp` beside `..._last_terminated_exitcode` and `..._reason`, so
  `time() - <timestamp> < N` bounds a value that otherwise latches until the pod is replaced. `increase(restarts_total[N])` misses a
  crash before the first scrape and one that spans a kube-state-metrics restart. Init containers and native sidecars have their own
  `kube_pod_init_container_...` series; a `restartPolicy: Never` pod has none. Example: `ContainerIllegalInstruction`.

## What already alerts, and where it routes (read-only)

Needs no kubeconfig: the Grafana MCP's `grafana_api_request` (load its schema through ToolSearch first; GET only). The datasource
uids are `thanos` (default; raw 7d, then 5m and 1h tiers), `prometheus` ("Prometheus Local", 3d raw), `alertmanager`, `loki` and
`cloudwatch`. With Thanos scaled down (node maintenance), `thanos` and the Prometheus MCP server, which queries `thanos-query`,
both fail; use the `prometheus` uid.

- **Every loaded alert rule:** `/api/datasources/proxy/uid/prometheus/api/v1/rules?type=alert` with a `jq` such as
  `[.data.groups[] | .name as $g | .rules[] | {g:$g, n:.name, sev:(.labels.severity // "-"), st:.state}]`. Test for overlap with
  `select(.name|test("flux|helm";"i"))`. There are about 90 alerts, all `inactive` apart from Watchdog and whatever is genuinely
  firing, so the list doubles as a health glance.
- **Live routing:** `/api/datasources/proxy/uid/alertmanager/api/v2/alerts` with
  `[.[] | {n:.labels.alertname, recv:[.receivers[].name], inhibitedBy:.status.inhibitedBy, silencedBy:.status.silencedBy}]`.
  `monitoring/telegram/telegram-warnings` is the warning digest and `null` is a blackhole
  ([gotchas-observability](gotchas-observability.md#alert-routing)). It lists only alerts firing now, so it proves routing only for
  label shapes that are firing; for a new alert, reason from the route tree in `alertmanagerconfig.yaml`.
- **After merging a rule, verify it in prod** with the same two calls plus one query. The rules entry shows `health`, `state`,
  `duration`, `keepFiringFor` and `alerts[]` per rule (add `&rule_name[]=<Alert>` to narrow it); the Alertmanager call shows
  `receivers` for each instance; and `increase(alertmanager_notifications_failed_total{integration="telegram"}[1d])` should be 0,
  the only check that a changed notification template actually renders.

### Triage: noise or missing detection?

Run this before writing a rule for something that "was not noticed". On 2026-08-16 the Longhorn outage was fully detected and fully
delivered: 23 distinct alertnames (about 90 series) and about 200 Telegram notifications in 8 hours (one every 2.4 minutes), zero
`alertmanager_notifications_failed_total`. Three detectors already covered it (`LonghornManagerDown`, `LonghornNodeNotReady`,
`KubeDaemonSetRolloutStuck{daemonset="longhorn-manager"}`); the criticals were simply unfindable, and a fourth rule would have made
it worse. The routing fix is in `alertmanagerconfig.yaml` (its comments carry the reasoning). Against Prometheus (Thanos, or a
port-forward of `svc/kube-prometheus-stack-prometheus`):

- `ALERTS{alertname="X"}` over a range shows a rule's pending and firing history.
- `sum by (integration) (increase(alertmanager_notifications_total[1h]))` shows what was actually delivered.
- `count by (alertname) (max_over_time(ALERTS{alertstate="firing"}[8h] @ <ts>))` ranks the noise.

Two label traps to re-check before writing any matcher or inhibit rule: an inhibit target matched on alertname alone also mutes the
`critical` instances (`LonghornVolumeUnhealthy` is critical and is the one alert about real data risk), so pair a cascade rule with
`severity != critical`; and node-level alerts carry the **rule's** namespace, not the node's (`KubeNodeUnreachable` and
`NodeDiskIOSaturation` arrive as `namespace="monitoring"`), so route them by alertname prefix `(Node|KubeNode|Host|Kubelet).*`, not by
an absent namespace label. Inhibit rules are not namespace-scoped here only because `alertmanagerConfigMatcherStrategy` is `None`
(read in prometheus-operator's `amcfg.go`, which the CRD docs get wrong); reverting it silently turns a cluster-wide inhibit rule
into a no-op.

### Do not blow the context budget

The MCP `query_prometheus` range result is raw JSON: two series over 7d at a 300s step was 71 KB and overflowed the token limit (the
tool saves the overflow to a file). Prefer instant queries built on `count_over_time(<expr>[W:1m])` or `max_over_time`, aggregate
before returning, or `json.load` the saved file and print a summary. For raw (not 5m-downsampled) data, a range query with a step under
25m reads raw anyway (auto mode is step/5), but an **instant** query defaults to 5m data for anything older than about 3 days, so a
`[W:1m]` count then holds each 5m sample for five minutes. Send `max_source_resolution=0s` on
`/api/datasources/proxy/uid/thanos/api/v1/query` to get raw; keep the window inside the 7d raw retention.
