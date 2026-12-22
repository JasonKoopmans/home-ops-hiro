#!/usr/bin/env python3
"""Measure how models cope with long context. Runs inside the GPU VM as your normal user.

Usage: NODE=vm08 python3 guest-context-bench.py [--max-tokens N] [--threads N] MODEL...
MODEL: 4b | 8b | 30b
--max-tokens 4096 gives a first look in about a minute per model, once it is downloaded.

For each model this starts a private llama-server on 127.0.0.1:8081 and sends one prompt that
keeps growing, like an agent's conversation. It prints a table and appends to a CSV file.
llama-server.service must be stopped first: the VRAM cannot hold both.
"""
import argparse
import csv
import glob
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

BIN = os.environ.get("LLAMA_SERVER", "/opt/ai/llama.cpp/current/llama-server")
OUT = os.path.expanduser("~/context-bench.csv")
LOG = os.path.expanduser("~/context-bench-server.log")
URL = "http://127.0.0.1:8081"
STEPS = [4096, 16384, 32768, 61440]  # prompt sizes, in tokens
MAX_STEP_S = 1500                    # skip a step expected to take longer than this
GEN = 64                             # tokens generated at each size

# VRAM at these settings is calculated at 8 to 9 GB for 4b and 8b, and 5 to 6 GB for 30b, out
# of 12. Recalculate before raising a context size: overcommitted VRAM can crash the host.
MODELS = {
    "4b": {"hf": "unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M", "ctx": 65536, "disk_gb": 3, "args": []},
    # 40960 is the longest context this model was built for, so it cannot reach Hermes' 64K.
    "8b": {"hf": "unsloth/Qwen3-8B-GGUF:Q4_K_M", "ctx": 40960, "disk_gb": 6, "args": []},
    # Every expert layer stays in RAM; the cache and the other layers are on the GPUs.
    "30b": {"hf": "unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF:Q4_K_M", "ctx": 65536, "disk_gb": 20,
            "args": ["--cpu-moe"]},
}


def tool(name, description, **properties):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "required": list(properties),
                       "properties": {k: {"type": "string", "description": v} for k, v in properties.items()}}}}


TOOLS = [
    tool("read_file", "Read a file from disk", path="File path"),
    tool("run_shell", "Run a shell command", command="The command"),
    tool("web_search", "Search the web", query="What to search for"),
    tool("create_reminder", "Create a reminder", text="What to remember", when="When, in plain words"),
]
# Request, acceptable tools (None: answer directly), text that must appear in the arguments
CASES = [
    ("Show me what is in /etc/hosts.", ("read_file", "run_shell"), "/etc/hosts"),
    ("Remind me to call Sam tomorrow at 9am.", ("create_reminder",), "sam"),
    ("Search the web for the latest Talos Linux release.", ("web_search",), "talos"),
    ("Run `df -h` and tell me how full the disk is.", ("run_shell",), "df"),
    ("What is 2 plus 2? Answer directly, without any tool.", None, "4"),
]


def die(message):
    sys.exit(f"STOP: {message}")


def call(path, body=None, timeout=3600):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(URL + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def node_settings():
    node = os.environ.get("NODE") or die("set NODE to the name of a .env file beside this script")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), node + ".env")
    if not os.path.exists(path):
        die(f"{path} does not exist")
    out = subprocess.run(["bash", "-c", '. "$1"; echo "$VMNAME $VRAM_MIB"', "-", path],
                         check=True, capture_output=True, text=True).stdout.split()
    return out[0], int(out[1])


def vram_mib():
    pattern = os.environ.get("VRAM_GLOB", "/sys/class/drm/card*/device/mem_info_vram_used")
    return [int(open(f).read()) // 1048576 for f in sorted(glob.glob(pattern))]


def start_server(model, threads, log):
    command = [BIN, "-hf", model["hf"], "--host", "127.0.0.1", "--port", "8081", "--jinja",
               "--device", "Vulkan0,Vulkan1", "-ngl", "99", "--fit", "off", "-np", "1",
               "-c", str(model["ctx"]), "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
               "-t", str(threads), "--no-ui", *model["args"]]
    # The build embeds the folder it was built in, so the libraries are found beside the binary.
    env = {**os.environ, "LD_LIBRARY_PATH": os.path.dirname(os.path.realpath(BIN))}
    server = subprocess.Popen(command, stdout=log, stderr=log, env=env)
    try:
        started = time.time()
        while time.time() - started < 5400:
            if server.poll() is not None:
                die(f"llama-server stopped while loading: see {LOG}")
            try:
                call("/health", timeout=3)
                return server
            except (urllib.error.URLError, OSError):
                time.sleep(2)
        die(f"the model did not load in 90 minutes: see {LOG}")
    except BaseException:
        stop_server(server)
        raise


def stop_server(server):
    server.terminate()
    try:
        server.wait(60)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def prompt_tokens(count):
    lines, size = [], 0
    while size < count * 8:  # characters, well over any tokenizer's need
        i = len(lines)
        lines.append(f"Entry {i}: at minute {i * 7 % 1440} sensor {i % 37} reported {i * 7919 % 10007} units.\n")
        size += len(lines[-1])
    tokens = call("/tokenize", {"content": "".join(lines)})["tokens"]
    if len(tokens) < count:
        die(f"the test text gave only {len(tokens)} tokens, expected {count}")
    return tokens[:count]


def tool_score():
    good = 0
    for question, expected, needle in CASES:
        answer = call("/v1/chat/completions", {
            "messages": [{"role": "user", "content": question}], "tools": TOOLS, "temperature": 0,
            "max_tokens": 200, "chat_template_kwargs": {"enable_thinking": False}})["choices"][0]["message"]
        calls = answer.get("tool_calls") or []
        if expected is None:
            passed = not calls and needle in (answer.get("content") or "")
        else:
            try:
                arguments = json.loads(calls[0]["function"]["arguments"]) if len(calls) == 1 else None
                passed = (isinstance(arguments, dict) and calls[0]["function"]["name"] in expected
                          and needle in json.dumps(arguments).lower())
            except ValueError:
                passed = False
        good += passed
        if not passed:
            print(f"  tool check failed: {question}")
    return f"{good}/{len(CASES)}"


def check_disk(names):
    need = 0
    for name in names:
        repo = MODELS[name]["hf"].split(":")[0].split("/")[1]
        if not glob.glob(os.path.expanduser(f"~/.cache/**/*{repo}*/**/*.gguf"), recursive=True):
            need += MODELS[name]["disk_gb"]
    if need and shutil.disk_usage(os.path.expanduser("~")).free < (need + 5) * 1e9:
        die(f"the downloads need {need} GB: free {need + 5} GB first")


def measure(name, model, vram_limit, threads, max_tokens):
    print(f"\n== {name}: loading {model['hf']} (the first run downloads {model['disk_gb']} GB)", flush=True)
    with open(LOG, "w") as log:
        server = start_server(model, threads, log)
        try:
            vram = vram_mib()
            print(f"  VRAM used: {vram} MiB of {vram_limit} per card", flush=True)
            if any(used > vram_limit * 0.95 for used in vram):
                die("a card is over 95% full, too close to the limit that crashed the host")
            tools = tool_score()
            print(f"  tool calls correct: {tools}", flush=True)
            steps = [s for s in STEPS if s + GEN <= model["ctx"] and s <= max_tokens]
            tokens = prompt_tokens(steps[-1])
            rows, done, total_s, speed = [], 0, 0.0, None
            for size in steps:
                if speed and (size - done) / speed > MAX_STEP_S:
                    print(f"  skipping {size} tokens: it would take over {MAX_STEP_S // 60} minutes")
                    break
                timings = call("/completion", {"prompt": tokens[:size], "n_predict": GEN, "cache_prompt": True,
                                               "ignore_eos": True, "temperature": 0})["timings"]
                if timings["prompt_n"] > size - done + 2048:
                    print("  note: the server re-read earlier text, so the cache did not help here")
                    total_s = 0.0
                speed = timings["prompt_per_second"]
                total_s += timings["prompt_ms"] / 1000
                done = size
                rows.append({"model": name, "prompt_tokens": size, "read_tok_s": round(speed, 1),
                             "write_tok_s": round(timings["predicted_per_second"], 1),
                             "full_read_s": round(total_s), "vram_mib": "+".join(map(str, vram)),
                             "tools": tools, "threads": threads})
                save(rows[-1])
                print(f"  {size:>6} tokens: reads {speed:.1f}/s, writes {rows[-1]['write_tok_s']}/s, "
                      f"whole prompt {total_s:.0f} s", flush=True)
            return rows
        finally:
            stop_server(server)


def save(row):
    new = not os.path.exists(OUT)
    with open(OUT, "a", newline="") as f:
        writer = csv.DictWriter(f, ["time", *row])
        if new:
            writer.writeheader()
        writer.writerow({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **row})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("models", nargs="+", choices=MODELS, metavar="MODEL")
    parser.add_argument("--threads", type=int, default=8)  # vm08 has 8 real cores
    parser.add_argument("--max-tokens", type=int, default=STEPS[-1])
    args = parser.parse_args()
    if args.max_tokens < STEPS[0]:
        die(f"--max-tokens must be at least {STEPS[0]}")
    vmname, vram_limit = node_settings()
    if socket.gethostname() != vmname:
        die(f"this is {socket.gethostname()}, not {vmname}")
    if os.geteuid() == 0:
        die("run as your normal user, not root")
    if not os.access(BIN, os.X_OK):
        die("llama-server is missing: apply the ai_server role first (docs/runbooks/ai-server.md in home-ops-private)")
    for process in ("llama-server", "llama-bench"):
        if subprocess.run(["pgrep", "-x", process], stdout=subprocess.DEVNULL).returncode == 0:
            die(f"{process} is already running. For the service: sudo systemctl stop llama-server")
    if len(vram_mib()) < 2:
        die("expected the VRAM counters of 2 cards")
    check_disk(args.models)
    # A closed SSH session or a kill must still stop the server this started.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit("STOP: interrupted"))
    rows = []
    for name in args.models:
        rows += measure(name, MODELS[name], vram_limit, args.threads, args.max_tokens)
    print("\nmodel  prompt  read/s  write/s  whole prompt  tools  VRAM MiB")
    for r in rows:
        print(f"{r['model']:<5} {r['prompt_tokens']:>7} {r['read_tok_s']:>7} {r['write_tok_s']:>8} "
              f"{r['full_read_s']:>11} s  {r['tools']:>5}  {r['vram_mib']}")
    print(f"\nSaved to {OUT}\nCONTEXT BENCH DONE. Start the service again: sudo systemctl start llama-server")


if __name__ == "__main__":
    main()
