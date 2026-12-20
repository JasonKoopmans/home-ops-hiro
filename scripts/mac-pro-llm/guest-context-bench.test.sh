#!/bin/bash
# Test guest-context-bench.py against a fake llama-server. Touches no real machine and no GPU.
# Usage: bash scripts/mac-pro-llm/guest-context-bench.test.sh   (needs Docker)
# Each case runs in its own container, all at once.
set -u
if [ -z "${CASE:-}" ]; then
  here=$(cd "$(dirname "$0")" && pwd)
  out=$(for c in full quick dead hangup fullcard busy root host node disk; do
    docker run --rm --hostname "$([ $c = host ] && echo other || echo trashcan-ai)" -e CASE=$c \
      -v "$here:/s:ro" python:3.13-slim bash /s/guest-context-bench.test.sh 2>&1 &
  done; wait)
  echo "$out"
  [ "$(grep -c '^pass ' <<<"$out")" = 10 ] && echo "ALL PASSED" || { echo "FAILED"; exit 1; }
  exit
fi

cat > /opt/llama-server <<'FAKE'
#!/usr/local/bin/python3
import json,os,sys,time
from http.server import *
a=sys.argv; open("/tmp/args","a").write(" ".join(a[1:])+"\n")
if os.environ.get("DIE"): sys.exit(1)
ctx=int(a[a.index("-c")+1]); last=[0]; slow="30B" in " ".join(a)
class H(BaseHTTPRequestHandler):
    def log_message(s,*x): pass
    def out(s,d): b=json.dumps(d).encode(); s.send_response(200); s.send_header("Content-Length",str(len(b))); s.end_headers(); s.wfile.write(b)
    def do_GET(s): s.out({"status":"ok"})
    def do_POST(s):
        d=json.loads(s.rfile.read(int(s.headers["Content-Length"])))
        if s.path=="/tokenize": return s.out({"tokens":list(range(len(d["content"])//3))})
        if s.path=="/completion":
            n=len(d["prompt"]); assert n+d["n_predict"]<=ctx
            new=n-last[0]; last[0]=n; v=15. if slow else 100.
            if os.environ.get("HANG"): time.sleep(60)
            return s.out({"timings":{"prompt_n":new,"prompt_ms":new/v*1000,"prompt_per_second":v,"predicted_per_second":9.9}})
        q=d["messages"][0]["content"]
        m={"Show":("read_file",{"path":"/etc/hosts"}),"Remi":("create_reminder",{"text":"call Sam","when":"x"}),"Sear":("web_search",{"query":"Talos"}),"Run ":("read_file",{"path":"df"})}.get(q[:4])
        s.out({"choices":[{"message":{"tool_calls":[{"function":{"name":m[0],"arguments":json.dumps(m[1])}}]} if m else {"content":"4"}}]})
ThreadingHTTPServer(("127.0.0.1",8081),H).serve_forever()
FAKE
# The slim image has no pgrep; this covers the one form the script uses.
cat > /usr/local/bin/pgrep <<'PGREP'
#!/bin/sh
grep -qx "$2" /proc/[0-9]*/comm
PGREP
chmod 755 /opt/llama-server /usr/local/bin/pgrep
useradd -m u; mkdir -p /v/a /v/b; echo 4500000000 > /v/a/m; echo 4400000000 > /v/b/m
cached=/home/u/.cache/huggingface/hub/models--unsloth--Qwen3-30B-A3B-Instruct-2507-GGUF/snapshots/x
mkdir -p "$cached"; touch "$cached/x.gguf"
export NODE=vm08 LLAMA_SERVER=/opt/llama-server VRAM_GLOB='/v/*/m'
bench() { su u -c "cd; $1 python3 /s/guest-context-bench.py $2" 2>&1; }
# expect TEXT COUNT: the output must hold TEXT that many times, and no server may be left running
expect() {
  local n; n=$(grep -cF -- "$1" <<<"$o")
  if [ "$n" = "$2" ] && ! grep -sqa /opt/llama-server /proc/[0-9]*/cmdline; then echo "pass $CASE"
  else echo "FAIL $CASE: '$1' seen $n times, expected $2"; echo "$o" | tail -15; fi
}
case $CASE in
  full) o=$(bench "" "4b 8b 30b"; tail -n +2 /home/u/context-bench.csv; cat /tmp/args)
    if grep -q 'skipping 61440' <<<"$o" && grep -q -- '--cpu-moe' <<<"$o" && grep -q 'CONTEXT BENCH DONE' <<<"$o"; then
      expect ",4/5,8" 10; else echo "FAIL full"; echo "$o"; fi ;;
  quick) o=$(bench "" "--max-tokens 4096 4b"); expect "tokens: reads" 1 ;;
  dead) o=$(bench "DIE=1" 4b); expect "stopped while loading" 1 ;;
  hangup) su u -c "cd; HANG=1 exec python3 /s/guest-context-bench.py 4b" > /tmp/o 2>&1 & sleep 5
    for p in /proc/[0-9]*; do
      if tr '\0' ' ' < "$p/cmdline" 2>/dev/null | grep -q '^python3 /s/guest'; then kill -HUP "${p#/proc/}"; fi
    done; wait; o=$(cat /tmp/o); expect "STOP: interrupted" 1 ;;
  fullcard) echo 6300000000 > /v/b/m; o=$(bench "" 4b); expect "over 95% full" 1 ;;
  busy) cp /bin/sleep /tmp/llama-bench; /tmp/llama-bench 20 & o=$(bench "" 4b); expect "llama-bench is already running" 1 ;;
  root) o=$(python3 /s/guest-context-bench.py 4b 2>&1); expect "not root" 1 ;;
  host) o=$(bench "" 4b); expect "this is other, not trashcan-ai" 1 ;;
  node) o=$(bench "NODE=" 4b); expect "set NODE" 1 ;;
  disk) o=$(cd / && python3 - 2>&1 <<'PY'
import collections, importlib.util as u
s = u.spec_from_file_location("b", "/s/guest-context-bench.py"); b = u.module_from_spec(s)
import sys; sys.dont_write_bytecode = True; s.loader.exec_module(b)
import os; os.environ["HOME"] = "/home/u"
b.shutil.disk_usage = lambda _: collections.namedtuple("D", "free")(6e9)
b.check_disk(["30b"]); print("cached ok"); b.check_disk(["4b", "30b"])
PY
); grep -q 'cached ok' <<<"$o" && expect "the downloads need 3 GB" 1 ;;
esac
