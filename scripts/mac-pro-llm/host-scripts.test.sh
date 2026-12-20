#!/bin/bash
# Test the Proxmox host scripts against a simulated host in a container. Touches no real machine.
# Usage: bash scripts/mac-pro-llm/host-scripts.test.sh   (needs Docker)
set -u
if [ "${IN_TEST:-}" != 1 ]; then
  here=$(cd "$(dirname "$0")" && pwd)
  # SYS_ADMIN only so the test can change the container's own hostname
  exec docker run --rm --cap-add SYS_ADMIN --hostname vm08 -e IN_TEST=1 -v "$here:/s:ro" python:3.13-slim bash /s/host-scripts.test.sh
fi
fails=0
export R=/r NODE=vm08; cp -r /s /w; cd /w || exit 1
mkdir -p /b /r/etc/{modprobe.d,modules-load.d,systemd/system} /r/usr/{local/sbin,share/kvm} /r/sys/firmware/acpi/tables /r/var/lib/vz/template/iso /r/etc/pve/nodes/x/qemu-server /r/sys/bus/pci/devices /r/sys/bus/pci_express/drivers/pciehp /r/sys/bus/pci/drivers/vfio-pci
mk(){ d=/r/sys/devices/pci0000:00/$2/$1; mkdir -p $d; echo 0x1002 >$d/vendor; echo $3 >$d/device; echo $4 >$d/class; ln -s $d /r/sys/bus/pci/devices/$1; ln -s /r/sys/bus/pci/drivers/vfio-pci $d/driver; g=/r/sys/kernel/iommu_groups/$5; mkdir -p $g/devices; ln -s $d $g/devices/$1; ln -s $g $d/iommu_group; }
mk 0000:02:00.0 0000:00:02.0 0x6798 0x030000 51; mk 0000:02:00.1 0000:00:02.0 0xaaa0 0x040300 51; mk 0000:06:00.0 0000:00:03.0 0x6798 0x030000 52; mk 0000:06:00.1 0000:00:03.0 0xaaa0 0x040300 52
printf "name: trashcan-ai\nnet0: virtio=AA\n" >/cfg; echo running >/st
cat >/b/qm <<'Q'
#!/bin/bash
case $1 in config) cat /cfg;; status) echo "status: $(cat /st)";; shutdown) echo stopped>/st;; start) echo running>/st;; create) echo "CREATE $*";; agent) ;;
set) if [ "$3" = --delete ]; then sed -i "/^$4:/d" /cfg; else echo "${3#--}: $4">>/cfg; fi;;
guest) n=$(grep -c ^hostpci /cfg); echo "GPUS=$n="; echo 113-C3861XA-028; [ $n = 2 ] && echo ${B:-113-C3861XB-028};; esac
Q
printf '#!/bin/bash\n:\n' | tee /b/update-initramfs /b/systemctl /b/dmesg /b/sleep >/dev/null; chmod +x /b/*; export PATH=/b:$PATH
ok(){ n=$1; w=$2; shift 2; o=$("$@" 2>&1); c=$?; if [ $c = $w ]; then echo "pass $n | $(tail -1 <<<"$o")"; else echo "FAIL $n rc=$c"; echo "$o"|tail -6; fails=$((fails+1)); fi; }
P="bash host-prepare.sh"; G="bash host-gpu.sh"
bash host-prepare.sh inspect | grep -E '^GPU|DMAR|VFCT'
python3 - <<'Y'
import struct
h=bytearray(76);h[:4]=b"VFCT";struct.pack_into("<I",h,52,76);o=bytes(h)
for b,p in((2,b"XA"),(6,b"XB")):
  r=b"\x55\xaa"+b"113-C3861"+p+b"-028"+b"\0"*100;o+=struct.pack("<IIIHHHHII",b,0,0,0x1002,0x6798,0,0,0,len(r))+r
open("/vfct","wb").write(o)
Y
ok roms 0 python3 vfct-extract.py /vfct /r/usr/share/kvm; ok badroms 1 python3 vfct-extract.py /etc/hostname /tmp
ls /r/usr/share/kvm
ok vfio 0 $P vfio; grep ids /r/etc/modprobe.d/d700-vfio.conf
mk 0000:09:00.0 0000:00:05.0 0x6798 0x030000 60; ok vfio-extra-card 1 $P vfio; rm /r/sys/bus/pci/devices/0000:09:00.0
ok create-no-iso 1 $P create-vm; echo x >/r/var/lib/vz/template/iso/ubuntu-26.04.1-live-server-amd64.iso; ok create-bad-iso 1 $P create-vm
# shellcheck disable=SC2016  # expanded by the inner shell
ok create 0 bash -c 'sed -i "s/^ISO_SHA256=.*/ISO_SHA256=$(echo x|sha256sum|cut -d" " -f1)/" vm08.env; bash host-prepare.sh create-vm'
touch /r/etc/pve/nodes/x/qemu-server/113.conf; ok create-id-used 1 $P create-vm
ok fix 0 $G fix; grep 'for s' /r/usr/local/sbin/d700-no-hotplug; bash -n /r/usr/local/sbin/d700-no-hotplug && echo helper-syntax-ok
touch "/r/sys/bus/pci_express/drivers/pciehp/0000:00:02.0:pcie004"; ok attach-hotplug-on 1 $G attach-a; rm /r/sys/bus/pci_express/drivers/pciehp/*
ok b-before-a 1 $G attach-b; ok attach-a 0 $G attach-a; ok attach-a-twice 1 $G attach-a; ok attach-b 0 $G attach-b; cat /cfg
ok cycle 0 $G cycle; ok wrong-vbios 1 env B=113-C3861XA-028 $G check; ok status 0 $G status; ok detach 0 $G detach; cat /cfg
ok no-node 1 env -u NODE $G status; ok piped 0 bash -c 'cat vm08.env host-gpu.sh | bash -s -- status'
hostname other; ok wrong-host 1 $G status
[ "$fails" = 0 ] && echo "ALL PASSED" || { echo "$fails FAILED"; exit 1; }
