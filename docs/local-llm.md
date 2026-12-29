# Local LLM on the Mac Pro (`default/llm`)

> **Status:** live since 2026-12-21. The server is a Proxmox VM outside this cluster; the cluster provides the URL and access control.

| | |
|---|---|
| URL, for pods and LAN clients | `https://llm.${SECRET_DOMAIN}/v1` (OpenAI-compatible) |
| Model name | `qwen3-8b` (Qwen3-8B Q4_K_M, 32k context, one request at a time) |
| Auth | `Authorization: Bearer <that app's own key>` |
| Backend | `llama-server.service` in VM 113 `trashcan-ai` on `vm08`, port 8080, on two FirePro D700s through Vulkan. Address 192.168.1.33 |
| Rebuild or add a machine | [runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md) |
| How it came to be, what was rejected | [local-llm-history](local-llm-history.md) |
| Speed | about 20 tokens/s generation, 137 tokens/s prompt (`llama-bench`, 2026-12-19) |

## How it fits together

1. `envoy-internal` receives the request. The `SecurityPolicy` checks the caller's key against the `llm-client-keys` Secret and removes it.
   See *Keys* below: the stored key is bare, no `Bearer ` prefix, because Envoy strips that prefix before comparing
   (tested on Envoy 1.40.2, 2026-12-19 — this is the actual verification, not a re-derivation).
2. The `HTTPRouteFilter` adds the backend's own key (`llm-gateway-key`). No app ever holds that key.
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

Not tried on this hardware: `-np 2` and router mode. The 4B model at long context was measured (below). Flags are from the upstream `llama-server` README (2026-12-19); check `--help` on the installed build.

- The model is split by layer across both cards, so one request uses both cards in turn.
- **Context is 32,768** (`-c`, raised from 16,384 on 2026-12-28; set as `ai_server_llama_ctx` in the private repo). Measured after the change:
  4.7 of 6 GiB VRAM used on each card (3.5 and 3.6 GiB at 16k), 20 tokens/s in the role's speed check, no `amdgpu` errors. A long prompt that
  fills the context has not been run.
- `-np 2` would serve two requests at once, splitting that context into 16k each. Not tried.
- One 8B copy per card leaves room for only a small context. Separate servers suit smaller models.
- Router mode (`--models-preset`, `--models-max 1`) lets one server swap models by the request's `model` field. URL and keys stay the same.

## Compared with the in-cluster Ollama

Measured 2026-12-19 with prompts of about 360 tokens, one run on Ollama and two here.

| | Prompt, tokens/s | Generation, tokens/s |
|---|---|---|
| Mac Pro, `qwen3-8b`, through the gateway | 117 to 121 | 17 to 20 |
| `default/ollama`, `qwen3:4b-instruct-2507-q4_K_M`, 2 CPU | 17 | 5 |

Ollama also took 29 s to load its model on that first request, and its context is capped at 4,096 tokens.

**Parked 2026-12-23:** `default/ollama` is at 0 replicas and keeps its model on its PVC. To bring it back set `replicas: 1` in its
HelmRelease; until then `ollama.default.svc.cluster.local` has no endpoints.

## Decisions and open choices

Researched 2026-12-19. Nothing in this section is built unless it says so.

- **Fail over, do not balance.** The two servers differ about fourfold in speed, so balancing would make random requests slow. Envoy can
  prefer the Mac Pro and fall back to Ollama when its health check fails. That needs one model name on both, Ollama's NetworkPolicy opened
  to Envoy, and callers that fit Ollama's 4,096-token context.
- **Limit callers in Envoy first.** Built: see *Limits*. It needs no Redis or database.
- **LiteLLM is deferred.** It adds token budgets and per-key limits, and needs Postgres. Two critical advisories were published on
  2026-12-18, one an unauthenticated admin takeover. Look again only if token budgets are needed, and read its advisories first.
- **Hermes needs about 64K of context.** Its docs give every recommended model at least that, and users report an error below 64,000.
  Qwen3-8B is built for 40,960. Qwen3-4B-2507 at 64K with an 8-bit cache is calculated at about 7 of 12 GB; Qwen3-30B-A3B at about 20 GB,
  so its expert layers must stay in RAM. Long prompts are the slow part: 10 to 20k tokens take 1.5 to 3 minutes at 120 tokens/s.
  **Measured 2026-12-20: this machine is too slow for Hermes at long context.** The 4B model at 64K fits (about 4 GB per card), but
  writing fell from 21 tokens/s at 4K to 13 at 16K and 8.6 at 32K, and reading a 32K prompt from cold took 5m39s
  (`guest-context-bench.py`, [runbook](runbook-mac-pro-llm-node.md), *Compare models at long context*; the 61K step and the 8B runs were stopped).
  The 30B was not measured. Keep this endpoint for short jobs, under about 8K tokens, and give Hermes a hosted model.
- **Images: CPU only for now** (revisit register #34). Others report that `stable-diffusion.cpp` through Vulkan gives mirrored, wrong images on these cards,
  while the CPU backend is correct; a long GPU run hung a card here on 2026-12-20; and the LLM holds most of the VRAM. Moving image work to the
  GPU needs a same-seed CPU against GPU comparison with the LLM stopped.
  Measured here on the CPU (2026-12-21, 512x512): SD-Turbo 36 s for 1 step and 61 s for 4; SDXL-Turbo 42 s and 82 s, all correct images.
  With the tiny decoder (`--taesd`) those fall to 13 s and 38 s, and 19 s and 59 s, with a small loss of fine texture.
  That is usable for occasional images. Earlier figures for SD1.5 at 20 steps (about 8 minutes) and SDXL at 25 steps (about 53) were others'.
  Image work on the GPUs cannot run while `llama-server` holds the VRAM.
- **Almost nothing calls a local model yet.** Ollama's logs held one generation request in the 14 days to 2026-12-19, and it was a benchmark. The
  n8n workflow that uses it, "Readwise Flows", is inactive.

## n8n Agents

n8n's Agents (not the AI Agent workflow node) can run on this endpoint for short jobs. One test agent with one read-only tool
worked on n8n 3.7.5 (checked 2026-12-26).

| Setting | Value |
|---|---|
| Credential type | **NVIDIA Nemotron** (`nvidiaApi`), Base URL `https://llm.${SECRET_DOMAIN}/v1`, API key: the `n8n` client key |
| Model | `nvidia/qwen3-8b`. The editor's model picker cannot enter it; set it through the Agent API (`config.patch` on `/model`) |
| Memory | off |

- **The name is only a label.** The `nvidia` provider speaks chat completions only and its credential has an editable Base URL, so nothing goes to NVIDIA.
- **The `openai` provider does not work here.** With a custom Base URL it tries `/v1/responses` first. `llama-server` answers it, but the reply fails n8n's
  validation (`Type validation failed`, on the `response.created` event). From the source, n8n falls back to chat completions only when the route is reported missing.
- **Check the model and memory after saving in the editor.** It replaced the model twice and turned memory back on.
- **A Bearer Auth credential, as the HTTP Request node uses, is the wrong type** for an Agent's model.

Not tried: the `ollama` provider, which 3.7.5 includes and which also uses chat completions (read from the source).

One turn (a question, one tool call with a list of about 35 names, the answer), from the `llama-server` log. The two runs differ in
cache state, so their times do not compare directly.

| Measure | 2026-12-26, 16k | 2026-12-28, 32k |
|---|---|---|
| Tokens before the tool result | about 6,000, already cached | 6,111, read from cold in 39 s |
| Context at the end of the turn | 8,172 | 8,316 |
| After the first call: read the tool result and answer | about 38 s, 312 tokens out | about 31 s, 169 tokens out |
| Whole turn | about 42 s | about 74 s |
| Generation | about 17 tokens/s | 17 tokens/s |

- **One small tool call reaches the 8K guideline.** At 32k a longer tool result fits, but reading it is slow (the second run read the
  list at about 96 tokens/s). Tools that return article text have not been tried.
- **With nothing cached, a turn like this takes about 75 seconds** (one run).
- VRAM peaked at 4.7 to 4.8 of 6 GiB per card during the 32k run.
- The instructions are under 100 tokens, so nearly all of the first 6,000 come from elsewhere.
- **Not measured:** what makes up the 6,000 tokens, including whether tools blocked in `toolPermissions` still count.
- The model ignored an instruction to answer in three lines.
- **Observation memory starts compacting at 50,000 tokens** by default (n8n 3.4.5 source), past this context. Lower the threshold before turning memory on.

### How well it does real tasks

Tried 2026-12-29, through the Agent API, one or two runs each, so this says what can go wrong and not how often.

| Asked | Result |
|---|---|
| "Summarize the latest release notes" (FreshRSS) | Versions and dates correct, but all from one product, although newer releases of others existed. It did not say so. Context 12,583 tokens, about 2 minutes |
| "Summarize the latest Longhorn release notes", feed id in the instructions | First try put the feed id in the wrong argument and answered with advice on fixing the call. With an example call in the instructions: correct versions and dates, about 100 s, 10,321 tokens. It dropped a warning about rebooting nodes and listed dev builds as releases |
| Free 5 PM slots, Tuesday to Thursday, "in about 4 weeks" (Google Calendar availability) | Wrong. It searched about 2 weeks ahead, gave wrong weekdays and offered times nobody asked for, despite today's date being in the instructions. About 70 s |
| The same, with the three dates written out | Said all three were free. Not checked against the calendar |

- **Do not leave date arithmetic to the model.** Compute the dates before the prompt, in a workflow.
- **Give exact tool arguments** as an example in the instructions. Parameter descriptions alone were not enough.
- **"Call the tool once" was not obeyed** in the first release-note run or the unaided calendar run.
- **The calendar tool was the Google Calendar node** with the `availability` operation, which can only read busy periods.
- **Listing every feed would not fit well.** With about 200 feeds that answer is too large to spend context on, so put the ids that matter in the instructions.

## Limits

Set in `backendtrafficpolicy.yaml`, written 2026-12-19. The numbers are guesses until there is real traffic.

| Limit | Value, per Envoy replica | Caller sees |
|---|---|---|
| Requests per app | 30 a minute | 429 `local_rate_limited`, with `Retry-After` |
| Requests at once, all apps together | 2 | 503 straight away |
| Time for one request | 10 minutes | 504 |

- **Counts are per replica, and there are 3.** The real ceiling is between one and three times these values.
- **They count requests, not tokens.** One very long prompt still holds the server, and others wait behind it.
- **An app that sends several calls in parallel can get a 503.** It should send one at a time, or wait and retry.
- **Why a timeout:** the Gateway sets none, so a request to a GPU that hangs mid-answer would hold one of the 2 places until the client gave up.
- **`mergeType` must stay.** Without it this policy replaces the Gateway's, including the `requestTimeout: 0s` that lets long answers finish.
- Tested on Envoy 1.40.2 with the same settings written by hand (2026-12-19): 2 of 8 parallel calls passed, the 31st call in a minute got 429, a
  second app was unaffected, and a caller that faked `x-llm-client` was still counted as itself.
- **The per-app bucket depends on filter order.** Envoy Gateway v1.10.1 puts `api_key_auth` (order 7) before `local_ratelimit` (302)
  in `newOrderedHTTPFilter`, [internal/xds/translator/httpfilters.go](https://github.com/envoyproxy/gateway/blob/v1.10.1/internal/xds/translator/httpfilters.go),
  so the header is set and sanitized before the limit reads it. Re-check after an Envoy Gateway upgrade.
- **Tested on the live route, 2026-12-21**, with the `laptop` key:
  - 120 `/v1/models` calls in a row: 92 got 200 and 28 got 429 with `retry-after: 1`. That fits 30 a minute on each of 3 replicas.
  - With that quota used up, 5 more calls with a faked `x-llm-client: n8n` all got 429. A wrong key got 401.
  - 6 generations at once: 5 got 200 and 1 got 503 straight away. The 5 finished one after another, from 3.6 s to 15.7 s.
  - The 10-minute timeout was checked 2026-12-21 in the live config only: one `envoy-internal` replica has `timeout: 600s` on the `llm` route. Nobody held a request for 10 minutes.

## Monitoring

Six blackbox probes (`monitoring/blackbox-exporter/app/probe-llm.yaml`) and eight alerts, all warnings (`prometheusrule-llm.yaml`) (checked 2026-12-22). These two probes
cover the LLM itself; the authentication probe and the VM's alerts are in the next section, and the three image probes are under *Images*.

| Probe | Every | Checks | Alert |
|---|---|---|---|
| `llm-health` | 30 s | `/health` on the VM, through the `llm` Service | `LlmServerDown` after 5 minutes |
| `llm-generate` | 2 min | a one-token answer through the gateway, with the `monitoring` client key | `LlmNotAnswering` after 10 minutes, only while `/health` is ok |

`LlmNotAnswering` is the hung-GPU signal: `/health` stays ok while the cards cannot answer. A wrong key, route or model name fires it too.
The probe's key is in two Secrets, `llm-client-keys` (`monitoring`) and `blackbox-llm-key` in `monitoring`; change both together. The model
name is written in the probe module, so change it there when `ALIAS` changes. Silence `LlmServerDown` before a planned stop.

Tested 2026-12-20: promtool unit tests (including one slow job that blocks the probe for 8 minutes without an alert), and blackbox v0.29.1
against a fake server for healthy, loading, hung, wrong-key and gone.

Checked live 2026-12-21: both probes succeed (`llm-generate` took 0.76 s), and all three rules are loaded with no evaluation errors.
Checked live 2026-12-22: stopping `llama-server` on the VM at 15:24 UTC made `LlmServerDown` fire in Prometheus by 15:29 (not yet at 15:28); the stop and
start lines were in Loki; after the start nothing fired, and `LlmNotAnswering` never did. Telegram got no message, as designed: the alert
fired for about a minute, and warnings wait 5 minutes (`groupWait` in `alertmanagerconfig.yaml`) before the first message. In a real outage expect one about
10 minutes after the server stops. Delivery of this alert to Telegram is therefore not tested; other alerts do arrive there.
`LlmAuthMissing` is not tested live, because that would mean removing the SecurityPolicy and opening the endpoint; promtool covers it.

**Known gap:** no check reads the GPU clocks directly any more (the old `guest-build.sh` bench did). `ai:check` has only the 18 tokens/s floor and the
kernel log check for `amdgpu` errors; nobody has tested that these catch a card stuck at low clocks (2026-12-22).

### The AI VM and the authentication probe

Added 2026-12-22. `trashcan-ai` and `vm08` push metrics and logs with Alloy (the `alloy` role in the private repository), so they have no `up` series: a
silent host is caught by `absent()`, not `up == 0`. The existing host alerts select `job="node-exporter"` and do not cover them.

| Probe or alert | Checks |
|---|---|
| `llm-auth` (60 s) | a call to `/v1/models` through the gateway **without** a key must give 401 |
| `LlmAuthMissing` | the call gives a status other than 401 (and is below 500) for 5 minutes: the SecurityPolicy is missing and the endpoint is open. The gateway adds the VM's key to every call it lets through |
| `AiVmMetricsMissing` | `node_uname_info{host="trashcan-ai"}` has been absent for 15 minutes |
| `AiVmDiskFilling` | less than 10% free on `/` for 30 minutes |
| `AiVmServiceFailed` | a failed unit on the VM other than `llama-server` and `sd-server`, which have probes (`nginx`, `alloy`, `ufw`, `apt-daily-upgrade`) |

`LlmAuthMissing` also watches the image route (`llm-images-auth`). `LlmProbeMissing` fires when any of the six probes has sent no result for 15 minutes. The dashboard `grafana-dashboard-llm.yaml` shows requests, tokens per second, queue, GPU memory and temperature, CPU,
memory and disk. No temperature alert yet: two weeks of data first.

Queries, run against Prometheus and Loki on the home network (`https://prometheus.<domain>`, `https://loki.<domain>`; checked 2026-12-22):

| Question | Query |
|---|---|
| Is the VM sending? | `node_uname_info{host=~"trashcan-ai\|vm08"}` |
| Is the server up? | `node_systemd_unit_state{host="trashcan-ai", name="llama-server.service", state="active"}` (value 1) |
| Tokens produced | `llamacpp:tokens_predicted_total` |
| GPU temperature | `node_hwmon_temp_celsius{host="trashcan-ai"}` |
| GPU memory | `node_drm_memory_vram_used_bytes{host="trashcan-ai"}` |
| Server log | Loki `{host="trashcan-ai", unit="llama-server.service"}` |
| Kernel log | Loki `{host="trashcan-ai"} \|= "amdgpu"` (kernel lines have no `unit`) |

**Prompts stay out of the logs.** Both servers write request bodies only at debug level. Never run them with `-v`, `--verbose` or `--log-prompts-dir`.
Checked 2026-12-22: one chat call with an unusual word in the prompt, and a six-hour Loki search for it on both hosts found nothing.

**After a hang, read the kernel log in Loki first**: a stuck card leaves `amdgpu` timeout or reset lines before anything else notices.

### SSH to the AI VM over Tailscale

**Open problem (2026-12-22):** from a phone hotspot with Tailscale on, `ssh` to 192.168.1.33 timed out. The cause is not known.

Ruled out the same day, from the home network, by forcing connections through the Mac's Tailscale interface: port 22 on the VM opened and
answered with its SSH banner, `vm08` answered on 22 and 8006, and Talos nodes on 192.168.25.0/24 answered. So the VM's firewall and the router's
advertised routes work, and what is left is the hotspot side. SSH on the home network is not affected.

On the hotspot, run these on the Mac, where `utunN` below means the Tailscale interface:

1. `tailscale status`: is it connected, and is the router (`gw01`) listed as active and not offline?
2. `tailscale ping gw01`: no answer means the Mac cannot reach the router from outside. Look at the router's Tailscale and firewall.
3. `route -n get 192.168.1.33`: the interface must be `utunN`. If it is `en0`, the hotspot uses the same addresses as home, or the Mac is not
   accepting the router's routes.
4. `nc -vz -G 5 192.168.1.18 22` (the Proxmox host): if this works and the VM does not, the fault is specific to the VM after all.

## Keys

`sops edit kubernetes/apps/default/llm/app/secret.sops.yaml`. In `llm-client-keys`, each entry is `<app name>: <key>`. Add an entry
to admit an app and delete it to revoke one. Envoy forwards the app name to the backend as `x-llm-client`.

Store client keys bare, without `Bearer `. Envoy strips that prefix from the caller's header before comparing (tested on Envoy 1.40.2,
2026-12-19), so a stored prefix would never match.

`llm-gateway-key` (file `gateway-key.sops.yaml`, written by `task ai:seal SERVICE=llm` in the private repository) must match `/etc/llama-server/keys/gateway` on the VM, with `Bearer ` in front.

## Sorting text into fixed categories

What worked for the daily Todoist triage in n8n ([n8n](n8n.md#the-daily-todoist-inbox-triage)), with `qwen3-8b` on about 110 short texts
(2026-12-27):

- **Let the schema hold the choices.** Use `response_format` with a strict `json_schema` whose category is an `enum` that includes a "leave
  it" value. Set `temperature: 0` and `chat_template_kwargs: {enable_thinking: false}`.
- **Ask twice, with the category list in a different order, and act only when both answers agree.** Unclear items then tend to stay put
  instead of being guessed. It does not catch a mistake the model makes both times.
- **Fix overlapping categories before blaming the model.** Most errors came from three categories that could each hold the same item.
  Clear definitions and an ordered list of tie-breaks helped more than anything else.
- **Do not trust a summary of a very short text.** The model invents a reason. The workflow drops it below 120 characters.
- **Time:** about 10 seconds per item for both calls, one after the other.

## Images

`sd-server` (stable-diffusion.cpp) runs on the same VM, **on the CPU only** (SDXL-Turbo, 1 step, tiny decoder). The VM keeps it off the network: it listens on a socket file and
nginx on port 8082 passes it one path. The cluster routes exactly that path, with the same address and keys as the LLM, and its own backend key (`llm-images-backend-key`,
file `images-secret.sops.yaml`, written by `task ai:seal SERVICE=images`).

```bash
curl -s https://llm.${SECRET_DOMAIN}/v1/images/generations \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"prompt":"a red fox in snow","size":"512x512"}'
```

A 512x512 image takes about 19 s of 8 CPU cores (measured 2026-12-22: 18.3 s and 20.3 s). `sd-server` runs at `Nice=10`, so the LLM comes first.

- **Never widen the route.** `sd-server` also serves an editor that loads files by path, downloads models and runs scripts.
- **Keys go to trusted apps only.** A caller can ask for more steps or images (`n`, or `sd_cpp_extra_args` inside the prompt).
- **A 504 does not stop the job.** Checked on the VM 2026-12-22: a client that gave up after 3 s left `sd-server` using CPU for about 15 s more, until the image was finished. Callers that time out should wait before they retry.
- **No metrics from `sd-server`.** Request counts and times come from Envoy (dashboard *LLM*), logs from the journal. Probes: `llm-images-health` (GET `/health`), `llm-images-auth` (no key must give 401) and `llm-images-key` (empty body with a key must give 400 `prompt required`; it draws nothing). `LlmImagesDown` fires after 10 minutes when the health or key probe fails.
- Image work on the GPUs stays off (revisit register #34).

### Prompts and steps

From 11 test images through the gateway on 2026-12-22, all 512x512. A small sample judged by eye, so treat it as a starting point.

Steps, seed and other settings go inside the prompt text. The server removes the block before it draws:

```json
{"prompt": "Cartoon boy screaming in fear, giant black shadow monster with glowing yellow eyes behind him, dark haunted hallway <sd_cpp_extra_args>{\"seed\":107,\"sample_params\":{\"sample_steps\":4}}</sd_cpp_extra_args>", "size": "512x512"}
```

| Steps | Time | Looked best for |
|---|---|---|
| 1 (default) | 18 s | photo-like scenes: softer detail, better light |
| 3 | 43 to 45 s | cartoons, usable |
| 4 | 57 to 59 s | cartoons: crisp outlines |
| 6 | 86 s | nothing seen; SDXL-Turbo is made for 1 to 4 steps |

- **Describe the picture; do not give an instruction.** Main subject first, in one short line. A longer list of details lost several of them.
- **Name the thing you want to see.** "A scary situation" gave five worried characters in a run-down street; naming a monster and a hallway gave a scary scene.
- **Leaving things out is unreliable.** "No wildlife" still gave a bird-like shape once. Describe an empty scene instead ("deserted beach"; not tested).
- **Make several seeds and pick one.** Two of three seeds dropped the boy and drew only the monster. Scenes with two characters miss most often.
- **Small held objects may never appear.** No image in four showed the boy with the flashlight the prompt asked for.
- **Send one request at a time.** The gateway allows one image at once and 6 requests a minute per app, per Envoy replica, and ends a request after 5 minutes.

## Traps

- **A 401 from Envoy reads `Client authentication failed.`** Any other 401 comes from llama-server and means `llm-gateway-key` is wrong.
- **HTTPS from the LAN fails while pods work:** the router may hold the name `llm` itself and send callers past the gateway, to the VM,
  where port 443 is closed. See [k8s-gateway](k8s-gateway.md) (*A name the router holds beats the forward*).
- **The gateway does not serve `/health`.** It returns 404 there; test with `/v1/models` and a client key.
- **The VM address is fixed in Git.** It needs a DHCP reservation on the router.
- **Do not run other GPU work while the service is up.** It holds most of the VRAM, and overcommitting VRAM has crashed this machine.
  Stop `llama-server` before running `llama-bench`.
- **The hop from Envoy to the VM is plain HTTP.** Prompts, answers and the backend key cross the network unencrypted between the gateway
  and 192.168.1.33:8080 (checked 2026-12-19). Closing this needs TLS in `llama-server` and a `BackendTLSPolicy`. If the backend key
  leaks, replace it on the VM and in `llm-gateway-key`; revoking app keys does not help.
- **Nothing here is highly available.** When `vm08` or the VM is down, callers get a 503 or a timeout. Apps need their own fallback.
