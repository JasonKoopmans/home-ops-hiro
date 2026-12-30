# Alerting rules and dashboards (kube-prometheus-stack)

> Area rules for the PrometheusRules and Grafana dashboards in this directory. Repo-wide rules are in `.github/copilot-instructions.md`.

Alert rules live with the Prometheus stack, not with the app they watch: `kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-<area>.yaml`, listed in that directory's `kustomization.yaml`. Copy a recent one (`prometheusrule-flux.yaml`, `prometheusrule-thanos.yaml`).

- **Shape.** `metadata.namespace: monitoring`, label `release: kube-prometheus-stack`, groups named `<area>.rules`, a `severity` of `warning` or `critical` on every alert, and `$$` for every `$` in annotation templates (Flux post-build substitution turns it into one).
- **Look before adding.** The gap here has been alert noise, not missing detection. List what already alerts, and where it routes, before writing a rule (the read-only recipe is under *Listing what already alerts* below).
- **An alert must be able to clear on its own.** Key it on the current state, never on an object merely existing: `kube_job_failed` latches until the Job is deleted, so use the age of the last success instead, and add a `...NeverSucceeded` twin where the metric is absent until the first success. When a scrape gap or an exporter restart must not resolve and re-fire a long-running alert, use `keep_firing_for` (spelled that way in this CRD, unlike `for`). The TTL, recency-bound and never-succeeded details, and why `failedJobsHistory` alone latches, are in [`docs/gotchas-observability.md`](../../../../docs/gotchas-observability.md#alerts-that-cannot-clear-on-their-own).
- **Keep the `for:` clock stable.** It is tracked per label set, so aggregate away labels that change while the fault persists (`revision`, `reason`, `pod`, `instance`); otherwise every flip restarts it. Around a windowed `rate()`, use `sum by`, not `max by`: after an exporter rollout the old and new pod each cover only part of the window.
- **Add a `...MetricsMissing` detector** when a group of rules depends on one exporter or scrape. A vanished series makes every rule evaluate empty, which looks exactly like healthy.
- **Routing** is `alertmanagerconfig.yaml`. Criticals get one message per alertname and repeat hourly; warnings collapse into a digest per namespace (alert names starting `Node`, `KubeNode`, `Host` or `Kubelet` keep their own message). A digest line prints only `job_name`, `pod`, `node`, `instance`, `workflow_name` or `name`, so a warning must carry one of those to be identifiable, and Telegram caps a message at 4096 characters, so a rule that can fire dozens of instances at once should aggregate. An alert with no `namespace` label lands in the single namespace-less digest. Inhibit rules mute symptoms only, never a signal that can be the root cause.
  A warning that needs its own cadence gets its own child route above the general warning one (`BookStackAwakeTooLong`, every 24h).
  Host maintenance alerts opt in with the label `maintenance: "true"` (the first child route, repeat every 72h); triage is in
  [`docs/runbook-host-updates.md`](../../../../docs/runbook-host-updates.md).
  The digest prints no description, so what to do must be findable from the alert name. Proving a route and a rendered message:
  [`docs/runbook-alert-rule-testing.md`](../../../../docs/runbook-alert-rule-testing.md) (*Proving routing and message text*).
- **Test the behavior, not just the render.** CI only builds the manifests. Run `promtool check rules` and `promtool test rules` (steps under *Verifying a rule* below), check the live CRD and operator accept the rule with `kubectl apply --dry-run=server`, and backtest the expression on raw Thanos data. Ask for raw resolution explicitly (`max_source_resolution=0s` on the datasource-proxy API) and stay inside the 7-day raw retention: with auto-downsampling the querier reads 5-minute blocks from a 25-minute step and 1-hour blocks from 5 hours, and one scrape blip then looks like five minutes of continuous state. To measure how long a condition held, count it with a subquery at the rule's evaluation interval (`count_over_time(<expr>[30m:30s])`) instead of reading a coarse range query, which can step over a short recovery.
- **After merge, check it in prod:** the rule's `health` and `state` in the Prometheus rules API, the receiver of each firing instance in Alertmanager, and `alertmanager_notifications_failed_total` if you changed a notification template.
- Triage for the Flux alerts: `docs/runbook-flux-not-ready.md`. For a node's system disk (`NodeSystemDiskWriteLatencyHigh`, and the etcd fsync alerts that read the same disk): `docs/runbook-node-disk-slow.md`.

## Verifying a rule

**Alert rules (`prometheusrule-*.yaml`)** — steps 1–4 never evaluate an expression. Extract `.spec`, replace `$$` with `$`, and run promtool from the `prom/prometheus` image (there is none on PATH): `docker run --rm -v "$PWD:/w" -w /w --entrypoint /bin/promtool prom/prometheus:latest check rules rules.yml`, then `test rules tests.yml` with synthetic series (explicit per-minute values, a `stale` marker where a series ends) and break the rule on purpose to confirm the suite fails. Confirm the live CRD and operator webhook accept it with `kubectl apply --dry-run=server -f -` (persists nothing). The rules above apply. The full recipe, the `increase({__name__=~...})` trap that only a unit test caught, mutation testing and the test-writing traps are in [`docs/runbook-alert-rule-testing.md`](../../../../docs/runbook-alert-rule-testing.md).

## Listing what already alerts

**What already alerts, and where it routes,** needs no cluster credentials through the Grafana MCP (`grafana_api_request`, GET only): `/api/datasources/proxy/uid/prometheus/api/v1/rules?type=alert` lists every loaded rule with its state, and `/api/datasources/proxy/uid/alertmanager/api/v2/alerts` lists firing alerts with their `receivers` (`.../telegram-warnings` is the digest, `null` is a blackhole). Datasource uids: `thanos` (default; raw 7d, then 5m/1h), `prometheus` (3d), `alertmanager`. Range queries through the MCP return raw JSON and can exceed the token limit, so prefer instant queries built on `count_over_time` / `max_over_time`.

The `jq` filters, the three post-merge checks and how to read raw (not downsampled) Thanos data are in the same runbook, [`docs/runbook-alert-rule-testing.md`](../../../../docs/runbook-alert-rule-testing.md).

## Dashboards

A dashboard is a ConfigMap, `grafana-dashboard-<name>.yaml`, with the label `grafana_dashboard: "1"`. Flux substitutes
variables here, so write `$$` for every `$` in the JSON.

- **`$__rate_interval` draws nothing for series that hosts outside the cluster push.** Alloy sends them once a minute, but
  the `thanos` datasource sets no `timeInterval`, so Grafana assumes a 15s scrape and the window is about 1m at short time
  ranges, which holds one sample (checked 2026-12-28: `rate(...[1m])` returns no series, `[5m]` does). Use a fixed `[5m]` for
  `platform=~"plex|nas|proxmox"` series. The panel only says "no data", so it reads as a broken collector.
- **A silent collector can read as a real state.** A fallback such as `or 0 * node_uname_info{...}` showed a host as
  "standby" while its state was unknown. Base a zero on the collector being current
  (`time() - <collector>_last_success_timestamp_seconds < 900`), so that silence gives the `noValue` text. Test such a panel's
  failure states with promtool: `scripts/plex-rules.test.py` reads the query out of the dashboard (`panel_query`).
- **A state timeline with thresholds ignores the text and colours of value mappings.** It labels bars with the threshold
  range (`-∞+`) and paints them the threshold colour, so an "up" strip can show red (seen 2026-12-29). Set
  `color: {mode: "fixed"}`, leave `thresholds` out, and let the mappings give text and colour.
- **This Grafana has no image renderer**, so a panel cannot be exported as a picture (`get_panel_image` returns HTTP 500,
  checked 2026-12-28). Preview before the PR with a throwaway Grafana against live data:
  1. Put the dashboard JSON (the `data` value, with `$$` turned back into `$`) in `dash/`, and in `prov/` a
     `datasources/*.yaml` with uids `thanos` and `loki` pointing at the in-house `prometheus.` and `loki.` hostnames, plus a
     `dashboards/*.yaml` file provider with `path: /dash`.
  2. `docker run -d --name dash-preview -p 127.0.0.1:3999:3000 -e GF_AUTH_ANONYMOUS_ENABLED=true -v "$PWD/prov:/etc/grafana/provisioning:ro" -v "$PWD/dash:/dash:ro" grafana/grafana`
  3. Open `http://localhost:3999/d/<uid>`, or screenshot it with a headless browser on the same machine.
  4. `docker rm -f dash-preview`.

## Trimming metrics

After upgrading this chart, or when a query comes back empty, read [`docs/runbook-prometheus-cardinality.md`](../../../../docs/runbook-prometheus-cardinality.md): upgrades add metric names, and drop rules (most are in this directory's `helmrelease.yaml`) remove the large unread ones.
