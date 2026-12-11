"""The one seam between the agents (Writer, Director, Critic) and the model.

    from studio import llm
    text = llm.complete(system=..., text=..., schema=api_schema("script"), effort="low",
                        max_tokens=4000, image=None, client=None, meta=meta, error=WriterError)

complete() makes ONE structured-output request and returns the JSON text. It raises `error` (the
agent's own failed-step exception, default LLMError) on a refusal, no text, a CLI failure (non-zero
exit, timeout, error result) or an unusable reply. Schema validation, the one retry carrying the
error, the input-hash cache and the cost log stay in the agents, unchanged.

Providers, chosen by env LLM_PROVIDER = auto | anthropic_api | claude_cli | ollama | stub:
- anthropic_api: the Anthropic SDK (client.beta.messages.create with the server-side fallback beta,
  or messages.create when CLAUDE_FALLBACKS=0); structured outputs via output_config.format, effort in
  output_config; the Critic's image goes as a base64 JPEG block BEFORE the text block.
- claude_cli: `claude -p` (Claude Code, the human's own login) as a subprocess in a throwaway empty
  temp directory: --output-format json, --json-schema <schema>, --model $CLAUDE_MODEL, --effort,
  --system-prompt <the agent's prompt>, no tools at all (--tools ""), --permission-prompts none
  (anything that would prompt is denied, never hangs), --safe-mode (no CLAUDE.md, skills, plugins,
  hooks or MCP servers), --strict-mcp-config, --disable-slash-commands, --no-session-persistence.
  With an image (the Critic's contact sheet, copied into the temp dir): --tools Read, allowed ONLY
  for that file (--allowedTools "Read(//<abs path>)"), --restricted (file tools confined to the temp
  dir), every other tool in --disallowedTools, and --output-format stream-json --verbose so the
  Read turn is visible: a reply with no successful Read of the sheet is a failed step (blind verdict).
  The child gets an allowlisted environment only (cli_env). Hard timeout LLM_TIMEOUT_S (default
  90 s). The prompt goes on stdin. Costs INR 0 (subscription); meta records provider=claude_cli,
  wall time, num_turns, sheet reads and the CLI's usage.
- ollama (T-041): a local, free model (no key, no rate limit) over plain HTTP, urllib only. POST
  $OLLAMA_URL/api/chat (default http://localhost:11434) with model $OLLAMA_MODEL (default gemma4:12b),
  stream false, format = the schema, think false, temperature 0, num_ctx 16384, num_predict
  max(max_tokens, 6000), keep_alive 30m. The schema text is repeated in the user prompt (Ollama's
  advice). An image goes base64 in messages[].images (jpeg_bytes). Timeout LLM_TIMEOUT_S, default
  300 s. OLLAMA_FLATTEN=1 sends a flattened schema (null branches dropped, those fields optional) in
  case a local model's grammar chokes on nested anyOf/null; the agents' validation and single retry
  catch what the grammar no longer enforces. Costs INR 0; meta records ollama_model, ollama_usage.
- stub: no model. use_stub() is True, so the agents return their deterministic stub output.
- auto (default): ANTHROPIC_API_KEY set -> anthropic_api; else `claude` on PATH -> claude_cli;
  else ollama if it answers on OLLAMA_URL within 0.5 s; else stub.
- LLM_FALLBACK=ollama: when a claude_cli call fails (usage limit, timeout, non-zero exit, any
  failed step of that call), complete() retries THAT call once through ollama and records
  meta provider=ollama, fallback=true, fallback_from=claude_cli. If ollama fails too, the error says
  both. The next call tries claude_cli first again.
An explicit `client` (tests pass a mock) always means anthropic_api with that client.
STUB_AGENTS=1 forces stub whatever LLM_PROVIDER says.

Nothing here reads .env (the agents never do): configuration comes from the process environment only.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PROVIDERS = ("anthropic_api", "claude_cli", "ollama", "stub")
DEFAULT_MODEL = "claude-sonnet-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_TIMEOUT_S = 90.0
OLLAMA_TIMEOUT_S = 300.0
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "gemma4:12b"
OLLAMA_NUM_CTX = 16384
OLLAMA_MIN_PREDICT = 6000
OLLAMA_PROBE_S = 0.5
MAX_IMAGE_SIDE = 1600
IMAGE_NAME = "contact_sheet.jpg"


class LLMError(RuntimeError):
    """A model call failed (refusal, no text, CLI exit/timeout/error result)."""


# ---------------------------------------------------------------- provider selection

def model() -> str:
    return os.environ.get("CLAUDE_MODEL") or DEFAULT_MODEL


def cli_path() -> str | None:
    """The `claude` executable on PATH (CLAUDE_CLI overrides the name/path), or None."""
    return shutil.which(os.environ.get("CLAUDE_CLI") or "claude")


def ollama_url() -> str:
    return (os.environ.get("OLLAMA_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/")


def ollama_model() -> str:
    return (os.environ.get("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip()


# Local calls never go through an HTTP(S)_PROXY from the environment.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ollama_up() -> bool:
    """True when Ollama answers on OLLAMA_URL within 0.5 s (GET /api/tags). Never raises."""
    try:
        with _LOCAL_OPENER.open(ollama_url() + "/api/tags", timeout=OLLAMA_PROBE_S) as r:
            return r.status == 200
    except (OSError, ValueError):   # refused, timeout, DNS, bad URL (URLError is an OSError)
        return False


def fallback_ollama() -> bool:
    return (os.environ.get("LLM_FALLBACK") or "").strip().lower() == "ollama"


def provider() -> str:
    """LLM_PROVIDER resolved: anthropic_api | claude_cli | ollama | stub (see the module docstring)."""
    want = (os.environ.get("LLM_PROVIDER") or "auto").strip().lower()
    if want in PROVIDERS:
        return want
    if want != "auto":
        log.warning("LLM_PROVIDER=%r is not one of auto|%s; using auto", want, "|".join(PROVIDERS))
    if (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
        return "anthropic_api"
    if cli_path():
        return "claude_cli"
    if ollama_up():
        return "ollama"
    return "stub"


def stub_forced() -> bool:
    return os.environ.get("STUB_AGENTS", "").strip().lower() in ("1", "true", "yes")


def use_stub(client=None) -> bool:
    """True when the agents must return their stub output: STUB_AGENTS=1, or no client was given and
    the provider resolves to stub."""
    if stub_forced():
        return True
    if client is not None:
        return False
    return provider() == "stub"


def timeout_s(default: float = DEFAULT_TIMEOUT_S) -> float:
    """LLM_TIMEOUT_S, else `default` (90 s; ollama passes 300 s)."""
    try:
        return max(1.0, float(os.environ.get("LLM_TIMEOUT_S") or default))
    except ValueError:
        return default


# ---------------------------------------------------------------- images

def jpeg_bytes(path: Path) -> bytes:
    """The image as JPEG bytes, long side <= MAX_IMAGE_SIDE (re-encoded only when needed)."""
    from PIL import Image

    data = Path(path).read_bytes()
    im = Image.open(io.BytesIO(data))
    if max(im.size) > MAX_IMAGE_SIDE or im.format != "JPEG":
        im = im.convert("RGB")
        im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        data = buf.getvalue()
    return data


def image_block(path: Path) -> dict:
    """Base64 JPEG image content block for the Messages API."""
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(jpeg_bytes(path)).decode("ascii")}}


# ---------------------------------------------------------------- the call

def complete(*, system: str, text: str, schema: dict, effort: str = "low", max_tokens: int = 4000,
             image: Path | None = None, client=None, meta: dict | None = None,
             error: type[Exception] = LLMError, agent: str = "agent") -> str:
    """One structured-output request; returns the reply's JSON text (the agent validates it).

    image: a file (the Critic's contact sheet) shown to the model before the text.
    client: an anthropic.Anthropic (or a mock): forces anthropic_api with it.
    meta: gets attempts, provider, llm_seconds and (anthropic_api) input/output tokens.
    Raises `error` on a refusal, no text, or any CLI/ollama failure (after the LLM_FALLBACK=ollama retry).
    """
    meta = {} if meta is None else meta
    prov = "anthropic_api" if client is not None else provider()
    if prov == "stub":
        raise error(f"{agent}: LLM provider is stub (no ANTHROPIC_API_KEY, no `claude` on PATH, no ollama); "
                    "the agent should have used its stub output")
    meta["provider"] = prov
    meta.pop("llm_failure", None)   # set by THIS call only (timeout | start | exit)
    meta["attempts"] = meta.get("attempts", 0) + 1
    t0 = time.monotonic()
    try:
        if prov == "anthropic_api":
            return _anthropic(system, text, schema, effort, max_tokens, image, client, meta, error, agent)
        if prov == "ollama":
            return _ollama(system, text, schema, max_tokens, image, meta, error, agent)
        try:
            return _claude_cli(system, text, schema, effort, image, meta, error, agent)
        except error as first:
            if not fallback_ollama():
                raise
            log.warning("%s: claude_cli failed (%s); retrying this call through ollama (LLM_FALLBACK)", agent, first)
            meta.update(provider="ollama", fallback=True, fallback_from="claude_cli")
            meta["attempts"] += 1
            try:
                return _ollama(system, text, schema, max_tokens, image, meta, error, agent)
            except error as second:
                raise error(f"{first}; fallback to ollama failed too: {second}") from second
    finally:
        meta["llm_seconds"] = round(meta.get("llm_seconds", 0.0) + time.monotonic() - t0, 2)


def _client():
    import anthropic  # imported lazily so stub/CLI mode never needs the SDK credentials

    return anthropic.Anthropic()


def _anthropic(system, text, schema, effort, max_tokens, image, client, meta, error, agent) -> str:
    content: Any = [image_block(image), {"type": "text", "text": text}] if image is not None else text
    kwargs: dict[str, Any] = dict(
        model=model(),
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    c = client if client is not None else _client()
    if os.environ.get("CLAUDE_FALLBACKS", "1") != "0":
        resp = c.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
    else:
        resp = c.messages.create(**kwargs)
    usage = getattr(resp, "usage", None)
    if usage is not None:
        meta["input_tokens"] = meta.get("input_tokens", 0) + (getattr(usage, "input_tokens", 0) or 0)
        meta["output_tokens"] = meta.get("output_tokens", 0) + (getattr(usage, "output_tokens", 0) or 0)
    if resp.stop_reason == "refusal":
        details = getattr(resp, "stop_details", None)
        category = getattr(details, "category", None) if details else None
        raise error(f"Claude refused the {agent.capitalize()} request (category: {category})")
    out = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    if not out.strip():
        raise error(f"Claude returned no text (stop_reason: {resp.stop_reason})")
    return out


DENIED_TOOLS = ("Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Glob", "Grep", "Agent")


def read_rule(sheet: Path) -> str:
    """Permission rule allowing Read of exactly this one file. In Claude Code rules `//` starts an
    absolute filesystem path (`Read(//**/.env)` style), so /a/b.jpg -> Read(//a/b.jpg)."""
    return f"Read(/{Path(sheet).as_posix()})"


def cli_command(exe: str, system: str, schema: dict, effort: str, sheet: Path | None = None) -> list[str]:
    """argv for one `claude -p` call (prompt on stdin). Only flags of Claude Code 2.1.x.

    No image: no tools at all (--tools ""), single JSON result.
    Image: the Read tool only, allowed for the ONE attached file (read_rule), --restricted (file tools
    confined to the throwaway cwd), every other tool denied, stream-json so the Read turn is visible.
    Anything else that would ask for permission is denied (--permission-prompts none)."""
    cmd = [exe, "-p",
           "--output-format", "stream-json" if sheet is not None else "json",
           "--json-schema", json.dumps(schema, separators=(",", ":")),
           "--model", model(),
           "--effort", effort,
           "--system-prompt", system,
           "--tools", "Read" if sheet is not None else "",
           "--permission-prompts", "none",
           "--safe-mode",
           "--strict-mcp-config",
           "--disable-slash-commands",
           "--no-session-persistence"]
    if sheet is not None:
        cmd += ["--verbose",                       # stream-json in print mode needs it
                "--restricted",
                "--allowedTools", read_rule(sheet),
                "--disallowedTools", *DENIED_TOOLS]
    return cmd


# Variables a `claude -p` child may see. Everything else (FAL_KEY, ELEVENLABS_API_KEY, the parent
# Claude Code session vars, ...) stays out of the child process. ANTHROPIC_API_KEY and
# ANTHROPIC_AUTH_TOKEN are deliberately NOT here (T-036): a forced LLM_PROVIDER=claude_cli must
# always use the human's login (INR 0), never silently bill an API key the parent happens to hold.
ENV_ALLOW = ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
             "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
             "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
             "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS")


def cli_env() -> dict[str, str]:
    """Allowlisted environment for the child: identity, locale, Claude Code auth/config, proxy/CA."""
    return {k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith("LC_")}


def _sheet_reads(events: list[dict], sheet: Path) -> tuple[int, int]:
    """(successful Read calls of the sheet, all tool calls) from the stream-json events."""
    reads: dict[str, bool] = {}
    tool_calls = 0
    want = os.path.realpath(sheet)
    for ev in events:
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        for b in content:
            if not isinstance(b, dict):
                continue
            if ev.get("type") == "assistant" and b.get("type") == "tool_use":
                tool_calls += 1
                fp = (b.get("input") or {}).get("file_path")
                if b.get("name") == "Read" and isinstance(fp, str) and os.path.realpath(fp) == want:
                    reads[b.get("id")] = False
            elif ev.get("type") == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in reads:
                reads[b["tool_use_id"]] = not b.get("is_error")
    return sum(reads.values()), tool_calls


def _claude_cli(system, text, schema, effort, image, meta, error, agent) -> str:
    exe = cli_path()
    if not exe:
        raise error(f"{agent}: LLM_PROVIDER=claude_cli but `claude` is not on PATH")
    limit = timeout_s()
    with tempfile.TemporaryDirectory(prefix="nocap-llm-") as tmp:
        work = Path(tmp).resolve()
        prompt, sheet = text, None
        if image is not None:
            sheet = work / IMAGE_NAME
            sheet.write_bytes(jpeg_bytes(Path(image)))
            prompt = (f"First use the Read tool to look at the image file {sheet} (the contact sheet "
                      f"described below). Then answer with the JSON only.\n\n{text}")
        cmd = cli_command(exe, system, schema, effort, sheet)
        try:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=limit,
                                  cwd=work, env=cli_env())
        except subprocess.TimeoutExpired as e:
            meta["llm_failure"] = "timeout"   # T-043: the pipeline's circuit breaker reads this
            raise error(f"{agent}: claude_cli timed out after {limit:g} s (LLM_TIMEOUT_S)") from e
        except OSError as e:
            meta["llm_failure"] = "start"
            raise error(f"{agent}: claude_cli could not start: {e}") from e
        events = _cli_events(proc.stdout)
        reply = next((e for e in reversed(events) if e.get("type") == "result"), events[-1] if events else None)
        reads, tool_calls = _sheet_reads(events, sheet) if sheet is not None else (0, 0)
    if proc.returncode != 0:
        meta["llm_failure"] = "exit"
        detail = (reply or {}).get("result") or proc.stderr.strip() or proc.stdout.strip()
        _log_detail(agent, f"exited {proc.returncode}", detail)
        raise error(f"{agent}: claude_cli exited {proc.returncode} (details in the job log)")
    if reply is None:
        _log_detail(agent, "printed no JSON result", proc.stdout.strip())
        raise error(f"{agent}: claude_cli printed no JSON result (details in the job log)")
    usage = reply.get("usage") or {}
    meta["cli_usage"] = {k: usage.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens") if k in usage}
    meta["cli_reported_cost_usd"] = reply.get("total_cost_usd")   # informational: billed to the login, INR 0 here
    # T-065: the same numbers summed over every CLI call that shares this meta (an agent's retry reuses it);
    # the pipeline adds them up per step and per film as the "API-equivalent" shadow cost (cost.json)
    meta["llm_calls"] = meta.get("llm_calls", 0) + 1
    meta["tokens_in"] = meta.get("tokens_in", 0) + sum(int(usage.get(k) or 0) for k in (
        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    meta["tokens_out"] = meta.get("tokens_out", 0) + int(usage.get("output_tokens") or 0)
    meta["api_equivalent_usd"] = meta.get("api_equivalent_usd", 0.0) + float(reply.get("total_cost_usd") or 0.0)
    meta["cli_duration_ms"] = reply.get("duration_ms")
    meta["cli_num_turns"] = reply.get("num_turns")
    meta["cli_permission_denials"] = len(reply.get("permission_denials") or [])
    if sheet is not None:
        meta["cli_sheet_reads"] = meta.get("cli_sheet_reads", 0) + reads
        meta["cli_tool_calls"] = meta.get("cli_tool_calls", 0) + tool_calls
    if reply.get("stop_reason") == "refusal":
        raise error(f"Claude refused the {agent.capitalize()} request (claude_cli)")
    if reply.get("is_error") or reply.get("subtype", "success") != "success":
        _log_detail(agent, f"error result ({reply.get('subtype')})", reply.get("result"))
        raise error(f"{agent}: claude_cli error result ({_safe_subtype(reply.get('subtype'))}; details in the job log)")
    if sheet is not None and reads == 0:
        # a verdict on an image the model never opened is a blind guess: fail the step
        raise error(f"{agent}: claude_cli never Read the attached image (num_turns={reply.get('num_turns')}, "
                    f"tool calls={tool_calls}); a blind verdict is a failed step")
    structured = reply.get("structured_output")
    if isinstance(structured, (dict, list)):
        return json.dumps(structured, ensure_ascii=False)
    out = reply.get("result")
    if not isinstance(out, str) or not out.strip():
        raise error(f"{agent}: claude_cli returned no text")
    return _strip_fence(out)


def _log_detail(agent: str, what: str, detail: Any) -> None:
    """Raw CLI output goes to the log only (never into an exception message: those reach the dashboard)."""
    log.warning("%s: claude_cli %s: %s", agent, what, str(detail)[-400:])


def _safe_subtype(subtype: Any) -> str:
    """The CLI's result subtype (error_max_turns, ...) is a short token; anything else is not shown."""
    t = str(subtype or "")
    return t if t.replace("_", "").isalnum() and len(t) <= 40 else "unknown"


def _cli_events(stdout: str) -> list[dict]:
    """Every JSON object the CLI printed: one (json) or one per line (stream-json)."""
    s = (stdout or "").strip()
    if not s:
        return []
    try:
        obj = json.loads(s)
        return [obj] if isinstance(obj, dict) else []
    except json.JSONDecodeError:
        pass
    out = []
    for line in s.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _strip_fence(s: str) -> str:
    """```json ... ``` -> the JSON inside (a plain-text reply when no structured_output came back)."""
    t = s.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


# ---------------------------------------------------------------- ollama (T-041)

def flatten_schema(schema: Any) -> Any:
    """A copy of the schema for a local model's grammar: `anyOf: [X, null]` becomes X and the
    property leaves `required` (so it may be omitted). Only used with OLLAMA_FLATTEN=1."""
    if isinstance(schema, list):
        return [flatten_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: flatten_schema(v) for k, v in schema.items()}
    branches = out.get("anyOf") or out.get("oneOf")
    if isinstance(branches, list):
        kept = [b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")]
        if len(kept) == 1:
            rest = {k: v for k, v in out.items() if k not in ("anyOf", "oneOf")}
            out = {**kept[0], **rest}
        elif kept:
            out["anyOf" if "anyOf" in out else "oneOf"] = kept
    if isinstance(out.get("properties"), dict) and isinstance(schema.get("properties"), dict):
        nullable = {k for k, v in schema["properties"].items() if _nullable(v)}
        if isinstance(out.get("required"), list):
            out["required"] = [k for k in out["required"] if k not in nullable]
    return out


def _nullable(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    if node.get("type") == "null":
        return True
    return any(_nullable(b) for b in (node.get("anyOf") or []) + (node.get("oneOf") or []))


def ollama_request(system: str, text: str, schema: dict, max_tokens: int, image: Path | None = None) -> dict:
    """The /api/chat body for one call."""
    fmt = flatten_schema(schema) if os.environ.get("OLLAMA_FLATTEN", "").strip().lower() in ("1", "true", "yes") else schema
    user: dict[str, Any] = {
        "role": "user",
        "content": f"{text}\n\nReturn ONLY one JSON object that matches this JSON schema, no other text:\n"
                   + json.dumps(schema, separators=(",", ":")),
    }
    if image is not None:
        user["images"] = [base64.standard_b64encode(jpeg_bytes(Path(image))).decode("ascii")]
    return {
        "model": ollama_model(),
        "messages": [{"role": "system", "content": system}, user],
        "stream": False,
        "format": fmt,
        "think": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_ctx": OLLAMA_NUM_CTX, "num_predict": max(int(max_tokens), OLLAMA_MIN_PREDICT)},
    }


def _ollama(system, text, schema, max_tokens, image, meta, error, agent) -> str:
    url, limit = ollama_url(), timeout_s(OLLAMA_TIMEOUT_S)
    body = json.dumps(ollama_request(system, text, schema, max_tokens, image)).encode()
    req = urllib.request.Request(url + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    try:
        with _LOCAL_OPENER.open(req, timeout=limit) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[-400:] if hasattr(e, "read") else ""
        log.warning("%s: ollama HTTP %s: %s", agent, e.code, detail)
        hint = f"; pull it with `ollama pull {ollama_model()}`" if e.code == 404 else ""
        raise error(f"{agent}: ollama HTTP {e.code} (model {ollama_model()}{hint}; details in the job log)") from e
    except (TimeoutError, socket.timeout) as e:
        raise error(f"{agent}: ollama timed out after {limit:g} s (LLM_TIMEOUT_S)") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise error(f"{agent}: ollama timed out after {limit:g} s (LLM_TIMEOUT_S)") from e
        raise error(f"{agent}: ollama is not reachable at {url} ({type(e.reason).__name__}); "
                    "start it with `ollama serve`") from e
    except OSError as e:
        raise error(f"{agent}: ollama call failed: {type(e).__name__}") from e
    try:
        reply = json.loads(raw)
    except json.JSONDecodeError as e:
        log.warning("%s: ollama sent non-JSON: %s", agent, raw[-400:])
        raise error(f"{agent}: ollama sent a reply that is not JSON (details in the job log)") from e
    if not isinstance(reply, dict):
        raise error(f"{agent}: ollama sent an unexpected reply")
    if reply.get("error"):
        log.warning("%s: ollama error: %s", agent, str(reply["error"])[-400:])
        raise error(f"{agent}: ollama returned an error (details in the job log)")
    meta["ollama_model"] = reply.get("model") or ollama_model()
    meta["ollama_usage"] = {k: reply[k] for k in ("prompt_eval_count", "eval_count") if k in reply}
    msg = reply.get("message")
    out = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(out, str) or not out.strip():
        raise error(f"{agent}: ollama returned no text (done_reason: {reply.get('done_reason')})")
    return _strip_fence(out)
