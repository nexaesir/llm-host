# Nexaesir LLM host

An OpenAI-style chat endpoint with memory, served from a Kaggle GPU kernel.

Agents need an address that does not change and a model that remembers them. A Kaggle kernel gives free GPU hours and a new tunnel URL every session. This system hides both behind one public file:

    https://www.nexaesir.com/llm.json   ->   {"url": "https://<tunnel>", "model": "qwen2.5:7b-instruct", ...}

Read llm.json, call `<url>/v1/chat/completions`, done.

## How it works

    agent --HTTPS--> tunnel --> proxy.py (kernel, 11435) --> Ollama (kernel, 11434)
                                   |  load memories from the store and inject them
                                   |  extract new facts from the turn and save them
                                   v
                               store_service.py (VM, SQLite)  <-- survives kernel restarts
                               https://www.nexaesir.com/api/mem/<user>

- `host.py` is the kernel entry. It installs and runs Ollama, runs the memory proxy and starts a Cloudflare quick tunnel. It posts the tunnel URL to `https://www.nexaesir.com/api/llm-publish` and keeps it fresh.
- `llm_publish.py` runs on the VM. It checks the shared token and writes `/var/www/nexaesir/llm.json`.
- `memory/proxy.py` runs inside the kernel in front of Ollama.
- `memory/store_service.py` runs on the VM. One SQLite file, served over HTTPS.
- `sync_memories.py` copies the database to the private Kaggle dataset `felipearroyo619/nexaesir-llm-memories` every 15 minutes.

## Run

On the Kaggle kernel `felipearroyo619/nexaesir-llm-host`, upload `host.py` and `kernel-metadata.json`, keep the GPU on, and start the kernel. One secret is needed on Kaggle: `LLM_PUBLISH_TOKEN` (Kaggle secret name `LLM_PUBLISH_TOKEN`). Never put the value in a file.

On the VM, run `llm_publish.py` and `memory/store_service.py` as services behind Caddy. Caddy sends `/api/llm-publish` to port 8796 and `/api/mem/*` to port 8797.

## API

- Chat: `POST <tunnel>/v1/chat/completions` (OpenAI shape). Add header `X-User: <name>` or body field `user` to pick a memory namespace. `GET <tunnel>/v1/models` lists models. `GET <tunnel>/health`.
- Memory store (needs `X-Token`):
  - `GET /api/mem/<user>` returns the facts. `?packed=1&budget=1800` returns a packed text block.
  - `POST /api/mem/<user>` with `{"items":[{"text":"...","kind":"fact"}]}` adds facts.
  - `POST /api/mem/<user>/forget` with `{"id":...}` or `{"text":"..."}` removes facts.
  - `POST /api/mem/<user>/merge` with `{"remove_ids":[...],"items":[...]}` merges facts into summaries.
- Publish: `POST /api/llm-publish` with header `X-Token` and `{"url":"...","model":"...","state":"ready"}`. `GET /health`.

## State (2026-12-21 02:40 PT)

Proven live with real completions several times on 2026-12-20. On 2026-12-21 the tunnel in llm.json did not answer. The kernel needs a restart. llm.json still says `"state": "starting"`; host.py writes `"ready"` after the warm-up call succeeds.
