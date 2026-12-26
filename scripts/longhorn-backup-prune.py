#!/usr/bin/env python3
"""Delete old leftovers of `task longhorn:backup-all` (scripts/longhorn-backup-all.sh).

That script leaves one Snapshot and one S3 Backup per volume and per run, and no
recurring job ever removes them: Longhorn's `retain` counts only what the same
RecurringJob created. This is the cleanup.

What it may touch: only objects that carry the script's exact label
(trigger-source: manual-pre-upgrade-script) AND a name in the script's format.
Scheduled snapshots, and anything made in the Longhorn UI or by hand, are never
candidates. Longhorn copies that label to spec.labels, not metadata.labels, so
`kubectl -l` cannot select on it; the filtering happens here.

To keep one pair for good, put a metadata label on the Snapshot or the Backup
(either protects both, they share a name):
  kubectl -n storage label backups.longhorn.io <name> home-ops/keep=true

Rules
  Snapshot: older than --max-age-days, its own backup is Completed, and its
            volume is attached and healthy.
            --unbacked also takes a snapshot whose own backup is missing, if the
            volume has a later Completed backup from any source.
            --detached also takes snapshots of detached volumes.
  Backup:   deleted only if ALL of these hold: older than --min-backup-age-days;
            not among the newest --keep-backups Completed script backups of ITS
            volume (counted per volume, because a run can fail for some volumes);
            the volume still exists; the backup was taken after the volume was
            created (a volume can be recreated empty under the same name); and
            the volume has a later Completed backup.

Lists only, unless --delete is given; then it asks before deleting (--yes skips
the question). It refuses while a backup or restore is running, reads the cluster
again before every deletion, stops at the first failure, and at the end waits
until Longhorn has finished merging. Deleting a Backup CR deletes the S3 copy too.
"""
import argparse
import calendar
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

MARKER = ("trigger-source", "manual-pre-upgrade-script")
KEEP = "home-ops/keep"
# <volume tag>-manual-<epoch>-<pid>-<random>; the epoch is the start of the run.
RUN_RE = re.compile(r"-manual-(\d{10})-\d+-\d+$")
SETTLED = ("Completed", "Error", "Unknown")  # any other backup state counts as running
DAY = 86400


def marked(obj):
    for part in ("spec", "status"):
        labels = (obj.get(part) or {}).get("labels") or {}
        if labels.get(MARKER[0]) == MARKER[1]:
            return True
    return False


def epoch(iso):
    """Seconds since 1970 for a Kubernetes timestamp, or None."""
    try:
        return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def busy(volumes, backups):
    """Reasons not to delete anything now: a running backup or restore."""
    out = ["backup %s is %s" % (b["metadata"]["name"], (b.get("status") or {}).get("state") or "starting")
           for b in backups if (b.get("status") or {}).get("state") not in SETTLED]
    return out + ["volume %s is being restored" % v["metadata"]["name"]
                  for v in volumes if (v.get("status") or {}).get("restoreRequired")]


def plan(volumes, snapshots, backups, now, max_age_days=3, keep_backups=2, min_backup_age_days=30,
         unbacked=False, detached=False):
    """Return a list of (kind, name, volume, mib, delete?, reason)."""
    vols = {v["metadata"]["name"]: v for v in volumes}
    by_name = {b["metadata"]["name"]: b.get("status") or {} for b in backups}
    kept = {o["metadata"]["name"] for o in snapshots + backups
            if ((o["metadata"].get("labels") or {}).get(KEEP) or "false") != "false"}
    completed = {}  # volume -> snapshot times of all Completed backups
    script = {}     # volume -> the same, script backups only
    for b in backups:
        st = b.get("status") or {}
        taken = epoch(st.get("snapshotCreatedAt"))
        if st.get("state") == "Completed" and taken:
            completed.setdefault(st.get("volumeName"), []).append(taken)
            if marked(b) and RUN_RE.search(b["metadata"]["name"]):
                script.setdefault(st.get("volumeName"), []).append(taken)

    def later_backup(volume, when):
        return any(t > when for t in completed.get(volume, []))

    def common(obj, taken):
        """The reasons to keep that apply to both kinds."""
        name = obj["metadata"]["name"]
        if not RUN_RE.search(name):
            return "name does not match <tag>-manual-<run>"
        if name in kept:
            return "labelled %s" % KEEP
        if obj["metadata"].get("deletionTimestamp"):
            return "already being deleted"
        if not taken:
            return "no creation time"
        return None

    out = []
    for s in filter(marked, snapshots):
        name, st = s["metadata"]["name"], s.get("status") or {}
        volume, taken = s["spec"]["volume"], epoch(st.get("creationTime"))
        vol = (vols.get(volume) or {}).get("status") or {}
        own = by_name.get(name, {})
        age = (now - taken) / DAY if taken else 0
        reason = common(s, taken)
        if not reason and age <= max_age_days:
            reason = "only %.1f days old" % age
        if not reason and not (own.get("state") == "Completed" and own.get("volumeName") == volume):
            if not unbacked:
                reason = "its own backup is %s (see --unbacked)" % (own.get("state") or "missing")
            elif not later_backup(volume, taken):
                reason = "no later Completed backup of this volume"
        if not reason:
            if vol.get("state") == "detached":
                if not detached:
                    reason = "volume is detached (see --detached)"
            elif vol.get("state") != "attached" or vol.get("robustness") != "healthy":
                reason = "volume is %s/%s" % (vol.get("state"), vol.get("robustness"))
        out.append(("snapshot", name, volume, int(st.get("size") or 0) >> 20,
                    not reason, reason or "%.0f days old" % age))

    for b in filter(marked, backups):
        name, st = b["metadata"]["name"], b.get("status") or {}
        volume, taken = st.get("volumeName"), epoch(st.get("snapshotCreatedAt"))
        age = (now - taken) / DAY if taken else 0
        reason = common(b, taken)
        if not reason:
            created = epoch(vols[volume]["metadata"].get("creationTimestamp")) if volume in vols else None
            if st.get("state") != "Completed":
                reason = "state is %s" % (st.get("state") or "empty")
            elif sum(t > taken for t in script[volume]) < keep_backups:
                reason = "within the newest %d of this volume" % keep_backups
            elif age <= min_backup_age_days:
                reason = "only %.1f days old" % age
            elif volume not in vols:
                reason = "volume no longer exists; this may be its last copy"
            elif not created or taken < created:
                reason = "older than the volume itself; it may hold a previous volume's data"
            elif not later_backup(volume, taken):
                reason = "no later Completed backup of this volume"
        out.append(("backup", name, volume or "?", int(st.get("size") or 0) >> 20,
                    not reason, reason or "%.0f days old, %d newer script backups" % (
                        age, sum(t > taken for t in script[volume]))))
    return sorted(out, key=lambda r: (r[0] != "snapshot", not r[4], r[1]))


def purging(engines):
    """Names of volumes whose replicas are still merging snapshots."""
    return sorted({(e.get("spec") or {}).get("volumeName") or e["metadata"]["name"] for e in engines
                   for s in ((e.get("status") or {}).get("purgeStatus") or {}).values() if s.get("isPurging")})


class Cluster:
    def __init__(self, ns):
        self.ns = ns

    def kubectl(self, *args):
        return subprocess.run(["kubectl", "-n", self.ns, *args], capture_output=True, text=True)

    def get(self, *kinds):
        def one(kind):
            r = self.kubectl("get", kind + ".longhorn.io", "-o", "json")
            if r.returncode:
                raise RuntimeError("cannot list %s: %s" % (kind, r.stderr.strip()))
            return json.loads(r.stdout)["items"]
        with ThreadPoolExecutor(len(kinds)) as pool:
            return list(pool.map(one, kinds))

    def delete(self, kind, name, timeout):
        """Delete and wait until the object is gone. Returns an error text or ''."""
        r = self.kubectl("delete", kind + "s.longhorn.io", name, "--timeout=%ds" % timeout)
        return "" if r.returncode == 0 else r.stderr.strip() or "kubectl failed"


def execute(cluster, todo, now, rules, timeout, say=print):
    """Delete the listed items one at a time. Returns the exit code."""
    deleted = skipped = 0
    for kind, name, *_ in todo:
        # Read everything again: a nightly backup may have started, a replica may
        # have failed, or somebody may have set the keep label since the listing.
        volumes, snapshots, backups = cluster.get("volumes", "snapshots", "backups")
        running = busy(volumes, backups)
        if running:
            say("STOPPED before %s %s: %s. Deleted %d; run it again later." % (kind, name, running[0], deleted))
            return 1
        row = next((r for r in plan(volumes, snapshots, backups, now, **rules) if r[:2] == (kind, name)), None)
        if not row or not row[4]:
            skipped += 1
            say("skipped %s %s: %s" % (kind, name, row[5] if row else "already gone"))
            continue
        error = cluster.delete(kind, name, timeout)
        if error:
            # A timeout does not cancel anything: Longhorn goes on merging. Do not
            # pile the next deletion on top of it.
            say("STOPPED at %s %s: %s" % (kind, name, error))
            say("Longhorn may still be working on it. Deleted %d before that." % deleted)
            return 1
        deleted += 1
        say("deleted %s %s" % (kind, name))
    say("Deleted %d, skipped %d." % (deleted, skipped))

    deadline = time.monotonic() + timeout
    while True:
        merging = purging(cluster.get("engines")[0])
        if not merging:
            say("All snapshot merges are finished.")
            return 0
        if time.monotonic() >= deadline:
            say("STILL MERGING: %s. Do not start an upgrade yet." % ", ".join(merging))
            return 1
        time.sleep(10)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--max-age-days", type=float, default=3, help="keep snapshots this young (default 3)")
    p.add_argument("--keep-backups", type=int, default=2, help="script backups to keep per volume (default 2)")
    p.add_argument("--min-backup-age-days", type=float, default=30, help="keep S3 backups this young (default 30)")
    p.add_argument("--unbacked", action="store_true")
    p.add_argument("--detached", action="store_true")
    p.add_argument("--timeout", type=int, default=1200, help="seconds to wait per deletion (default 1200)")
    p.add_argument("--delete", action="store_true", help="delete what is listed, after a question")
    p.add_argument("--yes", action="store_true", help="with --delete: do not ask")
    a = p.parse_args()
    if not a.max_age_days >= 0 or not a.min_backup_age_days >= 0:
        p.error("ages must be 0 or more")
    if a.keep_backups < 1:
        p.error("--keep-backups must be 1 or more")
    if a.timeout < 1:
        p.error("--timeout must be 1 or more")

    ns = os.environ.get("LONGHORN_NAMESPACE") or "storage"
    cluster, now = Cluster(ns), time.time()
    volumes, snapshots, backups = cluster.get("volumes", "snapshots", "backups")
    if not volumes:
        raise RuntimeError("no Longhorn volumes in namespace %s; wrong namespace?" % ns)
    rules = dict(max_age_days=a.max_age_days, keep_backups=a.keep_backups,
                 min_backup_age_days=a.min_backup_age_days, unbacked=a.unbacked, detached=a.detached)
    rows = plan(volumes, snapshots, backups, now, **rules)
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
    running = busy(volumes, backups)
    if running:
        print("BUSY, deleting would be refused now: " + "; ".join(running))
    if not a.delete:
        print("Listed only. Nothing was deleted; pass delete=true (--delete) to delete.")
        return 0
    if running:
        return 1
    if not todo:
        return 0
    if not a.yes:
        if not sys.stdin.isatty():
            raise RuntimeError("not a TTY and --yes not given; nothing was deleted")
        if input("Permanently delete these %d objects? [y/N] " % len(todo)).strip().lower() not in ("y", "yes"):
            print("Aborted. Nothing was deleted.")
            return 1
    return execute(cluster, todo, now, rules, a.timeout)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        sys.exit("ERROR: %s" % e)
