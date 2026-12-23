#!/usr/bin/env python3
"""List Prometheus metric names that no loaded rule and no Grafana dashboard reads.

Read-only: every request is a GET, through the API server's service proxy.
When to run it and what to cut: docs/runbook-prometheus-cardinality.md.

Usage: scripts/prometheus-unread-metrics.py [--min-series N] [--self-test]
Env:   KUBECONFIG

"Read" errs towards yes: a name counts as read if it appears anywhere in a rule
expression or a dashboard JSON, or matches a __name__ regex selector there. It
cannot see Explore queries, other API clients (the Prometheus MCP server, n8n)
or dashboards saved only in Grafana's database. The last column lists files in
this repository that name the metric; check those before dropping it.

Not `mimirtool analyze`: it needs a separate binary, the dashboards and rules
exported to files first, and it skips __name__ regex selectors.
"""

import argparse
import collections
import json
import pathlib
import re
import subprocess
import sys
import urllib.parse

PROMETHEUS = "/api/v1/namespaces/monitoring/services/kube-prometheus-stack-prometheus:http-web/proxy"
NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
NAME_SELECTOR = re.compile(r'__name__\s*=(~?)\s*"((?:[^"\\]|\\.)*)"')
GRAFANA_VARIABLE = re.compile(r"\$\{[^}]*\}|\$\w+|\[\[\w+\]\]")
# A regex matching any of these selects "everything", so it says nothing about use.
NONSENSE = ("zz_unused_zz", "zz_unused_zz_total", "zz_unused_zz_bucket")
ROOT = pathlib.Path(__file__).resolve().parent.parent
# The runbook lists kept names, so it would mark them as named in the repository.
NOT_A_MENTION = {"prometheus-unread-metrics.py", "runbook-prometheus-cardinality.md"}


def die(message):
    sys.exit(f"ERROR: {message}")


def kubectl(*args):
    result = subprocess.run(["kubectl", *args], capture_output=True, text=True)
    if result.returncode != 0:
        die(f"kubectl {' '.join(args)}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def prometheus(path):
    body = kubectl("get", "--raw", PROMETHEUS + path)
    if body.get("status") != "success":
        die(f"Prometheus {path}: {body}")
    return body["data"]


def strings(node):
    """Every string value in a parsed JSON document."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def names_read(expressions, metrics):
    """Return (metric names read by the expressions, regex selectors too broad to count)."""
    tokens, patterns = set(), set()
    for expression in expressions:
        tokens.update(NAME.findall(expression))
        for tilde, value in NAME_SELECTOR.findall(expression):
            if tilde:
                patterns.add(value.replace("\\\\", "\\"))
    read, broad = tokens & set(metrics), set()
    for pattern in patterns:
        try:
            regex = re.compile(GRAFANA_VARIABLE.sub(".*", pattern))
        except re.error:
            die(f"cannot parse __name__ selector {pattern!r}")
        if any(regex.fullmatch(name) for name in NONSENSE):
            broad.add(pattern)
        else:
            read.update(name for name in metrics if regex.fullmatch(name))
    return read, broad


def rule_expressions():
    queries = [rule["query"] for group in prometheus("/api/v1/rules")["groups"] for rule in group["rules"]]
    if not queries:
        die("no rules loaded; refusing to call everything unread")
    return queries


def dashboard_expressions():
    items = kubectl("get", "configmaps", "-A", "-l", "grafana_dashboard", "-o", "json")["items"]
    expressions, count = [], 0
    for item in items:
        for key, value in item.get("data", {}).items():
            try:
                expressions.extend(strings(json.loads(value)))
            except json.JSONDecodeError as error:
                meta = item["metadata"]
                die(f"dashboard {meta['namespace']}/{meta['name']} {key} is not JSON: {error}")
            count += 1
    if not count:
        die("no dashboards found; refusing to call everything unread")
    return expressions, count


def repository_mentions(names):
    mentions = collections.defaultdict(list)
    for folder in ("kubernetes", "scripts", "docs"):
        for path in sorted((ROOT / folder).rglob("*")):
            if not path.is_file() or path.name in NOT_A_MENTION or path.name.endswith(".sops.yaml"):
                continue
            for name in names & set(NAME.findall(path.read_text(errors="ignore"))):
                mentions[name].append(str(path.relative_to(ROOT)))
    return mentions


def self_test():
    metrics = ["a_total", "b_bucket", "b_count", "c_x", "d_y", "e_z"]
    read, broad = names_read(
        ['sum(rate(a_total[5m]))', 'label_values(b_count, job)', '{__name__=~"c_.*"}', '{__name__=~".+"}', 'x{__name__!~"d_y_no"}'],
        metrics,
    )
    assert read == {"a_total", "b_count", "c_x"}, read
    assert broad == {".+"}, broad
    assert names_read(['{__name__=~"$prefix.*"}'], metrics)[0] == set()
    assert names_read(['{__name__=~"e_$suffix"}'], metrics)[0] == {"e_z"}
    assert names_read(['{__name__="d_y"}'], metrics)[0] == {"d_y"}
    print("ok")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min-series", type=int, default=500, help="list unread names at least this large (default 500)")
    parser.add_argument("--self-test", action="store_true", help="check the matching logic without a cluster")
    args = parser.parse_args()
    if args.self_test:
        return self_test()

    head = prometheus("/api/v1/status/tsdb?limit=1")["headStats"]["numSeries"]
    query = urllib.parse.quote('count by (__name__, job) ({__name__=~".+"})')
    series, jobs = collections.Counter(), collections.defaultdict(set)
    for row in prometheus(f"/api/v1/query?query={query}")["result"]:
        name = row["metric"]["__name__"]
        series[name] += int(row["value"][1])
        jobs[name].add(row["metric"].get("job", "-"))

    rules = rule_expressions()
    dashboards, dashboard_count = dashboard_expressions()
    read, broad = names_read(rules + dashboards, series)

    unread = sorted((name for name in series if name not in read), key=lambda name: (-series[name], name))
    large = [name for name in unread if series[name] >= args.min_series]
    tail = [name for name in unread if series[name] < args.min_series]
    mentions = repository_mentions(set(large))

    total = sum(series.values())
    unread_total = sum(series[name] for name in unread)
    print(f"Head series: {head}")
    print(f"Active series: {total} in {len(series)} names")
    print(f"Read by {len(rules)} rules and {dashboard_count} dashboards: {len(read)} names, {total - unread_total} series")
    print(f"Unread: {len(unread)} names, {unread_total} series ({100 * unread_total / total:.0f}%)")
    for pattern in sorted(broad):
        print(f"Ignored as too broad: __name__=~{pattern!r}")

    print(f"\nUnread with >= {args.min_series} series: {len(large)} names, {sum(series[n] for n in large)} series")
    print("series\tmetric\tjobs\tnotes")
    for name in large:
        notes = []
        if name.endswith("_bucket"):
            stem = name.removesuffix("_bucket")
            kept = [suffix for suffix in ("_sum", "_count") if stem + suffix in read]
            if kept:
                notes.append("read: " + " ".join(kept))
        if name in mentions:
            notes.append("named in: " + " ".join(mentions[name][:3]))
        print(f"{series[name]}\t{name}\t{','.join(sorted(jobs[name]))}\t{'; '.join(notes)}")
    print(f"\nUnread under {args.min_series} series: {len(tail)} names, {sum(series[n] for n in tail)} series (leave them)")


if __name__ == "__main__":
    main()
