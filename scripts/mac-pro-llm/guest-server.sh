#!/bin/bash
# Run llama-server as a service. Runs inside the GPU VM as your normal user. Usage: install|check|remove
# install: llama-server as a systemd service on port 8080, with a generated API key
set -euo pipefail
BIN=$HOME/llama.cpp/build-vulkan/bin/llama-server
UNIT=${UNIT:-/etc/systemd/system/llama-server.service}
KEYDIR=${KEYDIR:-/etc/llama-server}
URL=http://127.0.0.1:8080

die() { echo "STOP: $*" >&2; exit 1; }

load() {
  if [ -z "${VMID:-}" ]; then
    # shellcheck source=/dev/null
    . "$(dirname "$0")/${NODE:?set NODE to the name of a .env file beside this script}.env"
  fi
  [ "$(hostname)" = "$VMNAME" ] || die "this is $(hostname), not $VMNAME"
  [ "$(id -u)" != 0 ] || die "run as your normal user, not root"
}

install_service() {
  [ -x "$BIN" ] || die "llama-server is missing: run guest-build.sh setup first"
  if pgrep -x llama-bench >/dev/null; then die "llama-bench is running: wait for it to finish"; fi
  sudo mkdir -p "$KEYDIR"
  if ! sudo test -s "$KEYDIR/api-key"; then
    # shellcheck disable=SC2016  # expanded by the root shell
    sudo sh -c 'umask 027; openssl rand -hex 32 > "$1/api-key"' sh "$KEYDIR"
    echo "Generated a new API key in $KEYDIR/api-key"
  fi
  # Readable by this user (the service runs as them) and root, nobody else.
  sudo chown -R "root:$USER" "$KEYDIR"
  sudo chmod 750 "$KEYDIR"
  sudo chmod 640 "$KEYDIR/api-key"
  # Both devices are named on purpose. If a card is missing, the server must fail
  # to start: one card cannot hold the model, and overcommitted VRAM can crash the host.
  sudo tee "$UNIT" >/dev/null <<UNITFILE
[Unit]
Description=llama.cpp server ($ALIAS) on both GPUs
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
User=$USER
SupplementaryGroups=render video
LoadCredential=api-key:$KEYDIR/api-key
ExecStart=$BIN -hf $MODEL --offline --alias $ALIAS --host 0.0.0.0 --port 8080 --api-key-file %d/api-key --device Vulkan0,Vulkan1 -ngl 99 -c $CTX -np $SLOTS --no-ui
Restart=on-failure
RestartSec=15
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full

[Install]
WantedBy=multi-user.target
UNITFILE
  sudo systemctl daemon-reload
  sudo systemctl enable llama-server
  sudo systemctl restart llama-server
  check
}

check() {
  local code out f
  echo "Waiting for the model to load (up to 3 minutes)..."
  for _ in $(seq 1 90); do
    if curl -sf -m 3 "$URL/health" >/dev/null; then break; fi
    if systemctl is-failed -q llama-server; then break; fi
    sleep 2
  done
  if ! curl -sf -m 3 "$URL/health" >/dev/null; then
    sudo journalctl -u llama-server -n 40 --no-pager
    die "llama-server is not healthy"
  fi
  code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d '{"messages":[]}' "$URL/v1/chat/completions" || true)
  [ "$code" = 401 ] || die "a request without a key returned $code, expected 401"
  echo "Request without a key: refused (401)"
  # The key goes to curl on stdin, so it never shows in the process list.
  out=$(sudo cat "$KEYDIR/api-key" | sed 's/.*/header = "Authorization: Bearer &"/' |
    curl -sf -m 120 -K - -H 'Content-Type: application/json' \
      -d "{\"model\":\"$ALIAS\",\"max_tokens\":100,\"messages\":[{\"role\":\"user\",\"content\":\"Name three planets. /no_think\"}]}" \
      "$URL/v1/chat/completions") || die "the request with the key failed"
  python3 -c '
import json, sys
d = json.loads(sys.argv[1])
print("Answer:", (d["choices"][0]["message"].get("content") or "").strip()[:200])
print("Generation: %.1f tokens/s" % d["timings"]["predicted_per_second"])' "$out"
  for f in /sys/class/drm/card*/device/mem_info_vram_used; do
    if [ -e "$f" ]; then echo "VRAM used: $(($(cat "$f") / 1048576)) MiB of $VRAM_MIB"; fi
  done
  echo "Starts at boot: $(systemctl is-enabled llama-server)"
  echo "SERVER OK"
}

remove() {
  sudo systemctl disable --now llama-server
  sudo rm -f "$UNIT"
  sudo systemctl daemon-reload
  echo "SERVICE REMOVED (the key stays in $KEYDIR)"
}

case "${1:-}" in
  install) load; install_service ;;
  check|remove) load; "$1" ;;
  *) die "usage: install|check|remove" ;;
esac
