#!/usr/bin/env python3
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
