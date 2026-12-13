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
| Talos or Kubernetes | Not this page: `talos/AGENTS.md` and [runbook-talos-rolling-upgrade](runbook-talos-rolling-upgrade.md) |

## 1. Find out what really changes

1. Read the PR diff, the Flux Local comments, and the comment on the matching `.renovaterc.json5` rule: it says why the update is held.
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

Exit 0 means every Flux resource that is not suspended is Ready and observed. It does not look at the rest, so also check:

- no other rollout, node work, backup or restore drill is running (`kubectl get jobs -A`), and no related PR is about to merge
- firing alerts, and etcd commit latency on hiro-cmp-05 (about 60 ms p99 at rest on 2026-12-13):
  `histogram_quantile(0.99, sum by (le, instance) (rate(etcd_disk_backend_commit_duration_seconds_bucket[5m])))`
- the way back: can it be rolled back, or is it one-way and needs a backup?

Take the snapshot first, then merge (only with the owner's go-ahead for this PR):

```sh
scripts/flux-rollout-check.sh snapshot "$SCRATCH/before.json"
gh pr merge <n> --squash --match-head-commit <reviewed sha>
```

## 6. Watch it settle

```sh
git fetch origin && scripts/flux-rollout-check.sh watch "$SCRATCH/before.json" <merge commit>
```

It waits until Flux has fetched and applied that commit and everything has stayed Ready for a minute, then lists the Helm releases
that changed, releases with failures, pods that started, containers that restarted and controller errors since the snapshot.
**Everything is also Ready in the minute before Flux notices the merge,** so a plain "all Ready" check right after merging proves
nothing; pass the commit.

Compare the list with what step 1 predicted. A Helm release you did not expect to change is a finding. Then:

- confirm the new version is the one running (`kubectl get deploy -o wide`, or the operator's status)
- look at the alerts again, and separate new ones from those firing before the merge
- look at etcd on hiro-cmp-05 again. Several image pulls at once on its slow disk pushed commit latency to about 1.4 s for roughly
  three minutes after #1245, and the API server there failed a probe. It recovered by itself. If it does not, use
  [runbook-node-disk-slow](runbook-node-disk-slow.md)

If something is stuck: [runbook-flux-not-ready](runbook-flux-not-ready.md). Record a lesson that outlives this update in the
matching gotchas doc.
