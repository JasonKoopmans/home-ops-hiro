# Runbook: host maintenance alerts (`Maintenance...`)

> **Status:** live. Rules: `prometheusrule-host-updates.yaml` in `kube-prometheus-stack/app/`. The hosts, the update
> scripts and the runner are configured outside this repo; this page only says what each alert means here.

Every alert carries `maintenance: "true"`. That label gives it its own route (first child in `alertmanagerconfig.yaml`): one message
per alert name, first 15 minutes after the alert starts firing (that is after the rule's own `for`, up to 1 hour), changes every
6 hours, repeats every 72 hours. An alert keeps firing 15 minutes after its condition clears, and the resolved message can take
another 6 hours.
Alertmanager keeps its notification log in an `emptyDir` (checked 2026-12-30), so a restarted pod can repeat early.

| Alert | Means | Do |
|---|---|---|
| `MaintenanceRebootPending` | The host in `instance` needs a reboot (for 1h) | Reboot one host at a time. Move or drain what runs on it first; check cluster and etcd health before the next one |
| `MaintenanceUpdateRunFailed` | The last apply run of `job_name` exited non-zero | Read the run's log, fix, run it again in apply mode |
| `MaintenanceUpdateRunStale` | No successful run of `job_name` for over 9 days | Check the schedule is enabled, the runner is online, the last log |
| `MaintenanceRouterRebootUpdate` | The router (not the host in `instance`) has an update that reboots it | Apply by hand when the network can drop |
| `MaintenanceRouterMajorUpgrade` | The router has a major upgrade waiting | Read release notes, back up its config, upgrade by hand |
| `MaintenanceHostMetricsStale` | `host_updates.prom` on `instance` is over 2 hours old | On the host, check the timer and journal of the job that writes it. A failing `apt` leaves it old on purpose, and the reboot alert is frozen until then |
| `MaintenanceHostMetricsMissing` | `instance` reported a day ago and does not now | Check the host, then Alloy. It resolves about a day after the host went even if the host is still silent. Retired host: ignore |

Behaviour that looks odd but is expected:

- `UpdateRunFailed`, `UpdateRunStale` and both router alerts stay silent until something publishes the `homeops_*` metrics
  (nothing did on 2026-12-30). Nothing alerts if those metrics vanish: add an `absent()` rule when they exist.
- `HostMetricsMissing` cannot fire in the first 24 hours of a host's metric, and is not repeated: it lasts under a day.
- A Proxmox host that disappears also raises `HostPushMetricsMissing` (`prometheusrule-plex.yaml`) on the 4 hour route for two days.

After editing a rule: `python3 scripts/host-updates-rules.test.py --mutate` (CI does not run it).
