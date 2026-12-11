"""studio.llm (T-034): provider selection and the claude_cli provider, against a FAKE `claude`
executable on PATH (a shell script that records its argv/stdin/cwd and prints a JSON result).
The real CLI is never reached: PATH holds only the fake bin dir and /usr/bin:/bin."""
import base64
import builtins
import json
import os
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import llm  # noqa: E402
from studio.agents import critic as critic_mod  # noqa: E402
from studio.agents import director, writer  # noqa: E402
from studio.agents.director import fixture_timeline, stub_plan  # noqa: E402
from studio.agents.writer import WriterError, write_script  # noqa: E402
from studio.schemas.api import api_schema  # noqa: E402
from studio.schemas.validate import validate  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
SCRIPT = json.loads((FIX / "script_valid.json").read_text())

FAKE_CLAUDE = r"""#!/bin/sh
# Fake `claude` for tests. FAKE_LOG = dir for records, FAKE_MODE = ok | text | invalid_once | exit |
# sleep | error_result | refusal, FAKE_PAYLOAD = file with the structured_output JSON.
# With an attached image (contact_sheet.jpg in the cwd) FAKE_READ = yes (default: a successful Read
# turn of the sheet is streamed first) | no (no tool turn) | error (the Read fails) | other (reads
# another file).
PATH=/usr/bin:/bin
. "$(dirname "$0")/fake.env"     # config from a file: the child env is an allowlist (no FAKE_* vars)
n=$(cat "$FAKE_LOG/count" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$FAKE_LOG/count"
d="$FAKE_LOG/call$n"; mkdir -p "$d"
printf '%s\0' "$@" > "$d/argv"
cat > "$d/stdin"
pwd -P > "$d/cwd"
ls -A > "$d/ls"
for f in *.jpg; do [ -f "$f" ] && cp "$f" "$d/$f"; done
env > "$d/env"
sheet="$(pwd -P)/contact_sheet.jpg"
if [ -f "$sheet" ] && [ "$FAKE_MODE" = ok ]; then
  case "${FAKE_READ:-yes}" in
    yes) fp="$sheet"; err=false ;;
    error) fp="$sheet"; err=true ;;
    other) fp="/etc/hosts"; err=false ;;
    *) fp="" ;;
  esac
  if [ -n "$fp" ]; then
    printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"tu1","name":"Read","input":{"file_path":"%s"}}]}}\n' "$fp"
    printf '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu1","is_error":%s,"content":"image"}]}}\n' "$err"
  fi
fi
ok() { printf '{"type":"result","subtype":"success","is_error":false,"duration_ms":1234,"total_cost_usd":0.0123,"num_turns":2,"permission_denials":[],"usage":{"input_tokens":11,"output_tokens":22},"result":"","structured_output":%s}\n' "$(cat "$FAKE_PAYLOAD")"; }
case "$FAKE_MODE" in
  ok) ok ;;
  text) printf '{"type":"result","subtype":"success","is_error":false,"result":"{not json"}\n' ;;
  invalid_once) if [ "$n" = 1 ]; then printf '{"type":"result","subtype":"success","is_error":false,"result":"oops, no json"}\n'; else ok; fi ;;
  exit) echo "Error: not logged in" >&2; exit 3 ;;
  sleep) sleep 5; ok ;;
  error_result) printf '{"type":"result","subtype":"error_max_turns","is_error":true,"result":"ran out of turns"}\n' ;;
  refusal) printf '{"type":"result","subtype":"success","is_error":false,"stop_reason":"refusal","result":""}\n' ;;
esac
"""


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for k in ("STUB_AGENTS", "CLAUDE_MODEL", "CLAUDE_FALLBACKS", "ANTHROPIC_API_KEY", "LLM_PROVIDER",
              "LLM_TIMEOUT_S", "CLAUDE_CLI", "SEED_FLAW_SHOT", "LLM_FALLBACK", "OLLAMA_MODEL", "OLLAMA_FLATTEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")   # nothing listens: a real local Ollama never leaks in
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(FAKE_CLAUDE)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    log = tmp_path / "log"
    log.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    CFG.update(file=bin_dir / "fake.env", vals={})
    fake_set("FAKE_LOG", log)
    fake_set("FAKE_MODE", "ok")
    payload(tmp_path, SCRIPT)
    return log


CFG: dict = {}


def fake_set(key, value):
    """Configure the fake claude (it sources bin/fake.env)."""
    CFG["vals"][key] = str(value)
    CFG["file"].write_text("".join(f"{k}='{v}'\n" for k, v in CFG["vals"].items()))


def payload(tmp_path, obj):
    p = tmp_path / "payload.json"
    p.write_text(json.dumps(obj))
    fake_set("FAKE_PAYLOAD", p)


def calls(log):
    out = []
    for d in sorted(log.glob("call*"), key=lambda p: int(p.name[4:])):
        out.append({"argv": (d / "argv").read_text().split("\0")[:-1], "stdin": (d / "stdin").read_text(),
                    "cwd": (d / "cwd").read_text().strip(), "ls": (d / "ls").read_text().split(),
                    "env": dict(ln.split("=", 1) for ln in (d / "env").read_text().splitlines() if "=" in ln),
                    "dir": d})
    return out


def flag(argv, name):
    return argv[argv.index(name) + 1]


# ---------------------------------------------------------------- provider selection

def test_auto_selection_order(tmp_path, monkeypatch):
    assert llm.provider() == "claude_cli"                    # no key, fake claude on PATH
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert llm.provider() == "anthropic_api"                 # a key wins
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert llm.provider() == "stub" and llm.use_stub() is True
    assert llm.use_stub(client=object()) is False           # a given client is always used


@pytest.mark.parametrize("value,want", [("anthropic_api", "anthropic_api"), ("claude_cli", "claude_cli"),
                                        ("stub", "stub"), ("AUTO", "claude_cli"), (" Claude_CLI ", "claude_cli")])
def test_explicit_provider(monkeypatch, value, want):
    monkeypatch.setenv("LLM_PROVIDER", value)
    assert llm.provider() == want


def test_unknown_provider_warns_and_uses_auto(monkeypatch, caplog):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with caplog.at_level("WARNING", logger="studio.llm"):
        assert llm.provider() == "claude_cli"
    assert "openai" in caplog.text


def test_stub_agents_forces_stub(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    assert llm.use_stub() and llm.use_stub(client=object())
    assert write_script("anything") == SCRIPT


def test_provider_stub_makes_agents_use_their_stubs(tmp_path, monkeypatch, env):
    monkeypatch.setenv("LLM_PROVIDER", "stub")
    meta = {}
    assert write_script("How does UPI work?", meta=meta) == SCRIPT and meta["provider"] == "stub"
    out = director.direct_film(SCRIPT, fixture_timeline(SCRIPT))
    validate("shots", out)
    assert calls(env) == []                                  # the CLI was never run
    with pytest.raises(llm.LLMError, match="provider is stub"):
        llm.complete(system="s", text="t", schema={}, meta={})


# ---------------------------------------------------------------- claude_cli call

def test_cli_call_shape_flags_tempdir_and_result(env):
    meta = {}
    schema = api_schema("script")
    out = llm.complete(system="You are the Writer.", text="Prompt: chai", schema=schema, effort="low",
                       meta=meta, error=WriterError, agent="writer")
    assert json.loads(out) == SCRIPT
    (c,) = calls(env)
    argv = c["argv"]
    assert argv[0] == "-p" and flag(argv, "--output-format") == "json"
    assert json.loads(flag(argv, "--json-schema")) == schema
    assert flag(argv, "--model") == "claude-sonnet-5-5" and flag(argv, "--effort") == "low"
    assert flag(argv, "--system-prompt") == "You are the Writer."
    assert flag(argv, "--tools") == "" and "--allowedTools" not in argv          # no tools at all
    assert flag(argv, "--permission-prompts") == "none"
    for f in ("--no-session-persistence", "--disable-slash-commands", "--safe-mode", "--strict-mcp-config"):
        assert f in argv
    assert c["stdin"] == "Prompt: chai"                       # the prompt goes on stdin, not argv
    # a throwaway EMPTY directory, not the repo, removed afterwards
    assert c["ls"] == [] and "nocap-llm-" in c["cwd"] and not Path(c["cwd"]).exists()
    assert not c["cwd"].startswith(str(ROOT))
    assert meta["provider"] == "claude_cli" and meta["attempts"] == 1 and meta["llm_seconds"] >= 0
    assert "input_tokens" not in meta                        # INR 0: no token cost is computed
    assert meta["cli_usage"] == {"input_tokens": 11, "output_tokens": 22}


def test_cli_model_override_and_env_allowlist(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_MODEL", "claude-opus-5-5")
    for k, v in {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "FAL_KEY": "fal-secret",
                 "ELEVENLABS_API_KEY": "el-secret", "BUDGET_INR": "500", "CLAUDE_CONFIG_DIR": "/tmp/cfg",
                 "CLAUDE_CODE_OAUTH_TOKEN": "tok", "LC_ALL": "en_US.UTF-8", "HOME": "/Users/x"}.items():
        monkeypatch.setenv(k, v)
    llm.complete(system="s", text="t", schema=api_schema("script"), meta={})
    (c,) = calls(env)
    assert flag(c["argv"], "--model") == "claude-opus-5-5"
    child = {k: v for k, v in c["env"].items() if k not in ("PWD", "SHLVL", "_", "OLDPWD")}  # set by sh itself
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "FAL_KEY", "ELEVENLABS_API_KEY", "BUDGET_INR", "FAKE_LOG",
              "AUTEUR_CACHE_DIR"):
        assert k not in child
    assert child["CLAUDE_CONFIG_DIR"] == "/tmp/cfg" and child["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    assert child["HOME"] == "/Users/x" and child["LC_ALL"] == "en_US.UTF-8"
    assert set(llm.cli_env()) <= set(llm.ENV_ALLOW) | {k for k in llm.cli_env() if k.startswith("LC_")}


def test_cli_image_is_copied_and_only_read_is_allowed(env, tmp_path):
    big = tmp_path / "sheet.png"
    Image.new("RGB", (2400, 1200), (40, 90, 160)).save(big)
    llm.complete(system="s", text="judge it", schema=api_schema("verdict"), effort="medium",
                 image=big, meta={}, error=critic_mod.CriticError, agent="critic")
    (c,) = calls(env)
    sheet = Path(c["cwd"]) / "contact_sheet.jpg"
    argv = c["argv"]
    assert flag(argv, "--tools") == "Read"
    # Read is allowed for the ONE attached file only (absolute-path rule), never bare "Read"
    assert flag(argv, "--allowedTools") == f"Read(/{sheet})" and flag(argv, "--allowedTools").startswith("Read(//")
    assert "--restricted" in argv and flag(argv, "--permission-prompts") == "none"
    denied = argv[argv.index("--disallowedTools") + 1:]
    for t in ("Bash", "Edit", "Write", "WebFetch", "WebSearch"):
        assert t in denied
    assert flag(argv, "--output-format") == "stream-json" and "--verbose" in argv
    assert c["ls"] == ["contact_sheet.jpg"]                  # the only file in the temp dir
    assert str(sheet) in c["stdin"] and c["stdin"].index("Read") < c["stdin"].index("judge it")
    with Image.open(c["dir"] / "contact_sheet.jpg") as im:
        assert im.format == "JPEG" and max(im.size) <= 1600


def test_cli_plain_text_result_with_fence_is_unwrapped(env, monkeypatch, tmp_path):
    fake = tmp_path / "bin" / "claude"
    fake.write_text("#!/bin/sh\ncat >/dev/null\nprintf '%s\\n' '{\"type\":\"result\",\"subtype\":\"success\","
                    "\"is_error\":false,\"result\":\"```json\\n{\\\"a\\\": 1}\\n```\"}'\n")
    assert json.loads(llm.complete(system="s", text="t", schema={}, meta={})) == {"a": 1}


# ---------------------------------------------------------------- failed steps

def test_writer_end_to_end_via_cli_no_client(env):
    meta = {}
    out = write_script("How does UPI work?", target_seconds=60, language="en", meta=meta)
    assert out == SCRIPT
    assert meta["provider"] == "claude_cli" and meta["cost_usd"] == 0.0 and meta["seconds"] >= 0
    assert meta["attempts"] == 1 and meta["cached"] is False
    meta2 = {}
    assert write_script("How does UPI work?", target_seconds=60, language="en", meta=meta2) == SCRIPT
    assert meta2["cached"] is True and len(calls(env)) == 1  # the cache still sits in front of the CLI


def test_invalid_json_retries_once_then_fails_the_step(env, monkeypatch):
    fake_set("FAKE_MODE", "text")
    with pytest.raises(WriterError, match="invalid after one retry"):
        write_script("How does UPI work?", meta={})
    cs = calls(env)
    assert len(cs) == 2 and "It was rejected" in cs[1]["stdin"] and "not valid JSON" in cs[1]["stdin"]


def test_invalid_once_then_valid_passes(env, monkeypatch):
    fake_set("FAKE_MODE", "invalid_once")
    meta = {}
    assert write_script("How does UPI work?", meta=meta) == SCRIPT
    assert meta["attempts"] == 2 and len(calls(env)) == 2


def test_nonzero_exit_is_a_failed_step(env, monkeypatch):
    fake_set("FAKE_MODE", "exit")
    with pytest.raises(WriterError, match="exited 3") as ei:
        write_script("How does UPI work?")
    assert "not logged in" not in str(ei.value)             # T-036: raw CLI output stays out of the message
    assert len(calls(env)) == 1                              # no retry on a CLI failure


def test_timeout_is_a_failed_step(env, monkeypatch):
    fake_set("FAKE_MODE", "sleep")
    monkeypatch.setenv("LLM_TIMEOUT_S", "1")
    with pytest.raises(director.DirectorError, match="timed out after 1 s"):
        llm.complete(system="s", text="t", schema={}, meta={}, error=director.DirectorError, agent="director")


@pytest.mark.parametrize("mode,needle", [("error_result", "error_max_turns"), ("refusal", "refused")])
def test_error_result_and_refusal_are_failed_steps(env, monkeypatch, mode, needle):
    fake_set("FAKE_MODE", mode)
    with pytest.raises(WriterError, match=needle):
        write_script("How does UPI work?")


LEAK = "SECRET-LEAK-" + "x" * 500


def test_t036_raw_cli_output_never_reaches_the_error_message_only_the_log(env, caplog):
    """Every CLI failure shape: the exception is short and fixed, the detail goes to the logger."""
    shapes = {"exit": ("exited 3", "not logged in"), "error_result": ("error_max_turns", "ran out of turns")}
    for mode, (shown, hidden) in shapes.items():
        fake_set("FAKE_MODE", mode)
        caplog.clear()
        with caplog.at_level("WARNING", logger="studio.llm"):
            with pytest.raises(critic_mod.CriticError) as ei:
                llm.complete(system="s", text="t", schema={}, meta={}, error=critic_mod.CriticError, agent="critic")
        msg = str(ei.value)
        assert shown in msg and hidden not in msg and len(msg) < 120, msg
        assert hidden in caplog.text                          # the detail is logged, not lost


def test_t036_long_stderr_and_stdout_are_not_in_the_message(env, tmp_path, caplog, monkeypatch):
    exe = tmp_path / "bin" / "claude"
    exe.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{LEAK}' >&2\necho '{LEAK}'\nexit 7\n")
    with caplog.at_level("WARNING", logger="studio.llm"):
        with pytest.raises(critic_mod.CriticError) as ei:
            llm.complete(system="s", text="t", schema={}, meta={}, error=critic_mod.CriticError, agent="critic")
    assert "SECRET-LEAK" not in str(ei.value) and "exited 7" in str(ei.value)
    assert "xxxxxxxx" in caplog.text and len(caplog.text) < 700       # tail only (<= 400 chars), not the whole output
    exe.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{LEAK}'\n")   # exit 0 but not JSON
    with pytest.raises(critic_mod.CriticError) as ei:
        llm.complete(system="s", text="t", schema={}, meta={}, error=critic_mod.CriticError, agent="critic")
    assert "SECRET-LEAK" not in str(ei.value) and len(str(ei.value)) < 120


def test_t036_odd_error_subtype_is_not_echoed():
    assert llm._safe_subtype("error_max_turns") == "error_max_turns"
    assert llm._safe_subtype("a" * 100) == "unknown" and llm._safe_subtype("x; rm -rf") == "unknown"
    assert llm._safe_subtype(None) == "unknown"


def test_t036_api_keys_never_reach_the_cli_child(env, monkeypatch):
    """A forced claude_cli always uses the login: the parent's API key / auth token are dropped."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-pass")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-must-not-pass")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "login-token")
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    assert "ANTHROPIC_API_KEY" not in llm.ENV_ALLOW and "ANTHROPIC_AUTH_TOKEN" not in llm.ENV_ALLOW
    assert "ANTHROPIC_API_KEY" not in llm.cli_env() and "ANTHROPIC_AUTH_TOKEN" not in llm.cli_env()
    meta = {}
    llm.complete(system="s", text="t", schema=api_schema("script"), meta=meta)
    (c,) = calls(env)
    assert "ANTHROPIC_API_KEY" not in c["env"] and "ANTHROPIC_AUTH_TOKEN" not in c["env"]
    assert c["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "login-token"
    assert meta["provider"] == "claude_cli" and meta.get("cost_usd", 0.0) == 0.0


def test_missing_cli_is_a_failed_step(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(WriterError, match="not on PATH"):
        write_script("How does UPI work?")


def test_timeout_env_parsing(monkeypatch):
    assert llm.timeout_s() == 90.0
    monkeypatch.setenv("LLM_TIMEOUT_S", "30")
    assert llm.timeout_s() == 30.0
    monkeypatch.setenv("LLM_TIMEOUT_S", "x")
    assert llm.timeout_s() == 90.0


# ---------------------------------------------------------------- Director and Critic through the CLI

def test_director_via_cli(env, tmp_path):
    engines = director.allowed_engines("draft", director.DEFAULT_KITS)
    payload(tmp_path, stub_plan(SCRIPT, engines, list(director.DEFAULT_KITS)))
    meta = {}
    out = director.direct_film(SCRIPT, fixture_timeline(SCRIPT), meta=meta)
    validate("shots", out)
    (c,) = calls(env)
    assert json.loads(flag(c["argv"], "--json-schema")) == api_schema("shots")
    assert meta["provider"] == "claude_cli" and meta["cost_usd"] == 0.0


def test_critic_via_cli_passes_the_sheet(env, tmp_path):
    from tests.test_critic_loop import CLEAN_QC, make_spec, verdict  # noqa: E402

    sheet = tmp_path / "sheet.jpg"
    Image.new("RGB", (360, 640), (90, 90, 90)).save(sheet, "JPEG")
    payload(tmp_path, verdict())
    meta = {}
    v, reasons = critic_mod.critique(make_spec()["shots"][0], "It's 11:48.", sheet, CLEAN_QC, meta=meta)
    assert v == verdict() and reasons == []
    (c,) = calls(env)
    assert flag(c["argv"], "--tools") == "Read" and json.loads(flag(c["argv"], "--json-schema")) == api_schema("verdict")
    assert flag(c["argv"], "--effort") == "medium" and "shot_id: 1" in c["stdin"]
    assert (c["dir"] / "contact_sheet.jpg").read_bytes() == sheet.read_bytes()   # already a small JPEG
    assert meta["provider"] == "claude_cli" and meta["cost_usd"] == 0.0


def test_critic_cli_failure_raises_critic_error(env, monkeypatch, tmp_path):
    from tests.test_critic_loop import CLEAN_QC, make_spec  # noqa: E402

    fake_set("FAKE_MODE", "exit")
    sheet = tmp_path / "sheet.jpg"
    Image.new("RGB", (36, 64)).save(sheet, "JPEG")
    with pytest.raises(critic_mod.CriticError, match="exited 3"):   # the loop turns this into the QC-only verdict
        critic_mod.critique(make_spec()["shots"][0], "x", sheet, CLEAN_QC)


# ---------------------------------------------------------------- .env is never read

def test_nothing_reads_dotenv(env, tmp_path, monkeypatch):
    work = tmp_path / "project"
    work.mkdir()
    (work / ".env").write_text("ANTHROPIC_API_KEY=sk-must-not-be-read\nLLM_PROVIDER=anthropic_api\n")
    monkeypatch.chdir(work)
    touched = []
    real_open, real_read_text, real_read_bytes = builtins.open, Path.read_text, Path.read_bytes

    def spy_open(file, *a, **kw):
        if Path(str(file)).name == ".env":
            touched.append(str(file))
        return real_open(file, *a, **kw)

    def spy(real):
        def f(self, *a, **kw):
            if self.name == ".env":
                touched.append(str(self))
            return real(self, *a, **kw)
        return f

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(Path, "read_text", spy(real_read_text))
    monkeypatch.setattr(Path, "read_bytes", spy(real_read_bytes))
    assert llm.provider() == "claude_cli"                    # the .env key/provider were not loaded
    assert write_script("How does UPI work?", meta={}) == SCRIPT
    assert touched == []
    (c,) = calls(env)
    assert ".env" not in c["ls"] and "ANTHROPIC_API_KEY" not in c["env"]
    assert writer._stub() is False


# ---------------------------------------------------------------- the Critic must actually look (review r1)

@pytest.mark.parametrize("read,ok", [("yes", True), ("no", False), ("error", False), ("other", False)])
def test_image_needs_a_successful_read_turn_of_the_sheet(env, tmp_path, read, ok):
    from tests.test_critic_loop import CLEAN_QC, make_spec, verdict  # noqa: E402

    fake_set("FAKE_READ", read)
    sheet = tmp_path / "sheet.jpg"
    Image.new("RGB", (36, 64)).save(sheet, "JPEG")
    payload(tmp_path, verdict())
    meta = {}
    if ok:
        v, _ = critic_mod.critique(make_spec()["shots"][0], "x", sheet, CLEAN_QC, meta=meta)
        assert v == verdict()
        assert meta["cli_sheet_reads"] == 1 and meta["cli_tool_calls"] == 1 and meta["cli_num_turns"] == 2
    else:
        with pytest.raises(critic_mod.CriticError, match="never Read the attached image"):
            critic_mod.critique(make_spec()["shots"][0], "x", sheet, CLEAN_QC, meta=meta)
        assert meta["cli_sheet_reads"] == 0
        assert len(calls(env)) == 1                          # a blind verdict is not retried


def test_blind_critic_in_the_loop_falls_back_to_qc_only(env, tmp_path, monkeypatch):
    from tests.test_critic_loop import SCRIPT as LINES, FakeRenderer, make_spec, verdict  # noqa: E402
    from studio.agents import loop, scene_builder as sb  # noqa: E402

    monkeypatch.setattr(sb, "kit_props", lambda kit: ("figure", "phone", "laptop", "mug"))
    fake_set("FAKE_READ", "no")
    payload(tmp_path, verdict())
    events = []
    res = loop.run_critic_loop(make_spec(), LINES, tmp_path / "film", emit=events.append, renderer=FakeRenderer(),
                               seed_flaw_shot=None)
    for r in res["report"]:
        assert all(a["critic_fallback"]["error"] == "CriticError" for a in r["attempts"])
        assert "never Read" in r["attempts"][0]["critic_fallback"]["message"]


def test_text_only_calls_have_no_read_rule(env):
    llm.complete(system="s", text="t", schema={}, meta={})
    (c,) = calls(env)
    assert "--allowedTools" not in c["argv"] and "--restricted" not in c["argv"]
    assert flag(c["argv"], "--output-format") == "json" and flag(c["argv"], "--tools") == ""


# ---------------------------------------------------------------- ollama (T-041), against a FAKE local server

class FakeOllama:
    """A tiny HTTP server on a random port. mode: ok | empty | http500 | http404 | errorbody | notjson |
    fence | slow. Records every request as (method, path, parsed body)."""

    def __init__(self, reply=None):
        self.mode, self.reply, self.requests = "ok", reply, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, raw=None):
                data = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.requests.append(("GET", self.path, None))
                self._send(200, {"models": []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(("POST", self.path, body))
                m = outer.mode
                if m == "http500":
                    return self._send(500, {"error": "model runner crashed: secret-detail"})
                if m == "http404":
                    return self._send(404, {"error": "model 'gemma4:12b' not found"})
                if m == "errorbody":
                    return self._send(200, {"error": "something broke"})
                if m == "notjson":
                    return self._send(200, raw=b"<html>proxy</html>")
                if m == "slow":
                    time.sleep(3)
                content = {"empty": "", "fence": "```json\n" + json.dumps(outer.reply) + "\n```"}.get(m, json.dumps(outer.reply))
                self._send(200, {"model": body["model"], "message": {"role": "assistant", "content": content},
                                 "done": True, "done_reason": "stop", "prompt_eval_count": 7, "eval_count": 9})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def posts(self):
        return [r for r in self.requests if r[0] == "POST"]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def ollama(monkeypatch):
    srv = FakeOllama(SCRIPT)
    monkeypatch.setenv("OLLAMA_URL", srv.url)
    yield srv
    srv.close()


def test_ollama_request_shape_and_result(ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    meta = {}
    schema = api_schema("script")
    out = llm.complete(system="You are the Writer.", text="Prompt: chai", schema=schema, max_tokens=4000,
                       meta=meta, error=WriterError, agent="writer")
    assert json.loads(out) == SCRIPT
    ((method, path, body),) = ollama.posts()
    assert (method, path) == ("POST", "/api/chat")
    assert body["model"] == "gemma4:12b" and body["stream"] is False and body["think"] is False
    assert body["format"] == schema and body["keep_alive"] == "30m"
    assert body["options"] == {"temperature": 0, "num_ctx": 16384, "num_predict": 6000}
    sysm, user = body["messages"]
    assert sysm == {"role": "system", "content": "You are the Writer."}
    assert user["role"] == "user" and user["content"].startswith("Prompt: chai")
    assert json.dumps(schema, separators=(",", ":")) in user["content"]       # schema repeated in the prompt
    assert "images" not in user
    assert meta["provider"] == "ollama" and meta["attempts"] == 1 and "fallback" not in meta
    assert meta["ollama_usage"] == {"prompt_eval_count": 7, "eval_count": 9} and "input_tokens" not in meta


def test_ollama_model_url_and_num_predict_overrides(ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma3:12b")
    monkeypatch.setenv("OLLAMA_URL", ollama.url + "/")        # trailing slash tolerated
    llm.complete(system="s", text="t", schema={"type": "object"}, max_tokens=9000)
    (_, _, body), = ollama.posts()
    assert body["model"] == "gemma3:12b" and body["options"]["num_predict"] == 9000


def test_ollama_image_goes_base64_in_messages_images(ollama, monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    sheet = tmp_path / "sheet.png"
    Image.new("RGB", (3000, 1200), (200, 30, 30)).save(sheet)           # PNG, too wide: re-encoded as JPEG <= 1600
    llm.complete(system="s", text="Judge this", schema={"type": "object"}, image=sheet, meta={})
    (_, _, body), = ollama.posts()
    user = body["messages"][1]
    (b64,) = user["images"]
    raw = base64.b64decode(b64)
    assert raw[:2] == b"\xff\xd8"                                       # JPEG magic
    assert raw == llm.jpeg_bytes(sheet)                                 # the existing downsizing
    import io
    assert max(Image.open(io.BytesIO(raw)).size) <= llm.MAX_IMAGE_SIDE


def test_ollama_fenced_reply_is_unwrapped(ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    ollama.mode = "fence"
    assert json.loads(llm.complete(system="s", text="t", schema={})) == SCRIPT


def test_ollama_empty_content_is_a_failed_step(ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    ollama.mode = "empty"
    with pytest.raises(WriterError, match="ollama returned no text"):
        llm.complete(system="s", text="t", schema={}, error=WriterError, agent="writer")


@pytest.mark.parametrize("mode,needle", [("http500", "ollama HTTP 500"), ("http404", "ollama pull gemma4:12b"),
                                         ("errorbody", "ollama returned an error"), ("notjson", "not JSON")])
def test_ollama_http_and_body_errors_are_short_and_leak_nothing(ollama, monkeypatch, caplog, mode, needle):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    ollama.mode = mode
    with caplog.at_level("WARNING", logger="studio.llm"):
        with pytest.raises(llm.LLMError, match=needle) as ei:
            llm.complete(system="s", text="t", schema={})
    assert "secret-detail" not in str(ei.value)
    if mode == "http500":
        assert "secret-detail" in caplog.text                              # raw detail goes to the log only


def test_ollama_connection_refused(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")                           # OLLAMA_URL -> 127.0.0.1:9, closed
    meta = {}
    with pytest.raises(WriterError, match="ollama is not reachable at http://127.0.0.1:9"):
        llm.complete(system="s", text="t", schema={}, meta=meta, error=WriterError, agent="writer")
    assert meta["provider"] == "ollama"


def test_ollama_timeout_default_and_override(ollama, monkeypatch):
    assert llm.timeout_s() == 90 and llm.timeout_s(llm.OLLAMA_TIMEOUT_S) == 300
    monkeypatch.setenv("LLM_TIMEOUT_S", "1")
    assert llm.timeout_s(llm.OLLAMA_TIMEOUT_S) == 1
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    ollama.mode = "slow"
    with pytest.raises(llm.LLMError, match="timed out after 1 s"):
        llm.complete(system="s", text="t", schema={})


def test_auto_picks_ollama_after_claude_before_stub(ollama, tmp_path, monkeypatch):
    assert llm.provider() == "claude_cli"                       # claude on PATH wins over a live ollama
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert llm.provider() == "anthropic_api"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert llm.provider() == "ollama" and llm.use_stub() is False
    assert ("GET", "/api/tags", None) in ollama.requests
    ollama.close()                                              # server gone -> stub again
    assert llm.provider() == "stub" and llm.use_stub() is True


def test_ollama_probe_is_fast_when_nothing_listens():
    t0 = time.monotonic()
    assert llm.ollama_up() is False
    assert time.monotonic() - t0 < 1


def test_writer_end_to_end_through_ollama(ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    meta = {}
    out = write_script("How does UPI work?", meta=meta)
    validate("script", out)
    assert meta["provider"] == "ollama" and len(ollama.posts()) == 1


# ---- LLM_FALLBACK=ollama

def test_fallback_retries_a_failed_claude_cli_call_through_ollama(env, ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("LLM_FALLBACK", "ollama")
    fake_set("FAKE_MODE", "exit")                                # "usage limit"-style non-zero exit
    meta = {}
    out = llm.complete(system="s", text="t", schema=api_schema("script"), meta=meta, error=WriterError, agent="writer")
    assert json.loads(out) == SCRIPT
    assert len(calls(env)) == 1 and len(ollama.posts()) == 1
    assert meta["provider"] == "ollama" and meta["fallback"] is True and meta["fallback_from"] == "claude_cli"
    assert meta["attempts"] == 2


def test_fallback_covers_timeout_and_refusal(env, ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("LLM_FALLBACK", "ollama")
    monkeypatch.setenv("LLM_TIMEOUT_S", "1")
    fake_set("FAKE_MODE", "sleep")
    m1 = {}
    llm.complete(system="s", text="t", schema={}, meta=m1)
    fake_set("FAKE_MODE", "error_result")
    m2 = {}
    llm.complete(system="s", text="t", schema={}, meta=m2)
    assert m1["fallback"] and m2["fallback"] and len(ollama.posts()) == 2


def test_fallback_keeps_the_image(env, ollama, monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("LLM_FALLBACK", "ollama")
    fake_set("FAKE_MODE", "exit")
    sheet = tmp_path / "s.jpg"
    Image.new("RGB", (200, 100), "red").save(sheet)
    llm.complete(system="s", text="t", schema={}, image=sheet, meta={})
    assert len(ollama.posts()[0][2]["messages"][1]["images"]) == 1


def test_no_fallback_without_the_setting_or_when_claude_works(env, ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    fake_set("FAKE_MODE", "exit")
    with pytest.raises(llm.LLMError, match="claude_cli exited 3"):
        llm.complete(system="s", text="t", schema={}, meta={})     # LLM_FALLBACK unset
    monkeypatch.setenv("LLM_FALLBACK", "ollama")
    fake_set("FAKE_MODE", "ok")
    meta = {}
    llm.complete(system="s", text="t", schema={}, meta=meta)
    assert meta["provider"] == "claude_cli" and "fallback" not in meta and ollama.posts() == []


def test_fallback_that_also_fails_reports_both(env, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("LLM_FALLBACK", "ollama")                   # OLLAMA_URL is closed
    fake_set("FAKE_MODE", "exit")
    with pytest.raises(WriterError) as ei:
        llm.complete(system="s", text="t", schema={}, error=WriterError, agent="writer")
    msg = str(ei.value)
    assert "claude_cli exited 3" in msg and "fallback to ollama failed too" in msg and "not reachable" in msg


def test_fallback_applies_to_the_agents_through_complete(env, ollama, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
    monkeypatch.setenv("LLM_FALLBACK", "ollama")
    fake_set("FAKE_MODE", "exit")
    meta = {}
    out = write_script("How does UPI work?", meta=meta)
    validate("script", out)
    assert meta["provider"] == "ollama" and meta["fallback"] is True


def test_flatten_schema_drops_null_branches(monkeypatch, ollama):
    sch = {"type": "object", "required": ["a", "b"], "properties": {
        "a": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "x"},
        "b": {"type": "array", "items": {"type": "object", "required": ["c"],
                                         "properties": {"c": {"anyOf": [{"type": "integer"}, {"type": "null"}]}}}}}}
    flat = llm.flatten_schema(sch)
    assert flat["required"] == ["b"] and flat["properties"]["a"] == {"type": "string", "description": "x"}
    assert flat["properties"]["b"]["items"]["required"] == [] and flat["properties"]["b"]["items"]["properties"]["c"] == {"type": "integer"}
    assert sch["required"] == ["a", "b"]                          # input untouched
    # default: the schema goes as is; OLLAMA_FLATTEN=1: flattened
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    llm.complete(system="s", text="t", schema=sch)
    monkeypatch.setenv("OLLAMA_FLATTEN", "1")
    llm.complete(system="s", text="t", schema=sch)
    assert ollama.posts()[0][2]["format"] == sch and ollama.posts()[1][2]["format"] == flat
    for name in ("script", "shots", "verdict"):                  # real schemas: no null branch is left
        assert '"type": "null"' not in json.dumps(llm.flatten_schema(api_schema(name))), name
