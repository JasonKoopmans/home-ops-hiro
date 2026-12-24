import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "app"))
import report  # noqa: E402
import rules  # noqa: E402
import test_rules  # noqa: E402

EXAMPLE = """\
Rightsizer, report only. Fit 85 of 102, tight limits 5.
Would raise memory: kustomize-controller 128 to 256Mi, thanos-compactor 48 to 176Mi, longhorn-manager 192 to 272Mi
Would cut memory: gotenberg 128 to 16Mi, minecraft-mc-backup 128 to 16Mi, spegel 128 to 48Mi, longhorn-global-manager 128 to 48Mi, autoscaler 100 to 32Mi, \
controller 100 to 32Mi, knative-operator 100 to 32Mi, net-gateway-api-controller 100 to 32Mi, webhook 100 to 32Mi
Would cut CPU: minecraft 200m to 50m
Would raise limits: longhorn-manager, cilium-agent, cilium-operator, spegel
Held back: 5 (reasons in the log)"""

ROWS = test_rules.rows()


class Telegram(unittest.TestCase):
    def test_example_message(self):
        self.assertEqual(report.telegram(ROWS), EXAMPLE)

    def test_does_not_depend_on_row_order(self):
        self.assertEqual(report.telegram(ROWS[::-1]), EXAMPLE)

    def test_nothing_to_propose_still_says_something(self):
        quiet = {"new": None, "reason": "", "fits": True}
        row = {"name": "a/b/c", "tier": "apps", "tight": False, "new_limit": None, "memory": quiet, "cpu": quiet}
        self.assertEqual(
            report.telegram([row]),
            "Rightsizer, report only. Fit 1 of 1, tight limits 0.\nNothing to propose.",
        )

    def test_containers_that_share_a_workload_are_told_apart(self):
        change = {"current": 32 * rules.MIB, "new": 128 * rules.MIB, "reason": "raise", "fits": False}
        quiet = {"new": None, "reason": "", "fits": True}
        rows = [
            {"name": f"ns/web/{c}", "tier": "apps", "tight": False, "new_limit": None, "memory": change, "cpu": quiet}
            for c in ("app", "sidecar")
        ]
        self.assertIn("web/app 32 to 128Mi, web/sidecar 32 to 128Mi", report.telegram(rows))


class Log(unittest.TestCase):
    def test_one_json_line_per_container(self):
        lines = report.json_lines(ROWS).split("\n")
        self.assertEqual([json.loads(line) for line in lines], ROWS)

    def test_table_lists_every_change_and_every_held_one(self):
        lines = report.table(ROWS).split("\n")
        self.assertEqual(lines[0].split(), ["CHANGE", "CONTAINER", "FROM", "TO", "REASON"])
        body = [line.split(maxsplit=5) for line in lines[1:]]
        golden = test_rules.load("golden.json")
        self.assertEqual(len(body), len(golden["proposals"]) + len(golden["limit_raises"]) + len(golden["held"]))
        for key, reason in golden["held"].items():
            name, resource = key.split()
            self.assertTrue(
                any(name in line and resource in line and line.endswith(reason) for line in lines), key
            )
        spegel = [line.split() for line in lines if "kube-system/spegel/registry" in line]
        self.assertIn(["memory", "kube-system/spegel/registry", "128Mi", "48Mi", "cut"], spegel)
        self.assertIn(["limit", "kube-system/spegel/registry", "128Mi", "192Mi", "raise"], spegel)


class Metrics(unittest.TestCase):
    def test_otlp_payload(self):
        payload = json.loads(json.dumps(report.otlp(ROWS, 1_000)))
        metrics = payload["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
        points = {m["name"]: m["gauge"]["dataPoints"] for m in metrics}
        self.assertEqual(
            sorted(points), ["rightsizer_fit_containers", "rightsizer_rated_containers", "rightsizer_tight_limits"]
        )

        def by_tier(name):
            out = {}
            for point in points[name]:
                [attribute] = point["attributes"]
                self.assertEqual((attribute["key"], point["timeUnixNano"]), ("tier", "1000"))
                out[attribute["value"]["stringValue"]] = int(point["asInt"])
            return out

        fit, rated = by_tier("rightsizer_fit_containers"), by_tier("rightsizer_rated_containers")
        self.assertEqual((sum(fit.values()), sum(rated.values())), (85, 102))
        self.assertEqual(set(fit), set(rated))
        self.assertEqual([p["asInt"] for p in points["rightsizer_tight_limits"]], ["5"])


if __name__ == "__main__":
    unittest.main()
