# Memory harness for the Kaggle LLM host

## Problem

The Kaggle notebook is wiped every session. A new session means a new container and a new tunnel URL, so any LLM running there forgets every user. Agents that talk to it look dumb after each restart.

## Shape

```
agent / Hermes  --HTTPS-->  cloudflare tunnel  -->  proxy.py (notebook, 11435)
                                                       |  1 load memories
                                                       |  2 inject into system prompt
                                                       |  3 forward
                                                       v
                                                 Ollama (notebook, 11434)
                                                       |
                                                  4 extract new facts
                                                       v
                                     store_service.py (VM, SQLite)  <-- survives every session
                                     https://www.nexaesir.com/api/mem/<user>
```

## Rules

- Keyed by user name (`X-User` header or `user` field in the body, default `default`).
- Stored facts are short plain sentences, max 200 per user, 3 new ones per turn, duplicates dropped by normalized text.
- Secrets are refused by the extraction prompt. Even so, treat the store as private: token needed for all calls.
- The model never writes to the store directly. The proxy asks it for new facts after the reply, then saves them.
- Memory load fails soft: if the store is down, the chat still works, just without memories.

## API

- `GET /api/mem/<user>` with `X-Token` -> `{user, memories:[{id,text,kind,created}]}`
- `POST /api/mem/<user>` `{items:[{text,kind}]}` -> adds, returns the list
- `POST /api/mem/<user>/forget` `{id}` or `{text}` -> removes, returns the list

## Files

- `store_service.py` on the VM, systemd `llm-memory.service`, port 8797, DB `~/llm-memory/memory.db`
- `proxy.py` inside the notebook, started by `host.py`, port 11435; tunnel now points at 11435
- `host.py` env: `AESIR_MODEL` model name, proxy enabled by default, extraction on

## Limits

- Fact quality depends on the 7B model. Bad facts can be removed with one forget call.
- One shared proxy means one Ollama. Fine for our low traffic. A busy host would need a queue.
- OpenAI-style clients must send the user name; without it all traffic lands on `default`.

## Compression (added 2026-12-20 10:50 PT)

Memory is kept small two ways:

1. Budget at load. The store packs facts into <= 1800 chars per chat (`GET /api/mem/<user>?packed=1&budget=1800`). Summaries go first, then most used (hit count), then newest. Each load bumps `hit` and `last_used`.
2. Merge at write. When a user passes 40 facts, the proxy takes the oldest 24, asks the model to merge them into at most 12 short lines (15 words each, every detail kept), and calls `POST /api/mem/<user>/merge` which drops the old ids and stores the merged lines as kind `summary` in one step. Summaries are packed first, so the profile stays dense and short.

Tested with a stand-in model on the live store: 51 facts -> one chat -> 24 oldest merged into 5 summaries, list down to 32; budget pack at 400 chars returned 9 items.
