# MCP server onboarding

How to run a [Model Context Protocol](https://modelcontextprotocol.io) server in
this cluster so that n8n, Hermes, Claude Desktop and VS Code devcontainers can
all consume it. The goal is that adding the tenth MCP server is a copy, not a
design exercise — so most of this document is the contract those servers share
and the traps that cost real debugging time on the first one.

Reference implementation: `kubernetes/apps/mcp/mcp-kubernetes/`. It is the app to
copy from, and every claim in this document was verified against it running.

## Quickstart

```sh
task mcp:new name=proxmox                # native-http archetype (default)
task mcp:new name=gmail archetype=stdio  # supergateway-wrapped stdio server
```

Reach for `stdio` far less often than the flag's existence suggests — see
[Archetypes](#archetypes) before choosing it.

That scaffolds `kubernetes/apps/mcp/mcp-<name>/` and registers it in the
namespace group. The result is **not deployable as-is** — it ships `TODO`
markers for the things that cannot be known from the desk:

```sh
task mcp:todo   # list unresolved markers across all MCP apps
```

Then open a PR. Flux Local's diff is the real gate; an MCP app has no
unit tests.

## The contract

Every MCP server in this cluster honours the same shape. The uniformity is the
whole point — one template and one client-config shape cover all of them.

| Thing | Value | Why fixed |
|---|---|---|
| Transport | Streamable HTTP | The one all four clients speak |
| Container port | `3000` | Arbitrary but shared, so probes/Service/route templates never change |
| MCP path | `/mcp` | HTTPRoute is path-scoped to it |
| Hostname | `mcp-<target>.${SECRET_DOMAIN}` | Single label — see below |
| Gateway | `envoy-internal` | Public exposure requires auth first |
| Namespace | `mcp` | One group for all of them |
| Egress | a `NetworkPolicy` naming only the backend | The pod holds a credential; see [Egress restriction](#egress-restriction--a-second-axis-orthogonal-to-the-ladder) |
| Image | `tag: <version>@sha256:<index digest>`; updates are merged by hand | Flux Local never runs the image; see [MCP images](runbook-renovate-prs.md#mcp-images-no-automerge-digest-pins) |

Directory name, app name, Service name, `chartRef` and hostname are all the same
string (`mcp-proxmox`), so there is nothing to keep in sync.

**`obsidian-mcp.${SECRET_DOMAIN}` is a deliberate exception**, not drift. It is an
existing app that also exposes an MCP endpoint — a different category from a
purpose-built MCP server. Don't "fix" it to match.

## Archetypes

**`native-http`** — the upstream image speaks Streamable HTTP itself. Preferred:
Renovate tracks the image tag normally, and startup depends on nothing external.
`mcp-kubernetes` is this, and it is the proven path.

**`stdio`** — the server speaks stdio only, so `supergateway` fronts it.
`mcp/mcp-freshrss` is the first app to use it (see the
[init-copy pattern](#the-init-copy-supergateway-pattern) below). Two things to understand before
choosing it:

- supergateway is **not a sidecar**. It launches the stdio server as a child
  process inside its own container, because stdio cannot cross a container
  boundary.
- `npx -y pkg@ver` fetches from npmjs.org at pod start. Cold starts depend on an
  external registry, and the version pin lives in an argument string where
  Renovate cannot see it.

If either bites, build a thin per-server image (see the `containers/` pattern)
and use `native-http` against it instead.

### The init-copy supergateway pattern

Used by `mcp/mcp-freshrss`; reuse it when a stdio server ships its own image.
The supergateway image is `node:20-alpine`, and `ni-c/freshrss-mcp` needs Node
24 or newer, so supergateway cannot launch it from its own image. The reverse
(running the server from supergateway's image) would need Node 24 there. So:

1. An init container from `ghcr.io/supercorp-ai/supergateway` copies its global
   install, dependencies included (`/usr/local/lib/node_modules/supergateway`,
   about 116 packages), into an `emptyDir` at `/sg`.
2. The main container is the server's own image. It runs
   `node /sg/supergateway/dist/index.js --stdio "node /app/dist/index.js" --outputTransport streamableHttp --stateful --port 3000 --streamableHttpPath /mcp --healthEndpoint /healthz`
   with its own Node.
3. Both images are pinned by tag in the HelmRelease, so Renovate tracks both.
   No registry fetch at pod start.

Tested with Docker before deploying (supergateway 4.2.2 copied into a volume,
run by the ni-c 0.3.2 image on Node 24, read-only root, tmpfs `/tmp`): `initialize`
then `tools/list` returned 16 tools; a request without the key got `401`;
`/healthz` answered `ok`. Auth is supergateway's `SUPERGATEWAY_API_KEY`
(`Authorization: Bearer` or `X-API-Key`). `--stateful` means one child process
per session and `replicas: 1` is a real constraint.

**Live sessions are what fill this pod's memory.** Each session's child adds
~26-30Mi on a ~68Mi baseline. supergateway 4.2.2 pings every session every 5 min
and closes it after 30 min idle (`--sessionTimeout`, default), but a client that
keeps answering the ping is never idle, so one that opens sessions and never sends
`DELETE` holds them for good. On 2026-12-06 four, then six, such sessions stepped
memory to 381Mi (Loki: ~144 answered ping POSTs per 3h) and the old 384Mi limit
OOMKilled the container; the limit is now 768Mi (~25 sessions). `--stateful` stays:
`mark_articles` confirmation tokens live in the child, so a
stateless per-request child would lose them between the two calls. A cap on stream
lifetime at Envoy would not help: the ping bytes count as activity, and the session
survives a reconnect. The fix is the client that never closes its sessions.
n8n's MCP Client node is not such a client: memory stayed at about 61Mi from 07:00 to
11:00 UTC on 2026-12-27 while a workflow polled through it every 15 minutes. A
caller that speaks MCP over plain HTTP must send the `DELETE` itself.

### Check for an HTTP mode before assuming `stdio`

"The README shows `docker run -i`" is not evidence that a server is stdio-only —
it is evidence that the README was written for Claude Desktop. Most actively
maintained MCP servers grew a Streamable HTTP mode during 2025–26 and simply
kept the stdio example at the top. Surveying the seven servers queued for this
cluster (2026-08-08) found exactly one that genuinely cannot speak HTTP:

| Server | Verdict |
|---|---|
| Prometheus (`pab1it0/prometheus-mcp-server`) | HTTP — `PROMETHEUS_MCP_SERVER_TRANSPORT=http`, ships its own Helm chart |
| Grafana (`grafana/mcp-grafana`) | HTTP — `-t streamable-http`, `--endpoint-path` already defaults to `/mcp` |
| Proxmox (`im-xiangda-li/ProxmoxMCP-Plus`) | HTTP — the maintained fork; `canvrno/ProxmoxMCP` has been stale since Feb 2025 |
| Playwright (`@playwright/mcp`) | HTTP — `--port`/`--host`. Also needs browser binaries, so it wants a real image, not `npx` |
| HuggingFace | **No deploy at all** — `https://huggingface.co/mcp` is hosted and answers `initialize`. Client config only |
| Gmail (`GongRzhe/Gmail-MCP-Server`) | stdio only — the real `stdio` candidate, and it needs auth-ladder step 2 for its OAuth credentials |
| Excalidraw (`excalidraw-mcp`) | stdio only, but the HTTP branch in its source is a literal placeholder that falls back to stdio. Low value; skip |

Two habits follow. First, run `--help` (or read the transport branch in the
source) before picking an archetype — a `--port`, `--transport`, `--host`, or
`*_TRANSPORT` env var means `native-http`. Second, check whether the thing needs
to run here at all: a hosted endpoint is strictly less to operate.

## Client wiring

There are two URLs, not one. This is not a preference — in-cluster pods **cannot
resolve** the gateway hostname:

```
# kubectl -n kube-system get cm coredns -o jsonpath='{.data.Corefile}'
forward . 1.1.1.1 8.8.8.8
```

CoreDNS forwards everything to public resolvers, and internal-only hostnames
exist only in k8s_gateway (192.168.25.100), unpublished to Cloudflare because
the route is on `envoy-internal`. A pod asking for `mcp-kubernetes.${SECRET_DOMAIN}`
gets `NXDOMAIN`.

| Client | URL |
|---|---|
| n8n, Hermes (in-cluster) | `http://mcp-<name>.mcp.svc.cluster.local:3000/mcp` (for `mcp-freshrss`: `http://mcp-freshrss.mcp.svc.cluster.local:3000/mcp`, with the `Authorization: Bearer` token). Not `mcp-proxmox`: its ingress policy blocks this path |
| Claude Desktop, Claude Code, devcontainer (LAN) | `https://mcp-<name>.${SECRET_DOMAIN}/mcp` |

Service DNS in-cluster matches what every other service-to-service call in this
repo already does — there are 20+ instances and no exceptions.

### n8n

Two different things share this name. **This section is n8n as an MCP *client*** —
its workflows calling our servers. The reverse direction, a server exposing n8n
itself so Claude can author workflows, is `mcp/mcp-n8n` in the catalog.

As of 2026-09-06 nothing here is actually wired: the n8n database contains zero
`mcpClientTool` / `mcpClient` / `mcpTrigger` nodes, so the click-path below is
documented but has never been walked.

No repo change — n8n's node config lives in its PVC, so this is a click-path.
Verified against the running 2.33.3 image; re-check after a major bump.

n8n ships two MCP nodes in `@n8n/n8n-nodes-langchain`:

| Node | Internal name | Use |
|---|---|---|
| **MCP Client Tool** | `mcpClientTool` (v1.4) | Hands the whole toolset to an AI Agent. **Must be connected to an agent** — it has no standalone output |
| **MCP Client** | `mcpClient` (v1.1) | Calls one named tool from an ordinary workflow, no agent involved |

Both take the same three fields:

- **Server Transport** — `HTTP Streamable`. Already the default on these
  versions; the other option is labelled `Server Sent Events (Deprecated)`.
- **Endpoint** — `http://mcp-<name>.mcp.svc.cluster.local:3000/mcp`
- **Authentication** — `None`, which is also the default. Phase 1 servers are
  unauthenticated, so no credential object is needed. At step 2 of the auth
  ladder this becomes `Header Auth` (`X-MCP-AUTH`) or `Bearer Auth`.

MCP Client Tool also has a **Tools to Include** selector (`All` / `Selected` /
`All Except`). Worth narrowing when a server exposes tools an agent shouldn't
reach for — cheaper than an RBAC change and it shrinks the agent's prompt.

### Claude Code and devcontainers

Checked in at the repo root, so a fresh clone gets it:

```json
// .mcp.json
{
  "mcpServers": {
    "kubernetes": {
      "type": "http",
      "url": "https://mcp-kubernetes.koopmans.co/mcp"
    },
    "grafana-monitoring": {
      "type": "http",
      "url": "https://mcp-grafana-monitoring.koopmans.co/mcp"
    },
    "grafana-lifeos": {
      "type": "http",
      "url": "https://mcp-grafana-lifeos.koopmans.co/mcp",
      "headers": {
        "Authorization": "Bearer ${MCP_GRAFANA_LIFEOS_TOKEN}"
      }
    }
  }
}
```

The literal domain is fine here — this file is read by Claude Code, not by Flux,
so `${SECRET_DOMAIN}` would not be substituted. `Taskfile.yaml` hardcodes it for
the same reason.

`.claude/settings.json` carries `enabledMcpjsonServers`, which pre-approves the
listed servers. Without that, every session prompts on first use — fine
interactively, a hang anywhere non-interactive. Adding a server to `.mcp.json`
therefore means adding its name there too; that second step is deliberate, so a
new endpoint is an explicit decision rather than an inherited one.

**Four entries need auth-ladder step 2: `grafana-lifeos`, `n8n`, `proxmox` and `freshrss`.**
Claude Code expands `${VAR}` in `.mcp.json` string values (including
`headers`) from the process environment at session start — the file commits
the *reference*, never the token. Export the real values before launching
`claude`, e.g. in `~/.zshenv` (not `~/.zshrc`: zsh reads `.zshenv` for every shell, so Claude launched from an IDE or a non-interactive shell still sees the tokens):

```sh
export MCP_GRAFANA_LIFEOS_TOKEN="<MCP_GRAFANA_SERVER_TOKEN from
  kubernetes/apps/mcp/mcp-grafana-lifeos/app/secret-auth-token.sops.yaml>"
export MCP_N8N_TOKEN="<AUTH_TOKEN from
  kubernetes/apps/mcp/mcp-n8n/app/secret.sops.yaml>"
export MCP_PROXMOX_TOKEN="<MCP_API_KEY from
  kubernetes/apps/mcp/mcp-proxmox/app/secret.sops.yaml>"
export MCP_FRESHRSS_TOKEN="<SUPERGATEWAY_API_KEY from
  kubernetes/apps/mcp/mcp-freshrss/app/secret.sops.yaml>"
```

Claude Code does not read repo `.env` files for this — it has to be a real
exported variable in the shell that starts `claude`. `.devcontainer/devcontainer.json`
forwards all four through `remoteEnv`, so a devcontainer inherits whatever the host
shell exported and nothing more.

An unset variable does not fail loudly: the header is sent with the literal
text unexpanded and the server answers `401`, which reads like a bad token
rather than a missing export. Check with `echo ${MCP_PROXMOX_TOKEN:-UNSET}`
before debugging anything else.

**`n8n` is deliberately left out of `enabledMcpjsonServers`.** Its workflows
exist only on the n8n PVC with no copy in Git, so an unwanted edit has no
`git revert`. Without the pre-approval, Claude Code prompts the first time a
session connects to it — approve it there if you want it, rather than adding
it to the checked-in list.

**`proxmox` is pre-approved in `enabledMcpjsonServers`, which deserves a
sentence of its own.** That setting approves *connecting* to the server, not
calling its tools — there are no `mcp__` entries in `permissions.allow`, so
every one of its tools still prompts per call, `delete_vm` included. If that
ever changes, adding `mcp__proxmox__*` to the allow-list would hand every
session in this repo silent VM deletion; don't.

This is redundant with the `Bash(kubectl get:*)` allow-list **only when the local
kubeconfig exists**. It does not in a fresh clone or a git worktree — the paths
`.mise.toml` exports point at files that were never checked in. The MCP server
carries its own in-cluster ServiceAccount, so it answers in exactly the
environments where local `kubectl` cannot.

**`freshrss` wiring, three ways** (same server, same token):

- Repo: the `freshrss` entry in `.mcp.json` plus `MCP_FRESHRSS_TOKEN` exported
  as above. It is pre-approved in `enabledMcpjsonServers` (connect only; no
  `mcp__` allow-rules, so every tool call still prompts).
- User scope, so it works outside this repo. This **stores the token in
  plaintext** in `~/.claude.json`:

  ```sh
  claude mcp add --scope user --transport http freshrss https://mcp-freshrss.koopmans.co/mcp --header "Authorization: Bearer ${MCP_FRESHRSS_TOKEN}"
  ```

- Claude Desktop: `mcp-remote` with `--header-file`, below.

The server loads all 16 tools including subscribe, unsubscribe, mark-as-read,
OPML import and category deletes. `ELICITATION=false` makes the irreversible
ones use a two-call confirmation token instead of a dialog.

### Claude Desktop

**The Settings → Connectors UI cannot reach these endpoints at all.** Use an
`mcp-remote` bridge in `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "kubernetes": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://mcp-kubernetes.koopmans.co/mcp"]
    }
  }
}
```

Restart Desktop after editing, and remove any failed custom connector from the
UI or it keeps erroring alongside the working one.

**For a server needing step-2 auth, use `--header-file` rather than `--header`.**
Desktop is a GUI app: it is launched by launchd, not by your shell, so it does
not inherit anything exported in `~/.zshenv` — the `${VAR}` expansion that works
for Claude Code is unavailable here. The alternatives are the token in plaintext
inside `claude_desktop_config.json`, or a file you can lock down:

```json
{
  "mcpServers": {
    "proxmox": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://mcp-proxmox.koopmans.co/mcp",
               "--header-file", "/Users/<you>/.config/mcp/proxmox-headers.txt"]
    }
  }
}
```

The file takes `Name: Value` lines and ignores blanks and `#` comments:

```
# Source of truth: kubernetes/apps/mcp/mcp-proxmox/app/secret.sops.yaml (MCP_API_KEY)
Authorization: Bearer <token>
```

For FreshRSS the same shape applies: args
`["-y", "mcp-remote", "https://mcp-freshrss.koopmans.co/mcp", "--header-file", "/Users/<you>/.config/mcp/freshrss-headers.txt"]`
and a file holding `Authorization: Bearer <SUPERGATEWAY_API_KEY>`.

Keep it outside the repo at mode `600` (`chmod 600` it). `--header` also exists and expands
`${VAR}` from the environment, but that environment is launchd's, so it is the
wrong tool here.

The reason is a third DNS position, distinct from the two in the table above:
**a custom connector is fetched by Anthropic's servers, not by the Mac.** These
hostnames route through `envoy-internal`, so external-dns never publishes them
to Cloudflare and they resolve only in k8s_gateway:

```
dig @1.1.1.1 mcp-kubernetes.${SECRET_DOMAIN}   ->  NXDOMAIN
dig @1.1.1.1 workflow.${SECRET_DOMAIN}         ->  172.66.40.203   (envoy-external, for contrast)
```

The bridge works because it is an ordinary local Node subprocess using the
system resolver — the same path `curl` takes from the Mac.

**The error message actively misleads.** It reads `Couldn't register with … sign-in
service. You can try again, or add an OAuth Client ID`, which sounds like an auth
problem and invites an afternoon of OAuth configuration. There is no OAuth here:
the server 404s both `/.well-known/oauth-protected-resource` and
`/.well-known/oauth-authorization-server` and never returns a `401` or a
`WWW-Authenticate` challenge, so a client has nothing to trigger a flow. It is a
name that does not resolve. Confirm with `dig` against a public resolver before
believing any auth-shaped error from a client you don't control.

Consequence for the auth ladder: Desktop needs the bridge from **step 1**, not
step 2. That turns out not to cost anything extra later — `mcp-remote` is also
what carries a custom header at step 2, so this is the configuration it would
have ended up with regardless.

### Hermes

Wired up and verified. Like n8n this is PVC state, so it is a runbook step
rather than a manifest change:

```sh
printf 'n\ny\n' | kubectl -n default exec -i deploy/hermes-ai-agent -c app -- \
  hermes mcp add kubernetes \
    --url http://mcp-kubernetes.mcp.svc.cluster.local:3000/mcp \
    --connect-timeout 30

kubectl -n default exec deploy/hermes-ai-agent -c app -- hermes mcp test kubernetes
```

`hermes mcp` also has `list`, `remove` and `serve` (the last exposes Hermes
itself as an MCP server — not used here). `--url` takes an HTTP endpoint;
`--command`/`--args` is the stdio path.

**There is no `--header` flag** — an earlier version of this document claimed
one. Authentication is `--auth {oauth,header}`, and `header` takes no value on
the command line: like the tool-enable step it is answered interactively, so it
needs the same `printf ... | kubectl exec -i` treatment. Confirmed against the
running pod's `hermes mcp add --help`. Hermes already ran one HTTP MCP server
before this (`obsidian` at `http://obsidian:27124/mcp`), so the pattern was
proven rather than assumed.

Three things that cost time:

- **`hermes mcp add` is interactive and has no non-interactive flag** — the
  global `--yolo` does not bypass it either. What it needs is answers on
  **stdin**, not a TTY: the command above has no TTY and works, whereas a plain
  `kubectl exec` without `-i` leaves the prompts unanswered and cancels *after*
  it has already connected and discovered every tool. Hence `exec -i` and the
  `printf`.
- **The authentication prompt defaults to yes.** Left to its default it attaches
  an empty bearer token. The `n` in that `printf` is the answer to it; the `y`
  enables all discovered tools. `hermes mcp test` prints `Auth: none` when it
  is right.
- **Use the FQDN.** The `obsidian` entry gets away with a bare Service name
  because it shares the `default` namespace; anything in `mcp` does not.

On success it prints `~/./config.yaml` — quoted verbatim, the odd `/./` is its
output and not a typo here — which is misleading. `HOME` is `/root`, but the
file goes to `$HERMES_HOME`, i.e. `/opt/data/config.yaml` on the Longhorn PVC,
which is what makes it survive a restart. Confirm with
`grep -l mcp-kubernetes /opt/data/config.yaml` rather than trusting the message.
Existing Hermes sessions do not pick up new tools; new ones do.

## Security posture

Phase 1 is **internal-only and unauthenticated, by explicit choice**. Worth being
precise about what that means: only `mcp-proxmox` has an ingress policy (it
admits the `envoy-internal` gateway and no other pod), so for the rest
"internal-only" means the whole LAN plus every pod. That is an acceptable
trade for a read-only Kubernetes view. It is **not** acceptable for Proxmox or
Gmail — those should ship at step 2 or later of the ladder below.

### Egress restriction — a second axis, orthogonal to the ladder

The ladder answers "who can call this server". An egress `NetworkPolicy`
answers "where can this pod send its credential, if the image or a caller
turns hostile". Every server has one
(checked 2026-12-24); give a new one its own.

| The server's target is | Shape | Copy |
|---|---|---|
| a fixed backend (the usual case) | allow-list: that backend and nothing else | `mcp-n8n` (in-cluster), `mcp-proxmox` (LAN address), `mcp-kubernetes` (the API server) |
| chosen by the caller (browser, shell) | everything except the ranges it must not reach | `mcp-playwright`; list every private range that should be unreachable, not only the node subnet |

Traps, each of which looks like a working policy until a tool is called:

- **Select backend pods and the pod port, not the Service.** Service
  translation happens before policy, so a ClusterIP rule matches nothing and a
  Service port that differs from the container port blocks the call (both
  Grafanas: Service 80, pod 3000).
- **Allow DNS only if the app resolves a name** (CoreDNS pods, 53 UDP and TCP).
  DNS is itself a way out, because CoreDNS forwards to public resolvers.
- **`ipBlock` does not match cluster node IPs**, and the API server is node
  IPs, so `mcp-kubernetes` needs a `CiliumNetworkPolicy` with `toEntities`
  ([gotchas-cluster](gotchas-cluster.md#network-policy-matches-pods-and-identities-not-services-or-node-ips)).
- **A blocked connection hangs** ([gotchas-cluster](gotchas-cluster.md#cilium-drops-blocked-egress-so-the-client-hangs)).
  The `tcpSocket` probes are ingress, so the pod stays Ready while its tools
  time out, and nothing alerts. The exception is a server that opens its port
  only after reaching its backend (`mcp-postgres`), which restart-loops instead.
- **Drops are not attributed to a pod**: see *Detecting a policy hit* in
  [gotenberg-egress-policy](gotenberg-egress-policy.md).

List what the pod connects to today before writing the rules
([gotchas-cluster](gotchas-cluster.md#cilium-drops-blocked-egress-so-the-client-hangs)).

Test before merging, because Flux Local only renders the file. In a scratch
namespace, apply the app's `networkpolicy.yaml`, start one pod carrying the
app's `app.kubernetes.io/name` label and one without it, and `curl -m 5` from
both: the backend must answer from each, and an address that must be blocked
must time out only from the labelled one. Delete the namespace afterwards.

Allow by IP or pod selector rather than hostname, which DNS tricks cannot
defeat. Confirm addresses and labels against the live cluster before writing
them.

### Upstream renames and namespace takeover

An MCP server runs with credentials this cluster mounts, so the registry
namespace it is pulled from is part of the trust boundary, not just the tag.
A GitHub **username rename** moves the repo and its ghcr packages to the new
login, and the old login becomes free to register. Anyone who claims it can
publish an image at the old path (`ghcr.io/<old-login>/<image>`), and every
manifest still pointing there trusts them on the next tag bump or re-pull.

Worked example (checked 2026-12-06): `RekklesNA/ProxmoxMCP-Plus` became
`im-xiangda-li/ProxmoxMCP-Plus`. It was a rename, not a transfer: same repo id
(988856738), same owner id (102507799), continuous history. `users/RekklesNA`
then returned 404 (unclaimed) and the old ghcr path answered anonymous pulls
with `DENIED`, which surfaced only as Renovate's "Failed to look up docker
package ... no-result" warning on the Dependency Dashboard (#1). Treat that
warning on an MCP image as a possible namespace event, not just a flaky lookup.

Checks when the warning appears, or before adopting any new MCP image:

- `gh api repos/<owner>/<repo> --jq '{full_name,id,owner_id:.owner.id}'` and
  compare the ids with what is recorded; a changed `full_name` with the same
  ids is a rename, a changed owner id is a transfer.
- `gh api users/<old-login>` (and `orgs/`): a 404 means the old name is
  claimable.
- Compare the image index digest of the pinned tag at the old and new path
  (`ghcr.io` token plus `/v2/<name>/manifests/<tag>`, accept header for the OCI
  index). Equal digests mean the same bytes, so repointing adopts no new code.
- Read the image's `org.opencontainers.image.source` label and the provenance
  build run; they should name the upstream repo.

### Auth ladder

Each step is an added file, not a redesign. Nothing about phase 1 forecloses them.

1. **None.** Internal-only, path-scoped route. Where we are.
2. **App-level token.** Most servers support one (`MCP_AUTH_TOKEN` +
   `X-MCP-AUTH` in `mcp-server-kubernetes`), read from a SOPS secret.
   Claude Desktop already runs through an `mcp-remote` bridge for reachability
   reasons (see above), so it carries the header via `--header` and costs
   nothing extra at this step. **"Most" is doing real work in that sentence —
   verify against the image's own source/README before assuming this step
   exists.** `playwright-mcp` has zero built-in auth of any kind (checked
   against upstream directly, not inferred), so for it this step doesn't
   exist at all; the real next rung for a server like that is step 3.
3. **Envoy `SecurityPolicy`** targeting the HTTPRoute (apiKeyAuth / JWT / OIDC /
   extAuth). Moves auth off the app and in front of it.
4. **`envoy-external` + Cloudflare Access.** See
   `docs/runbook-guacamole-cloudflare-access.md` for the established pattern.

### RBAC, for servers that call the Kubernetes API

Only `mcp-kubernetes` needs this today, but the reasoning generalises to any MCP
server holding credentials to something.

Its readonly mode leaves eight tools — `kubectl_get`, `kubectl_describe`,
`kubectl_logs`, `kubectl_context`, `kubectl_reconnect`, `explain_resource`,
`list_api_resources`, `ping` — and they are **generic over resource type**. So the
ClusterRole is the server's entire capability surface, not a supplement to a
fixed tool list. Anything omitted answers `Forbidden`.

Scope is built in two layers:

1. Bind the built-in **`view`** ClusterRole. It is `get`/`list`/`watch` only and
   excludes `secrets`, `pods/exec`, `pods/attach` and `pods/portforward` — every
   omission we wanted anyway. It also picks up the `aggregate-to-view` roles
   shipped by cert-manager, flux, flux-operator, knative and mariadb-operator.
2. A **supplement ClusterRole** for what `view` cannot reach: cluster-scoped kinds
   (nodes, PVs, storage, CRDs, ClusterIssuer) and the vendor CRD groups whose
   charts ship no aggregate-to-view role — Longhorn, Cilium, Prometheus, Envoy
   Gateway, external-dns, Multus, Knative operator, flux-operator's own
   `FluxInstance`/`FluxReport`.

Accepted trade-off: `view` widens on its own when a new operator ships an
aggregate-to-view role, so read access can grow without a PR here. Chosen over
hand-enumerating ~20 API groups that go stale on every operator install. The
first draft did exactly that and covered 5 of the cluster's 22 CRD groups.

Convention: name `apiGroups` explicitly, never `*`. `resources: ["*"]` within a
single named vendor group is fine — `view` itself does this.

## Known traps

All of these were hit for real on the first server.

**Two PRs editing `.mcp.json`/`settings.json` can merge "cleanly" into invalid
JSON.** Unlike `kubernetes/apps/mcp/kustomization.yaml` (append-only, so
parallel branches always show a visible conflict marker — trivial, both lines
wanted), these two files have entries that end in a closing brace. Two PRs
each inserting a new entry right before that brace, branched before either
merged, can have line-level diffs that don't textually overlap — so GitHub
merges both with **no conflict shown**, but the combined file is syntactically
broken (a missing `}`/comma). This happened for real merging the grafana and
playwright servers' client wiring back to back. `.mcp.json` failing to parse
means **no** MCP server loads, not just the newest one. Run
`python3 -m json.tool .mcp.json .claude/settings.json` after any merge that
touches either file alongside another recently-merged MCP PR — don't trust
"GitHub merged without a conflict" as proof the result is valid.

**Hostnames must be single-label.** The wildcard cert is
`["${SECRET_DOMAIN}", "*.${SECRET_DOMAIN}"]`, which does not cover a second
label. `anything.mcp.${SECRET_DOMAIN}` fails TLS in every client. Applies
repo-wide, not just to MCP.

**`Accept` must list both media types.** Responses are SSE. Omit
`text/event-stream` and you get a bare `406` with no explanation:

```sh
curl -sS -X POST https://mcp-kubernetes.${SECRET_DOMAIN}/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

**Host allow-lists take one value and lock out half your clients.**
`mcp-server-kubernetes` wraps `DNS_REBINDING_ALLOWED_HOST` as `[value]` with no
comma splitting, and the MCP SDK compares the `Host` header by exact string
including port, returning `403 Invalid Host header`. One value cannot cover both
the gateway hostname and the Service DNS name. We disable the check
(`DNS_REBINDING_PROTECTION: "false"`) because it is redundant where the threat is
real: a rebinding attack arrives with `Host: attacker.com`, matches no HTTPRoute,
and Envoy 404s it before the server sees it. Check for an equivalent setting on
every new image.

This is a category, not a one-off: `playwright-mcp`'s `--allowed-hosts` genuinely
takes a comma-separated list (no single-value bug), and it *still* defaulted to
rejecting Service DNS with a live `403` — confirmed via `task mcp:probe`, not
assumed. Binding `--host 0.0.0.0` widens what interface the server listens on;
it does not widen who it accepts requests *from*. Assume a restrictive default
until `task mcp:probe` proves otherwise, and when the flag does support a list,
name both callers explicitly (Service DNS with port, gateway hostname without)
rather than disabling the check.

**An `httpGet` probe can 403 itself against a host allow-list.** If an image
validates the `Host` header (`mcp-grafana`'s `--allowed-hosts`, and it
explicitly covers `/healthz` too — "enforced on every route on the listener"),
a plain `httpGet` liveness/readiness probe will likely fail against it:
kubelet defaults the `Host` header to **the pod IP** when the probe doesn't
override it, and a dynamic pod IP is never on the allow-list. Both probes
share the same failure, so the pod never goes Ready. Fix is one line, not a
reason to fall back to `tcpSocket` — but get the value exact, port included:

```yaml
httpGet:
  path: /healthz
  port: 3000
  httpHeaders:
    - name: Host
      value: mcp-<name>.mcp.svc.cluster.local:3000
```

Caught before deploy this time by reading the Kubernetes API reference for
`HTTPGetAction` rather than by watching a rollout hang — check for this
whenever a new server's healthz-equivalent shares a listener with a Host
allow-list. **The first pass at this fix on `mcp-grafana-lifeos`/`-monitoring`
still shipped broken**: the `httpHeaders` value omitted `:3000` while the
matching `--allowed-hosts` entry had it, and `mcp-grafana`'s check
(`slices.Contains(hosts, strings.ToLower(r.Host))`, no host/port splitting)
treats those as different strings — caught by Copilot's PR review, not by the
build. Whatever you put in `httpHeaders.Host` has to be byte-for-byte one of
the `--allowed-hosts` entries; a hostname that's merely *reasonable* isn't
enough.

**Don't guess the container UID.** A wrong `runAsUser` yields a pod that never
starts. "Deploy without it, then exec in and read it" only works if the pod
*can* start without it — it can't when `runAsNonRoot: true` is set (the
scaffold does this by default) and the image's `USER` is a **name**, not a
number: kubelet can't resolve "node" to a UID from image metadata, so it
refuses to start the container at all (`CreateContainerConfigError`, event
text `container has runAsNonRoot and image has non-numeric user (<name>),
cannot verify user is non-root`). Hit for real on `mcp-playwright`
(`node:22-bookworm-slim`, `USER node`). There is nothing running to `exec`
into in that state, so read the UID off a disposable pod instead — this
works whether or not the real Deployment ever came up, and needs no local
Docker:

```sh
kubectl -n mcp run mcp-uid-check --rm -it --restart=Never --image=<repo>:<tag> --command -- id
```

Once confirmed, pin `runAsUser`/`runAsGroup`/`fsGroup` explicitly; don't leave
`runAsNonRoot: true` unpaired with a UID as a "safe default" — for a
named-`USER` image it isn't a no-op, it's a guaranteed `CreateContainerConfigError`.

**Don't disable `readOnlyRootFilesystem`.** If the server needs scratch, find the
path it wanted and mount it. `mcp-kubernetes` shells out to kubectl, which writes
a discovery cache under `$HOME/.kube`; `persistence.tmp: {type: emptyDir}` plus
`HOME: /tmp` solves it. app-template mounts an unqualified volume at `/<name>`.

**Streamable HTTP does not necessarily pin sessions.** `mcp-server-kubernetes`
leaves `sessionIdGenerator` undefined, so it is stateless and would scale
horizontally; `replicas: 1` there is a load decision. supergateway with
`--stateful` is the opposite — one replica is a real constraint. Verify per image
rather than copying either comment, **and re-verify after a version bump**:
`prometheus-mcp-server` rejected a session-less request on 1.4.2 with
`PROMETHEUS_MCP_STATELESS_HTTP=true` set, and honours the same flag on 1.6.2. The
one-line test is `tools/list` with no `mcp-session-id` header.

**`/v2/<image>/tags/list` is paginated, and the truncation is silent.** GHCR
returns 100 tags by default with no marker in the body that more exist — reading
the tail of that page as "the newest tag" produced a confident, wrong conclusion
that this project had stopped publishing semver images. Pass `?n=1000`, or just
ask for the tag you want directly:

```sh
curl -sI -H "Authorization: Bearer $TOKEN" \
  https://ghcr.io/v2/<owner>/<image>/manifests/<tag>   # 200 means it exists
```

**Most per-image unknowns are answerable before you deploy.** `docker run` gives
you the UID (`--entrypoint sh -c id`), read-only-rootfs tolerance (`--read-only`
with no `--tmpfs`), the real memory floor (`docker stats`), the served path (the
startup log line), and host-allow-list behaviour (send a foreign `Host:` header).
Point `*_URL` at a public demo instance and you can exercise the actual tools too
— which is how `get_metric_metadata` was found to return empty. Doing this pass
removed every post-deploy round trip `mcp-prometheus` would otherwise have
needed.

**Templates live outside `kubernetes/`.** `scripts/kubeconform.sh` runs
`kustomize build` on every directory under `kubernetes/apps` containing a
`kustomization.yaml`, so placeholder manifests there would break `task validate`.
They live in `.taskfiles/mcp/resources/` instead.

## Per-server notes

Facts that belong to one image, verified when the server was onboarded. Re-check them after a version bump.

**mcp-proxmox** (`ProxmoxMCP-Plus` v0.7.2, repointed 2026-12-06). 65 tools; `MCP_TOOL_ALLOWLIST` serves 53 (no delete, restore, rollback, `download_*`, `execute_vm_command`). The allowlist is a server-side filter, not a boundary: the API token is, so scope it too (a `PVEAuditor` token makes every mutating tool 403). v0.5.14 had no allowlist; v0.7.x does.

- Run with `PROXMOX_MCP_MODE=mcp-http` and `MCP_TRANSPORT=STREAMABLE_HTTP`. The default mode is an OpenAPI bridge on 8811, a different surface. `MCP_API_KEY` is the bearer token (401 without it).
- `MCP_ALLOWED_HOSTS` takes a comma list of **bare hostnames**; a `host:*` form answers 421 to everything.
- `PROXMOX_TOKEN_NAME` is the bare token id (`mcp`), never `root@pam!mcp`: proxmoxer builds `PVEAPIToken={user}!{token_name}={value}` itself, so the full form doubles the user and 401s. Create the token with `pveum user token add root@pam mcp --privsep 0`; the UI checkbox defaults the other way and yields a token with no permissions. `GET /api2/json/access/permissions` shows the scope (roles on `/` means privsep is off).
- **n8n and Hermes are deliberately not wired to this server** (as of 2026-09-05; Claude Code and Claude Desktop are). Both run autonomously with no human approving each call, and this server can delete VMs. Wiring either needs an explicit owner decision, not a routine client-wiring PR. The bearer token enforces this, and so does the ingress rule in `networkpolicy.yaml`, which admits only the `envoy-internal` gateway to the Service. A pod can still go through the gateway's hostname, where the token is the only check.
- **Failover:** an HAProxy container in the pod listens on `127.0.0.1:8006` and passes TLS through to the first Proxmox host that is up, `vm01` first (`mcp-proxmox-haproxy` in `configmap.yaml`). TLS still verifies because every PVE host's certificate lists `127.0.0.1`. Tried locally on 2026-12-24 with an unreachable first host: the first request took 3s, later ones about 10ms. When a host joins or leaves Proxmox, change its address in the encrypted `kubernetes/apps/mcp/proxmox-hosts.sops.yaml` (this repo is public, so none goes in a manifest), then `configmap.yaml` and `networkpolicy.yaml` together. A missing key there renders as an empty address with no error. A virtual IP was the alternative; it would need keepalived on every host and its address in every certificate.
- Egress is limited to those hosts on 8006, with no DNS (`networkpolicy.yaml`). It does not limit what a compromised image does *through* the PVE API, which can fetch URLs for it; token scope is what limits that. A new hostname in the config needs a DNS rule. Tested in a scratch namespace on 2026-12-24: only the allowed Proxmox host answered, so a `/32` `ipBlock` does select a LAN host here. Any one host is enough for the whole cluster: the PVE API proxies calls for the others. The live pod has also started under the policy, and `get_nodes` answers (2026-12-24).
- It refuses `verify_ssl=false` outside dev mode, so mount Proxmox's cluster CA and point `REQUESTS_CA_BUNDLE` at it. The CA is fetchable through the API, no SSH: `GET /api2/json/nodes/<node>/certificates/info` returns `pve-root-ca.pem`; check it with `openssl verify -CAfile`.
- The SQLite job store needs a writable path (`PROXMOX_JOBS_SQLITE_PATH`) or it dies under `readOnlyRootFilesystem`. `COMMAND_POLICY_MODE` defaults to `deny_all`.
- Proxmox is its own cluster (vm01-vm08 on 2026-12-23, `vm04` being retired) hosting this cluster's five VMs; do not conflate the two. `vm01` is NXDOMAIN from public resolvers and in-cluster CoreDNS forwards to public resolvers, so pods address it by IP. The certificate SAN includes the IP, so TLS still verifies. Run `dig @1.1.1.1` on any LAN hostname before it goes into a manifest.

**mcp-freshrss** (`ni-c/freshrss-mcp` 0.3.2 behind `supergateway` 4.2.2, 2026-11-19).
Packaging is the [init-copy pattern](#the-init-copy-supergateway-pattern).

- Egress NetworkPolicy allows only CoreDNS and the `freshrss` pod on port 80.
- `FRESHRSS_URL=http://freshrss.default.svc.cluster.local`. FreshRSS has `BASE_URL` set to the external hostname; the greader endpoint `/api/greader.php` still answers `OK` over the Service (checked by port-forward; login with wrong credentials gave `401`). A real login was not tested: it needs the secret.
- Not read-only (`FRESHRSS_READ_ONLY` unset). `ELICITATION=false`.
- **Setup state:** FreshRSS "Allow API access" is enabled and the account is the dedicated `jake` user. `FRESHRSS_API_PASSWORD` (Settings > Profile > API management) and `SUPERGATEWAY_API_KEY` (`openssl rand -hex 32`) are in the encrypted `kubernetes/apps/mcp/mcp-freshrss/app/secret.sops.yaml`; `MCP_FRESHRSS_TOKEN` must equal the key. To rotate, set a new value, `sops --encrypt --in-place` the file, and re-export the token; reloader restarts the pod.
- **Known caveats (from the 2026-11-19 review, left as is):** (1) `envFrom` puts `SUPERGATEWAY_API_KEY` in the environment of the stdio child too; use `--apiKeyFile` on a secret volume if that ever matters. (2) `/healthz` defaults to `--healthCheck gateway`, so the pod stays Ready even if the ni-c child cannot start; `--healthCheck server` fixes that at the cost of spawning the child on every probe. (3) The paths `/app/dist/index.js` and `/usr/local/lib/node_modules/supergateway` are image internals: smoke-test a Renovate bump of either tag with the Docker recipe above. (4) `task mcp:new archetype=stdio` still scaffolds the older npx shape, not the init-copy pattern.
- **Tool traps found calling it from n8n (2026-12):**
  - `list_articles` does **not** honour `since` or `until`; filter on each article's `published` in code.
  - `mark_articles` with `read=true` is two calls, and the confirm token is held in the gateway's process memory for one session
    (5 minutes, one use). Two MCP Client nodes each open their own session, so the second fails with "The confirmation token is
    invalid, expired, or was issued for different arguments". Two ways work, and neither stores a second FreshRSS credential
    in n8n:
    - **Plain HTTP Request nodes (preferred: no model call, and no model handles the ids).** POST `initialize` with the full response
      on and keep its `mcp-session-id` header. POST `tools/call`, and take the token from the refusal text. POST the same arguments
      plus `confirm_token`. Then `DELETE` the session. Send that header on every call after the first, and
      `Accept: application/json, text/event-stream` on all of them (tested 2026-12-27).
    - An AI Agent node with only `mark_articles` attached, which makes both calls in one session.
  - **Over plain HTTP, a refused tool call is still HTTP 200.** The reply is event-stream text: parse its `data:` line and fail the run
    when `result.isError` is true, or a refused update looks like a success.
  - **A `freshrss-mcp` bump can break mark-read in n8n with nothing in the manifests to show it.** The
    [label workflow](n8n.md#the-freshrss-label-to-readwise-workflow) finds the token by matching `confirm_token="..."` in the refusal
    text. After a bump, label one article `readwise` and check that it ends up read and labelled `readwise-added`.
  - **Do not put the FreshRSS API password in a query string.** The Google Reader `ClientLogin` call (`/api/greader.php/accounts/ClientLogin?Email=...&Passwd=...`)
    works, but FreshRSS's access log records the request line and Alloy ships it to Loki. This happened once during testing
    (one line with `Passwd=`, 2026-11-19): **rotate the API password** (FreshRSS, Settings, Profile, API management; then the
    encrypted `secret.sops.yaml`) and treat the old value as exposed. Rotation was not confirmed when this was written; delete this sentence once it is.
    A `loki.process` drop rule for `Passwd=` lines would stop a repeat; test it as `kubernetes/apps/monitoring/alloy/AGENTS.md` describes.

**mcp-n8n** (`czlonkowski/n8n-mcp` 2.82.1, 2026-09-06). Tiers and tool filtering are in the Catalog row.

- **It cannot reach anything in-cluster until `WEBHOOK_SECURITY_MODE=permissive`.** The default `strict` refuses every private IP (`moderate` only relaxes localhost). The symptom is a tool call returning `SSRF protection: Private IP addresses not allowed` while the pod looks healthy: probes pass and `tools/list` works. Pair the flag with a NetworkPolicy (egress to CoreDNS and the one backend) so the protection moves to Cilium instead of being dropped. For any MCP server fronting an internal service, make one real tool call before believing it works.
- Telemetry is on by default and feeds their ML training. `N8N_MCP_TELEMETRY_DISABLED=true` turns it off (and stops a `$HOME` mkdir that fails under `readOnlyRootFilesystem`).
- n8n workflows have no Git copy: they live in SQLite on the PVC, so an AI-driven edit cannot be reverted short of a Longhorn restore. That is why this server ships with deletes disabled.
- n8n serves cleartext HTTP on port 443. `N8N_PROTOCOL: https` without `N8N_SSL_KEY`/`N8N_SSL_CERT` only shapes generated URLs, so in-cluster callers use `http://n8n.default.svc.cluster.local:443` and n8n's own ServiceMonitor uses `scheme: http`. It looks like a typo in review; it is not.

**mcp-grafana** (`grafana/mcp-grafana`, onboarded 2026-08-29; the lifeos and monitoring entries in the Catalog). Traps for the next native-http server:

- The image's Dockerfile `ENTRYPOINT` hardcodes `sse` with no `CMD`, so getting `streamable-http` needs a full `command:` override in the HelmRelease, not just `args:`.
- `hub.docker.com/r/mcp/grafana` (Docker's MCP-catalog mirror, the one a user will naturally link) publishes **only `latest`**, no versioned tags, while `docker.io/grafana/mcp-grafana` has real semver tags. Same content; only the latter is Renovate-trackable. Check a catalog mirror's tag list before assuming it versions like every other image here.
- Both Deployments carry `reloader.stakater.com/auto: "true"` (on `controllers.main.annotations`) because they read credentials from a `secretKeyRef`; the Viewer-role service account tokens cannot be created from the repo (Administration, Service accounts, in each Grafana's own UI), so a new instance ships a placeholder `ENC[...]` value and a comment saying who fills it.
- The server needs a full `initialize` handshake: a bare `tools/list` 404s on a healthy pod (see *Verifying*).
- Three tools call grafana.com directly instead of the configured Grafana: `search_docs`, `get_doc` and `search_plugin_information` (2.8.0 source). The egress policies block it, so `--disable-docs` removes the first two; the third stays listed and times out, because `--disable-plugin` would also drop `get_plugin`, which works.

**mcp-postgres** (`crystaldba/postgres-mcp` 0.3.0, onboarded 2026-08-29). The one server on SSE instead of the Streamable-HTTP contract, a deliberate owner decision.

- **Why SSE:** the published tags (0.3.0, May 2025, still the latest release) support only `stdio` and `sse`; Streamable HTTP is an unmerged upstream PR (`crystaldba/postgres-mcp#78`, still open). The alternatives offered were a custom supergateway-wrapped image or a thinner native-HTTP server (read-only query and schema tools only, no published image); the owner kept this image for its toolset (EXPLAIN, index and health analysis) without a build to maintain. Revisit when upstream ships a released streamable-http tag: swap the `args`, drop the second HTTPRoute rule, rejoin the contract above.
- **SSE mounts two routes**, `GET /sse` (the event stream) and `POST /messages/`, so the HTTPRoute has two path-scoped rules. The probe is TCP because `GET /sse` never completes, and `task mcp:probe` reports a `404` for this app by design.
- **The process does not bind its port until a database connection succeeds.** It logs "Starting PostgreSQL MCP Server" and loops connection warnings with nothing listening until `DATABASE_URI` answers, so a database problem presents as a failing probe. The egress policy (CoreDNS and the `postgres` instances on 5432) can cause the same symptom if it stops matching.
- It runs as root by default (no `USER`) but works with `--read-only` and `--user 65534:65534`, so no persistence block is needed.
- **Dedicated `mcp_postgres` login role, not shared with `lifeos_reader`:** revoking MCP access later is a one-line diff to the cluster's managed roles and its own GRANT lines in the warehouse schema, without touching Grafana's reader. Same scope in practice (SELECT on `core` and `mart`). Two SOPS secrets must hold the **same** credential: the CNPG-side role secret and the MCP-side `DATABASE_URI`. Client wiring is `"type": "sse"` in `.mcp.json`, which Claude Code supports as a type distinct from `http`.
- **Not set up:** `get_top_queries` and index tuning need `pg_stat_statements` and `hypopg` in the `lifeos` database and `pg_read_all_stats` for `mcp_postgres`. Restricted query and EXPLAIN access works without them.
- **Known upstream bug, not a cluster fault (diagnosed 2026-09-05):** intermittent `RuntimeError: Received request before initialization was complete` kills one SSE session whenever a client's first `POST /messages/?session_id=...` arrives before that session's `initialize` completes; the client must open a fresh `GET /sse`. It matches `modelcontextprotocol/python-sdk#2214` (a client reconnects without redoing `initialize`) and the open `python-sdk#423`; the fix that returns `INVALID_REQUEST` instead of crashing (`python-sdk#2411`) was still unmerged. It does not crash the pod and happens before any query, so it says nothing about the database, grants or auth. The user-visible symptom is a dropped tool call after a reconnect. **If "malfunctioning" is reported:** check pod restarts and CNPG health first, then grep the pod log for that exact `RuntimeError` to confirm.
- **Decision (owner, 2026-09-05): leave as is and monitor.** Rebuilding a patched image was considered and not done: `postgres-mcp` pins `mcp[cli]>=1.5.0` with no upper bound, so a rebuild that ignores its lockfile would jump to the 2.x SDK against code written for 1.5, an untested API change, and a forked image reverses the "no extra build" choice above. Do not propose it again unprompted.
- The server cannot tell which client is reconnecting badly: every request arrives from an `envoy-internal` pod IP, because all clients (n8n and Hermes in-cluster, Claude Code and Desktop external) go through that gateway. Finding the culprit would need Envoy access logs correlated by timestamp.

**Plaintext staging files.** Filling a SOPS secret by hand can leave `*.sops.tmp.yaml` in the working tree. On 2026-09-06 that happened for both mcp-proxmox (with the full-privilege token) and mcp-n8n, in a public repo with nothing in `.gitignore` covering it. Neither was committed, and `*.tmp.yaml` is now ignored. After any secret fill, check `git status` for stray `.tmp` or `.dec` files, and never `git add -A` without reading the staged list.

**`git commit -a` also publishes a half-filled secret.** On 2026-11-19 a `commit -am` for an unrelated docs fix swept in an in-progress `secret.sops.yaml` whose values were still plaintext, and pushed it to a public PR branch. Both values (the bearer key and the FreshRSS API password) had to be rotated and the branch squashed and force-pushed. Commit by path (`git commit -m ... -- <paths>`), never `-a`, while a secret file is being filled; and encrypt in a scratch copy or commit nothing until `sops` has run.

**Shell traps when handing over commands.** In zsh, a command containing `!` inside double quotes (`-H "Authorization: PVEAPIToken=root@pam!mcp=..."`) dies with `event not found` before it runs; use single quotes, or better, have the command read the value from sops so it never reaches shell history. And `kubectl run -i` races its own attach and silently drops whatever the container writes before the stream is up: a diagnostic pod that prints immediately needs a leading `sleep`, or must batch its output at the end (it left a blank column in `mcp-probe.sh`).

## Verifying

```sh
task mcp:probe   # a real initialize -> tools/list handshake against every MCP Service
```

Does a full `initialize` first and carries the returned `Mcp-Session-Id` into
`tools/list`, not a bare `tools/list` — some servers (`mcp-grafana`, confirmed
by hand) are session-stateful and 404 a session-less request even though
they're completely healthy. `initialize` is the actual first message of the
protocol regardless, so this is correct for every server here, not a
workaround for one of them.

Expects `200` from each. A `406` means the `Accept` header was lost; a `403`
means a host allow-list is rejecting the Service DNS name; a `401` means
caller auth is required and working as intended (auth-ladder step 2+,
e.g. `mcp-grafana-lifeos` — this only proves the *check* is enforced, not that
a specific token is valid; use a real client for that). `mcp-postgres` is a
known, separate exception here: its `404` is the SSE/`/mcp`-path deviation
documented in its own `helmrelease.yaml`, not a probe bug — it'll resolve on
its own once that app rejoins the Streamable-HTTP contract.

For a server that reaches the Kubernetes API, the end-to-end check is a real
query — it exercises RBAC, the ServiceAccount token and the transport at once:

```sh
curl -sS -X POST https://mcp-kubernetes.${SECRET_DOMAIN}/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kubectl_get","arguments":{"resourceType":"nodes","output":"name"}}}'
```

To check what a ServiceAccount may read, query the group rather than the kind —
wildcard grants print as `*.<group>`, so grepping for a resource name finds
nothing even when access works:

```sh
kubectl auth can-i --list --as=system:serviceaccount:mcp:mcp-kubernetes | grep longhorn
```

## Catalog

| App | Archetype | Auth | Notes |
|---|---|---|---|
| `mcp/mcp-kubernetes` | native-http | none (phase 1) | Read-only cluster access |
| `mcp/mcp-prometheus` | native-http | none (phase 1) | Queries **Thanos Query**, not Prometheus, so history reaches past local TSDB retention. Instant queries on data older than about 3 days read 5m samples and its tools cannot ask for raw: use the Grafana MCP's `grafana_api_request` with `max_source_resolution=0s` ([runbook-thanos-query-memory](runbook-thanos-query-memory.md#long-window-instant-queries)). `get_metric_metadata` returns empty even against a healthy Prometheus — 5 of its 6 tools are useful |
| `mcp/mcp-grafana-lifeos` | native-http | **step 2** (`MCP_GRAFANA_SERVER_TOKEN` bearer) | `grafana/mcp-grafana` against the LifeOS Grafana. `--disable-write`, Viewer-role service account token. Jumped straight to step 2 — its "LifeOS Warehouse" datasource is `access: proxy` Postgres, so a query tool reads that DB with Grafana's own stored credentials; that's a materially bigger exposure than "read some dashboards" |
| `mcp/mcp-grafana-monitoring` | native-http | none (phase 1) | Same image against the kube-prometheus-stack Grafana. Upstream connects to one Grafana per process — two deployments, not one with two URLs |
| `mcp/mcp-playwright` | native-http | none — **ceiling, not phase 1** | `@playwright/mcp` official image. Zero built-in auth upstream (verified against source/README), so there is no app-level-token step 2 for this server; real caller-auth needs an Envoy `SecurityPolicy` (step 3). `--isolated` (no persisted profile/PVC), `--caps vision,pdf` beyond the core toolset, chromium only (the only browser the Docker image bundles). A full browser, not a read-only query against one backend — bigger exposure than its siblings; revisit before anything less trusted reaches this endpoint. Egress-restricted via `networkpolicy.yaml` (DNS and public addresses only; every private range is blocked) so it can't be used to pivot into internal services even while unauthenticated — a separate axis from the still-open auth question |
| `mcp/mcp-proxmox` | native-http | **step 2** (`MCP_API_KEY` bearer) | `im-xiangda-li/ProxmoxMCP-Plus` (was `RekklesNA`) against the Proxmox cluster. **The only server here that can disrupt infrastructure** — 53 of 65 tools served via `MCP_TOOL_ALLOWLIST` (delete, restore and `execute_vm_command` excluded; `stop_vm`, `reset_vm`, `migrate_vm` and `update_vm_config` remain), and the guests include this cluster's own five VMs. Shipped with a full-privilege API token by explicit decision, so the credential is the boundary: a `PVEAuditor` token makes every mutating tool 403 with no manifest change. `COMMAND_POLICY_MODE=deny_all` gates command execution separately. DNS-rebinding protection stays **on** — its allow-list takes a comma list, unlike `mcp-kubernetes` |
| `mcp/mcp-n8n` | native-http | **step 2** (`AUTH_TOKEN` bearer) | `czlonkowski/n8n-mcp`. Two tiers gated by `N8N_API_KEY`: without it, 7 read-only reference tools that never touch the instance; with it, 28 that act on real workflows. Ships in a middle tier — `DISABLED_TOOLS` drops `n8n_delete_workflow` and `n8n_manage_credentials`, and `DISABLED_TOOL_OPERATIONS` strips the `delete` operations buried inside `n8n_executions`, `n8n_manage_folders`, `n8n_manage_datatable` and `n8n_manage_agents`. **n8n's workflows exist only on its PVC, with no copy in Git**, so an unwanted edit has no `git revert` — recovery is a Longhorn restore. Telemetry is on by default upstream and feeds their ML training; disabled here |
| `mcp/mcp-freshrss` | stdio via supergateway (init-copy) | **step 2** (`SUPERGATEWAY_API_KEY` bearer) | `ni-c/freshrss-mcp` against the in-cluster FreshRSS, user `jake`, all 16 tools (full management, not read-only). First supergateway app; see [the pattern](#the-init-copy-supergateway-pattern). Egress limited to CoreDNS and FreshRSS |
| `mcp/mcp-postgres` | **SSE** (the one exception to the contract) | none (phase 1) | `crystaldba/postgres-mcp` in `--access-mode=restricted` against the CNPG `postgres` cluster, database `lifeos`, as the dedicated `mcp_postgres` role (SELECT on `core` and `mart`, never `raw`). Transport and known issue: see *Per-server notes* |
| `default/obsidian` | — | none | Existing app exposing `/mcp` at `obsidian-mcp.${SECRET_DOMAIN}` |
