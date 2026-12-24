import contextlib
import datetime
import io
import json
import pathlib
import sys
import unittest
import urllib.error

import rsa

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "app"))
import measure  # noqa: E402
import rightsizer  # noqa: E402
import rules  # noqa: E402
from test_github import server, tarball  # noqa: E402

FIRST_WEEK = datetime.datetime(2026, 12, 2, 5, 0, tzinfo=datetime.timezone.utc)
LATER = FIRST_WEEK.replace(day=9)
MIB = rules.MIB
REPO = f"/repos/{rightsizer.REPO}"
MANIFEST = b"# rightsize: default/echo/app\nresources:\n  requests:\n    cpu: 100m\n    memory: 128Mi\n"
POD = {
    "metadata": {"namespace": "default", "name": "echo-5d658f5c9b-75nnv", "ownerReferences": [{"kind": "ReplicaSet"}]},
    "spec": {"containers": [{"name": "app"}]},
    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
}


def krr(command):
    def info(value):
        return json.dumps({"360": value, "720": value, "2160": value})

    scan = {
        "object": {
            "namespace": "default", "name": "echo", "container": "app", "kind": "Deployment",
            "pods": [{"name": POD["metadata"]["name"]}],
            "allocations": {"requests": {"cpu": 0.1, "memory": 128 * MIB}, "limits": {"memory": 1024 * MIB}},
        },
        "recommended": {"info": {"cpu": info(0.1), "memory": info(300 * MIB)}},
    }  # fmt: skip
    return 0, json.dumps({"scans": [scan]})


def cluster(path):
    return [POD] if path == rightsizer.PODS else []


def history(scans_by_tier, classes, thanos):
    return {"default/echo/app": {"peak": 320 * MIB, "hours": 2000.0}}


def respond(method, path, query, body):
    if path == f"{REPO}/git/ref/heads/main":
        return 200, {"object": {"sha": "abc"}}
    if path == f"{REPO}/tarball/abc":
        return 200, tarball({"kubernetes/echo.yaml": MANIFEST})
    if path == f"{REPO}/pulls":
        return (200, []) if method == "GET" else (201, {"html_url": "https://example.invalid/pull/1"})
    if path == f"{REPO}/git/commits/abc":
        return 200, {"tree": {"sha": "t"}}
    if path.startswith(f"{REPO}/git/ref/heads/rightsize/"):
        return 404, {}
    if path.startswith("/app/installations/"):
        return 201, {"token": "ghs_x"}
    if path.startswith(f"{REPO}/git/"):
        return 201, {"sha": "new"}
    return 200, {}


class Run(unittest.TestCase):
    def run_once(self, env, now=FIRST_WEEK, respond=respond, **kwargs):
        env = {"TELEGRAM_BOT_TOKEN": "bot", "TELEGRAM_CHAT_ID": "5", **env}
        out = io.StringIO()
        with server(respond) as (url, requests), contextlib.redirect_stdout(out):
            rightsizer.run(
                env, now, cluster, runner=krr, fetch=history, prometheus=url, github_api=url, telegram_api=url,
                **kwargs,
            )  # fmt: skip
        github = [(r[0], r[1], r[4]) for r in requests if r[1].startswith(("/repos/", "/app/"))]
        messages = [r[3]["text"] for r in requests if r[1] == "/botbot/sendMessage"]
        metrics = [r[3] for r in requests if r[1] == "/api/v1/otlp/v1/metrics"]
        return out.getvalue(), github, messages, metrics

    def app_secret(self):
        _, private = rsa.newkeys(1024)
        return {
            "GITHUB_APP_ID": "1",
            "GITHUB_APP_INSTALLATION_ID": "2",
            "GITHUB_APP_PRIVATE_KEY": private.save_pkcs1().decode(),
        }

    def test_anything_but_propose_only_reads_github(self):
        secret = self.app_secret()
        for mode in (None, "", "report", "Propose", "propose ", "yes"):
            env = secret if mode is None else {**secret, "RIGHTSIZER_MODE": mode}
            with self.subTest(mode=mode):
                _, github, messages, _ = self.run_once(env)
                self.assertTrue(github)
                self.assertEqual({method for method, _, _ in github}, {"GET"})
                self.assertEqual([h["Authorization"] for _, _, h in github], [None] * len(github))
                self.assertEqual(len(messages), 1)
                self.assertIn("report only", messages[0])

    def test_report_mode_needs_no_app_secret(self):
        out, _, messages, metrics = self.run_once({})
        self.assertIn("Would raise memory: echo 128 to 304Mi", messages[0])
        self.assertEqual(len(metrics), 1)
        lines = out.strip().split("\n")
        self.assertEqual(json.loads(lines[0])["name"], "default/echo/app")
        self.assertIn("Would open: fix(echo): raise memory request", out)
        self.assertTrue(lines[-2].startswith("CHANGE"), out)

    def test_the_log_says_why_a_change_would_be_skipped(self):
        def unmarked(method, path, query, body):
            if path == f"{REPO}/tarball/abc":
                return 200, tarball({"kubernetes/echo.yaml": b"a: 1\n"})
            return respond(method, path, query, body)

        out, _, _, _ = self.run_once({}, respond=unmarked)
        self.assertIn("Skipped default/echo/app: no marker", out)

    def test_propose_opens_a_pull_request_in_the_first_week(self):
        _, github, messages, _ = self.run_once({"RIGHTSIZER_MODE": "propose", **self.app_secret()})
        self.assertIn(("POST", f"{REPO}/pulls"), [(method, path) for method, path, _ in github])
        self.assertEqual(len(messages), 1)
        self.assertIn("opened pull requests", messages[0])

    def test_propose_writes_nothing_after_the_first_week(self):
        _, github, messages, _ = self.run_once({"RIGHTSIZER_MODE": "propose"}, now=LATER)
        self.assertEqual({method for method, _, _ in github}, {"GET"})
        self.assertEqual(messages, [])

    def test_the_memory_steps_come_from_the_environment(self):
        _, _, messages, _ = self.run_once({"RIGHTSIZER_MEMORY_RAISE_MIB": "512"})
        self.assertIn("Nothing to propose.", messages[0])

    def test_prometheus_down_fails_the_run_after_the_report(self):
        def down(method, path, query, body):
            return (503, {}) if path.startswith("/api/v1/otlp") else respond(method, path, query, body)

        with server(down) as (url, requests), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(urllib.error.HTTPError):
                rightsizer.run(
                    {"TELEGRAM_BOT_TOKEN": "bot", "TELEGRAM_CHAT_ID": "5"}, FIRST_WEEK, cluster, runner=krr,
                    fetch=history, prometheus=url, github_api=url, telegram_api=url,
                )  # fmt: skip
        self.assertEqual(len([r for r in requests if r[1] == "/botbot/sendMessage"]), 1)

    def test_a_failed_pass_fails_the_run_and_says_nothing(self):
        with server(respond) as (url, requests):
            with self.assertRaises(measure.MeasureError):
                rightsizer.run(
                    {}, FIRST_WEEK, cluster, runner=lambda command: (1, ""), fetch=history,
                    prometheus=url, github_api=url, telegram_api=url,
                )  # fmt: skip
        self.assertEqual(requests, [])


class Cluster(unittest.TestCase):
    def test_lists_with_the_service_account_token(self):
        with server(lambda *a: (200, {"items": [1]})) as (url, requests):
            self.assertEqual(rightsizer.Cluster(url, "sa")(rightsizer.RELEASES), [1])
        self.assertEqual(requests[0][:2], ("GET", "/apis/helm.toolkit.fluxcd.io/v2/helmreleases"))
        self.assertEqual(requests[0][4]["Authorization"], "Bearer sa")


if __name__ == "__main__":
    unittest.main()
