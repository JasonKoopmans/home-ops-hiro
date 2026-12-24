"""The little of GitHub's API the job needs. It opens pull requests; only the owner lands them."""
import base64
import datetime
import http.client
import io
import json
import tarfile
import urllib.error
import urllib.parse
import urllib.request

import rsa

API = "https://api.github.com"
PREFIX = "rightsize/"
MAX_OPEN = 3
CLOSED_DAYS = 90
MERGED_DAYS = 30


class GitHubError(RuntimeError):
    pass


def _call(method, url, token=None, body=None, missing_ok=False):
    """The response bytes, or None for a 404 when missing_ok."""
    request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode())
    request.add_header("Accept", "application/vnd.github+json")
    if token:
        # Unredirected: the tarball download redirects to another host, which must not see the token.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        raise GitHubError(f"{method} {url}: {error.code} {error.read(500).decode(errors='replace')}") from error
    except (OSError, http.client.HTTPException) as error:
        raise GitHubError(f"{method} {url}: {error!r}") from error


def _json(data):
    try:
        return json.loads(data)
    except ValueError as error:
        raise GitHubError(f"GitHub did not answer with JSON: {data[:200]!r}") from error


def _base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_token(app_id, installation_id, private_key, now, api=API):
    """An installation token of the GitHub App, good for an hour."""
    seconds = int(now.timestamp())
    claims = {"iat": seconds - 60, "exp": seconds + 540, "iss": str(app_id)}
    message = ".".join(_base64url(json.dumps(p).encode()) for p in ({"alg": "RS256", "typ": "JWT"}, claims))
    try:
        key = rsa.PrivateKey.load_pkcs1(private_key.encode())
    except ValueError as error:
        raise GitHubError("the App's private key cannot be read") from error
    jwt = f"{message}.{_base64url(rsa.sign(message.encode(), key, 'SHA-256'))}"
    return _json(_call("POST", f"{api}/app/installations/{installation_id}/access_tokens", jwt))["token"]


def _age(timestamp, now):
    return now - datetime.datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S%z")


def _silenced(pulls, now):
    """Why this branch's history forbids a new pull request, or None."""
    for pull in pulls:
        if pull["merged_at"]:
            if _age(pull["merged_at"], now) < datetime.timedelta(days=MERGED_DAYS):
                return f"#{pull['number']} was merged in the last {MERGED_DAYS} days"
        elif _age(pull["closed_at"], now) < datetime.timedelta(days=CLOSED_DAYS):
            return f"#{pull['number']} was closed without merging in the last {CLOSED_DAYS} days"
    return None


class GitHub:
    """Without a token it can only read, which is enough for a public repository."""

    def __init__(self, repo, token=None, api=API):
        self.repo, self.token, self.url = repo, token, f"{api}/repos/{repo}"

    def _api(self, method, path, body=None, missing_ok=False):
        data = _call(method, self.url + path, self.token, body, missing_ok)
        return None if data is None else _json(data)

    def head(self, branch="main"):
        return self._api("GET", f"/git/ref/heads/{branch}")["object"]["sha"]

    def files(self, ref):
        """{path: text} of the YAML under kubernetes/ at ref. Nothing is written to disk."""
        data = _call("GET", f"{self.url}/tarball/{ref}", self.token)
        files = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                for member in archive:
                    path = member.name.partition("/")[2]
                    if member.isfile() and path.startswith("kubernetes/") and path.endswith((".yaml", ".yml")):
                        files[path] = archive.extractfile(member).read().decode()
        except (tarfile.TarError, OSError, EOFError, UnicodeDecodeError) as error:
            raise GitHubError(f"cannot read the tarball of {ref}: {error!r}") from error
        return files

    def _pulls(self, **query):
        found, page = [], 1
        while True:
            batch = self._api("GET", f"/pulls?{urllib.parse.urlencode({**query, 'per_page': 100, 'page': page})}")
            found += batch
            if len(batch) < 100:
                return found
            page += 1

    def _history(self, branch, state):
        return self._pulls(state=state, head=f"{self.repo.split('/')[0]}:{branch}")

    def choose(self, branches, now):
        """{branch: None to open or update its pull request, else why not}. branches are in order of priority."""
        # A fork may name its branch anything, so only this repository's count.
        open_ = {
            p["head"]["ref"]
            for p in self._pulls(state="open")
            if p["head"]["ref"].startswith(PREFIX) and (p["head"]["repo"] or {}).get("full_name") == self.repo
        }
        free = MAX_OPEN - len(open_)
        chosen = {}
        for branch in branches:
            if branch in open_:
                chosen[branch] = None
                continue
            reason = _silenced(self._history(branch, "all"), now)
            if not reason:
                if free > 0:
                    free -= 1
                else:
                    reason = f"waits its turn, at most {MAX_OPEN} pull requests are open at a time"
            chosen[branch] = reason
        return chosen

    def commit(self, branch, base, files, message):
        """Put branch at one commit of files on top of base, whether or not it exists."""
        if not branch.startswith(PREFIX):
            raise GitHubError(f"refusing to write to {branch}")
        tree = self._api(
            "POST",
            "/git/trees",
            {
                "base_tree": self._api("GET", f"/git/commits/{base}")["tree"]["sha"],
                "tree": [{"path": p, "mode": "100644", "type": "blob", "content": t} for p, t in files.items()],
            },
        )["sha"]
        sha = self._api("POST", "/git/commits", {"message": message, "tree": tree, "parents": [base]})["sha"]
        # One move: a branch reset to main first would leave its pull request empty, and GitHub would close it.
        if self._api("GET", f"/git/ref/heads/{branch}", missing_ok=True) is None:
            self._api("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        else:
            self._api("PATCH", f"/git/refs/heads/{branch}", {"sha": sha, "force": True})

    def pull_request(self, branch, title, body):
        """Open the branch's pull request, or update the open one. Return (link, whether it is new)."""
        found = self._history(branch, "open")
        if found:
            pull = self._api("PATCH", f"/pulls/{found[0]['number']}", {"title": title, "body": body})
            return pull["html_url"], False
        pull = self._api("POST", "/pulls", {"title": title, "body": body, "head": branch, "base": "main"})
        return pull["html_url"], True
