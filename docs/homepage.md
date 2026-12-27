# Homepage: how the dashboard gets its tiles

> **Status:** reference. Homepage runs in `default` (`kubernetes/apps/default/homepage/`), on v2.11.0. Behaviour below was checked
> against that version's source and the live cluster on 2026-12-27.

Which annotations a route needs is in `.github/copilot-instructions.md` (*Ingress & Networking*). This page covers what those rules do not say.

## Where a tile comes from

| Source | Used for |
|---|---|
| `gethomepage.dev/*` annotations on an app's **HTTPRoute** | Anything with a web page behind the gateway |
| `services.yaml` in `app/configuration.yaml` | Things with no HTTPRoute (router, Proxmox, printer), and a few links kept static (Longhorn, the LLM doc) |

- **Only HTTPRoutes are discovered.** The same annotations on a TCPRoute or UDPRoute do nothing, with no error. A TCP-only service needs a
  static entry in `services.yaml`.
- **Order inside a section** is by `weight`, lowest first, then by name. It is one scale across both sources. Without a `weight`, an annotated
  tile gets 0 and static tiles get 100, 200, 300 in file order, so annotated tiles come first.
- **Section order** is the order of `layout` in `settings.yaml`.

## A change is merged but the page looks old

Homepage builds the page data once and keeps it until the pod restarts or something calls `/api/revalidate`. Discovery itself is live, so
`/api/services` is already right while the page is not. Reloading the browser does not help.

- Use the refresh icon at the bottom right of the page. It calls `/api/revalidate`.
- A change to `configuration.yaml` restarts the pod (reloader), which clears it. A change to annotations alone does not.
- One PR that touches several apps reaches the cluster app by app. If someone opens the page midway, the mixed state is what gets kept.
  Refresh once Flux has settled.

## The same tile appears twice

Two HTTPRoutes carry the annotations. Compare `namespace` and `href` in `/api/services`, then look at the odd one's labels
(`kubectl -n <ns> get httproute <name> -o yaml`). Flux labels what it applies with `kustomize.toolkit.fluxcd.io/name`, or
`helm.toolkit.fluxcd.io/name` for a chart's objects. An object with neither, no `ownerReferences` and no manifest in Git was applied by
hand (often it also carries `kubectl.kubernetes.io/last-applied-configuration`). Git cannot remove it: save a copy, and the owner deletes it.

Do not leave it because it looks harmless. When two routes claim the same hostname and path, the older one wins, so a stray route takes
over if the real one is ever recreated. Example: a second `grafana` route in `default`, whose backend did not exist, found and deleted on
2026-12-27 before it caused an outage.

## Choices made on 2026-12-27

- **Sections:** Infrastructure, Home, Knowledge Systems, LifeOS, Automation, Monitoring, Media, Downloads, Storage, Tools.
- **No tile for Minecraft:** it has no web page, so a tile could only show status and player count.
- **No tile for Guacamole** while it is parked at zero replicas.
- **No live widgets yet** (Proxmox, OPNsense, Plex and others). Each needs its own read-only credential, encrypted with SOPS.
