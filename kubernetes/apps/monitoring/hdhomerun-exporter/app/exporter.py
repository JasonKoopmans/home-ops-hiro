#!/usr/bin/env python3
"""Ship an HDHomeRun tuner's system log to Loki and expose its status to Prometheus.

The device has no remote syslog, so its log page is polled. Standard library only;
it runs on the stock python image. Only GET requests are ever sent to the device:
a POST to /system.post can install firmware and reboot it.

Which lines are new is not tracked by position. Every line gets a timestamp that
is a function of the log alone, and a (timestamp, line) pair that was already
shipped is skipped. After a restart the shipped pairs are read back from Loki, so
there is no state on disk, nothing is sent twice, and lines written while the
poller was down are still sent. A device reboot needs no special case: the new
boot's lines have new timestamps.

After a boot the device stamps lines 1970-01-01 (seconds of uptime) until its
clock is set. The "time changed from ... 1970 to ..." line gives the boot time,
which dates the earlier lines. They are held until it appears, for at most
CLOCK_WAIT_SECONDS; after that they are sent with the time they were first seen.

/discover.json carries DeviceAuth, a device token. Only the fields named in
parse_discover are read; never print or export the whole document.

Metrics:
  hdhomerun_up                                1 if status.json and discover.json were read
  hdhomerun_info{model,firmware}              always 1
  hdhomerun_update_available                  1 if a firmware update is pending
  hdhomerun_tuner_in_use{tuner}
  hdhomerun_tuner_signal_strength_percent{tuner}   these four only while in use
  hdhomerun_tuner_signal_quality_percent{tuner}
  hdhomerun_tuner_symbol_quality_percent{tuner}
  hdhomerun_tuner_network_rate_bits_per_second{tuner}
  hdhomerun_boot_time_seconds                 from the log, once the clock was set
  hdhomerun_log_up                            1 if the log was read and every new line delivered
  hdhomerun_log_last_success_timestamp_seconds
  hdhomerun_log_lines_shipped_total
  hdhomerun_log_lines_dropped_total           too old for Loki, or refused by it
"""
import calendar
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEVICE_URL = os.environ.get("DEVICE_URL", "").rstrip("/")
LOKI_URL = os.environ.get("LOKI_URL", "").rstrip("/")
INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", "30"))
CLOCK_WAIT = int(os.environ.get("CLOCK_WAIT_SECONDS", "900"))
PORT = int(os.environ.get("PORT", "9100"))
LABELS = {"job": "hdhomerun", "service_name": "hdhomerun"}
# Just inside Loki's reject_old_samples_max_age (168h).
MAX_AGE = 167 * 3600
NS = 1000000000

LINE_RE = re.compile(r"^(\d{8}-\d\d:\d\d:\d\d) ")
CLOCK_SET_RE = re.compile(r" System: time changed from (.+ 1970) to (.+ \d{4})$")

SIGNALS = (
    ("SignalStrengthPercent", "hdhomerun_tuner_signal_strength_percent"),
    ("SignalQualityPercent", "hdhomerun_tuner_signal_quality_percent"),
    ("SymbolQualityPercent", "hdhomerun_tuner_symbol_quality_percent"),
    ("NetworkRate", "hdhomerun_tuner_network_rate_bits_per_second"),
)


def fetch(url, data=None):
    headers = {"User-Agent": "hdhomerun-exporter"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read().decode("utf-8", "replace")


def device_get(path):
    return fetch(DEVICE_URL + path)


def parse_log(page):
    m = re.search(r"<pre>(.*?)</pre>", page, re.S)
    if not m:  # not the log page; an empty log still has the <pre>
        raise ValueError("no <pre> block in log.html")
    return [html.unescape(line).rstrip() for line in m.group(1).split("\n") if line.strip()]


def device_epoch(stamp):
    return calendar.timegm(time.strptime(stamp, "%Y%m%d-%H:%M:%S"))


def ctime_epoch(text):
    return calendar.timegm(time.strptime(" ".join(text.split()), "%a %b %d %H:%M:%S %Y"))


def date_lines(lines):
    """Return ([(timestamp_ns or None, line)], boot_time or None).

    None means the clock was not set yet and the log does not say when it was.
    Lines sharing a second get increasing nanoseconds, which keeps their order in
    Loki and keeps two identical lines apart."""
    seconds, unset, boot, previous = [], [], None, None
    for line in lines:
        m = LINE_RE.match(line)
        try:
            when = device_epoch(m.group(1)) if m else previous
        except ValueError:
            when = previous
        if m and m.group(1).startswith("1970"):
            unset.append((len(seconds), when))
            when = None
        seconds.append(when)
        previous = when
        changed = CLOCK_SET_RE.search(line)
        if changed:
            try:
                offset = ctime_epoch(changed.group(2)) - ctime_epoch(changed.group(1))
            except ValueError:
                continue
            boot = offset
            for index, uptime in unset:
                seconds[index] = offset + uptime
            unset = []
    used, dated = {}, []
    for when, line in zip(seconds, lines):
        if when is None:
            dated.append((None, line))
            continue
        n = used.get(when, 0)
        used[when] = n + 1
        dated.append((when * NS + n, line))
    return dated, boot


class Shipper:
    def __init__(self):
        self.shipped = None  # {(timestamp_ns, line)}; None until read back from Loki
        self.waiting = {}  # undated line -> [first seen, sent]
        self.total = 0
        self.dropped = 0

    def load(self, now):
        """Read back what Loki already holds. Raises if Loki cannot answer, so that
        nothing is sent until it can."""
        query = urllib.parse.urlencode({
            "query": '{job="%s"}' % LABELS["job"],
            "start": int((now - MAX_AGE - 3600) * NS),
            "end": int((now + 3600) * NS),
            "limit": 5000,
            "direction": "backward",
        })
        result = json.loads(fetch(LOKI_URL + "/loki/api/v1/query_range?" + query))
        self.shipped = {(int(ts), line) for stream in result["data"]["result"] for ts, line in stream["values"]}

    def ship(self, dated, now):
        if self.shipped is None:
            self.load(now)
        batch, undated, too_old = [], [], []
        seen = set()
        for ts, line in dated:
            if ts is None:
                seen.add(line)
                first, sent = self.waiting.setdefault(line, [now, False])
                if not sent and now - first >= CLOCK_WAIT:
                    undated.append(line)
                    batch.append((int(first * NS) + len(undated), line))
            elif (ts, line) not in self.shipped:
                # Sent earlier without a clock: do not send it again now that it is dated.
                if self.waiting.get(line, [0, False])[1]:
                    self.shipped.add((ts, line))
                elif ts < (now - MAX_AGE) * NS:
                    too_old.append((ts, line))
                else:
                    batch.append((ts, line))
        if too_old:
            print("dropping %d lines too old for Loki" % len(too_old), flush=True)
            self.shipped.update(too_old)
            self.dropped += len(too_old)
        if batch:
            batch.sort()
            self.push(batch)
            self.shipped.update(batch)
            for line in undated:
                self.waiting[line][1] = True
        # Forget undated lines once the log no longer shows them as undated, but keep
        # the sent ones while the line is still in the log (see above).
        present = {line for _, line in dated}
        self.waiting = {k: v for k, v in self.waiting.items() if k in seen or (v[1] and k in present)}
        cutoff = (now - MAX_AGE - 3600) * NS
        self.shipped = {pair for pair in self.shipped if pair[0] >= cutoff}

    def push(self, batch):
        body = {"streams": [{"stream": LABELS, "values": [[str(ts), line] for ts, line in batch]}]}
        try:
            fetch(LOKI_URL + "/loki/api/v1/push", json.dumps(body).encode())
        except urllib.error.HTTPError as e:
            if e.code != 400:  # 429 and 5xx: try again next poll
                raise
            # Loki stored what it accepts and will refuse the rest every time.
            print("Loki refused entries: %s" % e.read().decode("utf-8", "replace")[:300], flush=True)
            self.dropped += len(batch)
            return
        self.total += len(batch)


def parse_discover(text):
    d = json.loads(text)
    return {
        "model": str(d.get("ModelNumber", "")),
        "firmware": str(d.get("FirmwareVersion", "")),
        "update": 1 if d.get("UpgradeAvailable") else 0,
    }


def parse_status(text):
    tuners = []
    for t in json.loads(text):
        resource = str(t.get("Resource", ""))
        if not re.match(r"^tuner\d+$", resource):
            continue
        values = {name: t[key] for key, name in SIGNALS if isinstance(t.get(key), (int, float))}
        # An idle tuner is only {"Resource": "tunerN"}.
        tuners.append((resource, 1 if set(t) - {"Resource"} else 0, values))
    return tuners


state = {"up": 0, "info": None, "tuners": [], "boot": None, "log_up": 0, "log_success": 0.0,
         "shipped": 0, "dropped": 0}
lock = threading.Lock()


def poll_status():
    try:
        info = parse_discover(device_get("/discover.json"))
        tuners = parse_status(device_get("/status.json"))
    except Exception as e:  # tuner values are dropped: stale signal readings mislead
        print("status poll failed: %s" % e, flush=True)
        with lock:
            state.update(up=0, tuners=[])
        return
    with lock:
        state.update(up=1, info=info, tuners=tuners)


def poll_log(shipper, now):
    boot = None
    try:
        dated, boot = date_lines(parse_log(device_get("/log.html")))
        shipper.ship(dated, now)
        ok = 1
    except Exception as e:  # the lines stay in the device log until a later poll
        print("log poll failed: %s" % e, flush=True)
        ok = 0
    with lock:
        state.update(log_up=ok, shipped=shipper.total, dropped=shipper.dropped)
        if ok:
            state["log_success"] = now
        if boot is not None:
            state["boot"] = boot


def poll_forever():
    shipper = Shipper()
    while True:
        poll_status()
        poll_log(shipper, time.time())
        time.sleep(INTERVAL)


def label(value):
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render():
    with lock:
        s = dict(state)
    out = []

    def metric(name, kind, samples):
        if samples:
            out.append("# TYPE %s %s" % (name, kind))
            out.extend("%s%s %d" % (name, labels, value) for labels, value in samples)

    metric("hdhomerun_up", "gauge", [("", s["up"])])
    if s["up"]:
        i = s["info"]
        metric("hdhomerun_info", "gauge",
               [('{model="%s",firmware="%s"}' % (label(i["model"]), label(i["firmware"])), 1)])
        metric("hdhomerun_update_available", "gauge", [("", i["update"])])
        metric("hdhomerun_tuner_in_use", "gauge", [('{tuner="%s"}' % n, used) for n, used, _ in s["tuners"]])
        for _, name in SIGNALS:
            metric(name, "gauge", [('{tuner="%s"}' % n, v[name]) for n, _, v in s["tuners"] if name in v])
    if s["boot"] is not None:
        metric("hdhomerun_boot_time_seconds", "gauge", [("", s["boot"])])
    metric("hdhomerun_log_up", "gauge", [("", s["log_up"])])
    metric("hdhomerun_log_last_success_timestamp_seconds", "gauge", [("", s["log_success"])])
    metric("hdhomerun_log_lines_shipped_total", "counter", [("", s["shipped"])])
    metric("hdhomerun_log_lines_dropped_total", "counter", [("", s["dropped"])])
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            body, ctype = render().encode(), "text/plain; version=0.0.4"
        elif self.path == "/healthz":
            body, ctype = b"ok\n", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # no per-scrape access log
        pass


if __name__ == "__main__":
    if not DEVICE_URL or not LOKI_URL:
        raise SystemExit("DEVICE_URL and LOKI_URL are required")
    threading.Thread(target=poll_forever, daemon=True).start()
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
