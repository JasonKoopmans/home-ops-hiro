import contextlib
import http.server
import json
import pathlib
import sys
import threading
import unittest
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "app"))
import history  # noqa: E402


def scans(*objects):
    return {
        "apps": [
            {"object": {"kind": k, "namespace": ns, "name": n, "container": c, "pods": [{"name": n}]}}
            for k, ns, n, c in objects
        ]
    }


class Everything(dict):
    """Classes in which every pod is of one priority class."""

    def __init__(self, name="homelab-apps"):
        self.name = name

    def __contains__(self, key):
        return True

    def __getitem__(self, key):
        return self.name


def vector(*values):
    result = [{"metric": {}, "value": [1766500000, v]} for v in values]
    return 200, {"status": "success", "data": {"resultType": "vector", "result": result}}


@contextlib.contextmanager
def server(respond):
    """A fake Thanos. respond(query) returns (status, body)."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            requests.append((self.path, form))
            status, body = respond(form["query"][0])
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", requests
    finally:
        httpd.shutdown()
        httpd.server_close()


class QueryText(unittest.TestCase):
    def test_peak_and_hours_queries(self):
        selector = '{namespace="monitoring",pod=~"thanos-compactor-[a-z0-9]{6,10}-[a-z0-9]{5}",container="app"}'
        inner = (
            f"max(max by (pod) (container_memory_working_set_bytes{selector})"
            f" - max by (pod) (container_memory_total_active_file_bytes{selector}))"
        )
        peak, raw_peak, hours, _, _ = history.queries("Deployment", "monitoring", "thanos-compactor", "app", 99, 99)
        self.assertEqual(peak, f"max_over_time({inner}[90d:5m])")
        self.assertEqual(raw_peak, f"max_over_time({inner}[7d:30s])")
        self.assertEqual(hours, f"count_over_time({inner}[90d:10m])")

    def test_samples_per_hour_matches_the_step(self):
        self.assertEqual(history.STEP, f"{60 // history.SAMPLES_PER_HOUR}m")

    def test_percentile_queries(self):
        selector = '{namespace="a",pod=~"web-[0-9]+",container="app"}'
        _, _, _, memory, cpu = history.queries("StatefulSet", "a", "web", "app", 80, 90)
        usage = (
            f"(max by (pod) (container_memory_working_set_bytes{selector})"
            f" - max by (pod) (container_memory_total_active_file_bytes{selector}))[90d:10m]"
        )
        self.assertEqual(memory, f"max(quantile_over_time(0.9, {usage}) and count_over_time({usage}) >= 144)")
        usage = f"(max by (pod) (rate(container_cpu_usage_seconds_total{selector}[10m])))[90d:10m]"
        self.assertEqual(cpu, f"max(quantile_over_time(0.8, {usage}) and count_over_time({usage}) >= 144)")

    def test_suffix_for_each_kind(self):
        suffixes = {
            "Deployment": "[a-z0-9]{6,10}-[a-z0-9]{5}",
            "DaemonSet": "[a-z0-9]{5}",
            "Job": "[a-z0-9]{5}",
            "StatefulSet": "[0-9]+",
            "CronJob": "[0-9]+-[a-z0-9]{5}",
        }
        for kind, suffix in suffixes.items():
            for query in history.queries(kind, "ns", "web", "app", 90, 90):
                self.assertIn(f'pod=~"web-{suffix}"', query, kind)

    def test_dot_in_a_name_is_literal(self):
        peak, *_ = history.queries("StatefulSet", "ns", "web.v2", "app", 90, 90)
        self.assertIn(r'pod=~"web\\.v2-[0-9]+"', peak)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(history.HistoryError):
            history.queries("Rollout", "ns", "web", "app", 90, 90)


class Fetch(unittest.TestCase):
    def test_parses_peak_and_hours(self):
        def respond(query):
            if 'container="idle"' in query:
                return vector()
            if query.startswith("max(quantile_over_time"):
                return vector("0.25" if "cpu" in query else "50000000")
            if query.startswith("count_over_time"):
                return vector("12945" if "[90d:10m]" in query else "25890")
            return vector("97017856" if "[90d:5m]" in query else "90000000")

        with server(respond) as (url, requests):
            found = history.fetch(scans(("Deployment", "a", "web", "app"), ("CronJob", "b", "job", "idle")), Everything(), url)
        self.assertEqual(
            found,
            {
                "a/web/app": {"peak": 97017856.0, "hours": 2157.5, "long": {"memory": 50000000.0, "cpu": 0.25}},
                "b/job/idle": {"peak": None, "hours": 0.0, "long": {"memory": None, "cpu": None}},
            },
        )
        self.assertEqual(len(requests), 10)
        for path, form in requests:
            self.assertEqual(path, "/api/v1/query")
            self.assertEqual(form["partial_response"], ["false"])
            # Raw is asked for by name: Thanos answers from 5-minute data otherwise.
            raw = ["0s"] if "[7d:30s]" in form["query"][0] else None
            self.assertEqual(form.get("max_source_resolution"), raw)

    def test_peak_is_the_larger_of_the_two(self):
        def respond(query):
            if query.startswith("max_over_time"):
                answers = {"higher": ("5", "7"), "lower": ("7", "5"), "new": (None, "7"), "gone": ("7", None)}
                long, raw = next(v for k, v in answers.items() if f'container="{k}"' in query)
                value = long if "[90d:5m]" in query else raw
                return vector(value) if value else vector()
            return vector("6")

        containers = [("Deployment", "a", "web", c) for c in ("higher", "lower", "new", "gone")]
        with server(respond) as (url, _):
            found = history.fetch(scans(*containers), Everything(), url)
        self.assertEqual([row["peak"] for row in found.values()], [7.0] * 4)

    def test_covers_every_tier_and_asks_once_per_container(self):
        one = scans(("Deployment", "a", "web", "app"))["apps"]
        two = scans(("DaemonSet", "a", "agent", "app"))["apps"]
        with server(lambda query: vector("6")) as (url, requests):
            classes = {"a/web": "homelab-apps", "a/agent": "homelab-low"}
            found = history.fetch({"apps": one + one, "low": two}, classes, url)
        self.assertEqual(sorted(found), ["a/agent/app", "a/web/app"])
        self.assertEqual(len(requests), 10)
        percentiles = {f["query"][0].split("(")[2].split(",")[0] for _, f in requests if "quantile" in f["query"][0]}
        self.assertEqual(percentiles, {"0.95", "0.9", "0.8"})

    def test_a_container_in_several_scans_gets_its_own_tiers_percentile(self):
        web = scans(("Deployment", "a", "web", "app"))["apps"]
        with server(lambda query: vector("6")) as (url, requests):
            history.fetch({"critical": web, "apps": web, "low": web}, {"a/web": "homelab-critical"}, url)
        percentiles = [f["query"][0].split("(")[2].split(",")[0] for _, f in requests if "quantile" in f["query"][0]]
        self.assertEqual(percentiles, ["0.99", "0.99"])

    def test_two_queries_at_a_time(self):
        lock, active, most = threading.Lock(), [0], [0]
        pair = threading.Barrier(2, timeout=5)

        def respond(query):
            with lock:
                active[0] += 1
                most[0] = max(most[0], active[0])
            pair.wait()
            with lock:
                active[0] -= 1
            return vector("6")

        with server(respond) as (url, _):
            history.fetch(scans(*[("Deployment", "a", f"w{i}", "app") for i in range(4)]), Everything(), url)
        self.assertEqual(most[0], 2)

    def test_refusals_raise(self):
        answers = {
            "http error": (503, b"unavailable"),
            "error status": (200, {"status": "error", "error": "timeout"}),
            "not json": (200, b"<html>"),
            "no data key": (200, {"status": "success"}),
            "two series": vector("1", "2"),
        }
        for name, answer in answers.items():
            with self.subTest(name), server(lambda query: answer) as (url, _):
                with self.assertRaises(history.HistoryError):
                    history.fetch(scans(("Deployment", "a", "web", "app")), Everything(), url)

    def test_unreachable_server_raises(self):
        with server(lambda query: vector()) as (url, _):
            pass
        with self.assertRaises(history.HistoryError):
            history.fetch(scans(("Deployment", "a", "web", "app")), Everything(), url)


if __name__ == "__main__":
    unittest.main()
