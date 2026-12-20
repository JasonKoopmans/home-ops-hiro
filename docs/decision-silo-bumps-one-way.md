# Decision: Silo upgrades are one-way, merged by hand behind a snapshot

**Status:** accepted 2026-11 (after the swap soak); last exercised 2026-12-20.
**Procedure:** [silo-operations](silo-operations.md). **Evidence:** [event-2026-10-31-silo-swap-shared](event-2026-10-31-silo-swap-shared.md)
section 9 (old binary on a Silo-written clone) and section 6 (rollback ladder).

## Decision

Treat every Silo release bump as irreversible. Renovate holds `pgsty/silo` and `pgsty/mc` behind `dependencyDashboardApproval` with
`automerge: false`; a custom regex manager moves tag and digest together, and Silo and `mc` are separate PRs. Before merging, take a Longhorn
snapshot of both volumes and `flux suspend hr` both HelmReleases; resume them one at a time and read the pod log yourself.

## Why

- Silo writes persistent metadata. The 2024 binary read the data but logged `Unknown xl meta version 3` on Silo-written metadata
  (rehearsed 2026-10-30), so rung R1 (revert the PR) is not a rollback. Rolling downgrade is unsupported.
- `upgrade.disableWait` was removed (#960), so Flux can now roll a failed upgrade back, onto a binary the volume has already moved past.
- The Deployments have no probes, so Flux calls the rollout healthy as soon as the container starts.
- Neither volume has Longhorn backups (class `longhorn-2-no-backup`), so the snapshot is the only local undo.

## Consequences

- The real undo is rung R2: scale to 0, revert the volume to the snapshot, pin the old Silo digest in Git. The owner decides when.
- No copy of the pre-Silo MinIO image is kept (its registries stopped serving it; the optional ghcr.io export was never done).
- Silo also adds policy-validation changes (bare ARN prefixes rejected, `s3:DeleteObjectVersion` required for explicit version deletes);
  read the release notes for each bump.
