#!/bin/bash
# Run guest-context-bench.py on the GPU VM from your own computer, then copy the results back.
# Usage: mac-context-bench.sh USER@VM quick|full|results|stop
# quick: the 4b model at 4096 tokens, a first look
# full: 4b, 8b and 30b at up to 61440 tokens; can take over an hour
# results: only copy the results back
# stop: end a run early; llama-server starts again
# NODE picks the .env file beside this script (default vm08).
#
# The LLM endpoint is down during a run. The work happens in tmux on the VM, so it continues
# if this connection drops: run the same command again to rejoin it. llama-server is started
# again at the end, also after a failure or Ctrl-C.
set -euo pipefail
NODE=${NODE:-vm08}
DIR=context-bench

die() { echo "STOP: $*" >&2; exit 1; }

# Runs on the VM as root, so one password at the start is enough for a long run.
guest() {
  local user=$1 node=$2
  was_active=0  # not local: the exit trap reads it after this function has ended
  shift 2
  cd "$(dirname "$0")"
  if systemctl is-active -q llama-server; then was_active=1; fi
  # shellcheck disable=SC2329  # called by the trap
  finish() {
    if [ "$was_active" = 1 ]; then
      echo "Starting llama-server again..."
      systemctl start llama-server || echo "COULD NOT START llama-server: start it by hand"
    fi
  }
  trap finish EXIT
  # Bash runs a trap only once the command it waits for ends, so the benchmark runs in the
  # background and a signal is passed on to it, as TERM because background jobs ignore INT.
  # The benchmark then stops its own llama-server.
  trap 'pkill -TERM -f "guest-context-bench[.]py" || true' INT TERM HUP
  systemctl stop llama-server
  runuser -u "$user" -- env HOME="$(getent passwd "$user" | cut -d: -f6)" NODE="$node" \
    python3 -u guest-context-bench.py "$@" 2>&1 | tee last-run.log &
  while ! wait $!; do kill -0 $! 2>/dev/null || break; done
}

if [ "${1:-}" = --guest ]; then shift; guest "$@"; exit; fi

target=${1:-}; mode=${2:-}
[[ $target == *@* ]] || die "usage: mac-context-bench.sh USER@VM quick|full|results|stop"
case $mode in
  quick) args="--max-tokens 4096 4b" ;;
  full) args="4b 8b 30b" ;;
  results) args="" ;;
  stop) ssh -t "$target" "sudo pkill -TERM -f 'guest-context-bench[.]py' && echo 'Stopped. llama-server starts again in about a minute.' || echo 'No run was going.'"; exit ;;
  *) die "usage: mac-context-bench.sh USER@VM quick|full|results|stop" ;;
esac
[[ $NODE =~ ^[A-Za-z0-9_-]+$ ]] || die "NODE may hold only letters, digits, - and _"
here=$(cd "$(dirname "$0")" && pwd)
[ -f "$here/$NODE.env" ] || die "$here/$NODE.env does not exist"

if [ "$mode" != results ]; then
  # Do not replace the files under a run that is still going.
  if ssh "$target" "tmux has-session -t context-bench 2>/dev/null"; then
    echo "A run is already going: joining it."
  else
    ssh "$target" "command -v tmux >/dev/null && mkdir -p $DIR" || die "cannot connect, or tmux is missing on the VM"
    scp -q "$here/guest-context-bench.py" "$here/mac-context-bench.sh" "$here/$NODE.env" "$target:$DIR/"
  fi
  echo "The VM asks for your sudo password. To leave the run going, press Ctrl-B then D."
  ssh -t "$target" "tmux new-session -A -s context-bench \"sudo bash \$HOME/$DIR/mac-context-bench.sh --guest \$USER $NODE $args\"" || true
  if ssh "$target" "tmux has-session -t context-bench 2>/dev/null"; then
    echo "Still running on the VM. Run the same command again to rejoin it."
    exit
  fi
fi

out=$HOME/Downloads/context-bench.csv
echo "== end of the last run"
ssh "$target" "tail -n 22 $DIR/last-run.log; echo \"llama-server: \$(systemctl is-active llama-server)\"" || true
scp -q "$target:context-bench.csv" "$out" || die "no results file on the VM yet"
echo "Results copied to $out"
