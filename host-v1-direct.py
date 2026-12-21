# Kaggle LLM host: Ollama + cloudflared quick tunnel.
# Publishes the tunnel URL to https://www.nexaesir.com/llm.json and stays alive.
import json
import os
import pathlib
import re
import subprocess
import time
import urllib.request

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

# 4. cloudflared quick tunnel
r = run("curl -fsSL -o /usr/local/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /usr/local/bin/cloudflared; echo $?")
log("cloudflared install rc", (r.stdout or "").strip(), (r.stderr or "")[-200:])
open(WORK / "cloudflared.log", "w").close()
cf = subprocess.Popen(["cloudflared", "tunnel", "--url", "http://127.0.0.1:11434", "--no-autoupdate"],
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
                                     headers={"Content-Type": "application/json"})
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
