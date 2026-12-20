# Spike: hosting local LLMs

> **Status:** design. CPU-only Ollama runs in `default` (`kubernetes/apps/default/ollama/`) for n8n's feed classification. Whether
> to host a larger model for the Hermes agent is open and waits on hardware this cluster does not have (a Mac Pro 6,1 candidate is
> planned below and since built: measured results and current decisions are in [local-llm](local-llm.md)). The colibri figures below
> come from its own README and API docs and were never run here.

## Question

Can the cluster, or the Proxmox hosts under it, run a local model well enough to (a) classify feed items for n8n in bulk and
(b) act as the brain of the Hermes agent (`kubernetes/apps/default/hermes-ai-agent/`)? The prompt was
[colibri](https://github.com/JustVugg/colibri), a C inference engine that keeps dense weights in RAM and streams the routed experts
of a large MoE model from disk. Theme 1 of [homelab-goals](homelab-goals.md) is the reason to ask.

## What we found (2026-10-30)

**Hardware is the limit, not software.** Proxmox-reported memory use that day, no GPU anywhere:

| Host | Cores | RAM | Used | Free |
|---|---|---|---|---|
| vm03 | 4 | 31.2 GB | 65.8% | ~10.7 GB |
| vm01 | 6 | 31.2 GB | 77.9% | ~6.9 GB |
| vm04 | 4 | 15.5 GB | 82.2% | ~2.7 GB |
| vm02 | 6 | 15.5 GB | 84.3% | ~2.4 GB |
| vm05 | 4 | 15.4 GB | 84.7% | ~2.4 GB |
| vm07 | 4 | 7.7 GB | 90.4% | ~0.7 GB |

No host had 16 GB free. The Kubernetes nodes are ~11.8 Gi VMs with 2 to 4 CPUs and thin request headroom ([gotchas-cluster](gotchas-cluster.md)).
This is a snapshot: re-read `get_nodes` before relying on it.

**colibri, as documented.** Apache-2.0, OpenAI-style and Anthropic-style endpoints, tool calling on most engines, a ~115 MB slim
image. Its Docker docs call under 16 GB RAM "No" and ask for 32 GB and a fast SSD. Its own CPU numbers: ~6 to 10 tok/s for
Qwen3.6-35B-A3B on a Ryzen 7 CPU or iGPU, ~1.2 tok/s for DeepSeek V4 Flash on a Ryzen 9 CPU. It warns that agent clients send
10 to 20k-token system prompts, which is slow to prefill on CPU. No GGUF loading is mentioned. Fresh and fast-moving; expect breaking changes.

| Server | Fit here |
|---|---|
| llama.cpp server / Ollama | Broadest model support (GGUF), the most mature tool calling, runs on CPU. **Chosen.** |
| vLLM | Best throughput, but needs a GPU. |
| colibri | Worth a trial for big MoE models on a box with 32 GB+ RAM and NVMe; not on a cluster node (weights stream from disk, and Longhorn is the wrong disk). |

## Decision

- **Bulk classification: yes, in the cluster.** The first workload is the Lifehacker branch of the "Readwise Flows" n8n workflow
  (about 12 to 24 items a day, four labels on a short summary). That is prefill-light and latency-insensitive, so a small model on
  CPU is enough. Hosted Sonnet was doing it; a rough guess is cents a month, so the case is privacy, learning and a hybrid setup, not savings (unmeasured).
- **A dedicated worker node was considered and deferred.** It would be a VM carved from vm03, the only host with room, and a
  pod on an existing node was enough to measure first.
- **The Hermes brain stays on a hosted model for now.** An agent loop needs a 20 to 35B model with reliable tool calls and long
  prompts. That is not viable on these CPUs.
- **If that changes,** host it off-cluster (a Mac with Apple silicon, or a mini-PC with 32 to 64 GB and NVMe) as an
  OpenAI-compatible endpoint, reached from the cluster by an `ExternalName` Service plus a base-URL setting in Hermes. How Hermes
  takes its model settings was not checked here; read its manifests first.
- A hosted fallback for Hermes was left undecided.

## What happened next

The original plan picked the `qwen3:4b` tag, which is the **thinking** build, with memory and CPU values flagged as unmeasured
guesses. Within a week it OOMKilled and saturated its node: [ollama-oom-rca](ollama-oom-rca.md). The fix was the instruct build
and bounded memory and CPU. Two lessons carry over to any model added later: check what a tag really is (`ollama ps`, the model
card) before sizing for it, and treat unmeasured limits as a short-lived guess ([revisit-register](revisit-register.md) #20).

## Candidate: Mac Pro 6,1 as a seventh Proxmox host (2026-12-06)

> **Outcome (2026-12-19):** built, as a VM with both GPUs passed through rather than the LXC in step 3. See [local-llm](local-llm.md). The
> text below is the plan as written before any test. What differed: the GPUs' wrong-VBIOS problem and the reset risk were both solved in the VM
> ([runbook-mac-pro-llm-node](runbook-mac-pro-llm-node.md)); Vulkan works for llama.cpp but gives wrong images in `stable-diffusion.cpp`; and
> `hiro-cmp-06` was built on another host, so a Talos worker on the Mac Pro is still only an idea.

> **Status:** plan, nothing run. A used Mac Pro 6,1 ("trash can": Xeon E5-1680 v2 8 cores / 16 threads, 128 GB DDR3 ECC,
> 256 GB Apple SSD, 2x FirePro D700) was bought for the lab. Every speed figure below is a guess to be measured. Facts about the
> hardware come from its spec sheet and memory, not from a test on this unit.

### Why it matters

It meets the revisit trigger below on both counts: 128 GB is more RAM than the six current hosts combined, and it carries two
GPUs. Proxmox showed (checked 2026-12-06) hosts at 65 to 88% memory, the `hiro-cmp-*` nodes at 91 to 100% of 11.7 GB, and **vm05
OFFLINE** with VM-104 unknown. Fix or remove vm05 before joining. This is not about quorum: 7 votes need 4, so with vm05 down
(6 of 7 online) two more hosts can still fail or be taken down for maintenance. The reason is that vm05 is an unexplained offline
host, and its VM-104 state is unknown; do not grow the cluster around it.

### What the hardware can and cannot do

- **CPU is old.** Ivy Bridge has AVX but **no AVX2**. Prefill is slow, which hurts agent clients that send 10 to 20k-token prompts
  (Hermes). Images built for x86-64-v3 die with "illegal instruction"; check any ML image before scheduling it there, and give the
  Talos VM CPU type `host`.
- **Memory bandwidth (~60 GB/s) sets decode speed.** A dense 70B Q4 is ~1 tok/s. A MoE such as Qwen3-30B-A3B (~18 GB, ~3B active
  per token) is the sweet spot; a guess is 8 to 15 tok/s, unmeasured.
- **The GPUs are GCN 1.0 (Tahiti), 6 GB each, ~3.5 TFLOPS fp32.** No CUDA, no ROCm. Vulkan is the only compute path, and it is
  untested here. Each card holds a 7B Q4 model, not more; the two do not pool for diffusion.
- **Ollama's image generation (as of the early-2026 release notes; re-check) is built on Apple's MLX and will not run here.**
  Image generation on this box means `stable-diffusion.cpp` (CPU or Vulkan), minutes to tens of minutes per image. Fine for an
  async n8n job; keep Gemini as the fallback.
- **No PCIe slot.** The GPUs cannot be upgraded. Storage is 256 GB internal; models need Thunderbolt 2 storage or NFS.

### Plan

1. **Prerequisite:** resolve vm05. Match the PVE major version of the cluster. The new node must hold no VMs when it joins.
2. **Install Proxmox on the Mac Pro.** It may need `nomodeset` in the installer and may not boot from the Apple SSD (fall back to
   USB or Thunderbolt boot). Join `koopmans-vm`. Add it as a backup source for `pbs01`.
3. **Test the GPUs before designing around them.** On the host set `amdgpu.si_support=1 radeon.si_support=0`, bind-mount
   `/dev/dri` into an LXC running Docker, and try llama.cpp's Vulkan build and `stable-diffusion.cpp`. This avoids VFIO and the
   Tahiti reset-bug risk, and shares both cards. If Vulkan is slower than CPU or fails, drop the GPUs from the design.
4. **Talos worker `hiro-cmp-06`:** 6 to 8 vCPU, 32 to 48 GB RAM, CPU type `host`. Taint it for heavy pods so memory-hungry
   workloads (Ollama, n8n, Hermes) leave the 11.7 GB nodes. Size the Longhorn disk to what the internal SSD can spare, or keep
   it out of Longhorn. Note: `talos/topf.yaml` cannot express VM RAM ([gotchas-cluster](gotchas-cluster.md)); set it in Proxmox.
5. **Inference guest (plain Ubuntu VM or LXC, not Talos):** Ollama or llama.cpp on the CPU, plus the GPUs if step 3 passes.
   Serve an OpenAI-compatible endpoint; the cluster reaches it through an `ExternalName` Service (the off-cluster pattern in the
   Decision above). Re-test a 20 to 35B MoE here and settle the Hermes brain.
6. **Church LED sign images:** an n8n workflow calls the local `stable-diffusion.cpp` endpoint for background art only, then
   overlays text in code and resizes or dithers to the panel resolution. Decide after the sign resolution is known.

### Passing the GPUs into Talos and Kubernetes: not recommended

Possible in principle, poor value:

- Host side: `intel_iommu=on iommu=pt`, `vfio-pci`, blacklist `radeon`/`amdgpu`. Risks: Tahiti reset bug (a VM reboot may need a host
  reboot), the boot display GPU needs `video=efifb:off`, and GPUs parked on `vfio-pci` may idle hot with no power management.
- Guest side: Talos needs the `amdgpu` driver with SI support (`amdgpu.si_support=1`) and Tahiti firmware. Not verified whether
  Talos's kernel or the amdgpu extension provides either; a custom image is likely.
- Kubernetes side: the AMD ROCm device plugin does not support GCN1. The only route is a generic device plugin exposing
  `/dev/dri/renderD128` to Vulkan builds of llama.cpp or `stable-diffusion.cpp`.
- That is a custom Talos image and a fragile upgrade path for GTX 1050 Ti-class compute with 6 GB. If a GPU is wanted in the
  cluster, a 12 GB NVIDIA card in a normal tower is the better purchase.

### Measure before committing

On the Mac Pro under Ubuntu, record: tokens per second for a 7B Q4 and a 30B-A3B Q4 on CPU and on Vulkan; seconds per image for
SD 1.5 at 512 px, SDXL at 1024 px and a quantized FLUX or Z-Image on CPU and Vulkan; idle and loaded watts; fan noise. Put the
numbers back in this doc and replace the guesses above.

## Revisit when

- A Mac or mini-PC with 32 GB or more is available as an inference host. Then re-test a 20 to 35B MoE (with colibri and with
  llama.cpp) and decide on the Hermes brain.
- Classification expands from one site to every feed item, or embeddings and RAG are added. Volume then changes the case for a
  dedicated worker node.
- A Proxmox host gains 16 GB or more of free RAM, or a GPU. **Met on paper by the Mac Pro 6,1 above (2026-12-06); revisit once
  it is joined and measured.**
