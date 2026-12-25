#!/usr/bin/env python3
"""Delete old leftovers of `task longhorn:backup-all` (scripts/longhorn-backup-all.sh).

That script leaves one Snapshot and one S3 Backup per volume and per run, and no
recurring job ever removes them: Longhorn's `retain` counts only what the same
RecurringJob created. This is the cleanup. It touches only objects carrying the
script's own label (trigger-source: manual-pre-upgrade-script), so scheduled
snapshots and hand-made ones (e.g. pre-silo-*) are never candidates.

Longhorn copies that label to spec.labels, not metadata.labels, so
`kubectl -l` cannot select on it; the filtering happens here.

Rules
  Snapshot: older than --max-age-days, its own backup is Completed, and its
            volume is attached and healthy.
            --unbacked also takes a snapshot whose own backup is missing, if the
            volume has a later Completed backup from any source.
            --detached also takes snapshots of detached volumes.
  Backup:   from a run older than the newest --keep-runs full runs, the volume
            still exists, and it has a later Completed backup. A run is "full"
            when it covers at least half as many volumes as the largest run, so
            a single-volume run does not use up one of the kept places.

Lists only, unless --yes is given. Deleting a Backup CR deletes the S3 copy too.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

MARKER = ("trigger-source", "manual-pre-upgrade-script")
# <volume tag>-manual-<epoch>-<pid>-<random>; the epoch is the start of the run.
RUN_RE = re.compile(r"-manual-((\d{10})-\d+-\d+)$")


def marked(obj):
    for part in ("spec", "status"):
        labels = (obj.get(part) or {}).get("labels") or {}
        if labels.get(MARKER[0]) == MARKER[1]:
            return True
    return False


def run_of(name):
    """(run id, epoch) from an object name, or None if it does not parse."""
    m = RUN_RE.search(name)
    return (m.group(1), int(m.group(2))) if m else None


def plan(volumes, snapshots, backups, now, max_age_days, keep_runs, unbacked=False, detached=False):
    """Return a list of (kind, name, volume, mib, delete?, reason)."""
    vols = {v["metadata"]["name"]: v.get("status") or {} for v in volumes}
    states = {b["metadata"]["name"]: (b.get("status") or {}).get("state") for b in backups}
    completed = {}  # volume -> snapshot times of Completed backups (ISO, so they sort)
    for b in backups:
        st = b.get("status") or {}
        if st.get("state") == "Completed" and st.get("snapshotCreatedAt"):
            completed.setdefault(st.get("volumeName"), []).append(st["snapshotCreatedAt"])

    def later_backup(volume, when):
        return bool(when) and any(t > when for t in completed.get(volume, []))

    out = []
    for s in filter(marked, snapshots):
        name, st = s["metadata"]["name"], s.get("status") or {}
        volume = s["spec"]["volume"]
        run, vol = run_of(name), vols.get(volume, {})
        age = (now - run[1]) / 86400 if run else 0
        reason = None
        if not run:
            reason = "name does not match <tag>-manual-<run>"
        elif s["metadata"].get("deletionTimestamp"):
            reason = "already being deleted"
        elif age <= max_age_days:
            reason = "only %.1f days old" % age
        elif states.get(name) != "Completed":
            if not unbacked:
                reason = "its own backup is %s (see --unbacked)" % (states.get(name) or "missing")
            elif not later_backup(volume, st.get("creationTime")):
                reason = "no later Completed backup of this volume"
        if not reason:
            if vol.get("state") == "detached":
                if not detached:
                    reason = "volume is detached (see --detached)"
            elif vol.get("state") != "attached" or vol.get("robustness") != "healthy":
                reason = "volume is %s/%s" % (vol.get("state"), vol.get("robustness"))
        out.append(("snapshot", name, volume, int(st.get("size") or 0) >> 20,
                    not reason, reason or "%.0f days old" % age))

    mine = [b for b in backups if marked(b)]
    runs = {}
    for b in mine:
        run = run_of(b["metadata"]["name"])
        if run and states[b["metadata"]["name"]] == "Completed":
            runs.setdefault(run, set()).add((b.get("status") or {}).get("volumeName"))
    biggest = max((len(v) for v in runs.values()), default=0)
    full = sorted((r[1] for r, v in runs.items() if len(v) * 2 >= biggest), reverse=True)
    # With fewer full runs than we want to keep, nothing is old enough.
    cutoff = full[keep_runs - 1] if len(full) >= keep_runs else 0
    for b in mine:
        name, st = b["metadata"]["name"], b.get("status") or {}
        volume, run = st.get("volumeName"), run_of(name)
        reason = None
        if not run:
            reason = "name does not match <tag>-manual-<run>"
        elif b["metadata"].get("deletionTimestamp"):
            reason = "already being deleted"
        elif run[1] >= cutoff:
            reason = "within the newest %d full runs" % keep_runs
        elif volume not in vols:
            reason = "volume no longer exists; this may be its last copy"
        elif not later_backup(volume, st.get("snapshotCreatedAt")):
            reason = "no later Completed backup of this volume"
        out.append(("backup", name, volume or "?", int(st.get("size") or 0) >> 20,
                    not reason, reason or "older than the newest %d full runs" % keep_runs))
    return sorted(out, key=lambda r: (r[0] != "snapshot", not r[4], r[1]))


def kubectl(ns, *args):
    return subprocess.run(["kubectl", "-n", ns, *args], capture_output=True, text=True)


def fetch(ns, kind):
    r = kubectl(ns, "get", kind + ".longhorn.io", "-o", "json")
    if r.returncode:
        sys.exit("ERROR: cannot list %s: %s" % (kind, r.stderr.strip()))
    return json.loads(r.stdout)["items"]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--max-age-days", type=float, default=3, help="keep snapshots this young (default 3)")
    p.add_argument("--keep-runs", type=int, default=2, help="keep S3 backups of this many full runs (default 2)")
    p.add_argument("--unbacked", action="store_true")
    p.add_argument("--detached", action="store_true")
    p.add_argument("--timeout", type=int, default=600, help="seconds to wait per deletion (default 600)")
    p.add_argument("--yes", action="store_true", help="delete; without it, only list")
    a = p.parse_args()
    if not a.max_age_days >= 0:
        p.error("--max-age-days must be 0 or more")
    if a.keep_runs < 1:
        p.error("--keep-runs must be 1 or more")

    ns = os.environ.get("LONGHORN_NAMESPACE") or "storage"
    volumes, snapshots, backups = (fetch(ns, k) for k in ("volumes", "snapshots", "backups"))
    if not volumes:
        sys.exit("ERROR: no Longhorn volumes in namespace %s; wrong namespace?" % ns)
    rows = plan(volumes, snapshots, backups, time.time(), a.max_age_days, a.keep_runs, a.unbacked, a.detached)
    pvcs = {v["metadata"]["name"]: ((v.get("status") or {}).get("kubernetesStatus") or {}).get("pvcName")
            for v in volumes}

    for kind, name, volume, mib, delete, reason in rows:
        print("%-6s %-8s %-28s %7d MiB  %s  (%s)" % (
            "DELETE" if delete else "keep", kind, (pvcs.get(volume) or volume)[:28], mib, name, reason))
    todo = [r for r in rows if r[4]]
    print()
    for kind in ("snapshot", "backup"):
        n = [r for r in todo if r[0] == kind]
        print("%ss to delete: %d of %d%s" % (
            kind, len(n), sum(r[0] == kind for r in rows),
            ", %.1f GiB per replica" % (sum(r[3] for r in n) / 1024) if kind == "snapshot" else ""))
    print("Sizes are upper bounds: blocks still in use move to the next snapshot, and backups share blocks.")
    if not a.yes:
        print("Listed only. Nothing was deleted; pass yes=true (--yes) to delete.")
        return 0

    failed = 0
    # One at a time: each snapshot deletion makes the replicas merge blocks.
    for kind, name, *_ in todo:
        r = kubectl(ns, "delete", kind + "s.longhorn.io", name, "--timeout=%ds" % a.timeout)
        ok = r.returncode == 0
        failed += not ok
        print("%s %s %s" % ("deleted" if ok else "FAILED ", kind, name if ok else name + ": " + r.stderr.strip()), flush=True)
    print("Deleted %d, failed %d." % (len(todo) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
