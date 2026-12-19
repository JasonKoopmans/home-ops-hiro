#!/bin/bash
# Build and benchmark llama.cpp. Runs inside the GPU VM as your normal user. Usage: setup|bench
# setup: Vulkan packages, render group, llama.cpp Vulkan build for a CPU without AVX2
# bench: Vulkan device check, then llama-bench with GPU clocks sampled each second
set -euo pipefail
SRC=$HOME/llama.cpp
BIN=$SRC/build-vulkan/bin
DRI=${DRI:-/sys/kernel/debug/dri}

die() { echo "STOP: $*" >&2; exit 1; }

load() {
  if [ -z "${VMID:-}" ]; then
    # shellcheck source=/dev/null
    . "$(dirname "$0")/${NODE:?set NODE to the name of a .env file beside this script}.env"
  fi
  [ "$(hostname)" = "$VMNAME" ] || die "this is $(hostname), not $VMNAME"
  [ "$(id -u)" != 0 ] || die "run as your normal user, not root"
}

setup() {
  sudo apt-get update
  sudo apt-get install -y git mesa-vulkan-drivers vulkan-tools cmake build-essential \
    libvulkan-dev glslc spirv-headers libssl-dev
  sudo usermod -aG render,video "$USER"
  [ -d "$SRC" ] || git clone https://github.com/ggml-org/llama.cpp "$SRC"
  git -C "$SRC" fetch -q origin
  git -C "$SRC" checkout -q "$LLAMA_COMMIT"
  cmake -S "$SRC" -B "$SRC/build-vulkan" -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON \
    -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_BMI2=OFF
  cmake --build "$SRC/build-vulkan" --config Release -j"$(nproc)"
  echo "llama.cpp commit: $(git -C "$SRC" rev-parse --short HEAD)"
  echo "SETUP DONE. Run bench in a new SSH session, so the render group applies."
}

# Runs as root: debugfs is root-only. Ends when the stop file appears, or after 30 minutes.
sampler() {
  local f n=0
  while [ ! -e "$1" ] && [ "$n" -lt 1800 ]; do
    for f in "$DRI"/0000:*/amdgpu_pm_info; do
      if [ -e "$f" ]; then
        grep -iE 'sclk|mclk' "$f" | sed "s|^|$(basename "${f%/*}") |" || true
      fi
    done
    sleep 1; n=$((n + 1))
  done
}

bench() {
  grep -qw render <<<"$(id -nG)" || die "not in the render group yet: open a new SSH session"
  [ -x "$BIN/llama-bench" ] || die "llama-bench is missing: run setup first"
  if systemctl is-active -q llama-server; then die "llama-server is using the GPUs: sudo systemctl stop llama-server first"; fi
  local n t
  echo "== Vulkan devices"
  vulkaninfo --summary 2>/dev/null | grep -E 'deviceName|driverName|driverInfo'
  n=$(vulkaninfo --summary 2>/dev/null | grep -c "deviceName.*$GPU_VULKAN" || true)
  [ "$n" = 2 ] || die "expected 2 $GPU_VULKAN devices in Vulkan, found $n"
  "$BIN/llama-bench" --list-devices || true
  sudo -v
  t=$(mktemp -d)
  # shellcheck disable=SC2024  # the output file belongs to this user on purpose
  sudo DRI="$DRI" bash -c "$(declare -f sampler); sampler '$t/stop'" > "$t/clocks" 2>&1 &
  echo "== benchmark (the first run downloads about 5 GB)"
  "$BIN/llama-bench" -hf "$MODEL" -ngl 99 -p 512 -n 128 -r 3 || echo "BENCHMARK FAILED"
  touch "$t/stop"; wait
  echo "== clocks seen per card (count, card, reading)"
  sort "$t/clocks" | uniq -c | sort -k2,2 -k1,1nr | head -40
  echo "== GPU errors in the kernel log"
  sudo dmesg | grep -iE 'amdgpu.*(error|timeout|hang|fault|reset)' | tail -15 || true
  echo "BENCH DONE"
}

case "${1:-}" in
  setup|bench) load; "$1" ;;
  *) die "usage: setup|bench" ;;
esac
