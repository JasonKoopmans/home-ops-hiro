#!/usr/bin/env python3
"""promtool tests for prometheusrule-plex.yaml. Needs Docker and PyYAML. CI does not run it.

    python3 scripts/plex-rules.test.py             # the rules as committed must pass
    python3 scripts/plex-rules.test.py --mutate    # and each broken copy must fail
"""
import json
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-plex.yaml"
DASHBOARD = RULE.with_name("grafana-dashboard-plex.yaml")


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


ALERTS = (
    "HostPushMetricsMissing", "HostPlexDown", "HostPlexCollectorStale", "HostPlexMediaMountMissing",
    "HostProxmoxStateStale", "HostReplicationStale", "HostBackupStale", "HostPlexDataDiskLow",
)


def quiet(at):
    return [alert(at, name) for name in ALERTS]


def healthy():
    return [
        uname("p", "plex", "1x200"),
        series("plex_up", "1x200", host="p"),
        # 1m steps: the sample value is the time of the sample, so the age stays 0.
        series("plex_collector_last_success_timestamp_seconds", "0+60x200", host="p"),
        *mounts(),
        uname("h", "proxmox", "1x200"),
        state("h", "0+60x200"),
        series("proxmox_replication_last_sync_timestamp_seconds", "0+60x200", replication_job="1-0", guest="g", host="h"),
        series("proxmox_replication_fail_count", "0x200", replication_job="1-0", guest="g", host="h"),
        series("proxmox_backup_last_timestamp_seconds", "0x200", vmid="1", guest="g", host="h"),
        series("proxmox_guest_running", "1x200", vmid="1", guest="g", host="h"),
        data_disk("20000000000x200"),
    ]


def state(host, values):
    return series("proxmox_state_collector_last_success_timestamp_seconds", values, host=host)


def data_disk(values):
    return series("node_filesystem_avail_bytes", values, host="p", platform="plex", mountpoint="/var/lib/plexmediaserver")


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

JOB = {"replication_job": "1-0", "guest": "g"}
BACKUP = {"vmid": "1", "guest": "g"}


def replication(last_sync, fails="0x200", host="h"):
    return [
        series("proxmox_replication_last_sync_timestamp_seconds", last_sync, **JOB, host=host),
        series("proxmox_replication_fail_count", fails, **JOB, host=host),
    ]


def backup(age_hours, running="1x3000", host="h"):
    # The timestamp stays still while time passes, so the age at time t is t + age_hours.
    return [
        series("proxmox_backup_last_timestamp_seconds", f"{-age_hours * 3600}x3000", **BACKUP, host=host),
        series("proxmox_guest_running", running, **BACKUP, host=host),
    ]


TESTS += [
    # A host pushes but its collector is absent, or its last success stops moving.
    case(
        [uname("h", "proxmox", "1x200")],
        alert("14m", "HostProxmoxStateStale"),
        alert("16m", "HostProxmoxStateStale", {"host": "h"}),
    ),
    case(
        [uname("h", "proxmox", "1x200"), state("h", "0+60x30 1800x100")],
        # stops at 30m, 900s old at 45m, held for 15m
        alert("59m", "HostProxmoxStateStale"),
        alert("61m", "HostProxmoxStateStale", {"host": "h"}),
    ),
    # One healthy host does not hide another.
    case(
        [uname("h", "proxmox", "1x200"), state("h", "0+60x200"), uname("i", "proxmox", "1x200")],
        alert("20m", "HostProxmoxStateStale", {"host": "i"}),
    ),
    # Replication stops at 30m: over an hour old after 90m, held 15m.
    case(
        replication("0+60x30 1800x200"),
        alert("104m", "HostReplicationStale"),
        alert("107m", "HostReplicationStale", JOB),
    ),
    case(
        replication("0+60x200", "0x20 3x100"),
        alert("34m", "HostReplicationStale"),
        alert("37m", "HostReplicationStale", JOB),
    ),
    case(replication("0+60x200", "2x200"), alert("60m", "HostReplicationStale")),
    # After a failover the old node's stale series is outvoted by the new one.
    case(
        [*replication("0x200", host="old"), *replication("0+60x200", host="new")],
        alert("150m", "HostReplicationStale"),
    ),
    # 35 hours old at the start: past 36 hours after 60m, held 30m.
    case(
        backup(35),
        alert("89m", "HostBackupStale"),
        alert("92m", "HostBackupStale", BACKUP),
    ),
    # A stopped guest is left alone.
    case(backup(100, running="0x3000"), alert("90m", "HostBackupStale")),
    case(backup(1), alert("10h", "HostBackupStale")),
    case(
        [data_disk("20000000000x10 9000000000x100")],
        alert("24m", "HostPlexDataDiskLow"),
        alert("27m", "HostPlexDataDiskLow", {"host": "p", "platform": "plex", "mountpoint": "/var/lib/plexmediaserver"}),
    ),
    case([data_disk("11000000000x100")], alert("60m", "HostPlexDataDiskLow")),
]


def panel_query(title):
    """The first query of a dashboard panel: its failure states are tested like a rule's."""
    body = DASHBOARD.read_text().split("  plex.json: |\n")[1].replace("$$", "$")
    def every(panels):
        for panel in panels:
            yield panel
            yield from every(panel.get("panels", []))
    return next(p for p in every(json.loads(body)["panels"]) if p["title"] == title)["targets"][0]["expr"]


def query(expr, at, *samples):
    return {"expr": expr, "eval_time": at, "exp_samples": [{"labels": labels, "value": value} for labels, value in samples]}


def dashboard_tests():
    tile = panel_query("vm03")
    plex_runs = series("proxmox_guest_running", "1x200", vmid="1", guest="g", host="vm03", role="plex")
    tiles = [
        # running here, nothing here, collector stopped, collector stale
        ([plex_runs, state("vm03", "0+60x200")], query(tile, "60m", ("{}", 1))),
        ([state("vm03", "0+60x200")], query(tile, "60m", ("{}", 0))),
        ([uname("vm03", "proxmox", "1x200")], query(tile, "60m")),
        ([plex_runs, state("vm03", "0x200")], query(tile, "60m")),
    ]
    # Each of the new alerts must give the "Firing alerts" panel a row.
    listed = f'count by (alertname, guest) ({panel_query("Firing alerts")})'
    def row(name, guest=""):
        extra = f', guest="{guest}"' if guest else ""
        return (f'{{alertname="{name}"{extra}}}', 1)
    # Keeps HostPlexCollectorStale out of the panel.
    plex = [series("plex_up", "1x200", host="p"), series("plex_collector_last_success_timestamp_seconds", "0+60x200", host="p")]
    alerts = [
        ([uname("vm03", "proxmox", "1x200")], query(listed, "60m", row("HostProxmoxStateStale"))),
        (replication("0x200"), query(listed, "150m", row("HostReplicationStale", "g"))),
        ([*backup(100), series("proxmox_guest_running", "1x3000", **BACKUP, host="h2", role="plex")],
         query(listed, "90m", row("HostBackupStale", "g"))),
        # A stale backup of another guest is left off the Plex view.
        (backup(100), query(listed, "90m")),
    ]
    # Two hosts know different backup times for one guest: the newer one counts, and no backup stays "none".
    table = panel_query("Newest backup, per guest")
    seen = [series("proxmox_backup_last_timestamp_seconds", "600x100", vmid="1", guest="g", host="h1"),
            series("proxmox_backup_last_timestamp_seconds", "3000x100", vmid="1", guest="g", host="h2"),
            series("proxmox_guest_running", "1x100", vmid="1", guest="g", host="h2"),
            series("proxmox_guest_running", "1x100", vmid="2", guest="n", host="h2")]
    tiles.append((seen, query(table, "60m", ('{guest="g", vmid="1"}', 600), ('{guest="n", vmid="2"}', 999999999))))
    return [{"interval": "1m", "input_series": inputs, "promql_expr_test": [check]}
            for inputs, check in tiles + [([*inputs, *plex], check) for inputs, check in alerts]]


def rules():
    spec = yaml.safe_load(RULE.read_text().replace("$$", "$"))["spec"]
    for group in spec["groups"]:
        for rule in group["rules"]:
            del rule["annotations"]  # promtool compares them exactly; the labels are what matter
    return spec


def run(spec, directory):
    (directory / "rules.yml").write_text(yaml.safe_dump(spec, width=10000))
    (directory / "tests.yml").write_text(yaml.safe_dump(
        {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": TESTS + dashboard_tests()}, width=10000))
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
    ("HostProxmoxStateStale", replace("< 900", "< 90000")),
    ("HostProxmoxStateStale", hold("1m")),
    ("HostReplicationStale", replace("> 3600", "> 36000")),
    ("HostReplicationStale", replace(">= 3", ">= 2")),
    ("HostReplicationStale", replace("time() - max by", "time() - min by")),
    ("HostBackupStale", replace("36 * 3600", "360 * 3600")),
    ("HostBackupStale", replace("== 1", ">= 0")),
    ("HostBackupStale", hold("1m")),
    ("HostPlexDataDiskLow", replace("10 * 1024 ^ 3", "1 * 1024 ^ 3")),
    ("HostPlexDataDiskLow", replace("10 * 1024 ^ 3", "20 * 1024 ^ 3")),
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
