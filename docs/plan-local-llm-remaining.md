# Local LLM: remaining work

> **Status:** historical (2026-12-22). The loop finished tasks 1 to 7; the role is merged in `home-ops-private`. SSH over Tailscale failed its test and is row 39 of the [revisit register](revisit-register.md); task 8 (tune the limits) waits for real calls. Kept for the reasoning: do not follow it as a procedure. `guest-server.sh` and `guest-build.sh`, named below, were removed in #1344.

Read [local-llm](local-llm.md) first, then only the parts of [runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md) a task names.

## The end state

One Ansible role, `ai_server`, in the private repository `home-ops-private`, turns a fresh Ubuntu VM with the GPUs attached into the AI server, and keeps it updated. It
replaces the shell scripts that set it up by hand. This repository keeps only what the cluster applies: routes, probes, alerts, a dashboard.

| Asset | What it is | Managed by |
|---|---|---|
| `vm08` | the Mac Pro, a Proxmox host | existing `proxmox_servers` group. GPU passthrough stays in `scripts/mac-pro-llm/host-*.sh` |
| `trashcan-ai` (192.168.1.33) | the VM on it that runs the models | **new group `ai_servers`, new role `ai_server`**, plus the existing `alloy` role |
| The endpoint | gateway route, keys, limits, probes, alerts | this repository, through Flux |

A second Mac Pro is then one more host in `ai_servers`.

## Where things stand (checked 2026-12-21)

- The LLM endpoint is live with per-app keys, limits, a 10-minute timeout, two probes and three alerts. `llama-server` runs as the owner's login user.
- Images work on the VM's CPU from the command line only: SDXL-Turbo, 1 step, tiny decoder, 19 s for 512x512. `sd-server` has never been run there.
- The cluster sees the LLM only from outside. The VM and `vm08` send no metrics or logs. `vm01` to `vm07` do, through Alloy.
- Nothing depends on the endpoint yet. **The owner allows downtime on the VM at any time**, so test on the real VM, not on fakes.

## Rules

1. **The loop may do anything on `trashcan-ai` through the `ai_server` playbook**, from its branch, without waiting for a merge. It has no access to other hosts and must not seek it.
2. **Change the cluster only through a PR.** The owner merges, in both repositories. The loop has no GitHub access: it commits locally, and *Publishing* turns finished branches into PRs.
3. **Never print a key** or put one in a command line, a log, or the state file. This repository is public: write `${SECRET_DOMAIN}`, and no inventory.
4. **Never run image work on the GPUs**, and never start a long GPU run. One hung a card on 2026-12-20.
5. Do not delete the owner's files in the VM's home folder. List what is no longer needed (about 17 GB of models) for the owner.
6. If a check fails twice for the same reason and this plan does not explain it, write it to the state file as blocked and take the next task that does not depend on it. Never
   loosen a check to make it pass.
7. A line in the plan that turns out to be wrong: follow the evidence, record it in the state file, and fix the plan in the next PR.

**Expected alerts:** `LlmServerDown` and `LlmNotAnswering` may reach Telegram during tasks 1, 2, 4 and 6. The owner can ignore them while the loop runs.

| Task | Repository | Needs | Owner |
|---|---|---|---|
| 0. Preparation | both | | does it, once |
| 1. Role: the LLM service | private | 0 | |
| 2. Role: firewall and system updates | private | 1 | |
| 3. Metrics, logs, alerts | private, then this one | 1 | merges PR A |
| 4. Role: the image server | private | 1 | |
| 5. Image route | this one | PR A merged, 4 | merges PR B |
| 6. Repeatable updates | private | 4 | merges PR C (all the role work) |
| 7. Alert test, stale lines, closing | this one | PR B merged, 6 | merges PR D |
| 8. Tune the limits | this one | two weeks of real calls | |

## Task 0: preparation (owner)

Ansible runs in the devcontainer of `home-ops-private`, as today. The loop does not run there: it gets its own container, with a key for the AI VM and nothing else.

1. **Safety copy.** Take a Proxmox snapshot of VM 113 named `before-ai-role`, without RAM. `local-lvm` on `vm08` had 117 GB free. Delete it after task 6: a thin pool that fills up stops the VM.
2. **Metrics and logs from `vm08`**, in the normal devcontainer. The existing Proxmox playbook does this, so it does not wait for the loop. Add `vm08` to `proxmox_servers` in the inventory, like `vm07`, and get that onto
   `main` of `home-ops-private` before step 4 copies it. Its cluster shares one `authorized_keys`, so the first command should already pass:

   ```bash
   task ssh:key:check HOST=<vm08's address>
   ```

   ```bash
   task proxmox:dry-run LIMIT=vm08
   ```

   ```bash
   task proxmox:apply LIMIT=vm08
   ```

   This also makes `vm08` a target of the update playbooks, which is wanted. The baseline tuning (`proxmox:tune:apply`) is optional here and
   leaves the GPU setup alone. Only keep `proxmox_baseline_iommu_pt` off, its default: it changes the boot settings, and it is untested with the GPUs passed through.
3. **Loop container**, on the Mac. The three volumes keep its key and its work:

   ```bash
   docker run -d --name ai-loop -v ai-loop-ssh:/root/.ssh -v ai-loop-work:/work -v ai-loop-claude:/root/.claude -w /work jdxcode/mise:2026.10.3-debian sleep infinity
   ```

4. **Code, without GitHub access.** A token that can push a branch can also merge, and an owner's token can bypass the rules on `main`, which Flux applies. So the container gets none.
   From a checkout of `home-ops-private` on the Mac:

   ```bash
   git fetch origin && git bundle create - origin/main | docker exec -i ai-loop sh -c 'cat > /work/private.bundle'
   ```

   Then inside (`docker exec -it ai-loop bash`): `apt-get update && apt-get install -y sshpass libatomic1 git openssh-client`, clone this public repository over HTTPS into
   `/work/home-ops-hiro`, and run:

   ```bash
   git init -q -b main /work/home-ops-private && cd /work/home-ops-private && git fetch -q ../private.bundle refs/remotes/origin/main:refs/remotes/origin/main && git reset -q --hard origin/main
   ```

   In that folder run `mise trust && mise install` and `task setup`. Set a Git name and email in both clones. Sign in to Claude Code, and not to `gh`.
5. **Key for the VM**, still inside. Make it first, with its own label, so that it can be told apart from the devcontainer's key later. The task then uses the key it finds:

   ```bash
   ssh-keygen -q -t ed25519 -a 64 -f ~/.ssh/ansible_homeops -C ai-loop -N ""
   ```

   ```bash
   task ssh:key:install HOST=192.168.1.33 USER=<your login on the VM>
   ```

   The other servers are managed as root by key, so do the same here. This asks for the VM's sudo password once:

   ```bash
   ssh -t -i ~/.ssh/ansible_homeops <your login>@192.168.1.33 'sudo install -d -m 700 /root/.ssh && grep " ai-loop$" ~/.ssh/authorized_keys | sudo tee -a /root/.ssh/authorized_keys >/dev/null'
   ```

   ```bash
   task ssh:key:check HOST=192.168.1.33
   ```

6. **Test key:** put the `laptop` client key in `/root/.ssh/llm-laptop-key`, mode 600. Do **not** copy either repository's `age.key` or a kubeconfig into this container. Nothing here needs them.

Steps 3 to 6 extend what the private repository's onboarding already covers (`docs/runbooks/proxmox-node-onboarding.md`: inventory, key, ping, Alloy). That runbook is for Proxmox
hosts. Task 1 adds a short one for AI servers.

**Conflict to settle:** the approved plan for automated updates gives its runner `runner01` VMID 113, "the next free one". This VM took 113. The runner needs another number, and
task 1 corrects that plan.

## Task 1: the role, and the LLM service

Branch `feat/ai-server` in `home-ops-private`, local until PR C. Read its `AGENTS.md` first.

**Wiring**

- Inventory: group `ai_servers` with `trashcan-ai`, also listed under `loki_clients.children`. Group vars: `platform: ai` in `alloy_default_labels`.
- `playbooks/ai_server.yml`: `hosts: ai_servers`, `serial: 1`, `confirm_apply` guard like the other playbooks, roles `ai_server` then `alloy`.
- Tasks `ai:dry-run`, `ai:apply` (no prompt when `CONFIRM=yes`), `ai:check`. **Never use the generic `task apply` for this:** it has no host limit, and `alloy_loki.yml` covers every host.
- Add `ai_server.yml` to `site.yml` only if a second run reports no changes, because `task drift` runs that file.

**What the role installs**

| Item | Value |
|---|---|
| Build | tag from `llama_cpp_version`, start at `b13529` (the commit measured in December). Flags as in `guest-build.sh` (since removed; now in the role): this Xeon has AVX but not AVX2, so the ready-made downloads are not safe to assume |
| Location | `/opt/ai/llama.cpp/<version>/`, with a symlink `current`. Built by an unprivileged user; installed files owned by root. Set `LD_LIBRARY_PATH` to that folder, because the build embeds the path it was built in |
| Model | `Qwen3-8B-Q4_K_M.gguf` from `unsloth/Qwen3-8B-GGUF` at revision `a6adef130ffb23ddaf1a62fec9dced968c9bc482`, sha256 `120307ba529eb2439d6c430d94104dabd578497bc7bfe7e322b5d9933b449bd4`, into `/var/lib/ai/models/`. Use `-m`, not `-hf` |
| User | system user `llama`, no login, `SupplementaryGroups=render video` |
| Command | as in `guest-server.sh` (since removed; now the role's unit template) (both GPUs named, context, slots, alias, `--no-ui`), plus `--metrics` |
| Lockdown | `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `NoNewPrivileges=yes`, `CapabilityBoundingSet=`, `DevicePolicy=closed`, `DeviceAllow=char-drm rw`, `CacheDirectory=llama-server` with `XDG_CACHE_HOME=/var/cache/llama-server` |
| Keys | one file per caller in `/etc/llama-server/keys/`: `gateway` (take over the existing `/etc/llama-server/api-key`) and `metrics` (new, for Alloy). Each file ends with a newline, or two keys run together when the role joins them into the file the server reads, one key per line. `root:root` 600, passed with `LoadCredential`. Generated on the VM if missing, `no_log: true` |

Versions, models, checksums, ports and limits are role variables, so another machine differs only in its host vars. Require 20 GB free before a build or download. If there is
less, mark the task blocked and list for the owner what in the home folder could go.

**`ai:check` must prove**, with a clear pass or fail for each: the service is active and runs as `llama`; no library resolves under `/home` (`ldd`); `/health` is ok; no key gives 401; the
`gateway` key gives an answer at **18 tokens/s or more** (20 was measured); `/metrics` gives 401 without a key and `llamacpp:` lines with the `metrics` key; no new `amdgpu`
error in the kernel log.

**If the GPUs do not work, first find out whether it is the card or the lockdown.** A stuck card makes `llama-server` start without ever listening, which looks like a lockdown fault. A reboot inside the VM does not clear
it, and whether healthy cards always survive such a reboot has not been tested. So test without the lockdown, in the background, because a stuck card can hang the command for good:

```bash
systemctl stop llama-server; systemd-run --collect --unit=gpu-test --setenv=LD_LIBRARY_PATH=/opt/ai/llama.cpp/current /opt/ai/llama.cpp/current/llama-server --list-devices; sleep 60; journalctl -u gpu-test --no-pager; journalctl -k -b --no-pager | grep -iE "amdgpu.*(timeout|reset|error|failed)"
```

- **Fewer than two GPUs listed, or no answer:** it is the card. Do not touch the role. Write `Owner: stop VM 113 in Proxmox, then start it (Stop and Start, not Reboot)`, set `STATUS: WAITING`, and run `ai:check` again afterwards.
- **Both listed:** it is the lockdown. Remove one setting at a time, starting with `DevicePolicy`, and record which one it was. `User=llama` and `ProtectHome=yes` are not optional.

**Done when** `ai:apply` then `ai:check` pass, a second `ai:apply` reports no changes, both pass again after a reboot, and `task lint` is clean. Write
`docs/runbooks/ai-server.md` in the private repository: onboarding from a fresh Ubuntu VM, apply, check, undo.

**Undo:** the snapshot, or the Undo section of `docs/runbooks/ai-server.md` in `home-ops-private` (`guest-server.sh install` no longer exists).

## Task 2: firewall and system updates

- First log which address cluster traffic arrives from: `ss -tn state established '( sport = :8080 )'` while calling the endpoint through the gateway. Expect 192.168.25.21 to .26. If not, stop.
- `ufw`: deny incoming, allow outgoing. TCP 8080 and 8082 from `192.168.25.0/24` only. TCP 22 from `192.168.1.0/24` and from `100.64.0.0/10`.
- The second SSH range is Tailscale. The router already offers the home network to the owner's Tailscale devices, so nothing is installed on the VM. Depending on the router's address
  translation, those connections arrive from 192.168.1.1 or from a 100.x address; both are allowed.
- **Do not lock anyone out.** Add the rules, start `systemd-run --on-active=5min --unit=ufw-rollback ufw disable`, enable the firewall, drop the SSH connection, connect again, and only then
  stop the timer. If the reconnect fails, the firewall switches itself off after 5 minutes.
- `unattended-upgrades` for security updates, no automatic reboot. Install the current backlog and reboot once. If the GPUs are missing afterwards, follow task 1.

**Done when** `ai:check` also proves the rules, the `llm-generate` probe is green, and 8080 does not answer from the loop container (it sits on the home network). The owner tests SSH over Tailscale
once, from a phone hotspot.

**Undo:** `ufw disable`.

## Task 3: metrics, logs, alerts

```text
trashcan-ai (Alloy)  --push, HTTPS 443-->  envoy-internal  -->  Prometheus /api/v1/write  -->  Thanos
  node, GPU, services, llama-server /metrics                -->  Loki /loki/api/v1/push
  systemd journal
```

Alloy pushes, so the VM needs no new open port. **Prompts must stay out of the logs.** Both servers write request bodies only at debug
level (read in their source). Never run them with `-v`, `--verbose` or `--log-prompts-dir`.

**3a. The `alloy` role**, on the same branch. New options, off by default, so the rendered config of every other host stays identical (render before and after, and diff):

- Extra collectors for `prometheus.exporter.unix`: `drm` (GPU memory and load) and `systemd`, with
  `unit_include = "(llama-server|sd-server|nginx|alloy|ufw|apt-daily-upgrade)\\.service"`. The pattern must match the whole unit name: without `.service` it matches nothing, reports no error, and
  `AiVmServiceFailed` can never fire. `apt-daily-upgrade` is the unit that installs the security updates. GPU temperature comes from `hwmon`, which is on already. If these old cards do not report load, leave it out of the dashboard.
- A scrape of `http://127.0.0.1:8080/metrics` every 60 s, job `llama-server`, through the same relabel step so it gets `host`. The `metrics` key arrives by a systemd drop-in with
  `LoadCredential`, read through `credentials_file`. Never put it in the template.
- The `alloy` user must be in `adm` and `systemd-journal`. Without that, it starts without an error and ships no journal lines.

`vm08` already sends its data since task 0. If it does not, write that under `Owner:` and carry on: only its part of the check below waits.

**3b. PR A, this repository.** Read `kubernetes/apps/monitoring/kube-prometheus-stack/AGENTS.md` first. Install `promtool` and `kubeconform` with mise and test every rule. Existing host alerts select
`job="node-exporter"`, so they do **not** cover hosts that push. Those hosts have no `up == 0` either: their series just stop, so use `absent`.

Add to `prometheusrule-llm.yaml`, all warnings, with the same labels as the others:

| Alert | Fires when | For |
|---|---|---|
| `LlmAuthMissing` | `probe_http_status_code{job="llm-auth"} != 401 and probe_http_status_code{job="llm-auth"} > 0 and probe_http_status_code{job="llm-auth"} < 500` | 5m |
| `AiVmMetricsMissing` | `absent(node_uname_info{host="trashcan-ai"})` | 15m |
| `AiVmDiskFilling` | less than 10% free on `/` for that host | 30m |
| `AiVmServiceFailed` | expression below. It leaves out the two servers, which have probes | 10m |

```promql
node_systemd_unit_state{host="trashcan-ai", state="failed", name!~"(llama-server|sd-server)[.]service"} == 1
```

Test it both ways with promtool: a failed `nginx.service` fires it, a failed `llama-server.service` does not.

`LlmAuthMissing` is the important one. The gateway adds the VM's key to every call it lets through, so if the SecurityPolicy were ever missing, the endpoint would be open to the
whole network and nothing else would notice. Feed it with a blackbox module `http_llm_no_key` (GET, IPv4, no key, `valid_status_codes: [401]`) and a Probe `llm-auth` every 60 s to
`https://llm.${SECRET_DOMAIN}/v1/models`. Extend `LlmProbeMissing` to
`job=~"llm-(health|generate|auth)"` in both places, with `< 3`.

Probes go in `kubernetes/apps/monitoring/blackbox-exporter/app/probe-llm.yaml`, their modules in the `helmrelease.yaml` beside it. Leave its `secret.sops.yaml` alone.

Add `grafana-dashboard-llm.yaml`, modelled on `grafana-dashboard-hosts.yaml`: requests by status code and mean time (`envoy_cluster_upstream_rq`,
`envoy_cluster_upstream_rq_time_sum` and `_count`, `envoy_cluster_name="httproute/default/llm/rule/0"`), tokens per second
(`rate(llamacpp:tokens_predicted_total[5m]) / rate(llamacpp:tokens_predicted_seconds_total[5m])`), `llamacpp:requests_processing`, `llamacpp:requests_deferred`, GPU memory and
temperature, CPU, memory, disk. No temperature alert yet: two weeks of data first.

Open PR A only when 3a already sends data, or `AiVmMetricsMissing` fires at once.

**Done when** these return data through the Prometheus and Loki addresses on the home network: `node_uname_info{host=~"trashcan-ai|vm08"}`, `node_systemd_unit_state{host="trashcan-ai", name="llama-server.service", state="active"}` (value 1), `llamacpp:tokens_predicted_total`,
`node_hwmon_temp_celsius{host="trashcan-ai"}`, `{host="trashcan-ai", unit="llama-server.service"}` and `{host="trashcan-ai"} |= "amdgpu"` (kernel lines have no `unit`). Then send one chat call with an
unusual word in the prompt and check that Loki does not contain it. Document the queries in `local-llm.md` (*Monitoring*), and in the runbook: after a hang, read the kernel log in Loki first.

**Undo:** revert PR A first, then turn the options off.

## Task 4: the image server

`sd-server` bundles an old web library with known request-handling flaws, and serves an editor that loads files by path, downloads models and runs scripts. So it gets
no network at all: it listens on a socket file, and nginx passes it one path.

```text
Envoy  -->  nginx :8082 (POST /v1/images/generations, GET /health, else 404)  -->  /run/sd-server/sd.sock  -->  sd-server
```

Same role, same pattern as task 1 (versioned folder, `current`, keys folder, lockdown). What differs:

| Setting | Value | Why |
|---|---|---|
| Build | `sd_cpp_version: master-1278-f5917dd`, with submodules, flags as in `scripts/mac-pro-llm/guest-image-bench.sh` | as measured |
| User | system user `sdimage`, `Group=www-data`, `UMask=0007`, `RuntimeDirectory=sd-server`, mode 0750 | nginx can use the socket, others cannot |
| Address | `--listen-ip /run/sd-server/sd.sock` | a path ending in `.sock` makes it a socket |
| Network | `PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX` | the editor cannot download, and a break-in cannot call out |
| Key | its own, `/etc/sd-server/keys/gateway` | a leak of one key does not open the other service |
| Models | `sd_xl_turbo_1.0_fp16.safetensors` and `taesdxl.safetensors`; sources and sha256 are in `guest-image-bench.sh` | best picture for the time |
| Defaults | `--steps 1 --cfg-scale 1.0 --sampling-method euler_a -W 512 -H 512 -t 8`, `--taesd` for the tiny decoder | as measured |
| Also | `Nice=10`, `PrivateDevices=yes`, `--no-media-view`, `--dgl-dir` and `--output-dir` in a `StateDirectory` | the LLM comes first; never the GPUs; nowhere else to write |

nginx comes from Ubuntu, so its security updates are automatic. Remove its default site and install this one. It was tested on 2026-12-21 against a stand-in server:

```nginx
server {
    listen 8082 default_server;
    server_tokens off;
    client_max_body_size 64k;
    access_log syslog:server=unix:/dev/log,tag=nginx_images;
    error_log syslog:server=unix:/dev/log,tag=nginx_images warn;

    location / { return 404; }

    location = /v1/images/generations {
        limit_except POST { deny all; }
        proxy_pass http://unix:/run/sd-server/sd.sock;
        # sd-server answers 403 to a Host it does not know. It always accepts "localhost".
        proxy_set_header Host localhost;
        proxy_read_timeout 300s;
    }

    # sd-server's index page: the only path it serves without a key.
    location = /health {
        limit_except GET { deny all; }
        proxy_pass http://unix:/run/sd-server/sd.sock:/;
        proxy_set_header Host localhost;
    }
}
```

**`ai:check` must also prove**, through port 8082 on the VM: no key gives 401, and so does the LLM's key; its own key and `{"prompt":"a red fox in snow","size":"512x512"}` give a valid
PNG (print the seconds); its own key and the body `{}` give 400 within 2 seconds, so nothing was drawn (the source at the pinned version answers `prompt required`; a new version could change that, and the
authentication probe and the limit test in task 5 rely on it); `/sdcpp/v1/dgl/scripts` and `/v1/models` give 404 even with the key; `sd-server` has no TCP port; the journal does not contain the prompt; the LLM still answers.

**Done when** apply and check pass, a second apply reports no changes, and both survive a reboot (GPUs missing afterwards: task 1 says what to do). **Undo:** set `ai_images_enabled: false` and apply, which stops the service and nginx.

## Task 5: the image route (PR B, this repository)

The YAML below (without the Secret) and the `securitypolicy.yaml` change passed a server-side dry run on 2026-12-21. Nothing has been applied. Callers use the same address and keys as
the LLM, `POST https://llm.${SECRET_DOMAIN}/v1/images/generations`, so there is no DNS change.

**The secret, without showing it and without the owner.** Encrypting needs only the public key in `.sops.yaml`. Do not commit an `ENC[...]` placeholder: `sops` cannot open one ("sops
metadata not found"). Add this to the private repository as `scripts/ai-seal.sh`, called by `task ai:seal SERVICE=llm|images`. Tested with fake keys:

```bash
#!/bin/bash
# Seal a service's gateway key, straight from the VM, into its own Secret file. Never prints it.
set -euo pipefail
cd "${HIRO:-/work/home-ops-hiro}"
case ${1:-} in
  llm) key=/etc/llama-server/keys/gateway name=llm-gateway-key file=gateway-key.sops.yaml ;;
  images) key=/etc/sd-server/keys/gateway name=llm-images-backend-key file=images-secret.sops.yaml ;;
  *) echo "usage: $0 llm|images"; exit 1 ;;
esac
out=kubernetes/apps/default/llm/app/$file
# Only ever replace a file that holds this one Secret and nothing else.
if [ -e "$out" ] && [ "$(grep -E '^kind:|^  name:' "$out")" != "kind: Secret"$'\n'"  name: $name" ]; then echo "REFUSED: $out holds something else"; exit 1; fi
tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT
ssh -i ~/.ssh/ansible_homeops root@192.168.1.33 cat "$key" |
  awk -v n="$name" 'NR==1 && length($1) >= 16 {ok=1; printf "apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\nstringData:\n  credential: Bearer %s\n", n, $1} END {exit !ok}' |
  sops --config .sops.yaml encrypt --filename-override "$out" --input-type yaml --output-type yaml /dev/stdin > "$tmp"
if ! grep -q 'credential: ENC\[' "$tmp" || grep -q Bearer "$tmp"; then echo "FAILED: not encrypted, nothing written"; exit 1; fi
cat "$tmp" > "$out"; echo "sealed $name into $out"
```

**Never seal into `secret.sops.yaml`.** It holds two Secrets: `llm-backend-key`, and the keys of every app that calls the endpoint. Writing one Secret over it would lose the app keys, and the loop cannot decrypt the
file to put them back. So give the LLM's key a file of its own in this PR: run `task ai:seal SERVICE=llm`, list `gateway-key.sops.yaml` in `kustomization.yaml`, and in
`httproute.yaml` set `spec.credentialInjection.credential.valueRef.name` of the `llm-backend-key` filter to `llm-gateway-key`. It is the same key, so nothing else changes. Leave `secret.sops.yaml` alone; the owner removes the unused Secret in task 7. Seal the image key with `task ai:seal SERVICE=images`.
Update the lines about `llm-backend-key` in `local-llm.md` and the runbook.

Add `kubernetes/apps/default/llm/app/images.yaml` and list it and `images-secret.sops.yaml` in `kustomization.yaml`:

```yaml
---
# nginx in front of sd-server, on the same VM as the LLM, CPU only (docs/local-llm.md).
apiVersion: v1
kind: Service
metadata:
  name: llm-images
spec:
  ports:
    - name: http
      port: 8082
      targetPort: 8082
      protocol: TCP
---
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: llm-images-trashcan-ai
  labels:
    kubernetes.io/service-name: llm-images
    endpointslice.kubernetes.io/managed-by: flux
addressType: IPv4
ports:
  - name: http
    port: 8082
    protocol: TCP
endpoints:
  - addresses: ["192.168.1.33"]
---
# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/gateway.networking.k8s.io/httproute_v1.json
# One exact path, as in the VM's nginx. sd-server also serves an editor that runs scripts: never widen this.
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: llm-images
spec:
  hostnames: ["llm.${SECRET_DOMAIN}"]
  parentRefs:
    - name: envoy-internal
      namespace: network
      sectionName: https
  rules:
    - matches:
        - method: POST
          path:
            type: Exact
            value: /v1/images/generations
      filters:
        - type: ExtensionRef
          extensionRef:
            group: gateway.envoyproxy.io
            kind: HTTPRouteFilter
            name: llm-images-backend-key
      backendRefs:
        - name: llm-images
          port: 8082
---
# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/gateway.envoyproxy.io/httproutefilter_v1alpha1.json
apiVersion: gateway.envoyproxy.io/v1alpha1
kind: HTTPRouteFilter
metadata:
  name: llm-images-backend-key
spec:
  credentialInjection:
    overwrite: true
    credential:
      valueRef:
        name: llm-images-backend-key
---
# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/gateway.envoyproxy.io/backendtrafficpolicy_v1alpha1.json
# Guesses (2026-12-21), counted by each of the 3 envoy-internal replicas on its own.
apiVersion: gateway.envoyproxy.io/v1alpha1
kind: BackendTrafficPolicy
metadata:
  name: llm-images
spec:
  targetRefs:
    - group: gateway.networking.k8s.io
      kind: HTTPRoute
      name: llm-images
  mergeType: StrategicMerge
  rateLimit:
    type: Local
    local:
      rules:
        - clientSelectors:
            - headers:
                - name: x-llm-client
                  type: Distinct
          limit:
            requests: 6
            unit: Minute
  circuitBreaker:
    maxParallelRequests: 1
  timeout:
    http:
      requestTimeout: 5m
```

In `securitypolicy.yaml`, add a second entry to `targetRefs` for the `llm-images` HTTPRoute. **Without it the image route has no authentication**,
because the gateway adds the backend key for every caller. Route and policy go in one PR. Flux applies them together, but nothing orders them, so for a moment the route may answer without a
key. That is accepted: only the home network reaches `envoy-internal`, and the worst case is a picture drawn for someone at home. What is not accepted is the policy staying off. So check this first after the
merge: a call without a key must give 401. If it does not within 2 minutes, set `STATUS: WAITING` with `Owner: revert PR B now`. `LlmAuthMissing` reports it too, after 5 minutes.

Known limits, to write into `local-llm.md`:

- A caller can ask for more steps or images (`n`, or `sd_cpp_extra_args` inside the prompt), so keys go to trusted apps only.
- A 504 probably does not stop the job on the VM: the handler shows no cancel on disconnect. Check it, and record the answer.

**Monitoring.** `sd-server` has no metrics of its own. Its request counts and times come from Envoy, its logs from the journal.

- Blackbox module `http_llm_images` (GET, IPv4, status 200) and Probe `llm-images-health` every 60 s to `http://llm-images.default.svc.cluster.local:8082/health`. Do not probe
  with a real image: each one takes 19 s of 8 CPU cores.
- Module `http_llm_images_no_key` (POST, body `{}`, no key, status 401) and Probe `llm-images-auth` every 60 s to the public path. If authentication ever fails open, the
  empty body draws nothing. Change `LlmAuthMissing` to cover `job=~"llm-auth|llm-images-auth"`.
- Module `http_llm_images_key` (POST, body `{}`, `credentials_file: /etc/blackbox/llm/key` like `http_llm_generate`, status 400, body must match `prompt required`) and Probe `llm-images-key` every 2 minutes to the
  public path. It draws nothing, and it is the only probe that sees the gateway and the VM disagree about the image key: the other two stay green then.
- Warning `LlmImagesDown`: `min(max by (job) (probe_success{job=~"llm-images-(health|key)"})) == 0`, for 10m. Test with promtool that either one failing fires it.
- **Extend `LlmProbeMissing` again**, to `job=~"llm-(health|generate|auth|images-health|images-auth|images-key)"` in both places, with `< 6`. Without it, a lost `llm-images-auth` probe goes unnoticed, and that probe
  is the only thing that sees the image route fail open. Test with promtool that losing any one of the six fires it.
- Add the image route to the dashboard.

**Before the PR:** `kustomize build` on each changed directory, promtool, and `git grep` for the real domain. The Flux Local check on the PR is the gate. If `llm-images-health` fails after the merge while the
VM's own check passes, the path from the cluster is blocked: check the VM's firewall, then the router (port 8080 is proven open, 8082 is not).

**Done when**, after the merge, through the real URL with the `laptop` key:

| Call | Expect |
|---|---|
| no key, and a wrong key | 401 both |
| a real key | 200 and a valid PNG in about 20 s |
| `GET /v1/images/generations`, and `/sdcpp/v1/dgl/scripts` | not served by `sd-server` |
| `/v1/models` with a key | still lists `qwen3-8b` |
| 25 calls in a row with the body `{}` and a key. Send one first, and stop if it is not a 400 | 400s (nothing is drawn), then 429s |
| an LLM chat call while an image is being drawn | 200, at 10 tokens/s or more. Below that, use fewer image threads |

Then add an *Images* section to `local-llm.md` with an example call. **Undo:** revert PR B. The LLM route does not depend on it.

## Task 6: repeatable updates

| Part | How a new version arrives | How it is applied |
|---|---|---|
| Ubuntu packages, nginx | `unattended-upgrades` | by itself; reboots by hand |
| Alloy | Renovate already tracks `alloy_version` | `task ai:update` |
| `llama.cpp`, `stable-diffusion.cpp` | Renovate PR, once a month | merge, then `task ai:update` |
| Models | never by themselves: a new model changes the answers | change the name, revision and sha256 together, then `task ai:update` |

- **Renovate:** both projects release several times a day. Add a custom manager for the role's defaults file, with `versioning=regex:^b(?<patch>\\d+)$` for `llama.cpp` and
  `regex:^master-(?<patch>\\d+)-[0-9a-f]+$` for `stable-diffusion.cpp`, one group `ai servers`, and `schedule: ["* 0-5 1-7 * *"]`. The workflow runs on Wednesdays, so that gives the first Wednesday of the month. Validate with
  `renovate-config-validator`, and dry-run it against the branch.
- **`task ai:update`** is `ai:apply` with a safe switch. It builds the new version beside the old one while the service runs. Then it stops the service, moves `current`, starts it and runs `ai:check`. If any check fails, it
  moves `current` back, restarts, checks again, and the play **fails** with the reason. It keeps the previous version and removes older ones.
- **Prove the way back.** Run it with the minimum speed set to 999, and confirm that it returns to the old version and fails. Then update once for real, to the newest `llama.cpp` release.
- **Key change, no downtime:** put the new key on the first line above the old one and restart. Both servers read one key per line (checked in the source of the pinned versions). Prove on the VM that the new **and** the old key work
  (`GET /v1/models` gives 200 for the LLM, a POST of `{}` gives 400 for images); if either does not, put the old file back and stop. Then run `ai:seal` (it takes the first line), merge that PR, check the endpoint, then remove the old line and restart. Make it `task ai:rotate-key SERVICE=llm|images` with the merge as a pause
  between two steps. The `metrics` key stays on the VM, so changing it needs only a restart of `llama-server` and Alloy.
- **Later, hands-off:** when the planned runner exists (the automated-updates plan in the private repository), add `ai` as one more target there. Until then an update is one merge and one command. Add this to that plan as a line, no more.

Then retire what the role replaces: `guest-server.sh` and `guest-build.sh` were removed here (#1344), and point the runbook at the role. Keep the benchmark scripts and fix their paths. Keep the
host scripts.

**Done when** the bad update rolled back, the real one passed, `ai:seal` refuses a file that holds anything else, and the runbook covers update, rollback, key change and rebuild from a fresh VM. Then publish PR C with everything from tasks 1 to 6.

**Undo:** set the version back and run `task ai:update`.

## Task 7: alert test, stale lines, closing (PR D)

- **An alert reaching Telegram.** Stop `llama-server` on the VM. Expect `ALERTS{alertname="LlmServerDown", alertstate="firing"}` in Prometheus after 5 minutes, and the stop in Loki. Start it again, and expect
  both to clear, with no `LlmNotAnswering`. Ask the owner whether one firing and one resolved message arrived. That is the only part the loop cannot see.
- Do not test `LlmAuthMissing` by removing the SecurityPolicy: that would open the endpoint. Promtool covers it.
- The 10-minute timeout was checked on 2026-12-21 and only needs recording: one live `envoy-internal` replica has `timeout: 600s` on the `llm` route. Nobody should hold a request for 10 minutes to see it.
- Replace the "not been tested live" and "No alert has been made to fire" lines in `local-llm.md`, and correct these:

  - The status banner says "manifests written 2026-12-19". The endpoint is live.
  - *Concurrency and other models* says "Not tried on this hardware". Still true of `-np 2` and router mode; the 4B model at long context was measured.
  - The Hermes bullet says "Neither is measured". The 4B model was, up to 32K tokens; the 30B was not. Merge it with the bullet after it.

Last, ask the owner to clean up, in this order:

1. **Let the normal devcontainer in**, or nobody can run `task ai:update` afterwards. In it, run `task ssh:key:install HOST=192.168.1.33 USER=<your login on the VM>`, then

   ```bash
   ssh -t -i ~/.ssh/ansible_homeops <your login>@192.168.1.33 'grep ansible-homeops ~/.ssh/authorized_keys | sudo tee -a /root/.ssh/authorized_keys >/dev/null'
   ```

   `task ssh:key:check HOST=192.168.1.33` must pass before the next step.
2. **Remove the loop's key from both places it was put**, the login user and root, still in the devcontainer. The second command must print nothing:

   ```bash
   ssh -i ~/.ssh/ansible_homeops root@192.168.1.33 'sed -i "/ ai-loop$/d" /root/.ssh/authorized_keys /home/<your login>/.ssh/authorized_keys'
   ```

   ```bash
   ssh -i ~/.ssh/ansible_homeops root@192.168.1.33 'grep -l " ai-loop$" /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys'
   ```

3. **Remove the unused Secret** `llm-backend-key` from `secret.sops.yaml` with `sops edit`, in a PR of your own. Keep `llm-client-keys` as it is.
4. Delete the container `ai-loop`, its three volumes, and the snapshot if it still exists.

## Task 8: tune the limits

Wait until n8n has called the endpoint for two weeks. Then read, per route, the counts of 200, 429, 503 and 504 and the request times from Envoy's metrics. Change a
number only if real calls were refused or the server was swamped, and replace "guess" in the comments with the measurement. If this is not due when the
other tasks finish, add a row to [revisit-register](revisit-register.md) and close this plan. The loop does not wait for it.

## The loop

Each round starts a fresh agent with the same short instruction. What it knows is this plan, the state file and Git. That keeps every round cheap, and a crash loses one round.

`/work/state.md` (never committed) looks like this. `loop.sh` creates it, and the agent rewrites it at the end of each round:

```text
STATUS: RUNNING
Now: task 1, wiring
Done: (task, evidence in one line)
Blocked: (task, reason, what would unblock it)
Owner: (what the owner must do, exact command or PR link)
Notes: (facts the next round needs)
```

`STATUS` is `RUNNING`, `WAITING` (nothing left that does not need the owner, or a stuck GPU) or `DONE` (tasks 1 to 7).

Save as `/work/loop.sh`:

```bash
#!/bin/bash
# Run one fresh agent per round until the state file says DONE or WAITING.
set -euo pipefail
cd /work
STATE=state.md; MAX=${MAX:-40}; USD=${USD:-5}; stalled=0
[ -s "$STATE" ] || printf 'STATUS: RUNNING\nNow: task 1, wiring\nDone:\nBlocked:\nOwner:\nNotes:\n' > "$STATE"
PROMPT='Read /work/home-ops-hiro/docs/plan-local-llm-remaining.md and /work/state.md. Do the next unfinished step that is not blocked: one step, small enough to finish and
verify now. Obey the Rules section. Run the checks for it, and commit to the task branch. If a PR is open, first deal with failed checks (read them from the public GitHub API). Then rewrite /work/state.md with the evidence. Set STATUS to WAITING only if every
remaining step needs the owner or the plan says so, and to DONE only if every "Done when" of tasks 1 to 7 is proven.'
for ((i = 1; i <= MAX; i++)); do
  before=$(cksum < "$STATE")
  echo "== round $i $(date +%H:%M)"
  claude -p "$PROMPT" --model claude-sonnet-5-5 --effort medium --max-budget-usd "$USD" --permission-mode dontAsk \
    --allowedTools "Read Edit Write Grep Glob Bash" \
    < /dev/null >> loop.log 2>&1 || echo "round $i ended with an error"
  status=$(sed -n 's/^STATUS: //p' "$STATE" | head -1)
  if [ "$status" = DONE ] || [ "$status" = WAITING ]; then echo "$status"; grep '^Owner:' "$STATE" || true; exit 0; fi
  if [ "$(cksum < "$STATE")" = "$before" ]; then stalled=$((stalled + 1)); else stalled=0; fi
  if [ "$stalled" -ge 3 ]; then echo "STUCK: 3 rounds without progress, see loop.log"; exit 1; fi
done
echo "STOPPED after $MAX rounds"; exit 1
```

- Start it with `docker exec -it ai-loop bash /work/loop.sh`. After `WAITING`, do what the `Owner:` line says, set `STATUS: RUNNING`, and start it again.
- The limits are what the container holds: a key for one VM, no GitHub token, no cluster access. A list of blocked commands would only catch mistakes.
- `USD` caps one round and `MAX` the number of rounds, so the defaults allow at most 200 dollars. Watch the first three rounds before leaving it alone.

### Publishing

**One PR at a time in this repository.** PRs A, B and D change the same files. Start each from the current `main` (`git fetch origin && git switch -c <branch> origin/main`), and only after the one before it is
merged; the public GitHub API shows that. Never build one on another's branch. Until the merge, work on a task in the other repository, or set `STATUS: WAITING` if none is left. If `main` moves while a PR is open and they
conflict, merge `origin/main` into the branch.

When a PR is ready, the loop creates a branch `ai/pr-<name>` in that repository. The last commit's message becomes the PR's title and text. This script runs **on the Mac**, with the owner's own sign-in, in clones of its
own. It pushes only those branches, opens the PR, and never merges. It refuses a branch that touches anything outside a short list of paths. A workflow
runs scripts and tool settings from the branch before anyone has merged it, so everything that CI executes in this repository stays off the list. In the private one, the lint job runs the
`Taskfile.yaml` that task 1 must change; that job has no secrets and a read-only token (checked 2026-12-21). If the loop needs another path, the owner makes that change.
Encrypted files are off limits too, in both repositories, except the two in this one that `ai:seal` writes.

It also **refuses a branch in which any commit holds a secret**, because what is pushed here is public for good. It looks for the keys now on the VM, the test key, everything
gitleaks knows, and Secrets that are not encrypted. If it cannot read the keys, it pushes nothing. This catches mistakes, not a deliberately disguised key. After a refusal, a new commit does not help: the
loop makes a fresh branch from `origin/main` without the secret, deletes the old one, and the key is changed if it was ever pushed.

Setup on the Mac: `yq` is needed besides Docker and `gh`. Create `~/ai-publish/forbidden.txt` with the real domain on one line, and any other word that must never appear in this public repository. Save the script as `~/ai-publish.sh` and leave
`bash ~/ai-publish.sh` running beside the loop:

```bash
#!/bin/bash
# Publish the loop's ai/pr-* branches as pull requests, every 2 minutes. Never merges.
set -euo pipefail
OWNER=JasonKoopmans; DIR=${DIR:-$HOME/ai-publish}; mkdir -p "$DIR"
# The echo keeps two keys apart when a file does not end with a newline.
VM_KEYS='for f in /etc/llama-server/api-key /etc/llama-server/keys/* /etc/sd-server/keys/*; do cat "$f"; echo; done 2>/dev/null; true'
# Print why a branch must not be pushed, or nothing. Reads every commit, because a secret removed later stays in the history.
leaks() {
  local repo=$1 dir=$2 ref=$3 range="origin/main..$3" vm test_key words c f n
  vm=$(docker exec ai-loop ssh -n -o BatchMode=yes -i /root/.ssh/ansible_homeops root@192.168.1.33 "$VM_KEYS" | grep -E '.{16,}') || { echo "cannot read the VM's keys"; return; }
  test_key=$(docker exec ai-loop cat /root/.ssh/llm-laptop-key | grep -E '.{16,}') || { echo "cannot read the test key"; return; }
  words=$vm$'\n'$test_key
  if [ "$repo" = home-ops-hiro ]; then
    f=$(grep -E '.{4,}' "$DIR/forbidden.txt") || { echo "forbidden.txt is missing or empty"; return; }
    words=$words$'\n'$f
  fi
  n=$({ echo "$ref"; git -C "$dir" log -p -m --text "$range"; } | grep -aicF -f <(printf '%s\n' "$words")) || true
  [ "$n" = 0 ] || echo "a known key or forbidden word"
  docker run --rm -v "$dir:/r:ro" ghcr.io/gitleaks/gitleaks:v8.30.1 git /r --log-opts="$range" --redact --no-banner --ignore-gitleaks-allow >/dev/null 2>&1 ||
    echo "gitleaks found something, or did not run"
  for c in $(git -C "$dir" rev-list "$range"); do
    while IFS= read -r f; do
      case $f in *.yaml | *.yml) ;; *) continue ;; esac
      case $f in *.sops.y*ml) ;; *) git -C "$dir" show "$c:$f" | grep -cE '^kind: *"?Secret"? *$' >/dev/null || continue ;; esac
      git -C "$dir" show "$c:$f" | yq -N '(.sops.mac // "none"), ((.data // {}) | .[]), ((.stringData // {}) | .[])' > "$DIR/values" 2>/dev/null || echo "unreadable" > "$DIR/values"
      if grep -qv '^ENC\[' "$DIR/values"; then echo "$f is a Secret that is not encrypted"; fi
      rm -f "$DIR/values"
    done < <(git -C "$dir" diff-tree -r -m --root --no-commit-id --name-only --diff-filter=d "$c")
  done
}
publish() {
  local repo=$1 dir=$DIR/$1 ref name state bad allowed sealed
  # allowed: what the loop may change. sealed: the only encrypted files among it.
  case $repo in
    home-ops-hiro) allowed='^(docs|scripts/mac-pro-llm|kubernetes/apps/(default/llm|monitoring/(blackbox-exporter|kube-prometheus-stack))/app)/'
      sealed='kubernetes/apps/default/llm/app/(images-secret|gateway-key)\.sops\.yaml' ;;
    home-ops-private) allowed='^((docs|inventories|playbooks|roles)/|scripts/ai-seal\.sh$|(Taskfile\.yaml|renovate\.json)$)'
      sealed='none' ;;
  esac
  [ -d "$dir" ] || gh repo clone "$OWNER/$repo" "$dir" -- -q
  git -C "$dir" fetch -q origin
  # Fails when there is nothing to publish.
  docker exec ai-loop git -C "/work/$repo" bundle create -q - --branches='ai/pr-*' --not origin/main > "$dir.bundle" 2>/dev/null || return 0
  git -C "$dir" fetch -q "$dir.bundle" '+refs/heads/ai/pr-*:refs/loop/ai/pr-*'
  for ref in $(git -C "$dir" for-each-ref --format='%(refname)' refs/loop/ai/); do
    name=${ref#refs/loop/}
    bad=$(git -C "$dir" diff --no-renames --name-only "origin/main...$ref" | grep -vE "$allowed" || true)
    bad+=" $(git -C "$dir" diff --no-renames --name-only "origin/main...$ref" | grep -F .sops. | grep -vxE "$sealed" || true)"
    if [ -n "${bad// /}" ]; then echo "REFUSED $repo $name, it changes:" $bad; continue; fi
    state=$(gh pr list -R "$OWNER/$repo" --head "$name" --state all --json state --jq '.[0].state // "NONE"')
    case $state in MERGED|CLOSED) continue ;; esac
    bad=$(leaks "$repo" "$dir" "$ref" | sort -u)
    if [ -n "$bad" ]; then echo "REFUSED $repo $name:" $bad; continue; fi
    git -C "$dir" push -q origin "$ref:refs/heads/$name"
    if [ "$state" = NONE ]; then
      gh pr create -R "$OWNER/$repo" --base main --head "$name" \
        --title "$(git -C "$dir" log -1 --format=%s "$ref")" --body "$(git -C "$dir" log -1 --format=%b "$ref")"
    fi
  done
}
while true; do
  for repo in home-ops-hiro home-ops-private; do publish "$repo" || echo "$repo: failed, trying again"; done
  [ -z "${ONCE:-}" ] || exit 0
  sleep 120
done
```

## Not part of this work

Do not start these. Each has a reason and a trigger.

| Item | Why not now | Start when |
|---|---|---|
| Images on the GPU | wrong images reported on these cards, and a card hung | revisit register #34, by 2027-03-31 |
| Failover to Ollama | needs Envoy Gateway's `Backend` API, which is off here. Ollama runs a smaller model at about 5 tokens/s and its context is 4,096 tokens, so long prompts would lose text | an outage hurts a real workflow |
| Hermes on this endpoint | too slow at the context it needs; the owner said to leave Hermes unmodified | the owner asks |
| n8n workflows | the owner has another session on it, and workflow exports stay out of Git | never here |
| A Talos node on `vm08` | the owner must first add an SSD and VLAN 25 on the switch port | both are done |
| TLS between the gateway and the VM | accepted for now: prompts and keys cross the home network in plain HTTP. With the firewall, a stolen key works only from the cluster's network | prompts become sensitive, or untrusted devices share that network |
| Caller names in the gateway's access log | it changes the log format for every app behind the gateway | you need to know which app made a call |
| LiteLLM | two critical advisories on 2026-12-18 | token budgets are needed |
| Tailscale on the VM itself | not needed: the router already carries the home network over Tailscale | you want access while the router is down |
| Host-side GPU scripts as Ansible | they run once per machine, from the console, and a mistake can stop the host booting | a third Mac Pro |

When tasks 1 to 7 are done, mark this file **historical** and update its row in [README](README.md).
