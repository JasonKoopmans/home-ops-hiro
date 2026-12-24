import json
import pathlib
import subprocess
import sys
import unittest

APP = pathlib.Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP))
import measure  # noqa: E402


def pod(namespace, name, priority="", containers=("app",), owner="ReplicaSet", phase="Running"):
    return {
        "metadata": {"namespace": namespace, "name": name, "ownerReferences": [{"kind": owner}] if owner else []},
        "spec": {"priorityClassName": priority, "containers": [{"name": c} for c in containers]},
        "status": {"phase": phase},
    }


def scan(namespace, pods, container="app", data=True):
    info = json.dumps({"360": 1, "720": 1, "2160": 1}) if data else "No data"
    return {
        "object": {"namespace": namespace, "container": container, "pods": [{"name": p} for p in pods]},
        "recommended": {"info": {"cpu": info, "memory": info}},
    }


PODS = [
    pod("storage", "lh-1", "longhorn-critical", owner="DaemonSet"),
    pod("monitoring", "loki-0", "homelab-critical", owner="StatefulSet"),
    pod("default", "n8n-1", "homelab-apps"),
    pod("default", "echo-1", "homelab-low"),
    pod("keda", "keda-1", "homelab-standard"),
]


class FakeRunner:
    def __init__(self, scans=None, code=0, stdout=None):
        self.commands = []
        if scans is None:
            scans = [scan(p["metadata"]["namespace"], [p["metadata"]["name"]]) for p in PODS]
        self.result = code, json.dumps({"scans": scans}) if stdout is None else stdout

    def __call__(self, command):
        self.commands.append(command)
        return self.result


def option(command, name):
    return [command[i + 1] for i, arg in enumerate(command) if arg == name]


class Commands(unittest.TestCase):
    def test_one_pass_per_tier_over_its_namespaces(self):
        commands = measure.commands(PODS)
        self.assertEqual(list(commands), ["critical", "apps", "standard", "low"])
        expected = {
            "critical": ("360", "99", "99", ["monitoring", "storage"]),
            "apps": ("720", "95", "95", ["default"]),
            "standard": ("2160", "90", "90", ["keda"]),
            "low": ("2160", "80", "90", ["default"]),
        }
        for tier, command in commands.items():
            got = (
                *(option(command, f"--{n}")[0] for n in ("own_hours", "cpu_percentile", "memory_percentile")),
                option(command, "-n"),
            )
            self.assertEqual(got, expected[tier], tier)

    def test_flags_from_the_plan(self):
        command = measure.commands(PODS)["critical"]
        self.assertEqual(command[:3], [sys.executable, str(APP / "tiered.py"), "tiered"])
        for name, value in (
            ("-p", "http://thanos-query.monitoring.svc.cluster.local:10902"), ("-w", "2"), ("--cpu-min", "10"),
            ("--mem-min", "16"), ("--timeframe-duration", "10"), ("--history_duration", "2160"), ("-f", "json"),
        ):  # fmt: skip
            self.assertEqual(option(command, name), [value], name)
        self.assertIn("-q", command)
        self.assertIn("--logtostderr", command)

    def test_krr_accepts_every_flag(self):
        for tier, command in measure.commands(PODS).items():
            result = subprocess.run([*command, "--help"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{tier}: {result.stderr}")

    def test_a_tier_without_pods_has_no_pass(self):
        # KRR without -n would scan the whole cluster.
        self.assertEqual(list(measure.commands([PODS[2]])), ["apps"])

    def test_no_pods_at_all_fails(self):
        with self.assertRaises(measure.MeasureError):
            measure.measure([], FakeRunner())


class Measure(unittest.TestCase):
    def test_returns_scans_by_tier_and_classes(self):
        runner = FakeRunner()
        scans, classes = measure.measure(PODS, runner)
        self.assertEqual(runner.commands, list(measure.commands(PODS).values()))
        self.assertEqual(list(scans), ["critical", "apps", "standard", "low"])
        self.assertEqual(len(scans["apps"]), len(PODS))
        self.assertEqual(classes["default/n8n-1"], "homelab-apps")
        self.assertEqual(len(classes), len(PODS))

    def test_a_failed_pass_fails(self):
        for runner in (FakeRunner(code=1), FakeRunner(stdout=""), FakeRunner(stdout="oops"), FakeRunner(stdout="{}")):
            with self.assertRaises(measure.MeasureError):
                measure.measure(PODS, runner)

    def check(self, pods, with_data, without_data=()):
        scans = [scan("default", with_data), scan("default", without_data, data=False)]
        return measure.measure(pods, FakeRunner(scans))

    def test_80_percent_of_running_containers_need_data(self):
        names = [f"a-{i}" for i in range(5)]
        pods = [pod("default", n, "homelab-apps") for n in names]
        self.check(pods, names[:4], names[4:])
        with self.assertRaisesRegex(measure.MeasureError, "apps.*3 of 5"):
            self.check(pods, names[:3], names[3:])

    def test_each_container_counts(self):
        with self.assertRaisesRegex(measure.MeasureError, "1 of 2"):
            self.check([pod("default", "a", containers=("app", "sidecar"))], ["a"])

    def test_one_bad_tier_fails_the_run(self):
        pods = [pod("default", "a", "homelab-apps"), pod("default", "b", "homelab-low")]
        with self.assertRaisesRegex(measure.MeasureError, "low"):
            self.check(pods, ["a"])

    def test_pods_krr_cannot_see_and_pods_not_running_do_not_count(self):
        pods = [
            pod("default", "a"),
            pod("default", "static", owner="Node"),
            pod("default", "postgres-1", owner="Cluster"),
            pod("default", "instance-manager", owner="InstanceManager"),
            pod("default", "bare", owner=None),
            pod("default", "done", owner="Job", phase="Succeeded"),
        ]
        self.check(pods, ["a"])


class Runner(unittest.TestCase):
    def test_returns_exit_code_and_stdout(self):
        self.assertEqual(measure.run([sys.executable, "-c", "print('x'); raise SystemExit(3)"]), (3, "x\n"))


if __name__ == "__main__":
    unittest.main()
