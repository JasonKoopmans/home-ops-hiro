"""Golden test on data recorded from the live cluster on 2026-12-24. Do not edit the fixtures or golden.json to make it pass."""
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "app"))
import rules  # noqa: E402


def load(name):
    return json.loads((HERE / name).read_text())


def summary(rows):
    out = {"proposals": {}, "held": {}, "limit_raises": {}, "tight": sorted(r["name"] for r in rows if r["tight"])}
    for r in rows:
        for resource, unit in (("memory", rules.MIB), ("cpu", 0.001)):
            x = r[resource]
            if x["new"]:
                out["proposals"][f"{r['name']} {resource}"] = [round(x["current"] / unit), round(x["new"] / unit), x["reason"]]
            elif x["reason"] not in ("", "no data", "no request"):
                out["held"][f"{r['name']} {resource}"] = x["reason"]
        if r["new_limit"]:
            out["limit_raises"][r["name"]] = [round(r["limit"] / rules.MIB), round(r["new_limit"] / rules.MIB)]
    rated = [r for r in rows if "fits" in r["memory"]]
    out["fit"] = [sum(r["memory"]["fits"] for r in rated), len(rated)]
    out["with_limit"] = sum(bool(r["limit"]) for r in rows)
    return out


def rows(steps=rules.DEFAULT_STEPS):
    scans = {t: load(f"fixtures/krr-{t}.json")["scans"] for t in rules.OWN_WINDOW}
    return rules.evaluate(scans, load("fixtures/classes.json"), load("fixtures/history.json"), steps)


class Golden(unittest.TestCase):
    maxDiff = None

    def test_recorded_cluster(self):
        self.assertEqual(summary(rows()), load("golden.json"))

    def test_never_lowers_a_limit(self):
        for r in rows():
            self.assertTrue(r["new_limit"] is None or r["new_limit"] > r["limit"], r["name"])

    def test_zero_usage_and_zero_requests(self):
        def decide(resource, current, value, workload="x", peak=10 * rules.MIB):
            windows, history = {"360": value, "2160": value}, {"peak": peak, "hours": 2160}
            return rules.decide(resource, "standard", workload, current, windows, history, None)

        self.assertEqual(decide("cpu", 0.0, 0.0), (None, ""))
        self.assertEqual(decide("cpu", 0.05, 0.0), (None, ""))
        self.assertEqual(decide("cpu", 0.5, 0.0), (0.01, "cut"))
        self.assertEqual(decide("cpu", 0.5, 0.0, workload="coredns"), (0.01, "cut"))
        self.assertEqual(decide("cpu", 0.0, 0.5), (0.5, "raise"))
        self.assertEqual(decide("memory", 0, 200 * rules.MIB), (208 * rules.MIB, "raise"))
        self.assertEqual(decide("memory", 512 * rules.MIB, 0), (None, "cut: bursty"))
        self.assertEqual(decide("memory", 512 * rules.MIB, 0, peak=0), (16 * rules.MIB, "cut"))

    def test_pods_that_ended_long_ago_can_hold_back_a_cut(self):
        def evaluate(long):
            windows = json.dumps({"360": 40 * rules.MIB, "2160": 40 * rules.MIB})
            scan = {
                "object": {
                    "namespace": "a", "name": "web", "container": "app", "pods": [{"name": "web-0"}],
                    "allocations": {"requests": {"cpu": None, "memory": 256 * rules.MIB}, "limits": {"memory": None}},
                },
                "recommended": {"info": {"memory": windows}},
            }  # fmt: skip
            history = {"a/web/app": {"peak": 70 * rules.MIB, "hours": 2160, "long": {"memory": long, "cpu": None}}}
            [row] = rules.evaluate({"critical": [scan]}, {"a/web-0": "homelab-critical"}, history)
            return row["memory"]["new"], row["memory"]["reason"]

        self.assertEqual(evaluate(None), (48 * rules.MIB, "cut"))
        self.assertEqual(evaluate(200 * rules.MIB), (None, "cut: another window disagrees"))

    def test_steps_come_from_the_environment(self):
        self.assertEqual(rules.Steps.from_env({}), rules.Steps(64, 64))
        env = {"RIGHTSIZER_MEMORY_RAISE_MIB": "96", "RIGHTSIZER_MEMORY_CUT_MIB": "256"}
        self.assertEqual(rules.Steps.from_env(env), rules.Steps(96, 256))
        for bad in ("0", "-5", "lots"):
            with self.assertRaises(ValueError):
                rules.Steps.from_env({"RIGHTSIZER_MEMORY_CUT_MIB": bad})

    def test_a_larger_step_means_fewer_proposals_and_the_same_fit(self):
        def memory(steps, word):
            return {k for k, v in summary(rows(steps))["proposals"].items() if k.endswith(" memory") and v[2] == word}

        self.assertLess(memory(rules.Steps(memory_raise=100), "raise"), memory(rules.DEFAULT_STEPS, "raise"))
        self.assertLess(memory(rules.Steps(memory_cut=128), "cut"), memory(rules.DEFAULT_STEPS, "cut"))
        self.assertEqual(summary(rows(rules.Steps(500, 500)))["fit"], load("golden.json")["fit"])


if __name__ == "__main__":
    unittest.main()
