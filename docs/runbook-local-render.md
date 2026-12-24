# Runbook: render and schema-check manifests locally

> **Status:** live. Reproduces what the Flux Local and Security Scan workflows do, when `helm`, `flux` and `kubeconform` are not on
> PATH (the Mac has none of them; the images below carry them). The CI side is in
> [`.github/workflows/AGENTS.md`](../.github/workflows/AGENTS.md).

The tag of the `flux-local` image is the one the workflows use (`.github/workflows/flux-local.yaml`); read it there rather than
trusting the tag below.

## Render everything, as CI does

```sh
docker run --rm -e HOME=/tmp -v "$MAIN:$MAIN" -v "$OUT:/out" -w "$MAIN" \
  ghcr.io/allenporter/flux-local:v8.4.0 \
  build all --enable-helm --output-file /out/rendered.yaml kubernetes/flux/cluster
```

- **From a git worktree this fails** with `fatal: not a git repository: .../.git/worktrees/<name>`: the worktree's `.git` file holds
  an absolute path into the main repository's gitdir. Mount the main checkout at its **own absolute path** (`-v "$MAIN:$MAIN"`)
  and set `-w` to the worktree path inside it.
- `HOME=/tmp` is required from v8.4.0 (Helm 4): without it every render dies on `mkdir /.cache: permission denied`. On older tags pass `HELM_CACHE_HOME`, `HELM_CONFIG_HOME` and `HELM_DATA_HOME` (any writable path) when the run calls `helm show values`, or it
  dies on `mkdir /.cache: permission denied`.

## Render one HelmRelease and diff it against main

Minutes instead of tens of minutes, and an unintended chart change shows up immediately:

```sh
... build hr <name> -n <ns> --path kubernetes/flux/cluster --skip-secrets --skip-crds --output-file ...
```

- `build hr` takes **no** `--enable-helm` (that flag belongs to `build all` and `test`; passing it errors).
- For the baseline: `git worktree add --detach "$SCRATCH/base-main" origin/main`, mount both `$MAIN` and `$SCRATCH` at their own
  absolute paths, use `-w "$SCRATCH/base-main"`, and `git worktree remove --force` it afterwards. `diff` the two outputs after
  filtering the `config.kubernetes.io/index` annotations.
- **Never run two renders from the same tree at once.** flux-local writes and removes a temporary
  `kubernetes/apps/kustomization.yaml`, and the two race (`remove ...kustomization.yaml: no such file or directory`).
- While a render runs, `git status` lists modified tracked `kustomization.yaml` files; they are clean once it exits. Stage explicit
  paths and never commit mid-render.
- A `TimeoutError` from `flux_local/command.py run_piped` means the machine was busy (kubeconform and other docker runs in
  parallel): rerun that one app alone.

## Fetching a chart by hand

`helm pull` or `helm template` against `oci://ghcr.io/bjw-s-labs/helm/app-template` was extremely slow from the Mac (it timed out at 300s
and finished in the background minutes later). Run it in the background from the start. When you only need to confirm that a values
key is wired up, fetch the template straight from `raw.githubusercontent.com/bjw-s-labs/helm-charts/common-<version>/...`, which is
much faster.

## Schema-check a HelmRelease field

```sh
docker run --rm -v "$PWD:/w" -w /w ghcr.io/yannh/kubeconform:latest -strict -skip Secret \
  -schema-location default \
  -schema-location 'https://kubernetes-schemas.pages.dev/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  -summary <files>
```

Leave out `-ignore-missing-schemas`: `scripts/kubeconform.sh` uses it, which skips a kind with no schema silently. Prove the check
bites with a copy holding an invalid enum value (`waitStrategy.name: bogus` is rejected).

## Before overriding a chart's `resources:`

Read the chart's defaults first. Several charts (minio's `makeBucketJob`) ship a request that a values override replaces
wholesale; see [gotchas-flux-helm](gotchas-flux-helm.md). To size from data, follow *Sizing memory from data* below, and read
`avg_over_time` as well: it separates a bursty workload
(thanos-query, about 20Mi average against a 492Mi peak) from a continuously hot one (thanos-storegateway, about 220Mi average). Requests across the repo were widely under-set relative to steady-state when this was measured (2026-08-06: thanos-storegateway
128Mi request against about 220Mi average, homepage 10Mi against about 113Mi), which under-books nodes. It was left alone in #401
because changing requests alters scheduling and eviction, not only kill behaviour; re-measure before relying on it.

## Sizing memory from data

The short form is under Resource Requests & Limits in `.github/copilot-instructions.md`.

- **Measure** working set minus active file cache, over 45 days, on the busiest replica. Cache is given back before anything is
  killed; counting it made Prometheus look like a 2.6 GiB process when it needs 1.6.
- **Request:** the percentile of the workload's [priority class](priority-classes.md) plus 10%, rounded up to 16Mi: **P99** for the critical
  classes, **P95** for `homelab-apps`, **P90** for the rest. The weekly rightsizer job uses the same percentiles, over 15, 30 and 90 days
  ([plan-rightsizing](plan-rightsizing.md), *Tiers*). With P90 everywhere, a hand-set value and the job's proposal would keep undoing each other.
- **Look at the job's last result first:** `kubectl -n monitoring logs job/<latest rightsizer job>` ends with a table of every change it would make
  or held back, and why. It covers no Postgres, control plane or Longhorn instance managers.
- **Except for bursty or mostly idle apps** (renderers, converters, editors): their P90 is that of an idle pod. Size the request
  from the working set under load, or keep the old one, and say so in the comment. A request far below real use lets other pods
  fill the node, and the app is then evicted first.
- **Limit:** keep it if it is 1.5 to 2.0 times the peak; otherwise 1.75 times the peak, rounded up to 64Mi. A lowered limit also
  stays at least 1.5 times the **working-set** peak and never below 128Mi. A container with no limit today gets none.
- **Binary size:** leave a clear margin above it (192Mi was used for 80 to 90Mi binaries). See the instructions for why.
- **Lowering a limit frees no capacity** and can only add OOM kills. Revert at the first one.
- **The repair path keeps its limits:** never lower them on `flux-operator`, the Flux controllers, `coredns`, `cilium`,
  `kube-multus-ds`, `cert-manager`'s webhook or `longhorn-manager` (their webhooks fail closed, so a killed one can block its own
  fix). The two Envoy proxies keep theirs too: all traffic into the services goes through them.
- **Never below what the process is configured to hold** (`memcached -m`, a JVM heap).
- **Update the comment beside a value you change.** A comment explaining the old number misleads the next person.
- The scheduler books one request per pod: the larger of (main containers plus native sidecars) and the largest init container.

```promql
# M: memory the kernel cannot give back
(max by (namespace, pod, container) (container_memory_working_set_bytes{container!="", container!="POD"})
 - max by (namespace, pod, container) (container_memory_total_active_file_bytes{container!="", container!="POD"}))

# W, the pod-name regex that groups restarted pods: ^(.*?)(-[a-f0-9]{6,10}-[a-z0-9]{5}|-[a-z0-9]{5}|-[0-9]+)?$
# P90 MiB per container, busiest replica (0.95 or 0.99 for the higher classes)
quantile_over_time(0.9, (max by (namespace, w, container) (label_replace(M, "w", "$1", "pod", "W")))[45d:5m]) / 1048576

# peak MiB: the larger of these two
max by (namespace, w, container) (label_replace(max_over_time(M[45d:5m]), "w", "$1", "pod", "W")) / 1048576
max by (namespace, w, container) (label_replace(
  max_over_time(container_memory_rss{container!="", container!="POD"}[45d]), "w", "$1", "pod", "W")) / 1048576

# OOM kills in the window (compare with the limit in force at the time)
max_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}[45d]) > 0
```

A server-side dry run of a whole rendered chart can fail on large CRDs (the `last-applied` annotation is too long): add
`--server-side --force-conflicts`.
