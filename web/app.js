// No Cap Studios studio floor (T-056 redesign). Vanilla JS, no build step, no CDN.
// Live: POST /films -> EventSource /films/{id}/events, event name `step`.
// Event shape and the `data` fields per step: docs/decisions.md (SSE contract, T-029 extension,
// T-033 critic event kinds). Critic progress events carry data.kind ("verdict" | "ship") and
// data.event_id; "ship" events are NOT verdicts and never touch the counters.
// URL options:
//   ?mock=1            replay web/mock_events.json on a timer (no server pipeline needed)
//   &speed=2           replay speed multiplier
//   &stop=18000        freeze the replay at this many ms (screenshots, rehearsal)
//   &fallback=1        mark the replayed film as pre-rendered (shows the banner)
//   ?film=<id>         attach to an existing film's event stream (finished films included)
// While a live film runs, the "Show pre-rendered film" button (key F) calls POST /films/{id}/fallback:
// the terminal event then has data.fallback true + data.fallback_label, and the banner says so loudly.
// The Cancel button calls POST /films/{id}/cancel; the terminal "failed: cancelled" event arrives on the stream.
// My voice (T-055 API, bottom of this file): GET /myvoice decides whether the drawer exists at all;
// "Narrate in my voice" adds voice: "myvoice" + emotion to POST /films, otherwise the body is unchanged.
(function () {
  "use strict";

  const STEPS = ["writer", "voice", "director", "scenes", "critic", "editor"];
  const LABELS = { writer: "Writer", voice: "Voice", director: "Director", scenes: "Scenes", critic: "Critic", editor: "Editor" };
  const SCORE_LABELS = { matches_voice_line: "matches the line", subject_visible: "subject visible", composition: "composition", realism: "realism" };
  const LOC_HUE = { street: 30, shop: 45, living_room: 330, control_room: 200, office: 160, free: 265 };
  const DWELL = { reject: 2600, fixed: 4500, flagged: 2600 };   // ms a Critic moment stays on screen
  // crew strip: what each agent does (shown until it has real news) and its icon (inline SVG, constants only)
  const ROLE = { writer: "writes the script", voice: "records each line", director: "plans the shots",
    scenes: "builds each shot", critic: "rejects weak shots", editor: "cuts the film" };
  const SVG = (d) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + "</svg>";
  const ICONS = {
    writer: SVG('<path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19l-4 1z"/><path d="M14 7l3 3"/>'),
    voice: SVG('<path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/>'),
    director: SVG('<path d="M3 10h18v10H3z"/><path d="M3 10l1-4 17-3 .5 3.5L3 10z"/><path d="M8 5.3l2 3.4M13 4.4l2 3.4"/>'),
    scenes: SVG('<path d="M12 3l9 5-9 5-9-5 9-5z"/><path d="M3 13l9 5 9-5"/>'),
    critic: SVG('<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'),
    editor: SVG('<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M8.6 7.6L21 19M8.6 16.4L21 5"/>'),
  };
  const PHASES = ["idle", "running", "done", "failed", "prerendered"];

  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  if ($("shape") && params.get("shape")) { const o = [...$("shape").options].find((x) => x.value === params.get("shape")); if (o) $("shape").value = o.value; }   // ?shape=16:9 preselects the Shape dropdown
  const isMock = params.get("mock") === "1";
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const isNum = (n) => typeof n === "number" && isFinite(n);
  const fix = (n, d) => (isNum(n) ? n.toFixed(d) : "");          // every toFixed goes through here
  const obj = (x) => (x && typeof x === "object" && !Array.isArray(x) ? x : null);

  let state;
  let source = null;
  let ticker = null;
  let retryTimer = null;
  let pickLibraryItem = null;     // set by the Library module: load one video on the stage (the Editor uses it too)
  let voiceChoice = () => null;   // the My voice module replaces this; null = default narrator

  function setPhase(p) {
    PHASES.forEach((x) => document.body.classList.toggle("phase-" + x, x === p));
  }
  function crewAct(step, text) {
    const li = $("step-" + step);
    const a = li && li.querySelector(".act");
    if (a && text) { a.textContent = text; a.title = text; }
  }
  // the stage is never empty: until the film is ready it shows the latest rendered frame
  function stageLive(url, caption) {
    if (!url || !state || state.finished) return;
    const img = $("stage-live"), chip = $("stage-chip");
    if (img.getAttribute("src") !== url) {
      img.onerror = () => { img.hidden = true; chip.hidden = true; };
      img.hidden = false;
      img.src = url;
    }
    if (caption) { chip.textContent = caption; chip.hidden = false; }
    const ve = $("video-empty");
    if (ve.className === "video-empty" && !ve.hidden && $("video").hidden) ve.textContent = "Latest frame from the floor. The film plays here when it is cut.";
  }
  function stageClear() {
    const img = $("stage-live");
    img.hidden = true; img.onerror = null; img.removeAttribute("src");
    $("stage-chip").hidden = true;
  }

  // ---- reset ---------------------------------------------------------------------
  // clearFilm(): wipe every panel and counter (used on a new film AND on an SSE reconnect,
  // because the server replays the whole history on every connection).
  function clearFilm(keepClock) {
    const old = state;
    if (old && old.storyTimer) clearTimeout(old.storyTimer);
    state = {
      started: keepClock && old ? old.started : null, finished: false, clockScale: old ? old.clockScale : 1,
      stepCost: {}, filmCost: null, filmId: old ? old.filmId : null,
      lines: {}, lineEls: {}, shots: {}, shotEls: {},
      seen: new Set(), passes: 0, rejects: 0, fixed: new Set(), flagged: new Set(),
      lastFix: {}, beforeUrl: {}, seeded: {}, stories: [], queue: [], storyTimer: null, shownAt: 0,
      current: null, criticDone: false, fallbacks: new Map(), lastShot: null, lastLine: null,
    };
    $("steps").replaceChildren(...STEPS.map((s) => {
      const li = el("li", "step");
      li.id = "step-" + s;
      const ico = el("span", "ico");
      ico.innerHTML = ICONS[s];   // constant markup from this file, never event data
      li.append(ico, el("span", "name", LABELS[s]), el("span", "secs", ""), el("span", "act", ROLE[s]));
      return li;
    }));
    $("script").replaceChildren(el("li", "empty", "The Writer's lines appear here"));
    $("shots").replaceChildren(el("li", "empty", "The Director's shot list appears here"));
    $("story").replaceChildren(el("div", "empty", "When the Critic rejects a shot, the rejected frame and the fixed frame appear here."));
    $("last-verdict").replaceChildren();
    ["script-meta", "shots-meta", "film-title"].forEach((id) => { $(id).textContent = ""; });
    $("critic-meta").textContent = "checks every shot before the render";
    document.querySelector(".counters").classList.remove("stale");
    document.querySelector(".critic-panel").classList.remove("stopped", "moment-reject", "moment-fixed", "moment-flagged");
    stageClear();
    renderCounters();
    $("fallback-banner").hidden = true;
    $("prerendered-tag").hidden = true;
    const note = $("film-note"); note.className = "ai-note"; note.replaceChildren(...noteDefault());
    $("fallbacks").hidden = true;
    if (!isMock) $("mock-banner").hidden = true;
    if (document.body.classList.contains("presenting")) exitPresent();   // the film on the stage is going away
    const v = $("video"); v.hidden = true; v.removeAttribute("src"); v.removeAttribute("poster");
    v.onerror = v.onloadeddata = v.ontimeupdate = v.onseeked = v.onended = null;
    const aiLabel = document.querySelector(".ai-label"); if (aiLabel) aiLabel.hidden = false;
    const ve = $("video-empty"); ve.hidden = false; ve.className = "video-empty"; ve.textContent = "The finished film plays here";
    if (!keepClock) $("elapsed").textContent = "0:00";
    $("cost").textContent = "₹0.00";
    if ($("api-cost")) $("api-cost").textContent = "₹0.00";
    updateCut();
  }

  function noteDefault() {
    const b = el("b", null, "AI-generated");
    return [document.createTextNode("Every film carries an "), b,
      document.createTextNode(" label. No real person's face is generated. Voice cloning only with the speaker's recorded consent.")];
  }

  function noteClonedVoice(label) {
    const b = el("b", null, label || "AI-generated \u00b7 AI voice, cloned with consent");
    return [document.createTextNode("This film carries an on-screen "), b,
      document.createTextNode(" label and a watermark. Narrated in the presenter's own voice, cloned with recorded consent.")];
  }

  // ---- the demo cut: button + key F ------------------------------------------------------
  function updateCut() {
    const b = $("cut-btn");
    const show = !!(source && state && !state.finished && state.filmId && !isMock);
    b.hidden = !show;
    if (!show) { b.disabled = false; state && (state.cutting = false); }
    const c = $("cancel-btn");
    c.hidden = !show;
    if (!show) c.disabled = false;
  }

  // Cancel: stop the live film. The server publishes the terminal event; finish() shows it.
  async function cancelFilm() {
    const c = $("cancel-btn");
    if (c.hidden || c.disabled || !state || state.finished || !state.filmId) return;
    c.disabled = true;
    status("Cancelling the film…", "bad");
    try {
      const r = await fetch("films/" + encodeURIComponent(state.filmId) + "/cancel", { method: "POST" });
      if (!r.ok) {
        let why = r.status + "";
        try { why = (await r.json()).detail || why; } catch (e) { /* not JSON */ }
        throw new Error(why);
      }
    } catch (err) {
      if (state.finished) return;
      status("Could not cancel the film: " + err.message, "bad");
      c.disabled = false;
    }
  }
  $("cancel-btn").addEventListener("click", cancelFilm);

  async function cutToFallback() {
    const b = $("cut-btn");
    if (b.hidden || b.disabled || !state || state.finished || !state.filmId) return;
    b.disabled = true;
    state.cutting = true;
    status("Cutting to the pre-rendered film…", "bad");
    try {
      const r = await fetch("films/" + encodeURIComponent(state.filmId) + "/fallback", { method: "POST" });
      if (!r.ok) {
        let why = r.status + "";
        try { why = (await r.json()).detail || why; } catch (e) { /* not JSON */ }
        throw new Error(why);
      }
      // the terminal event arrives on the event stream and shows the banner
    } catch (err) {
      if (state.finished) return;
      status("Could not show the pre-rendered film: " + err.message, "bad");
      b.disabled = false;
      state.cutting = false;
    }
  }
  $("cut-btn").addEventListener("click", cutToFallback);
  document.addEventListener("keydown", (e) => {
    if ((e.key !== "f" && e.key !== "F") || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    e.preventDefault();
    cutToFallback();
  });

  function reset() {
    if ($("shape-out")) $("shape-out").hidden = true;
    if (source) { source.close(); source = null; }
    clearTimeout(retryTimer);
    clearFilm(false);
    setPhase("idle");
    status("Waiting for a prompt");
  }

  function status(text, kind) {
    const s = $("status-line");
    s.textContent = text;
    s.title = text;
    s.className = "status-line" + (kind ? " " + kind : "");
  }

  const fmtTime = (sec) => {
    sec = isNum(sec) ? Math.max(0, Math.round(sec)) : 0;
    return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
  };
  const fmtINR = (n) => "₹" + (isNum(n) ? n : 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  function startClock() {
    if (state.started) return;
    state.started = performance.now();
    clearInterval(ticker);
    ticker = setInterval(() => {
      if (state.finished || !state.started) return;
      $("elapsed").textContent = fmtTime((performance.now() - state.started) / 1000 * state.clockScale);
    }, 250);
  }

  function setCost(ev) {
    const d = ev.data || {};
    if (isNum(d.film_cost_inr)) state.filmCost = d.film_cost_inr;
    else if (ev.step !== "film" && isNum(ev.cost_inr)) state.stepCost[ev.step] = Math.max(state.stepCost[ev.step] || 0, ev.cost_inr);
    let total = state.filmCost != null ? state.filmCost : Object.values(state.stepCost).reduce((a, b) => a + b, 0);
    if (ev.step === "film" && isNum(ev.cost_inr) && ev.cost_inr > 0) total = ev.cost_inr;
    $("cost").textContent = fmtINR(total);
    if (isNum(d.api_equivalent_inr) && $("api-cost")) $("api-cost").textContent = fmtINR(d.api_equivalent_inr);   // T-065
  }

  // ---- fallbacks + stub disclosure ---------------------------------------------------
  function addFallback(step, fb) {
    if (!obj(fb) || !(fb.reason || fb.source)) return;
    const key = step + "|" + (fb.source || "") + "|" + (fb.reason || "");
    if (state.fallbacks.has(key)) return;
    state.fallbacks.set(key, (LABELS[step] || step || "step") + ": " + (fb.source || "fallback") + (fb.reason ? " (" + fb.reason + ")" : ""));
    const b = $("fallbacks");
    const all = [...state.fallbacks.values()];
    b.textContent = "FALLBACK USED · " + all.join(" · ");
    b.title = all.join("\n");
    b.hidden = false;
  }

  function showStub() {
    if (isMock) return;
    const b = $("mock-banner");
    b.textContent = "OFFLINE RUN: stub agents (no Claude calls); voice, render and Critic loop are real";
    b.hidden = false;
  }

  // ---- event handling -------------------------------------------------------------------
  function handle(ev) {
    if (!ev || typeof ev !== "object") return;
    startClock();
    const d = obj(ev.data) || {};
    setCost(ev);
    if (d.stub) showStub();
    if (ev.step === "film") return finish(ev);
    if (!state.finished) setPhase("running");
    if (ev.step !== "critic" || !d.kind) addFallback(ev.step, d.fallback);  // critic "ship" fallback = per-shot

    const li = $("step-" + ev.step);
    if (li) {
      li.className = "step " + (ev.status === "progress" ? "running" : d.cut ? "cut" : ev.status);
      if (ev.status === "done" || ev.status === "failed") li.querySelector(".secs").textContent = ev.seconds >= 0.05 ? fix(ev.seconds, 1) + "s" : "";
      if (ev.status === "failed" && !d.cut) status(LABELS[ev.step] + " failed: " + (d.error || "unknown error"), "bad");
      if (ev.status === "failed") crewAct(ev.step, d.cut ? "stopped at the cut" : "failed");
      else if (ev.status === "done") crewAct(ev.step, doneAct(ev.step, d));
    }
    if (ev.status === "running") runningStatus(ev.step, d);

    if (obj(d.script)) renderScript(d.script);
    if (obj(d.shortened)) status("Too long: the Writer cut the script (round " + (d.shortened.round || 1) + ")");
    if (obj(d.over_length)) status("Voice ran " + fix(d.over_length.total_seconds, 1) + " s, over the " + fix(d.over_length.max_seconds, 0) + " s cap: cutting lines");
    if (typeof d.warning === "string") status(d.warning);
    if (obj(d.voice)) renderVoice(d.voice);
    if (Array.isArray(d.shots)) renderShots(d.shots);
    if (ev.step === "scenes" && ev.status === "running") markRendering();
    if (ev.step === "critic" && ev.status === "running" && d.seeded_flaw_shot != null) markSeeded(d.seeded_flaw_shot, null);
    if (obj(d.verdict)) onVerdict(d);
    else if (obj(d.shot)) onShot(d.shot);
    if (ev.step === "critic" && ev.status === "done") onCriticDone(d);
    if (obj(d.render)) {
      status("Rendering the film: " + (d.render.frames || "?") + " frames at " + fix(d.render.fps, 0) + " fps");
      crewAct("editor", (d.render.frames || "?") + " frames at " + fix(d.render.fps, 0) + " fps");
    }
    if (ev.step === "editor" && ev.status === "done") status("Editor: mixing voice, captions and label…");
    if (d.video_url) showVideo(d.video_url, d.poster_url);
  }

  function runningStatus(step, d) {
    const n = isNum(d.shots) ? d.shots : Object.keys(state.shots).length;
    const msg = {
      writer: "Writer is writing the script…",
      voice: "Voice is recording every line…",
      director: "Director is planning shots to the measured audio…",
      scenes: "Rendering " + (n || "") + " shots for the Critic…",
      critic: "Critic is checking " + (n || "every") + " shots…",
      editor: "Rendering the full film…",
    }[step];
    if (msg) status(msg);
    crewAct(step, { writer: "writing the script", voice: "recording lines", director: "planning shots",
      scenes: "building " + (n || "the") + " shots", critic: "checking " + (n || "all") + " shots", editor: "rendering the film" }[step]);
  }

  // the one-line result under a crew member's name, from the event that finished the step
  function doneAct(step, d) {
    const nShots = Array.isArray(d.shots) ? d.shots.length : Object.keys(state.shots).length;
    if (step === "writer") {
      const lines = obj(d.script) && Array.isArray(d.script.lines) ? d.script.lines.length : Object.keys(state.lines).length;
      return lines ? lines + " lines written" : "script written";
    }
    if (step === "voice") return obj(d.voice) && isNum(d.voice.total_seconds) ? fix(d.voice.total_seconds, 1) + " s of voice" : "voice recorded";
    if (step === "director") return nShots ? nShots + " shots planned" : "shots planned";
    if (step === "scenes") return nShots ? nShots + " shots built" : "shots built";
    if (step === "critic") return state.rejects + " rejects · " + state.fixed.size + " fixed";
    if (step === "editor") return "final cut ready";
    return "done";
  }

  function renderScript(script) {
    const ol = $("script");
    ol.replaceChildren();
    state.lines = {}; state.lineEls = {};
    const lines = Array.isArray(script.lines) ? script.lines : [];
    lines.forEach((l) => {
      const li = el("li", "line");
      const beat = String(l.beat || "");
      li.append(el("span", "num", String(l.id)), el("span", "txt", l.text || ""),
        el("span", "beat " + beat.replace(/_\d$/, ""), beat.replace(/_\d$/, "").replace(/_/g, " ")));
      ol.append(li);
      state.lines[l.id] = l; state.lineEls[l.id] = li;
    });
    if (script.punchline_card) ol.append(el("li", "punch", "End card: " + script.punchline_card));
    $("script-meta").textContent = lines.length + " lines";
    fitScript();
    if (script.title) $("film-title").textContent = script.title;
  }

  // the whole script must stay readable on the projector: step down the line size until it fits
  // (never below 0.85rem); while it still does not fit, focusLine() scrolls the current line into view
  const FIT_LEVELS = ["compact", "tight", "tighter"];
  function fitScript() {
    const ol = $("script");
    ol.classList.remove(...FIT_LEVELS);
    for (const lvl of FIT_LEVELS) {
      if (ol.scrollHeight <= ol.clientHeight + 1) break;
      ol.classList.add(lvl);
    }
    if (ol.scrollHeight <= ol.clientHeight + 1) ol.scrollTop = 0;
    else if (state && state.lastLine) reveal(state.lastLine);
  }
  if (window.ResizeObserver) new ResizeObserver(() => fitScript()).observe($("script"));

  function renderVoice(voice) {
    (Array.isArray(voice.lines) ? voice.lines : []).forEach((v) => {
      const li = state.lineEls[v.line_id];
      if (!li || !isNum(v.seconds)) return;
      const old = li.querySelector(".vsecs");
      if (old) old.remove();
      li.querySelector(".txt").append(el("span", "vsecs", fix(v.seconds, 1) + "s"));
    });
    const n = Object.keys(state.lines).length;
    const parts = [n + " lines"];
    if (isNum(voice.total_seconds)) parts.push(fix(voice.total_seconds, 1) + " s of voice");
    if (voice.provider) parts.push(voice.provider);
    $("script-meta").textContent = parts.join(" · ");
    fitScript();
    if (voice.fallback) addFallback("voice", voice.fallback);
    if (voice.cloned_voice) {   // T-051: a consented own-voice film says so instead of "no voice is cloned"
      const note = $("film-note");
      note.className = "ai-note";
      note.replaceChildren(...noteClonedVoice(voice.label));
    }
  }

  // an <img> that degrades to a plain message when the file is missing (mock replay, old film)
  function frameImg(url, alt, emptyText) {
    const wrap = document.createDocumentFragment();
    if (!url) {
      wrap.append(el("div", "nofile", emptyText || "no frame"));
      return wrap;
    }
    const img = el("img");
    img.alt = alt;
    img.onerror = () => img.replaceWith(el("div", "nofile", isMock ? "mock replay: no frame file" : "frame file not found"));
    img.src = url;
    wrap.append(img);
    return wrap;
  }

  function setThumb(li, url) {
    if (!li || !url) return;
    const t = li.querySelector(".thumb");
    let img = t.querySelector("img");
    if (!img) {
      img = el("img"); img.alt = ""; img.onerror = () => img.remove();
      t.prepend(img);
    }
    if (img.getAttribute("src") !== url) img.src = url;
    const w = t.querySelector(".where"); if (w) w.hidden = true;
  }

  function placeholderBg(shot) {
    const h = LOC_HUE[shot.location] ?? 220;
    return `linear-gradient(160deg, hsl(${h} 55% 32%), hsl(${(h + 40) % 360} 45% 12%))`;
  }

  function renderShots(shots) {
    const ul = $("shots");
    ul.replaceChildren();
    state.shots = {}; state.shotEls = {};
    shots.forEach((s) => {
      if (!obj(s)) return;
      const li = el("li", "shot");
      const thumb = el("div", "thumb");
      thumb.style.backgroundImage = placeholderBg(s);   // generated gradient only, no URL in CSS
      const where = s.engine === "motion" || s.location === "free" ? "motion card" : String(s.location || "").replace(/_/g, " ");
      thumb.append(el("span", "where", where), el("span", "num", "#" + s.id), el("span", "pill", ""));
      const row = el("div", "row");
      row.append(el("span", "secs", s.seconds ? fix(s.seconds, 1) + "s" : ""),
        el("span", "badge e-" + String(s.engine || ""), s.engine === "motion" ? "MO" : String(s.engine || "")));
      li.append(thumb, row);
      ul.append(li);
      state.shots[s.id] = s; state.shotEls[s.id] = li;
    });
    $("shots-meta").textContent = Object.keys(state.shots).length + " shots";
    Object.entries(state.seeded).forEach(([sid, txt]) => markSeeded(Number(sid), txt));
  }

  function markRendering() {
    Object.values(state.shotEls).forEach((li) => {
      if (!li.classList.contains("pass") && !li.classList.contains("reject")) li.classList.add("rendering");
    });
  }

  function markSeeded(sid, text) {
    if (sid == null) return;
    if (!(sid in state.seeded) || text) state.seeded[sid] = text || state.seeded[sid] || null;
    const li = state.shotEls[sid];
    if (li && !li.querySelector(".seeded-tag")) {
      const tag = el("span", "seeded-tag", "seeded");   // the Critic card spells it out: "seeded demo flaw"
      tag.title = text || "A flaw planted on purpose (demo mode) so the Critic loop is visible";
      li.querySelector(".thumb").append(tag);
    }
  }

  // keep an item fully visible inside its own list (scrollIntoView also scrolls outer boxes)
  function reveal(item) {
    if (!item || !item.parentElement) return;
    if (item.classList.contains("shot")) state.lastShot = item; else state.lastLine = item;
    const box = item.parentElement;
    const r = item.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (!item.classList.contains("shot") && box.scrollHeight > box.clientHeight + 1) {
      box.scrollTop += (r.top + r.height / 2) - (b.top + b.height / 2);   // teleprompter: the line on screen sits mid-box
      return;
    }
    if (r.bottom > b.bottom) box.scrollTop += r.bottom - b.bottom + 2;
    else if (r.top < b.top) box.scrollTop -= b.top - r.top + 2;
  }

  function focusLine(lineId) {
    Object.values(state.lineEls).forEach((n) => n.classList.remove("now"));
    const li = state.lineEls[lineId];
    if (li) { li.classList.add("now"); reveal(li); }
  }

  function setPill(li, cls, text) {
    if (!li) return;
    li.classList.remove("rendering", "pass", "reject", "fixed");
    cls.split(" ").forEach((c) => c && li.classList.add(c));
    li.querySelector(".pill").textContent = text;
  }

  // scenes/critic shot update without a verdict (re-render in progress)
  function onShot(s) {
    const li = state.shotEls[s.id];
    if (!li) return;
    li.classList.remove("pass", "reject");
    li.classList.add("rendering");
    setThumb(li, s.thumb_url);
    stageLive(s.thumb_url, "Shot " + s.id + (s.attempt > 1 ? " · try " + s.attempt : ""));
    if (s.attempt > 1) li.querySelector(".pill").textContent = "TRY " + s.attempt;
    reveal(li);
  }

  const avgScore = (v) => {
    const xs = Object.values(obj(v.scores) || {}).filter(isNum);
    return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  };

  function onVerdict(d) {
    const v = d.verdict, s = obj(d.shot) || {};
    const sid = v.shot_id ?? s.id;
    const attempt = v.attempt ?? s.attempt ?? 1;
    const kind = d.kind || v.kind || "verdict";
    const key = d.event_id || (sid + ":" + (kind === "ship" ? "ship" : "a" + attempt));
    if (state.seen.has(key)) return;              // replayed history (reconnect) never double counts
    state.seen.add(key);
    if (d.seeded_flaw) markSeeded(sid, d.seeded_flaw);
    const li = state.shotEls[sid];
    const frame = v.frame_url || s.thumb_url;
    stageLive(frame, "Shot " + sid + (attempt > 1 ? " · try " + attempt : ""));

    if (kind === "ship") {                         // what ships for this shot: not a verdict, no counters
      if (v.flagged) { state.flagged.add(sid); setPill(li, "flagged", "FLAG"); if (li) li.classList.add("flagged"); }
      setThumb(li, frame);
      const fb = obj(d.fallback);
      const how = fb && fb.kind === "motion_card" ? "a motion card" : "attempt " + (s.attempt ?? attempt);
      if (!state.current) lastVerdict("Latest: ", "Shot " + sid + ": " + (v.flagged ? "shipped, flagged" : "shipped") + " (" + how + ")", v.flagged ? "r" : "p");
      renderCounters();
      return;
    }

    const pass = v.verdict === "pass";
    if (pass) state.passes++; else state.rejects++;
    if (pass && attempt > 1) state.fixed.add(sid);
    if (v.flagged) state.flagged.add(sid);
    const avg = avgScore(v);
    if (li) {
      if (pass) setPill(li, attempt > 1 ? "pass fixed" : "pass", attempt > 1 ? "FIXED" : "✓");
      else if (v.flagged) { setPill(li, "reject flagged", "FLAG"); }
      else setPill(li, "reject", "✗");
      if (v.flagged) li.classList.add("flagged");
      setThumb(li, frame);
      reveal(li);
    }
    const line = "Shot " + sid + (attempt > 1 ? " · try " + attempt : "") + ": " + (pass ? "PASS" : v.flagged ? "REJECT, ships flagged" : "REJECT") +
      (avg != null ? " · score " + fix(avg, 1) + "/5" : "");
    // the line under the hero follows the story on screen; before the first story it shows the latest verdict
    if (!state.current) lastVerdict("Latest: ", line, pass ? "p" : "r");
    renderCounters(pass ? "n-passes" : "n-rejects");

    const problems = Array.isArray(v.problems) ? v.problems : [];
    const base = { sid, attempt, problems, scores: obj(v.scores) || {}, line, cls: pass ? "p" : "r", seeded: state.seeded[sid] || d.seeded_flaw || null };
    if (!pass) {
      const before = state.beforeUrl[sid];
      state.beforeUrl[sid] = frame;
      if (v.fix_note) state.lastFix[sid] = v.fix_note;
      if (!v.flagged) queueStory({ ...base, type: "reject", before: frame, after: null, fix: v.fix_note });
      else queueStory({ ...base, type: "flagged", before: v.before_url || before, after: frame, fix: v.fix_note });
    } else if (attempt > 1) {
      queueStory({ ...base, type: "fixed", before: v.before_url || state.beforeUrl[sid], after: frame, fix: state.lastFix[sid] });
    }
  }

  function lastVerdict(label, text, cls) {
    const box = $("last-verdict");
    box.replaceChildren(el("span", null, label), el("span", cls, text));
  }

  function renderCounters(bump) {
    const set = (id, n) => { $(id).textContent = String(n); };
    set("n-rejects", state.rejects); set("n-fixed", state.fixed.size);
    set("n-passes", state.passes); set("n-flagged", state.flagged.size);
    // the four counters stay off the idle page: they appear with the first verdict
    document.querySelector(".critic-panel").classList.toggle("no-verdicts", !(state.rejects || state.passes || state.fixed.size || state.flagged.size));
    if (bump) {
      const c = $(bump).parentElement;
      c.classList.remove("bump"); void c.offsetWidth; c.classList.add("bump");
    }
  }

  function onCriticDone(d) {
    state.criticDone = true;
    const flagged = Array.isArray(d.flagged_shots) ? d.flagged_shots : [];
    flagged.forEach((sid) => state.flagged.add(sid));
    renderCounters();
    $("critic-meta").textContent = (isNum(d.retries) ? d.retries + " re-renders · " : "") + "all shots checked";
    pumpStories();
  }

  // ---- Critic moments (the hero): each reject / fix stays on screen for a moment ------------
  function queueStory(st) {
    state.stories.push(st);
    state.queue.push(st);
    if (state.queue.length > 4) state.queue.splice(0, state.queue.length - 4);  // history replay: skip ahead
    pumpStories();
  }

  function bestStory() {
    const fixedOnes = state.stories.filter((s) => s.type === "fixed");
    return fixedOnes.find((s) => s.seeded) || fixedOnes[0] ||
      [...state.stories].reverse().find((s) => s.type === "flagged") || state.stories[state.stories.length - 1] || null;
  }

  function pumpStories() {
    if (state.storyTimer) return;
    const wait = state.current ? DWELL[state.current.type] - (performance.now() - state.shownAt) : 0;
    if (wait > 0) { state.storyTimer = setTimeout(() => { state.storyTimer = null; pumpStories(); }, wait); return; }
    if (state.queue.length) { showStory(state.queue.shift()); pumpStories(); return; }
    if ((state.criticDone || state.finished) && state.current) {
      const best = bestStory();
      if (best && best !== state.current) showStory(best);
    }
  }

  function flushStories() {
    if (state.storyTimer) { clearTimeout(state.storyTimer); state.storyTimer = null; }
    state.queue = [];
    const best = bestStory();
    if (best && best !== state.current) showStory(best);
  }

  function showStory(st) {
    state.current = st; state.shownAt = performance.now();
    if (st.line) lastVerdict("Critic verdict: ", st.line, st.cls);
    const box = $("story");
    box.replaceChildren();
    const card = document.querySelector(".critic-panel");   // one flash of the card per moment
    card.classList.remove("moment-reject", "moment-fixed", "moment-flagged"); void card.offsetWidth;
    card.classList.add("moment-" + st.type);
    const head = el("div", "head");
    const tag = { reject: "REJECTED", fixed: "REJECTED → FIXED", flagged: "SHIPPED, FLAGGED" }[st.type];
    head.append(el("span", "tag " + st.type, tag), el("span", "which", "Shot " + st.sid + " · attempt " + st.attempt));
    if (st.seeded) {
      const b = el("span", "seeded", "seeded demo flaw");
      b.title = typeof st.seeded === "string" ? st.seeded : "planted on purpose for the demo";
      head.append(b);
    }
    box.append(head);
    if (st.problems.length && st.type !== "fixed") {
      const p = el("div", "problems");
      st.problems.forEach((x) => p.append(el("span", null, String(x).replace(/_/g, " "))));
      Object.entries(st.scores).forEach(([k, n]) => { if (isNum(n) && n <= 2) p.append(el("span", null, (SCORE_LABELS[k] || k) + " " + n + "/5")); });
      box.append(p);
    }
    if (st.fix) {
      const f = el("div", "fix");
      f.append(el("b", null, st.type === "fixed" ? "Fix applied: " : "Fix note: "), document.createTextNode(st.fix));
      box.append(f);
    } else if (st.type === "flagged") {
      box.append(el("div", "fix", "No retry left: the best attempt ships, flagged for review."));
    }
    const ba = el("div", "ba");
    const fig = (cls, url, cap, waitText) => {
      const f = el("figure", cls);
      const fr = el("div", "frame");
      if (!url && waitText) fr.append(el("div", "wait", waitText));
      else fr.append(frameImg(url, cap));
      f.append(fr, el("figcaption", null, cap));
      return f;
    };
    ba.append(
      fig("before", st.before, "BEFORE · rejected"),
      el("div", "arrow", "→"),
      st.type === "reject" ? fig("after", null, "AFTER", "Re-rendering with the fix…")
        : fig("after" + (st.type === "flagged" ? " flagged" : ""), st.after, st.type === "flagged" ? "LAST TRY · flagged" : "AFTER · passed"));
    box.append(ba);
    if (st.type === "reject") status("Critic rejected shot " + st.sid + ": re-rendering with the fix", "bad");
    else if (st.type === "fixed" && !state.finished) status("Shot " + st.sid + " fixed on attempt " + st.attempt, "good");
    const shot = state.shots[st.sid];
    if (shot) focusLine(shot.line_id);
  }

  // ---- film ------------------------------------------------------------------------------
  function showVideo(url, poster, opts) {
    opts = opts || {};
    const v = $("video");
    const ve = $("video-empty");
    if (isMock && !opts.library) {
      v.hidden = true; ve.hidden = false; ve.className = "video-empty err";
      ve.textContent = "Mock replay: no video file (the recorded run's film is not bundled)";
      return;
    }
    if (v.getAttribute("src") === url) return;
    if (poster) v.poster = poster;
    v.onerror = () => {
      v.hidden = true; ve.hidden = false; ve.className = "video-empty err";
      ve.textContent = opts.library ? "This video did not load (" + url + ")." : opts.guessed
        ? "This film finished earlier, but its video file is not on this server (" + url + ")."
        : "The film is ready, but the video file did not load (" + url + ").";
    };
    const label = document.querySelector(".ai-label");
    if (label) label.hidden = false;
    v.onloadeddata = () => {
      ve.hidden = true; v.hidden = false;
      if (label) label.hidden = true;   // the film burns in its own AI-generated label
      $("stage-chip").hidden = true;
    };
    v.ontimeupdate = () => syncToFilm(v.currentTime);
    v.onseeked = () => syncToFilm(v.currentTime);
    v.onended = () => syncToFilm(-1);
    v.src = url;
    ve.hidden = false; ve.className = "video-empty"; ve.textContent = "Loading the film…";
  }

  // highlight the shot (and its line) that is on screen while the film plays; t < 0 clears it
  function syncToFilm(t) {
    let sid = null;
    if (t >= 0) {
      Object.values(state.shots).forEach((s) => {
        if (isNum(s.start) && isNum(s.seconds) && t >= s.start && t < s.start + s.seconds) sid = s.id;
      });
    }
    if (sid === state.playingShot) return;
    state.playingShot = sid;
    Object.values(state.shotEls).forEach((li) => li.classList.remove("playing"));
    const li = sid != null ? state.shotEls[sid] : null;
    if (li) { li.classList.add("playing"); reveal(li); }
    const shot = sid != null ? state.shots[sid] : null;
    if (shot) focusLine(shot.line_id);
  }

  // ---- Shape dropdown: films are made 9:16; any other shape is exported (blurred sides) when the film is done ----
  async function exportChosen(id) {
    const out = $("shape-out"), fmt = $("shape") ? $("shape").value : "9:16";
    if (!out || !id || fmt === "9:16") { if (out) out.hidden = true; return; }
    out.hidden = false; out.textContent = "Making the " + fmt + " version…";
    try {
      const r = await fetch("films/" + encodeURIComponent(id) + "/export", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ format: fmt }) });
      if (!r.ok) { let why = await r.text(); try { why = JSON.parse(why).detail || why; } catch (x) { /* plain text */ } throw new Error(why); }
      const j = await r.json();
      const a = document.createElement("a");
      a.href = j.video_url; a.target = "_blank"; a.rel = "noopener"; a.textContent = "open the " + fmt + " video (" + j.width + "x" + j.height + ")";
      out.replaceChildren("Also made in " + fmt + ": ", a);
    } catch (err) { out.textContent = "Could not make the " + fmt + " version: " + err.message; }
  }

  function finish(ev) {
    const d = obj(ev.data) || {};
    state.finished = true;
    setPhase(d.fallback === true ? "prerendered" : ev.status === "done" ? "done" : "failed");
    $("stage-chip").hidden = true;
    if (isNum(ev.seconds) && ev.seconds > 0) $("elapsed").textContent = fmtTime(ev.seconds);
    updateCut();
    const prerendered = d.fallback === true;
    if (prerendered) {
      const label = String(d.fallback_label || "Pre-rendered earlier today");
      const banner = $("fallback-banner");
      banner.textContent = label + " · not a live render";
      banner.hidden = false;  // the banner shrinks the lists: keep the current items in view
      $("prerendered-tag").replaceChildren(label.toUpperCase(), el("br"), "not live");
      $("prerendered-tag").hidden = ev.status !== "done";
      const note = $("film-note");
      note.className = "ai-note prerendered";
      note.textContent = label + ": made before the demo" + (d.manual_cut ? "; the live film was cut" : "; the live film did not finish") + ". Not a live render.";
      if (ev.status === "done" && !d.from_db) {
        // the Script and Shots panels still hold the live run that was cut: do not show two films at once
        $("script-meta").textContent = ""; $("shots-meta").textContent = "";
        $("script").replaceChildren(el("li", "empty", "Pre-rendered film: its script is not loaded here" + (d.manual_cut ? " (the live run was cut)" : "")));
        $("shots").replaceChildren(el("li", "empty", "Pre-rendered film: its shot list is not loaded here"));
        state.lastShot = null; state.lastLine = null;
      }
      requestAnimationFrame(() => [state.lastShot, state.lastLine].forEach((n) => n && reveal(n)));
    }
    (Array.isArray(d.fallbacks) ? d.fallbacks : []).forEach((f) => addFallback(f && f.step, f));
    if (d.title) $("film-title").textContent = d.title;
    if (d.seeded_flaw_shot != null) markSeeded(d.seeded_flaw_shot, null);
    (Array.isArray(d.flagged_shots) ? d.flagged_shots : []).forEach((sid) => state.flagged.add(sid));
    if (!state.seen.size && isNum(d.rejects)) state.rejects = d.rejects;
    renderCounters();

    const id = ev.film_id || state.filmId;
    const fromDb = !!d.from_db;
    if (ev.status === "done" && !fromDb) exportChosen(id);   // the Shape dropdown: other screen shapes are exported once the film exists
    const ve = $("video-empty");
    if (fromDb && !state.seen.size) {   // server restarted: only the DB row is left, not the step events
      const note = "Made before the server restarted: the step-by-step details are gone, only the result is kept.";
      $("story").replaceChildren(el("div", "empty", note));
      if (ev.status === "done") STEPS.forEach((s) => { $("step-" + s).className = "step done"; });
    }
    if (ev.status === "done") {
      let url = d.video_url, guessed = false;
      if (!url && fromDb && id) { url = "/jobs/" + encodeURIComponent(id) + "/final.mp4"; guessed = true; }
      const poster = d.poster_url || (guessed ? "/jobs/" + encodeURIComponent(id) + "/poster.jpg" : null);
      if (url) showVideo(url, poster, { guessed });
      else { ve.hidden = false; ve.className = "video-empty err"; ve.textContent = "Film done, but the server sent no video link."; }
      const flagged = state.flagged.size;
      const tail = (d.fallback === true ? " · PRE-RENDERED film, not live" : "") + (flagged ? " · " + flagged + " shot(s) flagged" : "");
      if (prerendered) status((d.manual_cut ? "Cut to the pre-rendered film (not live)" : "The live film did not finish: showing the pre-rendered film") + (fromDb ? "" : " · " + fmtTime(ev.seconds)), "bad");
      else status(fromDb ? "Finished earlier" + (isNum(ev.seconds) && ev.seconds > 0 ? " in " + fmtTime(ev.seconds) : "") + tail
        : "Film done in " + fmtTime(ev.seconds) + tail, "good");
    } else {
      const err = d.error || (fromDb ? "no details: the server restarted after this film" : "unknown error");
      status("Film failed" + (d.step ? " at " + (LABELS[d.step] || d.step) : "") + ": " + err, "bad");
      $("video").hidden = true;
      ve.hidden = false; ve.className = "video-empty err";
      ve.textContent = "No film: " + err;
    }
    const last = $("status-line");
    const finalStatus = [last.textContent, last.className.replace("status-line", "").trim()];
    flushStories();
    status(finalStatus[0], finalStatus[1]);    // a queued Critic moment must not overwrite the result
    if (prerendered) {       // the aborted live run's Critic numbers must not sit next to the pre-rendered film
      $("last-verdict").replaceChildren();
      document.querySelector(".counters").classList.add("stale");
      document.querySelector(".critic-panel").classList.add("stopped");
      $("critic-meta").textContent = d.manual_cut ? "live run stopped at the cut" : "live run stopped before the end";
    }
    if (prerendered && state.current && state.current.type === "reject") {   // its "re-rendering" will never finish
      $("story").replaceChildren(el("div", "empty", "The live run stopped here. The film on the stage was pre-rendered earlier today."));
      document.querySelector(".critic-panel").classList.remove("moment-reject");
    }
    requestAnimationFrame(fitScript);
    if (source) { source.close(); source = null; }
    updateCut();
    $("go").disabled = false;
  }

  // ---- live ------------------------------------------------------------------------------
  function attach(filmId) {
    clearTimeout(retryTimer);
    state.filmId = filmId;
    let opened = false;
    const es = new EventSource("films/" + encodeURIComponent(filmId) + "/events");
    source = es;
    updateCut();
    es.onopen = () => {
      // the server replays the whole history on every connection: start from a clean slate
      if (opened) { clearFilm(true); state.filmId = filmId; status("Reconnected: catching up…"); }
      opened = true;
    };
    es.addEventListener("step", (m) => {
      try { handle(JSON.parse(m.data)); } catch (e) { console.error("bad event", m.data, e); }
    });
    es.onerror = () => {
      if (state.finished || source !== es) return;
      if (es.readyState === EventSource.CLOSED) {   // HTTP error: EventSource will not retry by itself
        es.close(); source = null;
        fetch("films/" + encodeURIComponent(filmId)).then((r) => {
          if (r.status === 404) {
            status("No film with id " + filmId + " on this server", "bad");
            const ve = $("video-empty"); ve.className = "video-empty err"; ve.textContent = "Film " + filmId + " not found";
            $("go").disabled = false;
            setPhase("failed");
          } else {
            status("Lost the event stream, retrying…", "bad");
            retryTimer = setTimeout(() => { clearFilm(true); attach(filmId); }, 2000);
          }
        }).catch(() => {
          status("Server unreachable, retrying…", "bad");
          retryTimer = setTimeout(() => { clearFilm(true); attach(filmId); }, 3000);
        });
      } else {
        status("Connection dropped, reconnecting…", "bad");
      }
    };
  }

  // T-043: Standard and Hero take minutes longer than the live demo budget; hide them unless ?tiers=all.
  // Draft stays the default; a hidden tier (e.g. shown for a reloaded Standard film) is never sent for a new film.
  function guardTiers() {
    if (params.get("tiers") === "all") return;
    Array.from($("tier").options).forEach((o) => {
      if (o.value === "draft") return;
      o.hidden = true;
      o.disabled = true;
      if (!/not for the live demo/.test(o.textContent)) o.textContent += " · not for the live demo";
    });
    if ($("tier").selectedOptions[0] && $("tier").selectedOptions[0].hidden) $("tier").value = "draft";
  }
  function liveTier() {
    const o = $("tier").selectedOptions[0];
    return o && !o.hidden && !o.disabled ? o.value : "draft";
  }
  guardTiers();

  function loadFilmRow(filmId) {
    fetch("films/" + encodeURIComponent(filmId)).then((r) => (r.ok ? r.json() : null)).then((f) => {
      if (!f) return;
      if (f.prompt && !$("prompt").value) $("prompt").value = f.prompt;
      if (f.tier) $("tier").value = f.tier;
    }).catch(() => {});
  }

  $("prompt-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const prompt = $("prompt").value.trim();
    if (!prompt) { $("prompt").focus(); return; }
    reset();
    $("go").disabled = true;
    // T-043: Enter leaves focus in #prompt, where the F handler ignores keys; blur so F cuts at once
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    setPhase("running");
    status("Sending the idea to the Writer…");
    try {
      const body = { prompt, tier: liveTier() };
      const mine = voiceChoice();          // T-055: only when "Narrate in my voice" is on; else the body is unchanged
      if (mine) { body.voice = "myvoice"; if (mine.emotion) body.emotion = mine.emotion; }
      const r = await fetch("films", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        const raw = await r.text();
        let why = raw;
        try { const j = JSON.parse(raw); if (typeof j.detail === "string") why = j.detail; } catch (x) { /* not JSON */ }
        if (r.status === 409) { const busy = new Error(why); busy.busy = true; throw busy; }   // T-065: one film at a time
        throw new Error(r.status + " " + why);
      }
      const film = await r.json();
      history.replaceState(null, "", "?film=" + encodeURIComponent(film.id));
      attach(film.id);
    } catch (err) {
      if (err.busy) status(err.message, "bad");   // T-065: the server's own sentence, no "Could not start" prefix
      else status("Could not start the film: " + err.message, "bad");
      $("go").disabled = false;
      $("prompt").focus();   // T-047: the submit blurred it; the prompt is ready to retry
      setPhase("failed");
    }
  });

  // ---- T-046: speak the prompt (Web Speech API, en-IN) -----------------------------------
  // Interim text shows in the prompt box; on the final result the text stays and focus returns to #prompt,
  // so Enter submits. No API, or an error: the button hides and typing is untouched. Nothing to do while a film runs.
  (function () {
    const SR = window.webkitSpeechRecognition || window.SpeechRecognition;
    const mic = $("mic"), box = $("prompt"), form = $("prompt-form");
    if (!SR || !mic) return;
    const label = mic.querySelector(".mic-label"), idle = box.placeholder;
    let rec = null, before = "", gotFinal = false;
    mic.hidden = false;

    const filmRunning = () => $("go").disabled || !!(source && state && !state.finished);
    function ui(on) {
      mic.classList.toggle("listening", on);
      form.classList.toggle("listening", on);
      mic.setAttribute("aria-pressed", on ? "true" : "false");
      label.hidden = !on;
      box.placeholder = on ? "Listening… say your film idea" : idle;
    }
    function giveUp(msg, hide) {
      rec = null; ui(false);
      if (!gotFinal) box.value = before;
      if (hide) mic.hidden = true;
      status(msg);
    }
    function start() {
      before = box.value; gotFinal = false;
      let r;
      try {
        r = new SR();
        r.lang = "en-IN"; r.interimResults = true; r.continuous = false; r.maxAlternatives = 1;
        r.onresult = (e) => {
          let text = "", fin = false;
          for (let i = 0; i < e.results.length; i++) { text += e.results[i][0].transcript; fin = e.results[i].isFinal; }
          box.value = text.trim();
          if (fin) { gotFinal = true; try { r.stop(); } catch (x) { /* already stopped */ } }
        };
        r.onerror = (e) => {
          if (rec !== r) return;
          const code = e && e.error;
          if (code === "no-speech") giveUp("Did not hear anything. Try again or type your idea.", false);
          else if (code === "aborted") giveUp("Waiting for a prompt", false);
          else giveUp("Mic unavailable (" + (code || "error") + "): type your idea instead.", true);
        };
        r.onend = () => {
          if (rec !== r) return;
          rec = null; ui(false);
          if (gotFinal) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
          else box.value = before;
        };
        rec = r;
        ui(true);
        r.start();
      } catch (err) {
        giveUp("Mic unavailable: type your idea instead.", true);
      }
    }
    mic.addEventListener("click", () => {
      if (rec) { try { rec.stop(); } catch (x) { /* ignore */ } return; }
      if (filmRunning()) return;
      start();
    });
    // submitting (Enter or button) while the mic is open: drop the recognizer so nothing lands in the box later
    form.addEventListener("submit", () => {
      if (!rec) return;
      const r = rec; rec = null; ui(false);
      try { r.abort(); } catch (x) { /* ignore */ }
    });
  })();

  // ---- mock replay -------------------------------------------------------------------------
  async function mock() {
    $("mock-banner").hidden = false;
    const speed = Number(params.get("speed")) || 1;
    const stop = params.has("stop") ? Number(params.get("stop")) : Infinity;
    const r = await fetch("mock_events.json");
    const m = await r.json();
    $("prompt").value = m.film.prompt;
    $("tier").value = m.film.tier;
    $("go").disabled = true;
    const last = m.events[m.events.length - 1];
    if (last.event.seconds && last.at_ms) state.clockScale = (last.event.seconds * 1000) / last.at_ms;
    m.events.forEach(({ at_ms, event }) => {
      if (at_ms > stop) return;
      const ev = JSON.parse(JSON.stringify(event));
      if (ev.step === "film" && params.get("fallback") === "1") ev.data.fallback = true;
      setTimeout(() => handle(ev), at_ms / speed);
    });
    state.clockScale *= speed;
    if (stop !== Infinity) setTimeout(() => { state.finished = true; }, stop / speed);
  }

  // ---- T-056: My voice (API contract: docs/tasks/T-055.md) -----------------------------------
  // GET /myvoice -> {available, enrolled, speaker, created, emotion_modes, default_emotion}. If that call fails or
  // available is false, the button, the drawer and the prompt-bar switch stay hidden and the page works as before.
  // The server records from this machine's own microphone: this page never captures or sends audio.
  (function () {
    const openBtn = $("mv-open"), panel = $("mv-panel"), body = $("mv-body"), toggle = $("mv-toggle"), narrate = $("mv-narrate");
    if (!openBtn || !panel || !body || !toggle || !narrate) return;
    const SAMPLE = { en: "This is my voice, made by No Cap Studios.", hi: "यह मेरी आवाज़ है, नो कैप स्टूडियोज़ की बनाई हुई।" };
    let info = null;            // last GET /myvoice
    let emotion = null;         // picked emotion mode
    let lang = "en";
    let enrol = null;           // { step: "name" | "consent" | "reference" | "saving", start: {...}, recording, quiet }
    let busy = false;           // one request at a time from this drawer
    let sure = false;           // revoke asked once
    let audio = null;           // preview playback
    let previewText = SAMPLE.en;
    let warm = false;           // the first preview loads the voice model (about 10 s)

    async function api(method, path, payload) {
      const r = await fetch(path, {
        method, headers: payload ? { "Content-Type": "application/json" } : undefined,
        body: payload ? JSON.stringify(payload) : undefined,
      });
      let j = null;
      try { j = await r.json(); } catch (e) { /* not JSON */ }
      if (!r.ok) {
        const d = j && j.detail;
        if (r.status === 403) throw new Error("Open this page on localhost to use My voice.");
        throw new Error(typeof d === "string" ? d : Array.isArray(d) && d[0] && d[0].msg ? d[0].msg : "the server said " + r.status);
      }
      return obj(j) || {};
    }

    function msg(text, ok) {
      const m = $("mv-msg");
      m.hidden = !text;
      m.textContent = text || "";
      m.className = "mv-msg" + (ok ? " ok" : "");
    }

    const btn = (text, cls, fn) => {
      const b = el("button", "mv-btn" + (cls ? " " + cls : ""), text);
      b.type = "button";
      if (busy) b.disabled = true;
      b.addEventListener("click", fn);
      return b;
    };
    const label = (text) => el("div", "mv-label", text);

    function fmtCreated(c) {
      if (c == null || c === "") return "";
      const d = isNum(c) ? new Date(c < 1e12 ? c * 1000 : c) : new Date(String(c));
      if (isNaN(d.getTime())) return String(c);
      return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    }

    function stopAudio() {
      if (audio) { try { audio.pause(); } catch (e) { /* ignore */ } audio = null; }
    }

    // ---- what the rest of the page sees ----
    function syncChrome() {
      const on = !!(info && info.available);
      openBtn.hidden = !on;
      if (!on) { panel.hidden = true; openBtn.setAttribute("aria-expanded", "false"); }
      const enrolled = on && !!info.enrolled;
      openBtn.classList.toggle("enrolled", enrolled);
      $("mv-open-label").textContent = enrolled ? "My voice" : "Add my voice";
      toggle.hidden = !enrolled;
      if (!enrolled) narrate.checked = false;
      document.querySelectorAll(".mv-narrate-mirror").forEach((c) => { c.checked = narrate.checked; });
    }
    voiceChoice = () => (info && info.available && info.enrolled && narrate.checked ? { emotion: emotion || info.default_emotion || null } : null);

    // ---- drawer ----
    function render() {
      syncChrome();
      if (!info || !info.available) return;
      const st = $("mv-status");
      st.className = "mv-status" + (info.enrolled ? " on" : "");
      const txt = el("div");
      if (info.enrolled) {
        txt.append(document.createTextNode("Enrolled" + (info.speaker ? ": " + info.speaker : "")));
        const when = fmtCreated(info.created);
        txt.append(el("small", null, (when ? "Recorded " + when + " · " : "") + "consent on file, this Mac only"));
      } else {
        txt.append(document.createTextNode("Not enrolled yet"));
        txt.append(el("small", null, "Two short recordings: your consent, then a voice sample"));
      }
      st.replaceChildren(el("span", "led"), txt);
      body.replaceChildren(...(info.enrolled ? viewEnrolled() : viewEnrol()));
    }

    function viewEnrolled() {
      const out = [];
      const modes = Array.isArray(info.emotion_modes) && info.emotion_modes.length ? info.emotion_modes.map(String) : [];
      if (!emotion || (modes.length && !modes.includes(emotion))) emotion = info.default_emotion || modes[0] || null;
      if (modes.length) {
        const seg = el("div", "mv-seg");
        seg.setAttribute("role", "radiogroup"); seg.setAttribute("aria-label", "Emotion");
        modes.forEach((m) => {
          const b = el("button", null, m);
          b.type = "button"; b.setAttribute("role", "radio"); b.setAttribute("aria-checked", m === emotion ? "true" : "false");
          b.dataset.emotion = m;
          b.addEventListener("click", () => { emotion = m; render(); });
          seg.append(b);
        });
        const wrap = el("div"); wrap.append(label("Emotion"), seg); out.push(wrap);
      }
      // preview
      const pv = el("div");
      const field = el("input", "mv-field");
      field.type = "text"; field.maxLength = 200; field.id = "mv-preview-text"; field.value = previewText;
      field.setAttribute("aria-label", "Preview text (200 characters at most)");
      field.addEventListener("input", () => { previewText = field.value; });
      const row = el("div", "mv-row");
      const langSeg = el("div", "mv-seg lang");
      langSeg.setAttribute("role", "radiogroup"); langSeg.setAttribute("aria-label", "Preview language");
      [["en", "English"], ["hi", "Hindi"]].forEach(([code, name]) => {
        const b = el("button", null, name);
        b.type = "button"; b.setAttribute("role", "radio"); b.setAttribute("aria-checked", code === lang ? "true" : "false");
        b.addEventListener("click", () => {
          if (previewText === SAMPLE[lang]) previewText = SAMPLE[code];
          lang = code; render();
        });
        langSeg.append(b);
      });
      const play = btn(audio ? "Stop" : "Preview", "primary", audio ? () => { stopAudio(); render(); } : preview);
      play.id = "mv-preview";
      if (audio) { const eq = el("span", "mv-eq"); eq.append(el("i"), el("i"), el("i")); play.prepend(eq, " "); }
      row.append(langSeg, play);
      pv.append(label("Hear it"), field, row);
      row.style.marginTop = "0.4rem";
      out.push(pv);
      // narrate switch (mirrors the one on the prompt bar)
      const sw = el("label", "mv-toggle");
      const cb = el("input", "mv-narrate-mirror"); cb.type = "checkbox"; cb.checked = narrate.checked;
      cb.addEventListener("change", () => { narrate.checked = cb.checked; syncChrome(); });
      sw.append(cb, el("span", "switch"), el("span", null, "Narrate films in my voice"));
      out.push(sw);
      out.push(el("hr", "mv-sep"));
      const rv = el("div", "mv-row");
      const del = btn(sure ? "Yes, delete my voice" : "Revoke and delete my voice", "danger" + (sure ? " sure" : ""), revoke);
      del.id = "mv-revoke";
      rv.append(del);
      if (sure) rv.append(btn("Keep it", "quiet", () => { sure = false; render(); }));
      out.push(rv);
      return out;
    }

    function viewEnrol() {
      if (!enrol) enrol = { step: "name", start: null, recording: false, quiet: null, name: "" };
      const order = ["name", "consent", "reference", "saving"];
      const at = order.indexOf(enrol.step);
      const steps = el("ol", "mv-steps");
      ["Name", "Consent", "Sample", "Done"].forEach((t, i) => steps.append(el("li", i < at ? "ok" : i === at ? "on" : "", (i + 1) + " " + t)));
      const out = [steps];
      const s = enrol.start || {};
      if (enrol.step === "name") {
        const field = el("input", "mv-field");
        field.type = "text"; field.maxLength = 80; field.id = "mv-name"; field.placeholder = "Your name"; field.value = enrol.name;
        field.setAttribute("aria-label", "Your name");
        field.addEventListener("input", () => { enrol.name = field.value; });
        field.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); startEnrol(); } });
        const wrap = el("div"); wrap.append(label("Whose voice is this?"), field);
        const go = btn("Start", "primary", startEnrol); go.id = "mv-start";
        out.push(wrap, go);
      } else if (enrol.step === "consent" || enrol.step === "reference") {
        const isConsent = enrol.step === "consent";
        const secs = isNum(isConsent ? s.consent_seconds : s.reference_seconds) ? (isConsent ? s.consent_seconds : s.reference_seconds) : null;
        const q = el("blockquote", "mv-quote", String((isConsent ? s.sentence : s.reference_prompt) || ""));
        const wrap = el("div");
        wrap.append(label(isConsent ? "Read this aloud: it is your consent" : "Now read this with energy, like telling a friend. Quiet room, fan off."), q);
        out.push(wrap);
        if (enrol.recording) {
          const rec = el("div", "mv-rec");
          rec.append(el("span", "led"), el("span", null, "Recording" + (secs ? " for " + fix(secs, 0) + " s" : "") + ": speak now"));
          const bar = el("div", "mv-bar"); const fill = el("i");
          fill.style.animationDuration = (secs || 8) + "s";
          bar.append(fill);
          out.push(rec, bar);
        } else {
          const row = el("div", "mv-row");
          const word = isConsent ? "consent" : "sample";
          const rec = btn((enrol.quiet ? "Record the " + word + " again" : "Record " + word) + (secs ? " · " + fix(secs, 0) + " s" : ""), "rec", () => record(enrol.step));
          rec.id = "mv-record";
          row.append(rec);
          if (enrol.quiet === "kept") row.append(btn("Use it anyway", "", () => advance(enrol.step)));
          row.append(btn("Cancel", "quiet", () => { enrol = null; msg(""); render(); }));
          out.push(row);
        }
      } else {
        out.push(el("div", "mv-rec", "Saving your voice on this Mac…"));
      }
      return out;
    }

    async function guarded(fn) {
      if (busy) return;
      busy = true; msg("");
      try { await fn(); } catch (err) { msg(err.message || "Something went wrong"); }
      busy = false;
      render();
    }

    function startEnrol() {
      const name = (enrol.name || "").trim();
      if (!name) { const f = $("mv-name"); if (f) f.focus(); return; }
      guarded(async () => {
        enrol.start = await api("POST", "myvoice/enrol/start", { name });
        enrol.step = "consent"; enrol.quiet = null;
      });
    }

    function record(step) {
      guarded(async () => {
        enrol.recording = true; enrol.quiet = null;
        render();
        let r;
        try { r = await api("POST", "myvoice/enrol/record", { step }); } finally { if (enrol) enrol.recording = false; }
        if (!enrol) return;
        if (r.too_quiet) {   // ok false + too_quiet: the server did not keep the clip
          enrol.quiet = r.ok === false ? "dropped" : "kept";
          throw new Error("Too quiet" + (isNum(r.peak) ? " (peak " + fix(r.peak, 2) + ")" : "") + ". Move closer to the Mac and record again.");
        }
        if (r.ok === false) { enrol.quiet = "dropped"; throw new Error("That recording did not work. Record it again."); }
        if (r.noisy) {   // kept, but the room is loud: the owner chooses
          enrol.quiet = "kept";
          throw new Error("The room is noisy (voice only " + fix(r.snr_db, 0) + " dB above the background). Switch off the fan or AC, move closer, and record again. Or use it anyway.");
        }
        await advance(step, true);
      });
    }

    async function advance(step, inside) {
      const go = async () => {
        enrol.quiet = null;
        if (step === "consent") { enrol.step = "reference"; return; }
        enrol.step = "saving";
        render();
        try {
          await api("POST", "myvoice/enrol/finish");
        } catch (err) { enrol.step = "reference"; throw err; }
        enrol = null;
        await load();
        if (info && info.enrolled) msg("Your voice is ready. Switch on “Narrate in my voice” to use it.", true);
      };
      if (inside) return go();
      return guarded(go);
    }

    function preview() {
      const text = (previewText || "").trim().slice(0, 200);
      if (!text) { const f = $("mv-preview-text"); if (f) f.focus(); return; }
      guarded(async () => {
        const p = $("mv-preview"); if (p) { p.textContent = warm ? "Making the preview…" : "Warming up the voice… about 10 s"; p.disabled = true; }
        const r = await api("POST", "myvoice/preview", { text, lang, emotion: emotion || info.default_emotion });
        warm = true;
        if (!r.audio_url) throw new Error("The server sent no preview audio");
        stopAudio();
        const a = new Audio(r.audio_url);
        audio = a;
        const end = () => { if (audio === a) { audio = null; render(); } };
        a.onended = end;
        a.onerror = () => { end(); msg("The preview audio did not load"); };
        const pr = a.play();
        if (pr && pr.catch) pr.catch(() => { end(); });
      });
    }

    function revoke() {
      if (!sure) { sure = true; render(); return; }
      guarded(async () => {
        stopAudio();
        await api("DELETE", "myvoice");
        sure = false; enrol = null; narrate.checked = false;
        await load();
        msg("Your voice and its cached audio are deleted.", true);
      });
    }

    async function load() {
      try { info = await api("GET", "myvoice"); } catch (e) { info = null; }
      if (info && info.available !== true) info = null;
    }

    function setOpen(open) {
      panel.hidden = !open;
      openBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) { sure = false; stopAudio(); }
      else { msg(""); render(); }
    }
    openBtn.addEventListener("click", () => setOpen(panel.hidden));
    $("mv-close").addEventListener("click", () => { setOpen(false); openBtn.focus(); });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !panel.hidden) { setOpen(false); openBtn.focus(); }
    });
    narrate.addEventListener("change", syncChrome);

    load().then(() => { syncChrome(); if (!panel.hidden) render(); });
  })();

  // ---- T-062: Present mode ---------------------------------------------------------------------
  // The stage container (.player) goes full screen: Fullscreen API when the browser allows it, and the same
  // layout from the body.presenting class when it does not. Space = play/pause, P or Esc = back, F does nothing.
  // Controls and the key hint show only while the mouse moves. Leaving pauses the film and restores the page.
  let present = null;   // { controls, timer }
  function presentUi(on) {
    const player = document.querySelector(".player"), v = $("video");
    if (!present) return;
    clearTimeout(present.timer);
    player.classList.toggle("show-ui", on);
    v.controls = on;
    if (on) present.timer = setTimeout(() => presentUi(false), 2500);
  }
  function enterPresent() {
    const v = $("video"), player = document.querySelector(".player");
    if (present) return;
    if (v.hidden || !v.getAttribute("src")) {
      if (!source || (state && state.finished)) status("No film on the stage yet: make one, or pick one from the Library");
      return;
    }
    ["mv-panel", "lib-panel", "ed-panel"].forEach((id) => { $(id).hidden = true; });
    ["mv-open", "lib-open", "ed-open"].forEach((id) => $(id).setAttribute("aria-expanded", "false"));
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    present = { controls: v.controls, timer: null };
    document.body.classList.add("presenting");
    presentUi(true);
    try {
      const p = player.requestFullscreen && player.requestFullscreen();
      if (p && p.catch) p.catch(() => { /* no true fullscreen (headless, no gesture): the class layout still fills the window */ });
    } catch (e) { /* same */ }
  }
  function exitPresent() {
    if (!present) return;
    const v = $("video"), player = document.querySelector(".player");
    clearTimeout(present.timer);
    v.controls = present.controls;
    present = null;
    try { v.pause(); } catch (e) { /* ignore */ }
    player.classList.remove("show-ui");
    document.body.classList.remove("presenting");
    if (document.fullscreenElement) { try { const p = document.exitFullscreen(); if (p && p.catch) p.catch(() => {}); } catch (e) { /* ignore */ } }
  }
  $("present-btn").addEventListener("click", () => (present ? exitPresent() : enterPresent()));
  document.addEventListener("fullscreenchange", () => { if (present && !document.fullscreenElement && present.wasFull) exitPresent(); else if (present && document.fullscreenElement) present.wasFull = true; });
  document.querySelector(".player").addEventListener("mousemove", () => { if (present) presentUi(true); });
  // capture phase: inside present mode these keys never reach the F handler, the form or a focused button
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    if (present) {
      if (k === "Escape" || k === "p" || k === "P") { e.preventDefault(); e.stopImmediatePropagation(); if (!e.repeat) exitPresent(); }
      else if (k === " " || k === "Spacebar") {
        e.preventDefault(); e.stopImmediatePropagation();
        if (!e.repeat) { const v = $("video"); if (v.paused) { const p = v.play(); if (p && p.catch) p.catch(() => {}); } else v.pause(); }
      } else if (k === "f" || k === "F" || k === "Enter") { e.preventDefault(); e.stopImmediatePropagation(); }
      return;
    }
    if ((k !== "p" && k !== "P") || e.repeat) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    e.preventDefault();
    enterPresent();
  }, true);

  // ---- T-062: Library (GET /library: finished films, story films and cuts under jobs/) -------------
  (function () {
    const openBtn = $("lib-open"), panel = $("lib-panel"), list = $("lib-list");
    if (!openBtn || !panel || !list) return;
    const FILM_ICON = SVG('<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M10 9l5 3-5 3z"/>');
    const msg = (text) => { const m = $("lib-msg"); m.hidden = !text; m.textContent = text || ""; };
    const running = () => !!(source && state && !state.finished);

    function pick(item) {
      if (running()) { msg("A film is being made right now. Cancel it or wait for it, then pick a video."); return false; }
      reset();
      $("go").disabled = false;
      state.finished = true;            // nothing live: no clock, no cut, no cancel
      state.filmId = null;
      setPhase("done");
      $("film-title").textContent = item.title;
      const kind = { film: "film", story: "story film", cut: "cut" }[item.kind] || "video";
      showVideo(item.video_url, item.poster_url, { library: true });
      status("From the Library: " + item.title + " (" + kind + (isNum(item.seconds) ? ", " + fmtTime(item.seconds) : "") + "). Press P to present.", "good");
      $("story").replaceChildren(el("div", "empty", "This " + kind + " was made earlier. Its step-by-step run is not shown here."));
      $("script").replaceChildren(el("li", "empty", "Made earlier: the script is not loaded for Library videos"));
      setOpen(false);
    }

    pickLibraryItem = pick;

    function render(items) {
      $("lib-count").textContent = items.length ? items.length + " videos" : "";
      if (!items.length) { list.replaceChildren(el("li", "lib-empty", "No finished films or cuts on this machine yet.")); return; }
      list.replaceChildren(...items.map((it) => {
        const li = el("li");
        const b = el("button", "lib-card"); b.type = "button"; b.dataset.id = it.id;
        b.title = it.title;
        const poster = el("span", "poster");
        if (it.poster_url) {
          const img = el("img"); img.alt = ""; img.loading = "lazy";
          img.onerror = () => { img.remove(); poster.insertAdjacentHTML("afterbegin", FILM_ICON); };
          img.src = it.poster_url;
          poster.append(img);
        } else poster.innerHTML = FILM_ICON;   // constant markup
        poster.append(el("span", "kind " + it.kind, it.kind));
        if (isNum(it.seconds)) poster.append(el("span", "len", fmtTime(it.seconds)));
        b.append(poster, el("span", "title", it.title));
        b.addEventListener("click", () => pick(it));
        li.append(b);
        return li;
      }));
    }

    async function load() {
      msg("");
      try {
        const r = await fetch("library");
        if (!r.ok) throw new Error("the server said " + r.status);
        const j = await r.json();
        const items = (Array.isArray(j && j.items) ? j.items : []).filter((it) => obj(it) && typeof it.video_url === "string" && it.video_url.startsWith("/jobs/"))
          .map((it) => ({ id: String(it.id), title: String(it.title || it.id), kind: ["film", "story", "cut"].includes(it.kind) ? it.kind : "film",
            seconds: isNum(it.seconds) ? it.seconds : null, video_url: it.video_url,
            poster_url: typeof it.poster_url === "string" && it.poster_url.startsWith("/jobs/") ? it.poster_url : null }));
        render(items);
      } catch (err) {
        list.replaceChildren();
        $("lib-count").textContent = "";
        msg("Could not read the Library: " + err.message);
      }
    }

    function setOpen(open) {
      panel.hidden = !open;
      openBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        const mv = $("mv-panel");
        if (mv && !mv.hidden) $("mv-close").click();   // one drawer at a time
        load();
      }
    }
    openBtn.addEventListener("click", () => setOpen(panel.hidden));
    $("lib-close").addEventListener("click", () => { setOpen(false); openBtn.focus(); });
    $("mv-open").addEventListener("click", () => { if (!panel.hidden) setOpen(false); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) { setOpen(false); openBtn.focus(); } });
  })();

  // ---- T-064: Editor (GET/POST /footage, POST /cuts, GET /cuts/{id}; this machine only) ---------------
  // Sources = the presenter's clips (real footage) + Library films and cuts. The timeline is an ordered list;
  // "Fill the timeline" asks the server for a plan (plan_only) and never renders. A finished cut loads on the stage.
  (function () {
    const openBtn = $("ed-open"), panel = $("ed-panel");
    if (!openBtn || !panel) return;
    let sources = [];          // {source, title, kind: "real" | "ai", sub, seconds, poster}
    let timeline = [];         // {source, title, kind, seconds, in, out, caption, fit, mute}
    let busy = false, poll = null;
    const msg = (text, ok) => { const m = $("ed-msg"); m.hidden = !text; m.textContent = text || ""; m.className = "mv-msg" + (ok ? " ok" : ""); };
    const progress = (text) => { $("ed-progress").hidden = !text; if (text) $("ed-progress-text").textContent = text; };
    const chip = (s) => el("span", "ed-chip " + s.kind, s.kind === "real" ? "real footage" : s.sub === "cut" ? "cut" : "AI film");
    const byKey = (k) => sources.find((s) => s.source === k);

    async function api(method, path, payload, raw) {
      const r = await fetch(path, raw ? { method, body: payload }
        : { method, headers: payload ? { "Content-Type": "application/json" } : undefined, body: payload ? JSON.stringify(payload) : undefined });
      let j = null;
      try { j = await r.json(); } catch (e) { /* not JSON */ }
      if (!r.ok) {
        if (r.status === 403) throw new Error("Open this page on localhost to use the Editor.");
        throw new Error(j && typeof j.detail === "string" ? j.detail : "the server said " + r.status);
      }
      return obj(j) || {};
    }

    function setBusy(on) {
      busy = on;
      ["ed-make", "ed-ask-go", "ed-add"].forEach((id) => { $(id).disabled = on; });
    }

    function renderSources() {
      const ul = $("ed-sources");
      if (!sources.length) { ul.replaceChildren(el("li", "ed-empty", "No clips or films yet. Add a clip, or make a film first.")); return; }
      ul.replaceChildren(...sources.map((s) => {
        const li = el("li");
        const b = el("button", "ed-src"); b.type = "button"; b.dataset.source = s.source; b.title = "Add to the timeline: " + s.title;
        const th = el("span", "thumb");
        if (s.poster) { const img = el("img"); img.alt = ""; img.loading = "lazy"; img.onerror = () => img.remove(); img.src = s.poster; th.append(img); }
        b.append(th, el("span", "t", s.title), el("span", "len", isNum(s.seconds) ? fmtTime(s.seconds) : ""), chip(s));
        b.addEventListener("click", () => { add(s); });
        li.append(b);
        return li;
      }));
    }

    function add(s, extra) {
      if (timeline.length >= 12) { msg("12 pieces at most in one cut."); return; }
      timeline.push(Object.assign({ source: s.source, title: s.title, kind: s.kind, sub: s.sub, seconds: s.seconds, in: null, out: null }, extra || {}));
      msg("");
      renderTimeline();
    }

    function renderTimeline() {
      const ol = $("ed-timeline");
      let total = 0, known = true;
      timeline.forEach((t) => {
        const a = isNum(t.in) ? t.in : 0, b = isNum(t.out) ? t.out : t.seconds;
        if (isNum(b)) total += Math.max(0, b - a); else known = false;
      });
      $("ed-total").textContent = timeline.length ? timeline.length + (timeline.length === 1 ? " piece" : " pieces") + (known ? " · about " + fmtTime(total) : "") : "";
      if (!timeline.length) { ol.replaceChildren(el("li", "ed-empty", "Click a source to add it here, or tell the editor what to do.")); return; }
      ol.replaceChildren(...timeline.map((t, i) => {
        const li = el("li", "ed-row");
        const name = el("span", "t", t.title); name.title = t.title + (t.caption ? " · caption: " + t.caption : "");
        const trim = el("span", "trim");
        const num = (key, ph, label) => {
          const f = el("input"); f.type = "number"; f.min = "0"; f.step = "0.1"; f.placeholder = ph; f.setAttribute("aria-label", label + " (seconds) for piece " + (i + 1));
          if (isNum(t[key])) f.value = String(t[key]);
          f.addEventListener("change", () => { const v = parseFloat(f.value); t[key] = isFinite(v) && v >= 0 ? v : null; renderTimeline(); });
          return f;
        };
        trim.append(num("in", "0", "In"), document.createTextNode("to"), num("out", isNum(t.seconds) ? fix(t.seconds, 1) : "end", "Out"));
        const ops = el("span", "ops");
        const op = (text, label, off, fn) => { const b = el("button", null, text); b.type = "button"; b.title = label; b.setAttribute("aria-label", label + " piece " + (i + 1)); b.disabled = off; b.addEventListener("click", fn); return b; };
        ops.append(
          op("↑", "Move up", i === 0, () => { timeline.splice(i - 1, 0, timeline.splice(i, 1)[0]); renderTimeline(); }),
          op("↓", "Move down", i === timeline.length - 1, () => { timeline.splice(i + 1, 0, timeline.splice(i, 1)[0]); renderTimeline(); }),
          op("×", "Remove", false, () => { timeline.splice(i, 1); renderTimeline(); }));
        li.append(el("span", "n", String(i + 1)), name, chip(t), trim, ops);
        return li;
      }));
    }

    async function loadSources() {
      const out = [];
      try {
        const f = await api("GET", "footage");
        (Array.isArray(f.items) ? f.items : []).forEach((it) => out.push({ source: String(it.source), title: String(it.name), kind: "real", sub: "footage",
          seconds: isNum(it.seconds) ? it.seconds : null, poster: typeof it.poster_url === "string" ? it.poster_url : null }));
      } catch (err) { msg(err.message); }
      try {
        const r = await fetch("library");
        const j = r.ok ? await r.json() : {};
        (Array.isArray(j.items) ? j.items : []).forEach((it) => out.push({ source: String(it.id), title: String(it.title || it.id), kind: "ai", sub: it.kind === "cut" ? "cut" : "film",
          seconds: isNum(it.seconds) ? it.seconds : null, poster: typeof it.poster_url === "string" && it.poster_url.startsWith("/jobs/") ? it.poster_url : null }));
      } catch (err) { /* the footage list still works */ }
      sources = out;
      renderSources();
    }

    async function upload(file) {
      if (!file || busy) return;
      if (!/\.(mov|mp4|m4v|webm)$/i.test(file.name)) { msg("Only .mov, .mp4, .m4v and .webm clips can be added."); return; }
      if (file.size > 300 * 1024 * 1024) { msg("That clip is larger than 300 MB."); return; }
      setBusy(true); msg(""); progress("Adding " + file.name + "…");
      try {
        const fd = new FormData(); fd.append("file", file, file.name);
        const it = await api("POST", "footage", fd, true);
        await loadSources();
        const s = byKey(it.source);
        if (s) add(s);
        msg("Added " + it.name + " (real footage, " + fmtTime(it.seconds) + ").", true);
      } catch (err) { msg("Could not add the clip: " + err.message); }
      progress(""); setBusy(false);
    }

    const cutName = () => {
      let n = $("ed-name").value.trim().replace(/[^A-Za-z0-9_.-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 40);
      if (!n) { const d = new Date(); n = "page_" + [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, "0")).join(""); }
      return n;
    };

    async function ask() {
      const text = $("ed-ask").value.trim();
      if (!text) { $("ed-ask").focus(); return; }
      if (busy) return;
      setBusy(true); msg(""); progress("The editor is reading your instruction…");
      try {
        const films = sources.filter((s) => s.kind === "ai").slice(0, 24).map((s) => s.source);
        const r = await api("POST", "cuts", { name: cutName(), ask: text, films, plan_only: true });
        const segs = r.plan && Array.isArray(r.plan.segments) ? r.plan.segments : [];
        timeline = segs.map((g) => {
          const s = byKey(g.source) || { source: g.source, title: g.source, kind: g.kind === "real" ? "real" : "ai", seconds: null };
          return { source: s.source, title: s.title, kind: s.kind, sub: s.sub, seconds: s.seconds, in: isNum(g.in) ? g.in : null, out: isNum(g.out) ? g.out : null,
            caption: g.caption || null, fit: g.fit || null, mute: g.mute || null };
        });
        renderTimeline();
        msg("The editor's plan is on the timeline (" + segs.length + " pieces" + (r.plan && r.plan.planned_by === "stub" ? ", offline planner" : "") + "). Change it, then make the cut.", true);
      } catch (err) { msg("The editor could not plan that: " + err.message); }
      progress(""); setBusy(false);
    }

    async function make() {
      if (busy) return;
      if (!timeline.length) { msg("The timeline is empty: click a source to add it."); return; }
      if (source && state && !state.finished) { msg("A film is being made right now. Cancel it or wait for it, then make the cut."); return; }
      const name = cutName();
      setBusy(true); msg(""); progress("Cutting " + timeline.length + " pieces…");
      const t0 = performance.now();
      try {
        const segments = timeline.map((t) => {
          const g = { source: t.source };
          if (isNum(t.in) && t.in > 0) g.in = t.in;
          if (isNum(t.out)) g.out = t.out;
          ["caption", "fit", "mute"].forEach((k) => { if (t[k]) g[k] = t[k]; });
          return g;
        });
        const r = await api("POST", "cuts", { name, segments });
        const done = await new Promise((resolve, reject) => {
          poll = setInterval(async () => {
            try {
              const s = await api("GET", "cuts/" + encodeURIComponent(r.id));
              progress("Cutting " + timeline.length + " pieces… " + fmtTime((performance.now() - t0) / 1000));
              if (s.status === "running") return;
              clearInterval(poll); poll = null;
              if (s.status === "done") resolve(s); else reject(new Error(s.error || "the cut failed"));
            } catch (err) { clearInterval(poll); poll = null; reject(err); }
          }, 700);
        });
        const title = name.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
        progress(""); setBusy(false);
        setOpen(false);
        // a live film started during the cut owns the stage: leave its panels alone (the cut stays in the Library)
        if (pickLibraryItem && pickLibraryItem({ id: r.id, title, kind: "cut", seconds: done.seconds, video_url: done.video_url, poster_url: null }) === false) return;
        // the pieces of this cut, in order, where the script would be
        $("script-meta").textContent = timeline.length + " pieces";
        $("script").replaceChildren(...timeline.map((t, i) => {
          const li = el("li", "line");
          li.append(el("span", "num", String(i + 1)), el("span", "txt", t.title), el("span", "beat " + (t.kind === "real" ? "payoff" : ""), t.kind === "real" ? "real footage" : "AI film"));
          return li;
        }));
        $("story").replaceChildren(el("div", "empty", "A cut made on this page from " + timeline.length + " pieces. Real footage is marked; AI films keep their label."));
        const mix = (isNum(done.real_seconds) && done.real_seconds > 0 ? "real footage " + fmtTime(done.real_seconds) : "") +
          (isNum(done.ai_seconds) && done.ai_seconds > 0 ? (done.real_seconds > 0 ? " + " : "") + "AI film " + fmtTime(done.ai_seconds) : "");
        status("Cut ready: " + title + " (" + fmtTime(done.seconds) + (mix ? ", " + mix : "") + "). Press P to present; it is in the Library.", "good");
        $("ed-name").value = "";
        return;
      } catch (err) { msg("The cut did not work: " + err.message); }
      progress(""); setBusy(false);
    }

    function setOpen(open) {
      panel.hidden = !open;
      openBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) return;
      ["mv-close", "lib-close"].forEach((id) => { const p = $(id).closest("aside"); if (p && !p.hidden) $(id).click(); });
      renderTimeline();
      loadSources();
    }
    openBtn.addEventListener("click", () => setOpen(panel.hidden));
    $("ed-close").addEventListener("click", () => { setOpen(false); openBtn.focus(); });
    ["mv-open", "lib-open"].forEach((id) => $(id).addEventListener("click", () => { if (!panel.hidden) setOpen(false); }));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden && !busy) { setOpen(false); openBtn.focus(); } });
    $("ed-add").addEventListener("click", () => $("ed-file").click());
    $("ed-file").addEventListener("change", () => { const f = $("ed-file").files[0]; $("ed-file").value = ""; upload(f); });
    $("ed-ask-go").addEventListener("click", ask);
    $("ed-ask").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); ask(); } });
    $("ed-make").addEventListener("click", make);

    // the button exists only when the editor routes answer this page (missing API or not on localhost: hidden)
    fetch("footage").then((r) => { openBtn.hidden = !r.ok; }).catch(() => { openBtn.hidden = true; });
  })();

  reset();
  if (isMock) mock().catch((e) => status("Mock replay failed: " + e.message, "bad"));
  else if (params.get("film")) { const id = params.get("film"); status("Attaching to film " + id + "…"); loadFilmRow(id); attach(id); }
})();
