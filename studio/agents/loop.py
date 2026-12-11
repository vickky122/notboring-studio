"""Critic loop: QC-render every shot (start/mid/end only), Critic verdict, fix + re-render rejects.

    from studio.agents.loop import run_critic_loop
    result = run_critic_loop(shots, script, film_dir, tier="draft", emit=print)
    result["shots"]          # final shots.json (best attempt of every shot), validated
    result["flagged_shots"]  # ids that never passed (best attempt shipped, flagged=true)

Per round: every pending shot attempt is rendered in ONE runner call per kit (scene_builder.render_attempts),
then per shot: numeric QC (studio/render/qc.py) -> contact sheet (sheet.make_sheet) -> Critic
(critic.critique, run concurrently, CRITIC_WORKERS, default 4). A reject goes back to the Scene builder,
which changes ONE parameter per the fix_note (scene_builder.apply_fix); the new shot is merged into the
spec and re-validated (merge_shot), then re-rendered next round. Cap: CRITIC_MAX_RETRIES retries per
shot (default 2; at most 2 because verdict.attempt <= 3). A shot stops retrying EARLIER when a fix
cannot help (T-037, no_fix_reason): the fix_note maps to no change this kit can make (nothing applicable, a
value already clamped, or only the blind default would run), or the fixed shot equals an already-rendered one
(hide X then show X). The SAME directive twice in a row for one shot is not applied again (T-066,
scene_builder.apply_fix): the camera preset switches, and on the last retry of a shot whose camera was
already switched the shot becomes a kinetic card with its headline; a dolly / pan on a pushin shot switches to a
static preset and applies the offset. The attempt record's change says what was done (escalation, swamped, reason). That attempt is final, flagged with the reason "no applicable fix: ..." (attempt record
stop_reason, report flag_reason, progress data stop_reason, result flag_reasons {shot: reason}).
A shot that never passes ships its best
attempt (pass first, then highest average score, fewest problems, latest), flagged=true.
The full render happens after the loop, on result["shots"] (Editor).

Events (emit(dict), SSE-style; T-029 wraps them in the {film_id, step, status, seconds, cost_inr, data}
envelope): {"step": "critic", "status": "running" | "progress" | "done", "cost_usd", "data"}.
progress data (one per verdict): {"shot": {id, attempt, engine, thumb_path, thumb_url, fix_note},
"verdict": verdict + {frame_path, frame_url, before_path, before_url, sheet_path, sheet_url, flagged,
final}, "qc": {problems, notes}, "change": the one change made for the NEXT attempt (reject) or null,
"reasons": rule overrides, "seeded_flaw": text | null}. frame = this attempt's mid frame; before = the
previous attempt's mid frame (attempt > 1). "critic_fallback": {error, message} when the Critic call
failed (refusal, invalid twice, transport/API error): the verdict is then the QC-only stub verdict, so a
Critic failure never stops the film. "render_error": text when round 2+ failed with ANY exception
(re-render, QC or contact sheet): every pending shot ships its best earlier attempt (flagged if it never
passed). A flagged shot whose best attempt is still empty/dark ships the best non-dark attempt instead,
else a kinetic motion card of its voice line (scene_builder.to_motion), disclosed as data.fallback
{kind, attempt, reason}. Both are reported in the report and in ONE extra "ship" progress event per shot.
Every progress event carries data.kind and data.event_id: kind "verdict" = one Critic verdict, event_id
"<shot>:a<attempt>" (unique per shot + attempt); kind "ship" = what ships for a shot whose shipping
needed a render_error/fallback decision, at most one per shot, emitted after the rounds, event_id
"<shot>:ship", shot.attempt = the attempt shipped (verdict.kind mirrors data.kind). A UI counting
verdicts or keyed on shot + attempt must skip or merge kind "ship". done data: {rejects, retries,
flagged_shots, shots: n}.
URLs are served paths /jobs/<film_dir name>/... (film_dir = jobs/<film_id>).
Writes film_dir/critic/report.json and film_dir/shots_final.json.

SEED_FLAW_SHOT=<id>: disclosed demo mode (scene_builder.seed_flaw_choice); in STUB_AGENTS mode the first
3d shot is seeded unless SEED_FLAW_SHOT=0, so an offline run always shows one reject -> fix -> pass.
An id that cannot be seeded (not an integer, no such shot, or a shot with no 3d subject prop) logs a
warning and seeds nothing: running data {seeded_flaw_shot: null, seeded_flaw_reason: text}, and
result/report seeded_flaw_reason.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from studio.agents import critic as critic_mod
from studio.agents import scene_builder as sb
from studio.agents.writer import _stub
from studio.render.qc import qc_shot
from studio.render.sheet import make_sheet
from studio.schemas.validate import SchemaValidationError, check_shots_timeline, validate

log = logging.getLogger(__name__)

MAX_RETRIES_CAP = 2          # verdict.json attempt maximum is 3
SHEET_TILE = 360             # 3 tiles -> 1120 px wide sheet, under the 1600 px vision limit


def max_retries() -> int:
    try:
        n = int(os.environ.get("CRITIC_MAX_RETRIES", "2"))
    except ValueError:
        n = 2
    return max(0, min(MAX_RETRIES_CAP, n))


def _lines(script) -> dict[int, str]:
    if not script:
        return {}
    if isinstance(script, dict) and "lines" in script:
        return {ln["id"]: ln["text"] for ln in script["lines"]}
    return {int(k): v for k, v in dict(script).items()}


def _url(film_dir: Path, p: Path | None) -> str | None:
    if p is None:
        return None
    try:
        rel = Path(p).resolve().relative_to(film_dir.resolve())
    except ValueError:
        return None
    return f"/jobs/{film_dir.name}/{rel.as_posix()}"


NO_FIX = "no applicable fix"


def no_fix_reason(history: list[dict], new_shot: dict, change: dict) -> str | None:
    """Why retrying this shot is pointless, or None. history = the shot's attempt records so far (the last
    one is the attempt just judged). Pointless when the fix_note maps to no change (nothing applicable,
    a change clamped to the value it already has, or only the blind default fix would run), or when the
    fixed shot equals one already rendered (hide X, then show X). The SAME framing directive twice in a row is
    not a no-op either: since T-066 it escalates (the camera preset switches, and on the last retry the shot
    becomes a card) instead of accumulating an offset."""
    if change.get("param") is None:
        return f"{NO_FIX}: the fix_note maps to no change this kit can make"
    if change.get("source") == "default":
        return f"{NO_FIX}: the fix_note names nothing this kit can do (only a blind default would run)"
    for a in history:
        if a["shot"] == new_shot:
            return f"{NO_FIX}: the fix would bring back attempt {a['attempt']}'s shot (the Critic is going in circles)"
    return None


def _rank(a: dict) -> tuple:
    v = a["verdict"]
    avg = sum(v["scores"].values()) / len(v["scores"])
    return (v["verdict"] == "pass", avg, -len(v["problems"]), a["attempt"])


HOOK_CARD = "hook shot replaced by a card"   # T-065: the fallback reason of a first shot that never passed


def _hook_card(shot: dict, headline: str | None, line_text: str | None) -> dict:
    """The hook shot as a clean kinetic card: the line's headline if it fits a card, else the line's first
    words (exactly director.fit_sets' card; same id and timing)."""
    from studio.agents import director as d   # lazy: the Director is not needed by the loop otherwise
    card = (headline or "").strip()
    if not card or len(d._words(card)) > d.CARD_MAX_WORDS:
        card = d.first_words(line_text or shot.get("headline") or shot.get("subject") or "")
    s = sb.to_motion(shot, card or None)
    card = s["kit_params"]["screen_text"]
    s.update(prompt=d.CARD_PROMPT, headline=None, subject=d.cut_text(f"kinetic text card: {card}", 200),
             kit_params=d._card_params(card, None))
    return s


def run_critic_loop(
    spec: dict,
    script=None,
    film_dir: str | Path = ".",
    *,
    tier: str | None = None,
    emit: Callable[[dict], None] | None = None,
    renderer=None,
    critic: Callable | None = None,
    retries: int | None = None,
    seed_flaw_shot: int | None | str = "env",
    client=None,
    hook_card: bool = False,
) -> dict:
    """Run the Critic loop over a validated shots.json dict. See the module docstring.

    script: the script dict (or {line_id: text}) for the voice lines.
    renderer: scene_builder Renderer (tests pass a fake; default runs three_runner.mjs).
    critic: callable(shot, voice_line, sheet_path, qc, tier=, attempt=) -> (verdict, reasons);
            default critic.critique (STUB_AGENTS-aware).
    hook_card (T-065, the film pipeline sets it): a first shot that never passed ships as a kinetic card of the
            hook line's headline instead of flagged (fallback kind "hook_card", result.hook_shot_replaced).
    retries: override CRITIC_MAX_RETRIES. seed_flaw_shot: id, None (off) or "env" (SEED_FLAW_SHOT).
    """
    t_start = time.monotonic()
    film_dir = Path(film_dir)
    out_dir = film_dir / "critic"
    out_dir.mkdir(parents=True, exist_ok=True)
    validate("shots", spec)
    tier = tier or spec["film"]["tier"]
    cap = max_retries() if retries is None else max(0, min(MAX_RETRIES_CAP, retries))
    emit = emit or (lambda ev: None)
    lines = _lines(script)
    if seed_flaw_shot == "env":
        seed, seed_reason = sb.seed_flaw_choice(spec, _stub())
    else:
        seed, seed_reason = sb.check_seed_id(spec, seed_flaw_shot)
    metas: list[dict] = []

    def default_critic(shot, line, sheet, qc, tier, attempt):
        m: dict = {}
        metas.append(m)
        return critic_mod.critique(shot, line, sheet, qc, tier=tier, attempt=attempt, client=client, meta=m)

    judge = critic or default_critic

    def safe_judge(shot, line, sheet, qc, tier, attempt):
        """The Critic, or on ANY failure (refusal, invalid twice, transport/API error) the QC-only
        verdict (critic.stub_verdict + the same rules), disclosed. Returns (verdict, reasons, fallback)."""
        try:
            verdict, reasons = judge(shot, line, sheet, qc, tier=tier, attempt=attempt)
            return verdict, reasons, None
        except Exception as e:  # noqa: BLE001 - a Critic failure must never stop the film
            fb = {"error": type(e).__name__, "message": str(e)[:300]}
            verdict, reasons = critic_mod.apply_rules(critic_mod.stub_verdict(shot, qc, attempt), tier, qc, shot)
            return verdict, [f"critic fallback ({fb['error']}): QC-only verdict, the Critic did not judge this attempt"] + reasons, fb
    cost = lambda: round(sum(m.get("cost_usd", 0) or 0 for m in metas), 5)  # noqa: E731

    work = copy.deepcopy(spec)
    current: dict[int, dict] = {}
    seeded: dict[int, str] = {}
    for s in work["shots"]:
        shot, flaw = sb.prepare(s, 1, seed_flaw=(s["id"] == seed))
        current[s["id"]] = shot
        if flaw:
            seeded[s["id"]] = flaw
        if shot != s:
            work = sb.merge_shot(work, shot)
    if seed is not None and seed not in seeded:
        seed_reason = (f"SEED_FLAW_SHOT={seed}: shot {seed} cannot be seeded (needs a 3d shot with a known "
                       f"subject prop); nothing seeded")
    if seed_reason:
        log.warning(seed_reason)
    attempts: dict[int, list] = {sid: [] for sid in current}
    pending = [s["id"] for s in work["shots"]]
    emit({"step": "critic", "status": "running", "cost_usd": 0.0,
          "data": {"shots": len(pending), "max_retries": cap, "tier": tier,
                   "seeded_flaw_shot": seed if seed in seeded else None, "seeded_flaw_reason": seed_reason}})
    rejects = retries_done = 0
    render_errors: dict[int, str] = {}
    film_end = max(s["start"] + s["seconds"] for s in work["shots"])
    workers = max(1, int(os.environ.get("CRITIC_WORKERS", "4")))

    def qc_sheet_judge(sid: int, n: int, shot: dict, r: dict):
        """One shot attempt: QC, contact sheet, then the Critic. Returns (qc, sheet, (verdict, reasons, fallback))."""
        qc = qc_shot(r["frames"], r["probes"], headline=bool(shot.get("headline")), subject=r["subject"])
        sheet = out_dir / f"shot_{sid:02d}" / f"a{n}" / "sheet.jpg"
        make_sheet([{"id": f"{sid} (attempt {n})", "camera": shot.get("camera", ""),
                     "frames": list(zip(("start", "mid", "end"), map(str, r["frames"])))}],
                   str(sheet), cols=1, tile=SHEET_TILE, title=f"shot {sid} | attempt {n} | {r['kit']}")
        return qc, sheet, safe_judge(shot, lines.get(shot["line_id"], ""), sheet, qc, tier, n)

    rnd = 0
    while pending:
        rnd += 1
        items = [(current[sid], out_dir / f"shot_{sid:02d}" / f"a{len(attempts[sid]) + 1}") for sid in pending]
        try:
            renders = sb.render_attempts(items, tier, renderer=renderer, work_dir=out_dir / "_render" / f"r{rnd}",
                                         film_end=film_end)
            todo = [(sid, len(attempts[sid]) + 1, current[sid], renders[sid]) for sid in pending]
            # T-044: QC + contact sheet + Critic per shot in one pooled worker (was QC/sheets serial, then a pool).
            # The pool block waits for every shot; results stay in shot order; a QC/sheet failure re-raises
            # here (the first in shot order), handled below exactly as before.
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(qc_sheet_judge, sid, n, shot, r) for sid, n, shot, r in todo]
            done = [f.result() for f in futs]
        except Exception as e:  # noqa: BLE001 - round 2+: a failed retry must never stop the film
            if rnd == 1:      # nothing rendered yet: no attempt could ship, and the full render would fail too
                raise
            # every pending shot keeps its best earlier attempt, shipped flagged (one "ship" event each, below)
            msg = f"re-render failed ({type(e).__name__}), best earlier attempt shipped: {str(e)[:240]}"
            log.warning("critic loop round %d: %s", rnd, msg)
            for sid in pending:
                render_errors[sid] = msg
            break
        jobs = [(sid, n, shot, r, qc, sheet) for (sid, n, shot, r), (qc, sheet, _) in zip(todo, done)]
        results = [res for _, _, res in done]
        nxt = []
        for (sid, n, shot, r, qc, sheet), (verdict, reasons, fallback) in zip(jobs, results):
            prev = attempts[sid][-1] if attempts[sid] else None
            rec = {"attempt": n, "shot": copy.deepcopy(shot), "qc": qc, "verdict": verdict, "reasons": reasons,
                   "frames": [str(p) for p in r["frames"]], "sheet": str(sheet), "kit": r["kit"],
                   "seeded_flaw": seeded.get(sid) if n == 1 else None, "change": None, "critic_fallback": fallback,
                   "stop_reason": None}
            attempts[sid].append(rec)
            final = verdict["verdict"] == "pass" or n > cap
            if verdict["verdict"] == "reject":
                rejects += 1
                if not final:
                    # T-066: the builder sees the shot's earlier attempts, so a repeated directive escalates
                    new_shot, change = sb.apply_fix(shot, verdict["fix_note"], verdict["problems"], qc,
                                                    history=attempts[sid], last=n >= cap,
                                                    line_text=lines.get(shot.get("line_id")))
                    stop = no_fix_reason(attempts[sid], new_shot, change)
                    if stop is None:
                        try:
                            work = sb.merge_shot(work, new_shot)
                        except SchemaValidationError as e:  # never ship an invalid spec: keep the old shot
                            change = {**change, "error": str(e)[:300], "param": None}
                            new_shot = shot
                            stop = f"{NO_FIX}: the fixed shot is invalid ({str(e)[:120]})"
                    if stop is not None:   # nothing new to try: stop retrying this shot, ship the best attempt flagged
                        change = {**change, "param": None, "skipped": change.get("param"), "stop_reason": stop}
                        rec["stop_reason"] = stop
                        rec["reasons"] = list(rec["reasons"]) + [stop]
                        final = True
                    rec["change"] = change
                    if stop is None:
                        current[sid] = new_shot
                        retries_done += 1
                        nxt.append(sid)
            flagged = final and verdict["verdict"] != "pass"
            frame = r["frames"][1]
            before = Path(prev["frames"][1]) if prev else None
            emit({"step": "critic", "status": "progress", "cost_usd": cost(), "data": {
                "kind": "verdict", "event_id": f"{sid}:a{n}",
                "shot": {"id": sid, "attempt": n, "engine": shot["engine"], "thumb_path": str(frame),
                         "thumb_url": _url(film_dir, frame), "fix_note": verdict["fix_note"] or None},
                "verdict": {**verdict, "frame_path": str(frame), "frame_url": _url(film_dir, frame),
                            "before_path": str(before) if before else None, "before_url": _url(film_dir, before),
                            "sheet_path": str(sheet), "sheet_url": _url(film_dir, sheet),
                            "flagged": flagged, "final": final, "kind": "verdict"},
                "qc": {"problems": qc["problems"], "notes": qc["notes"]},
                "change": rec["change"], "reasons": rec["reasons"], "seeded_flaw": rec["seeded_flaw"],
                "stop_reason": rec["stop_reason"],
                "critic_fallback": fallback, "render_error": None, "fallback": None,
            }})
        pending = nxt

    # ship the best attempt of every shot
    final_spec = copy.deepcopy(spec)
    report, flagged_ids, flag_reasons = [], [], {}
    heads = ({ln["id"]: ln.get("headline") for ln in script["lines"]}
             if isinstance(script, dict) and "lines" in script else {})
    hook_id = min(final_spec["shots"], key=lambda x: x["start"])["id"]   # the shot on screen at 0:00
    hook_replaced = None
    for i, s in enumerate(final_spec["shots"]):
        sid = s["id"]
        best = max(attempts[sid], key=_rank)
        flagged = attempts[sid][-1]["verdict"]["verdict"] != "pass"
        flag_reason = attempts[sid][-1]["stop_reason"] if flagged else None   # 'no applicable fix: ...' or None
        shipped, fallback, ship = copy.deepcopy(best["shot"]), None, best
        if flagged and "empty_or_dark" in best["qc"]["problems"]:
            # never ship a black/empty frame: the best non-dark attempt, else a kinetic card of the line
            lit = [a for a in attempts[sid] if "empty_or_dark" not in a["qc"]["problems"]]
            if lit:
                ship = max(lit, key=_rank)
                shipped = copy.deepcopy(ship["shot"])
                fallback = {"kind": "non_dark_attempt", "attempt": ship["attempt"],
                            "reason": f"best attempt {best['attempt']} is empty/dark; shipped attempt {ship['attempt']}"}
            else:
                shipped = sb.to_motion(best["shot"], lines.get(s["line_id"]) or None)
                fallback = {"kind": "motion_card", "attempt": None,
                            "reason": "every attempt was empty/dark; shipped a kinetic card of the voice line"}
        if hook_card and flagged and sid == hook_id:
            # T-065: the film's first frame never ships flagged. The hook shot becomes a kinetic card of the hook
            # line's headline (the Director's no-set-fits repair); its reject history stays in report.attempts
            shipped = _hook_card(best["shot"], heads.get(s["line_id"]), lines.get(s["line_id"]))
            fallback = {"kind": "hook_card", "attempt": None, "reason": HOOK_CARD,
                        "rejected_attempts": len(attempts[sid]), "flag_reason": flag_reason}
            flagged, hook_replaced = False, sid
        if fallback or sid in render_errors:
            frame = Path(ship["frames"][1])
            reasons = [x for x in (render_errors.get(sid), fallback and fallback["reason"], flag_reason) if x]
            emit({"step": "critic", "status": "progress", "cost_usd": cost(), "data": {
                "kind": "ship", "event_id": f"{sid}:ship",
                "shot": {"id": sid, "attempt": ship["attempt"], "engine": shipped["engine"],
                         "thumb_path": str(frame), "thumb_url": _url(film_dir, frame), "fix_note": None},
                "verdict": {**ship["verdict"], "frame_path": str(frame), "frame_url": _url(film_dir, frame),
                            "before_path": None, "before_url": None, "sheet_path": ship["sheet"],
                            "sheet_url": _url(film_dir, Path(ship["sheet"])), "flagged": flagged, "final": True,
                            "kind": "ship"},
                "qc": {"problems": ship["qc"]["problems"], "notes": ship["qc"]["notes"]},
                "change": None, "reasons": reasons, "seeded_flaw": None, "critic_fallback": None,
                "render_error": render_errors.get(sid), "fallback": fallback,
            }})
        if flagged:
            flagged_ids.append(sid)
        final_spec["shots"][i] = shipped
        if flag_reason:
            flag_reasons[sid] = flag_reason
        report.append({"shot_id": sid, "flagged": flagged, "best_attempt": best["attempt"], "flag_reason": flag_reason,
                       "hook_shot_replaced": hook_replaced == sid,
                       "fallback": fallback, "render_error": render_errors.get(sid),
                       "critic_fallbacks": sum(1 for a in attempts[sid] if a["critic_fallback"]),
                       "passed": not flagged, "attempts": attempts[sid]})
    validate("shots", final_spec)
    problems = check_shots_timeline(final_spec)
    if problems:
        raise SchemaValidationError("shots", problems)
    result = {"shots": final_spec, "report": report, "rejects": rejects, "retries": retries_done,
              "flagged_shots": flagged_ids, "flag_reasons": flag_reasons, "hook_shot_replaced": hook_replaced,
              "seeded_flaw_shot": seed if seed in seeded else None,
              "seeded_flaw_reason": seed_reason,
              "cost_usd": cost(), "seconds": round(time.monotonic() - t_start, 2), "tier": tier}
    (out_dir / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    (film_dir / "shots_final.json").write_text(json.dumps(final_spec, ensure_ascii=False, indent=2))
    emit({"step": "critic", "status": "done", "cost_usd": cost(),
          "data": {"rejects": rejects, "retries": retries_done, "flagged_shots": flagged_ids,
                   **({"hook_shot_replaced": hook_replaced} if hook_replaced is not None else {}),   # T-065
                   "shots": len(final_spec["shots"])}})
    return result


if __name__ == "__main__":  # python -m studio.agents.loop <shots.json> <film_dir> [script.json]
    if len(sys.argv) < 3:
        print("usage: python -m studio.agents.loop <shots.json> <film_dir> [script.json]", file=sys.stderr)
        sys.exit(2)
    spec_in = json.loads(Path(sys.argv[1]).read_text())
    scr = json.loads(Path(sys.argv[3]).read_text()) if len(sys.argv) > 3 else None

    def show(ev: dict) -> None:
        d = ev["data"]
        if ev["status"] == "progress":
            v = d["verdict"]
            print(f"shot {d['shot']['id']} a{d['shot']['attempt']}: {v['verdict']} {v['problems']} "
                  f"{v['fix_note']!r} change={d['change'] and d['change'].get('param')} -> "
                  f"{d['change'] and d['change'].get('after')} flagged={v['flagged']}")
        else:
            print(ev["status"], json.dumps(d))

    res = run_critic_loop(spec_in, scr, sys.argv[2], emit=show)
    print(json.dumps({k: res[k] for k in ("rejects", "retries", "flagged_shots", "seconds", "cost_usd")}))
