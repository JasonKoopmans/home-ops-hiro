# Minecraft (Paper + Geyser + Floodgate)

Family server for Java and Bedrock players. App: `kubernetes/apps/default/minecraft/`.

## How Bedrock gets in

Geyser runs in the Paper pod with NetherNet (Bedrock 26.60 dropped RakNet). Built-in signaling
needs **TCP and UDP on the same port, 19132**. Path today (LAN only):

`envoy-internal` listeners `minecraft-bedrock-signaling` (TCP) and `minecraft-bedrock` (UDP)
-> `TCPRoute minecraft-bedrock-signaling` -> Service `minecraft` 19132/TCP, and
`UDPRoute minecraft-bedrock` -> Service `minecraft-bedrock-gameplay` 19132/UDP.

Geyser tells clients to connect to `-DgeyserAdvertiseAddresses` = `${ENVOY_INTERNAL_ADDR}`.
Port 25565 (Java) stays on its own TCPRoute; RCON (25575) is never routed.

Root cause of the old outage-in-waiting: `extraPorts` sat at the HelmRelease top level, but
the chart reads `minecraftServer.extraPorts`, so the Service had no 19132 and the UDPRoute had no backend.
Moving it (#909) fixed TCP only; the next section is why.

### Why UDP has its own Service

The chart renders 19132/TCP and 19132/UDP into Service `minecraft`, and the stored Helm release holds both, but the live
Service had only TCP (found 2026-12-27). Helm updates objects with a client-side three-way strategic merge patch, which
identifies Service ports by `port` and container ports by `containerPort`, ignoring the protocol. Two entries with number
19132 collapse into one, and TCP wins. Helm reports success. The live Deployment lost its `bedrock-udp` container port the
same way, which is harmless (the field is informational) except that a `targetPort` *named* `bedrock-udp` finds nothing.

- `UDPRoute minecraft-bedrock` had been `ResolvedRefs=False` (`PortNotFound`) since it was created on 2026-04-12, so UDP
  never worked through the gateway, not even on 2026-10-31.
- Bedrock clients joined anyway, last on 2026-12-22 for 33 minutes. Signaling is TCP. Gameplay UDP bypasses the
  gateway (counter below); most likely the pod opens the path to the client itself, which works on a LAN. Not captured.
- `app/service-bedrock-gameplay.yaml` therefore carries UDP alone, applied by Flux and not by Helm, with a numeric `targetPort`.

**Do not remove `bedrock-udp` from `minecraftServer.extraPorts`, although it does nothing.** Helm would see a removed port,
send `$patch: delete` for number 19132, and take the working TCP entry with it, in the Service and the Deployment
(simulated 2026-12-27 with the Kubernetes `strategicpatch` library, which also reproduces the lost port). It would restart the
pod too. If it must go, plan a restart and check 19132/TCP on the live Service afterwards.

Live since 2026-12-28 (#1474): the route reports `ResolvedRefs=True`, the Service has an endpoint and the server did not restart.
A Bedrock client on the LAN joined the same day (22 seconds in the log; the owner confirmed it works).

**LAN gameplay still does not use the UDP route.** After that join `envoy_cluster_udp_sess_tx_datagrams` for
`udproute/default/minecraft-bedrock` was 0 on all three `envoy-internal` pods, while the syslog UDP route counted normally. So the
route is correct but no client has exercised it. It matters for a client the pod cannot reach directly (a VPN, another
subnet): test that case and read this counter before relying on it.

Check: `kubectl -n default get svc,endpointslices | grep minecraft` and
`kubectl -n default get udproute minecraft-bedrock -o jsonpath='{.status.parents[0].conditions}'`.

## Sizing and later steps

World PVC 2Gi (raised from 1Gi on 2026-12-25), backup PVC 5Gi. To grow the world, raise `minecraft-pvc` in
`app/pvc.yaml` (Longhorn expands online). Backup size and retention may need raising with it.

**`LonghornVolumeUsageHigh` on `minecraft-pvc` means snapshots, not files.** Checked 2026-12-24 at 1Gi:

- Files in `/data`: 362 MiB (38% of the filesystem), up about 7 MiB in a month. About 325 MiB is jars, libraries and caches,
  `FamilyWorld` about 29 MiB, the old `Kubeworld` about 9 MiB, logs 0.4 MiB for ten months. A log or temp cleanup job would gain nothing.
- Longhorn `actualSize`: 970 MiB (95%). One manual snapshot held 659 MiB and four scheduled ones 266 MiB. An idle server still
  adds 37-48 MiB per 6-hourly snapshot.
- Compare `df -h /data` in the pod with `actualSize` before growing it again, and look for manual snapshots: scheduled
  retention did not remove that one.

Tailscale is the planned next step for remote play: operator in its own `tailscale` namespace, a
second Service with `loadBalancerClass: tailscale` carrying TCP+UDP 19132 (a manifest in `app/` that Flux applies, never the
chart's `extraPorts`: *Why UDP has its own Service*), and
`geyserAdvertiseAddresses` pointed at the tailnet name. The LAN gateway path stays until then.

## Verified live (2026-10-31)

- Geyser starts with NetherNet from system properties (`Transport set from system property: nethernet`,
  built-in signaling on 19132). The flags are plain `-D` options in `jvmOpts` (`JVM_OPTS`): itzg's
  `JVM_DD_OPTS` splits on **spaces**, so a comma list reached Geyser as one value and it stayed on RakNet.
- `envoy-internal` accepts the TCP and UDP listeners on 19132 together (`Programmed`, no `ProtocolConflict`).
- A Bedrock client on the LAN joins end to end. Signaling goes through the Envoy TCP route. This page used to say gameplay
  went through the UDP route too; it cannot have, because that route had no backend (*Why UDP has its own Service*).
  The `juice: Send failed, errno=101` warnings are failed ICE candidates and are harmless.
- ViaVersion loads. It came from Spiget until 2026-12-19, when Spiget's download redirected to a GitHub page and the server
  could not start. It now comes from Modrinth (`MODRINTH_PROJECTS=viaversion`). A Modrinth outage can still block startup.
- The backup PVC's `storageClass` must sit at `mcbackup.persistence.storageClass`, not under `backupDir`
  (the chart ignores the latter). A PVC's class is immutable, so fixing it needs the claim deleted first.

Still unproven: restore test (below).

## Open items

- **Hand-added allowlist entries are not in Git.** They survive a restart but not a new world volume (*Allowlist*). Check that
  the chart's `whitelist` value accepts Floodgate UUIDs before relying on it.
- **Tailscale** for remote play (above); not started. Public access and a DDNS or relay option are undecided.
- **Resources are guesses.** Heap 3G, memory request 3632Mi and limit 5Gi, CPU request 200m (checked 2026-12-28), view distance 9, 20 players. Revisit
  with `max_over_time(container_memory_working_set_bytes{pod=~"minecraft-.*"}[14d])` (limit near 2x the peak) after a
  week of real play with several players online, and watch CPU on `hiro-cmp-03`.
- **Startup is close to the Helm limit.** It took 3m20s from pod start to Ready on `hiro-cmp-03` (2026-12-19), against a 5 minute upgrade timeout.
  On a busier node a good upgrade could time out and roll back. Raising `timeout` to 10m needs no `waitStrategy`.
- **The Homepage annotations do nothing.** They sit on `app/tcproute.yaml`, and Homepage discovers only HTTPRoutes
  ([homepage](homepage.md)). A tile would need a static entry; the owner skipped it on 2026-12-27. The widget URL
  `udp://minecraft.default:25565` is untested, and the Java port is TCP.

## Allowlist

`ENFORCE_WHITELIST=TRUE`. Java names live in `minecraftServer.whitelist`. Entries added by hand are kept in
`/data/whitelist.json` on the world PVC and **survive a pod restart**: `MicroGachou` and the Bedrock UUID below, neither in Git,
were still listed after the 2026-12-26 restart (checked 2026-12-28; this page used to say they were lost). They are gone if
the PVC is replaced, unless a backup is restored.

Bedrock players appear to the server with a `.` prefix (`smileitsjake` is `.smileitsjake`); the dot is
Floodgate's, not part of the gamertag.

### Adding a Bedrock player

`fwhitelist add <gamertag>` fails for anyone the server has not met: Floodgate resolves the name through
GeyserMC's API, which only knows gamertags it has seen
(`Got an error from requesting the xuid of a Bedrock player: Unable to find user in our cache`).
`rcon-cli` prints nothing either way, so read the log. Use the Floodgate UUID instead:

1. Ask the player to try joining once. The log shows `Disconnecting ...: You are not whitelisted`.
2. Turn enforcement off, have them join and stay connected:
   `kubectl -n default exec deploy/minecraft -c minecraft -- rcon-cli "whitelist off"`
3. Read their UUID from the log:
   `kubectl -n default logs deploy/minecraft -c minecraft | grep 'Floodgate player logged in as .* joined'`
   (`00000000-0000-0000-0009-<xuid in hex>`).
4. Add the UUID and turn enforcement back on:
   `rcon-cli "fwhitelist add <uuid>"`, then `rcon-cli "whitelist on"`. Do not skip `whitelist on`.
5. Have them join again. A success logs `Floodgate player logged in as .<name> joined`.

Do not use name-based `fwhitelist add`, and do not expect `whitelist list` to show Floodgate entries
under a readable name.

Record who was added (UUIDs are not secret but are tied to a person):

| Player | Platform | UUID | Added |
|---|---|---|---|
| smileitsjake | Bedrock | `00000000-0000-0000-0009-01f38cdc5ceb` | 2026-10-31 |

Open item: put the Bedrock UUIDs and `MicroGachou` in Git, so that a new volume starts with the full list.

## Backups

`mc-backup` sidecar: RCON save-off/flush, tar.gz every 6h to PVC `minecraft-backupdir`
(`longhorn-no-backup`, 5Gi), pruned after 3 days (12 archives; a guess sized to the PVC, retention is
time-only so a full volume fails silently: watch `LonghornVolumeUsageHigh` for `minecraft-backupdir`), skipped while nobody is online.
The world PVC is on `longhorn`, so Longhorn's recurring backups to S3 are the second layer.

Restore test (do once before inviting friends): scale a scratch pod with a new PVC, extract the
newest `/backups/*.tgz` into it, start the server image against it, confirm spawn loads.

## Secret

`app/secret.sops.yaml` holds the SOPS-encrypted `rcon-password`, shared by the server and the
mc-backup sidecar (localhost only). Do not regenerate it: both containers read it, so a changed
value needs a restart of the pod (the reloader annotation is not set on this chart).
