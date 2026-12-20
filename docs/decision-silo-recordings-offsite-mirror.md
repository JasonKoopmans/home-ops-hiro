# Decision: protect RecordingAnnotator media with an hourly client-side mirror, not Longhorn backups

**Status:** accepted; in effect (checked 2026-12-20: the `:23` run transfers 0 B when nothing changed).
**Where it is enforced:** `kubernetes/apps/storage/recording-annotator-minio/app/recording-annotator-mirror-cronjob.yaml` (its header holds the
reasoning), the PVC class `longhorn-2-no-backup`. **Recovery:** [backup-recovery](backup-recovery.md). **Procedure for a client change:**
[silo-operations](silo-operations.md), *Before merging an `mc` bump*.

## Decision

The `recordings` bucket is copied hourly (`:23`, `America/Chicago`) by `mc mirror --md5` into an S3 bucket with Object Lock in COMPLIANCE
mode. The PVC deliberately has no Longhorn backups; the offsite copy is the backup. `--remove` stays absent.

## Why

- Server-side replication cannot target AWS S3 (MinIO validates a target with a probe only a MinIO server answers). `mc batch` replicate
  reports completed but transfers nothing against an Object-Lock bucket (it omits the checksum S3 requires).
- `--md5` forces a checksum on every PUT; automatic detection did not reliably cover single-part uploads to this bucket.
- Without `--remove`, a deletion or ransomware on the primary does not reach the replica, which is the point of having one.

## Consequences

- RPO is up to an hour, not continuous.
- A client or server change that makes `mc mirror` think existing objects differ writes new versions into the locked bucket, and nobody can
  delete them for the retention period. Any `mc` change gets a dry-run with the new client **before** the PR is merged.
- The shared instance (Thanos, Loki) is not backed up offsite on purpose: its telemetry is accepted as loseable.
