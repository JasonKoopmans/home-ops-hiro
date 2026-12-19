# Local LLM on the Mac Pro (`default/llm`)

> **Status:** manifests written 2026-12-19. The server is a Proxmox VM outside this cluster; the cluster provides the URL and access control.

| | |
|---|---|
| URL, for pods and LAN clients | `https://llm.${SECRET_DOMAIN}/v1` (OpenAI-compatible) |
| Model name | `qwen3-8b` (Qwen3-8B Q4_K_M, 16k context, one request at a time) |
| Auth | `Authorization: Bearer <that app's own key>` |
| Backend | `llama-server.service` in VM 113 `trashcan-ai` on `vm08`, port 8080, on two FirePro D700s through Vulkan. Address 192.168.1.33 |
| Rebuild or add a machine | [runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md) |
| Speed | about 20 tokens/s generation, 137 tokens/s prompt (`llama-bench`, 2026-12-19) |

## How it fits together

1. `envoy-internal` receives the request. The `SecurityPolicy` checks the caller's key against the `llm-client-keys` Secret and removes it.
2. The `HTTPRouteFilter` adds the backend's own key (`llm-backend-key`). No app ever holds that key.
3. A Service with a hand-written `EndpointSlice` points at the VM. Envoy Gateway cannot resolve `ExternalName` backends.

Only `/v1` is routed. To move the model to another machine, change the address in `service.yaml`; no client changes.

**Why CoreDNS has a `hosts` entry for this one name:** pods resolve through public DNS, where internal-only hostnames do not exist
([mcp-onboarding](mcp-onboarding.md), *Client wiring*). The entry lets pods and LAN clients share one URL and one set of keys.

## Which DNS answers what

Checked 2026-12-19 with `dig` against each resolver.

| Resolver | Serves | Maintained by |
|---|---|---|
| Cloudflare | public names (`envoy-external` routes) | external-dns, from HTTPRoutes |
| k8s-gateway (192.168.25.100) | every HTTPRoute hostname, for the LAN | automatic, from HTTPRoutes |
| OPNsense | LAN machines; forwards the domain to k8s-gateway | DHCP and host entries on the router |
| CoreDNS | `cluster.local` for pods; everything else goes to public DNS | Git |

Pods should call cluster apps by Service DNS. Add a CoreDNS `hosts` entry only when a pod must go through the gateway, as here for the
per-app keys. The entry uses `${ENVOY_INTERNAL_ADDR}`, so it follows the gateway address; only the hostname is written twice.

If more than two or three names need this, forward the whole domain from CoreDNS to k8s-gateway instead. That needs no list, but
k8s-gateway is then authoritative for pods: names that exist only in Cloudflare return NXDOMAIN, its MX answer is empty, and
`envoy-external` names resolve to the LAN address, so check pods' egress policies first. cert-manager is unaffected (DNS over HTTPS to Cloudflare).

## Concurrency and other models

Not tried on this hardware. Flags are from the upstream `llama-server` README (2026-12-19); check `--help` on the installed build.

- The model is split by layer across both cards, so one request uses both cards in turn.
- `-np 2 -c 32768` would serve two requests at once with 16k context each. Estimated VRAM is about 10 of 12 GB. Measure before keeping it.
- One 8B copy per card leaves room for only a small context. Separate servers suit smaller models.
- Router mode (`--models-preset`, `--models-max 1`) lets one server swap models by the request's `model` field. URL and keys stay the same.

## Compared with the in-cluster Ollama

Measured 2026-12-19 with prompts of about 360 tokens, one run on Ollama and two here.

| | Prompt, tokens/s | Generation, tokens/s |
|---|---|---|
| Mac Pro, `qwen3-8b`, through the gateway | 117 to 121 | 17 to 20 |
| `default/ollama`, `qwen3:4b-instruct-2507-q4_K_M`, 2 CPU | 17 | 5 |

Ollama also took 29 s to load its model on that first request, and its context is capped at 4,096 tokens.

## Keys

`sops edit kubernetes/apps/default/llm/app/secret.sops.yaml`. In `llm-client-keys`, each entry is `<app name>: <key>`. Add an entry
to admit an app and delete it to revoke one. Envoy forwards the app name to the backend as `x-llm-client`.

Store client keys bare, without `Bearer `. Envoy strips that prefix from the caller's header before comparing (tested on Envoy 1.40.2,
2026-12-19), so a stored prefix would never match.

`llm-backend-key` must match `/etc/llama-server/api-key` on the VM, with `Bearer ` in front.

## Traps

- **A 401 from Envoy reads `Client authentication failed.`** Any other 401 comes from llama-server and means `llm-backend-key` is wrong.
- **The VM address is fixed in Git.** It needs a DHCP reservation on the router.
- **Do not run other GPU work while the service is up.** It holds most of the VRAM, and overcommitting VRAM has crashed this machine.
  Stop `llama-server` before running `llama-bench`.
- **The hop from Envoy to the VM is plain HTTP.** Prompts, answers and the backend key cross the network unencrypted between the gateway
  and 192.168.1.33:8080 (checked 2026-12-19). Closing this needs TLS in `llama-server` and a `BackendTLSPolicy`. If the backend key
  leaks, replace it on the VM and in `llm-backend-key`; revoking app keys does not help.
- **Nothing here is highly available.** When `vm08` or the VM is down, callers get a 503 or a timeout. Apps need their own fallback.
