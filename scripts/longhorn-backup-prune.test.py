#!/usr/bin/env python3
"""Tests for longhorn-backup-prune.py. Run: python3 scripts/longhorn-backup-prune.test.py"""
import importlib.util
import pathlib
import time
import unittest

path = pathlib.Path(__file__).with_name("longhorn-backup-prune.py")
spec = importlib.util.spec_from_file_location("prune", path)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

DAY = 86400
NOW = 1800000000
LABELS = {"trigger-source": "manual-pre-upgrade-script"}


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def nm(vol, days):
    return "%s-manual-%d-1-2" % (vol, NOW - days * DAY)


def vol(name, state="attached", rob="healthy"):
    return {"metadata": {"name": name}, "status": {"state": state, "robustness": rob}}


def snap(v, days, labels=LABELS, name=None):
    return {"metadata": {"name": name or nm(v, days)}, "spec": {"volume": v, "labels": labels},
            "status": {"creationTime": iso(NOW - days * DAY), "size": 1 << 20}}


def bak(v, days, state="Completed", labels=LABELS, name=None):
    return {"metadata": {"name": name or nm(v, days)}, "spec": {"labels": labels},
            "status": {"state": state, "volumeName": v, "snapshotCreatedAt": iso(NOW - days * DAY)}}


def deleted(vols, snaps, baks, age=3, keep=2, **kw):
    return {(r[0], r[1]) for r in prune.plan(vols, snaps, baks, NOW, age, keep, **kw) if r[4]}


class Snapshots(unittest.TestCase):
    def test_age_limit(self):
        got = deleted([vol("a")], [snap("a", 4), snap("a", 2)], [bak("a", 4), bak("a", 2)])
        self.assertEqual(got, {("snapshot", nm("a", 4))})

    def test_zero_days_takes_everything_backed_up(self):
        self.assertTrue(deleted([vol("a")], [snap("a", 1)], [bak("a", 1)], age=0))

    def test_unmarked_is_never_a_candidate(self):
        s = [snap("a", 90, labels={"purpose": "pre-silo-bump"}, name="pre-silo-x"),
             snap("a", 90, labels={"RecurringJob": "j"}), snap("a", 90, labels=None)]
        self.assertEqual(prune.plan([vol("a")], s, [], NOW, 0, 1, True, True), [])

    def test_needs_own_completed_backup(self):
        for baks in ([], [bak("a", 9, state="Error")], [bak("a", 9, state="InProgress")]):
            self.assertFalse(deleted([vol("a")], [snap("a", 9)], baks))

    def test_unbacked_needs_a_later_backup(self):
        nightly = {"labels": {"RecurringJob": "j"}}
        s = [snap("a", 9)]
        self.assertFalse(deleted([vol("a")], s, [], unbacked=True))
        self.assertFalse(deleted([vol("a")], s, [bak("a", 10, name="n", **nightly)], unbacked=True))
        self.assertFalse(deleted([vol("a")], s, [bak("b", 1, name="n", **nightly)], unbacked=True))
        self.assertTrue(deleted([vol("a")], s, [bak("a", 1, name="n", **nightly)], unbacked=True))

    def test_volume_state(self):
        s, b = [snap("a", 9)], [bak("a", 9)]
        self.assertFalse(deleted([vol("a", rob="degraded")], s, b, detached=True))
        self.assertFalse(deleted([vol("a", "detached", "unknown")], s, b))
        self.assertTrue(deleted([vol("a", "detached", "unknown")], s, b, detached=True))

    def test_unparsable_name_is_kept(self):
        self.assertFalse(deleted([vol("a")], [snap("a", 9, name="odd")], [bak("a", 9, name="odd")]))


class Backups(unittest.TestCase):
    VOLS = [vol("a"), vol("b")]

    def runs(self, *days):
        return [bak(v, d) for d in days for v in "ab"]

    def test_keeps_newest_full_runs(self):
        self.assertEqual(deleted(self.VOLS, [], self.runs(30, 20, 10)),
                         {("backup", nm("a", 30)), ("backup", nm("b", 30))})

    def test_too_few_runs_deletes_nothing(self):
        self.assertFalse(deleted(self.VOLS, [], self.runs(30, 20)))

    def test_single_volume_run_does_not_use_a_place(self):
        vols = [vol(v) for v in "abc"]
        full = [bak(v, d) for d in (30, 20) for v in "abc"]
        self.assertFalse(deleted(vols, [], full + [bak("a", 1)]))

    def test_last_copy_is_kept(self):
        extra = bak("c", 30)
        self.assertNotIn(("backup", nm("c", 30)),
                         deleted(self.VOLS + [vol("c")], [], self.runs(30, 20, 10) + [extra]))

    def test_gone_volume_is_kept(self):
        self.assertEqual(deleted([vol("a")], [], self.runs(30, 20, 10)), {("backup", nm("a", 30))})

    def test_unmarked_is_never_a_candidate(self):
        b = [bak("a", d, labels={"RecurringJob": "j"}) for d in (30, 20, 10)]
        self.assertEqual(prune.plan(self.VOLS, [], b, NOW, 0, 1), [])


if __name__ == "__main__":
    unittest.main()
