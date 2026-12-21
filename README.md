# llm-host

A live LLM endpoint with memory that lasts. A Kaggle GPU notebook runs a small model (Qwen 2.5 7B by default) behind a memory proxy. Each user's facts live in a SQLite store on the VM, so they survive notebook restarts and model swaps.

State: live.

## How it works

1. `host.py` runs in the Kaggle notebook. It installs Ollama, starts the model, starts the memory proxy on port 11435, opens a tunnel to the proxy, and publishes the tunnel URL to https://www.nexaesir.com/llm.json.
2. The proxy loads the caller's memories from the VM store, adds them to the prompt, sends the request to Ollama, then asks the model for new facts and saves them.
3. The store (`memory/store_service.py`) runs on the VM behind Caddy at https://www.nexaesir.com/api/mem/.
4. `sync_memories.py` backs up the store to a private Kaggle dataset every 15 minutes.

```
agent --HTTPS--> tunnel --> proxy.py (11435) --> Ollama (11434)
                               |  load / save facts
                               v
                     store_service.py (VM, SQLite)
```

## Files

| File | Job |
| --- | --- |
| `host.py` | Notebook entry. Starts everything and keeps the notebook alive. |
| `memory/proxy.py` | Proxy in front of Ollama. Loads, injects and saves memories. Same code is embedded in `host.py`. |
| `memory/store_service.py` | VM memory store behind `/api/mem`. |
| `memory/DESIGN.md` | How the memory harness works and its limits. |
| `llm_publish.py` | VM receiver for the tunnel URL. Writes `/var/www/nexaesir/llm.json`. |
| `sync_memories.py` | Copies the store to the private Kaggle dataset `felipearroyo619/nexaesir-llm-memories`. |
| `kernel-metadata.json` | Kaggle kernel settings. The live kernel id is `felipearroyo619/nexaesir-llm-host`. |
| `host-v1-direct.py` | First version without memory. Kept for reference. |

## Run

- Notebook: push `host.py` with `kernel-metadata.json` to Kaggle and run it with a GPU.
- VM: `memory/store_service.py` runs under systemd as `llm-memory.service` on port 8797. Caddy routes `/api/mem/*` to it and `/api/llm-publish` to `llm_publish.py` on 8796.

## Environment

| Name | Where | Use |
| --- | --- | --- |
| `AESIR_MODEL` | notebook | Model name. Default `qwen2.5:7b-instruct`. |
| `LLM_PUBLISH_TOKEN` | Kaggle secret, and `~/.secrets/llm_publish_token` on the VM | Shared token for publishing the URL and calling the store. |
| `MEM_BUDGET` | notebook | Max characters of memory sent per chat. Default 1800. |
| `MEM_COMPRESS_AT` | notebook | Merge old facts when a user passes this count. Default 40. |

No secrets live in this repo.

## API

- `POST <tunnel>/v1/chat/completions` (OpenAI style) or `/api/chat` (Ollama style). Send `X-User: <name>` to pick the memory key.
- `GET <tunnel>/health` returns `{"ok": true}`.
- The current tunnel URL is always at https://www.nexaesir.com/llm.json.
