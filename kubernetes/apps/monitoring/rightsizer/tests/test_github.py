import base64
import contextlib
import datetime
import http.server
import io
import json
import pathlib
import re
import sys
import tarfile
import threading
import unittest
import urllib.parse

import rsa

APP = pathlib.Path(__file__).parents[1] / "app"
sys.path.insert(0, str(APP))
import github  # noqa: E402

NOW = datetime.datetime(2026, 12, 24, 5, 0, tzinfo=datetime.timezone.utc)
REPO = "/repos/me/ops"
MERGE_CALL = re.compile(r"""/merges?\b|mergePullRequest|enablePullRequestAutoMerge|merge_method|\bpr\W+merge\b""")


def ago(days):
    return (NOW - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def pull(branch, number=1, closed=None, merged=None, repo="me/ops"):
    return {
        "number": number,
        "html_url": f"https://example.invalid/pull/{number}",
        "state": "open" if closed is None and merged is None else "closed",
        "closed_at": ago(closed if closed is not None else merged) if (closed, merged) != (None, None) else None,
        "merged_at": None if merged is None else ago(merged),
        "head": {"ref": branch, "repo": {"full_name": repo}},
    }


@contextlib.contextmanager
def server(respond):
    """A fake GitHub. respond(method, path, query, body) returns (status, body[, headers])."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def handle_any(self):
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            requests.append((self.command, url.path, query, body, self.headers))
            status, answer, *headers = respond(self.command, url.path, query, body)
            self.send_response(status)
            for key, value in (headers[0] if headers else {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

        do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", requests
    finally:
        httpd.shutdown()
        httpd.server_close()


def tarball(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"me-ops-abc123/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def decode(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


class AppToken(unittest.TestCase):
    def test_signs_a_short_lived_jwt_and_returns_the_token(self):
        public, private = rsa.newkeys(1024)
        with server(lambda *a: (201, {"token": "ghs_x"})) as (url, requests):
            token = github.app_token("42", "7", private.save_pkcs1().decode(), NOW, url)
        self.assertEqual(token, "ghs_x")
        method, path, _, _, headers = requests[0]
        self.assertEqual((method, path), ("POST", "/app/installations/7/access_tokens"))
        header, claims, signature = headers["Authorization"].removeprefix("Bearer ").split(".")
        self.assertEqual(json.loads(decode(header)), {"alg": "RS256", "typ": "JWT"})
        now = int(NOW.timestamp())
        self.assertEqual(json.loads(decode(claims)), {"iat": now - 60, "exp": now + 540, "iss": "42"})
        self.assertEqual(rsa.verify(f"{header}.{claims}".encode(), decode(signature), public), "SHA-256")

    def test_refusal_raises(self):
        _, private = rsa.newkeys(1024)
        with server(lambda *a: (401, {"message": "Bad credentials"})) as (url, _):
            with self.assertRaisesRegex(github.GitHubError, "401"):
                github.app_token("42", "7", private.save_pkcs1().decode(), NOW, url)

    def test_a_bad_key_raises(self):
        with self.assertRaises(github.GitHubError):
            github.app_token("42", "7", "placeholder", NOW, "http://127.0.0.1:1")


class Reading(unittest.TestCase):
    def test_head_is_the_commit_of_main(self):
        with server(lambda *a: (200, {"object": {"sha": "abc"}})) as (url, requests):
            self.assertEqual(github.GitHub("me/ops", api=url).head(), "abc")
        self.assertEqual(requests[0][1], f"{REPO}/git/ref/heads/main")
        self.assertIsNone(requests[0][4]["Authorization"])

    def test_tarball_gives_the_yaml_byte_for_byte(self):
        data = tarball({"kubernetes/a/hr.yaml": "a: é\r\n".encode(), "kubernetes/b.png": b"\xff", "x.yaml": b"x: 1\n"})
        with server(lambda *a: (200, data)) as (url, requests):
            files = github.GitHub("me/ops", api=url).files("abc")
        self.assertEqual(files, {"kubernetes/a/hr.yaml": "a: é\r\n"})
        self.assertEqual(requests[0][1], f"{REPO}/tarball/abc")

    def test_the_token_does_not_follow_a_redirect(self):
        data = tarball({"kubernetes/a.yaml": b"a: 1\n"})
        with server(lambda *a: (200, data)) as (other, redirected):
            with server(lambda *a: (302, b"", {"Location": f"{other}/download"})) as (url, requests):
                github.GitHub("me/ops", "secret", url).files("abc")
        self.assertEqual(requests[0][4]["Authorization"], "Bearer secret")
        self.assertIsNone(redirected[0][4]["Authorization"])

    def test_failures_raise(self):
        for name, answer in {"http": (403, {"message": "rate limit"}), "not json": (200, b"<html>")}.items():
            with self.subTest(name), server(lambda *a: answer) as (url, _):
                with self.assertRaises(github.GitHubError):
                    github.GitHub("me/ops", api=url).head()

    def test_a_broken_tarball_raises(self):
        with server(lambda *a: (200, b"not a tarball")) as (url, _):
            with self.assertRaises(github.GitHubError):
                github.GitHub("me/ops", api=url).files("abc")


class Choose(unittest.TestCase):
    def choose(self, pulls, branches):
        def respond(method, path, query, body):
            found = pulls
            if "head" in query:
                found = [p for p in found if query["head"] == f"me:{p['head']['ref']}"]
            if query["state"] == "open":
                found = [p for p in found if p["state"] == "open"]
            page = int(query.get("page", 1))
            return 200, found[(page - 1) * 100 : page * 100]

        with server(respond) as (url, requests):
            chosen = github.GitHub("me/ops", "t", url).choose(branches, NOW)
        self.assertEqual({r[0] for r in requests}, {"GET"})
        return chosen

    def test_closed_without_merging_silences_for_90_days(self):
        pulls = [pull("rightsize/a-new", closed=89), pull("rightsize/a-old", closed=91)]
        chosen = self.choose(pulls, ["rightsize/a-new", "rightsize/a-old"])
        self.assertIn("closed without merging", chosen["rightsize/a-new"])
        self.assertIsNone(chosen["rightsize/a-old"])

    def test_merged_silences_for_30_days(self):
        pulls = [pull("rightsize/a-new", merged=29), pull("rightsize/a-old", merged=31)]
        chosen = self.choose(pulls, ["rightsize/a-new", "rightsize/a-old"])
        self.assertIn("merged", chosen["rightsize/a-new"])
        self.assertIsNone(chosen["rightsize/a-old"])

    def test_three_open_at_most_in_the_order_given(self):
        pulls = [pull("rightsize/x", 1)]
        chosen = self.choose(pulls, ["rightsize/a", "rightsize/b", "rightsize/c"])
        self.assertEqual([chosen["rightsize/a"], chosen["rightsize/b"]], [None, None])
        self.assertIn("3 pull requests", chosen["rightsize/c"])

    def test_an_open_pr_is_updated_even_when_full(self):
        pulls = [pull(f"rightsize/{n}", i) for i, n in enumerate("xyz")]
        chosen = self.choose(pulls, ["rightsize/new", "rightsize/z"])
        self.assertIsNone(chosen["rightsize/z"])
        self.assertIsNotNone(chosen["rightsize/new"])

    def test_a_skipped_branch_uses_no_slot(self):
        pulls = [pull("rightsize/x", 1), pull("rightsize/y", 2), pull("rightsize/a", 3, closed=1)]
        chosen = self.choose(pulls, ["rightsize/a", "rightsize/b"])
        self.assertIsNone(chosen["rightsize/b"])

    def test_other_branches_and_forks_do_not_count(self):
        pulls = [pull(f"renovate/{i}", i) for i in range(100)]
        pulls += [pull(f"rightsize/{n}", 200, repo="stranger/ops") for n in "uvw"]
        pulls += [pull("rightsize/x", 300), pull("rightsize/y", 301)]
        chosen = self.choose(pulls, ["rightsize/a", "rightsize/b"])
        self.assertIsNone(chosen["rightsize/a"])
        self.assertIsNotNone(chosen["rightsize/b"])


class Writing(unittest.TestCase):
    def respond(self, exists=False, pulls=()):
        def respond(method, path, query, body):
            if method == "GET" and path == f"{REPO}/git/commits/base":
                return 200, {"tree": {"sha": "basetree"}}
            if method == "GET" and path.startswith(f"{REPO}/git/ref/"):
                return (200, {"object": {"sha": "old"}}) if exists else (404, {"message": "Not Found"})
            if method == "GET":
                return 200, list(pulls)
            if path == f"{REPO}/git/trees":
                return 201, {"sha": "tree"}
            if path == f"{REPO}/git/commits":
                return 201, {"sha": "commit"}
            if path == f"{REPO}/pulls":
                return 201, pull("rightsize/a-web", 9)
            return 200, {**pull("rightsize/a-web", 5)}

        return respond

    def writes(self, requests):
        return [(method, path, body) for method, path, _, body, _ in requests if method != "GET"]

    def test_commits_on_the_base_and_creates_the_branch(self):
        with server(self.respond()) as (url, requests):
            github.GitHub("me/ops", "t", url).commit("rightsize/a-web", "base", {"k/hr.yaml": "a: 1\n"}, "fix: x")
        entry = {"path": "k/hr.yaml", "mode": "100644", "type": "blob", "content": "a: 1\n"}
        self.assertEqual(
            self.writes(requests),
            [
                ("POST", f"{REPO}/git/trees", {"base_tree": "basetree", "tree": [entry]}),
                ("POST", f"{REPO}/git/commits", {"message": "fix: x", "tree": "tree", "parents": ["base"]}),
                ("POST", f"{REPO}/git/refs", {"ref": "refs/heads/rightsize/a-web", "sha": "commit"}),
            ],
        )

    def test_moves_an_existing_branch_in_one_step(self):
        with server(self.respond(exists=True)) as (url, requests):
            github.GitHub("me/ops", "t", url).commit("rightsize/a-web", "base", {"k/hr.yaml": "a: 1\n"}, "fix: x")
        self.assertEqual(
            self.writes(requests)[-1],
            ("PATCH", f"{REPO}/git/refs/heads/rightsize/a-web", {"sha": "commit", "force": True}),
        )

    def test_only_its_own_branches_are_written(self):
        with server(self.respond(exists=True)) as (url, requests):
            for branch in ("main", "renovate/x"):
                with self.assertRaises(github.GitHubError):
                    github.GitHub("me/ops", "t", url).commit(branch, "base", {}, "fix: x")
        self.assertEqual(requests, [])

    def test_opens_a_pr(self):
        with server(self.respond()) as (url, requests):
            link, new = github.GitHub("me/ops", "t", url).pull_request("rightsize/a-web", "title", "body")
        self.assertEqual((link, new), ("https://example.invalid/pull/9", True))
        sent = {"title": "title", "body": "body", "head": "rightsize/a-web", "base": "main"}
        self.assertEqual(self.writes(requests), [("POST", f"{REPO}/pulls", sent)])

    def test_updates_the_open_pr_in_place(self):
        with server(self.respond(pulls=[pull("rightsize/a-web", 5)])) as (url, requests):
            link, new = github.GitHub("me/ops", "t", url).pull_request("rightsize/a-web", "title", "body")
        self.assertEqual((link, new), ("https://example.invalid/pull/5", False))
        self.assertEqual(self.writes(requests), [("PATCH", f"{REPO}/pulls/5", {"title": "title", "body": "body"})])


class NoMergeCode(unittest.TestCase):
    def test_no_source_file_contains_a_merge_call(self):
        sources = sorted(APP.glob("*.py"))
        self.assertIn(APP / "github.py", sources)
        for source in sources:
            self.assertIsNone(MERGE_CALL.search(source.read_text()), source.name)

    def test_the_pattern_catches_merge_calls(self):
        for call in ('f"/pulls/{n}/merge"', '"/repos/o/r/merges"', "mergePullRequest(", '["gh", "pr", "merge"]'):
            self.assertIsNotNone(MERGE_CALL.search(call), call)


if __name__ == "__main__":
    unittest.main()
