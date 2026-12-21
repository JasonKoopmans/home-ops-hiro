#!/bin/bash
# Time image generation on the CPU with few-step models. Runs inside the GPU VM as your normal user.
# Usage: setup|run
# setup: build stable-diffusion.cpp for this CPU and download two models (about 12 GB)
# run: SD-Turbo and SDXL-Turbo at 512x512, 1 and 4 steps, one prompt and seed; images and times go to ~/image-bench/results
# The GPUs are not used (Vulkan gave wrong images on these cards), so llama-server stays up. Image work runs at low priority.
set -euo pipefail
SD_TAG=master-1278-f5917dd   # stable-diffusion.cpp release picked on 2026-12-20
SRC=$HOME/stable-diffusion.cpp
BIN=$SRC/build/bin/sd-cli
MODELS=$HOME/sd-models
OUT=$HOME/image-bench/results
THREADS=${THREADS:-8}        # vm08 has 8 real cores
PROMPT=${PROMPT:-"a red fox sitting in fresh snow at sunrise, detailed photograph"}
# name|Hugging Face repo|file|bytes|sha256 (from the Hugging Face API, 2026-12-20)
FILES=(
  "sd-turbo|stabilityai/sd-turbo|sd_turbo.safetensors|5214561328|3f067a1b943cf162f2b8f8588f6cf5824bd5b4c7d1d88d87164b9ca123616549"
  "sdxl-turbo|stabilityai/sdxl-turbo|sd_xl_turbo_1.0_fp16.safetensors|6938081905|e869ac7d6942cb327d68d5ed83a40447aadf20e0c3358d98b2cc9e270db0da26"
)

die() { echo "STOP: $*" >&2; exit 1; }

load() {
  if [ -z "${VMID:-}" ]; then
    # shellcheck source=/dev/null
    . "$(dirname "$0")/${NODE:?set NODE to the name of a .env file beside this script}.env"
  fi
  [ "$(hostname)" = "$VMNAME" ] || die "this is $(hostname), not $VMNAME"
  [ "$(id -u)" != 0 ] || die "run as your normal user, not root"
}

fetch() {
  local name repo file size sha part
  IFS='|' read -r name repo file size sha <<<"$1"
  if [ -e "$MODELS/$file.ok" ]; then echo "$name: already downloaded"; return; fi
  part=$MODELS/$file.part
  echo "== downloading $name ($((size / 1000000000)) GB)"
  curl -fL --retry 5 -C - -o "$part" "https://huggingface.co/$repo/resolve/main/$file"
  [ "$(stat -c %s "$part")" = "$size" ] || die "$file has the wrong size: delete $part and run setup again"
  echo "$sha  $part" | sha256sum -c --quiet - || die "$file failed its checksum: delete $part and run setup again"
  mv "$part" "$MODELS/$file"
  touch "$MODELS/$file.ok"
}

setup() {
  local f
  sudo apt-get update
  sudo apt-get install -y git cmake build-essential curl
  [ -d "$SRC" ] || git clone https://github.com/leejet/stable-diffusion.cpp "$SRC"
  git -C "$SRC" fetch -q --tags origin
  git -C "$SRC" checkout -q "$SD_TAG"
  git -C "$SRC" submodule update -q --init --recursive
  # Same CPU options as the llama.cpp build: this Xeon has AVX but not AVX2.
  cmake -S "$SRC" -B "$SRC/build" -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_AVX=ON \
    -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_BMI2=OFF -DSD_WEBP=OFF -DSD_WEBM=OFF -DSD_OPENSSL=OFF
  nice -n 10 cmake --build "$SRC/build" --config Release -j"$(nproc)"
  [ -x "$BIN" ] || die "the build finished without $BIN"
  mkdir -p "$MODELS"
  local free
  free=$(df -P --output=avail -B1G "$MODELS" | tail -1 | tr -d ' ')
  [ "$free" -ge 20 ] || die "the models need 20 GB free and $MODELS has $free GB. The build is done: free space, then run setup again"
  for f in "${FILES[@]}"; do fetch "$f"; done
  echo "SETUP DONE"
}

run() {
  local f name file steps start secs
  [ -x "$BIN" ] || die "sd-cli is missing: run setup first"
  mkdir -p "$OUT"
  echo "prompt: $PROMPT"
  for f in "${FILES[@]}"; do
    IFS='|' read -r name _ file _ _ <<<"$f"
    [ -e "$MODELS/$file.ok" ] || die "$name is not downloaded: run setup first"
    for steps in 1 4; do
      echo -n "$name, $steps step(s): "
      start=$(date +%s)
      # Turbo models are trained without guidance, hence a CFG scale of 1.
      if nice -n 10 "$BIN" -m "$MODELS/$file" -p "$PROMPT" -W 512 -H 512 --steps "$steps" --cfg-scale 1.0 \
          --sampling-method euler_a -s 42 -t "$THREADS" -o "$OUT/$name-$steps.png" > "$OUT/$name-$steps.log" 2>&1; then
        secs=$(($(date +%s) - start))
        echo "$secs s"
        echo "$(date -Is),$name,$steps,$secs,$THREADS,$SD_TAG" >> "$OUT/times.csv"
      else
        echo "FAILED"; tail -5 "$OUT/$name-$steps.log"
      fi
    done
  done
  echo "IMAGE BENCH DONE. Images and times are in $OUT"
}

case "${1:-}" in
  setup|run) load; "$1" ;;
  *) die "usage: setup|run" ;;
esac
