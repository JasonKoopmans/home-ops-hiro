# Storage health: disks, ZFS pools and LVM

> **Status:** reference (written 2026-12-28; rules run against the first real SMART values the same day).

A replacement for running Scrutiny: the metrics are already in Prometheus, so this is a dashboard and rules only.

| Piece | Where |
|---|---|
| Collector (SMART and LVM, textfile, every 5 minutes) | private repo `home-ops-private`, role `alloy`, `proxmox-disk-metrics.sh` |
| ZFS pool state | node_exporter `node_zfs_zpool_state`, pushed by Alloy |
| Dashboard `storage-health` | `grafana-dashboard-storage-health.yaml` in `kube-prometheus-stack/app` |
| State recording rule and alerts | `prometheusrule-disk-health.yaml`, same folder |

## Disk state

`host_disk:smart_state` (labels `host`, `disk_id`, `disk_type`, `media_type`): 2 failing, 1 degraded, 0 healthy, -1 unknown.

`host_disk:smart_reason` (label `why`) holds the first matching reason for every disk that is not healthy. The dashboard shows it in the Why column. Change the two rules together.

| State | In plain words |
|---|---|
| Failing | The drive itself says it is bad. Replace it |
| Degraded | The drive says it is fine, but a number below is past its threshold. Look at it |
| Healthy | The drive says it is fine and nothing is past a threshold. Not a promise (see below) |
| Unknown | We cannot tell: no SMART data, no readable verdict, or the collector has not written for 20 minutes. `proxmox_disk_smart_health` is 0 here too, so never read 0 alone as failing |

| Drive type | Failing | Degraded |
|---|---|---|
| SATA (ATA), hard disk or SSD | Overall self-assessment is not `PASSED` | Any pending or uncorrectable sector (197, 198, 187); reallocated sectors (5) rising; a spin retry; too hot; SSD with 10% life or less left |
| SAS | Health status is not `OK` | Any uncorrected error; grown defects rising; too hot |
| NVMe | Any critical warning flag (spare low, too hot, reliability degraded, read-only) | Any media error; 90% or more of rated endurance used; above 70 C |

**Rising** means the count went up in the last 3 days, which is all Prometheus keeps, so the state cannot look back further
without longer retention. After that an old, steady count reads healthy and stays visible in the table. A count already there
when collection starts reads healthy too. `HostDiskDefectsGrowing` fires when a count rises, and clears after a day.
Interface errors (199) and command timeouts (188) never change the state: check the cable first.

SATA drives behind a SAS controller count as whichever way `smartctl` reports them.

## Thresholds and where they come from

| Signal (ATA id) | Degraded at | Source |
|---|---|---|
| Reallocated sectors (5) | rising | Backblaze investigates any value above 0 [1]. Google: a drive is over 14 times more likely to fail within 60 days of its first reallocation [2]. Small steady counts are weak: Scrutiny's table has about the same annual failure rate at 1 to 4 (2.7%) as at 0 (2.5%), and 24% at 16 to 70 [3]. Owner's choice 2026-12-28: only a rise counts |
| Reported uncorrectable (187) | > 0 | [1]. Annual failure rate 2.8% at 0, 34% at 1 [3] |
| Current pending (197) | > 0 | [1]. 2.6% at 0, 34% at 1 to 2 [3] |
| Offline uncorrectable (198) | > 0 | [1]. Google: over 21 times more likely to fail within 60 days of the first [2]. 81% at 1 to 2 [3] |
| Command timeout (188) | none, shown only | [1] counts it and [3] sees 10% annual failure above 100 against 2.5% below, but alone it usually means the cable. Owner's choice 2026-12-28 |
| Spin retry (10) | > 0 | Weak: Scrutiny marks it critical but notes its bucket data is a stand-in [3] |
| SAS grown defects; SAS uncorrected | rising; > 0 | By analogy with reallocated and uncorrectable sectors; none of the sources covers SAS |
| NVMe media errors | > 0 | Judgment: each is data the drive could not return intact |
| NVMe percentage used; SSD life left | >= 90; <= 10 | Judgment: near the vendor's rated endurance, so plan a replacement |
| Temperature | SATA HDD > 50 C, SAS HDD > 60 C, SSD > 70 C | Backblaze found no link between temperature and failure inside the makers' range, up to 60 C [4]. Google saw a rise only at the high end, mostly on drives 3 years and older [2]. 50 leaves a 10 C margin. SAS: owner's choice 2026-12-28; the EH0146FAWJB drives report a trip temperature of 65 C. 70 is a guess |
| UDMA CRC (199) | none, shown only | Usually the cable or backplane |
| Thin pool data, metadata | > 85%, > 80% (alert only) | Judgment |

Across Backblaze's fleet 76.7% of failed drives had at least one of 5, 187, 188, 197 or 198 above 0, against 4.2% of working ones
[1]. **So about a quarter of failures give no warning.** Healthy is not a promise; replication and backups are the protection.

1. <https://www.backblaze.com/blog/what-smart-stats-indicate-hard-drive-failures/>
2. Pinheiro, Weber, Barroso, FAST '07: <https://www.usenix.org/legacy/event/fast07/tech/full_papers/pinheiro/pinheiro_html/index.html>
3. Observed rates shipped in Scrutiny: <https://github.com/AnalogJ/scrutiny/blob/master/webapp/backend/pkg/thresholds/ata_attribute_metadata.go>
4. <https://www.backblaze.com/blog/hard-drive-temperature-does-it-matter/>

What real drives showed on 2026-12-28:

- Samsung SATA SSDs report no life-left value, only a raw wear-leveling count, so their wear is shown and never judged.
- SAS disks run at 50 to 55 C, which is why their limit is 60 C and not SATA's 50.
- NVMe `disk_id` changed once, from `nvme-eui.*` to model and serial, so their earlier samples sit under the old id.

## Alerts

Growth alerts, not level alerts, for lifetime counters: a steady count never alerts. Only pending and offline uncorrectable
sectors alert on level. A counter that is already high when collection starts therefore never alerts, and reallocated sectors
and grown defects do not mark the disk degraded either: **read the dashboard once after the first SMART values arrive.** All
`for` clocks and the growth windows run in Prometheus, which keeps 3 days.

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
