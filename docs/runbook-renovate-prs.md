# Runbook: merging Renovate PRs and maintenance windows

The schedule, the rate limit and the rule about annotations are in the Renovate section of
`.github/copilot-instructions.md`. These are the situations where merging needs more care.

- **The Saturday wave is a hazard for Saturday maintenance windows.** The schedule has no `timezone`, so it is UTC: roughly 26-33 PRs between about 01:50Z and 22:30Z, up to 4 an hour, most merging within 15 minutes (automerge is gated only on Flux Local), cluster workloads included. Before a Saturday window or its Friday-evening prep, have the owner pause Renovate in the Mend portal, or sweep at T-0: `gh pr list --author app/renovate --state open`, `gh pr merge --disable-auto <n>` on each, and confirm nothing merged in the last 30 minutes.
- **A chart pinned in two places gets two PRs.** `kube-prometheus-stack`, `external-dns` and `envoy-gateway` are also pinned in `bootstrap/helmfile.d/00-crds.yaml` (and its `.j2` template), so a release produces one PR for that helmfile and one for the HelmRelease with the same version in the title (#799 and #800 were 91.9.0 ➔ 92.10.1). The helmfile is "extract CRDs, never apply" and lives outside `kubernetes/`, so its PR changes nothing in the cluster and Flux Local skips the test and diff. Review and merge the HelmRelease PR first, watch it land, then merge the bootstrap one so the two pins stay equal. A merge reaches the cluster within a minute or two; there is no need to run `flux reconcile`. `kube-prometheus-stack` has a third PR (its CRD chart) and a required order: see *Prometheus stack* below.
- **Some updates are never auto-merged** — `automerge: false` rules in `.renovaterc.json5`, each with a comment saying why: Longhorn and LifeOS (one-way), the Prometheus CRD chart (one-way, merged first), the Flux Operator group (restarts the controllers), Talos and Kubernetes versions in `talos/topf.yaml` (applied by hand, so a merged bump only makes Git claim a version the nodes are not running), the topf version in `.mise.toml` (it decides which Talos defaults get rendered at the next apply), Cilium minor/major, Multus (part of pod networking), Bookshelf (parked at 0 replicas, so nobody would see a bad bump until its next start), KEDA and its HTTP add-on (a coming add-on release removes `HTTPScaledObject`, which the sleeping apps use), and KRR in both places it is pinned (the devcontainer tool can break its install, and the rightsizer job's image can change the numbers it proposes: [plan-rightsizing](plan-rightsizing.md), *Changing a script or bumping KRR*). Merge those by hand when you are ready to roll them. A new dependency of that kind needs its own rule.
- **Every image under `kubernetes/apps/mcp/` is merged by hand too**, and `mcp-proxmox` waits for approval on the Dependency Dashboard. See *MCP images* below.
- **The `minio` Helm chart is merged by hand** (the shared MinIO and the recording-annotator one). Upstream is archived and 5.4.0 is its last release, so a PR for it is a surprise to investigate, and it would restart Silo on its data volume. Silo's own images wait for approval on the Dependency Dashboard: [decision-silo-bumps-one-way](decision-silo-bumps-one-way.md).
- **Alloy stays on auto-merge, on purpose** (owner's decision, 2026-12-28), although it is the only log shipper and Flux Local never runs it. It keeps no data that matters, so a rollback is safe, unlike Silo or Longhorn. The DaemonSet replaces one pod at a time, so a version that rejects the config should stall on the first node and be rolled back (not tried). The `Alloy*` alerts cover failed config loads, dropped entries and stopped shipping. Nothing automatic catches a version that stays healthy but parses logs differently: if that ever happens, hold the minors, and run the pipeline test in `kubernetes/apps/monitoring/alloy/AGENTS.md` before merging each one.

## Prometheus stack: CRDs first, stack later

One upstream release pair makes three PRs (for example #1020, #1025 and #1024: CRDs 32.0.2 ➔ 33.0.2, stack 92.22.0 ➔ 93.3.0):

| PR | Pin | Effect in the cluster |
|---|---|---|
| `prometheus-operator-crds` | `kube-prometheus-stack/app/helmrelease-crds.yaml` | new CRD schemas |
| `kube-prometheus-stack` chart | `kube-prometheus-stack/app/helmrelease.yaml` | new operator, Alertmanager, node-exporter; Prometheus and Alertmanager probably restart (new config-reloader image) |
| `kube-prometheus-stack` image | `bootstrap/helmfile.d/00-crds.yaml` and its `.j2` | none |

**Keep them separate.** A Renovate group would be one commit, so Flux would apply the CRDs and the chart in one reconcile with no soak between them, and `dependsOn` only checks that the CRD release is Ready. The soak is the point of the split. Upstream also says to apply CRDs before upgrading the chart; running the old operator against the new CRDs for a few days is the test.

**Why the CRD PR is never auto-merged.** The CRD chart renders its CRDs as templates (checked on 32.0.2 and 33.0.2, with no `helm.sh/resource-policy: keep`), so Helm treats them as ordinary release objects. A failed upgrade can be rolled back by Flux's remediation, which re-applies the old schemas; that may fail, or be unsafe once objects were written under the new ones. Removing the release would delete the CRDs and every object of those kinds. That is the Longhorn and Silo reasoning: no unattended merge. The two rules in `.renovaterc.json5` set the order: the CRD PR opens on any day (not only Saturday) and waits for you, and the stack PRs wait until the release is 5 days old.

**Procedure**

1. Read the CRD PR's *CRD Upgrade Check* comment (`docs/crd-upgrade-check.md`). CI runs it against a disposable kind cluster (`--mode=apiserver`), which evaluates CEL, but it is report-only: a HIGH finding does not fail the build. Read every HIGH, and any WARN on a field this cluster uses (`alertmanagerConfiguration`, the receivers in `alertmanagerconfig.yaml`, the rule CRDs). If its *Skipped* section says Tier 3 did not run (the report on #1020 said so), CEL was not evaluated: run `task crd:check:apiserver` locally before merging. It also does not check live objects, operator compatibility or the operator's admission webhook.
2. Merge the CRD PR by hand on a quiet day, not around a maintenance window. Wait until `flux -n monitoring get hr kube-prometheus-stack-crds` is Ready, then read the versions on the CRDs themselves: `kubectl get crd -o custom-columns='NAME:.metadata.name,VERSION:.metadata.annotations.operator\.prometheus\.io/version' | grep monitoring.coreos.com`.
3. Let it soak at least 2 days. All read-only:
   - The CRD versions from step 2 are unchanged (see *Known gaps*).
   - `kubectl -n monitoring logs deploy/kube-prometheus-stack-operator --since=24h | grep -iE 'error|fail'` finds nothing new.
   - `kubectl get crd alertmanagerconfigs.monitoring.coreos.com -o jsonpath='{.status.storedVersions}'` gains no version you did not expect.
   - `prometheus_config_last_reload_successful` and `alertmanager_config_last_reload_successful` are 1, and every rule is `health: ok` (the recipe is in `kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md`, *Listing what already alerts*).
4. Merge the stack PR. A major is manual anyway. Afterwards check that the CRD versions did not move, that Prometheus and Alertmanager came back and `alertmanager_notifications_failed_total` is not rising.
5. Merge the bootstrap pin last, once the stack has landed, so the two pins stay equal.

**Known gaps**

- **A minor or patch stack PR auto-merges on Saturday whether or not the CRD PR was merged.** The age floor guarantees time since release, not a merged CRD PR. Merge the CRD PR early in the week; if it is still open on Saturday, run `gh pr merge --disable-auto <stack PR>`.
- **The stack ships its own CRDs; `crds.enabled: false` in its values is what keeps them out** (#1415). The chart bundles 10 CRDs in a `crds` subchart, and `cluster-apps` (`kubernetes/flux/cluster/ks.yaml`) forces `crds: CreateReplace` onto every HelmRelease, which overrides the release's own `crds: Skip`. Confirmed on the live cluster (2026-12-24): #1262 moved the CRDs to 0.96.0, then a values-only change to the stack (#1412) put all 10 back to 0.95.2 three minutes later, while `kube-prometheus-stack-crds` still showed Ready at 34.0.0. **A Ready CRD release does not prove its CRDs are the live ones.** If the value is ever removed, or the CRDs are already old, re-apply the CRD release (a cluster write, so the owner's call): `flux reconcile helmrelease kube-prometheus-stack-crds -n monitoring --force` (worked on 2026-12-24: all 10 back at 0.96.0 within a minute; check the versions after).
- **The 5-day age floor and the 2-day soak are guesses.** Revisit them after about three release pairs: if a CRD change ever broke something the soak should have caught, lengthen them. The age floor on the bootstrap image is also unproven: if no bootstrap PR appears beside the stack PR, look for it on the Dependency Dashboard under pending or awaiting release age.

## MCP images: no automerge, digest pins

The nine images under `kubernetes/apps/mcp/` are third-party servers that hold credentials (a PVE API token, a kube ServiceAccount, n8n and Grafana keys, a database URI), and Flux Local never runs them. The rule *Never auto-merge MCP images* in `.renovaterc.json5` (placed after the global minor/patch automerge so it wins) opens their PRs but never merges them; `mcp-proxmox`, whose token can delete the cluster's own VMs, opens no PR until you tick its box on the Dependency Dashboard (*Pending Approval*). The app-template chart in those directories is excluded and still auto-merges like every other app's.

**Digests.** The image values are `tag: <version>@sha256:<index digest>`, the multi-arch index digest (not a per-platform one). Renovate's flux manager reads and rewrites this natively in app-template HelmReleases (no custom manager, unlike Silo), and `pinDigests: true` on the MCP rule makes it open a pin PR for any image still unpinned. Dry run on 2026-12-06 (Renovate 44.192.2): a pinned tag is parsed with its digest; a newer version comes back as `newValue@newDigest`; a tag re-pushed under the same version comes back as a `digest` update. The index digests of `mcp-kubernetes`, `mcp-postgres`, `mcp-n8n`, `mcp-prometheus`, `mcp-playwright` and `mcp-freshrss` match the ones in the supply-chain review's appendix, which were read separately. `mcp-proxmox` was pinned in #1213 (v0.7.2, on its new owner's path). The two `mcp-grafana` apps were pinned by Renovate's own pin PR (#1225). A proxmox bump past v0.7.2 must also re-check the `MCP_TOOL_ALLOWLIST` names: an unknown name stops the server starting, and a new tool stays off until listed.

**Before merging an MCP bump,** read the release notes and check the release is not minutes old (ghcr gives Renovate no release date, so the cooldown below does not protect these images). For `mcp-proxmox`, also check that the image's provenance names a build in the expected repository and that its `revision` label equals the tag's commit.

## Cooldown (`minimumReleaseAge`)

`.renovaterc.json5` holds every update back for 3 days (5 for the Prometheus stack). Whether that works depends on whether the registry gives Renovate a release timestamp. Checked 2026-12-06 with `renovate --platform=local --dry-run=lookup` (Renovate 44.192.2, official image, whole repo, with older versions staged to force updates):

| Datasource | Timestamp | Age gate |
|---|---|---|
| Docker Hub (`docker.io`) | yes | holds young releases (a 2-day-old freecad major and a 0-day `pgsty/mc` were held) |
| Helm repositories (longhorn, cloudnative-pg, grafana, prometheus-community) | yes | works |
| GitHub tags and releases (GitHub Actions, mise `aqua:` tools, regex managers) | yes | works (a 0-day `k9s` was held) |
| npm, PyPI, node (mise) | yes | works |
| ghcr.io (images and OCI charts), mcr.microsoft.com, quay.io (Cilium, cert-manager, Thanos), mirror.gcr.io (Envoy Gateway), codeberg.org (k8s-gateway) | **no** | **none**: with `timestamp-required` every such update is marked pending ("do not have a releaseTimestamp"); with `timestamp-optional` (set) they pass at once |
| Digest and pin updates, any registry | no | not gated (a digest has no release date) |

An authenticated ghcr lookup gave the same result, so a token does not help. `lscr.io` had no updates in the test, so it is unchecked.

**Why `timestamp-optional`.** The default, `timestamp-required`, would stop every update from the registries marked *none* above: every ghcr, quay and mcr image and OCI chart (Cilium, cert-manager, Envoy Gateway, k8s-gateway and the rest), silently. The price is that the cooldown does not apply to them, and that includes the 5-day hold on the bootstrap pin of `kube-prometheus-stack` (an OCI image on ghcr): #1207 merged 22 seconds after it opened with its `renovate/stability-days` check pending. The check is not required by the `protect-main` ruleset (only *Flux Local Success* is), so a PR that opens while the check is pending can still auto-merge. #1205 (a GitHub Actions digest, 3-day rule) did the same 19 seconds after opening.

**`internalChecksFilter: "strict"`** stops that: a held update opens no PR and shows on the Dependency Dashboard under *Pending Status Checks*. It held on the scheduled runs after the change (checked 2026-12-24).

**Ticking a box under *Pending Status Checks* is a merge, not a preview.** It creates the PR with `renovate/stability-days` still PENDING, and if a rule automerges that update, platform automerge merges it as soon as *Flux Local Success* passes. On 2026-12-19 seven PRs (#1286 to #1290, #1295, #1296) merged this way within minutes of their boxes being ticked, one of them a release less than two days old. So tick only what you would merge by hand right now, one box at a time. A pending check on a merged PR means someone forced it, not that `strict` failed.

**Security fixes.** `vulnerabilityAlerts` has `minimumReleaseAge: null`, so a PR for a reported advisory skips the cooldown. It fires only for advisories GitHub reports for ecosystems Renovate can match, which does not include docker or Helm packages. For those, bump the pin by hand, or tick the update's box on the Dependency Dashboard to create it before it is aged (which may merge it at once, see above).

## Is Renovate tracking this?

Renovate skips a dependency it cannot resolve without a warning: no PR ever comes. Do this check after adding a classic Helm chart, or when an app has had no update for a long time.

**The usual cause for a chart** is `skipReason: unknown-registry`. Renovate matches a HelmRelease to its HelmRepository by name **and** namespace in the raw files, before Kustomize adds a namespace. If `sourceRef.namespace` is set, `helmrepository.yaml` must state the same `metadata.namespace`. Both KEDA charts and the recording-annotator `minio` chart were skipped this way until #1483 and #1485.

**Run it over the whole repo, never a few directories.** The HelmRepository can live in another app: `alloy` uses the `grafana` one in `loki/app/`, so a run without that directory reports `alloy` as skipped when it is not.

From the repo root, on a scratch copy of the committed tree (checked 2026-12-28, Renovate 45.56.3):

```sh
D=$(mktemp -d); mkdir "$D/repo"; git archive HEAD | tar -x -C "$D/repo"
python3 - "$D/repo/.renovaterc.json5" <<'EOF'
import re, sys
p = sys.argv[1]; s = open(p).read()
# The GHCR token is a Mend secret and does not exist here.
s = re.sub(r'\n\s+(username: "JasonKoopmans"|password: "\{\{ secrets\.GHCR_TOKEN \}\}"),', '', s)
# Last rule wins: skip image lookups. Drop this line to check an image.
i = s.rindex('  ],', 0, s.index('  customManagers: ['))
s = s[:i] + '    {matchDatasources: ["docker"], enabled: false},\n' + s[i:]
open(p, 'w').write(s)
EOF
git -C "$D/repo" init -q && git -C "$D/repo" add -A
docker run --rm -v "$D/repo:/repo" -w /repo -e LOG_LEVEL=debug -e LOG_FORMAT=json \
  -e RENOVATE_ENABLED_MANAGERS='["flux"]' -e GIT_CONFIG_COUNT=1 \
  -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*' \
  ghcr.io/renovatebot/renovate:latest renovate --platform=local --dry-run=lookup > "$D/log"
python3 - "$D/log" <<'EOF'
import json, sys
for line in open(sys.argv[1]):
    if 'packageFiles with updates' not in line: continue
    for f in json.loads(line)['config'].get('flux', []):
        for d in f['deps']:
            if d.get('datasource') == 'helm' or d.get('skipReason') == 'unknown-registry':
                print(f['packageFile'], d['depName'], d.get('currentValue'), d.get('skipReason') or 'ok',
                      [u.get('newVersion') for u in d.get('updates', [])])
EOF
```

- No output at all usually means Renovate saw no files: they must be added to Git in the copy, and `safe.directory` must be set.
- Without the Docker line, two runs side by side had not finished after 6 minutes.
- No update offered does not prove the lookup works. Set an older `version:` in the copy, run again, and expect the current one to be offered.

**The dry run does not show whether an update would auto-merge.** Ask Renovate's own rule code, with the package you care about:

```sh
cat > "$D/automerge.mjs" <<'EOF'
import fs from 'fs';
const R = '/usr/local/renovate/';
const JSON5 = (await import(R + 'node_modules/json5/lib/index.js')).default;
const { applyPackageRules } = await import(R + 'dist/util/package-rules/index.js');
const { packageRules } = JSON5.parse(fs.readFileSync('/c.json5', 'utf8'));
const dep = { depName: 'minio', packageName: 'minio', datasource: 'helm', manager: 'flux',
  currentValue: '1.0.0', packageFile: 'kubernetes/apps/storage/minio/app/helmrelease.yaml' };
for (const updateType of ['patch', 'minor', 'major']) {
  const r = await applyPackageRules({ packageRules, ...dep, updateType }, 'update');
  console.log(updateType, 'automerge =', r.automerge ?? false);
}
EOF
docker run --rm -v "$PWD/.renovaterc.json5:/c.json5:ro" -v "$D/automerge.mjs:/automerge.mjs:ro" \
  ghcr.io/renovatebot/renovate:latest node /automerge.mjs
```

These are Renovate's internal paths, so a new release can move them. It reads only this file's `packageRules`, not the presets in `extends`. After any edit, also run `renovate-config-validator` from the same image; its *Config migration necessary* warning is not a failure (checked 2026-12-28).
