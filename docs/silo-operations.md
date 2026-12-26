# Silo operations: bumping the Silo and `mc` pins

How to bump `pgsty/silo` (and `pgsty/mc`) on the two instances, `storage/minio` (Thanos + Loki) and
`storage/recording-annotator-minio`. This is the live procedure; the swap itself (MinIO to Silo, Oct 2026) is in the
historical runbooks, and *why* Silo is in [minio-exit-assessment](minio-exit-assessment.md). Evidence for the pin:
[silo-qualification](silo-qualification.md). Review of the PR itself: [runbook-review-dependency-pr](runbook-review-dependency-pr.md).

Last run: 2026-12-20, release.2026-11-12 to release.2026-12-16, both instances, no problems (see the worked example at the end).

## What is true of every Silo bump

- **Do not count on going back.** The old 2024 MinIO binary reading Silo-written metadata logs `Unknown xl meta version 3`
  (rehearsed 2026-10-30). A downgrade from one Silo release to the previous one has **not** been tested here. Silo keeps the
  `.minio.sys` format, but some releases add records that older ones may not read, and their notes say rolling downgrade is
  unsupported (2026-09-16, 2026-10-18) or warn against it (2026-11-09). Read the notes for each bump.
- **Flux will roll a failed upgrade back.** `cluster-apps` sets `upgrade.remediation.retries: 2`. Suspending first only
  chooses *when* the upgrade starts; after `flux resume` the rollback still applies. If a release's notes rule out going
  back, do step 0 of [The bump](#the-bump) first
  ([gotchas-flux-helm](gotchas-flux-helm.md#guarding-one-helmrelease-against-rollback)).
- **No Longhorn backups exist for either volume** (class `longhorn-2-no-backup`; `recordings` has its own offsite copy through the hourly
  S3 mirror). The snapshot is the only local undo, and it lives on the same replicas as the data.
- **No probes** on the Silo Deployments, so Flux calls the rollout healthy as soon as the container starts. Read the pod log and
  `/minio/health/ready` yourself.
- Silo and `mc` come as **separate Renovate PRs**, each moving tag and digest together. They are held behind
  `dependencyDashboardApproval` and `automerge: false` in `.renovaterc.json5`. Merge by hand.
- A PR that bumps only `mc` still edits the HelmRelease values, so the HelmRelease revision goes up (2026-12-20: v39 to v40 and
  v13 to v14). No Silo pod restarts, because the `mc` image feeds hook and bootstrap Jobs only. The five bootstrap Jobs carry
  `ssa: IfNotPresent`, so editing them is inert. The one live effect of an `mc` bump is the `recording-annotator-media-mirror` CronJob.

## Before merging

1. Review the PR ([runbook-review-dependency-pr](runbook-review-dependency-pr.md)): release notes for every release in between, the
   Silo advisories, and any new IAM or policy validation. Re-run `scripts/silo-qualify/` (needs Docker, helm, python3 with PyYAML)
   when the pin changes. Note: scripts `02` and `05` do not exercise a new release by themselves (02 checks the fallback image's tooling,
   05 is a rollback test on an older MinIO), so for a real check of a risky bump use the clone rehearsal, section 9 of
   [event-2026-10-31-silo-swap-shared](event-2026-10-31-silo-swap-shared.md).
2. Quiet cluster: `scripts/flux-rollout-check.sh ready`, `kubectl get jobs -A`, no other rollout (two sessions rolled Grafana and
   Silo in parallel on 2026-12-20 and one had to wait), no PR about to merge that touches `storage/**` or `monitoring/**`.
3. Pick the clock. Both instances sit on hiro-cmp-03.
   - Thanos blocks upload at `hh:00:33` of every **odd** UTC hour; start between `hh:20` and `hh:40` of an odd hour, or any time
     the next upload is at least 30 minutes away.
   - The mirror CronJob runs at `:23` every hour (`America/Chicago`, whole-hour offset, so `:23` in UTC too).
   - The weekly Longhorn trim (`longhorn-snapshot-only-trim-job`, **Sunday 03:00 UTC**) marks the latest snapshot and its
     ancestors removed. A snapshot taken before Sunday 03:00Z dies that night; one taken after it lives to the next Sunday.
4. Baseline numbers: bucket objects and bytes (`minio_bucket_usage_object_total`, `minio_bucket_usage_total_bytes`), firing alerts,
   etcd commit latency on hiro-cmp-05 (about 60 ms p99 at rest). On 2026-12-20: Thanos 306 objects and 72.8 GB, Loki 23,357 and
   0.14 GB, recordings 120 and 2.96 GB.
5. **Snapshot both volumes** (Longhorn `Snapshot` CRs are the sanctioned exception to "never apply Flux-managed objects"; they are not
   Flux-managed). Volume names: `kubectl -n storage get pvc minio recording-annotator-minio -o custom-columns=N:.metadata.name,V:.spec.volumeName`.

   ```yaml
   apiVersion: longhorn.io/v1beta2
   kind: Snapshot
   metadata: {name: pre-silo-<yyyymmdd>-shared, namespace: storage}
   spec: {volume: <pvc-... of minio>, createSnapshot: true, labels: {purpose: pre-silo-bump}}
   ```

   Same for `-ra`. Confirm `readyToUse: true` on both. If you cannot create them, stop.
6. `scripts/flux-rollout-check.sh snapshot <file>` (a different thing from the Longhorn snapshot) and keep the path.

## The bump

0. **Only if a release's notes rule out going back:** switch rollback off first. In its own PR, add one scoped patch per release
   (`minio` and `recording-annotator-minio`) in `kubernetes/flux/cluster/ks.yaml`, copying the `longhorn` one. Merge it, then
   confirm both read `RetryOnFailure` before going on:
   `kubectl -n storage get hr minio recording-annotator-minio -o custom-columns=N:.metadata.name,S:.spec.upgrade.strategy.name`.
   Remove the patches in a later PR, once both releases read Ready on the new release.
1. `flux suspend hr minio -n storage` and `flux suspend hr recording-annotator-minio -n storage`.
2. `gh pr merge <n> --squash --match-head-commit <reviewed sha>`. Wait until both HelmReleases show the new tag in `.spec.values.image.tag`
   (`flux reconcile source git flux-system` helps). Nothing rolls while they are suspended.
3. `flux resume hr minio -n storage`, then watch the pod and read its log directly. Only after it is healthy,
   `flux resume hr recording-annotator-minio -n storage`. One at a time. (`flux resume` with a short `--timeout` reports a timeout
   error even though the upgrade proceeds; judge by the pod.)
4. Per instance: new pod Running, log banner shows the new `Version: RELEASE.…`, `imageID` ends with the pinned index digest,
   `kubectl -n storage exec deploy/<name> -- curl -s -o /dev/null -w '%{http_code}\n' http://localhost:9000/minio/health/ready` returns 200.
5. **Stop on any format, IAM or `.minio.sys` error, CrashLoopBackOff, or OOM kill.** `flux suspend hr` the release again and report
   with the logs and the snapshot names. Without step 0, Flux rolls a failed upgrade back by itself once it times out (5 minutes by
   default), and suspending mid-upgrade has not been tested as a way to stop that: check the running image before choosing a rung.
   With step 0, Flux retries the new release every 5 minutes until you suspend it. Recovery: the rollback ladder below (R2 is the dependable one: scale the Deployment to 0,
   revert the volume to the snapshot in Longhorn, then pin the old Silo digest in Git). Never delete the PVC to "restore"; the reclaim
   policy is `Delete`.

## Rollback ladder

Chosen by what the evidence says, not by Flux. Carried forward from section 6 of the shared swap event log, with the rungs that no longer apply marked.
Never `kubectl apply/delete/edit` Flux-managed objects to roll back: change Git, or use the Longhorn UI for volume work.

| Rung | When | Action | Note |
|---|---|---|---|
| R0 | The new pod failed before touching data (image pull, bad flag) | Fix forward in Git. Check the log for `.minio.sys` writes first | RPO 0 |
| R0b | The new Silo fails on the volume with a format or IAM error | Try the previous Silo release (digest from Git history), or `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` (advisory SN-2026-011, chart-native fallback only), on the same volume | Only if the log shows the data was not touched. RPO 0 |
| R1 | Revert the PR so the old binary opens the volume | **Not supported.** Rehearsed 2026-10-30: the 2024 binary reads the data but its scanner logs `Unknown xl meta version 3` on Silo-written metadata | The pre-Silo MinIO image is not kept anyway |
| R2 | Data or metadata damaged, within the snapshot's life | Scale the Deployment to 0, revert the volume to the `pre-silo-<date>-*` snapshot in Longhorn, attach, run the previous (or a fixed) Silo | The dependable undo. Loses what was written after the snapshot: Thanos blocks uploaded since (2 h cadence; the sidecar will not re-upload them, so after Prometheus' 3 d local retention the gap is permanent) and Loki chunks flushed since. RecordingAnnotator media written since is re-pullable from the S3 mirror |
| R3 | Snapshot gone (the Sunday trim ran, or deleted) | No Longhorn backup exists for either volume. Shared: none, telemetry is accepted as loseable. RecordingAnnotator: restore from the S3 mirror ([backup-recovery](backup-recovery.md)) | This is why the snapshot step is not optional |
| R4 | Nothing restorable (no snapshot, shared instance) | Fresh empty PVC and either image, then recreate buckets, users, quotas and lifecycle rules by deleting the five bootstrap Jobs and reconciling: `kubectl -n storage delete job minio-bucket-bootstrap minio-bucket-quota-bootstrap minio-bucket-lifecycle-bootstrap thanos-user-bootstrap loki-user-bootstrap`, then `flux reconcile ks minio -n storage --with-source` | Owner's call: it deletes Flux-managed Jobs, which the repo rule normally forbids; the Jobs carry `ssa: IfNotPresent` and are recreated by the reconcile. Costs all Thanos history beyond Prometheus' 3 d and all Loki history in the bucket. 30-60 min |

Never delete the PVC to "restore": the reclaim policy is `Delete` and removing it deletes the data. A stalled HelmRelease afterwards:
`flux reconcile hr <name> -n storage --reset --force`.

## Verify

| Check | Expect |
|---|---|
| `scripts/flux-rollout-check.sh ready` and the `watch` report | Ready; a list of changed Helm releases that matches the PR |
| Bucket objects and bytes | Equal to baseline, plus new Thanos blocks and Loki chunks |
| `up{job=~"minio.*"}` | all 1 |
| Alerts `ThanosSidecarUploadFailing`, `ThanosCompactorFailing`, `MinioDown`, `MinioPodNotReady`, `MinioS3ServerErrorsHigh` | not firing |
| Thanos sidecar, compactor, store gateway; Loki; the RecordingAnnotator app | no 403 or AccessDenied (new IAM validation arrived in the 12-07 release). Connection errors **during each restart gap** are expected and stop once the pod is up |
| Mirror CronJob `recording-annotator-media-mirror` | `lastSuccessfulTime` within the hour and a log ending `mirror complete` with 0 B transferred. The CronJob keeps only the **last 3 Jobs** (`successfulJobsHistoryLimit: 3`), so "the last 24 runs" cannot be read from Jobs a day later; use `lastSuccessfulTime` and the alert |
| 24 h later: compactor | `increase(thanos_compact_iterations_total[24h])` about 286 (12 an hour), `thanos_compact_halted` 0, `increase(thanos_shipper_upload_failures_total[24h])` 0 |
| 24 h later: `MinioBucketQuotaApproaching` on `observability-thanos` | May fire the day after a bump without being a regression: on 2026-12-21 the bucket grew from 73 GB to 85 GB around 04:00Z (compaction output; cause not confirmed) and settled near 82 GB against the 107 GB (100 GiB) quota. Check the bucket trend before blaming the bump |
| S3 object versions in the Object-Lock bucket | No read-only way exists without the credentials in the Secret, so this is not checked by the 24 h recheck. A 0 B mirror run means none were written |
| Next odd-hour Thanos upload | an `upload new block` line; `thanos_shipper_upload_failures_total` unchanged; `thanos_compact_halted` 0 |
| etcd commit latency, hiro-cmp-05 | back near 60 ms p99 |
| Pod restarts and `OOMKilled` | none; shared limit is 2Gi |

## Before merging an `mc` bump: the mirror dry-run

A client or server change can make `mc mirror` decide existing objects differ; a real run then writes new versions into the COMPLIANCE-locked bucket,
which nobody can delete for the retention period. The CronJob is in the RA Kustomization and is **not** suspended, so once Flux applies the `mc` merge, the
next `:23` run uses the new client with a real `mc mirror --md5`, and nothing can stop it. So **run the dry-run with the new client before merging the `mc` PR**,
and merge only if it plans 0 B. Timing then stops being the safeguard; still avoid merging in the few minutes before `:23`. Do this after the Silo pods are verified (the
dry-run reads the live server). Take the new image from the PR diff of `recording-annotator-mirror-cronjob.yaml`
(`NEW_MC` below, the `docker.io/pgsty/mc:RELEASE…@sha256:…` string), and create a one-off Job from the CronJob with the image swapped and the mirror line wrapped as a
dry-run. This is the sanctioned way: the command is in
[event-2026-10-31-silo-swap-recording-annotator](event-2026-10-31-silo-swap-recording-annotator.md), M11, and the header of `recording-annotator-mirror-cronjob.yaml` says why.

```sh
NEW_MC='docker.io/pgsty/mc:RELEASE.<new>@sha256:<new index digest>'   # from the PR diff
DJ=ra-mirror-dryrun-$(date +%s)
kubectl -n storage create job $DJ --from=cronjob/recording-annotator-media-mirror --dry-run=client -o json \
 | NEW_MC="$NEW_MC" python3 -I -c 'import sys,json,os; d=json.load(sys.stdin); c=d["spec"]["template"]["spec"]["containers"][0]; assert "mc mirror --quiet --md5" in c["command"][2]; c["image"]=os.environ["NEW_MC"]; c["command"][2]=c["command"][2].replace("mc mirror --quiet --md5","mc mirror --dry-run --md5"); print(json.dumps(d))' \
 | kubectl -n storage apply -f -
kubectl -n storage get job $DJ -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'      # must be the NEW image
kubectl -n storage wait --for=condition=complete job/$DJ --timeout=5m ; kubectl -n storage logs job/$DJ
```

Expect `Planned 0 B` and `mirror complete`. **If it lists any object, do not merge the `mc` PR**; fix the cause first. After merging, check the next scheduled run
(Total and Transferred 0 B) and that `RecordingAnnotatorMediaMirrorNotSucceeding` is quiet. The dry-run Job deletes itself after 24 hours.

(The 2026-12-20 run did it in the other order: merged `mc` at `:32`, then dry-ran with the CronJob's already-applied image at `:35`, with the `:23` run 48 minutes away. That order only works with that much slack.)

## Worked example: 2026-12-20 (release.2026-11-12 to release.2026-12-16)

- PRs: #1293 (Silo, both instances; merge `9e3c122f`) and #1292 (mc; merge `e7628bb1`); #1285 (a digest-only `mc` update that edited the same lines) was closed as superseded.
- Snapshots taken 12:23Z (after that day's Sunday trim), `pre-silo-20261216-shared` and `pre-silo-20261216-ra`, both ready within 30 s.
  Both were deleted on 2026-12-25 at the owner's request, so rung R2 is no longer available for this bump.
- Resumed shared `minio` at 12:25Z: Running in about 40 s, serving. RA instance at 12:29Z: serving in about 70 s. No format, IAM or
  `.minio.sys` messages; no restarts; no slow first start on the 74 GB directory.
- The Silo bump was done **without pausing writers** (pocket-bridge, the RecordingAnnotator app and its CronJobs, which the swap runbook M2 to M4
  stop). The RecordingAnnotator app's storage health check reported `MinIO is not reachable` for about 40 s, until 12:30:05Z, then recovered. Loki, the Thanos
  compactor and the Thanos store gateway logged connection errors only in the restart gaps. Nothing was lost (recordings stayed at 120 objects), but this was observed
  once, not proven safe for a long write.
- After: objects Thanos 309 (306 plus new blocks), Loki 23,396, recordings 120; bytes unchanged to within new data; the 13:00Z sidecar upload succeeded;
  the mirror dry-run planned 0 B; the 13:23Z scheduled mirror run transferred 0 B. Alerts firing were only `Watchdog` and an unrelated `LonghornVolumeUsageHigh`.
- Not checked: S3 object versions in the locked bucket (nothing was transferred, so none are expected).
- 24-hour recheck (2026-12-21 13:37Z): 0 restarts and no OOM on either pod; peak memory 481 MiB (shared, limit 2Gi) and 104 MiB (RA); compactor 286
  iterations, not halted, 0 shipper failures, 25 blocks on the store gateway; recordings still 120 objects, Loki 23,340 (compaction churn), Thanos
  320 objects and 82.7 GB; last 3 mirror Jobs 0 B; etcd commit p99 on cmp-05 about 60 ms. Only `MinioBucketQuotaApproaching` fired (see Verify).
- Time from the first snapshot (12:23Z) to the finished dry-run (12:35Z): about 12 minutes, not counting the wait for the Grafana session.
