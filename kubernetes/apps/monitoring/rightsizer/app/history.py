"""The 90-day memory peak and hours of each container, from Thanos. KRR only sees pods from the last 32 days."""
import concurrent.futures
import http.client
import json
import urllib.parse
import urllib.request

from measure import THANOS

SUFFIX = {
    "Deployment": "[a-z0-9]{6,10}-[a-z0-9]{5}",
    "DaemonSet": "[a-z0-9]{5}",
    "Job": "[a-z0-9]{5}",
    "StatefulSet": "[0-9]+",
    "CronJob": "[0-9]+-[a-z0-9]{5}",
}
SAMPLES_PER_HOUR = 6  # the subquery steps every 10 minutes


class HistoryError(RuntimeError):
    pass


def queries(kind, namespace, workload, container):
    """Return (peak query, sample count query)."""
    if kind not in SUFFIX:
        raise HistoryError(f"{namespace}/{workload}: no pod name pattern for kind {kind}")
    # A dot is the only regex character a Kubernetes name can hold; PromQL strings need the backslash doubled.
    name = workload.replace(".", r"\\.")
    selector = f'{{namespace="{namespace}",pod=~"{name}-{SUFFIX[kind]}",container="{container}"}}'
    inner = (
        f"max(max by (pod) (container_memory_working_set_bytes{selector})"
        f" - max by (pod) (container_memory_total_active_file_bytes{selector}))[90d:10m]"
    )
    return f"max_over_time({inner})", f"count_over_time({inner})"


def _query(thanos, query):
    """The single value of an instant query, or None if no series matched."""
    body = urllib.parse.urlencode({"query": query, "partial_response": "false"}).encode()
    try:
        with urllib.request.urlopen(f"{thanos}/api/v1/query", data=body, timeout=120) as response:
            answer = json.load(response)
        if answer["status"] != "success":
            raise HistoryError(f"Thanos refused the query: {answer.get('error')}")
        result = answer["data"]["result"]
        if len(result) > 1:
            raise HistoryError(f"Thanos returned {len(result)} series for: {query}")
        return float(result[0]["value"][1]) if result else None
    except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
        raise HistoryError(f"Thanos query failed: {error!r}") from error


def fetch(scans_by_tier, thanos=THANOS):
    """Return {"namespace/workload/container": {"peak": bytes or None, "hours": float}}, as rules.evaluate takes it."""
    wanted = {}
    for scans in scans_by_tier.values():
        for scan in scans:
            o = scan["object"]
            wanted[f"{o['namespace']}/{o['name']}/{o['container']}"] = queries(
                o["kind"], o["namespace"], o["name"], o["container"]
            )
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        values = pool.map(lambda query: _query(thanos, query), [q for pair in wanted.values() for q in pair])
        return {
            name: {"peak": peak, "hours": (samples or 0) / SAMPLES_PER_HOUR}
            for name, peak, samples in zip(wanted, values, values)
        }
