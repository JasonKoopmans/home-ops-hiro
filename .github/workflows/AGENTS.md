# CI workflows (`.github/workflows/`)

> Area rules for the workflows. Repo-wide rules are in `.github/copilot-instructions.md`.

Flux Local is the only real gate. The rest report and never fail the build.

| Workflow | Purpose |
|---|---|
| **Flux Local** | **The primary (and only real) CI gate.** Runs `flux-local test` and posts `flux-local diff` for HelmReleases and Kustomizations on every PR touching `kubernetes/**`, `.mise.toml`, the workflow itself, `.github/public-hostnames.yaml`, `scripts/check-public-hostnames*.py` or `scripts/longhorn-backup-prune*.py` (the list is `files:` in its pre-job). On any other PR the test and diff jobs are skipped and `Flux Local Success` still passes. The test job renders with the Helm pinned in `.mise.toml`, mounted over the older one in the flux-local image; the diff job still uses the bundled one. The test job also fails when a PR publishes a hostname missing from `.github/public-hostnames.yaml` (`docs/public-exposure.md`), and when the tests of `scripts/longhorn-backup-prune.py` fail (it deletes backups). |
| **Security Scan** | Report-only. Runs KubeLinter (manifest misconfigurations) and Kubescape (NSA framework compliance score) against Helm-rendered manifests, plus gitleaks (accidental plaintext secrets) against the raw repo. On PRs touching `kubernetes/**` and weekly (for score-over-time tracking). Findings never fail the build — they post to the run's **step summary**, not a PR comment. The *render* step can: it retries 3 times (20s, 40s), then the job goes red and no findings are produced. It is not a required check (the `protect-main` ruleset requires only `Flux Local Success`), so a red Security Scan alone does not block a merge. |
| **CRD Upgrade Check** | Report-only. Runs on PRs touching `**/helmrelease-crds.yaml` (the CRD charts that version independently of their operator image). Compares the old and new chart's CRDs for removals, dropped served/storage versions and schema deltas, then dry-runs every rendered CR against a disposable kind cluster running the new CRDs. Posts to the step summary and a PR comment; never fails the build. See `docs/crd-upgrade-check.md`, including the list of things it deliberately does not verify. Local equivalent: `task crd:check`. |
| **Image Vulnerability Scan** | Report-only. Trivy CVE scan of every container image referenced in the rendered manifests. Weekly + manual dispatch only (not per-PR — image CVEs don't change with unrelated PRs). Results in the step summary. |
| **Labeler / Label Sync** | PR auto-labeling housekeeping. |

## Reading the Flux Local diff comments

The bot comments on a PR (`add-pr-comment` markers `<pr>/kubernetes/helmrelease` and `<pr>/kubernetes/kustomization`) are **not** the Files Changed tab.
`flux-local diff` renders `main` and the PR checkout and diffs the *rendered* objects, so a one-line chart bump can touch many of them.
Files Changed shows the text you edited. The comments show what the cluster would receive.

- **`kustomization` comment:** the Flux-level change. For a chart bump it is the `version:` line, the same one line as Files Changed.
- **`helmrelease` comment:** every object the new chart renders differently (images, Jobs, NetworkPolicies). This is where behaviour changes
  appear. #1278 (Longhorn 1.13.0 to 1.13.1) was +1/-1 in Files Changed and 8 changed objects here, including a dropped NetworkPolicy port
  rule that no values file mentions. Read it for every chart bump; do not stop at the version line.
- Pushing again updates the same comment (the marker is the `message-id`). The diff runs with `--unified 6 --limit-bytes 10000` and strips
  `helm.sh/chart`, `checksum/config`, `app.kubernetes.io/version` and `chart`, so version-label-only churn is hidden and a very large
  diff is cut off. The full text is also in the job's step summary.
- A comment can be absent: no comment is posted when the diff is empty, and the step is `continue-on-error`.
- **A comment can be out of date.** When a later push makes the diff empty, the old comment stays as it was. Compare its time with the last
  run, and trust that run's step summary.
- **It can show another PR's change, reversed.** The PR side is GitHub's merge with `main` from when the run was triggered; the other side is
  `main` when the job starts. A PR that merges in between looks undone: #1413 "removed" `tika-ner`'s KEDA setup, which #1410 had merged 13 seconds
  after #1413 was opened (2026-12-24). Merging #1413 would not have undone anything. If `git diff --name-only origin/main...HEAD` does not list the
  app, it is this. To see exactly what merging would change, run
  `git merge-tree --write-tree HEAD origin/main` and pass the tree id it prints to `git diff origin/main <id>`. A new run clears it (then see the point above). Being behind `main` is not the cause.

## Statically linting manifests (gotcha)

Most apps here (~38/41) are `HelmRelease` + `chartRef`, so the YAML committed under `kubernetes/apps/**` is Helm *values*, not rendered Pod/Deployment specs. A generic linter pointed at that YAML directly (KubeLinter, Checkov, Kubescape, etc.) mostly won't see anything meaningful — it needs the fully Helm-templated output. Render first with the same mechanism the Flux Local and Security Scan workflows already use:

```sh
flux-local build all --enable-helm --output-file rendered.yaml kubernetes/flux/cluster
```

(defaults to `--skip-secrets`/`--skip-crds`, so no SOPS age key is needed). Feed `rendered.yaml`, not the source tree, to any static analysis tool. Running flux-local in Docker (including from a git worktree), rendering one HelmRelease and diffing it against main, and schema-checking a field are in [`docs/runbook-local-render.md`](../../docs/runbook-local-render.md).

## A red Flux Local with `503` or a timeout on a chart is an upstream outage, not your change

Flux Local Test renders **every** HelmRelease in the repo, not only the ones a PR touches. So one chart registry being
down turns every open PR red at once, including a one-line image bump. Flux Local Diff only renders what changed and stays
green, which is the tell. A red Security Scan with `flux-local render failed after 3 attempts` is the same cause.

Seen 2026-11-07 (#993, #994, #995): Codeberg answered `503` for
`oci://codeberg.org/k8s-gateway/charts/k8s-gateway` from about 12:40 to at least 12:43 UTC. Flux Local Test, Flux Local
Success and Security Scan failed on all three Renovate PRs together; PRs opened half an hour later passed, and a rerun of
the failed jobs turned all three green with no change.

**One red PR on its own can still be the network.** On 2026-12-26 only #1432 failed: the runner's DNS timed out looking up
`charts.longhorn.io` (`168.63.129.16:53: i/o timeout`; that address is the runner's own resolver, not the chart host). Later
runs and a rerun passed with no change.

Triage, in order:

1. Read the failing line: `gh run view <run> --job <job> --log-failed | grep -E "FetchReference|status code|Unable to get an update|i/o timeout"`.
   The first two are how OCI charts fail, the third is a classic `HelmRepository` (`helm repo update`). A `503`, `502`,
   `timeout` or `connection reset` is the outage. A `401`/`404` or a template error is real: the PR or a chart change broke it.
   A `403` can be either: Codeberg returned one on 2026-11-12, and runs about 8 hours later passed. It is not retried.
2. Check that several unrelated PRs failed at the same minute (`gh pr list --json number,statusCheckRollup`). The same
   registry and chart in each log confirms it. A single red PR does not rule it out (see above).
3. Probe the chart itself, the way CI pulls it: `helm show chart oci://<registry>/<path> --version <v>` (for Codeberg,
   `oci://codeberg.org/k8s-gateway/charts/k8s-gateway --version 4.0.1`). Success prints the chart metadata; a `503` is still
   the outage. Do not probe `https://<registry>/v2/`: it answers `401` (an auth challenge) even while the manifest backend
   returns `503`, so it reads as recovered when it is not (2026-12-06: reruns were launched on that signal and failed again).
4. Once it answers, `gh run rerun <run-id> --failed` for each red run. Do not push an empty commit or edit the PR.
   **A green rerun can deploy:** with auto-merge on, the PR merges at once and Flux rolls the app (#1432 did). Check first with
   `gh pr view <pr> --json autoMergeRequest`.

Ignore `flag provided but not defined: -variables` / `Usage: envsubst` in the *Post job cleanup* of the Security Scan log.
It prints on every run, passing ones included, and is not the failure.

Every chart source is a dependency of every PR's CI: ghcr.io, quay.io (cert-manager, cilium), mirror.gcr.io (envoy-gateway),
codeberg.org (k8s-gateway) and the ten classic `HelmRepository` hosts. Checked 2026-11-07. Neither workflow has a registry
cache or a mirror. Both retry up to 3 times with 20s and 40s waits, which absorbs a blip (a runner DNS timeout failed #1432 on
2026-12-26) but not an outage like the one above. Security Scan retries any failure. Flux Local Test retries only when the
output matches `network_error` in `flux-local.yaml` (timeouts, resets, `429`, `5xx`); a `401`, `403`, `404`, `no such host` or
template error fails on the first attempt. A CI-time outage does not touch the cluster; `docs/k8s-gateway.md` covers the
runtime exposure.
