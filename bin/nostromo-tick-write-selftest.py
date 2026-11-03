#!/usr/bin/env python3
"""Selftest for bin/nostromo-tick-write.py (the one-call end-of-tick writer).

Runs the writer end to end against fixtures it owns: a temp reports dir, a temp ORCHESTRATOR_STATUS.md, the
REAL tick.md (so the row vocabularies are the ones the category-vocabulary instrument reads), and one stub
HTTP server playing the broker (/healthz and the /mcp set_harness_summary call). It never touches the live
reports dir or broker.

  T1  --check-xo says NO for a plain terminal, a crew pane and a pane that is not the active controller,
      and YES for the active controller
  T2  a session that is not the XO writes nothing (exit 3)
  T3  a quiet tick: lanes={} defaults every busy/high lane from the snapshot; rows carry every
      row-contract field, ts/master_plan_sha/screen fields from the snapshot, valid vocabularies
  T4  an idle_prompt lane cannot be defaulted (directive 1): exit 2 and NOTHING written
  T5  an off-vocabulary category or action is refused: exit 2 and nothing written
  T6  the status block goes first under a rewritten header, older blocks kept, {{FLOOR}} and {{LANES}} filled
  T7  pane-state merges and drops a pane gone from the fleet; narrow row appended; cursors written
  T8  xo-session.json: address and pane from the env; the session name carried while the address is unchanged
  T9  the summary payload reaches set_harness_summary over MCP with the bearer token

Usage: bin/nostromo-tick-write-selftest.py   (exit 0 = pass). NOSTROMO_TICK_WRITE overrides the script
under test (used to prove a case goes red on a mutated copy).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, pathlib, shutil, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
SCRIPT = os.environ.get("NOSTROMO_TICK_WRITE") or str(HERE / "nostromo-tick-write.py")
PASS = FAIL = 0
CALLS = []
ACTIVE = {"id": "pane-xo"}


def ok(c, msg):
    global PASS, FAIL
    if c:
        PASS += 1; print(f"PASS  {msg}")
    else:
        FAIL += 1; print(f"FAIL  {msg}")


class H(BaseHTTPRequestHandler):
    def _send(self, obj, hdr=None):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        for k, v in (hdr or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send({"ok": True, "active_controller_pane_id": ACTIVE["id"]})
        self.send_response(404); self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        CALLS.append({"auth": self.headers.get("Authorization"), "sid": self.headers.get("Mcp-Session-Id"),
                      "body": body})
        if body.get("method") == "initialize":
            return self._send({"jsonrpc": "2.0", "id": 1, "result": {}}, {"mcp-session-id": "sid-1"})
        if body.get("method") == "tools/call":
            return self._send({"jsonrpc": "2.0", "id": 2,
                               "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]}})
        self.send_response(202); self.end_headers()

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"

T = pathlib.Path(tempfile.mkdtemp(prefix="tick-write-selftest-"))
RD, ST = T / "reports", T / "ORCHESTRATOR_STATUS.md"
(RD / "instruments").mkdir(parents=True)
SUMCMD = T / "fake-summary.py"
SUMCMD.write_text("import sys,json\nopen(sys.argv[-1],'w').write(json.dumps({'schema':'nostromo.harness-summary/1'}))\n"
                  "print('summary written: fake')\n")


def pane(label, pid, cat, conf="high", read=True, headless=False, skip=None):
    return {"pane_id": pid, "label": label, "headless": headless, "headless_state": "working" if headless else None,
            "topic": f"{label} topic", "idle_for_secs": 5, "skip_reason": skip,
            "screen": {"read": read, "hash": "abcdef0123456789ffff", "consecutive_same": 1},
            "git": {"remote": "https://github.com/x/y.git"},
            "suggested": {"category": cat, "confidence": conf, "why": "turn in flight"}}


def reset(panes):
    for f in RD.glob("*"):
        if f.is_file():
            f.unlink()
    (RD / "tick-snapshot.json").write_text(json.dumps({"master_plan_sha": "379921427223", "panes": panes}))
    (RD / "pane-state.json").write_text(json.dumps({"gone-pane": {"label": "old"},
                                                    "p1": {"label": "w1", "last_categories": ["idle_prompt"]}}))
    (RD / "instruments" / "floor-history.jsonl").write_text(json.dumps(
        {"ts": "2026-11-03T17:19:26+11:00", "close_or_block": "ATTENTION", "blocking": [], "mode": "advisory",
         "attention": ["claim-vs-rerun:FAIL"]}) + "\n")
    ST.write_text("# Orchestrator status — 2026-11-03 17:08 AEDT — old headline\n\n## Tick 2026-11-03 17:08 AEDT\nOLD BLOCK\n")
    CALLS.clear()


def env(pane_id="pane-xo", role=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("OBSERVER_TERM", "NOSTROMO_", "CLAUDE_"))}
    e.update(NOSTROMO_REPO_ROOT=str(REPO), NOSTROMO_REPORTS_DIR=str(RD), NOSTROMO_STATUS_FILE=str(ST),
             NOSTROMO_SUMMARY_CMD=f"{sys.executable} {SUMCMD}", OBSERVER_TERM_BROKER_URL=BASE,
             NOSTROMO_BROKER_MCP_URL=BASE + "/mcp", OBSERVER_TERM_TOKEN="mock-id",
             CLAUDE_CODE_MESSAGING_SOCKET="/run/user/1000/cc-socks/42.sock", CLAUDE_PID="42")
    if pane_id:
        e["OBSERVER_TERM_PANE_ID"] = pane_id
    if role:
        e["OBSERVER_TERM_SPAWN_ROLE"] = role
    return e


def run(doc=None, args=(), **kw):
    p = subprocess.run([sys.executable, SCRIPT, *args], input=json.dumps(doc) if doc is not None else "",
                       capture_output=True, text=True, env=env(**kw), timeout=60)
    return p.returncode, p.stdout + p.stderr


def rows():
    out = []
    for f in RD.glob("orchestrator-*.jsonl"):
        out += [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
    return out


def base_doc(**over):
    d = {"lanes": {}, "narrow": {"claims_checked": [{"claim": "all lanes progressing", "ground_truth": "snapshot",
                                                     "held": True}], "drift_found": []},
         "status": {"headline": "all quiet", "block": "**Needs the operator:** none.\n**Lanes:**\n{{LANES}}\n**Floor:** {{FLOOR}}"},
         "cursors": {"slack-ask-cursor.json": "1793670452.580109"}, "session_name": "nostromo-observer-f7"}
    d.update(over)
    return d


QUIET = [pane("w1", "p1", "busy_progressing"), pane("w2", "p2", "queued_on_lock", read=False, headless=True)]

# T1 ------------------------------------------------------------------------------------------------
reset(QUIET)
rc, out = run(args=["--check-xo"], pane_id=None); ok(rc == 3 and "xo: NO" in out, "T1 plain terminal (no pane id) is not the XO")
rc, out = run(args=["--check-xo"], role="worker"); ok(rc == 3 and "crew session" in out, "T1 a crew pane is not the XO")
rc, out = run(args=["--check-xo"], pane_id="pane-other"); ok(rc == 3 and "active controller is pane-xo" in out,
                                                            "T1 a term pane that is not the broker's active controller is not the XO")
rc, out = run(args=["--check-xo"]); ok(rc == 0 and "xo: YES" in out and "slack cursors:" in out, "T1 the active controller is the XO")

# T2 ------------------------------------------------------------------------------------------------
reset(QUIET)
rc, out = run(base_doc(), pane_id="pane-other")
ok(rc == 3 and not rows() and "OLD BLOCK" in ST.read_text().splitlines()[3] and not (RD / "xo-session.json").exists(),
   "T2 a non-XO session writes nothing")

# T3 ------------------------------------------------------------------------------------------------
sys.path.insert(0, str(HERE))
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("lib", HERE / "nostromo-instrument-lib.py")
lib = importlib.util.module_from_spec(_s); _s.loader.exec_module(lib)
known, _ = lib.tick_categories()
vocabs, fields, cerr = lib.tick_row_contract()
reset(QUIET)
rc, out = run(base_doc())
rs = rows()
ok(rc == 0 and len(rs) == 2, f"T3 quiet tick writes one row per lane (rc={rc}: {out.strip()[-300:]})")
if len(rs) == 2:
    r1, r2 = rs
    missing = [f for f in fields if f not in r1 and f not in ("with", "file")]  # collision_heads_ups subfields
    ok(not missing and not cerr, f"T3 a screen-read row carries every row-contract field (missing {missing})")
    ok(all(r["category"] in known and all(r.get(f) in v for f, v in vocabs.items()) for r in rs),
       "T3 categories and closed vocabularies are tick.md's own")
    ok(r1["master_plan_sha"] == "379921427223" and r1["screen_hash"] == "abcdef0123456789"
       and r1["screen_delta_from_last"] is True and r1["git_remote_url"] == "https://github.com/x/y",
       "T3 sha, screen and remote come from the snapshot")
    ok(r2["screen_read"] is False and "screen_hash" not in r2 and r2["headless_state"] == "working",
       "T3 an unread screen writes screen_read:false only; a headless lane records headless_state")
    ok(r1["ts"] == r2["ts"] and r1["action"] == "none", "T3 one ts for the tick; defaults take no action")

# T4 ------------------------------------------------------------------------------------------------
reset(QUIET + [pane("w3", "p3", "idle_prompt")])
rc, out = run(base_doc())
ok(rc == 2 and not rows() and "w3" in out and "OLD BLOCK" in ST.read_text().splitlines()[3],
   "T4 an idle lane cannot be defaulted past: nothing written")
doc = base_doc(lanes={"w3": {"category": "idle_prompt", "action": "send_input", "payload": "continue",
                             "action_result": {"ok": True}, "reasoning_summary": "idle with plan work; nudged"}})
rc, out = run(doc)
ok(rc == 0 and len(rows()) == 3 and rows()[2]["action"] == "send_input", "T4 with an explicit entry the idle lane is written")

# T5 ------------------------------------------------------------------------------------------------
for bad, what in (({"category": "waiting_for_ci", "reasoning_summary": "x"}, "category"),
                  ({"category": "busy_progressing", "action": "nudge", "reasoning_summary": "x"}, "action"),
                  ({"category": "busy_progressing", "reasoning_summary": ""}, "empty reasoning")):
    reset(QUIET)
    rc, out = run(base_doc(lanes={"w1": bad}))
    ok(rc == 2 and not rows(), f"T5 an invalid {what} is refused and nothing is written")

# T6/T7/T8/T9 -------------------------------------------------------------------------------------------
reset(QUIET)
rc, out = run(base_doc(lanes={"w1": {"category": "busy_progressing", "ask": "D12 key length (XO decides)",
                                     "reasoning_summary": "working", "pane_state": {"busy_stuck_stage": 0}}}))
st = ST.read_text().splitlines()
ok(rc == 0 and st[0].startswith("# Orchestrator status — ") and st[0].endswith("— all quiet")
   and st[2].startswith("## Tick ") and "OLD BLOCK" in st and st.index("OLD BLOCK") > 3
   and "old headline" not in st[0], "T6 new block first under a rewritten header; older block kept")
txt = ST.read_text()
ok("ATTENTION claim-vs-rerun:FAIL (advisory" in txt and "{{" not in txt
   and "- [w1] busy_progressing · w1 topic · idle 5s · ask: D12 key length (XO decides) · none" in txt,
   "T6 {{FLOOR}} is the floor verdict verbatim; {{LANES}} lines carry the ask")
ps = json.loads((RD / "pane-state.json").read_text())
ok("gone-pane" not in ps and ps["p1"]["last_categories"] == ["idle_prompt", "busy_progressing"]
   and ps["p1"]["busy_stuck_stage"] == 0 and "p2" in ps, "T7 pane-state merged; a pane gone from the fleet dropped")
nr = [json.loads(l) for l in (RD / "adversarial-narrow.jsonl").read_text().splitlines()]
ok(len(nr) == 1 and nr[0]["phase"] == "narrow" and nr[0]["claims_checked"][0]["held"] is True, "T7 narrow row appended")
ok(json.loads((RD / "slack-ask-cursor.json").read_text()) == {"since_ts": "1793670452.580109"}, "T7 Slack cursor written")
xs = json.loads((RD / "xo-session.json").read_text())
ok(xs["address"] == "uds:/run/user/1000/cc-socks/42.sock" and xs["pane_id"] == "pane-xo"
   and xs["session_name"] == "nostromo-observer-f7" and xs["claude_pid"] == "42", "T8 xo-session.json pinned")
d2 = base_doc(); d2.pop("session_name")
rc, out = run(d2)
ok(json.loads((RD / "xo-session.json").read_text())["session_name"] == "nostromo-observer-f7",
   "T8 the session name is carried while the address is unchanged")
tc = [c for c in CALLS if c["body"].get("method") == "tools/call"]
ok(rc == 0 and tc and tc[-1]["body"]["params"]["name"] == "set_harness_summary"
   and json.loads(tc[-1]["body"]["params"]["arguments"]["summary_json"])["schema"] == "nostromo.harness-summary/1"
   and tc[-1]["auth"] == "Bearer mock-id" and tc[-1]["sid"] == "sid-1" and "summary push ok" in out,
   "T9 the summary payload reaches set_harness_summary over MCP with the bearer token")
ok("mock-id" not in out, "T9 the token is never printed")

shutil.rmtree(T, ignore_errors=True)
print(f"---- pass={PASS} fail={FAIL}")
sys.exit(1 if FAIL else 0)
