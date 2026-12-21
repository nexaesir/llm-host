#!/usr/bin/env python3
"""Tiny receiver: the Kaggle notebook posts its tunnel URL here with a shared token.
Writes /var/www/nexaesir/llm.json so agents can read the current URL."""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN_FILE = os.path.expanduser("~/.secrets/llm_publish_token")
OUT = "/var/www/nexaesir/llm.json"
LOG = os.path.expanduser("~/llm-publish.log")


def token():
    with open(TOKEN_FILE) as f:
        return f.read().strip()


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/llm-publish":
            return self._send(404, {"error": "not found"})
        if self.headers.get("X-Token", "") != token():
            return self._send(401, {"error": "bad token"})
        n = int(self.headers.get("Content-Length", "0"))
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        url = str(data.get("url", ""))
        if not url.startswith("https://"):
            return self._send(400, {"error": "bad url"})
        out = {
            "url": url,
            "model": data.get("model", ""),
            "state": data.get("state", ""),
            "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with open(OUT + ".tmp", "w") as f:
            json.dump(out, f, indent=2)
        os.replace(OUT + ".tmp", OUT)
        with open(LOG, "a") as f:
            f.write(json.dumps(out) + "\n")
        self._send(200, {"ok": True, "saved": out})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8795), H).serve_forever()
