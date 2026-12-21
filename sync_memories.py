#!/usr/bin/env python3
"""Export the LLM memory store to a Kaggle dataset (private).
First run: kaggle datasets create. Later runs: kaggle datasets version."""
import csv
import json
import os
import sqlite3
import subprocess
import sys
import time

DB = os.path.expanduser("~/llm-memory/memory.db")
OUT = os.path.expanduser("~/llm-memory/kaggle-dataset")
KAGGLE = os.path.expanduser("~/.venv/kaggle/bin/kaggle")
REF = "felipearroyo619/nexaesir-llm-memories"


def main():
    os.makedirs(OUT, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute("SELECT id, user, text, kind, created, hit, last_used FROM memories ORDER BY user, id")]
    c.close()
    users = {}
    for r in rows:
        users.setdefault(r["user"], []).append({k: r[k] for k in ("text", "kind", "created", "hit")})
    with open(os.path.join(OUT, "memories.json"), "w") as f:
        json.dump({"exported": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "users": users}, f, indent=2)
    with open(os.path.join(OUT, "memories.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "user", "text", "kind", "created", "hit", "last_used"])
        w.writeheader()
        for r in rows:
            w.writerow(r)
    meta = {
        "title": "nexaesir-llm-memories",
        "id": REF,
        "licenses": [{"name": "CC0-1.0"}],
    }
    with open(os.path.join(OUT, "dataset-metadata.json"), "w") as f:
        json.dump(meta, f, indent=2)
    import hashlib
    hpath = os.path.expanduser("~/llm-memory/.last_export_hash")
    digest = hashlib.sha256(open(os.path.join(OUT, "memories.csv"), "rb").read()).hexdigest()
    if os.path.exists(hpath) and open(hpath).read().strip() == digest and "--force" not in sys.argv:
        print("unchanged, skip")
        sys.exit(0)
    msg = f"sync {time.strftime('%Y-%m-%d %H:%M')} UTC, {len(rows)} facts, {len(users)} users"
    first = subprocess.run([KAGGLE, "datasets", "status", REF], capture_output=True, text=True)
    if first.returncode != 0:
        r = subprocess.run([KAGGLE, "datasets", "create", "-p", OUT, "--dir-mode", "zip"],
                           capture_output=True, text=True)
    else:
        r = subprocess.run([KAGGLE, "datasets", "version", "-p", OUT, "-m", msg, "--dir-mode", "zip"],
                           capture_output=True, text=True)
    # hash the data file only (metadata carries the timestamp)
    digest = hashlib.sha256(open(os.path.join(OUT, "memories.csv"), "rb").read()).hexdigest()
    if r.returncode == 0:
        open("/home/ubuntu/llm-memory/.last_export_hash", "w").write(digest)
    print(msg)
    print((r.stdout or "")[-600:], (r.stderr or "")[-600:])
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
