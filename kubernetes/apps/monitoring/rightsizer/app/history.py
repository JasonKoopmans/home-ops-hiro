"""What each container did over 90 days, from Thanos: memory peak, hours, and its tier's percentiles.

KRR leaves out pods that ended more than 32 days ago. These queries find pods by workload name, so they count them all.
"""
import concurrent.futures
import http.client
import json
import urllib.parse
import urllib.request

import rules
from measure import PERCENTILES, THANOS

SUFFIX = {
    "Deployment": "[a-z0-9]{6,10}-[a-z0-9]{5}",
    "DaemonSet": "[a-z0-9]{5}",
    "Job": "[a-z0-9]{5}",
    "StatefulSet": "[0-9]+",
    "CronJob": "[0-9]+-[a-z0-9]{5}",
}
STEP = "10m"  # for hours and percentiles; also the shortest rate() window that reads 5-minute data
SAMPLES_PER_HOUR = 6  # at STEP
PEAK_STEP = "5m"  # Thanos keeps one maximum per 5 minutes; a longer step skips some
MIN_POD_HOURS = 24  # as in tiered.py: a shorter-lived pod does not count towards a percentile


class HistoryError(RuntimeError):
    pass


def queries(kind, namespace, workload, container, cpu_percentile, memory_percentile):
    """Return the queries for the peak, the raw peak, the sample count, the memory percentile and the CPU percentile.

    On 5-minute data the peak subtracts two maxima that need not coincide, so it can read low. The raw peak does not, but
    raw data is only sure to cover 7 days. Send it with raw=True. The larger of the two is the better floor.
    """
    if kind not in SUFFIX:
        raise HistoryError(f"{namespace}/{workload}: no pod name pattern for kind {kind}")
    # A dot is the only regex character a Kubernetes name can hold; PromQL strings need the backslash doubled.
    name = workload.replace(".", r"\\.")
    selector = f'{{namespace="{namespace}",pod=~"{name}-{SUFFIX[kind]}",container="{container}"}}'
    memory = (
        f"max by (pod) (container_memory_working_set_bytes{selector})"
        f" - max by (pod) (container_memory_total_active_file_bytes{selector})"
    )
    cpu = f"max by (pod) (rate(container_cpu_usage_seconds_total{selector}[{STEP}]))"

    def percentile(value, usage):
        """The highest of the pods' own percentiles."""
        pods = f"({usage})[90d:{STEP}]"
        enough = MIN_POD_HOURS * SAMPLES_PER_HOUR
        return f"max(quantile_over_time({value / 100}, {pods}) and count_over_time({pods}) >= {enough})"

    return (
        f"max_over_time(max({memory})[90d:{PEAK_STEP}])",
        f"max_over_time(max({memory})[7d:30s])",
        f"count_over_time(max({memory})[90d:{STEP}])",
        percentile(memory_percentile, memory),
        percentile(cpu_percentile, cpu),
    )


def _query(thanos, query, raw=False):
    """The single value of an instant query, or None if no series matched. Without raw, old data comes in 5-minute steps."""
    form = {"query": query, "partial_response": "false"}
    if raw:
        form["max_source_resolution"] = "0s"
    body = urllib.parse.urlencode(form).encode()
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


def fetch(scans_by_tier, classes, thanos=THANOS):
    """Return {"namespace/workload/container": {"peak", "hours", "long"}}, as rules.evaluate takes it.

    peak is in bytes, and long is {"memory": bytes, "cpu": cores}, the percentile over 90 days. Each may be None.
    """
    wanted = {}
    for tier, scans in scans_by_tier.items():
        for scan in scans:
            if not rules.live_pods(tier, scan, classes):
                continue
            o = scan["object"]
            wanted[f"{o['namespace']}/{o['name']}/{o['container']}"] = queries(
                o["kind"], o["namespace"], o["name"], o["container"], *PERCENTILES[tier]
            )
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [(query, i == 1) for five in wanted.values() for i, query in enumerate(five)]  # the second one is raw
        values = pool.map(lambda job: _query(thanos, *job), jobs)
        return {
            name: {
                "peak": max((p for p in (peak, raw_peak) if p is not None), default=None),
                "hours": (samples or 0) / SAMPLES_PER_HOUR,
                "long": {"memory": memory, "cpu": cpu},
            }
            for name, peak, raw_peak, samples, memory, cpu in zip(wanted, values, values, values, values, values)
        }
