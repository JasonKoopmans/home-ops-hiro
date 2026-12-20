# Silo / MinIO: where things are

An index. It holds no facts of its own; it says which document holds each one. Pattern: live reference in one file per topic, one
short decision record per decision (rationale and consequences, not procedure), and historical runbooks kept as the record of what was done.

## I want to…

| Task | Start here |
|---|---|
| Bump the Silo or `mc` pin | [silo-operations](silo-operations.md) |
| Review the bump PR | [runbook-review-dependency-pr](runbook-review-dependency-pr.md), then [silo-qualification](silo-qualification.md) |
| Recover recordings or the index | [backup-recovery](backup-recovery.md) |
| Understand why we are on Silo, or what comes next | [decision-silo-replace-minio](decision-silo-replace-minio.md), [decision-silo-seaweedfs-later](decision-silo-seaweedfs-later.md) |
| Roll back after a bad bump | [decision-silo-bumps-one-way](decision-silo-bumps-one-way.md), then the rollback ladder in [silo-operations](silo-operations.md) |

## Decisions

| Decision | Status |
|---|---|
| [decision-silo-replace-minio](decision-silo-replace-minio.md) | accepted, done 2026-10-31 |
| [decision-silo-bumps-one-way](decision-silo-bumps-one-way.md) | accepted, last exercised 2026-12-20 |
| [decision-silo-recordings-offsite-mirror](decision-silo-recordings-offsite-mirror.md) | accepted, in effect |
| [decision-silo-seaweedfs-later](decision-silo-seaweedfs-later.md) | open, deferred |

## History (what was done, when; event logs, not procedures)

| Event | Where |
|---|---|
| Swap of the shared instance, 2026-10-31 (#900) | [event-2026-10-31-silo-swap-shared](event-2026-10-31-silo-swap-shared.md) |
| Swap of the RecordingAnnotator instance, 2026-10-30/31 | [event-2026-10-31-silo-swap-recording-annotator](event-2026-10-31-silo-swap-recording-annotator.md) |
| Bump to release.2026-11-12, 2026-11-14 (#1049/#1050) | one line in minio-exit-assessment, *What the swap established* |
| Bump to release.2026-12-16, 2026-12-20 (#1293, #1292) | worked example in [silo-operations](silo-operations.md) |
| July 2026 compactor eviction and ghost-block loop | [incident-thanos-compactor-disk-pressure](incident-thanos-compactor-disk-pressure.md) |
