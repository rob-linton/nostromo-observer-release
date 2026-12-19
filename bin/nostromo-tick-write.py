#!/usr/bin/env python3
"""nostromo-tick-write.py — every /tick end-of-tick write in ONE call (tick.md Step 8).

A tick used to spend four to six tool turns on its routine writes (decision rows, pane-state, the narrow
self-check, ORCHESTRATOR_STATUS.md, the summary build, a Read of push.json, set_harness_summary), and each
turn re-reads the XO's whole context (median ~600K tokens). This does them all from one JSON document on
stdin, in this order, and writes NOTHING unless every row is valid:

  1. confirms this session is the XO (OBSERVER_TERM_PANE_ID set, OBSERVER_TERM_SPAWN_ROLE unset, and the
     pane id == the broker's /healthz active_controller_pane_id, or, when that env id went stale in a
     broker restart, stale_pane_proof() shows the caller sits under the term owning the only controller
     pane); otherwise exit 3, nothing written;
  2. builds one decision row per snapshot lane (tick-snapshot.json): the XO's entry for that label, or,
     for a lane the XO did not list, a quiet default taken from the snapshot, allowed only when the lane is
     skipped or its suggestion is busy_progressing / queued_on_lock at confidence high (anything else
     needs the XO's own entry, so an idle lane can never be defaulted past). ts, master_plan_sha, the
     screen fields, git_remote_url and headless_state come from the snapshot, never from the XO;
  3. validates every row against tick.md's own vocabularies (Step 5 categories and the row-contract block,
     read through nostromo-instrument-lib.py, the same parser the category-vocabulary instrument uses);
  4. appends the rows (+ corrections) to orchestrator-<date>.jsonl, merges pane-state.json, appends the
     narrow self-check row, rewrites reports/orchestrator/xo-session.json (the XO's messaging address);
  5. optionally re-runs the floor (--fast), then prepends this tick's block to ORCHESTRATOR_STATUS.md and
     rewrites its header; `{{FLOOR}}` in the block becomes the newest floor-history verdict verbatim and
     `{{LANES}}` the per-lane lines;
  6. runs bin/nostromo-summary-build.py and pushes its payload with the broker's set_harness_summary tool
     over the XO's own MCP endpoint ($NOSTROMO_BROKER_MCP_URL, bearer $OBSERVER_TERM_TOKEN, never printed).

Input (stdin, JSON):
  {"lanes": {"<label>": {"category", "topic", "step", "ask", "action", "payload", "action_result",
                         "collision_heads_ups", "currently_editing", "tick_bias_applied",
                         "reasoning_summary", "pane_state": {...merged into pane-state.json}}},
   "corrections": [{"corrects": {"ts", "pane_id"}, "reason"}],
   "narrow": {"claims_checked": [{"claim", "ground_truth", "held"}], "drift_found": []},
   "status": {"headline": "<one line>", "block": "<markdown; may hold {{FLOOR}} and {{LANES}}>"},
   "session_name": "<ListAgents 'This session is <name>' — needed only when the address changed>",
   "slack_raw": <a slack_poll result, piped to bin/slack-corpus-merge.py>,
   "cursors": {"ask": "<ts>", "plan": "<ts>", "inform": "<ts>"},   (or "slack-ask-cursor.json" keys; any other key is
                                                  refused, exit 2; a null ts leaves that cursor alone)
   "refloor": false, "xo_note": "<one line>", "push": true}

Usage:
  bin/nostromo-tick-write.py --check-xo     one line: am I the XO, and my pinned address (exit 0 / 3)
  bin/nostromo-tick-write.py < tick.json    the writes (exit 0 ok, 2 invalid input, 3 not the XO)
Env (selftest): NOSTROMO_REPO_ROOT, NOSTROMO_REPORTS_DIR, NOSTROMO_STATUS_FILE, NOSTROMO_TICK_SKILL,
  NOSTROMO_SUMMARY_CMD (replaces the summary builder; must write the payload path given as its last arg).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime, importlib.util, json, os, pathlib, re, subprocess, sys, tempfile
import urllib.error, urllib.parse, urllib.request

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

REPO = lib.repo_root()
R = pathlib.Path(lib.reports_dir())
STATUS = pathlib.Path(os.environ.get("NOSTROMO_STATUS_FILE") or REPO / "ORCHESTRATOR_STATUS.md")
QUIET_OK = {"busy_progressing", "queued_on_lock"}
SHA_RE = re.compile(r"^[0-9a-f]{12,64}$")


def aw(path, text):
    """Atomic write: a reader never sees a half-written file."""
    path = pathlib.Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _proc_env(pid):
    raw = pathlib.Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
    return dict(x.split("=", 1) for x in raw.split("\0") if "=" in x)


def _proc_ppid_comm(pid):
    s = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return int(s[s.rindex(")") + 2:].split()[1]), s[s.index("(") + 1:s.rindex(")")]


def _holds_tcp_to(pid, port):
    """True when process `pid` holds an ESTABLISHED TCP socket whose remote port is `port`."""
    inodes = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        try:
            link = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if link.startswith("socket:["):
            inodes.add(link[8:-1])
    for fam in ("tcp", "tcp6"):
        try:
            lines = pathlib.Path(f"/proc/{pid}/net/{fam}").read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            c = line.split()
            if len(c) > 9 and c[9] in inodes and c[3] == "01" and int(c[2].rsplit(":", 1)[1], 16) == port:
                return True
    return False


def _broker_get(base, path, tok):
    req = urllib.request.Request(base.rstrip("/") + path, headers={"Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


def stale_pane_proof(base, env_pane, active):
    """-> (proved, detail). After a broker restart the controller term re-registers under a NEW pane id
    while its claude child keeps the old OBSERVER_TERM_PANE_ID. The broker records no term pid, so this
    proves "the caller sits under the term that owns the broker's active controller pane" from facts
    that a crew session cannot meet, every one of which must hold (anything unreadable fails closed):
      1. the caller holds OBSERVER_TERM_TOKEN (the term hands the broker bearer to controller ptys only);
      2. walking up /proc from this process, the last ancestor still carrying the same env pane id (the
         pty child, i.e. claude) has the token too and no OBSERVER_TERM_SPAWN_ROLE, and its parent is a
         `nostromo-term` process whose own environ has no pane id and no worker spawn role;
      3. the broker says the env pane id is not registered (404): it really is stale, not a second pane;
      4. the broker has exactly ONE role=controller pane, it is the active one, and its cwd is the pty
         child's cwd;
      5. that term process holds an ESTABLISHED TCP connection to the broker's port (it is connected, so
         it has a registered pane, and the only controller pane is that one)."""
    tok = os.environ.get("OBSERVER_TERM_TOKEN", "")
    if not tok:
        return False, "no OBSERVER_TERM_TOKEN (a term gives the broker bearer to controller panes only)"
    pid, child = os.getpid(), None
    for _ in range(64):
        if _proc_env(pid).get("OBSERVER_TERM_PANE_ID") != env_pane:
            break
        child = pid
        pid, _ = _proc_ppid_comm(pid)
        if pid <= 1:
            return False, "no term process above this one"
    else:
        return False, "process ancestry deeper than 64"
    if child is None:
        return False, "this process's /proc environ does not carry its OBSERVER_TERM_PANE_ID"
    term, (_, comm) = pid, _proc_ppid_comm(pid)
    if comm != "nostromo-term":
        return False, f"the pty child {child}'s parent {term} is {comm!r}, not nostromo-term"
    cenv, tenv = _proc_env(child), _proc_env(term)
    if not cenv.get("OBSERVER_TERM_TOKEN"):
        return False, f"pty child {child} holds no OBSERVER_TERM_TOKEN: not a controller pty"
    if cenv.get("OBSERVER_TERM_SPAWN_ROLE"):
        return False, f"pty child {child} carries OBSERVER_TERM_SPAWN_ROLE: a crew pty"
    if tenv.get("OBSERVER_TERM_PANE_ID"):
        return False, f"term {term}'s own environ carries a pane id: it is a pane's process, not a term"
    if tenv.get("OBSERVER_TERM_SPAWN_ROLE", "controller") != "controller":
        return False, f"term {term} is not a controller term (spawn role {tenv.get('OBSERVER_TERM_SPAWN_ROLE')})"
    code, _ = _broker_get(base, f"/panes/{env_pane}", tok)
    if code != 404:  # exactly 404: a 401, 5xx or 200 proves nothing about staleness
        return False, f"broker GET /panes/{env_pane} -> {code}, not 404 (the env pane id is not proven stale)"
    code, ctl = _broker_get(base, "/panes?role=controller", tok)
    if code != 200 or not isinstance(ctl, list):
        return False, f"broker GET /panes?role=controller -> {code}"
    if len(ctl) != 1:
        return False, f"broker has {len(ctl)} controller pane(s), not exactly one"
    if ctl[0].get("role") != "controller":
        return False, f"the listed pane's role is {ctl[0].get('role')!r}, not controller"
    if ctl[0].get("pane_id") != active:
        return False, f"the one controller pane {ctl[0].get('pane_id')} is not the active one {active}"
    pcwd, ccwd = str(ctl[0].get("cwd") or ""), os.readlink(f"/proc/{child}/cwd")
    if not os.path.isabs(pcwd) or not os.path.isabs(ccwd):  # realpath("") would be OUR cwd: vacuous
        return False, f"cwd not comparable: pane cwd {pcwd!r}, pty child {child} cwd {ccwd!r} (both must be absolute)"
    if os.path.realpath(pcwd) != os.path.realpath(ccwd):
        return False, f"active controller cwd {pcwd} is not pty child {child}'s cwd {ccwd}"
    port = urllib.parse.urlsplit(base).port
    if not port or not _holds_tcp_to(term, port):
        return False, f"term {term} holds no established connection to broker port {port}"
    return True, f"term {term} (pty child {child}) owns the only controller pane"


def check_xo():
    """-> (is_xo, reason, pane_id). pane_id is the broker's live id (it differs from the env id only when
    stale_pane_proof() proved the env id stale)."""
    pane = os.environ.get("OBSERVER_TERM_PANE_ID", "")
    if not pane:
        return False, "no OBSERVER_TERM_PANE_ID: not a term session", ""
    if os.environ.get("OBSERVER_TERM_SPAWN_ROLE"):
        return False, f"OBSERVER_TERM_SPAWN_ROLE={os.environ['OBSERVER_TERM_SPAWN_ROLE']}: a crew session", pane
    base = os.environ.get("OBSERVER_TERM_BROKER_URL", "")
    if not base:
        return False, "no OBSERVER_TERM_BROKER_URL", pane
    try:
        hz = json.load(urllib.request.urlopen(base.rstrip("/") + "/healthz", timeout=5))
    except Exception as e:  # noqa: BLE001
        return False, f"broker /healthz unreadable ({e})", pane
    active = hz.get("active_controller_pane_id")
    if active != pane:
        why = f"broker's active controller is {active}, this pane is {pane}"
        if not active:
            return False, why, pane
        try:
            proved, detail = stale_pane_proof(base, pane, active)
        except Exception as e:  # noqa: BLE001
            proved, detail = False, f"unprovable ({type(e).__name__}: {e})"
        if not proved:
            return False, f"{why}; env id not proven stale: {detail}", pane
        return True, (f"active controller; env OBSERVER_TERM_PANE_ID {pane} is stale (broker restart), "
                      f"proved: {detail}"), active
    return True, "active controller", pane


def xo_session(now, pane, session_name):
    """Rewrite xo-session.json; the name is carried while the messaging address is unchanged."""
    path = R / "xo-session.json"
    try:
        prev = json.load(open(path))
    except Exception:
        prev = {}
    addr = "uds:" + os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET", "")
    name = session_name or (prev.get("session_name") if prev.get("address") == addr else "") or ""
    doc = {"ts": now, "pane_id": pane, "address": addr, "claude_pid": os.environ.get("CLAUDE_PID", ""),
           "session_name": name or "UNKNOWN (run ListAgents and pass session_name)"}
    aw(path, json.dumps(doc, indent=1) + "\n")
    return doc


def floor_line():
    try:
        rows = (R / "instruments" / "floor-history.jsonl").read_text(errors="ignore").splitlines()
        f = json.loads([r for r in rows if r.strip()][-1])
    except Exception as e:  # noqa: BLE001
        return f"UNREAD (floor-history: {e})"
    s = f"{f.get('close_or_block')} " + ", ".join(f.get("attention") or [])
    if f.get("blocking"):
        s += " · blocking: " + ", ".join(map(str, f["blocking"]))
    if f.get("info_failing"):
        s += " · info gates failing: " + ", ".join(map(str, f["info_failing"]))
    return s + f" ({f.get('mode')}, {f.get('ts')})"


def mcp_call(tool, arguments):
    url, tok = os.environ.get("NOSTROMO_BROKER_MCP_URL", ""), os.environ.get("OBSERVER_TERM_TOKEN", "")
    if not url or not tok:
        raise RuntimeError("NOSTROMO_BROKER_MCP_URL or OBSERVER_TERM_TOKEN unset")

    def post(body, sid=None):
        h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if sid:
            h["Mcp-Session-Id"] = sid
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h)
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw, sid2 = resp.read().decode(), resp.headers.get("mcp-session-id") or ""
        ds = [l[6:] for l in raw.splitlines() if l.startswith("data: ") and l[6:].strip()]
        m = re.search(r"\{.*\}", ds[-1] if ds else raw, re.S)
        return (json.loads(m.group(0)) if m else {}), sid2

    _, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                              "clientInfo": {"name": "nostromo-tick-write", "version": "1"}}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    r, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": tool, "arguments": arguments}}, sid)
    return json.loads(r["result"]["content"][0]["text"])


CURSOR_CHANNELS = ("ask", "plan", "inform")  # the cursors the prelude reads (slack-<ch>-cursor.json)


def norm_cursors(raw):
    """-> ({file name: ts}, errors). A key is a channel name ("ask", as the prelude and --check-xo print
    it) or its file name ("slack-ask-cursor.json"); anything else is an error, never silently dropped.
    A null or empty ts leaves that cursor where it is."""
    if raw in (None, {}):
        return {}, []
    if not isinstance(raw, dict):
        return {}, [f"cursors must be an object, got {type(raw).__name__}"]
    out, errs = {}, []
    for key, ts in raw.items():
        m = re.fullmatch(r"slack-([a-z]+)-cursor\.json", str(key))
        ch = m.group(1) if m else str(key)
        if ch not in CURSOR_CHANNELS:
            errs.append(f"cursors key {key!r} is not one of {list(CURSOR_CHANNELS)} or "
                        f"slack-<{'|'.join(CURSOR_CHANNELS)}>-cursor.json")
            continue
        name = f"slack-{ch}-cursor.json"
        if name in out:
            errs.append(f"cursors names the {ch} cursor twice")
        elif ts not in (None, ""):
            out[name] = str(ts)
    return out, errs


def cursor_bounds():
    """{cursor file: newest ts the prelude read} for each channel the prelude read from the cursor now on disk.
    tick-ask-cursor-skips-on-own-post (29 Nov and 16 Dec 2026): a cursor set to the XO's own post, later than the
    newest message the prelude had read, skipped an operator message posted in between. No bound when the
    prelude's slack.out is missing, the channel was unread or unseeded, or the cursor moved since the prelude ran."""
    try:
        d = json.load(open(R / "tick-prelude" / "slack.out"))
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for ch, rec in (d.items() if isinstance(d, dict) else ()):
        if ch in CURSOR_CHANNELS and isinstance(rec, dict) and rec.get("ok") and rec.get("since"):
            name = f"slack-{ch}-cursor.json"
            try:
                disk = json.load(open(R / name)).get("since_ts")
            except Exception:  # noqa: BLE001
                disk = None
            if str(disk) == str(rec["since"]):
                out[name] = str(rec.get("latest_ts") or rec["since"])
    return out


def prev_queue():
    """The newest status block's XO queue line, verbatim, for the prelude to print: the queue is carried from the
    file, not from the XO's context, which a compaction empties (tick-xo-queue-drops-items-without-close)."""
    try:
        with open(STATUS, errors="ignore") as f:
            blocks = re.split(r"(?m)^## Tick ", f.read(65536))
    except OSError as e:
        return f"XO queue: UNREAD ({e})"
    if len(blocks) < 2:
        return "XO queue: no status block yet"
    m = re.search(r"(?m)^\*\*XO queue:\*\*(.*)$", blocks[1])
    return f"XO queue (block {blocks[1].splitlines()[0].strip()}):" + (m.group(1) if m else " NOT FOUND in that block")


def idle_str(secs):
    if not isinstance(secs, (int, float)):
        return "idle ?"
    return f"idle {int(secs) // 60}m" if secs >= 60 else f"idle {int(secs)}s"


TOPIC_META = {}          # pane_id -> {last_topic_ts, last_brief}, filled by build_rows for the pane-state write
TOPIC_STALE_MIN = 30     # two ticks: a topic carried this long is marked with its age on the lane line


def topic_age(topic_ts, now):
    """' (topic unchanged 2h05m)' when the topic was last set TOPIC_STALE_MIN or more ago, else ''."""
    try:
        mins = int((datetime.datetime.fromisoformat(now) - datetime.datetime.fromisoformat(topic_ts)).total_seconds() // 60)
    except (TypeError, ValueError):
        return ""
    if mins < TOPIC_STALE_MIN:
        return ""
    return f" (topic unchanged {mins // 60}h{mins % 60:02d}m)" if mins >= 60 else f" (topic unchanged {mins}m)"


def build_rows(doc, snap, ps, now):
    """-> (rows, lane_lines, defaulted, errors)."""
    known, verr = lib.tick_categories()
    vocabs, _fields, cerr = lib.tick_row_contract()
    if verr or cerr:
        return [], [], 0, [f"tick.md vocabulary unreadable: {verr or cerr}"]
    sha = str(snap.get("master_plan_sha") or "").strip()
    errs = [] if SHA_RE.match(sha) else [f"snapshot master_plan_sha {sha!r} is not a plan digest"]
    given = dict(doc.get("lanes") or {})
    panes = snap.get("panes") or []
    labels = {p.get("label") for p in panes}
    errs += [f"lane {l!r} is not in the snapshot" for l in given if l not in labels]
    rows, lines, defaulted = [], [], 0
    for p in panes:
        lab, pid = p.get("label"), p.get("pane_id")
        sug = p.get("suggested") or {}
        e = given.get(lab)
        if e is None:
            if p.get("skip_reason"):
                e = {"category": sug.get("category") or "unclear",
                     "reasoning_summary": f"skipped: {p['skip_reason']}"}
            elif sug.get("category") in QUIET_OK and sug.get("confidence") == "high":
                e = {"category": sug["category"], "reasoning_summary": f"quiet: {sug.get('why') or 'snapshot'}"}
            else:
                errs.append(f"lane {lab!r} needs an explicit entry (snapshot suggests "
                            f"{sug.get('category')}/{sug.get('confidence')}; only a skipped lane or a high-"
                            f"confidence {'/'.join(sorted(QUIET_OK))} lane may default)")
                continue
            defaulted += 1
        # tick-write-last-topic-overrides-broker (panel wf_b5823d: 8 lane lines frozen for 24 ticks): a topic the XO
        # did not restate was re-stamped every tick as if fresh, and a broker topic changed with set_pane_topic
        # never surfaced (the snapshot prefers the newest decision-row topic, which is this carried copy). Now the
        # XO's topic wins, then a broker topic that changed since the last tick, else the carried one with the time
        # it was first set, so the lane line can show how old it is.
        pst = ps.get(pid) or {}
        brief = str(p.get("topic_brief") or "").strip()
        if e.get("topic"):
            topic, topic_ts = e["topic"], now
        elif brief and pst.get("last_brief") and brief != pst["last_brief"]:
            topic, topic_ts = brief, now
        else:
            topic = pst.get("last_topic") or p.get("topic") or ""
            topic_ts = pst.get("last_topic_ts") or now
        TOPIC_META[pid] = {"last_topic_ts": topic_ts, **({"last_brief": brief} if brief else {})}
        sc = p.get("screen") or {}
        row = {"ts": now, "pane_id": pid, "label": lab, "category": e.get("category")}
        if sc.get("read"):
            row.update(screen_read=True, screen_hash=str(sc.get("hash") or "")[:16],
                       screen_delta_from_last=(sc.get("consecutive_same") == 1))
        else:
            row["screen_read"] = False
        row.update(topic=topic[:80], currently_editing=e.get("currently_editing") or [],
                   git_remote_url=re.sub(r"\.git$", "", str((p.get("git") or {}).get("remote") or "")),
                   action=e.get("action") or "none", payload=e.get("payload") or "",
                   action_result=e.get("action_result") or {},
                   collision_heads_ups=e.get("collision_heads_ups") or [],
                   tick_bias_applied=e.get("tick_bias_applied") or "none",
                   reasoning_summary=str(e.get("reasoning_summary") or "").strip(), master_plan_sha=sha)
        if p.get("headless"):
            row["headless_state"] = p.get("headless_state")
        if row["category"] not in known:
            errs.append(f"lane {lab!r}: category {row['category']!r} is not one of {sorted(known)}")
        for fld, allowed in vocabs.items():
            if row.get(fld) not in allowed:
                errs.append(f"lane {lab!r}: {fld} {row.get(fld)!r} is not one of {sorted(allowed)}")
        if not row["reasoning_summary"]:
            errs.append(f"lane {lab!r}: empty reasoning_summary")
        rows.append(row)
        skip = f" · SKIP {p['skip_reason']}" if p.get("skip_reason") else ""
        step = f" · {e['step']}" if e.get("step") else ""
        lines.append(f"- [{lab}] {row['category']} · {topic[:80]}{topic_age(topic_ts, now)}{step} · {idle_str(p.get('idle_for_secs'))}"
                     f" · ask: {e.get('ask') or 'none'} · {row['action']}{skip}")
    return rows, lines, defaulted, errs


def main():
    if "--check-xo" in sys.argv[1:]:
        ok, why, pane = check_xo()
        try:
            cur = json.load(open(R / "xo-session.json"))
        except Exception:
            cur = {}
        addr = "uds:" + os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET", "")
        print(f"xo: {'YES' if ok else 'NO'} ({why}) pane={pane or '-'} address={addr} pinned_name="
              f"{cur.get('session_name') if cur.get('address') == addr else 'NONE (run ListAgents)'}"
              + ("" if ok else " -> read-only run: no pane actions, Slack posts or report writes"))
        cur_ts = {}
        for n in CURSOR_CHANNELS:
            try:
                cur_ts[n] = json.load(open(R / f"slack-{n}-cursor.json")).get("since_ts")
            except Exception:
                cur_ts[n] = None
        print(f"slack cursors: ask={cur_ts['ask'] or 'unset (seed to now)'} plan={cur_ts['plan'] or 'unset'} "
              f"inform={cur_ts['inform'] or 'unset (seed to now)'}")
        print("previous " + prev_queue())
        return 0 if ok else 3
    try:
        doc = json.load(sys.stdin)
    except Exception as e:  # noqa: BLE001
        print(f"tick-write: input is not JSON ({e}); nothing written"); return 2
    ok, why, pane = check_xo()
    if not ok:
        print(f"tick-write: NOT the XO ({why}); nothing written"); return 3
    now = datetime.datetime.now().astimezone().replace(microsecond=0)
    nows = now.isoformat()
    try:
        snap = json.load(open(R / "tick-snapshot.json"))
    except Exception as e:  # noqa: BLE001
        print(f"tick-write: snapshot unreadable ({e}); nothing written"); return 2
    ps_path = R / "pane-state.json"
    try:
        ps = json.load(open(ps_path))
    except Exception:
        ps = {}
    rows, lines, defaulted, errs = build_rows(doc, snap, ps, nows)
    narrow = doc.get("narrow") or {}
    claims = narrow.get("claims_checked")
    if not isinstance(claims, list) or not claims:
        errs.append("narrow.claims_checked is empty: re-derive at least this tick's load-bearing claim")
    elif any(c.get("held") not in (True, False, "unverified") for c in claims):
        errs.append("narrow: every claim's held is true, false or \"unverified\"")
    st = doc.get("status") or {}
    if not str(st.get("headline") or "").strip() or not str(st.get("block") or "").strip():
        errs.append("status.headline and status.block are required")
    corr = doc.get("corrections") or []
    for c in corr:
        if not (c.get("corrects") or {}).get("pane_id") or len(str(c.get("reason") or "")) < 20:
            errs.append("a correction needs corrects.pane_id and a reason of >= 20 chars")
    cursors, cerrs = norm_cursors(doc.get("cursors"))
    for e in cerrs:
        print(f"tick-write: {e}", file=sys.stderr)
    errs += cerrs
    for name, bound in cursor_bounds().items():
        try:
            if name in cursors and float(cursors[name]) > float(bound):
                print(f"tick-write: {name} {cursors[name]} is later than the newest message the prelude read "
                      f"({bound}); set to {bound} so nothing posted in between is skipped")
                cursors[name] = bound
        except ValueError:
            errs.append(f"cursors {name}: {cursors[name]!r} is not a Slack ts")
    if errs:
        print("tick-write: INVALID, nothing written:\n  " + "\n  ".join(errs)); return 2

    with open(R / f"orchestrator-{now.date().isoformat()}.jsonl", "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
        for c in corr:
            f.write(json.dumps({"row_type": "correction", "corrects": c["corrects"], "reason": c["reason"],
                                "ts": nows}) + "\n")
    live = {p.get("pane_id") for p in snap.get("panes") or []}
    if live:
        ps = {k: v for k, v in ps.items() if k in live}
    for r in rows:
        e = ps.get(r["pane_id"]) or {}
        e.update(label=r["label"], last_categories=(e.get("last_categories") or [])[-4:] + [r["category"]],
                 last_topic=r["topic"], **TOPIC_META.get(r["pane_id"], {}))
        e.update((doc.get("lanes") or {}).get(r["label"], {}).get("pane_state") or {})
        ps[r["pane_id"]] = e
    aw(ps_path, json.dumps(ps, indent=1) + "\n")
    with open(R / "adversarial-narrow.jsonl", "a") as f:
        f.write(json.dumps({"ts": nows, "phase": "narrow", "tick": nows, "claims_checked": claims,
                            "drift_found": narrow.get("drift_found") or []}) + "\n")
    xs = xo_session(nows, pane, doc.get("session_name"))
    if doc.get("slack_raw"):
        subprocess.run([sys.executable, str(REPO / "bin" / "slack-corpus-merge.py")], cwd=str(REPO),
                       input=doc["slack_raw"] if isinstance(doc["slack_raw"], str) else json.dumps(doc["slack_raw"]),
                       capture_output=True, text=True, timeout=60)
    for name, ts in cursors.items():
        aw(R / name, json.dumps({"since_ts": ts}) + "\n")

    if doc.get("refloor"):
        subprocess.run([sys.executable, str(REPO / "bin" / "nostromo-floor.py"), "--fast"],
                       cwd=str(REPO), capture_output=True, timeout=600)
    stamp = now.strftime("%Y-%m-%d %H:%M %Z")
    block = str(st["block"]).replace("{{FLOOR}}", floor_line()).replace("{{LANES}}", "\n".join(lines))
    try:
        old = STATUS.read_text()
    except Exception:
        old = ""
    if old.startswith("# Orchestrator status"):
        old = old.split("\n", 1)[1] if "\n" in old else ""
    aw(STATUS, f"# Orchestrator status — {stamp} — {st['headline'].strip()}\n\n## Tick {stamp}\n"
               f"{block.strip()}\n\n{old.lstrip()}")

    push = "skipped"
    if doc.get("push", True):
        out = R / "tick-write-push.json"
        cmd = (os.environ["NOSTROMO_SUMMARY_CMD"].split() if os.environ.get("NOSTROMO_SUMMARY_CMD") else
               [sys.executable, str(REPO / "bin" / "nostromo-summary-build.py"), "--xo-note",
                str(doc.get("xo_note") or "")[:300], "--push-out"]) + [str(out)]
        b = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True, timeout=300)
        if b.returncode != 0 or not out.exists():
            push = f"FAILED: summary build rc={b.returncode} {b.stderr.strip()[-200:]}"
        else:
            for l in b.stdout.strip().splitlines()[-2:]:
                print("  " + l)
            try:
                res = mcp_call("set_harness_summary", {"summary_json": out.read_text()})
                push = "ok" if res.get("ok") else f"REJECTED: {res.get('error')}"
            except Exception as e:  # noqa: BLE001
                push = f"FAILED: {e}"
        if push != "ok":
            push += " (harness-summary.json on disk is the backstop)"
    print(f"tick-write: {len(rows)} rows ({defaulted} quiet defaults), {len(corr)} corrections, pane-state, "
          f"narrow ({len(claims)} claims), status block {stamp}, xo-session {xs['session_name']}; "
          f"summary push {push}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
