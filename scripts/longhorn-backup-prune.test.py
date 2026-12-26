#!/usr/bin/env python3
"""Tests for longhorn-backup-prune.py. Run: python3 scripts/longhorn-backup-prune.test.py (CI: flux-local.yaml)."""
import copy
import importlib.util
import pathlib
import time
import unittest
from unittest import mock

path = pathlib.Path(__file__).with_name("longhorn-backup-prune.py")
spec = importlib.util.spec_from_file_location("prune", path)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

DAY = 86400
NOW = 1800000000
LABELS = {"trigger-source": "manual-pre-upgrade-script"}
NIGHTLY = {"RecurringJob": "longhorn-default-backup-job"}


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def nm(vol, days):
    return "%s-manual-%d-1-2" % (vol, NOW - days * DAY)


def vol(name, state="attached", rob="healthy", age=365):
    return {"metadata": {"name": name, "creationTimestamp": iso(NOW - age * DAY)},
            "status": {"state": state, "robustness": rob}}


def snap(v, days, labels=LABELS, name=None):
    return {"metadata": {"name": name or nm(v, days)}, "spec": {"volume": v, "labels": labels},
            "status": {"creationTime": iso(NOW - days * DAY), "size": 1 << 20}}


def bak(v, days, state="Completed", labels=LABELS, name=None):
    return {"metadata": {"name": name or nm(v, days)}, "spec": {"labels": labels},
            "status": {"state": state, "volumeName": v, "snapshotCreatedAt": iso(NOW - days * DAY)}}


def nightly(v, days):
    return bak(v, days, labels=NIGHTLY, name="backup-%s-%s" % (v, days))


def deleted(vols, snaps, baks, **kw):
    return {(r[0], r[1]) for r in prune.plan(vols, snaps, baks, NOW, **kw) if r[4]}


class Selection(unittest.TestCase):
    """Only the script's own objects are ever candidates, whatever the options."""
    ALL = dict(max_age_days=0, keep_backups=1, unbacked=True, detached=True)

    def test_other_origins_are_not_candidates(self):
        for labels in (None, {}, NIGHTLY, {"purpose": "pre-silo-bump"}, {"trigger-source": "manual"},
                       {"trigger-source": "manual-pre-vacuum"}):
            s = [snap("a", 90, labels)]
            b = [bak("a", d, labels=labels) for d in (90, 80, 1)]
            self.assertEqual(prune.plan([vol("a")], s, b, NOW, **self.ALL), [])

    def test_ui_object_with_the_label_typed_in_is_kept(self):
        b = [bak("a", 90, name="backup-0123456789abcdef"), nightly("a", 1)]
        s = [snap("a", 90, name="3f0c1d2e-ui")]
        self.assertFalse(deleted([vol("a")], s, b, **self.ALL))

    def test_keep_label_on_either_object_protects_both(self):
        for which in (0, 1):
            pair = [snap("a", 90), bak("a", 90)]
            pair[which]["metadata"]["labels"] = {"home-ops/keep": "true"}
            self.assertFalse(deleted([vol("a")], pair[:1], [pair[1], bak("a", 40), nightly("a", 1)], **self.ALL)
                             & {("snapshot", nm("a", 90)), ("backup", nm("a", 90))})


class Snapshots(unittest.TestCase):
    def test_age_limit(self):
        got = deleted([vol("a")], [snap("a", 4), snap("a", 2)], [bak("a", 4), bak("a", 2)])
        self.assertEqual(got, {("snapshot", nm("a", 4))})

    def test_zero_days_takes_everything_backed_up(self):
        self.assertTrue(deleted([vol("a")], [snap("a", 1)], [bak("a", 1)], max_age_days=0))

    def test_needs_own_completed_backup(self):
        for baks in ([], [bak("a", 9, state="Error")], [bak("a", 9, state="InProgress")],
                     [bak("b", 9, name=nm("a", 9))]):
            self.assertFalse(deleted([vol("a")], [snap("a", 9)], baks))

    def test_unbacked_needs_a_later_backup(self):
        s = [snap("a", 9)]
        self.assertFalse(deleted([vol("a")], s, [], unbacked=True))
        self.assertFalse(deleted([vol("a")], s, [nightly("a", 10)], unbacked=True))
        self.assertFalse(deleted([vol("a")], s, [nightly("b", 1)], unbacked=True))
        self.assertTrue(deleted([vol("a")], s, [nightly("a", 1)], unbacked=True))

    def test_volume_state(self):
        s, b = [snap("a", 9)], [bak("a", 9)]
        self.assertFalse(deleted([vol("a", rob="degraded")], s, b, detached=True))
        self.assertFalse(deleted([vol("a", "detached", "unknown")], s, b))
        self.assertTrue(deleted([vol("a", "detached", "unknown")], s, b, detached=True))


class Backups(unittest.TestCase):
    def test_keeps_the_newest_two(self):
        b = [bak("a", d) for d in (90, 60, 40)] + [nightly("a", 1)]
        self.assertEqual(deleted([vol("a")], [], b), {("backup", nm("a", 90))})

    def test_counts_per_volume_not_per_run(self):
        # Finding 1: b's backup failed in the two newer runs; its only good one stays.
        b = [bak("a", d) for d in (90, 60, 40)] + [bak("b", 90), nightly("a", 1), nightly("b", 1)]
        self.assertEqual(deleted([vol("a"), vol("b")], [], b), {("backup", nm("a", 90))})

    def test_failed_backups_do_not_use_up_a_place(self):
        b = [bak("a", 90), bak("a", 60), bak("a", 40, state="Error"), nightly("a", 1)]
        self.assertFalse(deleted([vol("a")], [], b))

    def test_same_age_limit_as_snapshots(self):
        # Finding 2: a third backup goes once it is past the limit, not before.
        for days, gone in ((2, False), (4, True)):
            b = [bak("a", days), bak("a", 1), bak("a", 0)]
            self.assertEqual(bool(deleted([vol("a")], [], b)), gone)

    def test_kept_backups_do_not_use_up_a_place(self):
        # The label may sit on the backup or on the snapshot of the same name.
        for on_backup in (True, False):
            s, b = [snap("a", 40)], [bak("a", d) for d in (90, 60, 50, 40)]
            (b[3] if on_backup else s[0])["metadata"]["labels"] = {"home-ops/keep": "true"}
            self.assertEqual(deleted([vol("a")], s, b), {("backup", nm("a", 90))})

    def test_only_kept_backups(self):
        b = [bak("a", d) for d in (90, 60, 40)]
        for x in b:
            x["metadata"]["labels"] = {"home-ops/keep": "true"}
        self.assertFalse(deleted([vol("a")], [], b, max_age_days=0, keep_backups=1))

    def test_recreated_volume_keeps_the_old_data(self):
        # Finding 3: the volume was recreated 50 days ago under the same name.
        b = [bak("a", d) for d in (90, 80, 45, 40, 35)] + [nightly("a", 1)]
        self.assertEqual(deleted([vol("a", age=50)], [], b), {("backup", nm("a", 45))})

    def test_gone_volume_is_kept(self):
        self.assertFalse(deleted([vol("z")], [], [bak("a", d) for d in (90, 60, 40)]))


class Busy(unittest.TestCase):
    def test_running_backup_or_restore(self):
        self.assertFalse(prune.busy([vol("a")], [bak("a", 1), bak("a", 2, state="Error"), bak("a", 3, state="Unknown")]))
        for state in ("", None, "New", "Pending", "InProgress", "Deleting"):
            self.assertTrue(prune.busy([vol("a")], [bak("a", 1, state=state)]), state)
        v = vol("a")
        v["status"]["restoreRequired"] = True
        self.assertTrue(prune.busy([v], []))


class Fake:
    """A cluster whose state a test can change after each deletion."""

    def __init__(self, vols, snaps, baks, after=None, error="", engines=()):
        self.state = {"volumes": vols, "snapshots": snaps, "backups": baks}
        self.after, self.error, self.engines, self.calls = after, error, list(engines), []

    def get(self, *kinds):
        if kinds == ("engines",):
            return [self.engines.pop(0) if self.engines else []]
        return [copy.deepcopy(self.state[k]) for k in kinds]

    def delete(self, kind, name, timeout):
        self.calls.append((kind, name))
        if self.error:
            return self.error
        self.state[kind + "s"] = [o for o in self.state[kind + "s"] if o["metadata"]["name"] != name]
        if self.after:
            self.after(self.state)
        return ""


class Execute(unittest.TestCase):
    def run_it(self, **kw):
        names = "ab"
        c = Fake([vol(n) for n in names], [snap(n, 9) for n in names], [bak(n, 9) for n in names], **kw)
        todo = [r for r in prune.plan(*c.get("volumes", "snapshots", "backups"), NOW) if r[4]]
        self.assertEqual(len(todo), 2)
        said = []
        with mock.patch.object(prune.time, "sleep"):
            code = prune.execute(c, todo, NOW, {}, 60, said.append)
        return c, code, "\n".join(said)

    def test_deletes_and_reports(self):
        c, code, said = self.run_it()
        self.assertEqual((len(c.calls), code), (2, 0))
        self.assertIn("merges are finished", said)

    def test_stops_when_a_backup_starts(self):
        # Finding 4.
        c, code, said = self.run_it(after=lambda s: s["backups"].append(bak("a", 0, state="InProgress")))
        self.assertEqual((len(c.calls), code), (1, 1))
        self.assertIn("STOPPED", said)

    def test_skips_a_volume_that_became_degraded(self):
        # Finding 5.
        def degrade(state):
            state["volumes"][1]["status"]["robustness"] = "degraded"
        c, code, said = self.run_it(after=degrade)
        self.assertEqual((len(c.calls), code), (1, 0))
        self.assertIn("attached/degraded", said)

    def test_honours_a_keep_label_set_meanwhile(self):
        def label(state):
            state["backups"][1]["metadata"]["labels"] = {"home-ops/keep": "true"}
        c, _, said = self.run_it(after=label)
        self.assertEqual(len(c.calls), 1)
        self.assertIn("home-ops/keep", said)

    def test_stops_at_the_first_failure(self):
        c, code, _ = self.run_it(error="timed out waiting for the condition")
        self.assertEqual((len(c.calls), code), (1, 1))

    def test_waits_for_merges(self):
        # Finding 6.
        busy = [{"metadata": {"name": "a-e-0"}, "spec": {"volumeName": "a"},
                 "status": {"purgeStatus": {"tcp://x": {"isPurging": True}, "tcp://y": {"isPurging": False}}}}]
        c, code, _ = self.run_it(engines=[busy, busy])
        self.assertEqual((code, c.engines), (0, []))
        with mock.patch.object(prune.time, "monotonic", side_effect=[0, 61]):
            c, code, said = self.run_it(engines=[busy])
        self.assertEqual(code, 1)
        self.assertIn("STILL MERGING: a", said)


class Main(unittest.TestCase):
    def run_main(self, *args, tty=False, answer="n", baks=None):
        c = Fake([vol("a")], [snap("a", 9)], baks or [bak("a", 9)])
        with mock.patch.object(prune, "Cluster", return_value=c), mock.patch("sys.argv", ["x", *args]), \
                mock.patch.object(prune.time, "time", return_value=NOW), mock.patch("builtins.print"), \
                mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", return_value=answer):
            stdin.isatty.return_value = tty
            try:
                return prune.main(), len(c.calls)
            except RuntimeError:
                return "refused", len(c.calls)

    def test_confirmation(self):
        # Finding 8.
        self.assertEqual(self.run_main(), (0, 0))
        self.assertEqual(self.run_main("--delete"), ("refused", 0))
        self.assertEqual(self.run_main("--delete", tty=True), (1, 0))
        self.assertEqual(self.run_main("--delete", tty=True, answer="y"), (0, 1))

    def test_refuses_while_busy(self):
        self.assertEqual(self.run_main("--delete", tty=True, answer="y",
                                       baks=[bak("a", 9), bak("a", 0, state="InProgress")]), (1, 0))


if __name__ == "__main__":
    unittest.main()
