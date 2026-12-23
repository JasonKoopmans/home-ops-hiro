#!/usr/bin/env python3
"""Report Prometheus metric names that nothing reads, and names that were asked for but are not there.

Read-only: every request is a GET, through the API server's service proxy.
When to run it and what to cut: docs/runbook-prometheus-cardinality.md.

It only reports. Dropping a metric is a change to a ServiceMonitor or PodMonitor in this repository.

Usage: scripts/prometheus-metrics-report.py [--min-series N] [--days N] [--self-test]
Env:   KUBECONFIG

"Read" errs towards yes: a name counts as read if it appears anywhere in a rule
expression or a dashboard JSON, or matches a __name__ regex selector there.
Ad-hoc readers (Explore, the Prometheus and Grafana MCP servers) show up through
the Thanos Query request log in Loki, which keeps 14 days at most; queries sent
straight to Prometheus are not in it. The last column lists files in this
repository that name the metric; check those before dropping it.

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
import time
import urllib.parse

PROMETHEUS = "/api/v1/namespaces/monitoring/services/kube-prometheus-stack-prometheus:http-web/proxy"
LOKI = "/api/v1/namespaces/monitoring/services/loki:3100/proxy"
# Thanos Query logs the matchers of every select at debug level (--log.level=debug, thanos HelmRelease).
QUERY_LOG = '{namespace="monitoring", pod=~"thanos-query-[a-z0-9]+-[a-z0-9]+"} |= "__name__"'
LOGGED_NAME = re.compile(r'matchers:<(?:type:(\w+) )?name:\\"__name__\\" value:\\"(.*?)\\" >')
NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
NAME_SELECTOR = re.compile(r'__name__\s*=(~?)\s*"((?:[^"\\]|\\.)*)"')
GRAFANA_VARIABLE = re.compile(r"\$\{[^}]*\}|\$\w+|\[\[\w+\]\]")
# A regex matching any of these selects "everything", so it says nothing about use.
NONSENSE = ("zz_unused_zz", "zz_unused_zz_total", "zz_unused_zz_bucket")
ROOT = pathlib.Path(__file__).resolve().parent.parent
# The runbook lists kept names, so it would mark them as named in the repository.
NOT_A_MENTION = {"prometheus-metrics-report.py", "runbook-prometheus-cardinality.md"}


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


def parse_query_log(lines):
    """Return (exact names asked for, regexes asked for), each a Counter."""
    names, patterns = collections.Counter(), collections.Counter()
    for line in lines:
        for kind, value in LOGGED_NAME.findall(line):
            if not kind:
                names[value] += 1
            elif kind == "RE":
                patterns[value.replace("\\\\", "\\")] += 1
    return names, patterns


def query_log(days):
    """Return (log lines, number of calendar days with any line)."""
    end = time.time_ns()
    start = end - days * 86_400 * 10**9 + 3600 * 10**9  # Loki refuses a range over its retention
    lines, dates = [], set()
    while True:
        params = urllib.parse.urlencode({"query": QUERY_LOG, "start": start, "end": end, "limit": 5000})
        streams = kubectl("get", "--raw", f"{LOKI}/loki/api/v1/query_range?{params}")["data"]["result"]
        values = [value for stream in streams for value in stream["values"]]
        for stamp, line in values:
            lines.append(line)
            dates.add(int(stamp) // (86_400 * 10**9))
        if len(values) < 5000:
            return lines, len(dates)
        end = min(int(stamp) for stamp, _ in values)


def offered(name, metadata):
    """Whether a target exposes this series name. Metadata keeps what drop rules discard."""
    if name in metadata:
        return True
    for suffix, types in (
        ("_bucket", {"histogram"}),
        ("_sum", {"histogram", "summary"}),
        ("_count", {"histogram", "summary"}),
        ("_total", {"counter"}),
    ):
        family = name.removesuffix(suffix)
        if family != name and any(entry["type"] in types for entry in metadata.get(family, [])):
            return True
    return False


def report_missing(asked, patterns, series, mentions, metadata):
    missing = sorted(
        (name for name in asked if name not in series and ":" not in name and not name.startswith("ALERTS")),
        key=lambda name: (-asked[name], name),
    )
    dropped = [name for name in missing if offered(name, metadata)]
    for title, names in (
        ("Asked for, offered by a target, no series now (a drop rule?)", dropped),
        ("Asked for, offered by no target (typo, old name, or a collector that is off)",
         [name for name in missing if name not in dropped]),
    ):
        print(f"\n{title}: {len(names)}")
        for name in names:
            named = f"named in: {' '.join(mentions[name][:3])}" if name in mentions else ""
            print(f"{asked[name]}\t{name}\t{named}")
    unmatched = sorted(p for p in patterns if not names_read([f'{{__name__=~"{p}"}}'], series)[0]
                       and not any(re.fullmatch(p, nonsense) for nonsense in NONSENSE))
    print(f"\nRegexes asked for that match no series now: {len(unmatched)}")
    for pattern in unmatched:
        print(f"{patterns[pattern]}\t{pattern}")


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
    line = r'request="matchers:<name:\"__name__\" value:\"a_total\" > matchers:<type:RE name:\"__name__\" value:\"c_.*\" >"'
    assert parse_query_log([line]) == ({"a_total": 1}, {"c_.*": 1}), parse_query_log([line])
    metadata = {"h": [{"type": "histogram"}], "n": [{"type": "counter"}], "g": [{"type": "gauge"}]}
    assert all(offered(name, metadata) for name in ("h_bucket", "h_count", "n_total", "g"))
    assert not offered("g_count", metadata) and not offered("z", metadata)
    print("ok")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min-series", type=int, default=500, help="list unread names at least this large (default 500)")
    parser.add_argument("--days", type=int, default=14, help="how far back to read the query log (default 14)")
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

    lines, days_logged = query_log(args.days)
    asked, patterns = parse_query_log(lines)
    queried = collections.Counter(asked)
    for pattern, count in patterns.items():
        for name in names_read([f'{{__name__=~"{pattern}"}}'], series)[0]:
            queried[name] += count

    unread = sorted((name for name in series if name not in read), key=lambda name: (-series[name], name))
    large = [name for name in unread if series[name] >= args.min_series]
    tail = [name for name in unread if series[name] < args.min_series]
    mentions = repository_mentions(set(large) | {name for name in asked if name not in series})
    metadata = prometheus("/api/v1/metadata")

    total = sum(series.values())
    unread_total = sum(series[name] for name in unread)
    print(f"Head series: {head}")
    print(f"Active series: {total} in {len(series)} names")
    print(f"Read by {len(rules)} rules and {dashboard_count} dashboards: {len(read)} names, {total - unread_total} series")
    print(f"Unread: {len(unread)} names, {unread_total} series ({100 * unread_total / total:.0f}%)")
    for pattern in sorted(broad):
        print(f"Ignored as too broad: __name__=~{pattern!r}")
    print(f"Query log: {len(lines)} lines on {days_logged} of the last {args.days} days (fewer days, more missed readers)")

    print(f"\nUnread with >= {args.min_series} series: {len(large)} names, {sum(series[n] for n in large)} series")
    print("series\tmetric\tjobs\tnotes")
    for name in large:
        notes = []
        if queried[name]:
            notes.append(f"queried {queried[name]} times")
        if name.endswith("_bucket"):
            stem = name.removesuffix("_bucket")
            kept = [suffix for suffix in ("_sum", "_count") if stem + suffix in read]
            if kept:
                notes.append("read: " + " ".join(kept))
        if name in mentions:
            notes.append("named in: " + " ".join(mentions[name][:3]))
        print(f"{series[name]}\t{name}\t{','.join(sorted(jobs[name]))}\t{'; '.join(notes)}")
    print(f"\nUnread under {args.min_series} series: {len(tail)} names, {sum(series[n] for n in tail)} series (leave them)")
    report_missing(asked, patterns, series, mentions, metadata)


if __name__ == "__main__":
    main()
