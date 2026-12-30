# Ephemeral apps: KEDA scale-to-zero

Several apps in `kubernetes/apps/default/` are utilities used occasionally, not
continuously — audacity and freecad each hold a pod 24/7 for a few hours of actual
use a month (openreel was the third, removed 2026-12-20). This document records how
they are made to sleep, why the mechanism is not a GitOps violation, and what it
deliberately does not cover.

---

## The split: policy in Git, replica count at runtime

An earlier attempt at this problem was a `task app:ephemeral:spinup` / `:spindown`
pair that rewrote `helmrelease.yaml` and pushed a commit on every toggle. That was
rejected: **a git commit per on/off flip is exactly the churn worth avoiding.**

The design that replaces it draws the line differently:

- **Policy lives in Git**, like everything else here — which apps participate, the
  idle timeout, min/max replicas, the routing. All of it is in the manifests.
- **The live replica count is a runtime concern a controller owns.** Nobody
  considers an HPA-driven replica count drift; this is the same category. Flux
  itself has the same shape in `spec.suspend` — an intentional operational toggle,
  not something Flux fights back.

KEDA never touches a git-sourced spec field. It scales the Deployment, which no
manifest here pins a `replicas:` value on.

## Mechanism

Two pieces, both in the `keda` namespace group:

| Piece | What it does |
|---|---|
| `keda-core` (chart `keda`) | The autoscaler itself — CRDs, operator, external-metrics APIServer, admission webhooks |
| `keda-http-add-on` (chart **`keda-add-ons-http`**) | The HTTP-triggered half: an **interceptor** that holds an inbound request, scales the workload 0→1, then proxies to it |

Request path for a participating app:

```
browser → envoy-internal Gateway → HTTPRoute (in `default`)
        → keda-add-ons-http-interceptor-proxy.keda:8080     ← cross-namespace backendRef
        → [holds request, scales Deployment 0→1, waits for ready]
        → the app's own Service
```

The interceptor matches on the `Host` header, which Envoy passes through unchanged.
Each app declares an `HTTPScaledObject` naming its own Deployment and Service (the book
download stack declares `InterceptorRoute`s instead, *below*); the
interceptor learns the hostname→Service mapping from that CR.

The cross-namespace `backendRef` requires a Gateway API **`ReferenceGrant`**
(`kubernetes/apps/keda/keda-http-add-on/app/referencegrant.yaml`), scoped to
`HTTPRoute` in `default` → the one interceptor Service by name. This is the first
ReferenceGrant in this cluster; extending it to another namespace is one more entry
in `spec.from`.

### Chart naming gotcha

The upstream chart is **`keda-add-ons-http`**, not `http-add-on` — published sources
disagree. The Flux HelmRelease is named `keda-http-add-on` after its app directory,
which is safe: the chart's Service names are **hardcoded, not release-name-prefixed**,
so the proxy Service is `keda-add-ons-http-interceptor-proxy` regardless of the
release name. Verified by templating the chart under both names.

### `HTTPScaledObject` field names

The obvious guesses are wrong in two places. From the shipped CRD:

- The idle timeout is **`spec.scaledownPeriod`**, *not* `cooldownPeriod`.
- **`spec.scaleTargetRef` is one object carrying both** the Deployment (`name`) and
  the Service (`service`, required), plus `port` **XOR** `portName` — CEL-validated,
  so setting both is rejected.
- `spec.timeouts.conditionWait` is the per-app cold-start hold; it overrides the
  interceptor's global `KEDA_HTTP_READINESS_TIMEOUT`.
- `spec.scalingMetric.concurrency` scales on **in-flight request count**;
  `requestRate` scales on rate over a window. The distinction matters — see freecad
  below.

### `HTTPScaledObject` is going away

The add-on's changelog lists its removal under *Unreleased*, with `InterceptorRoute` as the replacement
([kedacore/http-add-on#1596](https://github.com/kedacore/http-add-on/issues/1596)). 0.16.1, the latest release, still has it
(checked 2026-12-29); this cluster runs 0.15.0. Renovate never auto-merges the add-on, so its PR is where to catch this.

Six apps use it: audacity, gotenberg, kroki, metube, rsvp-reader and tika-ner. **Move them before merging the release that removes
it**, or they lose their route in the interceptor and their pages stop working. The book stack is the pattern to copy (*The book
download stack*, below). Plan for these, none of them tried on a live app yet:

- An `InterceptorRoute` only routes. Each app also needs its own `ScaledObject`, which the add-on creates today (metube already has one).
- The add-on has an annotation for the handover, `httpscaledobject.keda.sh/orphan-scaledobject`, which keeps the `ScaledObject` it
  created when the `HTTPScaledObject` goes. Read its documentation first.
- Consider `scalingMetric.requestRate` beside `concurrency`: requests shorter than the 500ms sampling may not reset the idle clock
  (read in the source, not observed).
- `gotenberg-wake` depends on the hostnames listed in the `HTTPScaledObject`; carry every spelling over.

## Why not Knative

Knative Serving already runs in this cluster (`serverless/`), so it was the obvious
candidate and was reality-checked rather than assumed. It was ruled out on four
independent counts, any one of which would be disqualifying:

- **No sidecar start-ordering or cross-container readiness aggregation** (open
  upstream issue). qBittorrent's gluetun→app→caddy ordering would hit this directly.
- **Only ReadWriteMany PVCs are considered safe by its own maintainers.** A single
  RWO volume held cleanly across scale cycles is unsupported — which is exactly what
  audacity and freecad have.
- **Hard-blocked on non-HTTP traffic.** Raw TCP/SMB is an open, unresolved feature
  request, ruling out qBittorrent / scanner-files / Minecraft regardless.
- **No `strategy: Recreate` equivalent** — every revision gets a fresh Deployment,
  fighting the "never two pods at once" intent two apps here rely on.

These are limits of Knative, not of KEDA, which scales the ordinary Deployment. qBittorrent is on KEDA: see
*The book download stack*.

Schedule-only tools (kube-downscaler, kube-green) handle policy windows well but have
no request-triggered wake, which does not fit "I want to open FreeCAD right now."
Other request-triggered projects are archived (original Osiris), alpha
(zero-pod-autoscaler), or newer with less track record (KubeElasti).

## Resource overrides — and why they are load-bearing

Chart defaults are sized for a busy multi-tenant cluster and would have cost more than
they save here:

| Component | Chart default | Set here |
|---|---|---|
| keda operator / metrics-apiserver / webhooks | 100m CPU each, **1 CPU limit** | 25m / 25m / 10m, no CPU limit |
| add-on operator | 250m, 0.5 CPU limit | 10m |
| add-on external-scaler | 250m × **3 replicas** | 10m × **1** |
| add-on interceptor | 250m × **min 3 / max 50** | 25m × **min 2 / max 4** |
| **Total CPU requested** | **~2050m** | **~130m** |

This cluster has 13.75 CPU allocatable across 5 nodes with ~8.8 already requested, and
two nodes above 74%. Spending 2050m of that to run an idling autoscaler in order to
reclaim three small pods would have been a net loss. The overrides are what make the
whole exercise worth doing.

Every component also ships a **CPU limit** by default, against this repo's convention
(memory limit yes, CPU limit no). Note that removing one requires `cpu: null` in
values — Helm merges maps, so setting only `limits.memory` leaves the chart's `cpu`
limit in place.

**The interceptor is kept at min 2, not 1**, because it is the shared data path for
every ephemeral app: a single replica makes any eviction or node drain a full outage
for all of them, and the chart's PDB defaults to `minAvailable: 0`, which does not
protect one replica either.

> All of these numbers are **unmeasured informed guesses** — there is no Thanos
> history for a controller that did not exist before this change. Revisit against a
> 14d `container_memory_working_set_bytes` peak at ~2x. Tracked in
> [revisit-register.md](revisit-register.md).

## Blast radius

Checked before install, both clean:

- All six KEDA `ValidatingWebhookConfiguration` rules are **`failurePolicy: Ignore`**.
  A wedged KEDA webhook cannot block unrelated admissions — no repeat of the Longhorn
  `Fail`-webhook outage.
- KEDA registers the `v1beta1.external.metrics.k8s.io` APIService. This cluster had
  only `v1beta1.metrics.k8s.io` (metrics-server); Knative's `autoscaler-hpa` does not
  claim it. No conflict.

## The escape hatch: keeping an app up, with no commit

To pin an app awake — a long session, a batch job, debugging:

```bash
kubectl annotate httpscaledobject/<app> -n default autoscaling.keda.sh/paused-replicas=1 --overwrite
```

**metube and the book download stack are different:** annotate `scaledobject/<app>` instead (for the stack, both: *The book
download stack*). For the other apps the add-on copies the annotation from the
`HTTPScaledObject` to the `ScaledObject` it creates; metube's `ScaledObject` is its own, so nothing copies it (read in the add-on 0.15.0
source on 2026-12-24, not run). The same goes for any app with `skip-scaledobject-creation`.

To release it back to autoscaling:

```bash
kubectl annotate httpscaledobject/<app> -n default autoscaling.keda.sh/paused-replicas-
```

This is KEDA's own documented mechanism. It freezes the live replica count without
touching any git-sourced spec field, so Flux does not fight it and nothing drifts —
same category of action as `flux suspend`. A Taskfile wrapper is a trivial follow-up
if typing it gets old.

## Rollout order and per-app notes

Staged deliberately, each stage gated on the previous one working live.

**audacity — first, and now measured.** See "What the first pilot actually measured"
below. The cycle works; two prerequisites came out of it that apply to every app wired
after this one.

**freecad — second, with a known risk.** It is a browser-streamed KasmVNC GUI, so an
active session may be one long-lived connection rather than a stream of discrete
requests. If the interceptor judged activity by request *rate* it could scale down
mid-session. The mitigation is `spec.scalingMetric.concurrency`, which counts
**in-flight** requests — a held connection registers as active for its whole duration
— backed by the chart's `interceptor.drainTimeout` (30s, documented as covering
WebSocket connections) and `terminationGracePeriodSeconds: 45`. **This is a plausible
mechanism, not proof**; it has to be validated during a real multi-minute session left
deliberately idle, not a load test. Fallback if it still scales down mid-use:
`replicas.min: 1` for freecad only, keeping idle-to-baseline behaviour and dropping
true zero-scale.

**openreel — dropped, then removed (2026-12-20).** It rebuilt itself (`git clone`,
`pnpm install`, `pnpm build`) on every pod start, so a cold request would have paid
that build. It was replaced by `default/kdenlive`, which is deliberately not wired to
KEDA: a render keeps running with the browser tab closed, and KEDA would see no
connections and stop it. Kdenlive is scaled by hand; see its HelmRelease. Since 2026-12-24 that is no longer a blocker in
principle: a second trigger keeps `metube` up through a download (*Next candidates*). Kdenlive would need something KEDA can ask
whether a render is running; nobody has looked for one.

### One-time migration note

Each app's HTTPRoute is currently generated by the app-template chart's `route:`
values block, so Helm owns the object. Moving to a standalone `httproute.yaml` of the
same name hands it from Helm's field manager to Flux's kustomize SSA, with Helm's
`meta.helm.sh/release-name` annotations still attached. Do it **two-phase per app** —
one commit removing `route:`, verify the HTTPRoute is gone, then a second commit
adding the new one. Same discipline as this repo's two-phase app decommission.

Each participating app's `ks.yaml` also needs
`dependsOn: [{name: keda-http-add-on, namespace: keda}]`, or its `HTTPScaledObject`
can be applied before the `http.keda.sh` CRDs exist. `task validate` will *not* catch
this — `scripts/kubeconform.sh` runs with `-ignore-missing-schemas`.

## What the first pilot actually measured

Live on audacity, 2026-08-30. **The mechanism is sound.** Both problems found are in the
app and the cluster around it, not in KEDA.

| Stage | Result |
|---|---|
| Wake latency (request → pod scheduled) | **~6s** |
| Warm request, Envoy → interceptor → app | **HTTP 200 in 100ms** |
| Idle scale-down | fired at **303s** against `scaledownPeriod: 300` |
| Longhorn RWO detach/attach across cycles | **non-issue** — `SuccessfulAttachVolume` in 12s |
| Cross-namespace ReferenceGrant | `Accepted=True`, `ResolvedRefs=True` |

That Longhorn result is worth keeping: the RWO-volume problem that disqualified Knative
does not apply here, because KEDA only changes the replica count and never touches the
PVC.

### The alert that a scaled-down app trips

Detaching the PVC is invisible to KEDA and to the app — but not to monitoring. Longhorn
reports `longhorn_volume_robustness{state="unknown"} = 1` for **any detached volume**, and
`LonghornVolumeUnhealthy` was written as `{state="healthy"} == 0`, which reads "not
healthy" and therefore matches `unknown` too. audacity scaled to zero on 2026-08-30 and
fired a permanent `critical` alert 10 minutes later, for a volume with three intact
replicas and nothing wrong with it.

The fix, in `prometheusrule-storage-and-hosts.yaml`, is to alert on the states that mean
replica loss rather than on the absence of health:

```promql
max by (pvc, pvc_namespace) (longhorn_volume_robustness{state=~"degraded|faulted"}) == 1
```

**The general rule this is an instance of: under scale-to-zero, an alert may not treat
"the workload is not running" as evidence of a fault.** Prefer a predicate over the
fault itself (`degraded|faulted`) to a predicate over the absence of the healthy state
(`healthy == 0`) — the second one silently includes every benign not-running state.

Resist the obvious alternative of excluding the scale-to-zero apps by name. An allowlist
goes stale the first time an app is wired to KEDA or unwired from it, has to be edited in
a second repo location every time this rollout advances, and — worse — would mute a *real*
degradation on exactly the apps it names. Keying on the fault covers every present and
future ephemeral app with no list at all.

Nothing else in the alert set needed changing: the stock `Kube*ReplicasMismatch` rules
compare desired against actual, and KEDA moves *desired* to zero, so a scaled-down
Deployment is not a mismatch.

**`FluxResourceNotReady` on a sleeping app is not about sleep either** (checked 2026-12-26). Flux does not look at these apps' pods. Read
the message, and see [runbook-flux-not-ready](runbook-flux-not-ready.md#several-kustomizations-at-once).

### Prerequisite: the app must have a real readiness probe

audacity shipped without one. A container with no readiness probe is Ready the instant its
process starts — which was a lie by **4m11s**, the measured gap between container start and
the app actually listening on :3000 (Selkies and Xwayland come up, then `DOCKER_MODS`
apt-installs ffmpeg). `curl localhost:3000` from inside the pod returned exit 7 while
Kubernetes reported the pod healthy.

This is harmless while a pod runs permanently and fatal under scale-to-zero: the
interceptor waits for the Deployment to report a ready replica, then proxies to it. A
probe-less pod makes it forward to a backend that refuses the connection, so the cold
request fails even though scaling worked perfectly.

**Check for probes before wiring an app, not after.** `freecad` already has
liveness/readiness/startup; `audacity` had none until this was found.

### The real constraint: cold start can be a 1 GB image pull

```
Successfully pulled image "lscr.io/linuxserver/audacity@sha256:ea751b7f..."
in 15m50.514s. Image size: 1120762877 bytes.
```

KEDA scheduled the wake onto `hiro-cmp-05` and the pull ran at roughly 1.1 MB/s straight
from lscr.io.

**Raising `conditionWait` does not fix this** — it only makes the browser hang longer. The
timeouts here deliberately cover real app boot (10m, ~2x the measured 4m11s) and not a cold
pull; failing and letting the retry land after the pull finishes beats a 20-minute hang.

#### Do not propose adding a registry mirror — this cluster already has one

[Spegel](https://spegel.dev) has run as a peer-to-peer mirror in
`kubernetes/apps/kube-system/spegel/` since cluster inception (chart 0.7.4, 5/5 healthy),
and the Talos prerequisite `discard_unpacked_layers = false` is already in
`talos/patches/global/machine-files.yaml`, rendered into every node config. Spegel is
working: a 30-40% mirror hit rate with hundreds of hits across
docker.io/quay.io/ghcr.io/gcr.io/registry.k8s.io on every node.

Retention is also fine. containerd is 2.2.6 on all five nodes, so the patch's
`[plugins."io.containerd.cri.v1.images"]` key is the correct containerd-2.x plugin name,
and `hiro-cmp-03`, `-04` **and** `-05` all serve the audacity manifest *and* the individual
layers cmp-05 was pulling. So the blobs were retained, servable, and containerd was
configured to ask for them — and the pull still went to the internet. Why is an open
question about **cmp-05 east-west networking**, not about images or Spegel's config.

#### The probe trap — read this before diagnosing Spegel

Spegel's registry API keys on the **`?ns=<registry>` query parameter**, the way containerd
actually calls a mirror. A `Host:` header does **not** work and returns a misleading `404`
rather than an error. An earlier version of this document concluded "containerd kept the
unpacked snapshot but discarded the compressed blobs" purely from that artifact. It was
wrong, and the wrong version was committed here — hence this warning.

```bash
kubectl -n kube-system port-forward pod/<spegel-pod> 5000:5000
curl -sI "http://127.0.0.1:5000/v2/<repo>/manifests/sha256:<digest>?ns=<registry>"
```

Allow ~6s after starting the port-forward; a premature curl returns HTTP `000`, which is a
connection failure and not a 404.

Note also that `kubectl get node <node> -o jsonpath='{.status.images[*].names}'` answers a
*different* question — whether the node lists the image, not whether Spegel can serve its
blobs. Those two answers can differ, which is the whole trap.

### Timeout knobs, for reference

- `interceptor.readinessTimeout` (chart value) → `KEDA_HTTP_READINESS_TIMEOUT`, the global
  cold-start hold. **The chart's own default leaves this unset, which disables the wait
  entirely and fails every cold request.** Set to 10m here.
- `HTTPScaledObject.spec.timeouts.conditionWait` — per-app override of the above.
- `KEDA_HTTP_RESPONSE_HEADER_TIMEOUT`, the interceptor's default of **300s** (unset here, checked 2026-12-24): a request the app has not
  begun to answer by then fails with a 504. An app that computes for longer needs `spec.timeouts.responseHeader`.
- Envoy is **not** a constraint. Every route in this cluster runs `timeout: 0s` /
  `idle_timeout: 0s` with websocket upgrade enabled, so never set
  `HTTPRoute.rules[].timeouts` — it can only introduce a cap that is not there today, which
  on a GUI-stream route would sever live sessions.

## Next candidates

`tika-ner`, `gotenberg`, `kroki`, `metube`, `rsvp-reader`: used now and then, once scaled to 0 by hand, all on KEDA since 2026-12-24.
For the next app, copy `kroki` (hostname only), `gotenberg` (in-cluster callers) or `metube` (background work). Two PRs per app that
has a route, because Flux applies only the tip of `main`: the first adds the probe and drops the chart's `route:`, the second adds
the KEDA wiring once the probe has passed live and the old HTTPRoute is gone.

**What keeps an app awake:** requests in flight through the interceptor (an open websocket counts), not an open browser tab. A short
request is in flight too briefly to be sure the scaler sees it; a route that should count every request needs `requestRate` as well
(*The book download stack*). Work
that outlives the request needs a second signal: our own `ScaledObject` (annotate the `HTTPScaledObject` with
`httpscaledobject.keda.sh/skip-scaledobject-creation: "true"`) with an `external-push` trigger
(`scalerAddress: keda-add-ons-http-external-scaler.keda:9090`) plus a `metrics-api` or `prometheus` trigger. The workload stays
up while **any** trigger is active (proven on `metube`, below).

| Order | App | Readiness probe (checked 2026-12-24) | Stay-awake signal | Watch for |
|---|---|---|---|---|
| 1 | `kroki` | **done 2026-12-24** | none needed | results below |
| 2 | `rsvp-reader` | **done 2026-12-24** | none needed | was public with no login: moved to `envoy-internal`; results below |
| 3 | `gotenberg` | **done 2026-12-24** | none needed | no route; callers use `gotenberg-wake`; results below |
| 4 | `tika-ner` | **done 2026-12-24** | none needed | callers use `tika-ner-wake`; results below; image pulls have taken 20 minutes; each wake downloads its models; `responseHeader: 15m` |
| 5 | `metube` | **done 2026-12-24** | `metrics-api`, through blackbox-exporter (below) | two hostnames on one Deployment: one `ScaledObject` with a trigger per `HTTPScaledObject`; results below |

### The book download stack

`prowlarr` and `qbittorrent` (gluetun and the file browser are in its pod) wake and sleep as one stack. A request to any of
their three pages starts both; they stop 30 minutes after the last activity. An unfinished torrent keeps them up, seeding does not.
Torrent traffic cannot wake them and does not need to: a person opens a page first. An open browser tab counts as activity (qBittorrent
polls, Prowlarr holds a connection).

**If the stack never sleeps**, look for an unfinished torrent first: a permanently stalled or queued one counts as downloading. Stop or
remove it in qBittorrent.

**A failed or stopped download does not hold the stack**, on purpose: it cannot finish by itself. A full downloads volume is the case
met so far (2026-12-28). qBittorrent logged `File error alert ... No space left on device` at 18:19:13 UTC, and Prowlarr was at 0 at
18:49:13 with the download unfinished. It woke 15s later, probably because qBittorrent retried the file and it counted again for a moment
(the error repeated about every 10 minutes; not proven). Grow the volume or free space, then resume the torrent.

**If it sleeps during a download**, first check for that error, in qBittorrent's log. Then check the state names in
`http_qbittorrent_downloading`. They are those of qBittorrent 5.3.2; if a later version renames one, the check silently reads 0. Renovate automerges qBittorrent minor and patch updates (checked 2026-12-28), so
such a change can arrive without anyone reading its release notes.

| Piece | Where |
|---|---|
| Three `HTTPRoute`s to the interceptor | `app/httproute.yaml` in each app |
| Three `InterceptorRoute`s (hostname to Service, starting page) | `app/interceptorroute.yaml` in each app |
| Two `ScaledObject`s, each with the same four triggers | `app/scaledobject.yaml` in each app |
| The unfinished-download check | blackbox-exporter module `http_qbittorrent_downloading` |

The first use of `InterceptorRoute` here. Differences from the other apps, read in the add-on 0.15.0 and KEDA 2.20.2 source on
2026-12-28:

- A trigger names a route with `interceptorRoute: <name>`, looked up in the `ScaledObject`'s namespace, so several `ScaledObject`s can
  share a route.
- **A starting page needs `scalingMetric.requestRate`.** The interceptor counts the request, answers it at once and is done; the scaler
  samples requests in flight every 500ms, so with `concurrency` alone it would practically never see one and the app would never wake.
  `requestRate` counts every request in a one-minute window.
- The page is served to any client, API clients included, as `503` with `Retry-After`, while the Service has no ready pod. The request
  is not held. So a route with a page needs no `timeouts.readiness`.
- `initialCooldownPeriod` is set, because KEDA's default of 0 stops a workload as soon as a new `ScaledObject` sees no activity.
- A trigger naming a route that does not exist (yet) errors. KEDA then still wakes on the other triggers but does not scale to zero.
- **Removing an app from a shared stack:** the other apps' `ScaledObject`s name its `InterceptorRoute`. Take those triggers
  out in the same merge that removes the route (the first of the two removal phases), with the alert's Deployment regex.
- An HPA created before the routes existed lacks their metrics, and sleeping and waking does not add them: Bookshelf listed 3,
  Prowlarr 5 and qBittorrent 9 (checked 2026-12-29). The stack still slept and woke as designed, with one replica at most.

The stack had a third app, `bookshelf`, until it was removed (2026-12-30). The measurements and HPA counts in this section were taken with it.

**Hold the stack awake, or asleep.** Both, or they drift apart. `1` holds it awake, `0` asleep (the pages then show "Starting up"
for good):

```bash
kubectl annotate scaledobject/prowlarr scaledobject/qbittorrent -n default autoscaling.keda.sh/paused-replicas=1 --overwrite
```

Release:

```bash
kubectl annotate scaledobject/prowlarr scaledobject/qbittorrent -n default autoscaling.keda.sh/paused-replicas-
```

**Back out** (written for the stack as first built; since Bookshelf's removal, do not restore its parts), in two merges, because the second brings back chart routes with the same names as the standalone ones:

1. Revert phase 2. The pages go offline, the scalers are removed and each app is back to one replica. Check that
   `kubectl -n default get httproute` no longer lists them.
2. Revert phase 1 (#1481). The chart routes return, with `replicas: 0`, so start the apps by hand:
   `kubectl -n default scale deploy/qbittorrent deploy/prowlarr --replicas=1`.

**Measured live 2026-12-28**, after the merge of phase 2 (#1490):

- **Cold wake** from the Download Files page: the starting page (`503`), then the app after 22s. qBittorrent was ready in 22s,
  Bookshelf in 32s, Prowlarr in 35s, with the VPN connected and the torrents in their earlier states.
- **Idle:** all three at 0 about 30 minutes after the last activity (twice).
- **An unfinished download held all three** with no page traffic from 17:21 to 18:05 UTC. After a later one finished, and the last tab
  was closed, they reached 0 30 minutes after the last activity.
- Stopping and removing a torrent worked through the interceptor.
- **Not run:** a forced Helm upgrade at 0.

**Alerts** (`prometheusrule-keda.yaml`, added 2026-12-29). KEDA's operator metrics are scraped through the chart's
ServiceMonitor, cut to the seven names the rules and the checks below read. The HTTP add-on is not scraped. In Prometheus KEDA's own
`namespace` label arrives as `exported_namespace`.

| Alert | Fires when | What to do |
|---|---|---|
| `BookStackAwakeTooLong` | no 0 replicas across the stack for 24h; repeats every 24h | Look for an unfinished torrent first: a long one is normal, a stalled or queued one never ends. Then a `paused-replicas` annotation, an open tab, and `keda_scaler_active == 1` for the trigger holding it |
| `KedaScalingFailing` | a `ScaledObject` (named in the message) logged errors for 15 minutes | `kubectl -n <ns> describe scaledobject <name>`, then the `keda-operator` log. `keda_scaler_detail_errors_total` shows which trigger (`scaler`, `triggerIndex`) |
| `KedaReconcileFailing` | reconciles kept failing for 30 minutes; no name in the metric | `kubectl get scaledobject -A`, find the one not `READY`, describe it |
| `KedaScalingStalled` | KEDA stopped polling a `ScaledObject` (named) without logging an error, about 25 minutes | The `keda-operator` log, then restart that Deployment |
| `KedaMetricsMissing` | the error counter or the latency gauge is gone for 15 minutes | Is `keda-operator` running? Is `ServiceMonitor keda/keda-operator` there, and its target up? |

What these cannot see: a `ScaledObject` that reports no error and still does not scale (for example a trigger that wrongly says
"inactive", or the pause annotation left on an app asleep); errors the interceptor or external scaler hides from KEDA (a push
stream that drops is only logged); an app that was never given a `ScaledObject`. A renamed book-stack Deployment silently drops
out of `BookStackAwakeTooLong`. `KedaScalingStalled` mostly sees a stall while the app is asleep (an awake app's HPA also
refreshes the gauge), and misses a `ScaledObject` that sets its own HPA name.

Also not watched (checked 2026-12-29): the other six apps stuck awake; a stack that naps briefly once a day and is awake the rest; a
download check that reads "nothing downloading" because qBittorrent changed (`probe_success` 0 is not an error); a wake path that
breaks inside the HTTP add-on while its pods stay healthy.

**Checked live 2026-12-29**, after the merge (#1503): the operator restarted once and `up{job="keda-operator"}` is 1; the error
counter and latency gauge list all 10 `ScaledObject`s; the reconcile counter exists; no errors in the first 15 minutes; the latency
value changed on every scrape for all 10 (`changes(...[10m])` was never 0), which is what `KedaScalingStalled` rests on; all five
rules were healthy and quiet after an hour. About 136 `keda_` and `controller_runtime_` series.

**Still unproven:** no KEDA alert has fired, so Telegram delivery and the 24h repeat are untested. When `BookStackAwakeTooLong`
first fires, check that its Alertmanager receiver is `monitoring/telegram/telegram`. `increase(keda_scaled_object_errors_total[1d])`
has not been read over a full healthy day.

**Before you change any of this:**

- Run `python3 scripts/keda-rules.test.py --mutate` after editing a rule (CI does not run it).
- A new KEDA metric must be added to the `keep` allowlist in the `keda-core` HelmRelease, or it is dropped at scrape.
- A new app in the book stack must be added to the Deployment regex in `BookStackAwakeTooLong` (both copies).
- Holding the stack awake by annotation raises that alert after 24h, as it should.
- Do not set `advanced.horizontalPodAutoscalerConfig.name`: `KedaScalingStalled` would no longer see that object.
- No alert reads the `Ready` condition because KEDA exports no metric for it. Getting it, and the app name on a failed
  reconcile, needs kube-state-metrics custom resource state. That was left out on purpose: kube-state-metrics feeds most other
  alerts.

### Rules for any app

- **Do not point `metrics-api` at the app itself.** At 0 it cannot answer, and KEDA 2.20.2 treats a failed request as a broken trigger:
  the `ScaledObject` goes not ready, and with no other trigger active it blocks scaling down. Ask through a blackbox-exporter module that
  matches the body (`http_metube_downloading`): `probe_success` is 0, not an error, for a sleeping app.
- Set `controllers.<name>.replicas: null`, replacing any parked `0`. Otherwise each Helm upgrade fights KEDA.
- Move each `route:` to an `httproute.yaml` in two commits (*One-time migration note*), and `dependsOn` the add-on.
- Nothing polls these apps (no Homepage `siteMonitor`, no blackbox probe), and the volume alert ignores detached volumes (checked
  2026-12-23).
- **Done** when the app scales to 0 when idle, wakes on a request, stays up through a long job, and returns to 0 after a Helm upgrade.
- **Homepage** lists apps from HTTPRoute annotations, so carry them over to `httproute.yaml`. A sleeping app shows as "not found". Never
  use an icon served by the app itself: opening Homepage would wake it.
- **Callers inside the cluster** that use the app's own Service do not wake it. Give them an `ExternalName`
  Service (`<app>-wake`) that points at the interceptor, list every spelling of its name in the `HTTPScaledObject` `hosts`, and call it on
  port 8080. Example: `kubernetes/apps/default/gotenberg/app/service-wake.yaml`.

### Proving an app live, without writing to the cluster

Only `flux reconcile`, reads and requests. Test through the hostname with `curl --resolve <host>:443:<envoy-internal IP>`, and
in-cluster with `kubectl -n default exec -i <n8n pod> -- node - < script.js` (Node has `fetch`).

To read an app's own state without keeping it awake, go through the API server, which bypasses the interceptor:
`kubectl get --raw '/api/v1/namespaces/default/services/<service>:<port>/proxy/<path>'`. It needs a running pod, and an app that
accepts the request (qBittorrent does, including `api/v2/torrents/info` and `api/v2/log/main`).

1. **Wake:** wait for `spec.replicas` 0, send one request, note status and time. The interceptor adds `x-keda-http-cold-start: true`.
2. **Long job, longer than the idle limit.** A request: send the body slowly (`Content-Length` up front, a line every 5s). A websocket:
   hold it open. Background work: start something endless (for metube, a live HLS stream), close every request, and watch
   `status.lastActiveTime` on the `ScaledObject` keep advancing. Compare the pod name before and after.
3. **Idle:** time from the end of the last request to `spec.replicas` 0.
4. **Helm upgrade at 0:** `flux -n default reconcile helmrelease <app> --force`; `spec.replicas` stays 0 and no pod appears.

- **Read the response, not only the pod.** A slow upload to tika-ner "held" its pod for 17 minutes, but Tika had answered `408` after
  300s. The pod was up only because its idle limit had not passed, so the test proved nothing. Look up the app's own limits first.
- **If the KEDA operator is down, the idle clock does not see activity.** `lastActiveTime` stops, and the idle time later counts from
  that old value, so an app can sleep sooner than expected after an outage (seen 2026-12-24). Check the operator's restarts before
  blaming the app.

**kroki, measured live 2026-12-24:** first request from 0 answered in 7.3s, a later one in 5.1s; one request held open for 420s kept the
pod up past `scaledownPeriod: 300`; back to 0 about 312s after it ended; a forced Helm upgrade at 0 left it at 0, with no pod started.

**rsvp-reader, measured live 2026-12-24:** woke in 5.3s and 5.5s; **an open websocket held it up for 377s** (idle limit 300s; the server
pings every 30s) and still answered at the end; back to 0 about 290s after it closed; stayed at 0 after a forced Helm upgrade. One earlier
websocket, opened seconds after a scale-down, dropped after 18s, when the old pod's 30s grace period ended. The likely cause (not proven)
is that it had reached that dying pod, so a client should reconnect.

**gotenberg, measured live 2026-12-24:** woken from the n8n pod through `gotenberg-wake`, a small document came back as a PDF in 6.1s from
0 and 0.2s warm; back to 0 after 305s; stayed at 0 after a forced Helm upgrade. Egress still timed out, and a pod other than n8n still
could not reach port 3000 directly.

**tika-ner, measured live 2026-12-24:** woken from the n8n pod through `tika-ner-wake`, named entities came back in 88.5s from 0.
Back to 0 about 912s after the last activity KEDA recorded (idle limit 900s); stayed at 0 after a forced Helm upgrade.
**Tika's own limits come first:** it refuses an upload that takes over 300s (`408`), and stops a parse after 120s without
progress, which a 400 KB plain text hit. Named-entity recognition reports no progress, so such a job never nears the 900s idle limit.
Send large texts in pieces. A longer job that does make progress, such as OCR, is not tested here.

**metube, measured live 2026-12-24:** woke in 23s through either hostname. **A download kept it up on its own:** an endless test stream, with
no request open, held the same pod for 483s (idle limit 300s), and `lastActiveTime` kept advancing; back to 0 about 312s after the
download was cancelled; stayed at 0 after a forced Helm upgrade. The KEDA operator was down for about 2 of those minutes, and the pod
stayed up through that too. MeTube's subscriptions are not checked while it sleeps (none existed).

**Load-testing on `hiro-cmp-05`:** the 400 KB tika-ner job ran there while Knative upgrade jobs started. Disk stalls reached 25%, up to 18 pods
went unready for about 3 minutes, and the KEDA operator restarted; all recovered. Which load weighed more is not known. Check where a
pod landed before sending it a heavy test.

## Explicitly not covered

- **scanner-files, Minecraft.** Both carry non-HTTP traffic (SMB / raw TCP) that the HTTP Add-on cannot wake on. A future pass could
  use a KEDA cron scaler (schedule, not on-demand) or a core `ScaledObject` plus the
  pause annotation as a manual toggle. Not attempted.
- **Warn-before-shutdown / self-expiring "stay up" UX.** *No project surveyed —
  including KEDA — has this.* Every grace period found anywhere in the landscape is an
  infrastructure network-draining timer, not a user-facing notification. This is not a
  checkbox missed by choosing KEDA; it would be new custom scope.
- **TTL tracking or notification delivery.** Deferred.
- **Any bespoke status/spin-up web UI.** Largely moot for HTTP-shaped apps — visiting
  the URL *is* the spin-up action now. Revisit only if a status dashboard still seems
  worth it after living with this.
