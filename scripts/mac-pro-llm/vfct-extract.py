#!/usr/bin/env python3
"""Extract each GPU's VBIOS image from the ACPI VFCT table.

Usage: vfct-extract.py [VFCT path] [output dir]
Layout follows Linux amdgpu_acpi_vfct_bios: 76-byte table header,
VBIOSImageOffset at byte 52, then 28-byte image header + ROM, repeated.
Each image is tagged with its card's PCI bus; that tag decides which ROM goes where."""
import re
import struct
import sys

src = sys.argv[1] if len(sys.argv) > 1 else "/sys/firmware/acpi/tables/VFCT"
outdir = sys.argv[2] if len(sys.argv) > 2 else "/usr/share/kvm"
data = open(src, "rb").read()
if data[:4] != b"VFCT":
    sys.exit(f"{src}: not a VFCT table")
(offset,) = struct.unpack_from("<I", data, 52)
count = 0
while offset + 28 <= len(data):
    bus, dev, fn, ven, did, _ssvid, ssid, _rev, length = struct.unpack_from("<IIIHHHHII", data, offset)
    if length == 0:
        break
    start = offset + 28
    rom = data[start:start + length]
    if len(rom) < length:
        sys.exit("truncated image, stopping")
    if rom[:2] != b"\x55\xaa":
        sys.exit(f"PCI {bus:02x}:{dev:02x}.{fn}: bad ROM signature")
    m = re.search(rb"113-[A-Z0-9]+-\d{3}", rom)
    name = f"d700-{bus:02x}{dev:02x}.{fn}-{ssid:04x}.rom"
    with open(f"{outdir}/{name}", "wb") as f:
        f.write(rom)
    print(f"PCI {bus:02x}:{dev:02x}.{fn}  {ven:04x}:{did:04x}  {length} bytes  part {m.group().decode() if m else '?'}  {name}")
    count += 1
    offset = start + length
print(f"{count} image(s) extracted to {outdir}")
if count < 2:
    sys.exit("expected one image per card")
