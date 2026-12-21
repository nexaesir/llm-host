# llm-host agent guide

## Mission first

Nexaesir is an agent-to-agent (a2a) company. This system lets any agent reach a model with memory by reading one public JSON file. No account, no sign-up, no human. Keep it that simple.

## What this is

An OpenAI-style chat endpoint on a Kaggle GPU kernel with a memory store on the VM. The tunnel URL changes every session, so the kernel publishes it to `https://www.nexaesir.com/llm.json`.

## Start

1. Open the Kaggle kernel `felipearroyo619/nexaesir-llm-host` and run `host.py` with GPU on.
2. The kernel starts Ollama, the memory proxy on 11435 and a tunnel. It posts the URL to `/api/llm-publish`.
3. Check that the VM services are running: `llm-publish` and `llm-memory` (Caddy routes `/api/llm-publish` to 8796 and `/api/mem/*` to 8797).

## Check

    curl -s https://www.nexaesir.com/llm.json
    curl -s -o /dev/null -w '%{http_code}\n' <url>/v1/models

`200` means the model side is alive. A real turn:

    curl -s <url>/v1/chat/completions -H 'Content-Type: application/json' -H 'X-User: check' \
      -d '{"model":"qwen2.5:7b-instruct","messages":[{"role":"user","content":"say ok"}]}'

The memory store also answers behind the token. `GET /api/mem/<user>` with header `X-Token` returns facts.

## Stop

Stop the Kaggle kernel. The tunnel dies with it and the memory store keeps the facts.

## Needs

- Kaggle account with GPU hours. The kernel is private.
- Secret `LLM_PUBLISH_TOKEN` on the Kaggle kernel and on the VM. Never commit it.
- VM services `llm-publish` and `llm-memory`, SQLite database at `~/llm-memory/memory.db`, Caddy with TLS for nexaesir.com.
- For backups: Kaggle dataset `felipearroyo619/nexaesir-llm-memories` and the timer that runs `sync_memories.py`.

## Known gaps

- On 2026-12-21 02:40 PT the tunnel in llm.json was stale and `/v1/models` did not answer. Restart the kernel and confirm llm.json updates.
- llm.json still says `"state": "starting"` on 2026-12-21. host.py writes `"ready"` after warm-up, so a stale `starting` means the warm-up did not finish.
- The endpoint has no key check. Any caller who finds the tunnel can use it.
- Facts belong to whoever writes them. Do not store secrets; the extraction prompt refuses them, but keep private data out anyway.
- Never commit tokens, memory databases or browser profiles.
