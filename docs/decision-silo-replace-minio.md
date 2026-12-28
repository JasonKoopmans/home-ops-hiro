# Decision: replace MinIO with Silo on both instances

**Status:** accepted 2026-10; done 2026-10-31 (#900 shared, the RecordingAnnotator instance the same weekend; soak cleanup #960/#961).
**Evidence and history:** [minio-exit-assessment](minio-exit-assessment.md) (the full options table and lock-in inventory),
[silo-qualification](silo-qualification.md), the two swap runbooks (historical). **Procedure now:** [silo-operations](silo-operations.md).

## Decision

Run `docker.io/pgsty/silo` (the pgsty fork's successor to `pgsty/minio`) on `storage/minio` and `storage/recording-annotator-minio`,
pinned by `tag@sha256`, using the official chart `minio` 5.4.0 with only `image.repository` and `tag` changed.

## Why

- The chart is frozen: 5.4.0 resolves to server `RELEASE.2024-12-18`, the last chart release minio/minio published.
- On 2026-10-04 anonymous pulls of `quay.io/minio/{minio,mc}` began returning 401 and the old server image was cached on only one or two
  nodes, so a reschedule could leave Thanos and Loki without storage.
- Silo keeps `mc`, madmin and the `minio_*` metrics, so the bootstrap Jobs, alert rules and dashboards needed no rewrite.

## Options ruled out

SeaweedFS (kept as the future target, see [decision-silo-seaweedfs-later](decision-silo-seaweedfs-later.md)), Garage (no
write-without-delete shape, no versioning, so no Object Lock), RustFS (five 2026 CVEs including an IAM privilege escalation), Ceph RGW
(out of proportion), AIStor Free (single node, revocable licence). Details: minio-exit-assessment, *Options considered*.

## Consequences

- Silo moves are one-way: [decision-silo-bumps-one-way](decision-silo-bumps-one-way.md).
- Silo now publishes its own chart, `oci://ghcr.io/pgsty/charts/silo` (checked 2026-12-28). We stay on the frozen `minio` 5.4.0: it works, and
  only the image needs updates. Before any switch, read that chart's README on pinning the existing resource names, and add the chart to the
  Silo rule in `.renovaterc.json5`: no rule holds it today, so its minors would auto-merge.
- A copy of the old MinIO image is not kept; going back is a snapshot revert or backup restore only.
- CVE-2026-33322 (OIDC) never applied here: no OIDC or LDAP is configured.
