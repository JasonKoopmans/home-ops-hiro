#!/usr/bin/env python3
"""promtool tests for prometheusrule-host-updates.yaml. Needs Docker and PyYAML. CI does not run it.

    python3 scripts/host-updates-rules.test.py             # the rules as committed must pass
    python3 scripts/host-updates-rules.test.py --mutate    # and each broken copy must fail

Mutations run only after the committed rules pass: against a failing suite, every one looks caught.
Samples are one per minute. A series that ends carries a `stale` marker. promtool's clock starts at 0, so a
timestamp metric holds seconds since the start of the test.
"""
import copy
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-host-updates.yaml"

H = 60  # minutes
D = 24 * H
REBOOT, FAILED, STALE_RUN = "MaintenanceRebootPending", "MaintenanceUpdateRunFailed", "MaintenanceUpdateRunStale"
ROUTER_REBOOT, ROUTER_MAJOR = "MaintenanceRouterRebootUpdate", "MaintenanceRouterMajorUpgrade"
STALE_HOST, MISSING = "MaintenanceHostMetricsStale", "MaintenanceHostMetricsMissing"
FILE = "/var/lib/collector/host_updates.prom"


def series(name, values, **labels):
    text = ",".join(f'{key}="{value}"' for key, value in labels.items())
    return {"series": f"{name}{{{text}}}", "values": " ".join(map(str, values))}


def segments(*parts):
    """(value, minutes) pairs, one token per minute. "stale" ends a series and "_" leaves a hole."""
    return [value for value, minutes in parts for _ in range(minutes)]


def reboot(host, *parts, **labels):
    return series("node_reboot_required", segments(*parts), instance=host, **labels)


def pending(metric, *parts, instance="runner-a"):
    return series(metric, segments(*parts), instance=instance)


def exit_code(job, *parts, instance="runner-a"):
    return series("homeops_update_last_exit_code", segments(*parts), job_name=job, instance=instance)


def success(job, *parts, instance="runner-a"):
    """parts are (timestamp in seconds, minutes)."""
    return series("homeops_update_last_success_timestamp_seconds", segments(*parts), job_name=job, instance=instance)


def mtime(host, *parts, file=FILE):
    return series("node_textfile_mtime_seconds", segments(*parts), instance=host, file=file)


def written(start, end, every=15):
    """The mtime of a file rewritten every `every` minutes, sampled from minute `start` to `end`."""
    return [(m // every) * every * 60 for m in range(start, end)]


def expect(at, name, *labels):
    base = {"severity": "warning", "maintenance": "true"}
    return {"eval_time": at, "alertname": name, "exp_alerts": [{"exp_labels": {**base, **x}} for x in labels]}


def quiet(name, *times):
    return [expect(at, name) for at in times]


def case(name, input_series, *checks):
    return {"name": name, "interval": "1m", "input_series": input_series, "alert_rule_test": list(checks)}


A, B = {"instance": "host-a"}, {"instance": "host-b"}
JOB = {"job_name": "pbs-updates"}
RUNNER = {"instance": "runner-a"}

TESTS = [
    # MaintenanceRebootPending
    case("pending, then rebooted: fires after 1h, clears",
         [reboot("host-a", (0, 30), (1, 3 * H), (0, 60)), reboot("host-b", (0, 5 * H))],
         *quiet(REBOOT, "85m"), expect("95m", REBOOT, A), expect("3h29m", REBOOT, A), expect("3h40m", REBOOT, A),
         *quiet(REBOOT, "3h46m")),
    case("10 minute push gap while firing: stays firing",
         [reboot("host-a", (1, 2 * H), ("stale", 1), ("_", 9), (1, H))],
         expect("2h5m", REBOOT, A), expect("2h30m", REBOOT, A)),
    case("30 minutes pending: quiet", [reboot("host-a", (0, 10), (1, 30), (0, 2 * H))], *quiet(REBOOT, "39m", "2h")),
    case("two hosts: two alerts", [reboot("host-a", (1, 2 * H)), reboot("host-b", (1, 2 * H))],
         expect("90m", REBOOT, A, B)),
    case("a second series for one host does not split it",
         [reboot("host-a", (1, 2 * H), job="x"), reboot("host-a", (1, 2 * H), job="y")], expect("90m", REBOOT, A)),
    # MaintenanceUpdateRunFailed
    case("success: quiet", [exit_code("pbs-updates", (0, 60))], *quiet(FAILED, "30m")),
    case("failure: fires after 5m, clears on the next good run",
         [exit_code("pbs-updates", (0, 10), (2, 30), (0, 20))],
         *quiet(FAILED, "14m"), expect("16m", FAILED, JOB), expect("39m", FAILED, JOB), expect("50m", FAILED, JOB), *quiet(FAILED, "56m")),
    case("3 minute failure: quiet", [exit_code("pbs-updates", (0, 10), (2, 3), (0, 30))],
         *quiet(FAILED, "12m", "20m")),
    case("runner replaced: one alert",
         [exit_code("pbs-updates", (1, 30)), exit_code("pbs-updates", (1, 30), instance="runner-b")],
         expect("20m", FAILED, JOB)),
    # MaintenanceUpdateRunStale
    case("9 days without success: fires, a success clears it",
         [success("pbs-updates", (0, 10 * D), (10 * D * 60, 2 * H))],
         *quiet(STALE_RUN, "9d", "9d59m"), expect("9d1h5m", STALE_RUN, JOB), expect("9d23h", STALE_RUN, JOB),
         expect("10d10m", STALE_RUN, JOB), *quiet(STALE_RUN, "10d16m")),
    case("weekly success: quiet", [success("pbs-updates", (0, 7 * D), (7 * D * 60, 4 * D))], *quiet(STALE_RUN, "10d")),
    # Router
    case("router reboot update: fires after 1h, clears",
         [pending("homeops_opnsense_reboot_update_pending", (0, 30), (1, 2 * H), (0, 30))],
         *quiet(ROUTER_REBOOT, "85m"), expect("95m", ROUTER_REBOOT, RUNNER), expect("160m", ROUTER_REBOOT, RUNNER),
         *quiet(ROUTER_REBOOT, "166m"),
         *quiet(ROUTER_MAJOR, "95m")),
    case("router major upgrade: fires after 1h, clears",
         [pending("homeops_opnsense_major_upgrade_pending", (0, 30), (1, 2 * H), (0, 30))],
         *quiet(ROUTER_MAJOR, "85m"), expect("95m", ROUTER_MAJOR, RUNNER), expect("160m", ROUTER_MAJOR, RUNNER),
         *quiet(ROUTER_MAJOR, "166m"),
         *quiet(ROUTER_REBOOT, "95m")),
    case("router flags blink for 30m: quiet",
         [pending("homeops_opnsense_reboot_update_pending", (1, 30), (0, 2 * H)),
          pending("homeops_opnsense_major_upgrade_pending", (1, 30), (0, 2 * H))],
         *quiet(ROUTER_REBOOT, "29m", "90m"), *quiet(ROUTER_MAJOR, "29m", "90m")),
    # MaintenanceHostMetricsStale
    case("rewritten every 15m: quiet", [mtime("host-a", *[(v, 1) for v in written(0, 8 * H)])],
         *quiet(STALE_HOST, "3h", "7h")),
    case("file stops at 1h: fires after 2h30m, clears on a rewrite",
         [mtime("host-a", (3600, 5 * H), *[(v, 1) for v in written(5 * H, 6 * H)])],
         *quiet(STALE_HOST, "3h", "3h29m"), expect("3h35m", STALE_HOST, A), expect("4h59m", STALE_HOST, A),
         expect("5h10m", STALE_HOST, A), *quiet(STALE_HOST, "5h16m")),
    case("another textfile being old does not count",
         [mtime("host-a", (0, 8 * H), file="/var/lib/collector/disk.prom"),
          mtime("host-a", *[(v, 1) for v in written(0, 8 * H)])],
         *quiet(STALE_HOST, "7h")),
    case("another textfile being fresh does not hide a stale one",
         [mtime("host-a", (0, 8 * H)),
          mtime("host-a", *[(v, 1) for v in written(0, 8 * H)], file="/var/lib/collector/disk.prom")],
         expect("7h", STALE_HOST, A)),
    # MaintenanceHostMetricsMissing
    case("first day of the metric: quiet", [reboot("host-a", (0, 2 * H), ("stale", 1), ("_", 3 * H))],
         *quiet(MISSING, "4h", "5h")),
    case("host gone after 2 days: fires after 1h, clears a day after it went",
         [reboot("host-a", (0, 2 * D), ("stale", 1), ("_", 2 * D)), reboot("host-b", (0, 4 * D))],
         *quiet(MISSING, "2d59m"), expect("2d1h5m", MISSING, A), expect("2d23h", MISSING, A),
         expect("3d10m", MISSING, A), *quiet(MISSING, "3d21m", "3d12h")),
    case("host comes back: clears",
         [reboot("host-a", (0, 2 * D), ("stale", 1), ("_", 3 * H), (0, D))],
         expect("2d2h", MISSING, A), expect("2d3h10m", MISSING, A), *quiet(MISSING, "2d3h16m")),
    case("30 minute scrape gap: quiet", [reboot("host-a", (0, 2 * D), ("stale", 1), ("_", 30), (0, D))],
         *quiet(MISSING, "2d20m", "2d29m", "2d2h", "3d20m")),
    case("gap a day ago while present now: quiet",
         [reboot("host-a", (0, D), ("stale", 1), ("_", 3 * H), (0, 2 * D))], *quiet(MISSING, "2d2h")),
]


def replace(old, new):
    def change(rule):
        assert old in rule["expr"], (rule["alert"], old)
        rule["expr"] = rule["expr"].replace(old, new)
    return change


def put(key, value):
    def change(rule):
        assert rule.get(key) != value, (rule["alert"], key)
        rule[key] = value
    return change


def remove(key):
    def change(rule):
        del rule[key]
    return change


def label(key, value):
    def change(rule):
        if value is None:
            del rule["labels"][key]
        else:
            rule["labels"][key] = value
    return change


# Each breaks one property of one rule; the suite must notice every one.
MUTATIONS = [
    (REBOOT, remove("for")),
    (REBOOT, put("for", "3h")),
    (REBOOT, replace("== 1", ">= 0")),
    (REBOOT, replace("max by (instance) ", "max without () ")),
    (REBOOT, label("maintenance", None)),
    (REBOOT, label("severity", "critical")),
    (FAILED, remove("for")),
    (FAILED, put("for", "1h")),
    (FAILED, replace("!= 0", ">= 0")),
    (FAILED, replace("max by (job_name)", "max by (job_name, instance)")),
    (FAILED, label("maintenance", None)),
    (STALE_RUN, replace("9 * 86400", "5 * 86400")),
    (STALE_RUN, replace("9 * 86400", "11 * 86400")),
    (STALE_RUN, remove("for")),
    (STALE_RUN, label("maintenance", None)),
    (ROUTER_REBOOT, remove("for")),
    (ROUTER_REBOOT, replace("reboot_update", "major_upgrade")),
    (ROUTER_REBOOT, replace("== 1", ">= 0")),
    (ROUTER_REBOOT, label("maintenance", None)),
    (ROUTER_MAJOR, remove("for")),
    (ROUTER_MAJOR, replace("== 1", ">= 0")),
    (ROUTER_MAJOR, label("maintenance", None)),
    (STALE_HOST, replace("> 7200", "> 600")),
    (STALE_HOST, replace("> 7200", "> 14400")),
    (STALE_HOST, remove("for")),
    (STALE_HOST, replace('{file=~".*/host_updates.prom"}', "")),
    (STALE_HOST, label("maintenance", None)),
    (MISSING, remove("for")),
    (MISSING, put("for", "2h")),
    (MISSING, replace("offset 1d", "offset 2h")),
    (MISSING, replace("offset 1d", "offset 2d")),
    (MISSING, replace("\nunless group by (instance) (node_reboot_required)", "")),
    (MISSING, label("maintenance", None)),
    (REBOOT, remove("keep_firing_for")),
    (FAILED, remove("keep_firing_for")),
    (STALE_RUN, remove("keep_firing_for")),
    (ROUTER_REBOOT, remove("keep_firing_for")),
    (ROUTER_MAJOR, remove("keep_firing_for")),
    (STALE_HOST, remove("keep_firing_for")),
    (MISSING, remove("keep_firing_for")),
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
