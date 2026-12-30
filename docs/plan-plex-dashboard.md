# Plan: a Grafana view for diagnosing Plex

> **Status:** stage 1 built and merged (2026-12-28), playback test passed (2026-12-29). Stage 2 is built: Proxmox hosts, GPU
> figures, the download test and the download queue (2026-12-30). Downloads moved off `/transcode` to their own folder. Left: finish testing it, then
> revisit thresholds. Retire this doc when the dashboard and its collectors are live ([README](README.md), *Retiring a finished plan*).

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
| Plex log files | Server and scanner logs to Loki, debug lines dropped, tokens redacted before sending. The transcoder file is left out: it is XML and may hold user and device details, and the collector records the same facts |
| TV tuner | HDHomeRun, include its signal status |
| Builder's access | SSH to the Plex container and the NAS **while this plan is being implemented, not after**: read-only checks, and test runs of the unreleased collector as the `plex` user, which reads the Plex token in memory. No other host |
| Disks | One simple state per disk here: healthy, degraded, failing, or unknown. The definition, the detail and every disk alert belong to the *Storage health* dashboard for all drives, designed in its own session. This replaces the disk alerts first planned here |
| "Host gone silent" alert | All Proxmox hosts, the Plex container and the NAS |
| When | During the migration soak (to 2027-01-10): the work restarts only Alloy. Still needs the owner's separate go |
| GPU | Sample real engine load on the two possible Plex hosts, `vm03` and `vm01` |

## Two traps, for people and agents

1. **The Plex container's CPU, load, disk I/O and temperature series are its Proxmox host's**, covering every guest there,
   a Kubernetes node among them. Over 24 hours its CPU seconds matched the host's in every mode, and `node_load1` was equal
   in 360 of 360 minutes (checked 2026-12-28). **Its own are memory, filesystems and pressure**
   (`node_pressure_*`: 2740 s of CPU waiting in 24 hours, against 4758 s on the host). So pressure says that Plex is short of
   CPU, and nothing collected today says which guest is using it. C3 adds that. Never read host load as Plex load.
2. **Disk health was blind when this was designed** and is fixed: 28 disks report SMART data and the two USB virtual disks
   never can (checked 2026-12-28). Disk state comes from *Storage health* (below).

## What was collected before stage 1, and the gaps

The design's starting point. Stage 1 has closed the gaps marked C1, C2, C4, C6 and H2.

| Item | Today (2026-12-28) | Gap | Closed by |
|---|---|---|---|
| NAS CPU, memory, disk I/O, space, NFS server ops | `node_*` | none | |
| Plex container memory, filesystems, `/transcode`, pressure | `node_*` | none | |
| **CPU by guest on each host**, Plex included | host total only | which guest uses it | C3 |
| Plex background work (analysis, scans, commercial skip) | none | everything | C2 |
| Proxmox host CPU, memory, disk I/O, pressure, NIC, temperature | `node_*` | none | |
| NFS latency as Plex sees it | request counts only | no latency | C4 (`mountstats`) |
| ZFS pool state | `node_zfs_zpool_state` | capacity, vdev errors, scrub age | C3 collects, *Storage health* shows |
| Disk SMART | broken at design time, fixed since | none | C1 |
| GPU load | none | everything | C5 |
| Plex up, sessions, transcodes, players | none | everything | C2 |
| TV tuner | none | everything | C2 |
| HA state | HA daemon journal lines | no metric | C3 |
| Replication | error lines in journal | no last-sync age | C3 |
| Backups | task index and `pvescheduler` journal | no last-success age | C3 |
| Plex log files | not shipped | everything | C6 |
| Journal logs, both guests and hosts | Loki, 14 days | none | |
| Alert when a pushing host goes silent | none (`NodeExporterDown` covers cluster nodes only) | alert | H2 |

## Stage 1 as built: what differs from the design

Checked 2026-12-28.

| Topic | As built |
|---|---|
| Session field names | Matched real captures of a direct play, a transcode and Live TV (Plex 1.43.6) |
| `plex_collector_last_success_timestamp_seconds` | Stays fresh when Plex itself is down (`HostPlexDown` says that). Goes stale when Plex answers but the sessions or activities request fails, for example a refused token |
| `video_decision`, `audio_decision` | Empty when the item has no such stream |
| Bad input | One malformed session is skipped, the others are still reported |
| Stop events | `duration_seconds` leaves out time when Plex could not be asked |
| Ansible variables | `alloy_plex_metrics_enabled`, `alloy_plex_tuner_address`, `alloy_textfile_enabled`, `alloy_plex_logs_directory`, `alloy_mountstats_operations_keep` |
| NFS counters | Two exports of one NAS filesystem share one set of counters on the client. Per-export ratios are right; sums over exports count twice |
| Rate windows | Panels use a fixed `[5m]`: samples arrive once a minute, and Grafana's `$__rate_interval` came out too short and drew nothing |
| Row 1 | Busiest guest, GPU, replication age and backup age wait for C3 and C5 |
| Placement | Read from the host's network device for the guest (`veth115i0` for Plex, `tap114i0` for the NFS VM), so it needs no C3. Replaced in stage 2 (*Stage 2 as built*) |
| Names | The dashboard calls the NAS "NFS storage", row titles have no numbers, and row 1 shows the storage VM's CPU and memory pressure and memory use |
| Disks in rows 1 and 7 | USB virtual disks are left out: they cannot report SMART data |
| Firing alerts | Disk and pool alerts count only for `vm01`, `vm03`, `vm05` and `vm06` |
| Layout | Row 1 stats are coloured only when something is wrong, and firing alerts are a list, not a count. The per-session graphs, row 7 and row 10 start collapsed |
| Row 3 | Plex's own CPU use waits for C3 |
| Row 7 | Built in stage 1: its metric already existed. Rows 4, 6 and 8 wait for C3 |
| Rule tests | `python3 scripts/plex-rules.test.py --mutate` |

## Stage 2 as built: what differs from the design

Checked 2026-12-29. The owner started stage 2 that day: Proxmox hosts first, then a small GPU addition to the Plex collector,
then a test of Plex downloads, then panels and alerts.

| Topic | As built |
|---|---|
| Proxmox fields | Written against real output of two hosts. Replication jobs carry `id`, `guest`, `target`, `last_sync`, `duration`, `fail_count` |
| `proxmox_state_collector_last_success_timestamp_seconds` | Goes stale when guests, HA, replication or storage cannot be read. A backup-server or `zpool` failure does not: one outage would alert on every host |
| Backup times | Kept through a backup-server outage, so their age still grows |
| Slow sources | Dropped once older than 15 minutes, never repeated as current |
| Placement | Read from `proxmox_guest_running{role=...}`. The guest-number map lives in the private inventory, so a new number needs no dashboard edit |
| `HostBackupStale` | Running guests only: a stopped guest keeps its old backups and would fire forever |
| `HostPlexDataDiskLow` | New: under 10 GiB free for Plex data for 15 minutes. No existing rule covered it (`NodeFilesystem*` see cluster nodes only) |
| Dashboard | NFS storage hosts and resilience rows start collapsed |
| GPU (replaces C5) | No `intel-gpu-tools`, no new service, nothing on the hosts: the Plex collector reads the i915 sleep counter and the engine times of its own transcoders. Exported as `plex_gpu_idle_seconds_total{card}` and `plex_gpu_engine_busy_seconds_total{engine}`. Live since 2026-12-29. They come from the Plex container, so they sit in the *Plex container* row, not per Proxmox host |
| Pool scrubs | `zpool status` showed no scrub line on the pools read while building, so the scrub metric is absent for them |

## Collection work: `home-ops-private`

Names below are the contract between collectors, panels and rules: if a builder has to change one, change this doc in the
same step.

### Working rules for the builder

- Own git worktree per repository, from `origin/main`. Never edit a main checkout. The `alloy` role is shared with other open
  work (a Renovate Alloy bump, the SMART fix), so rebase before each PR.
- **The owner runs every playbook and merges every PR.** Hand over one check-mode line, then one apply line, naming the machine
  they are typed on. `alloy_loki.yml` without `--limit` touches every host, and `task dry-run` / `task apply` take no limit, so
  use `ansible-playbook playbooks/alloy_loki.yml --limit plex_servers,nas_servers` (add `--check --diff`), and
  `task proxmox:dry-run LIMIT=<host>` / `task proxmox:apply LIMIT=<host>` for the Proxmox hosts, one host first.
- The Plex container and the NAS answer SSH from the owner's Mac; the Proxmox nodes do not. Anything needed from a node goes
  to the owner as one command to paste (*Fixtures*, below).
- Private repo CI runs only `yamllint` and `ansible-lint`. Collectors therefore need their own offline tests against saved
  fixtures, run before each PR.
- Stop and ask only for: a needed change to the contract that alters what the owner sees, a token found anywhere it should not
  be, a check-mode diff that touches something not in this plan, or a failed apply.

### Shared collector pattern

| Point | Rule |
|---|---|
| Where | `roles/alloy`, one task file per collector beside `disk_metrics.yml`: `plex_metrics.yml`, `proxmox_state.yml`, `gpu_metrics.yml`. One flag each in `defaults/main.yml`, off by default, set in group or host vars |
| Language | Python 3 standard library only (3.13 is on the Plex container; no `jq` there) |
| Runs as | A long-running systemd service with `Restart=always`, not a timer: it has to remember the previous sessions. Explicit `PATH` including `/usr/sbin` |
| Output | Write a temporary file in the same folder, then rename. `ExecStopPost` removes the `.prom` file, so a dead collector leaves no stale "all is well" |
| Health | `plex_` and `proxmox_state_` + `collector_last_success_timestamp_seconds`. The GPU figures come from the Plex collector |
| Failure | One failing source must not blank the others: skip its metrics, keep the rest, log once per change of state |
| Textfile folder | The template enables `textfile` only with the Proxmox disk flag today: give it its own flag. The default folder sits under `/var/lib/alloy`, which is `0700 alloy`, so the `plex` user cannot write there. On the Plex container use `/var/lib/plex-metrics`, owner `plex`, group `alloy`, mode `2750`, service `UMask=0027` |
| Undo | Flag off, re-run, then `systemctl disable --now` the service. Nothing here changes Plex, the NAS or a guest |

### Fixtures to collect first

Save them, cleaned, as test data in the private repo. The owner pastes the node commands on the Plex host and on the NAS host:

```bash
N=$(hostname); for c in "pvesh get /nodes/$N/replication" "pvesh get /cluster/ha/status/current" "pvesh get /cluster/resources --type vm" "pvesh get /nodes/$N/storage"; do echo "## $c"; $c --output-format json; echo; done; for f in $(ls -d /sys/fs/cgroup/qemu.slice/*.scope /sys/fs/cgroup/lxc/[0-9]*); do echo "## $f"; head -1 $f/cpu.stat $f/cpu.pressure $f/memory.current; done; for b in $(pvesm status --content backup | awk '$2=="pbs"{print $1}'); do echo "## backups $b"; pvesh get /nodes/$N/storage/$b/content --content backup --output-format json; echo; done; zpool list -Hp; zpool status -p; ls -l /dev/dri; apt-cache policy intel-gpu-tools
```

Plex session fixtures (one direct play, one hardware transcode, one Live TV) need the token, which stays on the container: a
script there reads it, saves the response with user names and addresses replaced, and prints no header. The owner allowed this for the length of the build.

### C1. Fix the SMART collector

Set `PATH` in `proxmox-disk-metrics.sh.j2`, skip ZFS zvols (`zd*`), fail loudly without `smartctl`. Built in its own session, not part of the
builder's work. Met (checked 2026-12-28): `proxmox_disk_smart_collect_success == 1` for every disk except the two USB
virtual disks on `vm01`.

### C2. Plex and tuner collector, on the Plex container

Poll Plex every 15 seconds and the tuner every 30, running as the `plex` user. It reads the token from `Preferences.xml`
(`0600 plex`) at run time, sends it only as the `X-Plex-Token` header to `127.0.0.1:32400` with
`Accept: application/json`, and never prints, writes or logs it, errors included: catch exceptions and log only their type.

| Metric | Labels | Source |
|---|---|---|
| `plex_up` | | `/identity` answers within 5 s (no token needed) |
| `plex_info` | `version` | `/identity` |
| `plex_session_info` (always 1) | `session`, `user`, `title`, `player`, `player_platform`, `product`, `location`, `live`, `decision`, `video_decision`, `audio_decision`, `hw_decode`, `hw_encode` | `/status/sessions` |
| `plex_session_state` (1 for the current state, 0 for the others) | `session`, `state` (`playing`, `paused`, `buffering`) | same |
| `plex_session_transcode_speed_ratio`, `plex_session_transcode_throttled` | `session` | same, `TranscodeSession` |
| `plex_session_bandwidth_bytes_per_second` | `session` | same (Plex reports kbit/s) |
| `plex_activities` | `type` | `/activities` (scans, analysis, recording) |
| `plex_processes` | `kind` (`transcoder`, `scanner`, `commercial_skip`, `fingerprinter`) | `/proc/*/exe` name: `Plex Transcoder`, `Plex Media Scanner`, `Plex Commercial Skipper`, `Plex Media Fingerprinter` |
| `plex_tuner_up` | | HDHomeRun `/status.json` answers |
| `plex_tuner_in_use`, `plex_tuner_signal_strength_ratio`, `plex_tuner_signal_quality_ratio`, `plex_tuner_symbol_quality_ratio` | `tuner` | `/status.json` |

Label rules, so panels and queries can rely on them:

- **Never use `platform`, `host`, `env`, `cluster`, `job` or `instance` as a collector's own label**: Alloy sets those on every
  series and would overwrite or rename them. Hence `player_platform` here and `replication_job` in C3.
- `session` is the short `sessionKey`. `title` is `Show - S01E02 - Episode`, or the film or channel title, cut at 100 characters.
- `decision`: `directplay` when there is no `TranscodeSession`; `copy` when its video and audio are both `copy`; else
  `transcode`. `video_decision` and `audio_decision` carry the parts (`directplay`, `copy`, `transcode`), since converting
  only the audio is cheap and must not look like a video transcode.
- `hw_decode` and `hw_encode` are `"true"` when `transcodeHwDecoding` / `transcodeHwEncoding` is present and not empty, else
  `"false"`. `live` and `throttled` follow the same `"true"`/`"false"` and 1/0 forms.
- Export 0 for `plex_processes` kinds that are not running, and for `plex_activities` types seen since the service started.
- **The session field names are from general knowledge of the API.** Check them against the fixtures before writing the parser.
- The tuner is an HDHR4-2US with two tuners and does serve `/status.json` (checked 2026-12-28). An idle tuner returns only
  `Resource`: export `in_use 0` and no signal series. In use it should add `SignalStrengthPercent`, `SignalQualityPercent` and
  `SymbolQualityPercent`; confirm with Live TV playing. Its `/discover.json` contains `DeviceAuth`: do not read or log it. The
  address is an inventory variable (a separate session is setting up the tuner in Ansible; reuse its variable if it lands).

**Playback history.** On start, stop, or a change of decision or state, print one JSON line to the journal: `event`
(`plex_session`), `type` (`start`, `stop`, `change`), the labels above, `state`, and on stop `duration_seconds`. After a restart
of the collector, sessions already playing get `type="resume"`.

### C3. Proxmox state collector, on every Proxmox host

Two loops in one service: cgroup counters and guest state every 30 seconds, everything that calls `pvesh` or PBS every 5
minutes, because those commands are slow. Use `pvesh ... --output-format json`, never the text tables. Preferred over
`prometheus-pve-exporter` because it needs no API token in the cluster.

| Metric | Labels | Source |
|---|---|---|
| `proxmox_ha_resource_state` | `resource`, `node`, `state` | `/cluster/ha/status/current` |
| `proxmox_replication_last_sync_timestamp_seconds`, `proxmox_replication_duration_seconds`, `proxmox_replication_fail_count` | `replication_job`, `guest`, `target` | `/nodes/<node>/replication` (source node only) |
| `proxmox_backup_last_timestamp_seconds` | `vmid`, `guest` | newest `ctime` per `vmid` in `/nodes/<node>/storage/<pbs storage>/content --content backup` |
| `proxmox_storage_used_bytes`, `proxmox_storage_size_bytes` | `storage` | `/nodes/<node>/storage` (includes the PBS datastore) |
| `proxmox_guest_running` (1 or 0) | `vmid`, `guest`, `type` (`qemu`, `lxc`), `role` (`plex`, `nas`, else empty; from an inventory map of VMID to role) | `/cluster/resources --type vm`, this node only |
| `proxmox_guest_cpu_seconds_total` (counter) | `vmid`, `guest`, `type` | `usage_usec` in the guest's cgroup `cpu.stat` |
| `proxmox_guest_cpu_waiting_seconds_total` (counter) | same | `some` total in the cgroup's `cpu.pressure` |
| `proxmox_guest_memory_bytes` | same | cgroup `memory.current`. For a container, `inactive_file` and `active_file` are taken off (*Hosts outside the cluster* in [gotchas-observability](gotchas-observability.md)) |
| `proxmox_zpool_size_bytes`, `proxmox_zpool_allocated_bytes` | `zpool` | `zpool list -Hp` |
| `proxmox_zpool_errors` | `zpool`, `vdev`, `type` (`read`, `write`, `checksum`) | `zpool status` |
| `proxmox_zpool_last_scrub_timestamp_seconds` | `zpool` | `zpool status` |

**Guest metrics must not assume a guest list.** Each run discovers the guests on that host, so a new, moved or removed guest
needs no change here, in the dashboard or in a rule. Expected cgroup paths are `qemu.slice/<vmid>.scope` and `lxc/<vmid>`
under `/sys/fs/cgroup`; the fixtures confirm them. The `role` label tells the dashboard which host runs Plex and the NAS now.

Every host reports HA and backups, and replication moves to the other host after a failover, so queries and rules take
`max by (...)` over hosts.

### C4. Alloy settings on the two guests

- Plex container: `mountstats` and `systemd` collectors (`plexmediaserver.service`). Keep only the `READ`, `WRITE`,
  `GETATTR`, `ACCESS` and `LOOKUP` operations of `node_mountstats_nfs_operations_*` (a conditional `prometheus.relabel` rule).
  `/proc/self/mountstats` does show the three mounts inside the container (checked 2026-12-28).
- NAS: `systemd` collector for `nfs-server.service`.
- `alloy_extra_unix_collectors` and `alloy_systemd_unit_include` already exist in the role. The unit regex must match the whole
  name, `.service` included, or nothing matches and no error is reported.

### C5. GPU, on `vm03` and `vm01`

**Replaced (2026-12-29):** see *Stage 2 as built*. The text below is the original design, kept until the replacement is live.

Everything is installed by Ansible, nothing by hand: the `intel-gpu-tools` package, the sampling script, its systemd service
and the textfile output. Put it in the `alloy` role beside the disk collector, behind a variable that is off by default and
set for `vm03` and `vm01` only, so adding a host later is one inventory line. The owner runs the playbook, check mode first.

The service samples `intel_gpu_top -J` and writes `proxmox_gpu_engine_busy_ratio{engine}` and
`proxmox_gpu_frequency_hertz`. The tool is not installed yet, so no sample of its output exists, and it writes a stream rather
than one JSON document. So the first apply on `vm03` installs only the package; the owner then pastes the output of
`timeout 4 intel_gpu_top -J -s 1000`, taken while something is transcoding; the parser is written against that.

**Not on other hosts.** The metric is only useful where Plex can run. `vm05` and `vm06` are not candidates: `vm06`'s video
hardware cannot convert HEVC, `vm05`'s is a generation older than the current pair's and that host is short of memory, and
running Plex beside the NAS would let one host failure take both. Revisit if a host gets newer hardware or joins the Plex
pair.

### C6. Plex logs and redaction, on the Plex container

Facts from the container (checked 2026-12-28):

- There is no `Plex Media Scanner.log`; there is one file per task (`... Scanner Credits.log`, `... Analysis.log` and so on), each
  with rotated `.1.log` to `.5.log` copies that must be excluded.
- `Logs` and its files are world-readable and `alloy` can read them; `Preferences.xml` is `0600` and `alloy` cannot. **No ACL or
  group change is needed.**
- Lines look like `Dec 28, 2026 13:07:39.063 [id] LEVEL - text`, one line each. Use the time of arrival; do not parse the
  timestamp.
- Of about 220,000 server log lines on disk, 97,000 were debug and **118,564 were one warning, `Low disk space`**. It is real: a long Live TV
  session fills the RAM disk, and `/transcode` had under 5% free for 252 minutes in two days. The gauge already records that, so
  the repeated line is dropped.
- Plex masks most tokens itself, but not all: 69 unmasked values were found, all in debug lines.
- `Plex Transcoder Statistics.log` is multi-line XML session reports, not log lines. Left out (decided).

This block was run in Alloy v1.20.1 with 15 made-up token shapes, a debug line, a low-disk line and a rotated file: every
token was redacted, the last three were not sent, and ordinary lines passed (2026-12-28). Keep those cases as the test.

```alloy
local.file_match "plex" {
  path_targets = [{
    "__path__"         = "<logs folder>/Plex Media S*.log",
    "__path_exclude__" = "<logs folder>/Plex Media S*.[0-9].log",
    "job"              = "plex",
  }]
}

loki.process "plex" {
  forward_to = [loki.write.default.receiver]

  stage.drop {
    expression          = "\\] (DEBUG|VERBOSE) - "
    drop_counter_reason = "plex_debug"
  }
  stage.drop {
    expression          = "Low disk space: "
    drop_counter_reason = "plex_low_disk"
  }
  stage.replace {
    expression = "(?i)(?:token|claim)[a-z]{0,2}[\"']?\\s*(?:=|:|%3D|%253D|\\()\\s*[\"']?([A-Za-z0-9._~+/-]{6,})"
    replace    = "<redacted>"
  }
  stage.replace {
    expression = "(claim-[A-Za-z0-9_-]{6,})"
    replace    = "<redacted>"
  }
  // Fail closed: anything that still looks like a token is not sent.
  stage.drop {
    expression          = "(?i)(?:token|claim)[a-z]{0,2}[\"']?\\s*(?:=|:|%3D|%253D|\\()\\s*[\"']?[A-Za-z0-9._~+/-]{6,}"
    drop_counter_reason = "plex_unredacted"
  }
  stage.regex  { expression = "\\] (?P<level>[A-Z]+) - " }
  stage.labels { values = { level = "" } }
}
```

- Add `loki.source.file` with `tail_from_end = true`, so the first start does not send old files (tested: only a line added
  afterwards was sent), and give the target the same
  `host`, `platform`, `env` and `cluster` labels as the journal; the role's existing file source adds only `host`.
- Send the journal stream of this container through the two `replace` stages and the fail-closed drop as well: Plex's own
  output already lands there.
- All of it conditional, so the rendered config of every other host is byte for byte unchanged. Prove that with a render diff.
- After apply, check by **count only** (`count_over_time`), never by printing matches.

## Dashboard: `home-ops-hiro`

### H1. `grafana-dashboard-plex.yaml`

One dashboard, uid `plex`, default range 6 hours, datasources `thanos` and `loki`. Top to bottom, so the first screen says
where to look:

- Copy the shape of `grafana-dashboard-llm.yaml` and add the file to the `kustomization.yaml` beside it. Flux substitutes
  variables in this directory, so write `$$` for every `$` in the JSON (`$$__rate_interval`, `$$var`).
- Build it against live data before the PR: a throwaway Grafana container with Prometheus and Loki datasources pointed at the
  in-house endpoints (`kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md`, *Dashboards*: this Grafana cannot render
  panel images).
- Session metrics are joined in the table on `session` (Grafana *Join by field*), not in PromQL.
- An empty panel must say why ("no one is playing", "tuner idle"), so that it cannot be mistaken for a broken collector.

| Row | Panels |
|---|---|
| **1. Where and whether** (stats, colored) | **Plex runs on: host · NAS runs on: host**, amber when the NAS is off its usual `vm06` · Plex answering · streams now, split direct / hardware / software · sessions buffering · `/transcode` used % · media mounts present · Plex CPU pressure · busiest guest on the Plex host · GPU video busy · NAS answering and NFS read latency · replication age · oldest backup age · worst disk state and how many are unknown, pools online · firing alerts |
| **2. Playing now** | Table: title, user, player, platform, decision, video and audio decision, GPU decode and encode, speed, throttled, state, bandwidth, live · streams over time by decision and by player platform · playback history from the journal events |
| **3. Plex container** | Its own CPU use (`proxmox_guest_cpu_seconds_total`) and pressure · memory (the RAM disk counts inside it) · `/transcode` over time · data volume free · service state · background activities and process counts · Plex network throughput |
| **4. Plex hosts: `vm03` and `vm01`, side by side** | Header per host: "Plex is here" or "standby" · **CPU cores used, stacked by guest, plus "host itself"** (host total minus the guests: ZFS, replication, backups), with the core count as a line · CPU waiting by guest · memory by guest and free · load, labelled "whole host" · GPU engine busy and clock · disk latency, NIC throughput and errors, temperature |
| **5. NAS and NFS** | NFS latency and retransmits from the client · server ops · NAS CPU, memory, disk latency and busy % · space per media filesystem |
| **6. NAS hosts: `vm06` and `vm05`, side by side** | Header per host: "NAS is here" or "standby" · the same panels as row 4, without the GPU · media pool state and per-disk latency on each, since the standby holds the replica |
| **7. Disk and pool state** | One word per disk of the four hosts above, from `host_disk:smart_state`, linked to *Storage health* for the reason · pool online or not |
| **8. Resilience** | **Placement over time** (state timeline per workload, so a move lines up with a symptom) · HA state · replication age, duration, failures · backup age per guest · PBS datastore used · which guests are running |
| **9. TV tuner** | Tuners in use · signal strength, quality and symbol quality |
| **10. Logs** | Plex errors and warnings · kernel and journal errors from the two guests and their hosts · NFS, ZFS, HA and SMART messages |

**Failover pairs are fixed in the dashboard; the active host is read live.** Plex: `vm03` and `vm01`. NAS: `vm06` and `vm05`.
Both hosts of a pair sit side by side with the same panels and scales, so nothing moves or goes blank after a failover, and
the partner's room to take over is visible beforehand. Placement comes from `proxmox_guest_running{role="plex"} == 1`. Until
Plex has its partner (migration Phase 7), `vm01` is shown as "no failover yet". A change of pair is a dashboard edit; a change
of guests is not.

No hostname of the Plex container appears in the manifest: select `platform="plex"`, and use `role` for placement.

### Disk state, from *Storage health*

| `host_disk:smart_state` | Shown as | Color |
|---|---|---|
| 2 | failing | red |
| 1 | degraded | amber |
| 0 | healthy | green |
| -1, or no series | unknown | grey, never green |

Labels: `host`, `disk_id`, `disk_type`, `media_type`. Link each row to
`/d/storage-health/storage-health?var-host=<host>&var-disk=<disk_id>`. Which SMART value leads to which state is decided and
documented there (`docs/storage-health.md`, *Disk state*), not here. *Storage health* is merged
(checked 2026-12-28).

### H2. `prometheusrule-plex.yaml`

All `severity: warning`. Names start with `Host`, so each keeps its own Telegram message. Proxmox already sends its own
notification when a replication or backup job **fails**; the two staleness rules catch the job that silently never runs.

| Alert | Condition | For |
|---|---|---|
| `HostPushMetricsMissing` | `count by (host) (present_over_time(node_uname_info{platform=~"plex\|nas\|proxmox"}[2d])) unless count by (host) (node_uname_info{platform=~"plex\|nas\|proxmox"})` | 10m |
| `HostPlexDown` | `plex_up == 0` | 5m |
| `HostPlexCollectorStale` | `time() - plex_collector_last_success_timestamp_seconds > 600 or absent(plex_up)` | 10m |
| `HostProxmoxStateStale` | `count by (host) (node_uname_info{platform="proxmox"}) unless count by (host) (time() - proxmox_state_collector_last_success_timestamp_seconds < 900)` | 15m |
| `HostPlexMediaMountMissing` | `(count by (host) (node_filesystem_size_bytes{platform="plex", fstype="nfs4"}) or 0 * count by (host) (node_uname_info{platform="plex"})) < 3 or max by (host) (node_filesystem_device_error{platform="plex", fstype="nfs4"}) == 1` | 10m |
| `HostReplicationStale` | `time() - max by (replication_job, guest) (proxmox_replication_last_sync_timestamp_seconds) > 3600 or max by (replication_job, guest) (proxmox_replication_fail_count) >= 3` | 15m |
| `HostBackupStale` | `time() - max by (vmid, guest) (proxmox_backup_last_timestamp_seconds) > 36 * 3600`, running guests only | 30m |
| `HostPlexDataDiskLow` | `node_filesystem_avail_bytes{platform="plex", mountpoint="/var/lib/plexmediaserver"} < 10 * 1024 ^ 3` | 15m |

**No disk or pool alert is written here.** They belong to *Storage health* (`prometheusrule-disk-health.yaml`), as do temperature
and wear.

Notes for whoever writes them:

- `HostPushMetricsMissing` clears by itself after two days, and also fires for a host switched off on purpose: silence it then.
- These series carry `host`, not `namespace` or `node`; name the host in the summary.
- A backup rule fires forever for a guest that was removed but still has backups. Limit it to guests that
  `proxmox_guest_running` still reports.

The recording space alert already exists (`HostNasRecordingSpaceLow`). Test with promtool as in
[runbook-alert-rule-testing](runbook-alert-rule-testing.md).

## Playback test with the owner (2026-12-29)

A direct play, a GPU transcode and a Live TV stream ran together. All three showed in the overview strip, the session table and
the playback history, Live TV also on the tuner row, and stopping them wrote stop events.

What it taught about `/transcode` (3 GiB RAM disk):

| Seen | Detail |
|---|---|
| Growth | Live TV about 48 MB a minute, a GPU conversion of a recording about 65 MB a minute |
| Cleanup waits for a nearly full disk | At 95 to 97% Plex removed old conversion segments (three times). Live TV segments stayed |
| A new programme | Same session, folder and segment numbering. The player could not rewind past the programme start, but the earlier files stayed on disk |
| Live TV as the only stream | Paused at 07:25. The disk reached 96% at 07:28, the session turned to buffering and the Live TV folder shrank while a second folder grew, total held at 96%. Scrubbing back did not work and the session ended at 07:31 |

Not known: which end of the Live TV buffer was removed, what the second folder was, and whether the failure needed the pause.
Plex's log showed no "no space" line.

Recording a broadcast and watching it from the start, the same day (12 minutes):

| Seen | Detail |
|---|---|
| Recording | Written to the NAS, not to `/transcode`, about 49 MB a minute |
| Watching it (video copied, not converted) | Still uses `/transcode`: about 90 MB a minute over nine minutes, 38% full at the end |
| NAS disk | Writes 0.8 to 1.1 MB/s, write latency 12 to 39 ms, at most 4% busy |
| Plex's NFS write latency | Peaked at 143 ms (two-minute rate) with playback unaffected. The 50 ms line on the dashboard is for reads |
| Player | A skip ahead resumed in under a second, a scrub back to the start almost at once |

The NAS disk read almost nothing, presumably because the fresh recording was still cached, so reading one file from disk while
recording another is not tested.

Processing after a recording (the 8 GB, two and a half hour game of 2026-12-28, from Thanos): commercial detection ran for about
56 minutes. In that window Plex CPU waiting peaked at 0.71, and the NAS recording disk at 99% busy and 43 MB a second of reads.
It runs unattended, so these are not faults by themselves; check `plex_processes` before reading them as one.

## Download test (2026-12-30)

One person, one mobile device (type not recorded), recordings in MPEG-2. Speeds are estimates from how fast the output grew.

| Source | Asked for | What happened |
|---|---|---|
| About 0.9 GB sent | original quality | No conversion, no GPU use, nothing written on the container |
| 480p, 1.4 Mbps, 1.6 GB | a lower quality | No conversion: the source was already small enough |
| 1080p, 6.9 Mbps, 2.8 and 3.1 GB | lowest quality | H.264 on the GPU, about 0.9 Mbps video, Matroska, into `/transcode`; removed after the device fetched it |
| 720p to 1080p, 2.7 to 11.4 GB | lowest quality | Refused: `diskFull` |

- **The limit is `/transcode` (a 3 GB RAM disk), not the data disk.** The "Downloads temporary directory" setting is empty, so
  conversions go to the transcoder directory. Plex logs `Low disk space: <source size> source file, 3GB capacity, <n> available`:
  it compares the *source* size with the free space, although the output is far smaller, and outputs waiting there shrink that
  space. So several people queuing HD recordings get refusals today. No Plex setting was changed; pointing that setting at a
  disk with room (not the data disk, which holds the library database) is the owner's decision and is untested.
- **Two conversions ran at once.** One ran at about 8 times real time, two at about 11 times in total. With two, the GPU was
  awake all the time, `video-enhance` about 0.95 busy, `video` 0.5, `render` 0.45; CPU waiting stayed under 20%.
- **Not tested:** whether a third converts at once or waits (`TranscodeCountLimit` is 3, `OptimizerTranscodeCountLimit` 2),
  and a second device.
- **Plex's API shows the queue** (`/downloadQueue/<id>/items`, with `status` `processing`, `available` or `error`, and the
  error name). `plex_activities{type="media.download"}` counts only active downloads. The collector exports the queue
  as `plex_download_items{status}` and `plex_download_errors{error}` (live 2026-12-30), on the downloads panel. Refused items
  stay in the queue (seen for the whole test), so their count is not by itself a reason to alert.
- **A refusal does not reach Loki.** Plex's `Low disk space` lines are not sent (C6), so read the log in the Plex container.
- **Downloads now have their own folder** (2026-12-30): a 15 GB SSD volume (15.7 GB usable), `/downloads-tmp` in the
  container, set as Plex's "Downloads temporary directory". The rows above describe the setup before it. The owner chose 15 GB
  over 20 or 40: downloads are infrequent and growing the volume needs no restart. Second test, with it:
  - Two convert at once and the rest wait in the queue, with no errors.
  - With the app closed, finished files stayed in the folder until it was reopened, so they add up.
  - Converted files from sources of up to 7.4 GB ran from about 0.6 to 3.1 GB.
  - An 11.4 GB source was accepted when its turn came, with 11.8 GB free.
  - Not seen: a refusal in this folder, or a source over 11.4 GB (the largest recording is 14.9 GB and needs a nearly empty
    folder).

## Diagnosis guide (for agents and people)

Still open while stage 2 is. When this doc is retired, this guide needs a lasting home.

Seen on real sessions (checked 2026-12-28), so these are not faults by themselves:

- Live TV can show `hw_decode="false"` with `hw_encode="true"`: the broadcast is MPEG-2.
- A throttled transcode is far enough ahead and can report speed 0. Speed under 1 matters only when not throttled.
- Live TV speed hovers around 1, since the source arrives in real time.
- Plex can keep reporting `playing` while a player on weak Wi-Fi is stalled. A stall on one device with an idle server points
  at that device or its network.
- Why Plex closed a session is written only in debug lines, which are not sent to Loki. Read the log files on the container
  soon after: they rotate quickly.

Thresholds are starting values. Normal, for comparison (95th percentile over two days, checked 2026-12-28): NAS disk reads
1.5 to 2.6 ms, Plex CPU waiting 0.11. A full `/transcode` is common with Live TV, so check that it lines up with the symptom. Revisit after two weeks of data.

| Symptom | Look at | Bad when | Likely cause |
|---|---|---|---|
| Stutters, buffering | `plex_session_state{state="buffering"}`, then speed | speed < 1 and not throttled | server cannot keep up: go to the next three rows |
| | `plex_session_info{video_decision="transcode", hw_encode="false"}` | present | software transcode: GPU not used |
| | `rate(node_pressure_cpu_waiting_seconds_total{platform="plex"}[5m])` | > 0.5 | Plex is waiting for CPU. This does not say who has it: next row |
| | CPU by guest on Plex's host (query below) | Plex on top | Plex's own work: check `plex_activities`, `plex_processes`, software transcodes |
| | same | another guest, or the host itself, on top | a neighbour: move or limit it; Plex settings will not help |
| | `rate(plex_gpu_engine_busy_seconds_total[5m])` | near 1 | GPU saturated |
| | `node_filesystem_avail_bytes{platform="plex", mountpoint="/downloads-tmp"}` while a download fails | below the source file's size | Plex refuses the conversion (`diskFull`) |
| Buffering on direct play | NFS read latency, NAS disk latency | > 50 ms sustained | NAS disks busy (shingled disks, replication, recording) or network |
| Live TV stops or fails | `node_filesystem_avail_bytes{platform="plex", mountpoint="/transcode"}` | < 10% free with Live TV playing | RAM disk full. Conversions alone climb to about 97% and are trimmed |
| | `plex_tuner_signal_quality_ratio`, `plex_tuner_symbol_quality_ratio` | symbol < 1, quality < 0.6 | reception |
| Recording fails | NAS `/srv/media-big` free | < 50 GiB | disk full |
| Slow to start | `decision`, `product`, `player_platform` | transcode where direct play was expected | player app setting |
| Library or files missing | mounts, `nfs-server.service`, `{platform="nas"} \|= "nfs"` | mount absent | NAS down or moved |
| Plex hangs | `HostPlexMediaMountMissing`, HA state, journal "not responding" | | NAS unreachable; mounts are hard on purpose |
| Everything fine but one player | sessions by `player_platform` | only that platform | client or its network |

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
{platform="plex", job="systemd-journal"} |= `plex_session` | json
{platform=~"plex|nas|proxmox", job="systemd-journal", priority=~"emerg|alert|crit|error"}
```

## Order: two stages, with a check for each step

Decided with the owner (2026-12-28): a useful dashboard first, without touching a Proxmox host; the hosts after that. Each
stage ends with something the owner can use, and stage 2 may wait.

**Stage 1: Plex, tuner, logs.** Dashboard rows 1, 2, 3, 5, 9 and 10, without the panels that need C3 or C5. Alerts
`HostPushMetricsMissing`, `HostPlexDown`, `HostPlexCollectorStale`, `HostPlexMediaMountMissing`.

| Step | Work | Done when |
|---|---|---|
| 0 | This plan is merged and the owner has said go | |
| 1 | Plex and tuner fixtures | Saved and cleaned; field names in C2 corrected in this doc |
| 2 | Private PR: shared pattern, C2, C4, C6 | Offline tests and lint pass; other hosts' rendered Alloy config is unchanged |
| 3 | Owner applies to the two guests | `plex_up == 1`; `plex_tuner_up == 1`; `count(node_mountstats_nfs_operations_requests_total{platform="plex"}) > 0`; `{job="plex"}` has lines; the token count over it is 0 |
| 4 | Public PR: H1 and H2, stage 1 part | promtool tests pass, and fail when a rule is broken on purpose; `kubectl apply --dry-run=server`; Flux Local green |
| 5 | Acceptance with the owner, about 15 minutes: one direct play, one hardware transcode, one Live TV channel | Each shows correctly in rows 1, 2 and 9, and the history lists all three. Layout changes noted for stage 2 |

**Stage 2: Proxmox hosts and GPU.** Rows 4, 6 and 8, and the panels left out of rows 1 and 3. Alerts
`HostProxmoxStateStale`, `HostReplicationStale`, `HostBackupStale`.

| Step | Work | Done when |
|---|---|---|
| 6 | Proxmox fixtures | Done 2026-12-29 |
| 7 | Private PR: C3 | Done 2026-12-29 |
| 8 | Done 2026-12-29: applied to one Proxmox host, then the rest | Every Proxmox host has `proxmox_state_collector_last_success_timestamp_seconds`; `proxmox_guest_running{role=~"plex\|nas"} == 1` returns exactly two series; the sum of guest CPU is below host CPU. GPU sample pasted |
| 9 | Done 2026-12-29. Private PR: GPU figures in the Plex collector, then an apply to the Plex container | `plex_gpu_engine_busy_seconds_total` rises during a hardware transcode |
| 10 | Public PRs: the rest of H1 and H2 (done 2026-12-30) | As step 4; both hosts of each pair show, with the active one marked |
| 11 | Two weeks later: revisit thresholds, move the diagnosis guide to a runbook, retire this doc | |

- **A panel or rule ships only once its metric exists.** A rule on a missing metric looks healthy, and an empty panel looks
  broken.
- **Row 7 waits for C1 applied and *Storage health* merged**, both done by their own sessions. Add it in whichever public PR
  comes after that: `count(host_disk:smart_state >= 0) > 0`.
- **Alloy stays at 1.20.1 until step 3 is done** (a Renovate PR to 1.23.0 is open in the private repo, checked 2026-12-28). If the
  version changes first, or whenever it changes later, rerun the C6 redaction test on the new version **before** applying it
  to the Plex container.
- Budget for the owner: three paste-ins, four applies, five merges and step 5.

Token count for step 3 (it must return nothing):

```logql
sum(count_over_time({platform="plex"} |~ `(?i)(token|claim)[a-z]{0,2}["']?\s*(=|:|%3D|%253D|\()\s*["']?[A-Za-z0-9._~+/-]{6,}` [24h]))
```

## Known and accepted

- All alert expressions and PromQL queries here parse with promtool. The rules that use metrics already collected return nothing
  today, as they should. Those on new metrics cannot be tried until their collector is applied (2026-12-28).
- Prometheus remote write and Loki accept unauthenticated pushes on the LAN; playback data travels the same way.
- Plex debug logging is still on (checked 2026-12-28). Its lines are dropped before sending, but they shorten how far back the
  files on the container reach.
- Seen in passing, not part of this work: the NAS backup logs `unable to freeze guest fs`, so it is not taken with the
  filesystem frozen.
