# Decision: SeaweedFS is the migration target, not now

**Status:** open, deferred. Assessed 2026-08-14; nothing scheduled. **Evidence:** [minio-exit-assessment](minio-exit-assessment.md),
*Options considered* and *Still open*.

## Decision

Stay on Silo for now. If a true migration is needed (the 6-12 month horizon from the August assessment), SeaweedFS is the candidate: the
only option with no hard blocker found (versioning, lifecycle, Object Lock, IAM policy engine and native bucket quota all confirmed in
its docs).

## Cost to expect

Three extra daemons; a rewrite of the bootstrap Jobs, which use `mc admin` and `mc quota` (the dominant cost of leaving MinIO); a
rewrite of the `minio_*` metrics layer (alert rules, dashboards, both bucket Probes); and a check whether the RecordingAnnotator app (the
.NET `Minio` SDK, `Storage__Provider: Minio`) needs a code change. Its source is in a separate repository, and the app side only confirmed
no change was needed for Silo, a weaker claim.

## Revisit when

The assessment records the 6-12 month horizon but no trigger. Suggested, not yet agreed: Silo's maintenance stops or slows, or a release breaks the `mc`/madmin surface the bootstrap Jobs rely on. Add the agreed trigger here and to `docs/revisit-register.md`.
