# Plan: a Grafana view for diagnosing Plex

> **Status:** design, not built (2026-12-28). Retire this doc when the dashboard and its collectors are live
> ([README](README.md), *Retiring a finished plan*).

**Goal (owner):** quickly diagnose what might be causing Plex not to work well, as a person on a dashboard or as an agent
querying the same signals.

The Plex container and the NAS VM run outside the cluster and push journal logs and host metrics through Alloy. Their design
is in the private repository (`docs/runbooks/plex.md`). This public doc names no container host: queries select it with
`platform="plex"`, and the NAS with `platform="nas"`.

## Decided with the owner (2026-12-28)

| Topic | Choice |
|---|---|
| Playback data | Title, player app, platform and user are recorded, in the home Prometheus and Loki only. Kept up to a year in Thanos: "ok to start" |
| Host load | Show which guest uses the CPU. Never present host load as Plex load, and do not assume today's guests |
| Failover partners | Always show both hosts of each pair, and make clear which one runs the workload now |
| How playback is collected | A small script on the Plex container reading Plex's session API. No Tautulli, no community exporter |
| Alerts | Blind spots only, no performance alerts |
| Plex log files | Server, scanner and transcoder logs to Loki, debug lines dropped, tokens redacted before sending |
| TV tuner | HDHomeRun, include its signal status |
| GPU | Sample real engine load on the two possible Plex hosts, `vm03` and `vm01` |

## Two traps, for people and agents

1. **The Plex container's CPU, load, disk I/O and temperature series are its Proxmox host's**, covering every guest there,
   a Kubernetes node among them. Over 24 hours its CPU seconds matched the host's in every mode, and `node_load1` was equal
   in 360 of 360 minutes (checked 2026-12-28). **Its own are memory, filesystems and pressure**
   (`node_pressure_*`: 2740 s of CPU waiting in 24 hours, against 4758 s on the host). So pressure says that Plex is short of
   CPU, and nothing collected today says which guest is using it. C3 adds that. Never read host load as Plex load.
2. **Disk health is blind** (checked 2026-12-28): `proxmox_disk_smart_collect_success` is 0 on every disk of every Proxmox
   host, `proxmox_disk_smart_health` is therefore 0 everywhere, and no temperature, SMART attribute or `proxmox_lvm_*`
   series exist. Probable cause: the collector runs from cron, whose `PATH` lacks `/usr/sbin`. Fix it before building the
   disk panels. Until then 0 means "unknown", not "failing".

## What is collected today, and the gaps

| Item | Today (2026-12-28) | Gap | Closed by |
|---|---|---|---|
| NAS CPU, memory, disk I/O, space, NFS server ops | `node_*` | none | |
| Plex container memory, filesystems, `/transcode`, pressure | `node_*` | none | |
| **CPU by guest on each host**, Plex included | host total only | which guest uses it | C3 |
| Plex background work (analysis, scans, commercial skip) | none | everything | C2 |
| Proxmox host CPU, memory, disk I/O, pressure, NIC, temperature | `node_*` | none | |
| NFS latency as Plex sees it | request counts only | no latency | C4 (`mountstats`) |
| ZFS pool state | `node_zfs_zpool_state` | capacity, vdev errors, scrub age | C3 |
| Disk SMART | broken, see above | everything | C1 |
| GPU load | none | everything | C5 |
| Plex up, sessions, transcodes, players | none | everything | C2 |
| TV tuner | none | everything | C2 |
| HA state | HA daemon journal lines | no metric | C3 |
| Replication | error lines in journal | no last-sync age | C3 |
| Backups | task index and `pvescheduler` journal | no last-success age | C3 |
| Plex log files | not shipped | everything | C6 |
| Journal logs, both guests and hosts | Loki, 14 days | none | |
| Alert when a pushing host goes silent | none (`NodeExporterDown` covers cluster nodes only) | alert | H2 |

## Collection work: `home-ops-private`

The owner runs every playbook. Check mode first. Names below are the contract between collectors, panels and rules: if a
builder has to change one, change this doc in the same step.

**Shared:** let the `alloy` role enable the textfile collector on its own (today it is tied to the Proxmox disk metrics
flag). Each collector writes its own `.prom` file atomically, runs from a systemd timer with an explicit `PATH`, and exports
`<prefix>_collector_last_success_timestamp_seconds`.

### C1. Fix the SMART collector

Set `PATH` in `proxmox-disk-metrics.sh.j2`, skip ZFS zvols (`zd*`), fail loudly without `smartctl`. In progress in its own
session since 2026-12-28, not part of the builder's work. Done when `proxmox_disk_smart_collect_success == 1` for every physical disk.

### C2. Plex and tuner collector, on the Plex container

Python or shell, every 30 to 60 seconds, running as the `plex` user. It reads the token from `Preferences.xml` at run time,
sends it only as the `X-Plex-Token` header to `127.0.0.1:32400`, and never prints, writes or logs it, errors included.

| Metric | Labels | Source |
|---|---|---|
| `plex_up` | | `/identity` answers |
| `plex_info` | `version` | `/identity` |
| `plex_session_info` (always 1) | `session`, `user`, `title`, `player`, `platform`, `product`, `location`, `live`, `decision` (`directplay`, `copy`, `transcode`), `video_decision`, `audio_decision`, `hw_decode`, `hw_encode` | `/status/sessions` |
| `plex_session_state` | `session`, `state` (`playing`, `paused`, `buffering`) | same |
| `plex_session_transcode_speed_ratio`, `plex_session_transcode_throttled` | `session` | same, `TranscodeSession` |
| `plex_session_bandwidth_bytes_per_second` | `session` | same |
| `plex_activities` | `type` | `/activities` (scans, analysis, recording) |
| `plex_processes` | `kind` (`transcoder`, `scanner`, `commercial_skip`) | process list |
| `plex_tuner_in_use`, `plex_tuner_signal_strength_ratio`, `plex_tuner_signal_quality_ratio`, `plex_tuner_symbol_quality_ratio` | `tuner` | HDHomeRun `/status.json` |
| `plex_tuner_up` | | same |

- Export zero for `plex_processes` kinds that are not running.
- The script also prints one JSON line to the journal when a session starts, stops, or changes decision or state
  (`event="plex_session"`). That is the playback history, and it catches what a 60 second scrape misses.
- **Verify every field name against a live response before writing the parser.** The session fields above are from the
  API's usual shape, not from this server.
- The tuner address is an inventory variable. The owner gives it a DHCP reservation.

### C3. Proxmox state collector, on every Proxmox host

Textfile, every minute, same pattern as the disk script. Preferred over `prometheus-pve-exporter` because it needs no API
token in the cluster.

| Metric | Labels | Source |
|---|---|---|
| `proxmox_ha_resource_state` | `resource`, `node`, `state` | `ha-manager status` |
| `proxmox_replication_last_sync_timestamp_seconds`, `proxmox_replication_duration_seconds`, `proxmox_replication_fail_count` | `job`, `guest`, `target` | `pvesr status` (source node only) |
| `proxmox_backup_last_timestamp_seconds` | `vmid`, `guest` | newest snapshot per guest on the PBS storage |
| `proxmox_storage_used_bytes`, `proxmox_storage_size_bytes` | `storage` | `pvesm status` (includes the PBS datastore) |
| `proxmox_guest_running` (1 or 0) | `vmid`, `guest`, `type` (`qemu`, `lxc`), `role` (`plex`, `nas`, else empty; from an inventory variable) | `qm list`, `pct list` |
| `proxmox_guest_cpu_seconds_total` (counter) | `vmid`, `guest`, `type` | `usage_usec` in the guest's cgroup `cpu.stat` |
| `proxmox_guest_cpu_waiting_seconds_total` (counter) | same | `some` total in the cgroup's `cpu.pressure` |
| `proxmox_guest_memory_bytes` | same | cgroup `memory.current` |
| `proxmox_zpool_size_bytes`, `proxmox_zpool_allocated_bytes` | `zpool` | `zpool list -Hp` |
| `proxmox_zpool_errors` | `zpool`, `vdev`, `type` (`read`, `write`, `checksum`) | `zpool status` |
| `proxmox_zpool_last_scrub_timestamp_seconds` | `zpool` | `zpool status` |

**Guest metrics must not assume a guest list.** Each run discovers the guests on that host, so a new, moved or removed guest
needs no change here, in the dashboard or in a rule. Expected cgroup paths are `qemu.slice/<vmid>.scope` and `lxc/<vmid>`
under `/sys/fs/cgroup`; confirm them on a host. The `role` label tells the dashboard which host runs Plex and the NAS now.

Every host reports HA and backups, so queries and rules take `max by (...)` over hosts.

### C4. Alloy settings on the two guests

- Plex container: `mountstats` and `systemd` collectors (`plexmediaserver.service`). Keep only the `READ`, `WRITE`,
  `GETATTR`, `ACCESS` and `LOOKUP` operations of `node_mountstats_nfs_operations_*`.
- NAS: `systemd` collector for `nfs-server.service`.

### C5. GPU, on `vm03` and `vm01`

Everything is installed by Ansible, nothing by hand: the `intel-gpu-tools` package, the sampling script, its systemd service
and the textfile output. Put it in the `alloy` role beside the disk collector, behind a variable that is off by default and
set for `vm03` and `vm01` only, so adding a host later is one inventory line. The owner runs the playbook, check mode first.

The service samples `intel_gpu_top -J` and writes `proxmox_gpu_engine_busy_ratio{engine}` and
`proxmox_gpu_frequency_hertz`. Check the JSON it really emits first.

**Not on other hosts.** The metric is only useful where Plex can run. `vm05` and `vm06` are not candidates: `vm06`'s video
hardware cannot convert HEVC, `vm05`'s is a generation older than the current pair's and that host is short of memory, and
running Plex beside the NAS would let one host failure take both. Revisit if a host gets newer hardware or joins the Plex
pair.

### C6. Plex logs and redaction, on the Plex container

- Tail `Plex Media Server.log`, `Plex Media Scanner.log` and `Plex Transcoder Statistics.log` as
  `{job="plex", file_kind=...}`. Keep labels low-cardinality: `level` only.
- Grant read access to the `Logs` directory alone (ACL). **Do not add `alloy` to the `plex` group** without checking that
  this does not also expose `Preferences.xml`.
- Drop ` DEBUG - ` lines.
- **Redact before `loki.write`, for these files and for the journal stream of the Plex container** (Plex's own output is
  already in the journal). In a `loki.process` block, replace the value captured by
  `(?i)(?:x-plex-token|access_?token|auth_?token|transienttoken|[?&]token)(?:=|%3D|:\s*|":")([A-Za-z0-9._-]+)`
  with `<redacted>`, and the same for `claim-` tokens. Then drop any line in which a token name is still followed by eight
  or more token characters.
- Prove it in a throwaway Alloy container with made-up tokens in every shape above, before it touches the host. After
  apply, check by **count only** (`count_over_time`), never by printing matches.
- Make the block conditional on a variable, so other hosts' rendered config does not change.

## Dashboard: `home-ops-hiro`

### H1. `grafana-dashboard-plex.yaml`

One dashboard, uid `plex`, default range 6 hours, datasources `thanos` and `loki`. Top to bottom, so the first screen says
where to look:

| Row | Panels |
|---|---|
| **1. Where and whether** (stats, colored) | **Plex runs on: host · NAS runs on: host**, amber when the NAS is off its usual `vm06` · Plex answering · streams now, split direct / hardware / software · sessions buffering · `/transcode` used % · media mounts present · Plex CPU pressure · busiest guest on the Plex host · GPU video busy · NAS answering and NFS read latency · replication age · oldest backup age · disks and pools healthy · firing alerts |
| **2. Playing now** | Table: title, user, player, platform, decision, video and audio decision, GPU decode and encode, speed, throttled, state, bandwidth, live · streams over time by decision and by platform · playback history from the journal events |
| **3. Plex container** | Its own CPU use (`proxmox_guest_cpu_seconds_total`) and pressure · memory (the RAM disk counts inside it) · `/transcode` over time · data volume free · service state · background activities and process counts · Plex network throughput |
| **4. Plex hosts: `vm03` and `vm01`, side by side** | Header per host: "Plex is here" or "standby" · **CPU cores used, stacked by guest, plus "host itself"** (host total minus the guests: ZFS, replication, backups), with the core count as a line · CPU waiting by guest · memory by guest and free · load, labelled "whole host" · GPU engine busy and clock · disk latency, NIC throughput and errors, temperature |
| **5. NAS and NFS** | NFS latency and retransmits from the client · server ops · NAS CPU, memory, disk latency and busy % · space per media filesystem |
| **6. NAS hosts: `vm06` and `vm05`, side by side** | Header per host: "NAS is here" or "standby" · the same panels as row 4, without the GPU · media pool state and per-disk latency on each, since the standby holds the replica |
| **7. Disk and pool health** | SMART table (host, disk, health, temperature, pending, reallocated) · pool state, capacity, errors, scrub age |
| **8. Resilience** | **Placement over time** (state timeline per workload, so a move lines up with a symptom) · HA state · replication age, duration, failures · backup age per guest · PBS datastore used · which guests are running |
| **9. TV tuner** | Tuners in use · signal strength, quality and symbol quality |
| **10. Logs** | Plex errors and warnings · kernel and journal errors from the two guests and their hosts · NFS, ZFS, HA and SMART messages |

**Failover pairs are fixed in the dashboard; the active host is read live.** Plex: `vm03` and `vm01`. NAS: `vm06` and `vm05`.
Both hosts of a pair sit side by side with the same panels and scales, so nothing moves or goes blank after a failover, and
the partner's room to take over is visible beforehand. Placement comes from `proxmox_guest_running{role="plex"} == 1`. Until
Plex has its partner (migration Phase 7), `vm01` is shown as "no failover yet". A change of pair is a dashboard edit; a change
of guests is not.

No hostname of the Plex container appears in the manifest: select `platform="plex"`, and use `role` for placement.

### H2. `prometheusrule-plex.yaml`

All `severity: warning`. Names start with `Host`, so each keeps its own Telegram message. Proxmox already sends its own
notification when a replication or backup job **fails**; the two staleness rules catch the job that silently never runs.

| Alert | Condition | For |
|---|---|---|
| `HostPushMetricsMissing` | `count by (host) (present_over_time(node_uname_info{platform=~"plex\|nas\|proxmox"}[2d])) unless count by (host) (node_uname_info{platform=~"plex\|nas\|proxmox"})` | 10m |
| `HostPlexDown` | `plex_up == 0` | 5m |
| `HostPlexCollectorStale` | `time() - plex_collector_last_success_timestamp_seconds > 600`, or `absent(plex_up)` | 10m |
| `HostPlexMediaMountMissing` | any of the three media mountpoints absent on `platform="plex"`, or `node_filesystem_device_error == 1` | 10m |
| `HostZfsPoolNotOnline` | `node_zfs_zpool_state{state!="online"} == 1` | 5m |
| `HostDiskSmartFailing` | health 0 while collect success 1, or pending or reallocated sectors rose over 24h | 30m |
| `HostDiskSmartMetricsMissing` | `proxmox_disk_smart_collect_success == 0` | 1h |
| `HostReplicationStale` | last sync older than 1h, or `proxmox_replication_fail_count >= 3` | 15m |
| `HostBackupStale` | `max by (vmid) (proxmox_backup_last_timestamp_seconds)` older than 36h | 30m |

The recording space alert already exists (`HostNasRecordingSpaceLow`). Test with promtool as in
[runbook-alert-rule-testing](runbook-alert-rule-testing.md).

## Diagnosis guide (for agents and people)

Thresholds are starting values, not measured. Revisit after two weeks of data.

| Symptom | Look at | Bad when | Likely cause |
|---|---|---|---|
| Stutters, buffering | `plex_session_state{state="buffering"}`, then speed | speed < 1 and not throttled | server cannot keep up: go to the next three rows |
| | `plex_session_info{decision="transcode", hw_encode="false"}` | present | software transcode: GPU not used |
| | `rate(node_pressure_cpu_waiting_seconds_total{platform="plex"}[5m])` | > 0.5 | Plex is waiting for CPU. This does not say who has it: next row |
| | CPU by guest on Plex's host (query below) | Plex on top | Plex's own work: check `plex_activities`, `plex_processes`, software transcodes |
| | same | another guest, or the host itself, on top | a neighbour: move or limit it; Plex settings will not help |
| | `proxmox_gpu_engine_busy_ratio` | > 0.9 | GPU saturated |
| Buffering on direct play | NFS read latency, NAS disk latency | > 50 ms sustained | NAS disks busy (shingled disks, replication, recording) or network |
| Live TV stops or fails | `node_filesystem_avail_bytes{platform="plex", mountpoint="/transcode"}` | < 20% free | RAM disk full |
| | `plex_tuner_signal_quality_ratio`, `plex_tuner_symbol_quality_ratio` | symbol < 1, quality < 0.6 | reception |
| Recording fails | NAS `/srv/media-big` free | < 50 GiB | disk full |
| Slow to start | `decision`, `product`, `platform` | transcode where direct play was expected | player app setting |
| Library or files missing | mounts, `nfs-server.service`, `{platform="nas"} \|= "nfs"` | mount absent | NAS down or moved |
| Plex hangs | `HostPlexMediaMountMissing`, HA state, journal "not responding" | | NAS unreachable; mounts are hard on purpose |
| Everything fine but one player | sessions by `platform` | only that platform | client or its network |

Where Plex and the NAS run now:

```promql
proxmox_guest_running{role=~"plex|nas"} == 1
```

CPU cores used by each guest on the host that runs Plex now:

```promql
sort_desc(
  sum by (host, guest) (rate(proxmox_guest_cpu_seconds_total[5m]))
  and on (host) (proxmox_guest_running{role="plex"} == 1)
)
```

The host itself (compare with the guests above):

```promql
sum by (host) (rate(node_cpu_seconds_total{platform="proxmox", mode!~"idle|iowait|guest|guest_nice"}[5m]))
- sum by (host) (rate(proxmox_guest_cpu_seconds_total[5m]))
```

NFS latency:

```promql
sum by (export) (rate(node_mountstats_nfs_operations_request_time_seconds_total{platform="plex", operation="READ"}[5m]))
/ sum by (export) (rate(node_mountstats_nfs_operations_requests_total{platform="plex", operation="READ"}[5m]))
```

Logs:

```logql
{job="plex"} |~ " (ERROR|WARN) - "
{platform="plex", job="systemd-journal"} |= `"event": "plex_session"` | json
{platform=~"plex|nas|proxmox", job="systemd-journal", priority=~"emerg|alert|crit|error"}
```

## Order

1. C1 (independent, do first).
2. C2, C4, C6: one private PR, the Plex view.
3. C3, C5: one private PR, the host view.
4. H1 and H2: one public PR, only after the metrics above exist in Prometheus. A rule written against a metric that does
   not exist yet looks healthy.
5. Play something (direct, hardware transcode, Live TV) and check each row shows it. Check the logs for unredacted tokens
   by count.
6. Retire this doc.

## Open items

- Prometheus remote write and Loki accept unauthenticated pushes on the LAN; playback data travels the same way.
- HDHomeRun model and address, and whether it serves `/status.json`.
- Seen in passing, not part of this work: the NAS backup logs `unable to freeze guest fs`, so it is not taken with the
  filesystem frozen.
