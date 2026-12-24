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


def rows():
    scans = {t: load(f"fixtures/krr-{t}.json")["scans"] for t in rules.OWN_WINDOW}
    return rules.evaluate(scans, load("fixtures/classes.json"), load("fixtures/history.json"))


class Golden(unittest.TestCase):
    maxDiff = None

    def test_recorded_cluster(self):
        self.assertEqual(summary(rows()), load("golden.json"))

    def test_never_lowers_a_limit(self):
        for r in rows():
            self.assertTrue(r["new_limit"] is None or r["new_limit"] > r["limit"], r["name"])


if __name__ == "__main__":
    unittest.main()
