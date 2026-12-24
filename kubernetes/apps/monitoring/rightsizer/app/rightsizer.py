"""One run: measure, decide, report, and in propose mode open pull requests."""
import datetime
import json
import os
import pathlib
import ssl
import urllib.request

import github
import history
import measure
import propose
import report
import rules

REPO = "JasonKoopmans/home-ops-hiro"
PROMETHEUS = "http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090"
PODS = "/api/v1/pods"
RELEASES = "/apis/helm.toolkit.fluxcd.io/v2/helmreleases"
SERVICE_ACCOUNT = pathlib.Path("/var/run/secrets/kubernetes.io/serviceaccount")


class Cluster:
    """Call it with a list path to get the items."""

    def __init__(self, url, token, context=None):
        self.url, self.token, self.context = url, token, context

    def __call__(self, path):
        request = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=120, context=self.context) as response:
            return json.load(response)["items"]


def in_cluster(env):
    return Cluster(
        f"https://{env['KUBERNETES_SERVICE_HOST']}:{env['KUBERNETES_SERVICE_PORT_HTTPS']}",
        (SERVICE_ACCOUNT / "token").read_text(),
        ssl.create_default_context(cafile=SERVICE_ACCOUNT / "ca.crt"),
    )


class DryRun(github.GitHub):
    """Reads GitHub without a token and says what it would have written."""

    def commit(self, branch, base, files, message):
        pass

    def pull_request(self, branch, title, body):
        print(f"Would open: {title}")
        return None, False


def push_metrics(payload, url):
    request = urllib.request.Request(
        f"{url}/api/v1/otlp/v1/metrics",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        response.read()


def run(
    env, now, cluster, runner=measure.run, fetch=history.fetch, thanos=measure.THANOS,
    prometheus=PROMETHEUS, github_api=github.API, telegram_api=propose.TELEGRAM,
):  # fmt: skip
    """Any failure raises, so that the Job fails."""
    proposing = env.get("RIGHTSIZER_MODE") == "propose"
    steps = rules.Steps.from_env(env)

    def notify(text):
        propose.send_telegram(text, env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"], telegram_api)

    pods = cluster(PODS)
    scans_by_tier, classes = measure.measure(pods, runner, thanos)
    rows = rules.evaluate(scans_by_tier, classes, fetch(scans_by_tier, classes, thanos), steps)
    print(report.json_lines(rows), flush=True)

    if proposing and now.day <= 7:
        token = github.app_token(
            env["GITHUB_APP_ID"], env["GITHUB_APP_INSTALLATION_ID"], env["GITHUB_APP_PRIVATE_KEY"], now, github_api
        )
        client = github.GitHub(REPO, token, github_api)
    else:
        client = DryRun(REPO, api=github_api)
    skipped = propose.propose(rows, scans_by_tier, pods, cluster(RELEASES), client, notify, now)
    for name, reason in skipped.items():
        print(f"Skipped {name}: {reason}")
    print(report.table(rows), flush=True)

    if not proposing:
        notify(report.telegram(rows))
    # Last, so that Prometheus being down fails the Job but does not cost the owner the report.
    push_metrics(report.otlp(rows, int(now.timestamp()) * 10**9), prometheus)


if __name__ == "__main__":
    run(os.environ, datetime.datetime.now().astimezone(), in_cluster(os.environ))
