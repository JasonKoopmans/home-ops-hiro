import datetime
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "app"))
import propose  # noqa: E402
import rules  # noqa: E402
from test_github import server  # noqa: E402

NOW = datetime.datetime(2026, 12, 2, 5, 0, tzinfo=datetime.timezone.utc)
MIB = rules.MIB


def manifest(*names, cpu="100m", memory="128Mi", limit="512Mi"):
    return "".join(
        f"# rightsize: {name}\nresources:\n  requests:\n    cpu: {cpu}\n    memory: {memory}\n"
        f"  limits:\n    memory: {limit}\n"
        for name in names
    )


def row(name, tier="standard", memory=None, cpu=None, new_limit=None, limit=512 * MIB):
    def resource(current, new, windows):
        reason = "" if new is None else "raise" if new > current else "cut"
        return {"current": current, "new": new, "reason": reason, "fits": new is None, "windows": windows}

    return {
        "name": name, "tier": tier, "replicas": 1, "limit": limit, "peak": 300 * MIB, "hours": 2000.0,
        "new_limit": new_limit, "tight": False,
        "memory": resource(128 * MIB, memory, {"360": 160 * MIB, "2160": 150 * MIB}),
        "cpu": resource(0.1, cpu, {"360": 0.02, "2160": 0.03}),
    }  # fmt: skip


def scans(rows, kind="Deployment"):
    out = {}
    for r in rows:
        namespace, workload, container = r["name"].split("/")
        o = {"namespace": namespace, "name": workload, "container": container, "kind": kind}
        out.setdefault(r["tier"], []).append({"object": o})
    return out


def pod(namespace, name, ready=True, phase="Running", instance=None):
    return {
        "metadata": {"namespace": namespace, "name": name, "labels": {"app.kubernetes.io/instance": instance or "x"}},
        "status": {"phase": phase, "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]},
    }


def pods_for(rows):
    names = {tuple(r["name"].split("/")[:2]) for r in rows}
    return [pod(namespace, f"{workload}-5d658f5c9b-75nnv") for namespace, workload in names]


def release(namespace, name, ready=True, **spec):
    return {
        "metadata": {"namespace": namespace, "name": name},
        "spec": spec,
        "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]},
    }


class FakeGitHub:
    def __init__(self, files, refused=(), existing=(), fail_on=None):
        self.texts, self.refused, self.existing, self.fail_on = files, refused, existing, fail_on
        self.commits, self.pulls, self.asked, self.reads = {}, {}, None, 0

    def head(self):
        self.reads += 1
        return "abc"

    def files(self, ref):
        return self.texts

    def choose(self, branches, now):
        self.asked = branches
        return {b: "closed" if b in self.refused else None for b in branches}

    def commit(self, branch, base, files, message):
        if branch == self.fail_on:
            raise RuntimeError("refused")
        self.commits[branch] = (base, files, message)

    def pull_request(self, branch, title, body):
        self.pulls[branch] = (title, body)
        return f"https://example.invalid/{branch}", branch not in self.existing


def run(rows, client, pods=None, releases=(), kind="Deployment"):
    sent = []
    skipped = propose.propose(
        rows, scans(rows, kind), pods_for(rows) if pods is None else pods, list(releases), client, sent.append, NOW
    )
    return skipped, sent


class Proposals(unittest.TestCase):
    def test_one_pull_request_per_workload_with_only_the_numbers_changed(self):
        rows = [row("ns/web/app", memory=176 * MIB), row("ns/web/sidecar", cpu=0.01)]
        client = FakeGitHub({"kubernetes/a.yaml": manifest("ns/web/app", "ns/web/sidecar")})
        skipped, sent = run(rows, client)
        self.assertEqual(skipped, {})
        base, files, message = client.commits["rightsize/ns-web"]
        expected = manifest("ns/web/app", memory="176Mi") + manifest("ns/web/sidecar", cpu="10m")
        self.assertEqual((base, files), ("abc", {"kubernetes/a.yaml": expected}))
        title, body = client.pulls["rightsize/ns-web"]
        self.assertEqual(title, message)
        self.assertEqual(title, "fix(web): raise app memory request to 176Mi, cut sidecar CPU request to 10m")
        for text in (
            "128Mi to 176Mi", "100m to 10m", "P90", "15 days 160Mi", "90 days 150Mi", "300Mi", "2000 hours",
            "standard", "Deployment `ns/web`", "Merging restarts", "silence it for 90 days", "remove the marker",
        ):  # fmt: skip
            self.assertIn(text, body)
        self.assertEqual(len(sent), 1)
        self.assertIn("https://example.invalid/rightsize/ns-web", sent[0])

    def test_title_of_a_single_change(self):
        client = FakeGitHub({"a.yaml": manifest("ns/web/app")})
        run([row("ns/web/app", memory=176 * MIB)], client)
        self.assertEqual(client.pulls["rightsize/ns-web"][0], "fix(web): raise memory request to 176Mi")

    def test_limit_raise(self):
        client = FakeGitHub({"a.yaml": manifest("kube-system/spegel/registry", limit="128Mi")})
        run([row("kube-system/spegel/registry", limit=128 * MIB, new_limit=192 * MIB)], client)
        self.assertEqual(
            client.commits["rightsize/kube-system-spegel"][1]["a.yaml"],
            manifest("kube-system/spegel/registry", limit="192Mi"),
        )
        self.assertEqual(client.pulls["rightsize/kube-system-spegel"][0], "fix(spegel): raise memory limit to 192Mi")

    def test_raises_first_then_by_tier(self):
        rows = [
            row("ns/cut-critical/app", "critical", memory=64 * MIB),
            row("ns/raise-low/app", "low", memory=256 * MIB),
            row("ns/cut-apps/app", "apps", cpu=0.01),
            row("ns/raise-critical/app", "critical", memory=256 * MIB),
        ]
        client = FakeGitHub({"a.yaml": manifest(*(r["name"] for r in rows))})
        run(rows, client)
        order = ["raise-critical", "raise-low", "cut-critical", "cut-apps"]
        self.assertEqual(client.asked, [f"rightsize/ns-{name}" for name in order])

    def test_nothing_to_change_reads_and_sends_nothing(self):
        client = FakeGitHub({})
        self.assertEqual(run([row("ns/web/app")], client), ({}, []))
        self.assertEqual(client.reads, 0)

    def test_updating_an_open_pull_request_sends_no_message(self):
        client = FakeGitHub({"a.yaml": manifest("ns/web/app")}, existing=("rightsize/ns-web",))
        _, sent = run([row("ns/web/app", memory=176 * MIB)], client)
        self.assertIn("rightsize/ns-web", client.commits)
        self.assertEqual(sent, [])

    def test_a_refused_branch_is_not_written(self):
        client = FakeGitHub({"a.yaml": manifest("ns/web/app")}, refused=("rightsize/ns-web",))
        skipped, sent = run([row("ns/web/app", memory=176 * MIB)], client)
        self.assertEqual((skipped, sent, client.commits), ({"ns/web": "closed"}, [], {}))

    def test_pull_requests_already_opened_are_announced_when_a_later_one_fails(self):
        rows = [row("ns/a/app", memory=176 * MIB), row("ns/b/app", memory=176 * MIB)]
        client = FakeGitHub({"a.yaml": manifest("ns/a/app", "ns/b/app")}, fail_on="rightsize/ns-b")
        sent = []
        with self.assertRaises(RuntimeError):
            propose.propose(rows, scans(rows), pods_for(rows), [], client, sent.append, NOW)
        self.assertIn("rightsize/ns-a", sent[0])


class Skips(unittest.TestCase):
    def skip(self, files, rows=None, **kwargs):
        client = FakeGitHub(files)
        skipped, sent = run(rows or [row("ns/web/app", memory=176 * MIB)], client, **kwargs)
        self.assertEqual((sent, client.commits), ([], {}))
        return skipped

    def test_no_marker(self):
        self.assertEqual(self.skip({}), {"ns/web/app": "no marker"})

    def test_refused_marker(self):
        files = {"a.yaml": manifest("ns/web/app"), "b.yaml": manifest("ns/web/app")}
        self.assertEqual(self.skip(files), {"ns/web/app": "duplicate marker"})

    def test_git_differs_from_live(self):
        skipped = self.skip({"a.yaml": manifest("ns/web/app", memory="96Mi")})
        self.assertEqual(skipped, {"ns/web/app": "requests.memory in Git is not the live value"})

    def test_git_limit_differs_from_live(self):
        rows = [row("kube-system/spegel/registry", limit=128 * MIB, new_limit=192 * MIB)]
        skipped = self.skip({"a.yaml": manifest("kube-system/spegel/registry", limit="256Mi")}, rows)
        self.assertEqual(skipped, {"kube-system/spegel/registry": "limits.memory in Git is not the live value"})

    def test_number_missing_in_git(self):
        skipped = self.skip({"a.yaml": "# rightsize: ns/web/app\nresources:\n  requests:\n    cpu: 100m\n"})
        self.assertEqual(skipped, {"ns/web/app": "requests.memory is not in Git"})

    def test_pod_not_ready(self):
        pods = [pod("ns", "web-5d658f5c9b-75nnv"), pod("ns", "web-5d658f5c9b-abcde", ready=False)]
        skipped = self.skip({"a.yaml": manifest("ns/web/app")}, pods=pods)
        self.assertEqual(skipped, {"ns/web": "a pod is not Ready"})

    def test_no_pod_found(self):
        skipped = self.skip({"a.yaml": manifest("ns/web/app")}, pods=[])
        self.assertEqual(skipped, {"ns/web": "no pod found"})

    def test_finished_pods_and_other_workloads_do_not_count(self):
        pods = [
            pod("ns", "web-5d658f5c9b-75nnv"),
            pod("ns", "web-5d658f5c9b-done1", ready=False, phase="Succeeded"),
            pod("ns", "web-worker-5d658f5c9b-75nnv", ready=False),
            pod("other", "web-5d658f5c9b-75nnv", ready=False),
        ]
        client = FakeGitHub({"a.yaml": manifest("ns/web/app")})
        self.assertEqual(run([row("ns/web/app", memory=176 * MIB)], client, pods=pods)[0], {})

    def test_helm_release_not_ready(self):
        cases = [
            (release("ns", "web", ready=False), None),
            (release("ns", "stack", ready=False), "stack"),
            (release("ns", "stack-hr", ready=False, releaseName="stack"), "stack"),
            (release("flux-system", "stack", ready=False, targetNamespace="ns", releaseName="stack"), "stack"),
        ]
        for helm_release, instance in cases:
            with self.subTest(helm_release["metadata"]["name"]):
                pods = [pod("ns", "web-5d658f5c9b-75nnv", instance=instance)]
                skipped = self.skip({"a.yaml": manifest("ns/web/app")}, pods=pods, releases=[helm_release])
                self.assertEqual(skipped, {"ns/web": "its HelmRelease is not Ready"})

    def test_an_unrelated_helm_release_does_not_count(self):
        client = FakeGitHub({"a.yaml": manifest("ns/web/app")})
        releases = [release("ns", "other", ready=False), release("elsewhere", "web", ready=False)]
        self.assertEqual(run([row("ns/web/app", memory=176 * MIB)], client, releases=releases)[0], {})


class Telegram(unittest.TestCase):
    def test_sends_the_message(self):
        with server(lambda *request: (200, {"ok": True})) as (api, requests):
            propose.send_telegram("hello", "123:secret", 42, api=api)
        method, path, _, body, _ = requests[0]
        self.assertEqual((method, path), ("POST", "/bot123:secret/sendMessage"))
        self.assertEqual(body, {"chat_id": 42, "text": "hello"})

    def test_an_error_does_not_show_the_token(self):
        with server(lambda *request: (401, json.dumps({"ok": False}).encode())) as (api, _):
            with self.assertRaises(propose.TelegramError) as caught:
                propose.send_telegram("hello", "123:secret", 42, api=api)
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
