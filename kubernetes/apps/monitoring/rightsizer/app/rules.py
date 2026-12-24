"""When is a request worth changing? Pure functions, no I/O. The rules are explained in docs/plan-rightsizing.md."""
import dataclasses
import json
import math

MIB = 1048576
RECENT, LONG = "360", "2160"  # hours, as keys of the windows KRR reports
OWN_WINDOW = {"critical": "360", "apps": "720", "standard": "2160", "low": "2160"}
TIER_OF_CLASS = {
    "system-node-critical": "critical",
    "system-cluster-critical": "critical",
    "longhorn-critical": "critical",
    "homelab-critical": "critical",
    "homelab-apps": "apps",
    "homelab-low": "low",
}  # anything else is "standard"

# What must run for a fix to land. A person edits this list, never the job.
REPAIR_PATH = {
    "flux-operator", "helm-controller", "kustomize-controller", "source-controller", "notification-controller",
    "coredns", "cilium", "cilium-envoy", "cilium-operator", "kube-multus-ds", "cert-manager-webhook",
    "longhorn-manager", "spegel",
}  # fmt: skip

FLOOR = {"cpu": 0.01, "memory": 16 * MIB}  # smallest request ever proposed; also keeps ratios defined when a value is 0
MIN_HOURS = 336  # a cut needs the workload to have run this long in 90 days
MAX_BURST = {"critical": 2}  # peak / percentile above which a cut is refused; 4 for the other tiers
BUFFER = {"cpu": 1, "memory": 1.1}  # on top of a percentile, as in tiered.py
LIMIT_FLOOR, LIMIT_TARGET = 3, 4  # repair path: below 3x the peak, raise the limit to 4x


@dataclasses.dataclass(frozen=True)
class Steps:
    """Smallest memory change worth proposing, in MiB. Set in the HelmRelease; turn up if the proposals are noisy."""

    memory_raise: int = 64
    memory_cut: int = 64

    @classmethod
    def from_env(cls, env):
        steps = cls(
            memory_raise=int(env.get("RIGHTSIZER_MEMORY_RAISE_MIB") or cls.memory_raise),
            memory_cut=int(env.get("RIGHTSIZER_MEMORY_CUT_MIB") or cls.memory_cut),
        )
        if min(steps.memory_raise, steps.memory_cut) < 1:
            raise ValueError(f"steps must be at least 1 MiB: {steps}")
        return steps


DEFAULT_STEPS = Steps()


def number(value):
    return value if isinstance(value, (int, float)) else None


def matters(resource, current, new, steps=DEFAULT_STEPS):
    """Is the step large enough to be worth a restart and a review?"""
    ratio = max(current, new, FLOOR[resource]) / max(min(current, new), FLOOR[resource])
    if resource == "cpu":
        return abs(current - new) >= 0.1 - 1e-9 and ratio >= 2
    step = steps.memory_raise if new > current else steps.memory_cut
    return ratio >= 1.25 and abs(new - current) >= step * MIB


def round_up(resource, value):
    value = max(value, FLOOR[resource])
    if resource == "cpu":
        return math.ceil(value * 100 - 1e-6) / 100
    return math.ceil(value / MIB / 16 - 1e-6) * 16 * MIB


def decide(resource, tier, workload, current, windows, history, limit, steps=DEFAULT_STEPS):
    """Return (new value or None, reason). Reason is "" when the request fits."""
    own = windows[OWN_WINDOW[tier]]
    wanted = matters(resource, current, own, steps)
    if own > current:
        if RECENT not in windows:
            return None, "raise: no recent data" if wanted else ""
        new = min(own, windows[RECENT])
        if new <= current or not matters(resource, current, new, steps):
            return None, "raise: last 15 days disagree" if wanted else ""
        reason = "raise"
    else:
        new = max(windows.values())
        if new >= current or not matters(resource, current, new, steps):
            return None, "cut: another window disagrees" if wanted else ""
        if history["hours"] < MIN_HOURS:
            return None, "cut: hardly ran"
        if resource == "memory" and (history["peak"] is None or history["peak"] > MAX_BURST.get(tier, 4) * own):
            return None, "cut: bursty"
        if workload in REPAIR_PATH and current < 2 * new:
            return None, "cut: repair path needs 2x"
        reason = "cut"
    new = round_up(resource, new)
    if resource == "memory" and limit and new > limit:
        return None, "raise: above the limit"
    return new, reason


def limit_raise(workload, limit, peak):
    """New memory limit for the repair path, or None. Never lowers a limit."""
    if workload not in REPAIR_PATH or not limit or not peak or limit >= LIMIT_FLOOR * peak:
        return None
    return round_up("memory", LIMIT_TARGET * peak)


def live_pods(tier, scan, classes):
    """The scan's running pods, or none if the workload is of another tier: KRR scans whole namespaces."""
    o = scan["object"]
    live = [p["name"] for p in o["pods"] if f"{o['namespace']}/{p['name']}" in classes]
    if live and TIER_OF_CLASS.get(classes[f"{o['namespace']}/{live[0]}"], "standard") == tier:
        return live
    return []


def evaluate(scans_by_tier, classes, history, steps=DEFAULT_STEPS):
    """One row per running container. classes: {"namespace/pod": priority class}."""
    rows = []
    for tier, scans in scans_by_tier.items():
        for scan in scans:
            o = scan["object"]
            live = live_pods(tier, scan, classes)
            if not live:
                continue
            name = f"{o['namespace']}/{o['name']}/{o['container']}"
            seen = history.get(name, {"peak": None, "hours": 0})
            limit = number(o["allocations"]["limits"]["memory"])
            row = {"name": name, "tier": tier, "replicas": len(live), "limit": limit, **seen}
            row["new_limit"] = limit_raise(o["name"], limit, seen["peak"])
            row["tight"] = bool(limit and seen["peak"] and seen["peak"] > limit * 2 / 3)
            for resource in ("memory", "cpu"):
                current = number(o["allocations"]["requests"][resource])
                info = scan["recommended"]["info"].get(resource) or ""
                windows = json.loads(info) if info.startswith("{") else {}
                long = seen.get("long", {}).get(resource)
                if windows and long is not None:  # KRR's own 90-day value misses pods that ended over 32 days ago
                    windows[LONG] = long * BUFFER[resource]
                if current is None or OWN_WINDOW[tier] not in windows:
                    row[resource] = {"current": current, "new": None, "reason": "no request" if current is None else "no data"}
                    continue
                new, reason = decide(resource, tier, o["name"], current, windows, seen, limit, steps)
                # Always the default steps, so that turning a step up cannot make the fit number look better.
                fits = not matters(resource, current, windows[OWN_WINDOW[tier]])
                row[resource] = {"current": current, "new": new, "reason": reason, "fits": fits, "windows": windows}
            rows.append(row)
    return rows
