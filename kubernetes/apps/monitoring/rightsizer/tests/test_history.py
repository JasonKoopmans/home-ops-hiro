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
    return {"apps": [{"object": {"kind": k, "namespace": ns, "name": n, "container": c}} for k, ns, n, c in objects]}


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
            f" - max by (pod) (container_memory_total_active_file_bytes{selector}))[90d:10m]"
        )
        peak, hours = history.queries("Deployment", "monitoring", "thanos-compactor", "app")
        self.assertEqual(peak, f"max_over_time({inner})")
        self.assertEqual(hours, f"count_over_time({inner})")

    def test_suffix_for_each_kind(self):
        suffixes = {
            "Deployment": "[a-z0-9]{6,10}-[a-z0-9]{5}",
            "DaemonSet": "[a-z0-9]{5}",
            "Job": "[a-z0-9]{5}",
            "StatefulSet": "[0-9]+",
            "CronJob": "[0-9]+-[a-z0-9]{5}",
        }
        for kind, suffix in suffixes.items():
            for query in history.queries(kind, "ns", "web", "app"):
                self.assertIn(f'pod=~"web-{suffix}"', query, kind)

    def test_dot_in_a_name_is_literal(self):
        peak, _ = history.queries("StatefulSet", "ns", "web.v2", "app")
        self.assertIn(r'pod=~"web\\.v2-[0-9]+"', peak)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(history.HistoryError):
            history.queries("Rollout", "ns", "web", "app")


class Fetch(unittest.TestCase):
    def test_parses_peak_and_hours(self):
        def respond(query):
            if 'container="idle"' in query:
                return vector()
            return vector("97017856" if query.startswith("max_over_time") else "12945")

        with server(respond) as (url, requests):
            found = history.fetch(scans(("Deployment", "a", "web", "app"), ("CronJob", "b", "job", "idle")), url)
        self.assertEqual(
            found,
            {"a/web/app": {"peak": 97017856.0, "hours": 2157.5}, "b/job/idle": {"peak": None, "hours": 0.0}},
        )
        self.assertEqual(len(requests), 4)
        for path, form in requests:
            self.assertEqual(path, "/api/v1/query")
            self.assertEqual(form["partial_response"], ["false"])

    def test_covers_every_tier_and_asks_once_per_container(self):
        one = scans(("Deployment", "a", "web", "app"))["apps"]
        two = scans(("DaemonSet", "a", "agent", "app"))["apps"]
        with server(lambda query: vector("6")) as (url, requests):
            found = history.fetch({"apps": one + one, "low": two}, url)
        self.assertEqual(sorted(found), ["a/agent/app", "a/web/app"])
        self.assertEqual(len(requests), 4)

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
            history.fetch(scans(*[("Deployment", "a", f"w{i}", "app") for i in range(4)]), url)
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
                    history.fetch(scans(("Deployment", "a", "web", "app")), url)

    def test_unreachable_server_raises(self):
        with server(lambda query: vector()) as (url, _):
            pass
        with self.assertRaises(history.HistoryError):
            history.fetch(scans(("Deployment", "a", "web", "app")), url)


if __name__ == "__main__":
    unittest.main()
