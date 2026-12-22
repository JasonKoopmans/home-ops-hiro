# Adding a Mac Pro 6,1 as an LLM node

> **Status:** reference. Every step was done once by hand on `vm08` (2026-12-19). The scripts in `scripts/mac-pro-llm/` were then
> generalised from the ones used there. They are linted and tested against a simulated host, but **not yet run on a real second machine**.

The result is a Proxmox host with one Ubuntu VM that owns both GPUs and runs `llama-server` on port 8080. How the cluster reaches it is
in [local-llm](local-llm.md).

**The VM must stay trusted, single-purpose and off the public internet.** This Mac's firmware does not declare interrupt remapping, so
passthrough needs `allow_unsafe_interrupts=1`. With that set, a hostile guest could attack the host.

## Before buying another one

| Check | Why |
|---|---|
| Two **D700** cards (6 GB each) | The only ones tested. D500 has 3 GB per card and D300 has 2 GB, so an 8B model does not fit, and their PCI IDs and VBIOS differ |
| 64 GB RAM or more | Larger MoE models overflow into system RAM |
| SSD with 150 GB free | Ubuntu, the build and a few models |

The CPU has AVX but no AVX2, so prebuilt images and binaries that need AVX2 crash with "illegal instruction".

A second machine is a second server, not a bigger one: one model is not spread across both. It gives room for another model, or a spare.

## Settings file

Each machine has one `scripts/mac-pro-llm/<host>.env`. Copy `vm08.env` and change at least `HOST`, `VMID` (free in the whole Proxmox
cluster), `VMNAME`, and whatever step 1 shows to be different. Keep secrets out of it: this repository is public.

Copy the folder to the host, and later to the VM, then name the settings file in `NODE`:

```bash
scp -r scripts/mac-pro-llm root@<host>:/root/
```

## On the Proxmox host, as root

Run these from `/root/mac-pro-llm` after `export NODE=<host>`. Stop at the first step that does not pass.

| # | Command | Pass |
|---|---|---|
| 1 | `bash host-prepare.sh inspect` | Two GPUs. Each IOMMU group holds only that GPU and its audio function. VFCT table present. Copy the addresses and root ports into the settings file |
| 2 | `python3 vfct-extract.py` | Two images with different part numbers. Copy file names and part numbers into the settings file, matching by PCI bus |
| 3 | `bash host-prepare.sh vfio` | `VFIO SET` |
| 4 | `bash host-gpu.sh fix`, then reboot the host | After the reboot, `bash host-gpu.sh status` needs the VM from step 5, so check with `lspci -nnk -d 1002:`: all four functions on `vfio-pci` |
| 5 | `bash host-prepare.sh create-vm` | `VM CREATED`, with the MAC address |
| 6 | Reserve the address on the router, then install Ubuntu (below) | SSH to the VM works |
| 7 | `bash host-gpu.sh attach-a` | `CHECK OK: 1 GPU(s)` |
| 8 | `bash host-gpu.sh cycle` | `RESTART TEST PASSED`: the card survives VM restarts without a host reboot |
| 9 | `bash host-gpu.sh attach-b`, then `cycle` again | `CHECK OK: 2 GPU(s)`, each with its own VBIOS |

- **The attached screen freezes early in boot after step 4.** That is expected: the host gives up its only graphics cards. Make sure SSH
  and the web page work before you reboot.
- **`failed to reset PCI device` at VM start is harmless.** VFIO resets the card through its PCIe port instead.
- **Skipping `fix` breaks passthrough.** The host mistakes the reset at VM start for a card being unplugged, and takes the GPU from the
  VM. The card then needs a host reboot.

**Ubuntu install:** use `VMNAME` as the hostname, turn on OpenSSH, and grow `ubuntu-lv` to the full volume group on the storage page.
After the first boot, run `sudo apt update && sudo apt install -y qemu-guest-agent && sudo systemctl start qemu-guest-agent`.

## In the VM, as your normal user

The software in the VM (llama.cpp build, model, service, keys, firewall, image server) is installed by the `ai_server` Ansible role in the private
repository `home-ops-private`: `docs/runbooks/ai-server.md` there covers onboarding a fresh VM, apply, check, update, rollback and key changes. Nothing is run by hand in
the VM any more. The benchmark scripts in this folder (`guest-*bench*`, copied to the VM by their `mac-*` wrappers) stay here; the context benchmark runs the role's
`/opt/ai/llama.cpp/current/llama-server`.

Then, on the host, let the VM start at boot: `qm set <VMID> --onboot 1`.

- The build is pinned by `ai_server_llama_cpp_version` in the role, and updates go through `task ai:update` (with a rollback if the checks fail).
- The server names both GPUs. If a card is missing it refuses to start, because overcommitting VRAM has crashed this machine.
- The keys are generated on the VM in `/etc/llama-server/keys/`. Put the gateway key in the cluster with `task ai:seal` (private repository), never in the settings file.

## In the cluster

Replacing `vm08`: change the address in `kubernetes/apps/default/llm/app/service.yaml` and `llm-gateway-key`.

Adding a second server next to it: this needs a design choice first, since each server generates its own key and the route adds only one.
The simplest way is to give both servers the same key, then add the second address as an endpoint. That only works when both serve
the same model name.

## Compare models at long context

`guest-context-bench.py` measures reading and writing speed as a prompt grows to 61,440 tokens, plus a 5-question tool-call check. It starts its own
private server, so the endpoint is down while it runs. Run it from your own computer:

```sh
bash scripts/mac-pro-llm/mac-context-bench.sh USER@VM quick   # first look: 4b at 4096 tokens
bash scripts/mac-pro-llm/mac-context-bench.sh USER@VM full    # 4b, 8b and 30b
```

It copies the files to the VM, stops `llama-server`, runs the benchmark in `tmux`, starts `llama-server` again and copies the results to
`~/Downloads/context-bench.csv`. If the connection drops, run the same command again to rejoin. `stop` ends a run early and brings the endpoint back.

The full run downloads about 26 GB the first time and can take over an hour; a step expected to pass 25 minutes is skipped. It stops if a card is over 95%
full after loading. Results are added to `~/context-bench.csv`. Run on the real machine 2026-12-20 for `4b` up to 32,768 tokens. The 61K step and the `8b`
and `30b` runs were stopped, so those paths, and the `stop` command, are unproven there.

**A long run can hang a card (2026-12-20).** During the full run, card `02:00` logged `ring gfx timeout`, then two failed resets
(`atombios stuck in loop`, `GPU reset end with ret = -22`), and the SSH session dropped. Afterwards `llama-server` started but never listened,
with about 4 GB still held on each card. The trigger is unconfirmed; most likely the 61K step, the longest one past 32K. To recover:

- Find it: `sudo dmesg | grep -iE 'amdgpu.*(timeout|reset)'` in the VM.
- **Stop** VM 113 and **start** it again, from the Proxmox UI or with `qm stop` and `qm start`. Use Stop, not Shutdown: a guest shutdown can
  hang on the stuck card. A reboot inside the guest or a service restart does not clear it. A fresh VM start resets both cards through their
  PCIe ports, the same reset the `cycle` step tests.
- Check: send a few requests through the gateway. Generation should return to about 20 tokens/s; the first one after loading is slower
  (9 tokens/s seen, 2026-12-20).

## Try image generation on the CPU

`guest-image-bench.sh` builds `stable-diffusion.cpp` for the CPU and times SD-Turbo and SDXL-Turbo at 512x512 with 1 and 4 steps. It leaves the
GPUs alone, because Vulkan gave wrong images on these cards and a long GPU run has hung one. `llama-server` stays up; image work runs at low
priority beside it, so LLM answers may slow down a little. Run it from your own computer:

```sh
bash scripts/mac-pro-llm/mac-image-bench.sh USER@VM setup   # build and download about 12 GB, once
bash scripts/mac-pro-llm/mac-image-bench.sh USER@VM run     # images and times to ~/Downloads/image-bench
```

The models are checked against their SHA-256 sums from Hugging Face. Measured on `vm08`, 2026-12-21, 8 threads, 512x512, beside a running
`llama-server`:

| Model | 1 step | 4 steps | Per step | Decoding the image |
|---|---|---|---|---|
| SD-Turbo | 36 s | 61 s | 8.5 s | 25 s |
| SDXL-Turbo | 42 s | 82 s | 13.5 s | 25 s |

All four images were correct. The full-size image decoder (VAE) costs 25 s every time, so `run` also makes each image with a tiny
decoder (`--taesd`: `taesd` for SD-Turbo, `taesdxl` for SDXL-Turbo), saved as `<model>-<steps>-tiny.png`. Measured 2026-12-21, generation
time from each log:

| Model | 1 step, tiny | 4 steps, tiny | Decoding |
|---|---|---|---|
| SD-Turbo | 13 s | 38 s | 2 s |
| SDXL-Turbo | 19 s | 59 s | 2 s |

The tiny decoder cut decoding from 25 s to 2 s and worked for SDXL-Turbo too, although `stable-diffusion.cpp`'s docs list it only for SD 1.x.
The pictures match the full-decoder ones closely, with slightly coarser fur and snow texture. Use the tiny decoder by default and the full one
when fine detail matters. The step time is now most of the cost: 8.5 s a step for SD-Turbo, 13.5 s for SDXL-Turbo.

## Sharing the host with other VMs

Checked on `vm08`, 2026-12-19: 126 GB RAM with about 58 GB free, 8 cores / 16 threads, and a 138 GB thin pool. The GPU VM's disk may grow to
110 GB, so only about 28 GB can be promised to anything else. A full thin pool breaks every VM on it, so add a disk before adding a VM.

A Talos worker there also needs VLAN 25 on the host's switch port, CPU type `host`, a taint, and no Longhorn disk.

## After a hang

The VM and `vm08` ship their kernel log and journal to Loki (checked 2026-12-22). **Read the kernel log there first**, before touching the VM:
`{host="trashcan-ai"} |= "amdgpu"` shows `timeout`, `reset` or `failed` lines from the stuck card. Queries for the other signals are in
[local-llm](local-llm.md) (*Monitoring*).

**Then stop the VM and start it again in Proxmox** (`qm stop 113`, then `qm start 113`). Use Stop, not Shutdown, which can hang on the stuck card. A reboot
inside the VM or a service restart does not clear it. Check with a few requests: about 20 tokens/s after a slower first one. The hang this comes from is
described under *Compare models at long context*.

## Testing the scripts

`bash scripts/mac-pro-llm/host-scripts.test.sh` runs the host scripts against a simulated Proxmox host in Docker. It touches no real machine.
`guest-context-bench.test.sh` does the same for the context benchmark, with a fake model server.
Run the matching one after any change to a script.

## Undo

| To undo | Command |
|---|---|
| The service | the snapshot, or `task ai:update` to the previous version (private repository, `docs/runbooks/ai-server.md`) |
| GPUs in the VM | `bash host-gpu.sh detach` (host) |
| Hotplug fix and vfio | `bash host-gpu.sh unfix`, `bash host-prepare.sh undo-vfio`, then reboot the host |

If the host is unreachable after step 4, press `e` in the GRUB menu, add `module_blacklist=vfio_pci` to the `linux` line and boot. This
recovery path is untested.
