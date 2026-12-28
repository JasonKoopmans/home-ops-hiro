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
| Playback data | Title, player app, platform and user are recorded, in the home Prometheus and Loki only |
| How playback is collected | A small script on the Plex container reading Plex's session API. No Tautulli, no community exporter |
| Alerts | Blind spots only, no performance alerts |
| Plex log files | Server, scanner and transcoder logs to Loki, debug lines dropped, tokens redacted before sending |
| TV tuner | HDHomeRun, include its signal status |
| GPU | Sample real engine load on the two possible Plex hosts, `vm03` and `vm01` |

## Two traps, for people and agents

1. **The Plex container's CPU, load, pressure, disk I/O and temperature series are its Proxmox host's** (`vm03`). Its
   `node_load1` equalled `vm03`'s in 360 of 360 minutes (checked 2026-12-28). Only memory and filesystems are the
   container's own. A high "Plex load" can be any guest on that host.
2. **Disk health is blind** (checked 2026-12-28): `proxmox_disk_smart_collect_success` is 0 on every disk of every Proxmox
   host, `proxmox_disk_smart_health` is therefore 0 everywhere, and no temperature, SMART attribute or `proxmox_lvm_*`
   series exist. Probable cause: the collector runs from cron, whose `PATH` lacks `/usr/sbin`. Fix it before building the
   disk panels. Until then 0 means "unknown", not "failing".

## What is collected today, and the gaps

| Item | Today (2026-12-28) | Gap | Closed by |
|---|---|---|---|
| NAS CPU, memory, disk I/O, space, NFS server ops | `node_*` | none | |
| Plex container memory, filesystems, `/transcode` | `node_*` | CPU by process | C2 (process counts) |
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

Set `PATH` in `proxmox-disk-metrics.sh.j2`, skip ZFS zvols (`zd*`), fail loudly without `smartctl`. Proposed as its own
session on 2026-12-28. Done when `proxmox_disk_smart_collect_success == 1` for every physical disk.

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
| `proxmox_guest_running` | `vmid`, `guest` | `qm list`, `pct list` |
| `proxmox_zpool_size_bytes`, `proxmox_zpool_allocated_bytes` | `zpool` | `zpool list -Hp` |
| `proxmox_zpool_errors` | `zpool`, `vdev`, `type` (`read`, `write`, `checksum`) | `zpool status` |
| `proxmox_zpool_last_scrub_timestamp_seconds` | `zpool` | `zpool status` |

Every host reports HA and backups, so queries and rules take `max by (...)` over hosts.

### C4. Alloy settings on the two guests

- Plex container: `mountstats` and `systemd` collectors (`plexmediaserver.service`). Keep only the `READ`, `WRITE`,
  `GETATTR`, `ACCESS` and `LOOKUP` operations of `node_mountstats_nfs_operations_*`.
- NAS: `systemd` collector for `nfs-server.service`.

### C5. GPU, on `vm03` and `vm01`

Install `intel-gpu-tools`; a service samples `intel_gpu_top -J` and writes
`proxmox_gpu_engine_busy_ratio{engine}` and `proxmox_gpu_frequency_hertz`. Check the JSON it really emits first.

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
| **1. Verdict** (stats, colored) | Plex answering · streams now, split direct / hardware / software · sessions buffering · `/transcode` used % · media mounts present · Plex host CPU pressure · GPU video busy · NAS answering and NFS read latency · replication age · oldest backup age · disks and pools healthy · firing alerts |
| **2. Playing now** | Table: title, user, player, platform, decision, video and audio decision, GPU decode and encode, speed, throttled, state, bandwidth, live · streams over time by decision and by platform · playback history from the journal events |
| **3. Plex container** | Memory (the RAM disk counts inside it) · `/transcode` over time · data volume free · service state · background activities and process counts · Plex network throughput |
| **4. GPU and Plex host** | GPU engine busy and clock · `vm03` CPU, load against core count, pressure (CPU, I/O, memory), disk latency, NIC throughput and errors, temperature |
| **5. NAS and NFS** | NFS latency and retransmits from the client · server ops · NAS CPU, memory, disk latency and busy % · space per media filesystem |
| **6. Storage hosts** | `vm05`, `vm06`: CPU and I/O pressure, memory, per-disk latency, network |
| **7. Disk and pool health** | SMART table (host, disk, health, temperature, pending, reallocated) · pool state, capacity, errors, scrub age |
| **8. Resilience** | HA state and the node the NAS runs on · replication age, duration, failures · backup age per guest · PBS datastore used · which guests are running |
| **9. TV tuner** | Tuners in use · signal strength, quality and symbol quality |
| **10. Logs** | Plex errors and warnings · kernel and journal errors from the two guests and their hosts · NFS, ZFS, HA and SMART messages |

No hostname of the Plex container appears in the manifest: select `platform="plex"`.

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
| | `rate(node_pressure_cpu_waiting_seconds_total{platform="plex"}[5m])` | > 0.5 | host CPU contention (analysis, commercial skip, another guest) |
| | `proxmox_gpu_engine_busy_ratio` | > 0.9 | GPU saturated |
| Buffering on direct play | NFS read latency, NAS disk latency | > 50 ms sustained | NAS disks busy (shingled disks, replication, recording) or network |
| Live TV stops or fails | `node_filesystem_avail_bytes{platform="plex", mountpoint="/transcode"}` | < 20% free | RAM disk full |
| | `plex_tuner_signal_quality_ratio`, `plex_tuner_symbol_quality_ratio` | symbol < 1, quality < 0.6 | reception |
| Recording fails | NAS `/srv/media-big` free | < 50 GiB | disk full |
| Slow to start | `decision`, `product`, `platform` | transcode where direct play was expected | player app setting |
| Library or files missing | mounts, `nfs-server.service`, `{platform="nas"} \|= "nfs"` | mount absent | NAS down or moved |
| Plex hangs | `HostPlexMediaMountMissing`, HA state, journal "not responding" | | NAS unreachable; mounts are hard on purpose |
| Everything fine but one player | sessions by `platform` | only that platform | client or its network |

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

- **Titles and users stay in Thanos for up to a year** (1 hour resolution after 90 days). The journal history lasts 14 days.
  If a year is too long, drop `title` and `user` from metrics and take the table from Loki.
- Prometheus remote write and Loki accept unauthenticated pushes on the LAN; playback data travels the same way.
- HDHomeRun model and address, and whether it serves `/status.json`.
- Seen in passing, not part of this work: the NAS backup logs `unable to freeze guest fs`, so it is not taken with the
  filesystem frozen.
