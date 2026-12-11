# Claude API notes for agent-dev (checked 4 Dec 2026)

Model: `claude-sonnet-5-5` (chosen by the human). Python SDK: `anthropic`. Several patterns from older models now return HTTP 400 on this model. Follow these rules:

- **JSON outputs: use structured outputs.** Pass the schema via `output_config={"format": {...}}` on `client.messages.create`, or use `client.messages.parse(...)`, which validates the response for you. Do NOT use the deprecated `output_format` parameter. Still validate against `studio/schemas/*.json` with `jsonschema`, which is the contract.
- **No assistant prefill.** A final assistant turn like `{"role":"assistant","content":"{"}` returns 400.
- **No forced tool choice.** `tool_choice={"type":"any"}` or `{"type":"tool",...}` returns 400. Use structured outputs instead of a forced tool to get JSON.
- **Thinking.** `thinking={"type":"disabled"}` returns 400 and so does `budget_tokens`. Omit `thinking` (adaptive by default) and set `output_config={"effort": "low"}` for Writer/Director to keep latency down; try `"medium"` for the Critic. If a route must not think, send `thinking={"type":"between_tools"}` (effort high or lower, no other fields).
- **No `temperature` / `top_p` / `top_k`.** Non-default values return 400.
- **Refusals.** Check `response.stop_reason == "refusal"` before reading content. Enable the server-side fallback: `betas=["server-side-fallback-2026-07-01"]` and `fallbacks="default"` on the beta messages endpoint. Treat a refusal as a failed step and use the cached fallback.
- **Vision for the Critic.** Send the contact sheet as an image content block (base64 JPEG), before the text block. Keep sheets under ~1600 px on the long side.
- **max_tokens.** ~4,000 is enough for script/shots/verdict JSON; don't go tiny or JSON truncates.
- **Retries.** The SDK already retries (default 2). Don't write your own retry loop for transport errors; do retry once on schema-invalid JSON with the error message.
- **Credentials.** `Anthropic()` with no args picks up `ANTHROPIC_API_KEY` or an `ant auth login` profile. Never read `.env` in an agent session.
- **Cost logging.** Read `response.usage.input_tokens` / `output_tokens`; Sonnet 5.5 is $2 / $10 per million tokens. Convert to INR with `USD_INR` from `.env`.

If behaviour differs from these notes, check the live docs before working around it.

## Local backup: the ollama provider (T-041)
Not the Claude API: a free local model for when the Pro login hits its usage limit. Code: `studio/llm.py` (`_ollama`).
- `LLM_PROVIDER=ollama`, or `LLM_FALLBACK=ollama` with `claude_cli` (a failed claude_cli call is retried once through ollama; meta gets `provider=ollama`, `fallback=true`). `auto` order: API key, `claude`, ollama if `OLLAMA_URL` answers within 0.5 s, stub.
- `POST $OLLAMA_URL/api/chat` (default `http://localhost:11434`), model `$OLLAMA_MODEL` (default `gemma4:12b`; `gemma3:12b` is the second choice). urllib only, no new dependency.
- Body: `stream:false`, `format` = the `api_schema()` dict, `think:false`, `keep_alive:"30m"`, `options {temperature:0, num_ctx:16384, num_predict:max(max_tokens,6000)}`. The schema text is repeated in the user message. An image goes as base64 JPEG in `messages[].images` (same downsizing as the API path). Reply text is `message.content`.
- Timeout: `LLM_TIMEOUT_S`, default 300 s for ollama (90 s for claude_cli).
- `OLLAMA_FLATTEN=1` sends a flattened schema (`anyOf [X, null]` -> X, those fields optional) if the local grammar chokes on nested anyOf/null; the agents' validation and single retry catch the rest.
- Setup (human, once): `brew install ollama && brew services start ollama && ollama pull gemma4:12b` (about 7.7 GB). Check: `curl -s localhost:11434/api/tags`.
- Not verified against a real Ollama yet (not installed); unit tests use a fake local HTTP server.
