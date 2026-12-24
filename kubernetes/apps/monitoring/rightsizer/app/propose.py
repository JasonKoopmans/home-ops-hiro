"""Turn the rows of a run into pull requests, one per workload, and say which new ones were opened."""
import http.client
import json
import math
import re
import urllib.request

import history
import markers
import measure
import report
import rules

TELEGRAM = "https://api.telegram.org"
TIERS = list(measure.PERCENTILES)  # most important first
LABEL = {
    ("requests", "memory"): "memory request",
    ("requests", "cpu"): "CPU request",
    ("limits", "memory"): "memory limit",
}


class TelegramError(RuntimeError):
    pass


def send_telegram(text, token, chat_id, api=TELEGRAM):
    body = {"chat_id": chat_id, "text": text[:4096]}  # Telegram refuses anything longer
    request = urllib.request.Request(
        f"{api}/bot{token}/sendMessage",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
    except (OSError, ValueError, http.client.HTTPException) as error:
        # The URL holds the token, so neither it nor the original exception may reach the log.
        raise TelegramError(f"Telegram refused the message: {getattr(error, 'code', type(error).__name__)}") from None


def _wanted(row):
    """{(section, resource): (live value, new value)}."""
    changes = {
        ("requests", resource): (row[resource]["current"], row[resource]["new"])
        for resource in ("memory", "cpu")
        if row[resource]["new"]
    }
    if row["new_limit"]:
        changes["limits", "memory"] = (row["limit"], row["new_limit"])
    return changes


def _refusal(block, changes):
    for key, (live, _) in changes.items():
        label = ".".join(key)
        if key not in block.values:
            return f"{label} is not in Git"
        if not math.isclose(block.values[key], live):
            return f"{label} in Git is not the live value"
    return None


def _is_ready(resource):
    conditions = resource.get("status", {}).get("conditions") or []
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)


def _unhealthy(namespace, workload, kind, pods, releases):
    pattern = re.compile(f"{re.escape(workload)}-{history.SUFFIX[kind]}")
    own = [
        p
        for p in pods
        if p["metadata"]["namespace"] == namespace
        and pattern.fullmatch(p["metadata"]["name"])
        and p["status"]["phase"] != "Succeeded"
    ]
    if not own:
        return "no pod found"
    if not all(_is_ready(p) for p in own):
        return "a pod is not Ready"
    names = {workload}
    for p in own:
        labels = p["metadata"].get("labels") or {}
        names.update(labels.get(f"app.kubernetes.io/{key}") for key in ("instance", "part-of"))
    for release in releases:
        meta, spec = release["metadata"], release.get("spec") or {}
        target = spec.get("targetNamespace")
        release_name = spec.get("releaseName") or (f"{target}-{meta['name']}" if target else meta["name"])
        if (target or meta["namespace"]) == namespace and release_name in names and not _is_ready(release):
            return "its HelmRelease is not Ready"
    return None


def _amount(resource, value):
    return report._amount(resource, value) + report.UNIT[resource][1]


def _title(workload, containers):
    several = len(containers) > 1
    parts = [
        f"{'raise' if new > live else 'cut'} {row['name'].rsplit('/', 1)[1] + ' ' if several else ''}"
        f"{LABEL[key]} to {_amount(key[1], new)}"
        for row, _, changes in containers
        for key, (live, new) in changes.items()
    ]
    return f"fix({workload}): {', '.join(parts)}"


def _body(namespace, workload, kind, containers):
    row = containers[0][0]
    cpu, memory = measure.PERCENTILES[row["tier"]]
    lines = [f"Tier: {row['tier']} (memory P{memory}, CPU P{cpu})."]
    for row, _, changes in containers:
        lines += ["", f"### `{row['name'].rsplit('/', 1)[1]}`", ""]
        for (section, resource), (live, new) in changes.items():
            line = f"- {LABEL[section, resource]}: {_amount(resource, live)} to {_amount(resource, new)}."
            if section == "requests":
                windows = sorted(row[resource]["windows"].items(), key=lambda w: int(w[0]))
                seen = ", ".join(f"{int(hours) // 24} days {_amount(resource, value)}" for hours, value in windows)
                line += f" P{memory if resource == 'memory' else cpu}: {seen}."
            lines.append(line)
        peak = "unknown" if row["peak"] is None else _amount("memory", row["peak"])
        lines.append(f"- 90-day memory peak {peak}, ran {round(row['hours'])} hours.")
    lines += [
        "",
        f"Merging restarts {kind} `{namespace}/{workload}` ({row['replicas']} replicas).",
        "",
        "Close this to silence it for 90 days, or remove the marker to stop for good.",
    ]
    return "\n".join(lines)


def propose(rows, scans_by_tier, pods, releases, client, notify, now):
    """Open or update the pull requests. Return {workload or container: why it was skipped}.

    pods and releases are Kubernetes API objects, client is a github.GitHub, notify takes the message text.
    """
    changing = [(row, _wanted(row)) for row in rows if _wanted(row)]
    if not changing:
        return {}
    base = client.head()
    files = client.files(base)
    blocks, problems = markers.find(files)

    skipped, workloads = {}, {}
    for row, changes in changing:
        name = row["name"]
        block = blocks.get(name)
        if not block:
            skipped[name] = problems.get(name, "no marker")
        elif refusal := _refusal(block, changes):
            skipped[name] = refusal
        else:
            workloads.setdefault(tuple(name.split("/")[:2]), []).append((row, block, changes))

    kinds = {
        (scan["object"]["namespace"], scan["object"]["name"]): scan["object"]["kind"]
        for scans in scans_by_tier.values()
        for scan in scans
    }
    for key in list(workloads):
        if reason := _unhealthy(*key, kinds[key], pods, releases):
            skipped["/".join(key)] = reason
            del workloads[key]

    def priority(key):
        containers = workloads[key]
        raises = any(new > live for _, _, changes in containers for live, new in changes.values())
        return not raises, TIERS.index(containers[0][0]["tier"]), key

    branches = {f"rightsize/{'-'.join(key)}": key for key in sorted(workloads, key=priority)}
    opened = []
    try:
        for branch, refusal in client.choose(list(branches), now).items():
            namespace, workload = key = branches[branch]
            if refusal:
                skipped["/".join(key)] = refusal
                continue
            containers, changed = workloads[key], {}
            for _, block, changes in containers:
                text = changed.get(block.path, files[block.path])
                changed[block.path] = markers.rewrite(text, block, {k: new for k, (_, new) in changes.items()})
            title = _title(workload, containers)
            client.commit(branch, base, changed, title)
            link, is_new = client.pull_request(branch, title, _body(namespace, workload, kinds[key], containers))
            if is_new:
                opened.append(f"{title}\n{link}")
    finally:
        # A later run would not see these as new, so they are announced even if a later one failed.
        if opened:
            notify("\n\n".join(["Rightsizer opened pull requests:", *opened]))
    return skipped
