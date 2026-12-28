#!/usr/bin/env python3
"""promtool tests for prometheusrule-plex.yaml. Needs Docker and PyYAML. CI does not run it.

    python3 scripts/plex-rules.test.py             # the rules as committed must pass
    python3 scripts/plex-rules.test.py --mutate    # and each broken copy must fail
"""
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-plex.yaml"


def series(name, values, **labels):
    text = ",".join(f'{key}="{value}"' for key, value in labels.items())
    return {"series": f"{name}{{{text}}}", "values": values}


def uname(host, platform, values):
    return series("node_uname_info", values, host=host, platform=platform)


def mounts(values=("1x200",) * 3, error="0x200"):
    out = []
    for index, value in enumerate(values):
        labels = {"host": "p", "platform": "plex", "fstype": "nfs4", "mountpoint": f"/m{index}"}
        out.append(series("node_filesystem_size_bytes", value, **labels))
        out.append(series("node_filesystem_device_error", error if index == 0 else "0x200", **labels))
    return out


def alert(at, name, *labels):
    return {"eval_time": at, "alertname": name, "exp_alerts": [{"exp_labels": {"severity": "warning", **x}} for x in labels]}


ALERTS = ("HostPushMetricsMissing", "HostPlexDown", "HostPlexCollectorStale", "HostPlexMediaMountMissing")


def quiet(at):
    return [alert(at, name) for name in ALERTS]


def healthy():
    return [
        uname("p", "plex", "1x200"),
        series("plex_up", "1x200", host="p"),
        # 1m steps: the sample value is the time of the sample, so the age stays 0.
        series("plex_collector_last_success_timestamp_seconds", "0+60x200", host="p"),
        *mounts(),
    ]


def without(base, prefix):
    return [s for s in base if not s["series"].startswith(prefix)]


def case(input_series, *checks):
    return {"interval": "1m", "input_series": input_series, "alert_rule_test": list(checks)}


TESTS = [
    case(healthy(), *quiet("30m"), *quiet("150m")),
    # A host stops pushing; a cluster node and a never-seen host do not count.
    case(
        [*healthy(), uname("vm9", "proxmox", "1x30 stale"), uname("other", "linux", "1x30 stale")],
        alert("39m", "HostPushMetricsMissing"),
        alert("45m", "HostPushMetricsMissing", {"host": "vm9"}),
        alert("150m", "HostPushMetricsMissing", {"host": "vm9"}),
    ),
    # It clears by itself two days after the last sample.
    case(
        [uname("vm9", "proxmox", "1x30 stale")],
        alert("47h", "HostPushMetricsMissing", {"host": "vm9"}),
        alert("49h", "HostPushMetricsMissing"),
    ),
    case(
        [*without(healthy(), "plex_up"), series("plex_up", "1x20 0x20 1x100", host="p")],
        alert("25m", "HostPlexDown"),
        alert("27m", "HostPlexDown", {"host": "p"}),
        alert("45m", "HostPlexDown"),
        alert("35m", "HostPlexCollectorStale"),
    ),
    # One short outage must not alert.
    case([*without(healthy(), "plex_up"), series("plex_up", "1x20 0x3 1x100", host="p")], alert("25m", "HostPlexDown")),
    case(
        [*without(healthy(), "plex_collector"),
         series("plex_collector_last_success_timestamp_seconds", "0+60x30 1800x100", host="p")],
        # stale from 30m, older than 10m from 41m, held for 10m
        alert("50m", "HostPlexCollectorStale"),
        alert("52m", "HostPlexCollectorStale", {"host": "p"}),
    ),
    case(
        without(without(healthy(), "plex_up"), "plex_collector"),
        alert("9m", "HostPlexCollectorStale"),
        alert("11m", "HostPlexCollectorStale", {}),
    ),
    # One mount gone.
    case(
        [*without(healthy(), "node_filesystem"), *mounts(("1x200", "1x200", "1x20 stale"))],
        alert("25m", "HostPlexMediaMountMissing"),
        alert("40m", "HostPlexMediaMountMissing", {"host": "p"}),
    ),
    # All mounts gone while the host still pushes.
    case(without(healthy(), "node_filesystem"), alert("15m", "HostPlexMediaMountMissing", {"host": "p"})),
    # A mount that answers with an error.
    case(
        [*without(healthy(), "node_filesystem"), *mounts(error="0x20 1x100")],
        alert("25m", "HostPlexMediaMountMissing"),
        alert("35m", "HostPlexMediaMountMissing", {"host": "p"}),
    ),
    # The whole container gone: only the push alert speaks for the mounts.
    case(
        [uname("p", "plex", "1x20 stale"), *mounts(("1x20 stale",) * 3, "0x20 stale")],
        alert("60m", "HostPlexMediaMountMissing"),
        alert("60m", "HostPushMetricsMissing", {"host": "p"}),
    ),
]

def rules():
    spec = yaml.safe_load(RULE.read_text().replace("$$", "$"))["spec"]
    for group in spec["groups"]:
        for rule in group["rules"]:
            del rule["annotations"]  # promtool compares them exactly; the labels are what matter
    return spec


def run(spec, directory):
    (directory / "rules.yml").write_text(yaml.safe_dump(spec, width=10000))
    (directory / "tests.yml").write_text(yaml.safe_dump(
        {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": TESTS}, width=10000))
    return subprocess.run(
        ["docker", "run", "--rm", "-v", f"{directory}:/t", "-w", "/t", "--entrypoint", "/bin/promtool",
         "prom/prometheus:latest", "test", "rules", "tests.yml"],
        capture_output=True, text=True,
    )


def mutated(spec, rule_name, change):
    copy = yaml.safe_load(yaml.safe_dump(spec, width=10000))
    for rule in copy["groups"][0]["rules"]:
        if rule["alert"] == rule_name:
            change(rule)
    return copy


def replace(old, new):
    def change(rule):
        expr = " ".join(rule["expr"].split())
        assert old in expr, (rule["alert"], old, expr)
        rule["expr"] = expr.replace(old, new)
    return change


def hold(value):
    def change(rule):
        rule["for"] = value
    return change


# Each breaks one property of one rule; the suite must notice every one.
MUTATIONS = [
    ("HostPushMetricsMissing", replace("[2d]", "[20m]")),
    ("HostPushMetricsMissing", replace('platform=~"plex|nas|proxmox"}[2d]', 'platform=~".+"}[2d]')),
    ("HostPushMetricsMissing", hold("1m")),
    ("HostPlexDown", hold("1m")),
    ("HostPlexCollectorStale", replace("> 600", "> 6000")),
    ("HostPlexCollectorStale", replace("or absent(plex_up)", "")),
    ("HostPlexMediaMountMissing", replace(") < 3", ") < 2")),
    ("HostPlexMediaMountMissing", replace('or 0 * count by (host) (node_uname_info{platform="plex"})', "")),
    ("HostPlexMediaMountMissing", replace("== 1", "== 2")),
]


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
