#!/usr/bin/env python3
"""promtool tests for prometheusrule-keda.yaml. Needs Docker and PyYAML. CI does not run it.

    python3 scripts/keda-rules.test.py             # the rules as committed must pass
    python3 scripts/keda-rules.test.py --mutate    # and each broken copy must fail

Mutations run only after the committed rules pass: against a failing suite, every one looks caught.
Every series has one explicit sample per minute. A series that ends carries a `stale` marker.
"""
import copy
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-keda.yaml"

H = 60  # minutes
AWAKE, FAILING, STALLED = "BookStackAwakeTooLong", "KedaScalingFailing", "KedaScalingStalled"
RECONCILE, MISSING = "KedaReconcileFailing", "KedaMetricsMissing"
STACK = ("bookshelf", "prowlarr", "qbittorrent")


def series(name, values, **labels):
    text = ",".join(f'{key}="{value}"' for key, value in labels.items())
    return {"series": f"{name}{{{text}}}", "values": " ".join(map(str, values))}


def segments(*parts):
    """(value, minutes) pairs, one token per minute."""
    return [value for value, minutes in parts for _ in range(minutes)]


def replicas(deployment, *parts):
    return series("kube_deployment_spec_replicas", segments(*parts), namespace="default", deployment=deployment)


def stack(*parts):
    return [replicas(name, *parts) for name in STACK]


def counter(name, increments, **labels):
    total, values = 0, []
    for increment in increments:
        total += increment
        values.append(total)
    return series(name, values, **labels)


def errors(name, increments):
    return counter("keda_scaled_object_errors_total", increments, exported_namespace="default", scaledObject=name)


def reconcile(increments):
    return counter("controller_runtime_reconcile_errors_total", increments, controller="scaledobject", job="keda-operator")


def latency(name, values, trigger=0, pod="p1"):
    return series("keda_scaler_metrics_latency_seconds", values,
                  exported_namespace="default", scaledObject=name, triggerIndex=trigger, pod=pod)


def polled(start, end):
    """A latency gauge that is rewritten with a new value every minute."""
    return [f"{0.001 + 0.000001 * i:.6f}" for i in range(start, end)]


def frozen(minutes):
    return ["0.002"] * minutes


def hpa(name, namespace="default", minutes=200):
    return series("kube_horizontalpodautoscaler_info", segments((1, minutes)),
                  namespace=namespace, horizontalpodautoscaler=f"keda-hpa-{name}")


def scaled_object(name):
    return {"exported_namespace": "default", "scaledObject": name, "name": name, "kind": "ScaledObject"}


def expect(at, name, *labels):
    return {"eval_time": at, "alertname": name, "exp_alerts": [{"exp_labels": {"severity": "warning", **x}} for x in labels]}


def quiet(name, *times):
    return [expect(at, name) for at in times]


def case(name, input_series, *checks):
    return {"name": name, "interval": "1m", "input_series": input_series, "alert_rule_test": list(checks)}


IN_DEFAULT = {"namespace": "default"}
HEALTHY_ERRORS = errors("kroki", [0] * 180)  # keeps KedaMetricsMissing quiet
HEALTHY_LATENCY = latency("kroki", polled(0, 180))

TESTS = [
    # BookStackAwakeTooLong
    case("awake 26h then asleep: fires after a day, clears", stack((0, 10), (1, 26 * H), (0, 60)),
         *quiet(AWAKE, "23h", "24h5m"),
         expect("24h20m", AWAKE, IN_DEFAULT), expect("26h9m", AWAKE, IN_DEFAULT),
         *quiet(AWAKE, "26h11m", "26h30m")),
    case("sleeps every 20h: quiet", stack((1, 20 * H), (0, 5), (1, 20 * H), (0, 5), (1, 8 * H)),
         *quiet(AWAKE, "20h", "30h", "40h", "44h")),
    case("one short sleep restarts the day", stack((1, 12 * H), (0, 2), (1, 30 * H)),
         *quiet(AWAKE, "30h", "36h"), expect("36h30m", AWAKE, IN_DEFAULT)),
    case("short history is not a day", stack((1, 30 * H)),
         *quiet(AWAKE, "1h", "12h", "22h50m"), expect("23h10m", AWAKE, IN_DEFAULT)),
    case("one of the three awake counts",
         [replicas("bookshelf", (0, 30 * H)), replicas("prowlarr", (0, 30 * H)), replicas("qbittorrent", (1, 30 * H))],
         expect("25h", AWAKE, IN_DEFAULT)),
    case("all asleep: quiet", stack((0, 30 * H)), *quiet(AWAKE, "25h")),
    case("other apps awake do not count", [*stack((0, 30 * H)), replicas("metube", (1, 30 * H))], *quiet(AWAKE, "25h")),
    case("30m scrape gap stays firing", stack((1, 26 * H), ("stale", 1), ("_", 29), (1, 4 * H)),
         *[expect(at, AWAKE, IN_DEFAULT) for at in ("26h15m", "26h29m", "27h")]),
    case("1h gap while building up does not restart the clock", stack((1, 10 * H), ("stale", 1), ("_", 59), (1, 16 * H)),
         expect("24h30m", AWAKE, IN_DEFAULT)),
    case("3h outage delays it", stack((1, 10 * H), ("stale", 1), ("_", 179), (1, 26 * H)),
         *quiet(AWAKE, "24h30m", "26h55m", "35h"), expect("36h30m", AWAKE, IN_DEFAULT)),
    # KedaScalingFailing
    case("healthy: quiet", [HEALTHY_ERRORS, HEALTHY_LATENCY, reconcile([0] * 180)],
         *quiet(FAILING, "1h"), *quiet(RECONCILE, "2h"), *quiet(MISSING, "2h")),
    case("one blip: quiet", [errors("bookshelf", [0] * 30 + [3] + [0] * 120)],
         *quiet(FAILING, "31m", "35m", "46m", "60m", "90m")),
    case("4m burst: quiet", [errors("bookshelf", [0] * 30 + [4] * 4 + [0] * 120)],
         *quiet(FAILING, "33m", "45m", "50m", "60m")),
    case("sustained: fires, names the app, clears",
         [errors("bookshelf", [0] * 30 + [4] * 60 + [0] * 90), HEALTHY_ERRORS],
         *quiet(FAILING, "44m"),
         *[expect(at, FAILING, scaled_object("bookshelf")) for at in ("47m", "90m", "100m")],
         *quiet(FAILING, "115m")),
    case("recurs every 4m: fires", [errors("metube", [0] * 10 + [1, 0, 0, 0] * 20)],
         expect("40m", FAILING, scaled_object("metube"))),
    case("two broken: two alerts", [errors(name, [0] * 10 + [2] * 60) for name in ("bookshelf", "prowlarr")],
         expect("40m", FAILING, scaled_object("bookshelf"), scaled_object("prowlarr"))),
    case("operator pod replaced: one alert, clock holds",
         [series("keda_scaled_object_errors_total", [*range(0, 40, 2), "stale"],
                 exported_namespace="default", scaledObject="bookshelf", pod="p1"),
          series("keda_scaled_object_errors_total", [*["_"] * 21, *range(0, 80, 2)],
                 exported_namespace="default", scaledObject="bookshelf", pod="p2")],
         expect("30m", FAILING, scaled_object("bookshelf"))),
    # KedaReconcileFailing
    case("one reconcile conflict: quiet", [HEALTHY_ERRORS, reconcile([0] * 30 + [2] + [0] * 100)],
         *quiet(RECONCILE, "31m", "45m", "55m", "70m")),
    case("retries 17m apart: fires, clears", [HEALTHY_ERRORS, reconcile(([0] * 16 + [1]) * 6 + [0] * 80)],
         *quiet(RECONCILE, "40m"), *[expect(at, RECONCILE, {}) for at in ("50m", "100m", "127m")],
         *quiet(RECONCILE, "140m")),
    # KedaMetricsMissing
    case("error counter gone: fires",
         [series("keda_scaled_object_errors_total", segments((0, 30), ("stale", 1), ("_", 60)),
                 exported_namespace="default", scaledObject="kroki"),
          latency("kroki", polled(0, 91))],
         *quiet(MISSING, "29m", "40m"), expect("50m", MISSING, {})),
    case("latency gauge gone: fires",
         [HEALTHY_ERRORS, latency("kroki", [*polled(0, 30), "stale", *["_"] * 60])],
         *quiet(MISSING, "29m"), expect("50m", MISSING, {})),
    case("never scraped: fires", [reconcile([0] * 30)], *quiet(MISSING, "10m"), expect("20m", MISSING, {})),
    # KedaScalingStalled
    case("polled: quiet", [latency("kroki", polled(0, 120)), hpa("kroki"), HEALTHY_ERRORS],
         *quiet(STALLED, "30m", "90m"), *quiet(MISSING, "90m")),
    case("loop stalls: fires named, clears on resume",
         [latency("kroki", [*polled(0, 30), *frozen(60), *polled(100, 160)]), hpa("kroki")],
         *quiet(STALLED, "45m", "50m"),
         *[expect(at, STALLED, scaled_object("kroki")) for at in ("60m", "89m", "95m")],
         *quiet(STALLED, "110m")),
    case("one of two triggers still polled: quiet",
         [latency("metube", frozen(90)), latency("metube", polled(0, 90), trigger=1), hpa("metube")],
         *quiet(STALLED, "60m")),
    case("deleted or paused (no HPA): quiet",
         [latency("gone", frozen(90)), latency("kroki", polled(0, 90)), hpa("kroki")],
         *quiet(STALLED, "30m", "80m")),
    case("HPA of another namespace does not count",
         [latency("gone", frozen(90)), hpa("gone", namespace="other", minutes=90)], *quiet(STALLED, "60m")),
    case("new series: quiet", [latency("kroki", [*["_"] * 30, *polled(0, 60)]), hpa("kroki")],
         *quiet(STALLED, "31m", "45m", "60m")),
    case("operator replaced: quiet",
         [latency("kroki", [*polled(0, 30), "stale"]), latency("kroki", [*["_"] * 31, *polled(200, 260)], pod="p2"),
          hpa("kroki")],
         *quiet(STALLED, "35m", "50m", "80m")),
    case("two stalled: two alerts",
         [latency("bookshelf", frozen(90)), latency("prowlarr", frozen(90)), hpa("bookshelf"), hpa("prowlarr")],
         expect("40m", STALLED, scaled_object("bookshelf"), scaled_object("prowlarr"))),
]


def replace(old, new):
    def change(rule):
        assert old in rule["expr"], (rule["alert"], old)
        rule["expr"] = rule["expr"].replace(old, new)
    return change


def drop_from(marker):
    def change(rule):
        assert marker in rule["expr"], (rule["alert"], marker)
        rule["expr"] = rule["expr"].split(marker)[0]
    return change


def put(key, value):
    def change(rule):
        rule[key] = value
    return change


def remove(key):
    def change(rule):
        del rule[key]
    return change


# Each breaks one property of one rule; the suite must notice every one.
MUTATIONS = [
    (AWAKE, replace("[24h:1m]", "[12h:1m]")),
    (AWAKE, replace("min_over_time", "max_over_time")),
    (AWAKE, drop_from("\nand")),
    (AWAKE, replace(">= 1380", ">= 1440")),
    (AWAKE, replace(">= 1380", ">= 100")),
    (AWAKE, replace("max by (namespace)", "min by (namespace)")),
    (AWAKE, replace("max by (namespace) ", "max ")),
    (AWAKE, replace(', deployment=~"bookshelf|prowlarr|qbittorrent"', "")),
    (FAILING, remove("for")),
    (FAILING, put("for", "1h")),
    (FAILING, remove("keep_firing_for")),
    (FAILING, replace("[5m]", "[20m]")),
    (FAILING, replace("[5m]", "[2m]")),
    (FAILING, replace("sum by (exported_namespace, scaledObject) ", "max without () ")),
    (FAILING, replace('"name", "$1", "scaledObject"', '"nm", "$1", "scaledObject"')),
    (FAILING, replace('"kind", "ScaledObject"', '"knd", "ScaledObject"')),
    (RECONCILE, replace("[20m]", "[5m]")),
    (RECONCILE, remove("for")),
    (RECONCILE, put("for", "2h")),
    (RECONCILE, remove("keep_firing_for")),
    (STALLED, remove("for")),
    (STALLED, put("for", "1h")),
    (STALLED, remove("keep_firing_for")),
    (STALLED, replace("[15m]", "[60m]")),
    (STALLED, drop_from("\nand on")),
    (STALLED, replace("on (exported_namespace, name)", "on (name)")),
    (STALLED, replace("sum by (exported_namespace, scaledObject) ", "min by (exported_namespace, scaledObject) ")),
    (MISSING, remove("for")),
    (MISSING, replace("keda_scaled_object_errors_total", "keda_build_info")),
    (MISSING, replace(" or absent(keda_scaler_metrics_latency_seconds)", "")),
]


def rules():
    spec = yaml.safe_load(RULE.read_text().replace("$$", "$"))["spec"]
    for group in spec["groups"]:
        for rule in group["rules"]:
            del rule["annotations"]  # promtool compares them exactly; the labels are what matter
    return spec


def run(spec, directory):
    (directory / "rules.yml").write_text(yaml.safe_dump(spec, width=100000))
    (directory / "tests.yml").write_text(yaml.safe_dump(
        {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": TESTS}, width=100000))
    return subprocess.run(
        ["docker", "run", "--rm", "-v", f"{directory}:/t", "-w", "/t", "--entrypoint", "/bin/promtool",
         "prom/prometheus:latest", "test", "rules", "tests.yml"],
        capture_output=True, text=True,
    )


def mutated(spec, rule_name, change):
    broken = copy.deepcopy(spec)
    for rule in broken["groups"][0]["rules"]:
        if rule["alert"] == rule_name:
            change(rule)
    return broken


def main():
    spec = rules()
    with tempfile.TemporaryDirectory() as temporary:
        directory = pathlib.Path(temporary).resolve()
        directory.chmod(0o755)
        result = run(spec, directory)
        print(result.stdout + result.stderr)
        if result.returncode:
            sys.exit(1)
        if "--mutate" in sys.argv:
            survived = [(name, index) for index, (name, change) in enumerate(MUTATIONS)
                        if run(mutated(spec, name, change), directory).returncode == 0]
            print(f"{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught; survived: {survived}")
            sys.exit(1 if survived else 0)


if __name__ == "__main__":
    main()
