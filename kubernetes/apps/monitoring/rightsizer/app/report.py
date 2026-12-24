"""What a run has to say, built from the rows of rules.evaluate. Pure functions, no I/O."""
import collections
import json

import rules

UNIT = {"memory": (rules.MIB, "Mi"), "cpu": (0.001, "m"), "limit": (rules.MIB, "Mi")}
WORD = {"memory": "memory", "cpu": "CPU"}


def _changes(rows):
    """(resource, row, old, new, reason), largest first within each resource."""
    out = []
    for row in rows:
        for resource in ("memory", "cpu"):
            x = row[resource]
            if x["new"]:
                out.append((resource, row, x["current"], x["new"], x["reason"]))
        if row["new_limit"]:
            out.append(("limit", row, row["limit"], row["new_limit"], "raise"))

    def order(change):
        resource, row, old, new, _ = change
        return (-new if resource == "limit" else -abs(new - old)), row["name"]

    return sorted(out, key=order)


def _held(rows):
    return [
        (resource, row, row[resource]["current"], row[resource]["reason"])
        for row in rows
        for resource in ("memory", "cpu")
        if not row[resource]["new"] and row[resource]["reason"] not in ("", "no data", "no request")
    ]


def _amount(resource, value):
    return str(round(value / UNIT[resource][0]))


def _labels(rows):
    """{row name: the shortest name a person would recognise}."""
    containers = collections.Counter(row["name"].rsplit("/", 1)[0] for row in rows)
    labels = {}
    for row in rows:
        namespace, workload, container = row["name"].split("/")
        if container.startswith(workload):
            labels[row["name"]] = container
        elif containers[f"{namespace}/{workload}"] > 1:
            labels[row["name"]] = f"{workload}/{container}"
        else:
            labels[row["name"]] = workload
    return labels


def _fit(rows):
    """{tier: (containers that fit, containers rated)}."""
    out = {}
    for row in rows:
        if "fits" in row["memory"]:
            fit, rated = out.get(row["tier"], (0, 0))
            out[row["tier"]] = fit + row["memory"]["fits"], rated + 1
    return out


def _tight(rows):
    return sum(row["tight"] for row in rows)


def telegram(rows):
    fit = _fit(rows).values()
    lines = [
        f"Rightsizer, report only. Fit {sum(f for f, _ in fit)} of {sum(r for _, r in fit)}, "
        f"tight limits {_tight(rows)}."
    ]
    labels, changes = _labels(rows), _changes(rows)
    for resource in ("memory", "cpu"):
        for reason in ("raise", "cut"):
            found = [c for c in changes if c[0] == resource and c[4] == reason]
            if not found:
                continue
            unit = UNIT[resource][1]
            parts = [
                f"{labels[row['name']]} {_amount(resource, old)}{'m' if resource == 'cpu' else ''}"
                f" to {_amount(resource, new)}{unit}"
                for _, row, old, new, _ in found
            ]
            lines.append(f"Would {reason} {WORD[resource]}: {', '.join(parts)}")
    limits = [labels[c[1]["name"]] for c in changes if c[0] == "limit"]
    if limits:
        lines.append(f"Would raise limits: {', '.join(limits)}")
    if not changes:
        lines.append("Nothing to propose.")
    held = len(_held(rows))
    if held:
        lines.append(f"Held back: {held} (reasons in the log)")
    return "\n".join(lines)


def json_lines(rows):
    return "\n".join(json.dumps(row, separators=(",", ":")) for row in rows)


def table(rows):
    def amount(resource, value):
        return _amount(resource, value) + UNIT[resource][1]

    lines = [("CHANGE", "CONTAINER", "FROM", "TO", "REASON")]
    lines += [
        (resource, row["name"], amount(resource, old), amount(resource, new), reason)
        for resource, row, old, new, reason in _changes(rows)
    ]
    lines += [
        (resource, row["name"], amount(resource, current), "-", reason)
        for resource, row, current, reason in _held(rows)
    ]
    widths = [max(len(line[i]) for line in lines) for i in range(4)]
    return "\n".join("  ".join([*(c.ljust(w) for c, w in zip(line, widths)), line[4]]) for line in lines)


def otlp(rows, time_ns):
    """The two numbers as an OTLP metrics request in its JSON form."""

    def point(value, **attributes):
        return {
            "asInt": str(value),
            "timeUnixNano": str(time_ns),
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
        }

    def gauge(name, points):
        return {"name": name, "gauge": {"dataPoints": points}}

    fit = _fit(rows)
    metrics = [
        gauge("rightsizer_fit_containers", [point(f, tier=tier) for tier, (f, _) in fit.items()]),
        gauge("rightsizer_rated_containers", [point(r, tier=tier) for tier, (_, r) in fit.items()]),
        gauge("rightsizer_tight_limits", [point(_tight(rows))]),
    ]
    service = {"key": "service.name", "value": {"stringValue": "rightsizer"}}
    return {
        "resourceMetrics": [
            {
                "resource": {"attributes": [service]},
                "scopeMetrics": [{"scope": {"name": "rightsizer"}, "metrics": metrics}],
            }
        ]
    }
