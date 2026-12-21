#!/usr/bin/env python3
"""Nexaesir LLM memory store. Runs on the VM behind Caddy at /api/mem/.
Keeps per-user facts in SQLite so they outlive every Kaggle session.
Supports a char budget (packed at load) and a merge op (compression)."""
import json
import os
import re
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN_FILE = os.path.expanduser("~/.secrets/llm_publish_token")
DB = os.path.expanduser("~/llm-memory/memory.db")
PORT = 8797
MAX_PER_USER = 200
BUDGET = 1800  # chars of memory sent to the model per chat


def token():
    with open(TOKEN_FILE) as f:
        return f.read().strip()


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        text TEXT NOT NULL,
        norm TEXT NOT NULL,
        kind TEXT DEFAULT 'fact',
        created TEXT NOT NULL,
        hit INTEGER DEFAULT 0,
        last_used TEXT,
        UNIQUE(user, norm))""")
    try:
        c.execute("ALTER TABLE memories ADD COLUMN last_used TEXT")
        c.commit()
    except sqlite3.OperationalError:
        pass
    c.commit()
    return c


def norm(t):
    return re.sub(r"\s+", " ", t.strip().lower()).rstrip(".")


def row(r):
    return {"id": r[0], "text": r[1], "kind": r[2], "created": r[3], "hit": r[4], "last_used": r[5]}


ALL = "SELECT id, text, kind, created, hit, last_used FROM memories"


def list_user(user):
    c = db()
    rows = c.execute(ALL + " WHERE user=? ORDER BY id", (user,)).fetchall()
    c.close()
    return [row(r) for r in rows]


def packed(user, budget=BUDGET):
    """Pick memories that fit the budget. Newest and most used win."""
    ms = list_user(user)
    # priority: kind 'summary' first (dense profile), then most recently used/created
    ms.sort(key=lambda m: (m["kind"] != "summary", -(m["hit"] or 0), m["id"]), reverse=False)
    ms.sort(key=lambda m: (0 if m["kind"] == "summary" else 1, -(m["hit"] or 0), -m["id"]))
    sel, used = [], 0
    for m in ms:
        L = len(m["text"]) + 3
        if used + L > budget and sel:
            continue
        sel.append(m)
        used += L
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    c = db()
    for m in sel:
        c.execute("UPDATE memories SET hit=COALESCE(hit,0)+1, last_used=? WHERE id=?", (now, m["id"]))
    c.commit()
    c.close()
    return [m["text"] for m in sel], len(ms), used


def add(user, text, kind="fact"):
    text = re.sub(r"\s+", " ", str(text)).strip()[:300]
    if not text:
        return False
    n = norm(text)
    if not n:
        return False
    c = db()
    count = c.execute("SELECT COUNT(*) FROM memories WHERE user=?", (user,)).fetchone()[0]
    if count >= MAX_PER_USER:
        c.close()
        return False
    try:
        c.execute("INSERT INTO memories(user, text, norm, kind, created) VALUES(?,?,?,?,?)",
                  (user, text, n, kind[:20], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        c.commit()
        ok = True
    except sqlite3.IntegrityError:
        ok = False
    c.close()
    return ok


def forget(user, mid=None, text=None):
    c = db()
    if mid is not None:
        n = c.execute("DELETE FROM memories WHERE user=? AND id=?", (user, mid)).rowcount
    elif text:
        n = c.execute("DELETE FROM memories WHERE user=? AND norm=?", (user, norm(text))).rowcount
    else:
        n = 0
    c.commit()
    c.close()
    return n


def merge(user, remove_ids, items):
    """Compression op: drop the old facts and store the merged ones in one step."""
    c = db()
    removed = 0
    for i in remove_ids or []:
        removed += c.execute("DELETE FROM memories WHERE user=? AND id=?", (user, i)).rowcount
    c.commit()
    c.close()
    added = 0
    for it in (items or [])[:50]:
        if add(user, it.get("text", ""), it.get("kind", "summary")):
            added += 1
    return removed, added


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _authed(self):
        return self.headers.get("X-Token", "") == token()

    def _parts(self):
        p = [x for x in self.path.split("?")[0].split("/") if x]
        if len(p) >= 3 and p[0] == "api" and p[1] == "mem":
            return p[2], p[3] if len(p) > 3 else ""
        return None, None

    def _q(self):
        q = {}
        if "?" in self.path:
            for kv in self.path.split("?", 1)[1].split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    q[k] = v
        return q

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True})
        if not self._authed():
            return self._send(401, {"error": "bad token"})
        user, rest = self._parts()
        if not user or rest != "":
            return self._send(404, {"error": "not found"})
        q = self._q()
        if q.get("packed") == "1":
            budget = int(q.get("budget", BUDGET))
            texts, total, used = packed(user, budget)
            return self._send(200, {"user": user, "selected": texts, "total": total, "chars": used})
        return self._send(200, {"user": user, "memories": list_user(user)})

    def do_POST(self):
        if not self._authed():
            return self._send(401, {"error": "bad token"})
        user, rest = self._parts()
        if not user:
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0"))
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        if rest == "forget":
            k = forget(user, data.get("id"), data.get("text"))
            return self._send(200, {"removed": k, "memories": list_user(user)})
        if rest == "merge":
            removed, added = merge(user, data.get("remove_ids"), data.get("items"))
            return self._send(200, {"removed": removed, "added": added, "memories": list_user(user)})
        if rest != "":
            return self._send(404, {"error": "not found"})
        items = data.get("items")
        if items is None:
            items = [{"text": data.get("text", ""), "kind": data.get("kind", "fact")}]
        added = 0
        for it in items[:10]:
            if add(user, it.get("text", ""), it.get("kind", "fact")):
                added += 1
        self._send(200, {"added": added, "user": user, "memories": list_user(user)})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    db().close()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
