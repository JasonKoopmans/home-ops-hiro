#!/bin/bash
# Prepare a Mac Pro 6,1 Proxmox host for GPU passthrough. Runs on the host as root.
# Usage: inspect|vfio|undo-vfio|create-vm   (see docs/runbook-mac-pro-llm-node.md)
# inspect changes nothing and needs no settings file.
set -euo pipefail
R=${R:-}                       # test prefix, empty on the real host
PCI=$R/sys/bus/pci/devices
CONF=$R/etc/modprobe.d/d700-vfio.conf
MODS=$R/etc/modules-load.d/d700-vfio.conf

die() { echo "STOP: $*" >&2; exit 1; }

load() {
  if [ -z "${VMID:-}" ]; then
    # shellcheck source=/dev/null
    . "$(dirname "$0")/${NODE:?set NODE to the name of a .env file beside this script}.env"
  fi
  [ "$(hostname)" = "$HOST" ] || die "this is $(hostname), not $HOST"
}

inspect() {
  local f dev group port members flags
  echo "host: $(hostname), kernel $(uname -r), $(nproc) threads, $(awk '/MemTotal/{print int($2/1048576)}' /proc/meminfo) GiB RAM"
  for f in "$PCI"/*; do
    [ "$(cat "$f/vendor")" = 0x1002 ] || continue
    case "$(cat "$f/class")" in 0x03*) ;; *) continue ;; esac
    dev=${f##*/}
    group=$(basename "$(readlink -f "$f/iommu_group")")
    members=$(cd "$f/iommu_group/devices" && echo *)
    port=$(basename "$(dirname "$(readlink -f "$f")")")
    echo "GPU ${dev%.*}: id $(cat "$f/device"), root port $port, IOMMU group $group holds: $members"
  done
  # Byte 37 of the DMAR table: an odd value means the firmware declares interrupt remapping.
  flags=$(od -An -tu1 -j37 -N1 "$R/sys/firmware/acpi/tables/DMAR" 2>/dev/null | tr -d ' ' || true)
  echo "DMAR flags: ${flags:-no DMAR table} (even = no interrupt remapping, so allow_unsafe_interrupts is needed)"
  if [ -e "$R/sys/firmware/acpi/tables/VFCT" ]; then echo "VFCT table: present"; else echo "VFCT table: MISSING, no VBIOS source"; fi
}

vfio() {
  load
  local f dev id
  for f in "$PCI"/*; do
    dev=${f##*/}
    id=$(cat "$f/vendor" "$f/device" | sed 's/^0x//' | paste -sd: -)
    case ",$GPU_IDS," in *",$id,"*) ;; *) continue ;; esac
    case "$dev" in "$GPU_A".*|"$GPU_B".*) ;; *) die "$dev also matches $GPU_IDS but is not one of the two GPUs" ;; esac
  done
  for dev in "$GPU_A.0" "$GPU_A.1" "$GPU_B.0" "$GPU_B.1"; do [ -e "$PCI/$dev" ] || die "$dev does not exist"; done
  cat > "$CONF" <<CONFFILE
# allow_unsafe_interrupts lets a hostile guest inject interrupts into this host.
# It is only acceptable while the GPU VM is trusted, single-purpose and off the internet.
options vfio_iommu_type1 allow_unsafe_interrupts=1
options vfio-pci ids=$GPU_IDS
softdep amdgpu pre: vfio-pci
softdep radeon pre: vfio-pci
softdep snd_hda_intel pre: vfio-pci
blacklist amdgpu
blacklist radeon
CONFFILE
  printf '%s\n' vfio_iommu_type1 vfio-pci > "$MODS"
  update-initramfs -u -k all
  echo "VFIO SET. Run host-gpu.sh fix next, then reboot once. The attached screen will freeze early in boot; use SSH or the web page."
}

undo-vfio() {
  load
  rm -f "$CONF" "$MODS"
  update-initramfs -u -k all
  echo "VFIO REMOVED. Reboot to give the GPUs back to the host."
}

create-vm() {
  load
  local iso=$R/var/lib/vz/template/iso/$ISO
  if compgen -G "$R/etc/pve/nodes/*/*/$VMID.conf" >/dev/null; then die "ID $VMID is already used in this Proxmox cluster"; fi
  [ -s "$iso" ] || die "missing $iso"
  echo "$ISO_SHA256  $iso" | sha256sum -c - || die "the ISO does not match its checksum"
  # Secure Boot keys stay out (pre-enrolled-keys=0); CPU type host exposes the real instruction set.
  qm create "$VMID" --name "$VMNAME" --ostype l26 --machine q35 --bios ovmf \
    --efidisk0 "$STORAGE:1,efitype=4m,pre-enrolled-keys=0" \
    --cpu host --sockets 1 --cores "$VM_CORES" --memory "$VM_MEM" --balloon 0 \
    --scsihw virtio-scsi-single --scsi0 "$STORAGE:$VM_DISK,discard=on,iothread=1,ssd=1" \
    --ide2 "local:iso/$ISO,media=cdrom" --net0 "virtio,bridge=$BRIDGE" \
    --boot 'order=scsi0;ide2' --vga std --agent enabled=1 --onboot 0
  echo "VM CREATED. Reserve its address on the router, then install Ubuntu from the Proxmox console:"
  qm config "$VMID" | grep '^net0'
}

main() {
  case "${1:-}" in
    inspect|vfio|undo-vfio|create-vm) "$1" ;;
    *) die "usage: inspect|vfio|undo-vfio|create-vm" ;;
  esac
}
main "$@" </dev/null
