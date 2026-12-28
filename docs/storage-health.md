# Storage health: disks, ZFS pools and LVM

> **Status:** reference (written 2026-12-28, before any SMART value had been collected).

A replacement for running Scrutiny: the metrics are already in Prometheus, so this is a dashboard and rules only.

| Piece | Where |
|---|---|
| Collector (SMART and LVM, textfile, every 5 minutes) | private repo `home-ops-private`, role `alloy`, `proxmox-disk-metrics.sh` |
| ZFS pool state | node_exporter `node_zfs_zpool_state`, pushed by Alloy |
| Dashboard `storage-health` | `grafana-dashboard-storage-health.yaml` in `kube-prometheus-stack/app` |
| State recording rule and alerts | `prometheusrule-disk-health.yaml`, same folder |

## Disk state

`host_disk:smart_state` (labels `host`, `disk_id`, `disk_type`, `media_type`): 2 failing, 1 degraded, 0 healthy, -1 unknown.

| State | In plain words |
|---|---|
| Failing | The drive itself says it is bad. Replace it |
| Degraded | The drive says it is fine, but a number below is past its threshold. Look at it |
| Healthy | The drive says it is fine and nothing is past a threshold. Not a promise (see below) |
| Unknown | We cannot tell: no SMART data, no readable verdict, or the collector has not written for 20 minutes. `proxmox_disk_smart_health` is 0 here too, so never read 0 alone as failing |

| Drive type | Failing | Degraded |
|---|---|---|
| SATA (ATA), hard disk or SSD | Overall self-assessment is not `PASSED` | Any reallocated, pending or uncorrectable sector; command timeouts above 100; a spin retry; too hot; SSD with 10% life or less left |
| SAS | Health status is not `OK` | Any grown defect or uncorrected error; too hot |
| NVMe | Any critical warning flag (spare low, too hot, reliability degraded, read-only) | Any media error; rated endurance used up; above 70 C |

SATA drives behind a SAS controller count as whichever way `smartctl` reports them.

## Thresholds and where they come from

| Signal (ATA id) | Degraded at | Source |
|---|---|---|
| Reallocated sectors (5) | > 0 | Backblaze investigates any value above 0 [1]. Google: a drive is over 14 times more likely to fail within 60 days of its first reallocation [2]. Weak at small counts: Scrutiny's table has about the same annual failure rate at 1 to 4 (2.7%) as at 0 (2.5%) and 24% at 16 to 70 [3] |
| Reported uncorrectable (187) | > 0 | [1]. Annual failure rate 2.8% at 0, 34% at 1 [3] |
| Current pending (197) | > 0 | [1]. 2.6% at 0, 34% at 1 to 2 [3] |
| Offline uncorrectable (198) | > 0 | [1]. Google: over 21 times more likely to fail within 60 days of the first [2]. 81% at 1 to 2 [3] |
| Command timeout (188) | > 100 | [1] counts any value; the 100 is Scrutiny's first bucket (2.5% up to 100, 10% above) [3] |
| Spin retry (10) | > 0 | Weak: Scrutiny marks it critical but notes its bucket data is a stand-in [3] |
| SAS grown defects, SAS uncorrected | > 0 | By analogy with reallocation; none of the three sources covers SAS |
| NVMe media errors | > 0 | Judgment: each is data the drive could not return intact |
| NVMe percentage used; SSD life left | >= 100; <= 10 | Judgment: the vendor's rated endurance |
| Temperature | HDD > 50 C, SSD > 70 C | Backblaze found no link between temperature and failure inside the makers' range, up to 60 C [4]. Google saw a rise only at the high end, mostly on drives 3 years and older [2]. 50 leaves a 10 C margin; 70 is a guess |
| UDMA CRC (199) | none, shown only | Usually the cable or backplane |
| Thin pool data, metadata | > 85%, > 80% (alert only) | Judgment |

Across Backblaze's fleet 76.7% of failed drives had at least one of 5, 187, 188, 197 or 198 above 0, against 4.2% of working ones
[1]. **So about a quarter of failures give no warning.** Healthy is not a promise; replication and backups are the protection.

1. <https://www.backblaze.com/blog/what-smart-stats-indicate-hard-drive-failures/>
2. Pinheiro, Weber, Barroso, FAST '07: <https://www.usenix.org/legacy/event/fast07/tech/full_papers/pinheiro/pinheiro_html/index.html>
3. Observed rates shipped in Scrutiny: <https://github.com/AnalogJ/scrutiny/blob/master/webapp/backend/pkg/thresholds/ata_attribute_metadata.go>
4. <https://www.backblaze.com/blog/hard-drive-temperature-does-it-matter/>

## Alerts

Growth alerts, not level alerts, for lifetime counters: an old disk with a steady reallocated count shows as degraded on the
dashboard and stays quiet. Only pending and uncorrectable sectors alert on level. A counter that is already high when
collection starts therefore never alerts: **read the dashboard once after the first SMART values arrive.** All `for` clocks and
the 1 day growth window run in Prometheus, which keeps 3 days.

## History

Attribute history is already long: Thanos keeps raw samples 7 days, 5 minute samples 90 days and 1 hour samples 1 year
(Grafana's default datasource). Prometheus's own 3 days limits only the rules. SMART counters move slowly, so 1 hour
resolution loses nothing that matters. The state history starts when the recording rule is deployed.

| Option | Cost | When |
|---|---|---|
| Keep as is (recommended) | none | 1 year is enough to see a trend before a replacement |
| Raise `--retention.resolution-1h` in `monitoring/thanos` | MinIO space for every metric, not only disks; not measured | A disk's whole life matters |
| Recording rules for the disk series | does not lengthen history: same retention | not useful |
| Remote write of disk series to a second store | a new database to run and back up | only for multi-year, disk-only history |

## Not covered

- ZFS capacity, per-vdev error counts and scrub age: not collected yet.
- A Proxmox host that stops pushing metrics altogether: needs a host-down alert.
- USB virtual disks never return SMART data: state stays unknown, no alert.

## Testing

CI does not run these: `python3 scripts/disk-health-rules.test.py` (needs Docker).
