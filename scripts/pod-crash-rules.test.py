#!/usr/bin/env python3
"""promtool tests for ContainerIllegalInstruction (prometheusrule-pod-limit-pressure.yaml).
Needs Docker and PyYAML. CI does not run it.

    python3 scripts/pod-crash-rules.test.py             # the rule as committed must pass
    python3 scripts/pod-crash-rules.test.py --mutate    # and each broken copy must fail

promtool time starts at 0, so a crash at minute 10 has the timestamp 600.
"""
import copy
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-pod-limit-pressure.yaml"
ALERT = "ContainerIllegalInstruction"
END = 120  # minutes


def series(name, values, **labels):
    text = ",".join(f'{key}="{value}"' for key, value in labels.items())
    return {"series": f"{name}{{{text}}}", "values": " ".join(map(str, values))}


def pod(name="n8n-a", node="hiro-cmp-06", crashes=(), start=0, end=END, instance="ksm-1", kind="container"):
    """One pod as kube-state-metrics shows it. crashes: (minute, exit code). Series end in a `stale` marker."""
    ids = {"namespace": "default", "pod": name, "uid": f"uid-{name}", "instance": instance}

    def sampled(value_at):
        values = ["_" if m < start or value_at(m) is None else value_at(m) for m in range(end)]
        return [*values, "stale"]

    def last(minute, field):
        seen = [crash for crash in crashes if crash[0] <= minute]
        return seen[-1][field] if seen else None

    prefix = f"kube_pod_{kind}_status_last_terminated"
    result = [series("kube_pod_info", sampled(lambda m: 1), node=node, **ids)]
    if crashes:
        result += [
            series(f"{prefix}_exitcode", sampled(lambda m: last(m, 1)), container="app", **ids),
            series(f"{prefix}_timestamp", sampled(lambda m: None if last(m, 0) is None else last(m, 0) * 60),
                   container="app", **ids),
        ]
    return result


def fires(at, *pods):
    return {"eval_time": at, "alertname": ALERT, "exp_alerts": [
        {"exp_labels": {"severity": "critical", "namespace": "default", "container": "app", "pod": name, "node": node}}
        for name, node in pods]}


def quiet(*times):
    return [fires(at) for at in times]


def case(name, input_series, *checks):
    return {"name": name, "interval": "1m", "input_series": input_series, "alert_rule_test": list(checks)}


N8N = ("n8n-a", "hiro-cmp-06")

TESTS = [
    case("healthy: quiet", pod(), *quiet("10m", "60m")),
    case("one crash: fires at once, clears after 30m although the exit code stays",
         pod(crashes=[(10, 132)]),
         *quiet("9m"), fires("10m", N8N), fires("39m", N8N), *quiet("40m", "60m", "110m")),
    case("second crash extends it", pod(crashes=[(10, 132), (30, 132)]),
         fires("45m", N8N), fires("59m", N8N), *quiet("60m", "90m")),
    case("OOM kill and plain error: quiet", pod(crashes=[(10, 137), (30, 1)]), *quiet("11m", "31m")),
    case("a later ordinary crash ends it", pod(crashes=[(10, 132), (20, 1)]), fires("15m", N8N), *quiet("20m", "25m")),
    case("crash before the first scrape: fires", pod(crashes=[(10, 132)], start=11),
         *quiet("10m"), fires("11m", N8N), *quiet("40m")),
    case("pod replaced: clears with the pod",
         [*pod(crashes=[(10, 132)], end=20), *pod(name="n8n-b", node="hiro-cmp-01", start=20)],
         fires("19m", N8N), *quiet("21m", "30m")),
    case("kube-state-metrics replaced, scrapes overlap: one alert, same end",
         [*pod(crashes=[(10, 132)], end=25), *pod(crashes=[(10, 132)], start=20, instance="ksm-2")],
         *[fires(at, N8N) for at in ("19m", "22m", "30m", "39m")], *quiet("40m")),
    case("init container or native sidecar: fires, clears", pod(crashes=[(10, 132)], kind="init_container"),
         fires("10m", N8N), fires("39m", N8N), *quiet("40m")),
    case("two pods: two alerts, each with its node",
         [*pod(crashes=[(10, 132)]), *pod(name="other", node="hiro-cmp-05", crashes=[(12, 132)])],
         fires("20m", N8N, ("other", "hiro-cmp-05"))),
]


def replace(old, new, count=-1):
    def change(rule):
        assert old in rule["expr"], old
        rule["expr"] = rule["expr"].replace(old, new, count)
    return change


def wait(rule):
    rule["for"] = "5m"


# Each breaks one property of the rule; the suite must notice every one.
MUTATIONS = [
    wait,
    replace("== 132", "> 0"),
    replace("< 1800", "< 900"),
    replace("< 1800", "< 3600"),
    replace("< 1800", "> 0"),
    replace("kube_pod_init_container", "kube_pod_no_container"),
    replace("(namespace, pod, container, node)", "(namespace, pod, container)"),
    replace("(namespace, pod, container, node)", "(namespace, pod, container, node, instance)"),
    replace("on (namespace, pod, uid, instance) group_left", "on (namespace, pod, uid) group_left"),
]


def rules():
    spec = yaml.safe_load(RULE.read_text().replace("$$", "$"))["spec"]
    for group in spec["groups"]:
        for rule in group["rules"]:
            rule.pop("annotations", None)  # promtool compares them exactly; the labels are what matter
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


def mutated(spec, change):
    broken = copy.deepcopy(spec)
    change(next(rule for group in broken["groups"] for rule in group["rules"] if rule.get("alert") == ALERT))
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
            survived = [index for index, change in enumerate(MUTATIONS)
                        if run(mutated(spec, change), directory).returncode == 0]
            print(f"{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught; survived: {survived}")
            sys.exit(1 if survived else 0)


if __name__ == "__main__":
    main()
