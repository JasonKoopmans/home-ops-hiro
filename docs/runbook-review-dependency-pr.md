# Runbook: review a dependency-update PR

Decide whether a version bump is safe to merge, then watch it land. First used on #1245 (flux-operator 0.64.0 to 0.65.0,
2026-12-13), which supplies the examples. Merge order, paired PRs and the Saturday wave are in
[runbook-renovate-prs](runbook-renovate-prs.md); this page is about judging one PR.

## How much review does it need?

| Update | Review |
|---|---|
| Digest, or a patch of one ordinary app | Flux Local diff and release notes |
| Minor or major of an app with state | Steps 1 to 5; look for one-way data migrations and take a backup first |
| Anything with `automerge: false` in `.renovaterc.json5`, or a cluster-wide component (Flux, Cilium, Longhorn, cert-manager, Envoy Gateway, Prometheus CRDs) | All steps |
| The shared **app-template** chart (every `ocirepository.yaml` whose `url:` is the bjw-s `app-template` chart; 36 releases changed on 2026-12-21) | Steps 1 to 6. The chart is low risk, but one merge rolls every app at once and stalls cmp-05's etcd for minutes: see [runbook-node-disk-slow](runbook-node-disk-slow.md), *Worked example, 2026-12-21* |
| Talos or Kubernetes | Not this page: `talos/AGENTS.md` and [runbook-talos-rolling-upgrade](runbook-talos-rolling-upgrade.md) |

**Date-based versions** (`cloudflared`, CloudBeaver, Silo's `RELEASE.…`, Kdenlive): "major" or "minor" records when a release was
cut, not how risky it is. A new year reads as a major, and a breaking change in June reads as a minor that the auto-merge rule in
`.renovaterc.json5` can take. Judge by the release notes.

## 1. Find out what really changes

1. Read the PR diff, the Flux Local comments (they diff the *rendered* output, so they show far more than Files Changed: [how to read them](../.github/workflows/AGENTS.md#reading-the-flux-local-diff-comments)), and the comment on the matching `.renovaterc.json5` rule: it says why the update is held.
2. Read the release notes for **every** version between the old and new one, not only the last.
3. Compare the upstream tags. Release notes leave things out:

   ```sh
   gh api repos/<owner>/<repo>/compare/<old-tag>...<new-tag> --jq '.files[].filename'
   ```

   The compare API stops at 300 files; clone the repository into the scratchpad for a larger range.
4. Render the old and new chart with the same values and diff them. Look at CRDs, RBAC, flags, defaults, resource requests and
   immutable fields. How to render: [runbook-local-render](runbook-local-render.md).

## 2. Follow the bundled versions

Write down each component the update carries, its old and new version, and repeat step 1 for each one that moved. #1245 looked
like an operator bump. It also moved Flux from 2.10.1 to 2.10.2 (`distribution.version` is the range `2.x`), therefore
helm-controller to v1.7.3, therefore Helm to 4.3.3, which rejects charts the old one accepted. The PR diff showed none of that.

## 3. Look for trouble reported since the release

Search open and recently closed upstream issues, for the bundled components too:

```sh
gh search issues --repo <owner>/<repo> --updated '>=<release date>' '<version or symptom>' --limit 30
```

An open bug need not block the merge, but it can set the conditions. helm-controller#1676 (a restart in the middle of an upgrade can
lose the release history) is why step 5 requires a quiet cluster.

## 4. Test against this repository

For each breaking change or stricter rule you found, ask whether anything here triggers it, and prove the answer:

- Use this repository's real values, not chart defaults. Flux Local on the PR does that; locally use
  [runbook-local-render](runbook-local-render.md).
- Use the tool version the cluster will run. CI's Helm comes from `.mise.toml`; if the update changes the Helm that
  helm-controller embeds, bump it there as well.
- Include a case that **should** fail. A check that has never failed proves nothing: the bad chart schema passed on the old Helm
  and failed on the new one, which is how the CI gap was found.
- Static checks miss what only Flux or a node rejects: [gotchas-flux-helm](gotchas-flux-helm.md), *Static validation misses*.

Then report: the concerns, each with its evidence and a way to handle it; anything not verified; and new features that fit this
repository. A feature is a separate PR.

## 5. Check the cluster is quiet, then merge

```sh
export KUBECONFIG="<main checkout>/kubeconfig"
scripts/flux-rollout-check.sh ready
```

Exit 0 means every Flux resource (FluxInstance included) is Ready and every Deployment, StatefulSet, DaemonSet and operator-owned
pod is fully rolled out; suspended resources are listed, not checked. A lone
`Progressing` Kustomization is usually its hourly reconcile: run it again. It knows nothing about the following, so also check:

- no other rollout, node work, backup or restore drill is running (`kubectl get jobs -A`), and no related PR is about to merge
- firing alerts, and etcd commit latency on hiro-cmp-05 (about 60 ms p99 at rest on 2026-12-13):
  `histogram_quantile(0.99, sum by (le, instance) (rate(etcd_disk_backend_commit_duration_seconds_bucket[5m])))`
- the way back: can it be rolled back, or is it one-way and needs a backup? For Longhorn itself, run `task longhorn:backup-all` first, and
  `task longhorn:backup-prune` 3 days after ([gotchas-storage](gotchas-storage.md#pre-upgrade-backups-stay-until-you-prune-them))
- the clock. Longhorn recurring jobs (all UTC; Central is UTC-6 in winter): default backup 02:45 (about 20 min), weekly backup Sunday 10:00, tsdb snapshot
  04:15, snapshot-only 05:00, default snapshot every 6 h at :15, scratch trim 01/07/13/19:30, tsdb trim 03/09/15/21:00. Do not
  merge a wide rollout inside the backup window or the hour around 04:15-05:15: a backup that loses an S3 lock leaves a volume
  without that night's restore point ([gotchas-storage](gotchas-storage.md), *A backup job can fail on S3 lock contention*).
  Mid-morning Central (13:30-16:00Z) clears the backup and snapshot jobs; only a quick trim job (scratch 13:30, tsdb 15:00) overlaps.
- if the PR head moved since you reviewed it (Renovate rebases), re-read the checks on the new SHA and pass that SHA to
  `--match-head-commit`. Take a fresh `snapshot` just before merging; a stale one makes `watch` list other people's merges.

Take the snapshot and read its output: a suspended app will not receive the update, and `watch` does not wait for workloads that were
already unhealthy. Note the path it prints.

```sh
scripts/flux-rollout-check.sh snapshot "$(mktemp -d)/before.json"
```

Only if that succeeded, and only with the owner's go-ahead for this PR, merge:

```sh
gh pr merge <n> --squash --match-head-commit <reviewed sha>
```

## 6. Watch it settle

```sh
scripts/flux-rollout-check.sh watch <snapshot path> <merge commit>
```

It waits until Flux has applied that commit and Flux and the workloads have been healthy for four polls in a row (about a minute), riding
out API errors. Then, or after `WATCH_TIMEOUT` (900 seconds; raise it for Longhorn or Cilium), it reports the Helm releases that changed
or failed on the way, pods created, containers restarted or stuck (init containers too) and controller errors. Exit 1: settled, but a
release failed on the way. Exit 3: timed out, read the report. A controller that was replaced only shows its new pod's log; the output
says so, and Loki has the old one. A failure that came and went between two polls can be missed; "more than one revision" is the hint.
**Everything is also Ready in the minute before Flux notices the merge,** so a plain "all Ready" check right after merging proves
nothing; pass the commit.

Compare the list with what step 1 predicted. A Helm release you did not expect to change is a finding. Then:

- confirm the new version is the one running (`kubectl get deploy -o wide`, or the operator's status)
- look at the alerts again, and separate new ones from those firing before the merge
- for a chart with many metrics (kube-prometheus-stack, Cilium, Longhorn, Envoy Gateway), a few hours later, compare head series
  with the trigger under *When to run it* in [runbook-prometheus-cardinality](runbook-prometheus-cardinality.md): upgrades add names
- look at etcd on hiro-cmp-05 again. Several image pulls at once on its old spinning disk (an SSD since 2026-12-26) pushed
  commit latency to about 1.4 s for roughly three minutes after #1245, and the API server there failed a probe. It recovered by itself. If it does not, use
  [runbook-node-disk-slow](runbook-node-disk-slow.md)

**Worked example: #1284 (app-template 5.3.0 to 5.4.0, 2026-12-21).** Review: the bump carries only `common` 5.3.0 to 5.4.0 (adds
`volumeMode: Block`, a `.Values` type fix, faster rendering); no HelmRelease here uses `volumeMode` or `volumeDevices`; Flux Local
posted no HelmRelease diff, so the rendered output was unchanged. Merged 13:35Z; `watch` exit 1: 36 releases changed, `bookshelf` and
`guacamole` hit the 5 m Helm timeout, rolled back and upgraded on the retry; etcd on cmp-05 spiked to 1.6 s and recovered within
about 10 minutes. Detail and numbers: [runbook-node-disk-slow](runbook-node-disk-slow.md). Exit 1 here was a retried release,
not a failed update: read *Helm releases that failed on the way* against `kubectl -n <ns> get hr` before calling it bad.
Alerts afterwards were all older ones (`KubeJobFailed` for last night's backup, `LonghornVolumeUsageHigh`, `MinioBucketQuotaApproaching`).

**Asked to watch after the merge already happened?** `watch` compares against a snapshot taken before the merge, so it cannot be
used. Instead: run `scripts/flux-rollout-check.sh ready`; confirm the app's Kustomization has applied the merge commit and the
HelmRelease history shows the new version; compare alerts with what fired 24 hours earlier. Then look again at what the update
changed **after any later merge to the same app**: on 2026-12-24 a CRD upgrade passed its checks and was overwritten minutes later
by the next merge ([runbook-renovate-prs](runbook-renovate-prs.md), *Prometheus stack*).

If something is stuck: [runbook-flux-not-ready](runbook-flux-not-ready.md). Record a lesson that outlives this update in the
matching gotchas doc.
