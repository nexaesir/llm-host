# Kaggle LLM host: Ollama + cloudflared quick tunnel.
# Publishes the tunnel URL to https://www.nexaesir.com/llm.json and stays alive.
import json
import os
import pathlib
import re
import subprocess
import time
import urllib.request

PROXY_SRC = r'''#!/usr/bin/env python3
"""Memory harness proxy for the Kaggle LLM host. Runs inside the notebook on
127.0.0.1:11435, in front of Ollama on 127.0.0.1:11434.

On every /v1/chat/completions (or /api/chat) call for a user:
  1. load a compressed, budgeted set of that user's memories from the VM store
  2. inject them as a system message so the model answers with them in mind
  3. forward to Ollama
  4. ask the model for new durable facts from the turn and save them to the store
  5. when a user's list grows past COMPRESS_AT, merge the oldest facts into fewer summaries
Memories live on the VM, so they survive notebook restarts and model swaps.
"""
import json
import os
import re
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
STORE = os.environ.get("MEM_STORE", "https://www.nexaesir.com/api/mem")
TOKEN = os.environ.get("LLM_PUBLISH_TOKEN", "")
PORT = int(os.environ.get("PROXY_PORT", "11435"))
BUDGET = int(os.environ.get("MEM_BUDGET", "1800"))
COMPRESS_AT = int(os.environ.get("MEM_COMPRESS_AT", "40"))
COMPRESS_KEEP = 12
EXTRACT = os.environ.get("MEM_EXTRACT", "1") == "1"

EXTRACT_SYSTEM = (
    "You extract durable facts about the user from one chat turn. "
    "Return ONLY a JSON array of short strings. Each string is a fact about the user "
    "worth remembering in future chats (name, preferences, projects, people, dates, decisions). "
    "Skip small talk, temporary moods and anything about the assistant. "
    "Never store passwords, keys, card numbers or other secrets. "
    "If there is nothing durable, return []."
)

COMPRESS_SYSTEM = (
    "You compress a user's memory list. Merge the facts into fewer, denser statements. "
    "Keep every distinct detail, drop duplicates and filler words. "
    "Write one statement per line, no bullets, no numbering, max 15 words each. "
    "Return ONLY the lines."
)


def http(method, url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def mem_selected(user):
    """Budgeted memory list from the store (already compressed when large)."""
    try:
        d = http("GET", f"{STORE}/{user}?packed=1&budget={BUDGET}", headers={"X-Token": TOKEN})
        return d.get("selected", []), int(d.get("total", 0))
    except Exception as e:
        print("mem_selected err", repr(e)[:200], flush=True)
        return [], 0


def mem_all(user):
    try:
        return http("GET", f"{STORE}/{user}", headers={"X-Token": TOKEN}).get("memories", [])
    except Exception as e:
        print("mem_all err", repr(e)[:200], flush=True)
        return []


def mem_add(user, facts):
    if not facts:
        return 0
    try:
        d = http("POST", f"{STORE}/{user}", {"items": [{"text": f, "kind": "fact"} for f in facts]},
                 headers={"X-Token": TOKEN})
        return int(d.get("added", 0))
    except Exception as e:
        print("mem_add err", repr(e)[:200], flush=True)
        return 0


def system_with_memory(memories):
    if not memories:
        return None
    lines = "\n".join(f"- {m}" for m in memories)
    return ("Facts you remember about this user from earlier chats. Use them naturally, "
            "the way a friend would. Do not recite the list.\n" + lines)


def build_messages(messages, memories):
    msgs = [dict(m) for m in messages]
    mem = system_with_memory(memories)
    if not mem:
        return msgs
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = msgs[0].get("content", "") + "\n\n" + mem
    else:
        msgs.insert(0, {"role": "system", "content": mem})
    return msgs


def parse_facts(txt):
    txt = txt.strip()
    m = re.search(r"\[.*\]", txt, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    for x in arr if isinstance(arr, list) else []:
        if isinstance(x, str):
            s = re.sub(r"\s+", " ", x).strip()[:200]
            if 6 <= len(s) <= 200:
                out.append(s)
        if len(out) >= 3:
            break
    return out


def extract_facts(model, user_text, reply_text, memories):
    if not (user_text and reply_text):
        return []
    prompt = (
        "Known facts already stored (do not repeat them):\n" + "\n".join(f"- {m}" for m in memories[-60:]) +
        "\n\nUser said:\n" + user_text[:2000] + "\n\nAssistant said:\n" + reply_text[:2000] +
        "\n\nReturn the JSON array of NEW facts about the user."
    )
    try:
        r = http("POST", OLLAMA + "/api/chat",
                 {"model": model, "stream": False, "messages": [
                     {"role": "system", "content": EXTRACT_SYSTEM},
                     {"role": "user", "content": prompt}],
                  "options": {"temperature": 0, "num_predict": 200}}, timeout=120)
        return parse_facts(r.get("message", {}).get("content", ""))
    except Exception as e:
        print("extract err", repr(e)[:200], flush=True)
        return []


def compress(user, model):
    """Merge the oldest batch of facts into fewer summaries when the list is too long."""
    ms = mem_all(user)
    if len(ms) < COMPRESS_AT:
        return
    batch = ms[:COMPRESS_KEEP * 2]        # oldest facts first
    prompt = "\n".join(f"- {m['text']}" for m in batch)
    try:
        r = http("POST", OLLAMA + "/api/chat",
                 {"model": model, "stream": False, "messages": [
                     {"role": "system", "content": COMPRESS_SYSTEM},
                     {"role": "user", "content": prompt}],
                  "options": {"temperature": 0, "num_predict": 400}}, timeout=180)
        lines = [re.sub(r"^\s*[-*\u2022\d.)\s]+", "", x).strip()
                 for x in r.get("message", {}).get("content", "").splitlines()]
        lines = [x[:200] for x in lines if 5 <= len(x) <= 200][:COMPRESS_KEEP]
    except Exception as e:
        print("compress model err", repr(e)[:200], flush=True)
        return
    if not lines:
        return
    try:
        d = http("POST", f"{STORE}/{user}/merge",
                 {"remove_ids": [m["id"] for m in batch],
                  "items": [{"text": x, "kind": "summary"} for x in lines]},
                 headers={"X-Token": TOKEN})
        print("compressed", user, len(batch), "->", len(lines), "removed", d.get("removed"), flush=True)
    except Exception as e:
        print("compress save err", repr(e)[:200], flush=True)


def post_turn(user, model, user_text, reply_text, memories):
    added = mem_add(user, extract_facts(model, user_text, reply_text, memories))
    if added:
        compress(user, model)


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path in ("/health", "/"):
            return self._send(200, {"ok": True, "service": "nexaesir-memory-proxy"})
        if self.path == "/v1/models":
            try:
                with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=10) as r:
                    tags = json.loads(r.read().decode())
                ids = [{"id": m["name"], "object": "model"} for m in tags.get("models", [])]
                return self._send(200, {"object": "list", "data": ids})
            except Exception as e:
                return self._send(502, {"error": str(e)[:200]})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.startswith("/v1/chat/completions") and not self.path.startswith("/api/chat"):
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        user = (self.headers.get("X-User") or body.get("user") or "default").strip()[:64]
        user = re.sub(r"[^A-Za-z0-9_.-]", "_", user) or "default"
        model = body.get("model") or ""
        messages = body.get("messages") or []
        memories, total = mem_selected(user)
        body["messages"] = build_messages(messages, memories)
        body["stream"] = False
        is_openai = self.path.startswith("/v1/")
        upstream = OLLAMA + ("/v1/chat/completions" if is_openai else "/api/chat")
        try:
            resp = http("POST", upstream, body, timeout=600)
        except urllib.error.HTTPError as e:
            return self._send(e.code, {"error": e.read().decode()[:500]})
        except Exception as e:
            return self._send(502, {"error": str(e)[:300]})

        if EXTRACT:
            try:
                reply = (resp["choices"][0]["message"].get("content", "") if is_openai
                         else resp.get("message", {}).get("content", ""))
                model = body.get("model") or model
                last_user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
                if isinstance(last_user, list):
                    last_user = " ".join(str(p.get("text", "")) for p in last_user)
                threading.Thread(target=post_turn,
                                 args=(user, model, str(last_user), str(reply), memories), daemon=True).start()
                if total >= COMPRESS_AT:
                    threading.Thread(target=compress, args=(user, model), daemon=True).start()
            except Exception as e:
                print("post-turn err", repr(e)[:200], flush=True)
        self._send(200, resp)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
'''

MODEL = os.environ.get("AESIR_MODEL", "qwen2.5:7b-instruct")
WORK = pathlib.Path("/kaggle/working")
LOG = WORK / "host.log"
PUBLISH_URL = "https://www.nexaesir.com/api/llm-publish"
TOKEN = ""


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%H:%M:%S ") + s + "\n")
    except Exception:
        pass


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


# 0. token comes from a private Kaggle secret if present, else the literal below
try:
    from kaggle_secrets import UserSecretsClient
    TOKEN = UserSecretsClient().get_secret("LLM_PUBLISH_TOKEN")
except Exception as e:
    log("no kaggle secret:", repr(e)[:120])
TOKEN = TOKEN or os.environ.get("LLM_PUBLISH_TOKEN", "")

log("GPU:", run("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader").stdout.strip() or "none")
log("disk:", run("df -h / | tail -1").stdout.strip())

# 1. system tools
log("apt:", run("apt-get update -qq && apt-get install -y -qq zstd curl ca-certificates >/dev/null 2>&1; echo $?").stdout.strip())

# 2. ollama
r = run("curl -fsSL https://ollama.com/install.sh | sh")
log("ollama install rc", r.returncode, (r.stderr or r.stdout)[-300:])
env = dict(os.environ, OLLAMA_HOST="0.0.0.0:11434", OLLAMA_KEEP_ALIVE="24h")
open(WORK / "ollama.log", "w").close()
srv = subprocess.Popen(["ollama", "serve"], env=env, stdout=open(WORK / "ollama.log", "a"), stderr=subprocess.STDOUT)
for i in range(30):
    time.sleep(3)
    ok = run("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:11434/api/version").stdout.strip()
    if ok == "200":
        break
log("ollama up:", ok, run("curl -s http://127.0.0.1:11434/api/version").stdout.strip())

# 3. model pull
t0 = time.time()
r = subprocess.run(["ollama", "pull", MODEL], env=env, capture_output=True, text=True)
log("pull", MODEL, "rc", r.returncode, "secs", int(time.time() - t0), (r.stderr or "")[-300:])
log("tags:", run("curl -s http://127.0.0.1:11434/api/tags").stdout[:500])

# 3b. memory proxy in front of ollama (loads user memories from the VM store, saves new ones)
open(WORK / "proxy.py", "w").write(PROXY_SRC)
proxy_env = dict(env, OLLAMA_URL="http://127.0.0.1:11434", MEM_STORE="https://www.nexaesir.com/api/mem",
                 LLM_PUBLISH_TOKEN=TOKEN, PROXY_PORT="11435")
subprocess.Popen(["python3", str(WORK / "proxy.py")], env=proxy_env,
                 stdout=open(WORK / "proxy.log", "a"), stderr=subprocess.STDOUT)
time.sleep(3)
log("proxy:", run("curl -s http://127.0.0.1:11435/health").stdout.strip())

# 4. cloudflared quick tunnel
r = run("curl -fsSL -o /usr/local/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /usr/local/bin/cloudflared; echo $?")
log("cloudflared install rc", (r.stdout or "").strip(), (r.stderr or "")[-200:])
open(WORK / "cloudflared.log", "w").close()
cf = subprocess.Popen(["cloudflared", "tunnel", "--url", "http://127.0.0.1:11435", "--no-autoupdate"],
                      stdout=open(WORK / "cloudflared.log", "a"), stderr=subprocess.STDOUT)
url = None
for i in range(60):
    time.sleep(2)
    txt = open(WORK / "cloudflared.log").read()
    m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", txt)
    if m:
        url = m.group(0)
        break
log("TUNNEL_URL", url)
if url:
    (WORK / "tunnel_url.txt").write_text(url + "\n")
    body = json.dumps({"url": url, "model": MODEL, "state": "starting"}).encode()
    try:
        req = urllib.request.Request(PUBLISH_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Token": TOKEN})
        log("publish:", urllib.request.urlopen(req, timeout=20).read().decode()[:200])
    except Exception as e:
        log("publish err", repr(e)[:300])

# 5. warm up through the tunnel
if url:
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "Say hi in 5 words."}], "stream": False}).encode()
    try:
        req = urllib.request.Request(url + "/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json", "X-User": "felipe"})
        resp = urllib.request.urlopen(req, timeout=600).read().decode()
        log("WARMUP", resp[:600])
        body = json.dumps({"url": url, "model": MODEL, "state": "ready"}).encode()
        req = urllib.request.Request(PUBLISH_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Token": TOKEN})
        log("publish ready:", urllib.request.urlopen(req, timeout=20).read().decode()[:200])
    except Exception as e:
        log("warmup err", repr(e)[:300])

# 6. keep alive
while True:
    time.sleep(120)
