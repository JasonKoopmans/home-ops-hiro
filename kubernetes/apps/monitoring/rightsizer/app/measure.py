"""Run one KRR pass per tier. Pods are Kubernetes API objects, as parsed JSON."""
import json
import pathlib
import subprocess
import sys

import rules

THANOS = "http://thanos-query.monitoring.svc.cluster.local:10902"
TIERED = pathlib.Path(__file__).with_name("tiered.py")
PERCENTILES = {"critical": (99, 99), "apps": (95, 95), "standard": (90, 90), "low": (80, 90)}  # cpu, memory
# Pods with any other owner (static pods, CloudNativePG, Longhorn instance managers) are invisible to KRR.
KRR_OWNERS = {"ReplicaSet", "StatefulSet", "DaemonSet", "Job"}
MIN_COVERAGE = 0.8


class MeasureError(RuntimeError):
    pass


def _key(pod):
    return f"{pod['metadata']['namespace']}/{pod['metadata']['name']}"


def _by_tier(pods):
    tiers = {tier: [] for tier in PERCENTILES}
    for pod in pods:
        if any(o["kind"] in KRR_OWNERS for o in pod["metadata"].get("ownerReferences") or []):
            tiers[rules.TIER_OF_CLASS.get(pod["spec"].get("priorityClassName"), "standard")].append(pod)
    return {tier: found for tier, found in tiers.items() if found}


def commands(pods, thanos=THANOS):
    out = {}
    for tier, found in _by_tier(pods).items():
        cpu, memory = PERCENTILES[tier]
        command = [
            sys.executable, str(TIERED), "tiered", "-p", thanos, "-w", "2", "--cpu-min", "10", "--mem-min", "16",
            "--timeframe-duration", "10", "--history_duration", rules.LONG, "-f", "json", "-q", "--logtostderr",
            "--own_hours", rules.OWN_WINDOW[tier], "--cpu_percentile", str(cpu), "--memory_percentile", str(memory),
        ]  # fmt: skip
        for namespace in sorted({p["metadata"]["namespace"] for p in found}):
            command += ["-n", namespace]
        out[tier] = command
    return out


def run(command):
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True)
    return result.returncode, result.stdout


def _check_coverage(tier, pods, scans):
    covered = set()
    for scan in scans:
        o, info = scan["object"], scan["recommended"]["info"].get("memory") or ""
        if info.startswith("{") and rules.OWN_WINDOW[tier] in json.loads(info):
            covered.update((f"{o['namespace']}/{p['name']}", o["container"]) for p in o["pods"])
    running = [(_key(p), c["name"]) for p in pods if p["status"]["phase"] == "Running" for c in p["spec"]["containers"]]
    found = sum(c in covered for c in running)
    if found < MIN_COVERAGE * len(running):
        raise MeasureError(f"{tier}: only {found} of {len(running)} running containers have data")


def measure(pods, runner=run, thanos=THANOS):
    """Return (scans by tier, {"namespace/pod": priority class}), as rules.evaluate takes them."""
    planned = commands(pods, thanos)
    if not planned:
        raise MeasureError("no pods to measure")
    tiers, scans_by_tier = _by_tier(pods), {}
    for tier, command in planned.items():
        code, stdout = runner(command)
        if code:
            raise MeasureError(f"{tier}: KRR exited with {code}")
        try:
            scans_by_tier[tier] = json.loads(stdout)["scans"]
        except (ValueError, KeyError) as error:
            raise MeasureError(f"{tier}: KRR output is not a scan result: {error!r}") from error
        _check_coverage(tier, tiers[tier], scans_by_tier[tier])
    return scans_by_tier, {_key(p): p["spec"].get("priorityClassName") or "" for p in pods}
