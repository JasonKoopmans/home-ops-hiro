#!/usr/bin/env python3
"""Tests for exporter.py with made-up logs. Run: python3 exporter.test.py

Poll more than once, and across a reboot and a restart: bugs in what is remembered
between polls passed both single-poll tests and a short live run.

To run the poller itself against the real device (it only sends GET) and a
throwaway Loki. Without -u 0 this image exits on "mkdir /loki/chunks: permission
denied". Loki takes about 30 s to answer /ready.

  docker run --rm -d --name hdhr-loki -u 0 -p 127.0.0.1:13100:3100 grafana/loki:3.6.0
  DEVICE_URL=http://<device> LOKI_URL=http://127.0.0.1:13100 PORT=19100 python3 exporter.py
  docker stop hdhr-loki
"""
import calendar
import importlib.util
import io
import json
import os
import time
import unittest
import urllib.error
import urllib.parse

spec = importlib.util.spec_from_file_location("exporter", os.path.join(os.path.dirname(__file__), "exporter.py"))
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)


def epoch(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S"))


NOW = epoch("2030-01-02 12:05:00")
BOOT_UNSET = [
    "19700101-00:00:03 System: reset reason = power on",
    "19700101-00:00:07 System: network link 100f",
]
CLOCK_SET = "20300102-12:00:00 System: time changed from Thu Jan  1 00:00:30 1970 to Wed Jan  2 12:00:00 2030"
BOOT = BOOT_UNSET + [CLOCK_SET]
TUNE = "20300102-12:01:00 Tuner: tuner0 tuning 9.9 TEST (8vsb:000MHz-1)"
STOP = "20300102-12:02:00 Tuner: tuner0 http stream ended (remote closed)"


def page(lines):
    return "<html><pre>\n%s\n</pre></html>" % "\n".join(lines)


class FakeNet:
    """Stands in for the device and Loki behind ex.fetch."""

    def __init__(self):
        self.log = []
        self.stored = []  # (ts, line), as Loki received them, duplicates included
        self.device_down = self.loki_down = False
        self.refuse = False

    def fetch(self, url, data=None):
        path = urllib.parse.urlparse(url).path
        if url.startswith("http://device"):
            assert data is None, "only GET may reach the device"
            if self.device_down:
                raise urllib.error.URLError("unreachable")
            return page(self.log)
        if self.loki_down:
            raise urllib.error.URLError("loki down")
        if path == "/loki/api/v1/query_range":
            start = int(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["start"][0])
            values = [[str(ts), line] for ts, line in set(self.stored) if ts >= start]
            return json.dumps({"data": {"result": [{"stream": {}, "values": values}]}})
        if self.refuse:
            raise urllib.error.HTTPError(url, 400, "bad", {}, io.BytesIO(b"entry too far behind"))
        for stream in json.loads(data)["streams"]:
            self.stored += [(int(ts), line) for ts, line in stream["values"]]
        return ""

    def lines(self):
        return [line for _, line in sorted(self.stored)]


class Base(unittest.TestCase):
    def setUp(self):
        self.net = FakeNet()
        ex.fetch = self.net.fetch
        ex.DEVICE_URL, ex.LOKI_URL = "http://device", "http://loki"
        self.shipper = ex.Shipper()

    def poll(self, log=None, now=NOW):
        if log is not None:
            self.net.log = log
        ex.poll_log(self.shipper, now)


class Shipping(Base):
    def test_normal_growth_ships_each_line_once_in_order(self):
        self.poll(BOOT)
        self.poll(BOOT + [TUNE])
        self.poll(BOOT + [TUNE])
        self.poll(BOOT + [TUNE, STOP])
        self.assertEqual(self.net.lines(), BOOT + [TUNE, STOP])
        self.assertEqual(len(self.net.stored), 5)
        self.assertEqual(self.shipper.total, 5)

    def test_identical_lines_in_one_second_are_both_kept(self):
        self.poll(BOOT + [TUNE, TUNE])
        self.assertEqual(len(set(self.net.stored)), 5)

    def test_device_reboot(self):
        self.poll(BOOT + [TUNE])
        second = BOOT_UNSET + [
            "20300102-13:00:00 System: time changed from Thu Jan  1 00:00:30 1970 to Wed Jan  2 13:00:00 2030",
        ]
        self.poll(second, now=epoch("2030-01-02 13:01:00"))
        # The repeated 1970 lines are new lines of a new boot, not duplicates.
        self.assertEqual(self.net.lines(), BOOT + [TUNE] + second)

    def test_1970_lines_are_dated_from_the_clock_line(self):
        self.poll(BOOT)
        first = min(self.net.stored)
        self.assertEqual(first, ((epoch("2030-01-02 11:59:33")) * ex.NS, BOOT_UNSET[0]))

    def test_1970_lines_are_held_until_the_clock_is_set(self):
        self.poll(BOOT_UNSET)
        self.assertEqual(self.net.stored, [])
        self.poll(BOOT, now=NOW + 60)
        self.assertEqual(self.net.lines(), BOOT)

    def test_clock_never_set_sends_once_with_first_seen_time(self):
        self.poll(BOOT_UNSET)
        self.poll(BOOT_UNSET, now=NOW + ex.CLOCK_WAIT)
        self.poll(BOOT_UNSET, now=NOW + ex.CLOCK_WAIT + 30)
        self.assertEqual(self.net.lines(), BOOT_UNSET)
        self.assertEqual(min(self.net.stored)[0] // ex.NS, NOW)
        # A clock that is set late does not send them a second time.
        self.poll(BOOT, now=NOW + ex.CLOCK_WAIT + 60)
        self.poll(BOOT, now=NOW + ex.CLOCK_WAIT + 90)
        self.assertEqual(sorted(self.net.lines()), sorted(BOOT))

    def test_poller_restart_neither_resends_nor_drops(self):
        self.poll(BOOT + [TUNE])
        self.shipper = ex.Shipper()
        self.poll(BOOT + [TUNE, STOP])  # STOP was written while the poller was down
        self.assertEqual(self.net.lines(), BOOT + [TUNE, STOP])
        self.assertEqual(self.shipper.total, 1)

    def test_restart_while_loki_is_down_sends_nothing_blind(self):
        self.poll(BOOT)
        self.shipper = ex.Shipper()
        self.net.loki_down = True
        self.poll(BOOT + [TUNE])
        self.assertEqual(ex.state["log_up"], 0)
        self.net.loki_down = False
        self.poll()
        self.assertEqual(self.net.lines(), BOOT + [TUNE])
        self.assertEqual(len(self.net.stored), 4)

    def test_failed_push_is_retried(self):
        self.poll(BOOT)
        self.net.loki_down = True
        self.poll(BOOT + [TUNE])
        self.net.loki_down = False
        self.poll()
        self.assertEqual(self.net.lines(), BOOT + [TUNE])

    def test_refused_entries_are_not_retried(self):
        self.net.refuse = True
        self.poll(BOOT)
        self.net.refuse = False
        self.poll()
        self.assertEqual(self.net.stored, [])
        self.assertEqual(self.shipper.dropped, 3)

    def test_device_unreachable(self):
        self.poll(BOOT)
        self.net.device_down = True
        self.poll()
        self.assertEqual(ex.state["log_up"], 0)
        self.net.device_down = False
        self.poll(BOOT + [TUNE])
        self.assertEqual(self.net.lines(), BOOT + [TUNE])

    def test_lines_older_than_loki_accepts_are_counted_and_skipped(self):
        self.poll(BOOT, now=NOW + 8 * 86400)
        self.assertEqual(self.net.stored, [])
        self.assertEqual(self.shipper.dropped, 3)
        self.poll(now=NOW + 8 * 86400 + 30)
        self.assertEqual(self.shipper.dropped, 3)

    def test_delivered_lines_that_grow_old_are_not_counted_as_dropped(self):
        self.poll(BOOT)
        for extra in (0, 30):
            self.poll(now=NOW + 8 * 86400 + extra)
        self.shipper = ex.Shipper()  # and not after a restart either
        self.poll(now=NOW + 9 * 86400)
        self.assertEqual(self.shipper.dropped, 0)
        self.assertEqual(len(self.net.stored), 3)

    def test_later_boot_is_sent_after_the_clockless_fallback(self):
        second_set = "20300102-13:00:00 System: time changed from Thu Jan  1 00:00:30 1970 to Wed Jan  2 13:00:00 2030"
        self.poll(BOOT_UNSET)
        self.poll(now=NOW + ex.CLOCK_WAIT)
        self.poll(BOOT, now=NOW + ex.CLOCK_WAIT + 30)
        self.poll(BOOT_UNSET + [second_set], now=epoch("2030-01-02 13:01:00"))
        self.assertEqual(sorted(self.net.lines()), sorted(BOOT + BOOT_UNSET + [second_set]))

    def test_reboot_while_the_clock_is_never_set(self):
        later = "19700101-00:00:20 Tuner: tuner0 tuning 9.9 TEST (8vsb:000MHz-1)"
        self.poll(BOOT_UNSET + [later])
        self.poll(now=NOW + ex.CLOCK_WAIT)
        rebooted = NOW + ex.CLOCK_WAIT + 30
        self.poll(BOOT_UNSET, now=rebooted)
        self.poll(now=rebooted + ex.CLOCK_WAIT)
        self.assertEqual(sorted(self.net.lines()), sorted(BOOT_UNSET * 2 + [later]))

    def test_html_is_unescaped_and_a_wrong_page_is_an_error(self):
        self.assertEqual(ex.parse_log("<pre>\na &lt;b&gt; &amp; c\n</pre>"), ["a <b> & c"])
        with self.assertRaises(ValueError):
            ex.parse_log("<html>not found</html>")


class Status(unittest.TestCase):
    def test_metrics_and_no_secrets(self):
        discover = json.dumps({"ModelNumber": "TEST-1", "FirmwareVersion": "1", "DeviceAuth": "made-up-secret",
                               "DeviceID": "FFFFFFFF", "UpgradeAvailable": "2"})
        ex.device_get = {"/discover.json": discover}.__getitem__  # status.json is not read
        ex.poll_status(NOW)
        out = ex.render()
        self.assertIn('hdhomerun_info{model="TEST-1",firmware="1"} 1', out)
        self.assertIn("hdhomerun_update_available 1", out)
        self.assertIn("hdhomerun_up 1", out)
        self.assertIn("hdhomerun_last_success_timestamp_seconds %d" % NOW, out)
        for secret in ("made-up-secret", "FFFFFFFF"):
            self.assertNotIn(secret, out)

        def fail(path):
            raise urllib.error.URLError("unreachable")

        ex.device_get = fail
        ex.poll_status(NOW + 30)
        out = ex.render()
        self.assertIn("hdhomerun_up 0", out)
        self.assertIn("hdhomerun_last_success_timestamp_seconds %d" % NOW, out)


if __name__ == "__main__":
    unittest.main()
