# Resource right-sizing with KRR

> **Status:** built, phase 2: runs weekly in report-only mode (2026-12-24). Code and tests are in `kubernetes/apps/monitoring/rightsizer/`; before merging a
> script change or a KRR bump, follow *Changing a script or bumping KRR*. Measurements are from 2026-12-24, read-only, KRR v1.31.3.

## Goal

Turn the one-off sizing work of the [CPU priority work](cpu-priority-history.md) into a habit that costs the owner minutes. A job in the cluster
measures weekly. Once a month it opens a few small pull requests, if any are worth making, and the owner merges or closes them. Two numbers on
a dashboard show whether it is working. Nothing to say means no message.

**Requests are right-sized; limits are padding.** A request places the pod well. A limit only has to stop a leak, and for the services that
repair the cluster it should be very generous: a Flux that cannot start cannot fix anything.

**Success:** at least one of its PRs is merged in the first three months and the app stays healthy. If three months produce nothing worth
merging, delete the job.

**Not included:** lowering any limit, CPU limits, a database, n8n, AI at runtime. Memory close to its limit and OOM kills already alert
(`prometheusrule-pod-limit-pressure.yaml`).

## Decisions

| # | Decision | State |
|---|---|---|
| 1 | KRR is the engine; our Python only orchestrates it. If it does not meet our needs, replace it | owner, 2026-12-24 |
| 2 | Settings differ by tier: more important means a higher percentile and a shorter look-back | owner |
| 3 | Platform workloads are in scope. Their cuts face a stricter test | owner |
| 4 | No limit is ever lowered. Limits on the repair path are kept very high | owner; the figures 3x and 4x are starting values |
| 5 | A PR closed without merging silences that workload for 90 days | owner |
| 6 | Tiers are the existing [priority classes](priority-classes.md). No new labels | design |
| 7 | KRR's grade is not used; two numbers of our own replace it (see *Two numbers to watch*) | owner, 2026-12-24 |
| 8 | It starts report-only. The owner sees real results before it may open a PR | owner, 2026-12-24 |
| 9 | Memory cuts start at 64 MiB, and the step is a setting | owner, 2026-12-24 |

## Tiers

| Tier | Priority classes | Memory request | CPU request | Look-back |
|---|---|---|---|---|
| critical | `system-*-critical`, `longhorn-critical`, `homelab-critical` | P99 + 10% | P99 | 15 days |
| apps | `homelab-apps` | P95 + 10% | P95 | 30 days |
| standard | everything else | P90 + 10% | P90 | 90 days |
| low | `homelab-low` | P90 + 10% | P80 | 90 days |

Memory is the working set minus active file cache, the part the kernel cannot take back. KRR's built-in strategies size memory from the
**peak**, with no option for a percentile; tuned per tier, that would have asked for 118% of `cmp-02`'s memory. So we use KRR's supported extension
point, a custom strategy: [`tiered.py`](../kubernetes/apps/monitoring/rightsizer/app/tiered.py). KRR still does discovery, pod history and
querying, and Renovate bumps it.

## The rules

They are code, in [`rules.py`](../kubernetes/apps/monitoring/rightsizer/app/rules.py), with a test on recorded cluster data. Each run measures the
tier's percentile over its own look-back, over 15 days and over 90 days.

| | Raise a request | Cut a request |
|---|---|---|
| Which windows must agree | The tier's own and the last 15 days | All of them |
| Value used | The smaller of the two | The largest of them |
| Smallest step, memory | 64 MiB and 25% | 64 MiB and 25% |
| Smallest step, CPU | 100m and 2x | 100m and 2x |
| Also | Never above the memory limit | It ran at least 336 hours in 90 days. Its 90-day peak is at most 4x the percentile (2x for critical). On the repair path, the cut is at least half |

New values round up to 16 MiB and 10m, which are also the smallest it proposes. The two memory steps are settings, see *Settings*; the rest are constants in `rules.py`.

- **Raise on recent data, cut only when everything agrees.** `n8n` shows why: 30 days say 1185 MiB because of an automation that is gone, the last 15 say
  769, and the request is 768.
- **Cuts can be made rarer.** A cut costs a restart and a review, and no node has over 60% of its memory requested. If the cuts are more trouble than they are
  worth, turn that step up first (see *Settings*).
- **The peak test** catches workloads that wait and then spike. `grafana-image-renderer` sits at 16 MiB and peaked at 564. Across 120 containers the median
  peak was 1.3x the P90 and three quarters were under 2x, so 4x separates the unusual ones. It is a setting, not a standard.
- **The hours test** covers apps that KEDA scales to zero. `audacity` ran 2 hours in 90 days.
- **Not detected:** an app that runs all the time but is never used looks small and steady. `gotenberg` was one: it never passed 9 MiB in 90 days, then used 92 to 97 as soon as it was
  woken by real requests (2026-12-24). The cut to 16 MiB this job had proposed would have been wrong; it is now held as bursty.
  Before merging a cut, ask whether the app was in use.

### Limits, on the repair path only

The repair path is what must run for a fix to land: `flux-operator` and the Flux controllers, `coredns`, `cilium` (agent, Envoy, operator), `kube-multus-ds`,
the `cert-manager` webhook, `longhorn-manager` and `spegel`. When a limit is under **3x** the 90-day peak, the job proposes raising it to **4x**. Limits do not
affect placement, so this costs nothing until something leaks. A person edits the list in `rules.py`; the job never does.

Other large services, such as Prometheus, are left out on purpose: a leak there could take its whole node down.

## Two numbers to watch

| Number | Means | 2026-12-24 |
|---|---|---|
| **Fit** | Containers whose memory request is within 64 MiB or 25% of its recommendation. Fixed, so changing a setting cannot flatter it | 85 of 102 (83%) |
| **Tight limits** | Containers whose 90-day peak is over two thirds of their limit | 5 of 97: `cert-manager-cainjector`, `n8n`, `loki-chunks-cache`, `longhorn-manager`, `recording-annotator-minio` |

`n8n` and `longhorn-manager` peaked above today's limits earlier in the window, so those two are history until shown otherwise.

**Why not KRR's grade:** it scored the cluster 60 (C), mostly for generous limits. It recommends a limit equal to the request, charges the same for too high and
too low, and counts containers without data as perfect. The Flux operator and controllers scored 0 (F) with well-sized requests, because of their 1Gi limits.

## What the job would do today

From the recorded data. The golden test asserts exactly this.

| Result | Workload |
|---|---|
| Raise memory | `kustomize-controller` 128 to 256 MiB, `thanos-compactor` 48 to 176, `longhorn-manager` 192 to 272 |
| Cut memory | `gotenberg` and `minecraft-mc-backup` 128 to 16 MiB, `spegel` and `longhorn-global-manager` 128 to 48, five Knative controllers 100 to 32 |
| Cut CPU | `minecraft` 200m to 50m |
| Hold | `loki-chunks-cache`, `n8n` (windows disagree), `cilium-agent` (repair path, under 2x), `grafana-image-renderer` and `kube-multus` (bursty) |
| Raise limit | `longhorn-manager` 512 to 2608 MiB, `cilium-agent` 1024 to 1456, `cilium-operator` 512 to 992, `spegel` 128 to 192 |

The recording predates the closer peak query. Live, that query adds a limit raise for `kube-multus` (to 352 MiB) and turns two others up: `spegel` to 224 and
`longhorn-manager` to 2672. No request proposal changed (checked 2026-12-24).

## How it runs

`monitoring/rightsizer`, an app-template CronJob with its scripts in a ConfigMap.

| Setting | Value | Why |
|---|---|---|
| Image | `docker.io/robustadev/krr`, tag `v1.31.3` | amd64 image exists. Renovate opens the bump PR but never merges it (`automerge: false` in `.renovaterc.json5`); see *Changing a script or bumping KRR* |
| Command | `python /scripts/rightsizer.py` | |
| `PYTHONPATH` | `/app` | KRR is not installed as a package; it is a folder in `/app` |
| Scripts mounted at | `/scripts`, read-only | Mounting over `/app` would hide KRR |
| Schedule | `0 5 * * 3`, `timeZone: ${TIMEZONE}` | Wednesday, away from the Saturday Renovate wave |
| Job | `Forbid`, `backoffLimit: 1`, `restartPolicy: Never`, `activeDeadlineSeconds: 1800` | Two runs in the cluster took 3 minutes 51 and 6 minutes 5 seconds. The second had more queries per container and a busy `cmp-05` (2026-12-24) |
| Resources | request 100m and 192Mi, limit 512Mi | Peak 188 MiB in the first run in the cluster (2026-12-24). One run, so still a guess |
| Pod | `priorityClassName: homelab-standard`, non-root, read-only root filesystem, `/tmp` emptyDir | |
| ConfigMap | annotation `kustomize.toolkit.fluxcd.io/substitute: disabled` | Flux would otherwise replace any `${...}` in the scripts |

### Settings

Environment variables in the HelmRelease, so a change is a one-line PR:

| Variable | Start | Meaning |
|---|---|---|
| `RIGHTSIZER_MODE` | `report` | `report` never writes to GitHub. `propose` opens PRs. Any other value counts as `report` |
| `RIGHTSIZER_MEMORY_CUT_MIB` | `"64"` | Smallest memory cut worth proposing. **Too many cuts: turn it up** |
| `RIGHTSIZER_MEMORY_RAISE_MIB` | `"64"` | Smallest memory raise worth proposing |

On the 2026-12-24 data, a cut step of 32 gives 11 memory cuts, 64 gives 9 and 128 gives none. A raise step of 128 instead of 64 drops all three raises, so turn that
one up with more care.

### Report mode

The job does everything except write to GitHub, and shows what it would have done:

- **Telegram, after every weekly run:** the two numbers, the changes it would propose, and how many it held back. This is the only mode that sends a message when
  there is nothing to propose.
- **The log** ends with the same list as a table, plus every held change with its reason.
- **To see results without waiting for Wednesday:**

  ```bash
  kubectl -n monitoring create job rightsizer-now --from=cronjob/rightsizer
  ```

Example message, from the recorded data:

```text
Rightsizer, report only. Fit 85 of 102, tight limits 5.
Would raise memory: kustomize-controller 128 to 256Mi, thanos-compactor 48 to 176Mi, longhorn-manager 192 to 272Mi
Would cut memory: gotenberg 128 to 16Mi, minecraft-mc-backup 128 to 16Mi, spegel 128 to 48Mi, longhorn-global-manager 128 to 48Mi, autoscaler 100 to 32Mi, controller 100 to 32Mi, knative-operator 100 to 32Mi, net-gateway-api-controller 100 to 32Mi, webhook 100 to 32Mi
Would cut CPU: minecraft 200m to 50m
Would raise limits: longhorn-manager, cilium-agent, cilium-operator, spegel
Held back: 5 (reasons in the log)
```

### One run

1. **Read Git.** Download `main` as a tarball from GitHub and find the markers.
2. **Measure.** Four KRR passes, one after another, each over the namespaces that hold that tier's pods:

   ```bash
   python /scripts/tiered.py tiered -p http://thanos-query.monitoring.svc.cluster.local:10902 -w 2 --cpu-min 10 --mem-min 16 \
     --timeframe-duration 10 --history_duration 2160 -f json -q --logtostderr \
     --own_hours 360 --cpu_percentile 99 --memory_percentile 99 -n monitoring -n storage   # critical; one -n per namespace
   ```

3. **Ask Thanos for the 90-day peak, hours and percentiles** of every container, matching pods by workload name. Five queries each, two at a time: the
   peak takes two, both in *Traps*.
4. **Decide**, with `rules.evaluate` and `rules.Steps.from_env`.
5. **Report.** One JSON line per container to stdout (Alloy ships it to Loki), and the two numbers to Prometheus.
6. **Report mode:** send the Telegram summary. **Propose mode:** open PRs, only when the day of the month is 1 to 7.

**Fail loudly.** Exit non-zero if a pass fails, if under 80% of a tier's running containers have data, or if GitHub or Thanos refuses. `KubeJobFailed` then alerts.
A failed run proposes nothing.

**The two numbers** go to Prometheus as plain JSON over OTLP: `POST http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090/api/v1/otlp/v1/metrics`,
gauges `rightsizer_fit_containers`, `rightsizer_rated_containers` (both by `tier`) and `rightsizer_tight_limits`. `enableOTLPReceiver` in the
Prometheus values allows it. Loki keeps only 14 days, so it cannot show a trend. Panels use `last_over_time(...[8d])`.

### Which YAML to edit

A comment directly above the `resources:` line, naming `namespace/workload/container`:

```yaml
# rightsize: monitoring/thanos-compactor/app
resources:
  requests:
    cpu: 50m
    memory: 48Mi
```

- Only the numbers after `cpu:` and `memory:` under `requests` change, plus `limits.memory` on the repair path. Everything else stays byte for byte.
- **The number in Git must equal the live request, or the job skips it and says so.** This catches a marker on the wrong block and a merge that has not rolled
  out.
- A missing number, a one-line `{...}` block, or a duplicate marker is reported and never guessed.
- No marker means report only. **Do not mark caches** (their size is configured) or blocks shared by several workloads.
- Markers work inside the Flux patches in `flux-instance`, which are text.

### Pull requests

- **One per workload**, on branch `rightsize/<namespace>-<workload>`, so two containers cost one restart. At most 3 open at a time: raises first, then by tier. Only
  branches that start with `rightsize/` count. Report mode counts the PRs it would have opened, so the fourth shows as waiting its turn.
- **An open PR is updated in place.** Reset its branch to `main` and apply the edit again.
- **State is GitHub.** `GET /repos/{owner}/{repo}/pulls?state=all&head={owner}:{branch}` still finds the PR after its branch is deleted. Closed without merging
  in the last 90 days, or merged in the last 30: skip.
- **Skip a workload that is not healthy**: any pod not Ready, or its HelmRelease not Ready.
- **Title:** `fix(<app>): raise memory request to 176Mi`. **Body:** old and new value; percentile per window, peak and hours; tier; what restarts, and that
  merging is a restart; "close to silence for 90 days, remove the marker to stop for good".
- **Telegram, in propose mode:** one message listing newly opened PRs. No new PR, no message.
- **There is no merge code.** A test asserts it.

### Access

- **Cluster:** ClusterRole with `get` and `list` on namespaces, pods, deployments, replicasets, statefulsets, daemonsets, jobs, cronjobs,
  horizontalpodautoscalers and `helmreleases.helm.toolkit.fluxcd.io`. No secrets.
- **GitHub:** a GitHub App installed on this repository only, with contents and pull requests write. **Not a personal token:** `protect-main` lets admins bypass
  it, so the owner's token could push to `main`. The App cannot, though it could merge a PR whose check passed, since no approval is required.
- **Telegram:** the existing `alertmanager-telegram-secret`, key `bot-token`; the chat id is in `alertmanagerconfig.yaml`.

## Changing a script or bumping KRR

CI only renders the manifests. It runs neither the tests nor KRR, so do both by hand:

1. **`kubernetes/apps/monitoring/rightsizer/check.sh`** runs the unit tests in the KRR image the CronJob uses. Needs Docker, no cluster.
2. **A live run, before and after the change.** All 100 tests passed on a version that gave `thanos-compactor` another tier's percentile (113 MiB instead of 166).
   Only comparing two live runs showed it: that change could only raise values, and one had fallen. So first say which way the numbers may move, then look for any that
   moved the other way.

This is why Renovate never merges the KRR image by itself: a bump can change the numbers without failing anything. KRR is pinned twice, as the image tag in
`rightsizer/app/helmrelease.yaml` and as the devcontainer tool in `mise.devcontainer.toml`, and each gets its own PR. Move both to the same tag, so that a hand run
of `krr` in the devcontainer and the job use one version.

The live run reads the cluster and Thanos through your own access, and prints the Telegram message instead of sending it. It writes nothing: the proxy refuses anything
but reads, and report mode never writes to GitHub. It takes about four minutes. Run it from the repository root, with `KUBECONFIG` set and Docker Desktop running (for
`host.docker.internal`):

```bash
out=$(mktemp -d)
cat > "$out/kubeconfig" <<'EOT'
apiVersion: v1
kind: Config
current-context: proxy
clusters: [{name: proxy, cluster: {server: "http://host.docker.internal:18001"}}]
contexts: [{name: proxy, context: {cluster: proxy, user: proxy}}]
users: [{name: proxy, user: {}}]
EOT
cat > "$out/live.py" <<'EOT'
import datetime, sys
sys.path.insert(0, "/scripts")
import propose, rightsizer
propose.send_telegram = lambda text, *_: print(text)
rightsizer.push_metrics = lambda *_: None
host = "http://host.docker.internal"
env = {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
now = datetime.datetime.now().astimezone()
rightsizer.run(env, now, rightsizer.Cluster(f"{host}:18001", "none"), thanos=f"{host}:19902")
EOT
kubectl proxy --port=18001 --accept-hosts='^host\.docker\.internal$' --reject-methods='POST,PUT,PATCH,DELETE' & proxy=$!
kubectl -n monitoring port-forward svc/thanos-query 19902:10902 & forward=$!
sleep 3
tag=$(awk '$1 == "tag:" {print $2}' kubernetes/apps/monitoring/rightsizer/app/helmrelease.yaml)
docker run --rm --memory 512m -e PYTHONPATH=/app -e PYTHONDONTWRITEBYTECODE=1 -e KUBECONFIG=/live/kubeconfig \
  -v "$out:/live:ro" -v "$PWD/kubernetes/apps/monitoring/rightsizer/app:/scripts:ro" \
  "docker.io/robustadev/krr:$tag" python /live/live.py > "$out/run.log"
kill $proxy $forward; echo "$out/run.log"
```

Do it once on `main` and once on the branch, one after the other, and compare the tables at the end of the two logs. **Check `thanos-storegateway`'s memory first:** each run
leaves it higher. A day of runs and replays took it from about 160 to 1,244 MiB of its 1,792 MiB limit, and it did not come back down within the hour (2026-12-24;
[revisit-register](revisit-register.md) #54). Do not commit a log. The run uses your rights, not the job's: after merging a
change to `rbac.yaml`, check it with `kubectl auth can-i list <resource> --as=system:serviceaccount:monitoring:rightsizer`.

## Traps

Each of these cost time on 2026-12-24.

- **KRR sees only pods from the last 32 days.** The cap is hard-coded. It reported a peak of 16 MiB for `audacity`; the real one was 218. That is why the peak and
  hours come from our own query. So do the 90-day percentiles, since 2026-12-24: KRR's said 251 MiB for `longhorn-manager`, all pods together say 439. Its own
  value is only the fallback:

  ```promql
  max_over_time(max(
      max by (pod) (container_memory_working_set_bytes{namespace="NS",pod=~"NAME-SUFFIX",container="C"})
    - max by (pod) (container_memory_total_active_file_bytes{namespace="NS",pod=~"NAME-SUFFIX",container="C"})
  )[90d:5m])
  ```

  The peak is the larger of this and the same query over `[7d:30s]` with `max_source_resolution=0s`, which reads raw data. The hours are
  `count_over_time` of the same expression over `[90d:10m]`, divided by 6 samples an hour. `SUFFIX` by kind: Deployment
  `[a-z0-9]{6,10}-[a-z0-9]{5}`, DaemonSet and Job `[a-z0-9]{5}`, StatefulSet `[0-9]+`, CronJob `[0-9]+-[a-z0-9]{5}`.
- **Never drop short-lived pods from the peak.** The renderer's 564 MiB came from a pod that lived 9 hours. The strategy ignores pods under 24 hours for the
  percentile only.
- **Peaks are a floor.** A scrape misses the spike that kills a pod. Old data is not averaged, since `max` around the metric reads 5-minute maxima, but the peak
  can still read low **when it is more than 7 days old**: on 5-minute data the query subtracts two maxima that need not coincide. `thanos-compactor` read 199 MiB
  where raw said 261; `n8n`, `loki`, `longhorn-manager` and `grafana` matched raw (7 days, checked 2026-12-24). The raw query closes the gap for the last 7 days,
  as far back as raw is sure to go. It also sees the newest days in full, where a `5m` step takes one raw sample in ten: `loki` 812 MiB instead of 613
  ([details](runbook-thanos-query-memory.md#long-window-instant-queries)).
- **Do not "fix" that by subtracting the minimum file cache.** It bounds the peak from above, but far too high: 1,438 MiB for `thanos-compactor`, 650 instead of
  314 for `grafana` (checked 2026-12-24).
- **The peak steps by `5m`, everything else by `10m`.** A `10m` step skips every other 5-minute maximum (`n8n` 655 MiB instead of 712). The hours and the
  24-hour minimum count samples, so they need `SAMPLES_PER_HOUR` to match their own step.
- **`--timeframe-duration 10` is required.** With a shorter step, Thanos answers CPU queries from raw data, which covers one to two weeks.
- **`--mem-min 16` is required.** The default floor of 100 MB inflates every small container.
- **One container appears in several tiers' results**, because KRR scans whole namespaces. Use `rules.live_pods` to keep only its own tier's.
- **KRR skips `kube-system` unless it is named.** `-n '.*'` includes it.
- **A strategy without a `description` property fails** after the whole scan. `tiered.py` has one.
- **KRR's output contains labels, annotations and the cluster name.** This repository is public: never commit raw output.
- **The image has no `tar`, `sed` or coreutils.** Use Python. For the App token, sign with the `rsa` package the image ships (tested: GitHub's key format loads
  with `rsa.PrivateKey.load_pkcs1`). It is not in a source install of KRR.
- **Merging a size change is a restart, and a restart can expose an old problem.** On 2026-12-24 `bookshelf` failed after a sizing merge, because it must run beside
  `qbittorrent`, which is parked at 0 replicas.
- **Longhorn must not be rolled back** ([gotchas-flux-helm](gotchas-flux-helm.md)). Merge its PRs by hand on a quiet day, never on a Saturday.

## Phases

| Phase | What | Who | Done when |
|---|---|---|---|
| 0 | Thanos reads 5-minute data in long queries | done | [JasonKoopmans/home-ops-hiro#1376](https://github.com/JasonKoopmans/home-ops-hiro/pull/1376) merged, flag live |
| 1 | Finish the scripts, offline | builder (Ralph loop) | Tasks 1 to 8 ticked, `check.sh` passes, owner has read the diff |
| 2 | Deploy, report-only | builder writes, owner merges | Task 9 merged. **The owner has read the results** of a first manual run and two weekly ones, tuned the settings if they were noisy, and said go. 5 containers match a query by hand |
| 3 | Turn on PRs | owner, then builder | Task 10. The first PR changes one number, passes Flux Local, and the owner decides on it |
| 4 | Dashboard, Postgres | builder | Tasks 11 and 12 |
| 5 | Review after three months | owner | Keep, tune or delete |

**Off switch:** set `RIGHTSIZER_MODE` to `report`, or `suspend: true` on the CronJob. **Undo a bad change:** revert its PR.

**By hand, any time:** the five limit raises in *What the job would do today* (none done, checked 2026-12-24; [revisit-register](revisit-register.md) #53). 2Gi is enough for `longhorn-manager`, whose high peak is over 45 days old. Cilium and
Longhorn restart on every node, so give each its own PR.

### Phase 3, owner's part

1. Create a GitHub App with contents and pull requests write, and install it on this repository only. `docs/agent-pipeline.md` describes a script that does this.
2. Fill in and encrypt `app/secret.sops.yaml` with `app-id`, `installation-id` and `private-key`. The builder commits it with placeholders and
   maps them to the variables the script reads: `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_APP_PRIVATE_KEY`.
3. Merge the change that sets `RIGHTSIZER_MODE` to `propose`.

### Phase 4, what KRR cannot see

| What | Why | Plan |
|---|---|---|
| Postgres | Its pods belong to CloudNativePG's `Cluster` kind | Feed `rules.decide` from our own queries and mark `cluster.yaml`. A merge stops writes for about 13 seconds, and the PR says so |
| Control plane | Static pods that Talos starts | Report only. Sizes live in `talos/`, which Flux does not apply |
| Longhorn instance managers | Longhorn's own kind | Report only |

## Remaining tasks

Tasks 1 to 8, the scripts, were written by a Ralph loop: a fresh agent per task, on the same prompt, in a clone without credentials. Task 9 is the deployment. The
loop's files are in Git history only as this plan's first version: `git show d50037a2:docs/plan-rightsizing.md`, section *The build, as a Ralph loop*.

- [ ] 10. The secret with placeholders, and the App's bot name beside `renovate[bot]` in `claude-code-review.yml`, so a number change does not trigger an AI review.
- [ ] 11. Grafana panels for the two numbers, in a `grafana-dashboard-*.yaml`.
- [ ] 12. Postgres, the control plane and the instance managers, as in *Phase 4*.
- [ ] 13. After the three-month review ([revisit-register](revisit-register.md) #52), retire this plan as [docs/README](README.md) (*Retiring a finished plan*) says. If the job
  stays, its rules, settings, traps and *Changing a script or bumping KRR* move to a reference doc.

## Checked against the live cluster (2026-12-24)

The finished program ran in KRR's image, as a non-root user on a read-only filesystem with 512Mi, against the live API and Thanos, with Telegram and Prometheus faked.
All four tiers had data for 100% of their running containers.

The first real run, in a pod with its own service account, took 3 minutes 51 seconds and peaked at 188 MiB. Five containers were recomputed from raw samples: all
15-day values matched, and the 90-day ones led to the fix described in *Traps*.

Its test for an unhealthy HelmRelease noticed 69 of 72 workloads. It misses `prometheus`, `alertmanager` and the Knative `operator-webhook`, whose labels do not name
their release. Do not mark those. Their pods are still checked.

## Not tested yet

- Opening a PR as a GitHub App on this repository.
