#!/bin/bash
# Run guest-image-bench.sh on the GPU VM from your own computer, then copy the images back.
# Usage: mac-image-bench.sh USER@VM setup|run|results
# setup: build and download, about 12 GB (asks for the VM's sudo password)
# run: generate the test images; the LLM endpoint stays up
# results: show the end of the last setup and run, and copy the images and times to ~/Downloads/image-bench
# NODE picks the .env file beside this script (default vm08). The work runs in tmux on the VM, so it
# continues if this connection drops: run the same command again to rejoin it.
set -euo pipefail
NODE=${NODE:-vm08}
DIR=image-bench

die() { echo "STOP: $*" >&2; exit 1; }

target=${1:-}; mode=${2:-}
[[ $target == *@* ]] || die "usage: mac-image-bench.sh USER@VM setup|run|results"
case $mode in setup|run|results) ;; *) die "usage: mac-image-bench.sh USER@VM setup|run|results" ;; esac
[[ $NODE =~ ^[A-Za-z0-9_-]+$ ]] || die "NODE may hold only letters, digits, - and _"
here=$(cd "$(dirname "$0")" && pwd)
[ -f "$here/$NODE.env" ] || die "$here/$NODE.env does not exist"

if [ "$mode" != results ]; then
  if ssh "$target" "tmux has-session -t image-bench 2>/dev/null"; then
    echo "A run is already going: joining it."
  else
    ssh "$target" "command -v tmux >/dev/null && mkdir -p $DIR" || die "cannot connect, or tmux is missing on the VM"
    scp -q "$here/guest-image-bench.sh" "$here/$NODE.env" "$target:$DIR/"
  fi
  echo "To leave it running, press Ctrl-B then D."
  # The output is also kept in ~/image-bench/<mode>.log on the VM: `results` shows its end.
  ssh -t "$target" "tmux new-session -A -s image-bench \"set -o pipefail; NODE=$NODE bash \$HOME/$DIR/guest-image-bench.sh $mode 2>&1 | tee \$HOME/$DIR/$mode.log; read -rp 'Press Enter to close. '\"" || true
  if ssh "$target" "tmux has-session -t image-bench 2>/dev/null"; then
    echo "Still running on the VM. Run the same command again to rejoin it."
    exit
  fi
  [ "$mode" = run ] || exit 0
fi

for m in setup run; do
  ssh "$target" "[ -f $DIR/$m.log ] && { echo '== end of the last $m'; tail -n 8 $DIR/$m.log; }" || true
done
out=$HOME/Downloads/image-bench
mkdir -p "$out"
scp -q "$target:$DIR/results/*" "$out/" || die "no results on the VM yet"
echo "== times (UTC time, model, steps, decoder, seconds, threads, build; older lines have no decoder: full)"
cat "$out/times.csv"
echo "Images copied to $out"
