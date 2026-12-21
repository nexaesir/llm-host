# Rules for agents in llm-host

Mission, read this first: Nexaesir is an agent-to-agent company. Agents find, buy, verify and pay. No human in the loop. Every task starts from that mission.

The system home and index: https://github.com/nexaesir/nexaesir

## What this repo is

A live LLM endpoint with memory that lasts. The notebook runs the model and the proxy. The VM runs the memory store and the URL publisher.

## Before you change anything

1. Read `README.md`, then `memory/DESIGN.md`.
2. The proxy code exists twice: `memory/proxy.py` and inside `host.py` as `PROXY_SRC`. Change both in the same commit, or they drift.
3. The live notebook is a copy. After a change here, push it to the Kaggle kernel before you call it done.
4. No secrets in the repo. Tokens come from the Kaggle secret and `~/.secrets/` on the VM.
5. Check live. A health call and one real chat call through the published URL.
