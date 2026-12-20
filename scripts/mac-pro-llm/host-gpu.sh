#!/bin/bash
# Pass both GPUs of a Mac Pro 6,1 to its VM. Runs on the Proxmox host as root.
# Usage: fix|unfix|attach-a|attach-b|detach|cycle|check|status
# fix:      stop PCIe hotplug handling on the two GPU ports (reboot afterwards)
# attach-a: give the first GPU to the VM and check it; attach-b adds the second
# detach:   take every GPU out of the VM
# cycle:    stop and start the VM twice, checking the GPUs each time
set -euo pipefail
R=${R:-}                       # test prefix, empty on the real host
HP=$R/sys/bus/pci_express/drivers/pciehp
PCI=$R/sys/bus/pci/devices
HELPER=$R/usr/local/sbin/d700-no-hotplug
UNIT=$R/etc/systemd/system/d700-no-hotplug.service

die() { echo "STOP: $*" >&2; exit 1; }

load() {
  if [ -z "${VMID:-}" ]; then
    # shellcheck source=/dev/null
    . "$(dirname "$0")/${NODE:?set NODE to the name of a .env file beside this script}.env"
  fi
  [ "$(hostname)" = "$HOST" ] || die "this is $(hostname), not $HOST"
}

guard_vm() {
  [ "$(qm config "$VMID" | awk '$1=="name:"{print $2}')" = "$VMNAME" ] || die "VM $VMID is not $VMNAME"
}

stop_vm() {
  if grep -q running <<<"$(qm status "$VMID")"; then
    echo "Shutting down VM $VMID (up to 2 minutes)..."
    qm shutdown "$VMID" --timeout 120 || die "VM did not shut down. Use Stop in the Proxmox UI, then run this again"
  fi
}

hotplug_bound() { compgen -G "$HP/$PORT_A:pcie*" >/dev/null || compgen -G "$HP/$PORT_B:pcie*" >/dev/null; }

driver_of() {
  if [ -e "$PCI/$1" ]; then basename "$(readlink "$PCI/$1/driver" || echo none)"; else echo MISSING; fi
}

on_vfio() { [ "$(driver_of "$1.0")" = vfio-pci ] && [ "$(driver_of "$1.1")" = vfio-pci ]; }

gpus_in_config() { qm config "$VMID" | grep -c '^hostpci' || true; }

status() {
  guard_vm
  local f
  qm status "$VMID"
  qm config "$VMID" | grep -E '^(hostpci|onboot)' || echo "no GPU in the VM config"
  for f in "$GPU_A.0" "$GPU_A.1" "$GPU_B.0" "$GPU_B.1"; do echo "$f driver: $(driver_of "$f")"; done
  if hotplug_bound; then echo "hotplug on GPU ports: ON"; else echo "hotplug on GPU ports: off"; fi
}

fix() {
  cat > "$HELPER" <<SH
#!/bin/bash
# Stop pciehp from managing the two GPU root ports. It mistakes the reset that
# VFIO does at VM start for a card removal. Thunderbolt ports are left alone.
d=/sys/bus/pci_express/drivers/pciehp
for s in "\$d"/$PORT_A:pcie* "\$d"/$PORT_B:pcie*; do
  if [ -e "\$s" ]; then echo "\${s##*/}" > "\$d/unbind"; fi
done
SH
  chmod 755 "$HELPER"
  cat > "$UNIT" <<'SH'
[Unit]
Description=Disable PCIe hotplug handling on the GPU root ports
Before=pve-guests.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/d700-no-hotplug

[Install]
WantedBy=multi-user.target
SH
  systemctl daemon-reload
  systemctl enable d700-no-hotplug.service
  echo "FIX INSTALLED. Reboot $HOST, then run attach-a."
}

unfix() {
  systemctl disable d700-no-hotplug.service
  rm -f "$HELPER" "$UNIT"
  systemctl daemon-reload
  echo "FIX REMOVED. Reboot to restore hotplug handling."
}

# Ask the guest, through its agent, how many GPUs amdgpu initialised.
check() {
  guard_vm
  local want out f ok=1
  want=$(gpus_in_config)
  [ "$want" -gt 0 ] || die "no GPU in the VM config"
  echo "Waiting for the guest (up to 2 minutes)..."
  for _ in $(seq 1 24); do
    if qm agent "$VMID" ping >/dev/null 2>&1; then break; fi
    sleep 5
  done
  for _ in $(seq 1 6); do
    # shellcheck disable=SC2016  # expanded in the guest, not here
    out=$(qm guest exec "$VMID" --timeout 30 -- bash -c '
      n=$(dmesg | grep -c "Initialized amdgpu"); echo "GPUS=$n="
      for c in /sys/class/drm/card*/device/vbios_version; do [ -e "$c" ] && echo "$(basename "$(readlink -f "${c%/*}")") $(cat "$c")"; done
      dmesg | grep -iE "amdgpu.*(error|fail|timeout|hang|fault)" | head -15' 2>&1 || true)
    if grep -q "GPUS=$want=" <<<"$out"; then break; fi
    sleep 5
  done
  printf '%b\n' "$out"
  grep -q "GPUS=$want=" <<<"$out" || ok=0
  grep -q "$PART_A" <<<"$out" || { echo "the first card's VBIOS $PART_A is missing"; ok=0; }
  if [ "$want" = 2 ]; then
    grep -q "$PART_B" <<<"$out" || { echo "the second card's VBIOS $PART_B is missing"; ok=0; }
  fi
  on_vfio "$GPU_A" || { echo "the host took $GPU_A back from the VM"; ok=0; }
  echo "== host PCIe messages"
  dmesg | grep -E 'pciehp: Slot\(|AER:|DMAR:.*fault|not ready|Unable to change power' | tail -10 || true
  if [ "$ok" = 1 ]; then echo "CHECK OK: $want GPU(s) working in the guest"; else die "CHECK FAILED: expected $want GPU(s)"; fi
}

attach() { # config slot, GPU, ROM, GPUs already attached, root port
  guard_vm
  [ -s "$R/usr/share/kvm/$3" ] || die "missing /usr/share/kvm/$3"
  on_vfio "$2" || die "$2 is not on vfio-pci (reboot $HOST if status shows MISSING)"
  case "$(readlink -f "$PCI/$2.0")" in */"$5"/*) ;; *) die "$2 is not behind port $5" ;; esac
  if hotplug_bound; then die "hotplug is still on for a GPU port. Run fix, then reboot"; fi
  [ "$(gpus_in_config)" = "$4" ] || die "expected $4 GPU(s) in the VM config, found $(gpus_in_config)"
  stop_vm
  qm set "$VMID" "--$1" "$2,pcie=1,romfile=$3"
  qm start "$VMID" --timeout 180 || die "VM did not start with the GPU. Run detach to go back"
  check
}

attach-a() { attach hostpci0 "$GPU_A" "$ROM_A" 0 "$PORT_A"; }
attach-b() { attach hostpci1 "$GPU_B" "$ROM_B" 1 "$PORT_B"; }

detach() {
  guard_vm
  local s
  stop_vm
  for s in $(qm config "$VMID" | sed -n 's/^\(hostpci[0-9]*\):.*/\1/p'); do qm set "$VMID" --delete "$s"; done
  qm start "$VMID" --timeout 180
  echo "DETACHED."
}

cycle() {
  guard_vm
  local n
  for n in 1 2; do
    echo "######## restart $n of 2"
    stop_vm
    sleep 5
    qm start "$VMID" --timeout 180
    check
  done
  echo "RESTART TEST PASSED"
}

main() {
  case "${1:-}" in
    fix|unfix|attach-a|attach-b|detach|cycle|check|status) load; "$1" ;;
    *) die "usage: fix|unfix|attach-a|attach-b|detach|cycle|check|status" ;;
  esac
}
main "$@" </dev/null
