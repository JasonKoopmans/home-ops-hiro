# LifeOS Grafana

A second Grafana, in the `lifeos` namespace, for personal reporting and
aggregation — separate from `monitoring/kube-prometheus-stack`'s Grafana, which
stays focused on the cluster.

| | monitoring Grafana | LifeOS Grafana |
|---|---|---|
| Hostname | `grafana.${SECRET_DOMAIN}` | `lifeos.${SECRET_DOMAIN}` |
| Chart | bundled in kube-prometheus-stack | `grafana-community/grafana` (standalone, versions independently) |
| Data sources | Thanos, Loki, Prometheus | LifeOS warehouse (Postgres) |
| Database | disposable — rebuild from Git | **load-bearing** — holds UI-authored work |
| Storage class | `longhorn` | `longhorn` (3 replicas + S3 backups) |

---

## Why two planes

The brief was "GitOps as much as possible, but I'll also design things in the
UI." Those pull in opposite directions: anything Grafana provisions from files
is authoritative and overwrites the database on every reconcile, and anything
authored in the browser lives only in the database. Trying to run both against
the same objects produces silent data loss in one direction or drift in the
other.

So they are separated by *folder*, and the boundary is enforced by Grafana
rather than by discipline:

**Git plane — dashboards provisioned from ConfigMaps** in
`kubernetes/apps/lifeos/grafana/app/`. Each one names its folder with a
`grafana_folder` annotation; `GitOps` is the convention, but any folder name
works. The provider sets `allowUiUpdates: false`, so Grafana disables Save on
these dashboards. Data sources and plugins declared in the HelmRelease live here
too.

**UI plane — everything authored in the browser.** Dashboards, folders,
playlists, alert rules, API tokens, preferences, plugins installed from the
catalogue. All of it in Grafana's SQLite database on the PVC.

Draft in the UI plane. Promote what proves useful into the Git plane.

### What is enforced, and what is convention

Worth being exact, because the difference matters when something looks wrong:

- **Enforced, per dashboard.** A dashboard loaded by the provider cannot be
  saved from the browser. A UI edit to a Git-managed dashboard is impossible, so
  a reconcile can never throw your work away.
- **Convention, per folder.** Folder names are *not* reserved. Nothing stops an
  admin creating a database dashboard inside the `GitOps` folder, and it would
  behave like any other UI dashboard — editable, invisible to Git.

So folder membership is a strong hint about provenance, not proof of it. When
you actually need to know, check Dashboard settings → JSON Model (provisioned
dashboards are marked read-only there) or look for a matching ConfigMap in the
app directory. `task lifeos:dashboard:list` reports where a dashboard *sits*,
not where it came from.

### What this means for the volume

The monitoring instance's PVC is a cache — delete it and Flux rebuilds the
instance exactly. This one's is not: the UI plane exists nowhere else. It
therefore uses the default `longhorn` class (3 replicas, recurring backups to
`s3://hiro-longhorn-backups`), and **must not** be moved to a `-no-backup`
class. Restores go through the Longhorn UI — restore the backup to a new volume,
then point the PVC at it. (`docs/backup-recovery.md` is specific to
recording-annotator and does not cover this app.)

`GF_SECURITY_SECRET_KEY` (from the SOPS secret) encrypts credential rows inside
that database. Set it once. Rotating it makes every already-encrypted row —
including any data source configured through the UI — permanently unreadable.

---

## Promoting a dashboard from UI to Git

```sh
task lifeos:dashboard:list                                  # find the uid
task lifeos:dashboard:export uid=<uid> [folder=Finance]     # write the ConfigMap
git add -A && git commit -m "feat(lifeos): add <name> dashboard"
```

The export strips the dashboard's `id` and `version` (database-local
bookkeeping), keeps its `uid`, writes
`kubernetes/apps/lifeos/grafana/app/dashboard-<uid>.yaml`, and registers the
file in that directory's `kustomization.yaml`.

Filenames come from the **uid, not the title** — titles are neither unique nor
stable, so a title-derived name would collide between two similarly-named
dashboards and would strand the old file whenever one was renamed. The title
goes in a comment at the top of the generated file.

Once Flux has reconciled, **delete the UI copy**. Otherwise the dashboard exists
twice under the same uid and Grafana's provisioner and the database fight over
it.

Two things to check on the way through:

- **Template variables.** Grafana writes them as `${var}`, which Flux's
  `postBuild` substitution will happily replace with nothing. Escape each `$` as
  `$$` in the committed ConfigMap. The export script reminds you.
- **Data source references.** Panels must reference a data source by `uid`, not
  by name. Provisioned sources here carry explicit uids for exactly this
  reason.

### Editing a promoted dashboard

Edit the ConfigMap and let Flux reconcile — the browser will not let you save.
For heavier redesigns: copy the dashboard to a UI folder (Dashboard settings →
Save As), rework it there, re-export, delete the copy.

---

## Data sources

**LifeOS Warehouse** (`uid: lifeos-warehouse`) — a Postgres database on the
shared CNPG cluster in the `database` namespace, written by n8n and read here
through `lifeos_reader`, a role with `SELECT` on curated views only, nothing on
the raw landing tables ingestion writes to. Same principle as everywhere else
in this app: the thing that reports on data cannot mutate it, or reach further
into it than it needs to. Full design — the layering, the roles, the ingest
contract — is in `docs/lifeos-warehouse.md`. Postgres is a data source type
built into Grafana, so no plugin was needed for this one.

Nothing else is provisioned, and adding a second follows the same rule that got
this one built:

- **Credentials belong in Git** → add the source to `datasources:` in
  `helmrelease.yaml` with an explicit `uid`, and its secret to
  `secret.sops.yaml`. Provisioned sources are locked for editing in the UI.
- **Just trying something out** → configure it in the UI. It is stored encrypted
  in the database (under `GF_SECURITY_SECRET_KEY`) and backed up with the
  volume. Move it into Git when it becomes load-bearing.

The `uid` is the part that matters. Dashboard JSON references data sources by
uid, so a stable one is what lets a dashboard exported into Git keep working
after a reprovision.

Cluster metrics are deliberately *not* wired in. If a personal dashboard ever
wants them, add Thanos as a second data source
(`http://thanos-query.monitoring.svc.cluster.local:10902`) rather than moving
the dashboard to the monitoring instance.

---

## Plugins

None are declared. Grafana's built-in data sources — Postgres included — cover
what this instance needs, and every declared plugin is downloaded from
grafana.com in the container entrypoint, which would make a cold start depend on
external egress. Worth keeping that property as long as it's free.

Plugin admin is left **enabled** in `grafana.ini` on purpose — trialling a data
source plugin from the UI is part of how this instance is meant to be used. But
a UI-installed plugin only exists on the PVC: anything that earns a permanent
place has to be added to a `plugins:` list in the HelmRelease, or a rebuild
comes up without it and every dashboard depending on it breaks.

---

## Operating notes

- **Access** is internal-only (`envoy-internal`), single local admin account,
  sign-up and org creation disabled. There is no OIDC provider in the cluster
  yet; when one arrives this is a natural early consumer.
- **Metrics**: the instance ships a ServiceMonitor and is scraped by the
  existing Prometheus — `serviceMonitorSelectorNilUsesHelmValues: false` means
  cluster-wide discovery, so nothing in `monitoring/` needed to change.
- **Ordering**: the app's `ks.yaml` depends on `kube-prometheus-stack` purely
  for the `monitoring.coreos.com` CRDs that the ServiceMonitor needs.
- **Restarts**: the HelmRelease carries `reloader.stakater.com/auto: "true"`,
  so a change to any Secret the pod actually references — `grafana-secret` or
  the warehouse's `warehouse-credentials` — rolls the pod without manual
  intervention. `auto` rather than naming one Secret because the pod now
  depends on two of them; an explicit-name annotation would only watch
  whichever one it names.
- **The admin password in the Secret is bootstrap-only**, and this is the one
  piece of the setup that behaves counter-intuitively. Grafana writes that
  password into its database when it first creates the admin user and never
  reads it again — the stored hash wins on every later start. Edit the Secret
  and the pod restarts, everything looks successful, and **the old password
  still works**. To actually rotate:

  ```sh
  kubectl -n lifeos exec deploy/grafana -- \
    grafana cli admin reset-admin-password '<new-password>'
  ```

  Then update the Secret to match. That step is load-bearing, not tidiness: the
  dashboard sidecar authenticates to Grafana with these same two keys to call
  the provisioning-reload endpoint, so a stale Secret leaves it 401-looping in
  the logs. Not fatal — the provider re-scans its path every 30s regardless —
  but it turns dashboard reloads into a polling delay and buries a genuine error
  in noise.

  (`secret-key` behaves the opposite way: it *is* read from the environment on
  every start, which is exactly why it must never change.)
- **Chart source**: the standalone Grafana chart left `grafana/helm-charts` on
  2026-01-30 and is now maintained at `grafana-community/helm-charts`, pulled
  here over OCI from `ghcr.io/grafana-community/helm-charts/grafana`. Note the
  provenance change — that is a community org, not `grafana/`. The monitoring
  instance's Grafana still comes from the kube-prometheus-stack bundle and is
  unaffected, so the repo now carries two Grafana chart sources.
- **Chart bumps are never auto-merged.** `.renovaterc.json5` excludes
  `kubernetes/apps/lifeos/**` from automerge, for the same class of reason as
  Longhorn: a chart bump carries a Grafana app-version bump, Grafana migrates
  its schema forward on start, and rolling the chart back does not roll the
  database back. Take a Longhorn snapshot, then merge by hand.
- **No external dependency to become ready.** With no plugins declared, nothing
  is downloaded at startup — the pod needs only its image and its PVC. Adding a
  `plugins:` entry would change that: `GF_INSTALL_PLUGINS` downloads from
  grafana.com in the entrypoint, so a cold start with no egress would fail the
  container. Worth weighing before adding one.
- **Plugin admin is enabled**, which means a Grafana admin can install
  arbitrary plugins — including backend plugins, which are binaries that
  execute in the pod. That is a deliberate trade for UI-driven work on an
  internal-only, single-admin instance, but it is a wider door than anything
  else in this repo opens. Turn it off in `grafana.ini` if that stops being
  worth it.

---

## Sharing a dashboard or panel without login

Three separate mechanisms answer "no-auth" here — pick by what you're actually
exposing:

| Need | Mechanism | Auth |
|---|---|---|
| Someone with the link views one dashboard | **Public dashboards** (built in, Grafana 13.x) | none |
| Embed a live panel `<img>` in another webapp | `/render/d-solo/...` PNG endpoint | still requires a session cookie or service-account token |
| Embed a live panel `<iframe>` in another webapp | Public dashboard + `allow_embedding` | none, but needs a `grafana.ini` change not yet made |

### Public dashboards (no code change needed)

1. Open the dashboard → **Share → Share externally** → "Anyone with the link".
2. Copy the URL: `https://lifeos.${SECRET_DOMAIN}/public-dashboards/<accessToken>`.
   Anyone who can reach that host (i.e. on the LAN — see below) loads it with
   no login. Append `?kiosk` for a chrome-free view.
3. Toggle time-range picker / annotations visibility per share, if wanted.
4. Revoke from the dashboard's Share menu, or **Dashboards → Shared
   dashboards** for the full list.

Limits worth knowing before relying on one:

- **Dashboard-level only** — there's no per-panel public link. To expose one
  panel, put it alone on a small dashboard and share that.
- **Expression queries aren't supported**, and template variables are mostly
  unsupported. Check the dashboard actually renders on the public URL before
  handing out the link.
- **The share is a database row, on the UI plane described above** — Git can't
  recreate it, and it survives only via the Longhorn backup like everything
  else in that plane. Don't treat a public-dashboard link as reproducible from
  this repo.

### Still LAN-only, on purpose

[`httproute.yaml`](../kubernetes/apps/lifeos/grafana/app/httproute.yaml) attaches
`lifeos.${SECRET_DOMAIN}` to `envoy-internal` only. "No auth" via public
dashboards means no auth *for anyone on the home network* — it does not put
this instance on the public internet. Don't move it to `envoy-external` to
make a link work off-LAN; that's a deliberate, separate decision this doc
hasn't made.

`auth.anonymous` in [`helmrelease.yaml`](../kubernetes/apps/lifeos/grafana/app/helmrelease.yaml)
stays `enabled: false`. Public dashboards are the intended door because they
scope access to one dashboard; flipping anonymous access on would expose the
whole org instead.

### Image renderer limits and render times

Measured 2026-12-20 (renderer v5.12.15, Grafana 13.4.0). A render takes about 5 s for a text-only dashboard and
7-8 s for the habit and todo dashboards, one at a time. About 5 s of that is fixed: Chromium start, the renderer's 1 s
`browser.readiness.prior-wait` and its readiness checks. Before JIT was turned off in the warehouse
([lifeos-warehouse](lifeos-warehouse.md), *Query speed and why JIT is off*) the same dashboards took up to 17 s.

The v5 renderer always admits `RATE_LIMIT_MIN_LIMIT` (default 3) concurrent renders, whatever memory is left, and
one render peaks near 300Mi, so a burst of 5 OOMKilled the pod under the original 512Mi limit. The HelmRelease sets
`RATE_LIMIT_MIN_LIMIT`, `RATE_LIMIT_MAX_LIMIT` (the concurrency cap) and `RATE_LIMIT_MAX_AVAILABLE` (**raw bytes**:
`1Gi` fails to parse and crash-loops) so excess requests get a fast `429` instead. The numbers and their evidence
are in the comment above `env:` in `helmrelease.yaml`.

- A `429` returns in under 1 ms. The `mcp-grafana-lifeos` client retries it about three times in roughly 3 s and
  then gives up, which is shorter than one render, so a rejected render is a failed one. Space calls out.
- Grafana itself gives up on a render after about 30 s (`rendering.serverTimeout`, a 500).
- v5.12.15 has no setting to keep Chromium running between requests (checked 2026-12-20 with
  `grafana-image-renderer server --help`); `prior-wait` is a delay before capture, not a keep-alive.
- Read the peak with `kubectl -n lifeos exec deploy/grafana-image-renderer -- cat /sys/fs/cgroup/memory.peak`.

### Embedding a panel in another webapp

The chart's `imageRenderer` (see the comment above `imageRenderer:` in
`helmrelease.yaml`) exposes
`/render/d-solo/<uid>?panelId=<id>&width=...&height=...` for a plain PNG. That
endpoint is **not** public-dashboard-aware — it still requires Grafana auth.
The intended path: the *other* webapp's backend calls the render URL
server-side with a Viewer-role service-account token, then serves/proxies the
PNG to its own frontend same-origin. Not a browser-side `<img>` pointed
directly at this instance.

A live `<iframe>` of a public-dashboard URL is blocked by Grafana's default
`X-Frame-Options`. Fixing that needs `security.allow_embedding: true` added to
the `grafana.ini` block in `helmrelease.yaml` — not done as of this writing,
since nothing embeds a LifeOS panel yet.

---

## What actually protects this data

Worth being precise, because this app's resilience story is weaker than the
Postgres one next door and it should be a known quantity rather than a surprise.

| Failure | Covered by | Gap |
|---|---|---|
| Pod or node loss | Longhorn 3-replica volume, pod reschedules | none |
| Volume loss | Longhorn recurring backup to `s3://hiro-longhorn-backups` | restores to the last recurring backup, not to a point in time |
| Accidental dashboard deletion (Git plane) | Git history | none |
| Accidental dashboard deletion (UI plane) | Longhorn backup only | anything since the last backup is gone |
| Bad chart upgrade migrating the schema | Manual merge + a snapshot you remember to take | not automated |
| Logical corruption of `grafana.db` | Longhorn backup only | no logical export, no PITR |

The honest caveat: a Longhorn backup of a **live SQLite file is
crash-consistent, not transactionally consistent**. SQLite is built to survive
exactly that (it recovers via its journal on next open), so this is normally
fine — but it is a weaker guarantee than `database/postgres` gets, and there is
no restore drill for it.

Two things partly close the gap today: promoting dashboards into Git moves the
highest-value content out of the database entirely, and `LonghornVolumeUsageHigh`
already alerts on the volume filling. Neither covers alert rules or preferences.

**The real fix, when the reporting warehouse lands:** point Grafana's backend at
the existing CNPG cluster (`database/postgres`) instead of SQLite. It already
has nightly base backups, continuous WAL archiving to AWS S3 and a 7-day
recovery window, so this app's state would inherit PITR for a handful of lines
of config. Two preconditions: CNPG's backups are still marked **unverified**
pending a restore drill (`docs/plan-cloudnative-pg.md` §1b), and the migration
itself is a one-way data move that needs its own snapshot. Not a v1 change, but
the right destination.

Building the dashboards themselves (panel patterns, date boundary traps, Todoist semantics) is `docs/lifeos-dashboards.md`.

## Editing a dashboard's JSON Model by hand

Settings ➔ JSON Model on Grafana v13.2.1 has constraints that took three wrong attempts to find (2026-09-05). This is for a
one-off direct edit; the `task lifeos:dashboard:export` promotion flow targets the classic ConfigMap shape and is unaffected.

1. **The editor validates against the V2 dashboard schema**, whatever is stored (this instance's dashboards are stored as
   classic/V1). Panels live under `spec.elements` (keyed by an id such as `"panel-1"`) plus `spec.layout` (a `GridLayout`
   referencing elements by name), not `panels[]`. `spec.annotations` is a flat array. A panel's query fields (`rawSql` etc.)
   nest under `elements.<id>.spec.data.spec.queries[].spec.query.spec`, and a query's datasource is `{name: "<uid>"}` with the
   plugin type in a sibling `group` field, not `{type, uid}`.
2. **Do not hand-author the shape: pull it.** `GET /apis/dashboard.grafana.app/v2beta1/namespaces/default/dashboards/<uid>`
   returns Grafana's own conversion of the stored dashboard (check `status.conversion.failed: false`). The classic
   equivalent is the `v1beta1` path. This is more reliable than the grafana.com docs, which lag the shipped schema.
3. **The tab refuses metadata edits on an existing dashboard** ("Editing dashboard metadata is not yet supported"), even when the
   pasted values are byte-identical. Strip `metadata` to `{"name": "<uid>"}` and drop the read-only `status` block.
4. **`apiVersion` must be the unsuffixed `dashboard.grafana.app/v2`**, not the `v2beta1` the API serves it as.
5. **A threshold step's base `value` must be a real number** (`0`), not `null`, which the editor's validator rejects.
