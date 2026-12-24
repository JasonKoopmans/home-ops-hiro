# Resource right-sizing with KRR

> **Status:** design, nothing built (2026-12-24). It replaces an uncommitted draft from 2026-11-23 (KRR, Postgres, a second MCP server and
> an n8n agent). Items marked **(open)** need the owner. Measurements are from 2026-12-24, read-only, using the real KRR v1.31.3.

## Goal

Turn the one-off sizing work of [plan-cpu-priority](plan-cpu-priority.md) into a steady habit that costs the owner minutes, not an hour or two
every so often. A job in the cluster measures weekly. Once a month it opens a few small pull requests, if any are worth making, and
the owner merges or closes them. Two numbers on a dashboard show whether it is working. Nothing to say means no message.

**Requests are right-sized; limits are padding.** A request places the pod well. A limit only has to stop a leak, and for the services that
repair the cluster it should be very generous: a Flux that cannot start cannot fix anything.

**Success:** the owner merges at least one of its PRs in the first three months and the app stays healthy. If three months produce nothing
worth merging, delete the job.

**Not in version 1:** lowering any limit, CPU limits, a database, n8n, AI at runtime, summary metrics. Memory close to its limit and
OOM kills already alert (`prometheusrule-pod-limit-pressure.yaml`).

## Decisions

| # | Decision | State |
|---|---|---|
| 1 | KRR is the engine; our Python only orchestrates it. If KRR does not meet our needs, replace it | decided 2026-12-24 |
| 2 | Settings differ by tier, and tiers are the existing priority classes ([priority-classes](priority-classes.md)). No new labels | decided |
| 3 | Important tiers get a higher percentile and a shorter look-back; lesser tiers and KEDA apps a longer one | decided |
| 4 | Platform workloads (Cilium, Longhorn, Flux, ingress, monitoring, Postgres) are in scope. Cuts to their requests face a stricter test | decided |
| 5 | No limit is ever lowered. On the repair path, limits are kept very high and may be raised | decided; the 4x figure is **(open)** |
| 6 | Memory requests use a percentile, through a custom KRR strategy, not the built-in peak rule | decided 2026-12-24; reasons in *Why a custom strategy* |
| 7 | A PR closed without merging silences that container for 90 days | decided 2026-12-24, as a starting point |
| 8 | Tier values in the table below | starting values, to be tuned on the report-only runs |

## Tiers

| Tier | Priority classes | Memory request | CPU request | Look-back |
|---|---|---|---|---|
| critical | `system-*-critical`, `longhorn-critical`, `homelab-critical` | P99 + 10% | P99 | 15 days |
| apps | `homelab-apps` | P95 + 10% | P95 | 30 days |
| standard | `homelab-standard`, `homelab-unclassified` | P90 + 10% | P90 | 90 days |
| low | `homelab-low` | P90 + 10% | P80 | 90 days |

Memory is the working set minus active file cache, as in [plan-cpu-priority](plan-cpu-priority.md) (*Sizing rule*). That plan's rule is
P90 + 10% over 45 days for everything; this one keeps it for the lower tiers and is more generous above. With these CPU values, requests
across the cluster would go from 7.5 to about 6.7 cores. Finish that plan's PR 11 first, or this job opens PRs for work already queued there.

## Why a custom strategy

KRR's options were read in full. The built-in strategies (`simple`, `simple_limit`) let you choose CPU percentiles, the memory buffer and
the look-back. Both size memory from the **peak** plus a buffer, and there is no option for a memory percentile.

Memory requests as a share of what each node can allocate:

| Node | Today | Built-in `simple`, tuned per tier | Custom strategy, per tier |
|---|---|---|---|
| `cmp-01` | 63% | 93% | 57% |
| `cmp-02` | 56% | **118%** | 57% |
| `cmp-03` | 27% | 43% | 25% |
| `cmp-05` | 52% | **104%** | 48% |
| `cmp-06` | 33% | 68% | 29% |

"Tuned" means buffers of 25, 20, 15 and 5% from critical to low, over the look-backs above. Custom strategies are a supported KRR extension. Ours
is one 50-line file (appendix), run by the real KRR against this cluster on 2026-12-24. KRR still does discovery, pod history, querying,
rounding, scoring and output, and Renovate bumps it.

## When the job proposes a change

All of these must hold:

1. **It is big enough.** Memory: at least 64 MiB and 25%. CPU: at least 100m and 2x.
2. **Two windows agree.** The 15-day and 90-day runs both point the same way as the tier's own run. The smallest step of the three is used, and
   it must still be big enough. This stops usage that has ended from driving a raise: `loki-chunks-cache` reads 853 MiB over 90 days and
   188 over 15.
3. **For a cut, the workload is not bursty.** The 90-day peak is at most 4x the percentile, or 2x for the critical tier.
4. **For a cut, it was really used.** See the next section.
5. The new request does not exceed the memory limit. If it would, the job reports it and changes nothing.

**Why 4x:** a request is what the scheduler sets aside, and a pod using more than it asked for is among the first evicted when a node runs
short. Across 120 containers the median peak is 1.3x the P90, three quarters are under 2.0x, and one in ten is over 3.6x. So 4x separates
ordinary workloads from the ten that mostly wait and then spike (Postgres, the image renderer, Thanos). It is read from this
cluster's data, not an industry constant, so it is a setting.

### Limits

No limit is ever lowered. Limits do not affect placement, so lowering one frees nothing and can only add OOM kills. Limits are raised in one case:

**The repair path** is what must run for a fix to land: `flux-operator` and the Flux controllers, `coredns`, `cilium` (agent, Envoy, operator),
`kube-multus-ds`, the `cert-manager` webhook, `longhorn-manager` and `spegel`. Its limits stay at **4x the 90-day peak or more**, and the job
proposes a raise when one falls below that. A person writes the list in the script; the job never adds to it.

| Now under 4x | Limit, MiB | 90-day peak, MiB | |
|---|---|---|---|
| `longhorn-manager` | 512 | 665 (258 in the last 45 days, so check the old peak before raising) | 0.8x |
| `cilium-operator` | 512 | 244 | 2.1x |
| `spegel` | 128 | 53 | 2.4x |
| `cilium-agent` | 1024 | 363 | 2.8x |
| `kube-multus` | 256 | 85 | 3.0x |
| `source-controller`, `helm-controller` | 1024 | 300, 275 | 3.4x, 3.7x |

**Why not every critical service?** A leak in something large, such as Prometheus, would then take the node's memory and its neighbours with
it. The rest are watched through the *tight limits* number below, and a person decides.

### Was it used?

Only cuts need this, and an unclear answer blocks the cut, so a mistake costs some spare memory and not an outage.

| Workload | Signal | Rule for allowing a cut |
|---|---|---|
| Any | Hours its pod existed in the last 90 days | At least 336 hours (14 days). This covers KEDA: a pod that exists only when used has its use recorded directly |
| Has a web route | Days with more than 5 requests, from Envoy (`envoy_cluster_upstream_rq_total`) | At least 5 days in 90. The marker names the route |
| Neither (operators, caches, databases) | None needed | They work all the time; the burst rule covers them |

Checked against 90 days: `audacity` ran 2 hours and `kdenlive` 22; `metube` had requests on 3 days and `freecad` on 4. None could be cut. Calls that
bypass the gateway (n8n to `gotenberg`, for example) are not counted, which errs towards no cut.

## Two numbers to watch

| Number | Means | Today |
|---|---|---|
| **Fit** | Share of containers whose memory request is within 64 MiB or 25% of its recommendation | **75%** (69 of 92): critical 43 of 54, apps 3 of 5, standard 18 of 26, low 5 of 7 |
| **Tight limits** | Containers whose 90-day peak is over two thirds of their limit | **7** of 90: `n8n`, `longhorn-manager`, `loki`, `cainjector`, `loki-chunks-cache`, `recording-annotator-minio`, `reloader` |

Fit says the requests are honest. Tight limits says nothing is about to be killed. Some of the seven are old peaks (`n8n`, `longhorn-manager`).

### Why not KRR's grade

KRR's own score was **60 (C)** with default percentiles. For each container it takes the gap between the current and the recommended value, for
requests and limits, CPU and memory. The worst of the four decides: a gap of 500 MiB or 0.5 cores costs a full point, 250 MiB or 0.25 cores
costs 0.7. **Too high and too low cost the same**, and so does a value that is set where KRR advises none, or the reverse.

- **It punishes generous limits.** KRR recommends a limit equal to the request. All 47 limits that are set and lost points were *above*
  its advice, none below. The operator and four Flux controllers alone score **0 (F)**: their requests are fine, their deliberate 1Gi limits are not.
- 39 of 150 containers have no recommendation, and KRR counts them as perfect.
- Limits dominate it. Counting requests only, the same run scores 83 (B).
- Following its advice exactly while keeping limits at 2x peak would score 87, so an A is out of reach. Higher limits lower it further.
- It judges absolute gaps, so small containers never count: 21 of 98 memory requests rated GOOD are wrong by 2x or more.

KRR's score is logged beside ours for comparison. After three months, drop it if it never moved when something real changed.

## How it runs

One weekly CronJob, `monitoring/rightsizer`, in KRR's own image, with two mounted scripts (the `configMapGenerator` pattern of `renovate-exporter`).

1. **Measure.** Run KRR once per tier row above: critical, apps and standard over all namespaces, and low over the namespaces that hold
   low-tier pods. The critical and standard runs double as the 15-day and 90-day windows. KRR leaves `kube-system` out by default, so
   include it explicitly. Run them one after another with `-w 2`, and allow two minutes each
   (estimated from a replay of KRR's queries on 2026-12-24; more workers or a higher Thanos concurrency did not look worthwhile).
2. **Decide.** Pick each container's tier from its pod's priority class and apply the rules above.
3. **Report.** Print one JSON line per container, plus one summary line with fit, tight limits and KRR's score. Alloy already ships them to Loki.
4. **Propose, on the first run of each month only.** At most 3 PRs open at a time: raises first, then by tier. One Telegram message lists new PRs;
   no new PR means no message. Anything urgent is an alert's job, not this one's.

### Which YAML to edit

A comment above the `resources:` block, like the Renovate hints:

```yaml
# rightsize: monitoring/loki/loki
resources:
```

The value is `namespace/workload/container`, with an optional `route=namespace/name`. No marker means the job reports the container and never
edits it. Only the numbers under `requests` change (and `limits.memory`, on the repair path), in place, so comments and layout survive. No AI
is involved.

### Pull requests and snoozing

- Branch `rightsize/<namespace>-<workload>-<container>`. An open PR on that branch is updated, never duplicated.
- The body has five lines: what changes, why (percentile, peak, windows), the tier, what restarts on merge, and how to snooze.
- **Closed without merging:** silent for 90 days. **Merged:** no new proposal for 30 days. **Marker removed:** never again.
- GitHub is the only state. There is no database.

### Access

- **Cluster:** a read-only ClusterRole (`get`, `list`) for namespaces, pods, deployments, replicasets, statefulsets, daemonsets, jobs, cronjobs and
  horizontalpodautoscalers. No secrets.
- **GitHub: a GitHub App on this repository only** (contents and pull requests, write), **not a personal token.** `protect-main` lets repository
  admins bypass it, so a token of the owner's could push straight to `main`. An App cannot, but it can merge a PR whose check
  passed, because no approval is required. The script has no merge code, and a test asserts it.
- **Telegram:** the existing bot token.

### What KRR cannot see

KRR finds workloads by listing a fixed set of Kubernetes kinds (Deployment, StatefulSet, DaemonSet, CronJob and a few others). Three things here
are none of those:

| What | Why it is missed | What the job does |
|---|---|---|
| Postgres | Its pods belong to CloudNativePG's own `Cluster` kind | **Full treatment, PRs included.** The script measures it with the strategy's own queries, and the marker goes in `cluster.yaml`. A merge restarts Postgres (about 13 seconds without writes), and the PR says so |
| Control plane | Static pods that Talos starts, with no workload behind them | **Report only.** Their sizes live in `talos/`, which Flux does not apply, so merging a PR would leave Git ahead of the nodes |
| Longhorn instance managers | Pods of Longhorn's own kind, sized by a Longhorn setting | Report only |

Support for `Cluster` in KRR itself would be worth an upstream request; it already has the same for Strimzi's Kafka pods.

## KRR and Thanos traps

- **Without a Thanos flag, KRR silently reads about 15 days whatever it is asked for.** `thanos-query` needs
  `--query.instant.default.max_source_resolution=5m`
  ([JasonKoopmans/home-ops-hiro#1376](https://github.com/JasonKoopmans/home-ops-hiro/pull/1376), open on 2026-12-24). Do no real run before it merges.
  Side effect: on data older than about 3 days, `count_over_time` counts 5-minute samples. The PR lists what was checked.
- **Pass `--timeframe-duration 10`.** KRR's default step is 1.25 minutes, and Thanos keeps `rate()` windows under 10 minutes on raw data, so CPU
  would still cover only about 15 days even with the flag.
- **Pass `--mem-min 16`.** The default floor of 100 MB would inflate every small container.
- **KRR looks up pods from the last 32 days only.** The cap is hard-coded since 2023 with the comment "Prometheus limit, the max can be
  32 days"; Prometheus has no such limit, AWS's managed one does. It can follow restarts, through pod ownership records, but a Deployment's
  replaced pods older than 32 days drop out. StatefulSets keep their pod names and are unaffected. So for a Deployment that Renovate
  bumps often, "90 days" means nearer 32. Worth an upstream PR.
- **KRR takes the worst pod, however short-lived.** A brief pod can set the result: with the 30-day settings `n8n` came out at 1185 MiB,
  against 787 over 15 days. The strategy must ignore pods holding under 5% of the samples (task 2).
- **A custom strategy needs a `description` property.** KRR's own example has none, and KRR then fails after the whole scan.

## Phases

| Phase | What | Who | Done when |
|---|---|---|---|
| 0 | Thanos flag: [JasonKoopmans/home-ops-hiro#1376](https://github.com/JasonKoopmans/home-ops-hiro/pull/1376), open on 2026-12-24. No other tuning was needed | agent, owner merges | A plain `count_over_time((max(container_memory_working_set_bytes{namespace="monitoring",container="loki"}))[90d:1h])` returns over 2,000, not about 370 |
| 1 | Scripts and tests, offline | Ralph loop | Every task below is ticked and `check.sh` passes |
| 2 | Manifests, report-only; markers on 10 containers; one PR by hand for the repair-path limits above | Ralph loop writes, owner merges | Two weekly runs finish and the report matches a hand check of 5 containers |
| 3 | GitHub App, Telegram secret, PRs on | owner creates the secrets | The first PR changes one number, passes Flux Local, and the owner decides on it |
| 4 | Grafana panel for the two numbers | agent | It shows both, with KRR's score beside them. Loki keeps 14 days, so a weekly run always has a value but no long history |
| 5 | Review after three months | owner | Keep, tune or delete |

## Phase 1 as a Ralph loop

The loop restarts a fresh agent on the same prompt. Each pass does one task, proves it with tests, commits and exits. Files hold the memory,
not the conversation. It suits this phase because everything can be checked offline.

**Boundaries**

- Run it in a **fresh clone with no `kubeconfig`, `age.key` or cloud credentials**. The devcontainer mounts all of these, so do not run it there.
- It works on a branch and never pushes. The owner reads the diff.
- **It may not edit `tests/golden/` or `check.sh`.** Those are the referee. `check.sh` fails if either differs from the first commit.
- Stop after 25 passes, or when two passes in a row tick nothing.

**Before the loop (a person or supervised agent):** record the four KRR JSON outputs as fixtures. **Strip labels, annotations and the cluster
name**: this repository is public and they may contain the domain. Write the golden list of expected decisions by hand, and `check.sh`.

```bash
for i in $(seq 1 25); do
  claude -p "$(cat PROMPT.md)" --permission-mode acceptEdits --allowedTools "Bash(./check.sh)" "Bash(git add:*)" "Bash(git commit:*)" --max-budget-usd 3
  grep -q '^- \[ \]' TASKS.md || break
done
```

`PROMPT.md`:

```text
Read docs/plan-rightsizing.md and TASKS.md. Pick the first unticked task. Do only that task.
Write its tests first, then the code. Run ./check.sh. If it fails, fix your code, never the check.
When it passes, tick the task, add one line of anything the next pass must know under "Notes", commit, and stop.
If the task cannot be done as written, write why under "Blocked", commit, and stop.
Do not edit tests/golden/ or check.sh. Do not add dependencies beyond what the KRR image ships.
```

`TASKS.md`:

- [ ] 1. `tiered.py` from the appendix loads in KRR v1.31.3, and `tiered --help` lists its four settings.
- [ ] 2. It ignores pods holding under 5% of a container's samples. Test: one long pod and one short spike.
- [ ] 3. `rightsizer.py measure` builds the four KRR commands and parses their JSON. A failed or empty run exits non-zero.
- [ ] 4. `decide`: tier from priority class, then rules 1, 2, 3 and 5. The output equals the golden list.
- [ ] 5. `decide`: the used-enough rule, from recorded Thanos answers. Missing data blocks a cut and never a raise.
- [ ] 6. `edit`: change only the numbers under a marked `requests`. Test on copies of the `loki`, `n8n` and `kube-prometheus-stack` HelmReleases:
      the diff is only the changed lines. A missing, duplicated or malformed marker is reported, never guessed.
- [ ] 7. `report`: JSON lines, fit and tight limits. The fixtures give 69 of 92.
- [ ] 8. `propose`, against a fake GitHub: update instead of duplicate, 90-day snooze, 30-day rest after a merge, at most 3 open. No merge call exists.
- [ ] 9. `--report` is the default. Opening PRs needs an explicit `--propose`, and only acts on the first run of a month.
- [ ] 10. Limits: raise to 4x the 90-day peak on the repair path only. A test asserts that no code path lowers a limit.
- [ ] 11. Extra targets: Postgres through the strategy's queries, with PRs; the control plane and instance managers, report only.
- [ ] 12. Manifests for phase 2, per `docs/runbook-add-app.md`: CronJob, ClusterRole, `priorityClassName: homelab-standard`, a memory limit marked as
      a guess. `kustomize build` passes.

**Expected decisions on the 2026-12-24 data** (memory, MiB). This is the starting point for the golden list; check it by hand first.

| Decision | Containers |
|---|---|
| Raise | `cloudbeaver` 256 to 353 |
| Cut | `cilium-agent` 512 to 368, `freshrss` 256 to 141, `mcp-playwright` 192 to 87, `minecraft-mc-backup` 128 to 16, `coredns` 128 to 26, `metrics-server` 128 to 58, `spegel` 128 to 31, `longhorn-global-manager` 128 to 44, four Knative controllers from 100 to 20-30 |
| Held: windows disagree, or the smaller step is too small | `thanos-query`, `thanos-compactor`, `loki-chunks-cache`, `kustomize-controller`, `longhorn-manager`, `n8n`, `recording-annotator-app`, `grafana-image-renderer`, `knative-operator` |
| Held: bursty | `kube-multus` (peak 79 against 25) |

The used-enough rule was not applied to this list, and the `kube-system` rows had only the 15-day run. PR 11 of the other plan will clear many of the
cuts. Regenerate the fixtures after it merges.

## Not verified

- The 4x limit rule and the Postgres measurement have not been run as code; their figures come from separate queries on 2026-12-24.
- KRR's published image has not been pulled or run here. Phase 1 can use a source install; phase 2 needs the image.
- Whether `-n '.*'` includes `kube-system` in one run, as KRR's source suggests.
- The strategy ran through a relay that added the Thanos option to each query, not with the flag set on `thanos-query`.
- Signing GitHub App tokens with the image's own `rsa` package.

## Appendix: the strategy, as run on 2026-12-24

```python
import pydantic as pd, numpy as np
import robusta_krr
from robusta_krr.api.models import K8sObjectData, MetricsPodData, ResourceRecommendation, ResourceType, RunResult
from robusta_krr.api.strategies import BaseStrategy, StrategySettings
from robusta_krr.core.integrations.prometheus.metrics import PercentileCPULoader, PrometheusMetric, MemoryAmountLoader

# What the kernel cannot reclaim: working set minus active file cache.
MEM = """(max(container_memory_working_set_bytes{{{s}}}) by (container, pod, job)
          - max(container_memory_total_active_file_bytes{{{s}}}) by (container, pod, job))[{d}:{st}]"""

def _sel(o):
    return f'namespace="{o.namespace}",pod=~"{"|".join(p.name for p in o.pods)}",container="{o.container}"'

def PercentileMemoryLoader(p):
    class PercentileMemoryLoader(PrometheusMetric):
        def get_query(self, object, duration, step):
            return f"quantile_over_time({p/100}, {MEM.format(s=_sel(object), d=duration, st=step)})"
    return PercentileMemoryLoader

class PeakMemoryLoader(PrometheusMetric):
    def get_query(self, object, duration, step):
        return f"max_over_time({MEM.format(s=_sel(object), d=duration, st=step)})"

class TieredStrategySettings(StrategySettings):
    cpu_percentile: float = pd.Field(95, gt=0, le=100, description="CPU request percentile.")
    memory_percentile: float = pd.Field(90, gt=0, le=100, description="Memory request percentile.")
    memory_buffer_percentage: float = pd.Field(10, ge=0, description="Buffer on the memory request.")
    limit_multiple: float = pd.Field(1.75, ge=1, description="Memory limit as a multiple of the peak.")

class TieredStrategy(BaseStrategy[TieredStrategySettings]):
    """Percentile memory request, peak-based limit."""
    display_name = "tiered"
    @property
    def description(self):  # KRR raises NotImplementedError after the whole scan without this
        return f"tiered: {self.settings}"
    @property
    def metrics(self):
        s = self.settings
        return [PercentileCPULoader(s.cpu_percentile), PercentileMemoryLoader(s.memory_percentile), PeakMemoryLoader, MemoryAmountLoader]
    def run(self, h: MetricsPodData, o: K8sObjectData) -> RunResult:
        top = lambda n: max((v[:, 1].max() for v in h[n].values()), default=None)
        cpu, mem, peak = top("PercentileCPULoader"), top("PercentileMemoryLoader"), top("PeakMemoryLoader")
        no = ResourceRecommendation.undefined(info="No data")
        return {
            ResourceType.CPU: no if cpu is None else ResourceRecommendation(request=cpu, limit=None),
            ResourceType.Memory: no if mem is None else ResourceRecommendation(
                request=mem * (1 + self.settings.memory_buffer_percentage / 100), limit=peak * self.settings.limit_multiple),
        }

if __name__ == "__main__":
    robusta_krr.run()
```
