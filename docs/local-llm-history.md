# Local LLM on the Mac Pro: how it got here

> **Status:** historical (work done 2026-12-19 to 2026-12-22). What was built, what was rejected and why, what broke, and what is still open. How it works today is in
> [local-llm](local-llm.md); building the host is in [runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md); running the VM is in `docs/runbooks/ai-server.md` in the private
> repository `home-ops-private`. This page replaces the task plan an agent worked from; the full plan is in Git:
> `git show 6fa9722a:docs/plan-local-llm-remaining.md`.

## In short

A used 2013 Mac Pro (two FirePro D700 cards, 6 GB each) joined Proxmox as `vm08`. One Ubuntu VM on it, `trashcan-ai`, owns both cards and serves Qwen3-8B at about
20 tokens/s, plus small images on the CPU. The cluster gives it a URL, a key per app, limits, probes and alerts. An Ansible role builds and updates the VM.
It suits short jobs, under about 8K tokens. It is too slow for an agent with a long context.

## Timeline

| Date | What | Where |
|---|---|---|
| 2026-10-30 | Decided on CPU Ollama for n8n, and a hosted model for Hermes | [spike-local-llm-hosting](spike-local-llm-hosting.md) |
| 2026-12-06 | Planned the Mac Pro as a candidate host | same |
| 2026-12-19 | Both GPUs passed through to the VM; endpoint live behind the gateway | #1301 |
| 2026-12-20 | Playbook and host scripts; long-context test; a card hung during it | #1311 |
| 2026-12-21 | Limits, first alerts, CPU image tests, live checks of limits and DNS | #1327, #1335 |
| 2026-12-22 | An agent loop built the role, metrics, logs, image endpoint and updates, from a reviewed plan | #1339, #1341, #1343, #1344, #1345; private #52, #59 |

## Choices

| Chosen | Instead of | Why |
|---|---|---|
| A VM that owns both GPUs | An LXC container, or GPUs inside Talos | Talos would need a custom image, and AMD's Kubernetes plugin does not support these cards. The spike's plan was an LXC; the VM's worry, resetting the cards, was solved by resetting them through their PCIe ports |
| `llama.cpp` through Vulkan | CUDA or ROCm | Neither supports these cards |
| Envoy Gateway for keys and limits | LiteLLM | No database needed, and LiteLLM had two critical advisories on 2026-12-18 |
| Images on the CPU | Images on the GPUs | Others report wrong images through Vulkan on these cards, and a card hung here under a long LLM run |
| An Ansible role in the private repository | The shell scripts that set the VM up by hand | Repeatable for a second machine, with updates that roll back by themselves |
| Hermes stays on a hosted model | This endpoint | 32K tokens took 5m39s to read, and Hermes needs about 64K |

## What broke, and what it taught

- **A long GPU run hung a card (2026-12-20).** Only stopping and starting the VM in Proxmox cleared it; a reboot inside the VM did not. Hence no long GPU runs, and the
  `LlmNotAnswering` alert for a server that says it is healthy but cannot answer. Recovery: [runbook](runbook-mac-pro-llm-node.md), *After a hang*.
- **LAN calls failed while pods worked (fixed 2026-12-21).** The router had a host override that sent the name straight to the VM, past the gateway ([local-llm](local-llm.md), *Traps*).
- **A bug would have stopped every fresh VM build.** The role copied an old key file that exists only on the first VM. Tests on that VM could not see it; review did. The fix was
  checked on the existing VM only.
- **The alert test sent no Telegram message.** The alert cleared before the 5-minute wait that groups warnings ended. A test of delivery must keep the server down for over 10 minutes.

## The agent loop

Each round started a fresh agent (Sonnet 5.5, medium effort) in a container. It read the plan and a state file, did one step, checked it on the real VM and wrote down the evidence.
The owner merged every pull request. The scripts are in the old plan, sections *The loop* and *Publishing*. To do this again:

- **Limit by what the container holds, not by forbidden commands.** It had a key for one VM, and no GitHub token, cluster access or `age.key`. A script on the Mac published its
  branches, and refused any that touched other paths or held a secret.
- **Give each round a time limit.** A helper process hung and the loop waited on it. The fix, `timeout --foreground -k 30 45m` in front of `claude`, was made in the
  container and is not in the old plan's script.
- **Ask for proof that a check can fail.** A speed floor of 999 tokens/s proved both the check and the rollback.
- **Review the result separately.** Every "done when" had passed when review found the key-file bug.
- **Long jobs need a log to poll.** A tool call stopped at 120 s, but the build it had started kept running on the VM, and two builds in one folder collide.

## Still open (checked 2026-12-22)

| What | Where it is tracked |
|---|---|
| The limits are guesses | [revisit-register](revisit-register.md) #40 |
| SSH over Tailscale fails from a hotspot | #39 |
| Images on the GPU | #34 |
| Whether to keep the in-cluster Ollama | #35 |
| The role has never built a VM from nothing | The first rebuild or second Mac Pro will show it |
| Changing the LLM key was tested up to the step that drops the old key | The next key change |
| Clean-up after the loop | Below, for the owner |

**Clean-up, in this order:**

1. Make sure the normal `home-ops-private` devcontainer can log in to the VM: `task ssh:key:check HOST=192.168.1.33`. If it cannot, install its key first, or nobody can run
   `task ai:update` after step 2.
2. Remove the key that ends in ` ai-loop` from `authorized_keys` of both root and the login user on the VM.
3. Delete the container `ai-loop` and its three volumes. They hold that key and a Claude sign-in.
4. Delete the Proxmox snapshot `before-ai-role` once the role has run well for a few days. If the thin pool fills up, the VM stops.

## Not done on purpose

| Item | Why not now | Start when |
|---|---|---|
| Failover to Ollama | Needs Envoy Gateway's `Backend` API, which is off here. Ollama is about four times slower and its context is 4,096 tokens, so long prompts would lose text | An outage hurts a real workflow |
| A Talos node on `vm08` | Needs another SSD, and VLAN 25 on the switch port | Both are done |
| TLS between the gateway and the VM | Accepted for now: prompts and keys cross the home network in plain HTTP. With the VM's firewall, a stolen key works only from the cluster's network | Prompts become sensitive, or untrusted devices share that network |
| Caller names in the gateway's access log | It changes the log format for every app behind the gateway | You need to know which app made a call |
| LiteLLM | See *Choices* | Token budgets are needed; read its advisories first |
| Tailscale on the VM itself | The router is meant to carry the home network over Tailscale | You want access while the router is down, or #39 cannot be fixed |
| Host GPU scripts as Ansible | They run once per machine, and a mistake can stop the host from booting | A third Mac Pro |

n8n workflows that use the endpoint live in n8n, not in Git.
