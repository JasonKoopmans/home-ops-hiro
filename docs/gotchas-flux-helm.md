# Gotchas: Flux, Helm, Renovate and images

Things that bit this cluster and will bite again. Each entry says what happens, why, and what to do. Dates are when it was
observed: read the live object before trusting a number. Triage for a stuck release is
[runbook-flux-not-ready](runbook-flux-not-ready.md); the rules that apply to every change are in
[`.github/copilot-instructions.md`](../.github/copilot-instructions.md).

## A new secret's placeholder must stay out of `kustomization.yaml` until it has real ciphertext

The instructed pattern (`.github/copilot-instructions.md`) for a new secret is: write the YAML with `ENC[AES256_GCM,...]`
placeholder values, leave the owner a note to fill in and encrypt manually. Two things about that placeholder file will bite:

- **Never hand-write a `sops:` block on the placeholder.** `sops -e` refuses to encrypt a file that already has a top-level
  `sops:` key (tested locally against `sops` 3.13.2/3.13.3, 2026-12-22: a file with a fake `sops:` section is rejected with
  "The file you have provided contains a top-level entry called 'sops'..."; the same file without one encrypts fine). A
  placeholder meant to be filled in with `sops -e -i` later must have no `sops:` section at all — plain `key: FILL_ME_IN`.
- **Don't list the placeholder file in `kustomization.yaml` before it has real ciphertext.** Flux decrypts every resource in
  the Kustomization as one batch; an unencrypted or fake-ciphertext value there fails decryption for the *whole* app, not
  just that Secret. Keep the new file (and anything that references it, e.g. a SecurityPolicy's `credentialRef`) out of
  `kustomization.yaml`, commented with why, until the owner has replaced the placeholder with real `sops -e` output — then
  uncomment all of it together. A plaintext/guessable placeholder value is also a real risk if it ever gets applied before
  being swapped out, so prefer leaving the secret file out of the repo entirely (template in the PR description instead)
  over committing a guessable placeholder.

## Rollback is unsafe for charts that record their own version

**Strategy: a one-way app only rolls forward.** Once the new version has written its state, going back cannot work, so
the job is to make a failed upgrade rare, harmless to retry, and visible:

| Aim | How (Longhorn) |
|---|---|
| A slow upgrade is not declared failed | `timeout: 30m` with `waitStrategy: legacy` in its HelmRelease |
| One bad image does not take every node | manager `maxUnavailable: 1` (#462) |
| Flux never downgrades | `strategy: RetryOnFailure` in `cluster-apps`, `retries: 0` as fallback (#1365) |
| A person chooses when to upgrade | no auto-merge (`.renovaterc.json5`) |
| A stuck upgrade is noticed | `FluxResourceNotReady` alert |

This table is for Longhorn, where the refusal to start on an older binary is proven. Do not copy it to Silo (the MinIO fork)
by default: a downgrade between two Silo releases has not been tested here, and rollback may be what restores S3. Judge each
bump from its release notes ([silo-operations](silo-operations.md)).

**Not yet proven live** (2026-12-23): no upgrade has failed on the cluster under `RetryOnFailure`; no-rollback rests on
the kind reproduction below. If one does, check the release history shows no rollback, then delete this note.
`flux suspend` stops the retries but also silences `FluxResourceNotReady`, so resume when done.

`kubernetes/flux/cluster/ks.yaml` patches `upgrade.strategy: RemediateOnFailure` with `retries: 2` onto every
HelmRelease, so Flux rolls a failed upgrade back (Longhorn is patched out, below). For an app that persists its own version and refuses to run on an older binary, a slow upgrade then turns into
an outage that repairs nothing and repeats.

Longhorn, 2026-08-16 (#461, 7.5h of storage control-plane outage): chart `1.12.0 ➔ 1.12.1` rolled the managers
(`maxUnavailable: 100%`, five nodes pulling images at once), overran the 5m default `timeout`, and Flux rolled back. The
managers had already recorded `current-longhorn-version = v1.12.1`, so the old binaries fatal-exited with
`downgrading from v1.12.1 to v1.12.0 is not supported`. Retry, timeout, rollback, repeat.

- **The fix is always to roll forward.** Git already held the right version; do not revert it.
- **The real question for any chart** is "does this app record and enforce its own version", not "does this chart roll
  back". Cilium (#485, 2026-08-23) overran the timeout twice, rolled back twice and succeeded on the third attempt with no
  manual step: for an idempotent chart the default is fine.
- **Recovery deadlock to expect.** The app's Kustomization cannot apply the fixed HelmRelease because its `RecurringJob` and
  PVC dry-runs call `longhorn-admission-webhook`, which has no endpoints while the managers are down. Break it by patching
  the suspended HelmRelease with exactly the values Git carries (zero drift), then resume. Every other Kustomization that
  dry-runs a PVC goes red too (14 did); their status is stale, not broken, so poke them after recovery.
- **`instance-manager` pods survive a manager outage**, so data stays served. What breaks is attach, detach, resize and
  snapshot.
- Read a failed hook Job's **events** before blaming the upgrade: `cleanupOnFail: true` deletes the Job and its logs on
  failure. (The 2026-08-16 post-upgrade hook failed because it landed on a starved node and `backoffLimit: 1` left no
  headroom, even though its events said `post-upgrade check passed`.)
- Longhorn chart bumps no longer auto-merge (`.renovaterc.json5`). The manager rollout is serialised by #462; see
  [gotchas-storage](gotchas-storage.md#a-bad-longhorn-manager-image-takes-the-whole-cluster-with-it).

## An app's own `upgrade:` block is dead config

The `cluster-apps` patch is applied after the app manifests, so it wins. About 27 app HelmReleases carry their own
`upgrade: {cleanupOnFail: true, remediation: {retries: 3}}` and the applied object reads `retries: 2` (checked on
`audacity`, 2026-08-29). Only `install.remediation.retries: -1` survives, because the patch sets just `install.crds` and
`install.strategy`. Do not reason about upgrade behaviour from an app's manifest; read the live object. New HelmReleases omit
the `upgrade:` block. A `patches` target that matches nothing is a silent no-op for every other child.

## A Helm upgrade starts an app you scaled to 0 by hand

app-template writes `replicas: 1`, so the next upgrade of a release scaled down with `kubectl scale` sets it back, including an
upgrade that only adds a label (2026-12-24, when a priority-class change touched nearly every app). An app that must run beside a
parked one then cannot schedule: `bookshelf` requires `qbittorrent`'s node, sat `Pending`, and its upgrade **and rollback** both
failed. Park an app in Git (`controllers.<name>.replicas: 0`, with a comment), together with whatever has a required affinity to it.
An app scaled by KEDA should set `replicas: null`; `audacity` does not yet, so an
upgrade starts it until KEDA scales it back (seen 2026-12-24).

## Guarding one HelmRelease against rollback

To override remediation for one app, add a second scoped patch in `cluster-apps` (`target.name: <app>`): the app's own
`ks.yaml` cannot win.

- **`upgrade.strategy.name: RetryOnFailure` stops the rollback** (Longhorn; n8n during its 3.x cut-over, #1212, removed in #1362). A failed
  upgrade is run again every `retryInterval` (default 5m) with no remediation and no retry limit, so it never ends
  `Stalled`: it stays `Ready=False` until an attempt passes or Git changes. The `remediation` block is ignored meanwhile.
- **`remediateLastFailure: false` does not stop the rollback.** It only skips the one after the final attempt. Remediation
  runs "between each attempt", so `retries: 2` still rolls back twice. Reproduced on helm-controller v1.7.3 in a kind
  cluster (2026-12-23), with an upgrade that could never pass:

  | `upgrade` setting | Attempts | Rollbacks | End state |
  |---|---|---|---|
  | `retries: 2, remediateLastFailure: false` (Longhorn from #468 until this was found) | 3 | 2 | `Stalled`, new version |
  | `retries: 0, remediateLastFailure: false` (#461) | 1 | 0 | `Stalled`, new version |
  | `strategy: RetryOnFailure` | every interval | 0 | retrying, new version |

  `retries: 0` alone also blocks it, but a plain `flux reconcile` then does nothing: unstick with
  `flux -n <ns> reconcile hr <name> --reset --force`. Keep it as the fallback under `RetryOnFailure`.
- **The patch must live in the parent.** An app's own `patches:` block is replaced by the parent's, so every child Kustomization
  carries a copy of the entry.
- **No `kubernetes/flux/` edit needed:** `spec.upgrade.disableWait: true` on the HelmRelease (used for the MinIO to Silo swap,
  #899/#900). The cluster patch sets only `install.{crds,strategy}`, `rollback.cleanupOnFail` and
  `upgrade.{cleanupOnFail,crds,strategy,remediation}`, so `disableWait` survives. With the wait off Helm never times out and
  remediation has nothing to act on. Cost: the HelmRelease reads Ready while the pod is broken, so judge by
  pod, imageID and logs. Remove it after the soak; a spec-only change leaves the release InSync, so removing it rolls nothing.

## A hook Job with an unpullable image stalls the upgrade

2026-10-04: the minio charts' post-upgrade hook Job (`minio-post-job`, `recording-annotator-minio-post-job`) sat in
`ImagePullBackOff` because `quay.io/minio/mc` answered `401` to anonymous pulls. Helm timed out at 5m, Flux rolled back and
retried, and both releases reached `RetriesExceeded` (minio restarted four times, each a 15-60s S3 gap). Fixed with
`upgrade.disableHooks: true` (#744); the hook only ran `mc mb --ignore-existing`. Install still runs the hook.

- A release that has not upgraded in weeks can hide other breakage: read the chart's hooks and their images before
  unsticking it.
- Check `kubectl -n <ns> get pods | grep post-job` and the pod's events before assuming the problem is Flux.
- Leftover hook Jobs carry no ownerReferences and sit in no Flux inventory, so removing the hook does not delete them.
- The MinIO images moved to the Silo fork (see [minio-exit-assessment](minio-exit-assessment.md)), so this specific 401 no
  longer applies; the pattern does.

## A node that is down fails upgrades of charts with a DaemonSet

Helm waits for every resource in a release to be ready, including ones the upgrade does not change. A DaemonSet with a
`Pending` pod on a node that is off never reads ready, so the upgrade runs to its `timeout` and Flux rolls all of it back,
unrelated changes included.

2026-12-23: `hiro-cmp-04` was off. The `kube-prometheus-stack` upgrade carrying #1351 and #1352 timed out after 5m on
`DaemonSet/monitoring/kube-prometheus-stack-prometheus-node-exporter status: 'InProgress'`, although that DaemonSet's pod
template had not changed since 2026-12-06. A retry succeeded once the node object was deleted.

- `cilium` and `alloy` had a `Pending` pod on that node too, so their upgrades were exposed the same way (not tried).
- **Rollouts stall as well.** A DaemonSet with `maxUnavailable: 1` (`alloy`, `node-exporter`, `kube-multus-ds`, checked
  2026-12-23) spends it on the down node and updates no healthy one.
- **What to do:** bring the node back, or remove it if it is gone for good
  ([runbook-talos-demote-control-plane](runbook-talos-demote-control-plane.md#removing-a-dead-control-plane-node)), before
  merging. A release that used up its retries meanwhile needs
  [unsticking](runbook-flux-not-ready.md#4-unstick-it).

## Static validation misses what only Flux or the node will reject

`kustomize build`, kubeconform, flux-local and `kubectl apply --dry-run=server` all validate the manifest in isolation.

- **`$$` collapses.** Flux's `postBuild.substituteFrom` treats `$$` as an escaped `$` anywhere in the rendered text, so a
  `DO $$ ... END $$;` block arrives as `DO $` and Postgres rejects it at runtime (2026-08-28, the `warehouse-schema`
  CronJob). Use psql's `\gset` and `\if` for conditional logic. Grep new content for `$$` yourself, and trigger the workload
  (`kubectl create job --from=cronjob/...`) instead of trusting the static checks.
- **Adopting a live object needs its immutable fields.** #654 moved n8n's hand-made PVC into Git without `spec.volumeName`;
  Flux's real dry-run tried to blank it (`spec is immutable after creation`) while Flux Local passed. The Kustomization sat
  `ReconciliationFailed` for a day and a half and was found through an unrelated alert (#694 fixed it). Before merging a PR
  that brings an existing object under Flux, `kubectl get <kind> -o yaml` the live one and copy every immutable field (PVC:
  `volumeName`, `storageClassName`, `accessModes`, `volumeMode`; Service: `clusterIP`). On a bound PVC only
  `resources.requests.storage` may differ. After merging, read the Kustomization's `Ready` condition. With `volumeName`
  pinned, a rebuild leaves the PVC Pending until the static PV is restored; n8n's PV is not in Git.
- **An image that cannot run the command.** `registry.k8s.io/kubectl` is distroless: no shell. A CronJob with
  `command: [/bin/sh, -c, ...]` on it fails on its first run with `exec: "sh": executable file not found` and every static
  check passes (2026-08-25, restore drill). `docker.io/alpine/kubectl:<version>` has a shell. Before shipping a Job with an
  inline script, run the image once (`kubectl run x --rm -i --restart=Never --image=<img> --command -- sh -c '...'`) and
  confirm every utility the script uses exists. Give the pull a generous timeout: a cold pull can look like a missing tag.

- **A chart value in the wrong place is dropped without a word.** Helm ignores keys the chart template never reads, and
  `values.schema.json` rarely rejects them. #909 shipped three of these for the minecraft chart and every check passed: `extraPorts`
  at the top level (the chart reads `minecraftServer.extraPorts`, so the Service never got 19132), `storageClass` under
  `mcbackup.persistence.backupDir` (read one level up, so the backup PVC landed on `longhorn`), and a comma list in `JVM_DD_OPTS`
  (itzg splits on spaces, so Geyser logged `Invalid transport` and stayed on RakNet). Before merging, `helm template` the chart
  with the HelmRelease's `values:` and grep the rendered object for the exact field you meant to set; after merging, read the
  live object or the app's startup log. The rendered diff Flux Local posts on the PR shows the same thing if you read the
  Service, PVC and env lines, not only the values.
- **A correct key set to `0` or `false` can be dropped too.** A template that wraps a value in `{{- if .Values.x }}` treats `0`, `false`
  and `""` as unset, so nothing is rendered and the app's own default applies. Longhorn's `csi.snapshotterReplicaCount: 0` rendered no
  env var, which leaves Longhorn at 3 replicas (chart 1.13.1, 2026-12-30). Render the chart and look for the value itself. If it is
  missing, try a quoted `"0"`, which is a non-empty string and passes the `if`, and check in the app's source that it accepts the
  result. Case: [gotchas-storage](gotchas-storage.md#csi-snapshotter-is-off).
- **Helm drops one of two ports that share a number.** TCP and UDP on the same port in one chart-owned Service or container
  are both in the rendered diff and the stored release, but an upgrade that patches an existing object merges them by number
  alone and keeps one. Removing the lost one from values later deletes the survivor too. Put the second protocol in its own
  Service outside the chart, and read the live object. Case: `docs/minecraft.md` (*Why UDP has its own Service*).
  - **A fresh install hides it.** In a simulation, an object *created* with both ports keeps them through an unchanged upgrade;
    only adding the second protocol to an existing object loses it. Removing one deletes both in either case. `kube-dns` has 53 on
    both protocols and is fine. Objects applied by Flux itself are server-side applied, which keys on port *and* protocol.
  - **Find it by comparing the release with the live object**, because the rendered diff looks right:
    `helm -n <ns> get manifest <release>` against `kubectl -n <ns> get svc <name> -o yaml`. All 94 Services in the
    deployed releases were compared on 2026-12-28; only `minecraft` differed.
- **A working client does not prove a route works.** Bedrock joins succeeded while the UDPRoute had no backend from 2026-04-12 to
  2026-12-28, and the docs recorded the UDP path as verified. Read the route's own conditions as well as testing the client:
  `Accepted=True` only means the listener took it, `ResolvedRefs=True` means its backend exists.
- **An immutable field of a chart-owned object cannot be fixed by editing Git.** Helm cannot patch `storageClassName`, so the
  upgrade fails and rolls back. With an empty or disposable PVC, do it in this order: `flux suspend helmrelease <app>`, scale the
  Deployment to 0, delete the PVC, merge the fix, `flux resume`, then check the Deployment is back at 1 replica (Helm leaves the
  live 0 because the manifest's replica count did not change) and the new PVC has the right class. A PVC that holds data needs a
  Longhorn backup or restore first.

## Helm 4.3.3 rejects a chart schema that references an external document

From Flux 2.10.2 (helm-controller v1.7.3, Helm v4.3.3) a chart whose `values.schema.json` has a `$ref` to an `http(s)://` or
`file://` document fails validation, so its install or upgrade fails. Same-document references (`#/...`) still work. It is a
security fix ([GHSA-93vf-7wpc-3qjq](https://github.com/helm/helm/security/advisories/GHSA-93vf-7wpc-3qjq)): a chart could make the
controller fetch any URL. Subchart schemas count too.

- **Only the Flux Local *test* job catches it,** because it mounts the Helm from `.mise.toml` over the one in the `flux-local`
  image. That image (v8.4.0, the last release: upstream is sunset) bundles Helm 4.2.2, which follows such references. Proven
  2026-12-13 with a deliberately bad chart: it passes on 4.2.2 and fails on 4.3.3. Keep the `.mise.toml` Helm at or above the
  version helm-controller embeds.
- **An absolute `$id` is not a problem.** app-template 5.3.0 has one (a `raw.githubusercontent.com` URL) but inlines its
  definitions, and it renders on 4.3.3. Look at `$ref`, not `$id` or `$schema`.
- **Checked 2026-12-13, all clear:** the 29 chart versions then in the repo, subcharts included, have no external `$ref`, and
  `flux-local test` passes for every HelmRelease on Helm 4.3.3 with this repo's values.
- **To test a chart bump,** render it with the Helm version the live helm-controller embeds (its changelog names it):

  ```sh
  docker run --rm -v "$DIR:/c:ro" alpine/helm:4.3.3 template x /c/<chart>.tgz -f /c/values.yaml
  ```

- **If a chart fails:** stay on the previous version and ask upstream to inline the definitions. The escape hatch is
  `disableSchemaValidation: true` under both `spec.install` and `spec.upgrade`, which drops all values checking for that app.

## Growing a PVC

Check how the PVC is created before saying a manual resize is needed.

- **Chart template or a `pvc.yaml` in the repo:** edit Git. Raise `persistence.size` in the HelmRelease; Helm patches the PVC,
  every Longhorn class has `allowVolumeExpansion: true`, and Longhorn expands online. `storage/minio` went 50 ➔ 100 ➔ 120Gi
  this way; `recording-annotator-minio` has no separate PVC file.
- **StatefulSet `volumeClaimTemplates`:** immutable and never re-applied to an existing PVC, so the live PVC must be
  patched (and the template changed). Prometheus is the example: 45Gi ➔ 15Gi in the manifest never touched the live claim.
- Shrinking is never supported. Check headroom first ([gotchas-storage](gotchas-storage.md#growing-a-volume-is-rejected-against-scheduled-not-free-space)).

## Chart sources

- **`ghcr.io/home-operations/charts-mirror/<chart>` deprecates silently.** It is a stop-gap: once a project publishes an
  official OCI chart the mirror commits `feat: deprecate <chart>`, stops updating it and prunes it six months later. Nothing in
  `ocirepository.yaml` or Renovate says so, and Renovate sees nothing newer because it reads the same frozen mirror. The
  first symptom is a fetch `not found` (cilium, found 2026-08-23 on #485, seven months after the mirror deprecated it; it now
  pulls from `oci://quay.io/cilium/charts/cilium`). If a mirror tag 404s, check
  `gh api repos/home-operations/charts-mirror/contents/apps` (a missing entry means deprecated) and move to the project's own
  registry. Still on the mirror at the time of writing: `kube-system/metrics-server` and `network/cloudflare-dns`
  (`external-dns`); check them before assuming they are current.
- **Verify an OCI tag against its chart URL.** Grep for the exact `url:` (for example `bjw-s-labs/helm/app-template`) and read
  `tag:` from those matches only. A grep for a bare `tag: 5.1.3` matched an unrelated chart (minecraft) that shared the
  number (#362), the tag did not exist for app-template, and every CI check failed identically with
  `FetchReference ... not found`. When several checks fail the same way, look for one shared cause first.

## Private images and Renovate

Custom apps are built in their own repositories and pushed to `ghcr.io/jasonkoopmans/<app>` (there is no `containers/`
directory here). Those packages are private, so each app needs its own `imagePullSecret` (never shared across Flux
Kustomizations). Renovate runs as the Mend hosted app and reads them through the `hostRules` entry in `.renovaterc.json5`
using the `GHCR_TOKEN` secret from the Mend Developer Portal (a classic PAT with `read:packages`; fine-grained tokens do not
work for GHCR). A new private image under that namespace needs no config. If lookups `401` again, suspect an expired token
before the config. Merge a config change that references a secret only after the secret exists: an undefined one can reject
the whole config.

## Pushing an image from a container on the Mac: `docker login` is invisible to it

Docker Desktop here uses `credsStore: desktop`, so `docker login ghcr.io` keeps the token in the macOS keychain, not in
`~/.docker/config.json`. A container started with `-v ~/.docker:/root/.docker` (skopeo, crane, oras) therefore has no
credentials and fails with an auth error. Pass a token with `write:packages` as an environment variable and hand it to the tool
directly; never write it to a file or expand it into a host command line:

```sh
read -rs GHCR_TOKEN; export GHCR_TOKEN
docker run --rm -e GHCR_TOKEN -v "$PWD/layout:/o:ro" --entrypoint sh quay.io/skopeo/stable \
  -c 'skopeo copy --dest-creds "JasonKoopmans:$GHCR_TOKEN" oci:/o docker://ghcr.io/jasonkoopmans/<name>:<tag>'
```

(`--entrypoint sh` because that image's entrypoint is `/usr/bin/skopeo`.) Host `docker` commands still use the keychain login.
Revoke the token afterwards. A new package under that namespace starts private.

## app-template appends the controller name only when there are two

bjw-s app-template builds a resource name from the release name and appends the controller identifier **only when the release has
more than one controller** (`lib/common/_determineResourceNameFromValues.tpl`, guarded by
`if or (gt $itemCount 1) .Values.global.alwaysAppendIdentifierToResourceName`). A single-controller release named `pocket-bridge`
renders its CronJob as `pocket-bridge`, while `recording-annotator`'s four controllers all get suffixes. Verified with
`helm template`.

- This bit the first draft of the pocket-bridge alert: `cronjob="pocket-bridge-sync"` matched nothing, so the rule never fired and
  its `absent()` companion fired forever and never cleared.
- **Adding a second controller later silently renames the first one's resources**, and every selector that named them goes quiet.
- Render the chart (`helm template`, or flux-local) before writing any PromQL selector, ServiceMonitor or cross-reference that names
  an app-template resource.

## A stray HelmRelease owns objects of the real release: orphan it, never delete it

2026-10-29: `default` held HelmReleases for `envoy-gateway` (v1.7.1, applied by hand 2026-04-11), `mariadb-operator` and
`mariadb-operator-crds` (0.35.0) with no Flux Kustomization owner and no Git source; the real ones live in `network` and
`database`. The envoy one had no Deployment, a Service with no endpoints and a live MutatingWebhookConfiguration
(`envoy-gateway-topology-injector.default`, `failurePolicy: Ignore`) that failed open on every pod bind: about 132 errors and 132
warnings a day on the apiserver the scheduler talks to. Noise only; the working injector was the `network` one.

- **Do not delete the HelmRelease or `helm uninstall`.** Each stray release's Flux inventory contains cluster-scoped CRDs,
  ClusterRoles and webhook configs with the same names as the real release's, annotated as owned by it (envoy: 20 CRDs;
  mariadb-crds: 9). Deleting normally makes helm-controller uninstall them.
- **Orphan it:** suspend the HelmRelease, strip the finalizer `finalizers.fluxcd.io`, delete it. Then remove only the dead webhook
  config and the default-namespace leftovers (Services, stray TLS Secrets); leave the cluster-scoped objects. CRD and ClusterRole
  counts were identical before and after, and the real releases and Flux stayed Ready.
- **A `dependsOn` can point at a stray object by accident.** `database/mariadb-operator` listed `dependsOn: mariadb-operator-crds`
  with `namespace: default`: the stray, never the real `database/mariadb-operator-crds`. It worked until the orphaning, then the
  HelmRelease went `Ready=False: unable to get 'default/mariadb-operator-crds' dependency ... not found` (pods unaffected, the
  release just could not reconcile) and tripped the "Flux clean" gate of the Silo runbooks. #950 corrected the namespace. When
  removing a stray, grep `dependsOn` for its name first.
