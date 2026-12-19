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
  T10 a stale env pane id (broker restart) passes only under the nostromo-term that owns the broker's only
      controller pane (real process tree); a worker, a non-term parent, a disconnected term, a still-
      registered id, two controllers or another cwd stay NO; broker down stays NO and writes nothing
  T11 cursors: "ask" and "slack-plan-cursor.json" keys both move a cursor; an unknown key is refused
      (stderr, exit 2, nothing written); a null ts leaves the cursor alone

Usage: bin/nostromo-tick-write-selftest.py   (exit 0 = pass). NOSTROMO_TICK_WRITE overrides the script
under test (used to prove a case goes red on a mutated copy).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, pathlib, shutil, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
SCRIPT = os.environ.get("NOSTROMO_TICK_WRITE") or str(HERE / "nostromo-tick-write.py")
PASS = FAIL = 0
CALLS = []
ACTIVE = {"id": "pane-xo"}
BROKER = {"controllers": [], "registered": set(), "status": {}}  # GET /panes?role=controller and /panes/<id>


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
        if self.path.startswith("/panes"):
            forced = BROKER["status"].get(self.path[len("/panes/"):])
            if forced:  # a forced status for GET /panes/<id> (500, 401 ...)
                self.send_response(forced); self.end_headers(); return
            if self.headers.get("Authorization") != "Bearer mock-id":
                self.send_response(401); self.end_headers(); return
            if self.path == "/panes?role=controller":
                return self._send(BROKER["controllers"])
            if self.path[len("/panes/"):] in BROKER["registered"]:
                return self._send({"pane_id": self.path[len("/panes/"):]})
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


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)  # threading: a fake term holds a connection open
srv.daemon_threads = True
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

# T10 -----------------------------------------------------------------------------------------------
# A real process tree, as on the box: a process named nostromo-term (python exec'd through a symlink of that
# name, so /proc/<pid>/stat comm is nostromo-term) with no pane id in its environ, optionally holding a TCP
# connection to the broker port (the term's WS), runs the pty child ("claude": a python shim in PANECWD)
# whose env carries the pane id, which runs the script under test.
FAKE_TERM = T / "fake_term.py"
FAKE_TERM.write_text(
    "import json, socket, subprocess, sys\n"
    "spec = json.load(open(sys.argv[1]))\n"
    "s = socket.create_connection(('127.0.0.1', spec['port'])) if spec['port'] else None\n"
    "if s and spec.get('half_close'):  # the broker answers and closes; we never close: CLOSE_WAIT\n"
    "    import time; s.sendall(b'GET /healthz HTTP/1.0\\r\\n\\r\\n'); time.sleep(0.5)\n"
    "p = subprocess.run(spec['cmd'], env=spec['env'], cwd=spec['cwd'], input=sys.stdin.read(),\n"
    "                   capture_output=True, text=True, timeout=60)\n"
    "sys.stdout.write(p.stdout + p.stderr); sys.exit(p.returncode)\n")
(T / "bin").mkdir()
TERM_EXE = T / "bin" / "nostromo-term"
TERM_EXE.symlink_to(sys.executable)
PANECWD = T / "ctl-clone"
PANECWD.mkdir()
# The pty child ("claude"). SELFTEST_GC lets the script under it run with an env that differs from the pty
# child's own (/proc environ), so a check on the pty child is tested apart from the caller's env checks.
SHIM = ("import json, os, subprocess, sys; e = dict(os.environ); g = json.loads(e.pop('SELFTEST_GC', '{}'))\n"
        "for k in g.get('drop', []): e.pop(k, None)\n"
        "e.update(g.get('set', {})); sys.exit(subprocess.call(sys.argv[1:], env=e))")


def tree(args=(), doc=None, child=None, term_role=None, connect=True, named=True, broker=BASE,
         term_env=None, gc=None, half_close=False):
    """Run the script under a fake term; child is the pty child env (default: the XO's, pane-old);
    term_env is added to the term's environ; gc = {"set": {...}, "drop": [...]} edits the env of the
    script under the pty child (not the pty child's own); half_close leaves the term's broker socket
    in CLOSE_WAIT."""
    ce = child if child is not None else env(pane_id="pane-old")
    ce["OBSERVER_TERM_BROKER_URL"] = broker
    if gc:
        ce["SELFTEST_GC"] = json.dumps(gc)
    te = {k: v for k, v in os.environ.items() if not k.startswith(("OBSERVER_TERM", "NOSTROMO_", "CLAUDE_"))}
    if term_role:
        te["OBSERVER_TERM_SPAWN_ROLE"] = term_role
    te.update(term_env or {})
    spec = T / "spec.json"
    spec.write_text(json.dumps({"port": srv.server_port if connect else 0, "env": ce, "cwd": str(PANECWD),
                                "half_close": half_close,
                                "cmd": [sys.executable, "-c", SHIM, sys.executable, SCRIPT, *args]}))
    exe = str(TERM_EXE) if named else sys.executable
    p = subprocess.run([exe, str(FAKE_TERM), str(spec)], input=json.dumps(doc) if doc is not None else "",
                       capture_output=True, text=True, env=te, timeout=90)
    return p.returncode, p.stdout + p.stderr


def broker_after_restart(ncontrollers=1, cwd=None, old_registered=False, role="controller", listed_id="pane-new",
                         old_status=None):
    ACTIVE["id"] = "pane-new"
    BROKER["controllers"] = [{"pane_id": listed_id, "role": role, "cwd": str(PANECWD if cwd is None else cwd)}] + \
        [{"pane_id": f"pane-ctl{i}", "role": "controller", "cwd": "/elsewhere"} for i in range(1, ncontrollers)]
    BROKER["registered"] = {"pane-new"} | ({"pane-old"} if old_registered else set())
    BROKER["status"] = {"pane-old": old_status} if old_status else {}


broker_after_restart()
rc, out = run(args=["--check-xo"], pane_id="pane-old")
ok(rc == 3 and "xo: NO" in out and "not proven stale" in out,
   "T10 a stale env id with no term above the caller stays NO (the proof needs the process tree)")
rc, out = tree(args=["--check-xo"])
ok(rc == 0 and "xo: YES" in out and "pane=pane-new" in out and "pane-old is stale" in out,
   f"T10 stale env id under the term owning the only controller pane is the XO ({out.strip()[:300]})")
reset(QUIET); broker_after_restart()
rc, out = tree(doc=base_doc())
xs = json.loads((RD / "xo-session.json").read_text()) if (RD / "xo-session.json").exists() else {}
ok(rc == 0 and len(rows()) == 2 and xs.get("pane_id") == "pane-new",
   f"T10 the tick write goes through and pins the broker's live pane id (rc={rc}: {out.strip()[-200:]})")
rc, out = tree(args=["--check-xo"], child=env(pane_id="pane-old", role="worker"))
ok(rc == 3 and "crew session" in out, "T10 a worker pty child (OBSERVER_TERM_SPAWN_ROLE=worker) is NO")
wk = env(pane_id="pane-old"); wk.pop("OBSERVER_TERM_TOKEN"); wk.pop("NOSTROMO_BROKER_MCP_URL")
rc, out = tree(args=["--check-xo"], child=wk, term_role="worker")
ok(rc == 3 and "OBSERVER_TERM_TOKEN" in out, "T10 a worker pane (no broker token) is NO")
rc, out = tree(args=["--check-xo"], term_role="worker")
ok(rc == 3 and "not a controller term" in out, "T10 even holding a token, a child of a worker term is NO")
rc, out = tree(args=["--check-xo"], named=False)
ok(rc == 3 and "not nostromo-term" in out, "T10 a parent that is not a nostromo-term process is NO")
rc, out = tree(args=["--check-xo"], connect=False)
ok(rc == 3 and "no established connection" in out, "T10 a term not connected to the broker is NO")
broker_after_restart(old_registered=True)
rc, out = tree(args=["--check-xo"])
ok(rc == 3 and "not 404" in out, "T10 an env pane id the broker still has registered is not stale: NO")
broker_after_restart(ncontrollers=2)
rc, out = tree(args=["--check-xo"])
ok(rc == 3 and "2 controller pane(s)" in out, "T10 two controller panes: ownership unprovable, NO")
broker_after_restart(cwd="/elsewhere")
rc, out = tree(args=["--check-xo"])
ok(rc == 3 and "cwd" in out, "T10 the active controller in another cwd is not this term's pane: NO")
# Each case below passes every other condition and fails for its own reason.
broker_after_restart()
rc, out = tree(args=["--check-xo"], gc={"drop": ["OBSERVER_TERM_TOKEN"]})
ok(rc == 3 and "no OBSERVER_TERM_TOKEN (a term gives" in out, "T10 the caller holds no token (its pty child does): NO")
nt = env(pane_id="pane-old"); nt.pop("OBSERVER_TERM_TOKEN")
rc, out = tree(args=["--check-xo"], child=nt, gc={"set": {"OBSERVER_TERM_TOKEN": "mock-id"}})
ok(rc == 3 and "holds no OBSERVER_TERM_TOKEN: not a controller pty" in out,
   "T10 the caller has the token but the pty child does not: NO")
rc, out = tree(args=["--check-xo"], child=env(pane_id="pane-old", role="controller"),
               gc={"drop": ["OBSERVER_TERM_SPAWN_ROLE"]})
ok(rc == 3 and "carries OBSERVER_TERM_SPAWN_ROLE" in out, "T10 the pty child carries a spawn role: NO")
rc, out = tree(args=["--check-xo"], term_env={"OBSERVER_TERM_PANE_ID": "pane-termown"})
ok(rc == 3 and "own environ carries a pane id" in out, "T10 the term's own environ carries a pane id: NO")
for code in (500, 401):
    broker_after_restart(old_status=code)
    rc, out = tree(args=["--check-xo"])
    ok(rc == 3 and f"-> {code}, not 404" in out, f"T10 GET /panes/<env id> -> {code} (only an exact 404 is stale): NO")
broker_after_restart()
rc, out = tree(args=["--check-xo"], half_close=True)
ok(rc == 3 and "no established connection" in out,
   "T10 the term's only broker socket is not ESTABLISHED (CLOSE_WAIT): NO")
broker_after_restart(role="worker")
rc, out = tree(args=["--check-xo"])
ok(rc == 3 and "role is 'worker', not controller" in out, "T10 the listing's single pane is not role=controller: NO")
broker_after_restart(listed_id="pane-zzz")
rc, out = tree(args=["--check-xo"])
ok(rc == 3 and "is not the active one" in out, "T10 the listing's one controller is not the active pane: NO")
for bad in ("", "."):
    broker_after_restart(cwd=bad)
    rc, out = tree(args=["--check-xo"])
    ok(rc == 3 and "cwd not comparable" in out,
       f"T10 a controller pane cwd {bad!r} is not an absolute path (realpath would be the caller's cwd): NO")
broker_after_restart()
_s = __import__("socket").socket(); _s.bind(("127.0.0.1", 0)); DEAD = f"http://127.0.0.1:{_s.getsockname()[1]}"; _s.close()
rc, out = tree(args=["--check-xo"], broker=DEAD)
ok(rc == 3 and "xo: NO" in out and "/healthz unreadable" in out, "T10 broker down: NO, unchanged")
reset(QUIET); broker_after_restart()
rc, out = tree(doc=base_doc(), broker=DEAD)
ok(rc == 3 and not rows() and not (RD / "xo-session.json").exists(), "T10 broker down: the tick write writes nothing")
ACTIVE["id"] = "pane-xo"; BROKER.update(controllers=[], registered=set(), status={})

# T11 -----------------------------------------------------------------------------------------------
def cursor(ch):
    f = RD / f"slack-{ch}-cursor.json"
    return json.loads(f.read_text()) if f.exists() else None


reset(QUIET)
rc, out = run(base_doc(cursors={"ask": "1793796927.000100", "slack-plan-cursor.json": "1793796900.5"}))
ok(rc == 0 and cursor("ask") == {"since_ts": "1793796927.000100"} and cursor("plan") == {"since_ts": "1793796900.5"},
   "T11 the short channel name and the file name both move their cursor")
reset(QUIET)
p = subprocess.run([sys.executable, SCRIPT], input=json.dumps(base_doc(cursors={"asks": "1793796927.1"})),
                   capture_output=True, text=True, env=env(), timeout=60)
ok(p.returncode == 2 and "'asks'" in p.stderr and not rows() and not (RD / "slack-ask-cursor.json").exists(),
   "T11 an unknown cursors key is refused on stderr (exit 2, nothing written), never silently dropped")
reset(QUIET)
(RD / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "100.0"}))
rc, out = run(base_doc(cursors={"ask": None}))
ok(rc == 0 and cursor("ask") == {"since_ts": "100.0"},
   "T11 a null ts leaves that cursor where it is")

# T12 (tick-write-last-topic-overrides-broker; panel wf_b5823d: all 8 lane lines frozen for 24 ticks) ----------
# A topic the XO did not restate is carried, but the line says for how long; a topic the XO gives, or a broker
# topic changed with set_pane_topic since the last tick, replaces it and restarts the clock.
import datetime as _dt
_old = (_dt.datetime.now().astimezone() - _dt.timedelta(minutes=125)).replace(microsecond=0).isoformat()


def topic_case(brief, doc_topic=None, state_brief="w1 brief"):
    reset([dict(pane("w1", "p1", "busy_progressing"), topic="old task", topic_brief=brief)])
    (RD / "pane-state.json").write_text(json.dumps({"p1": {"label": "w1", "last_topic": "old task",
                                                           "last_topic_ts": _old, "last_brief": state_brief}}))
    lane = {"category": "busy_progressing", "reasoning_summary": "working"}
    if doc_topic:
        lane["topic"] = doc_topic
    rc_, _ = run(base_doc(lanes={"w1": lane}))
    line = next((l for l in ST.read_text().splitlines() if l.startswith("- [w1]")), "")
    return rc_, line, json.loads((RD / "pane-state.json").read_text())["p1"], [r for r in rows() if r.get("label") == "w1"][-1]


rc, line, st1, row = topic_case("w1 brief")
ok(rc == 0 and "· old task (topic unchanged 2h05m) ·" in line and row["topic"] == "old task"
   and st1["last_topic_ts"] == _old, "T12 a carried topic keeps its first-set time and the lane line shows its age")
rc, line, st1, row = topic_case("w1 brief", doc_topic="new task")
ok(rc == 0 and "· new task ·" in line and "unchanged" not in line and row["topic"] == "new task"
   and st1["last_topic"] == "new task" and st1["last_topic_ts"] != _old, "T12 a topic the XO gives replaces it and restarts the clock")
rc, line, st1, row = topic_case("retasked: S8.9 daemon switch")
ok(rc == 0 and "· retasked: S8.9 daemon switch ·" in line and "unchanged" not in line
   and st1["last_brief"] == "retasked: S8.9 daemon switch" and st1["last_topic_ts"] != _old,
   "T12 a broker topic changed since the last tick (set_pane_topic) beats the cached one")
rc, line, st1, row = topic_case("w1 brief", state_brief=None)
ok(rc == 0 and "· old task (topic unchanged 2h05m) ·" in line and st1["last_brief"] == "w1 brief",
   "T12 the first tick after the upgrade records the broker topic without treating it as a retask")

# T13 (tick-ask-cursor-skips-on-own-post) -----------------------------------------------------------
def slack_out(since, latest):
    (RD / "tick-prelude").mkdir(exist_ok=True)
    (RD / "tick-prelude" / "slack.out").write_text(json.dumps(
        {"ask": {"ok": True, "since": since, "latest_ts": latest, "operator": []}}))


reset(QUIET)
(RD / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "100.0"}))
slack_out("100.0", "150.0")
rc, out = run(base_doc(cursors={"ask": "200.0"}))
ok(rc == 0 and cursor("ask") == {"since_ts": "150.0"} and "later than the newest message the prelude read" in out,
   "T13 an ask cursor later than the newest message the prelude read is set back to it, and the write says so")
reset(QUIET)
(RD / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "100.0"}))
slack_out("100.0", "150.0")
rc, out = run(base_doc(cursors={"ask": "150.0"}))
ok(rc == 0 and cursor("ask") == {"since_ts": "150.0"} and "later than" not in out,
   "T13 a cursor equal to the prelude's newest message is written as given")
reset(QUIET)
(RD / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "100.0"}))
slack_out("100.0", "")
rc, out = run(base_doc(cursors={"ask": "200.0"}))
ok(rc == 0 and cursor("ask") == {"since_ts": "100.0"},
   "T13 when the prelude read nothing newer the cursor stays where the prelude read from")
reset(QUIET)
(RD / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "120.0"}))
slack_out("100.0", "150.0")
rc, out = run(base_doc(cursors={"ask": "200.0"}))
ok(rc == 0 and cursor("ask") == {"since_ts": "200.0"},
   "T13 no bound when the cursor on disk moved since the prelude ran (the prelude's reading is not of this cursor)")
(RD / "tick-prelude" / "slack.out").unlink()

# T14 (tick-xo-queue-drops-items-without-close) -----------------------------------------------------
reset(QUIET)
ST.write_text("# Orchestrator status — h\n\n## Tick 2026-12-20 09:42 AEDT\n**Needs the operator:** none\n"
              "**XO queue:** (09:2x) merge the 24; (23:4x) Sun 17:00 audit lines\n- [w1] x\n\n## Tick 2026-12-20 09:30 AEDT\n"
              "**XO queue:** (older) gone\n")
p = subprocess.run([sys.executable, SCRIPT, "--check-xo"], capture_output=True, text=True, env=env(), timeout=60)
ok("previous XO queue (block 2026-12-20 09:42 AEDT): (09:2x) merge the 24; (23:4x) Sun 17:00 audit lines" in p.stdout
   and "(older) gone" not in p.stdout,
   "T14 --check-xo prints the newest status block's XO queue line, so the queue is carried from the file")
reset(QUIET)
p = subprocess.run([sys.executable, SCRIPT, "--check-xo"], capture_output=True, text=True, env=env(), timeout=60)
ok("previous XO queue (block 2026-11-03 17:08 AEDT): NOT FOUND in that block" in p.stdout,
   "T14 a newest block with no XO queue line says so, never an older block's queue")

shutil.rmtree(T, ignore_errors=True)
print(f"---- pass={PASS} fail={FAIL}")
sys.exit(1 if FAIL else 0)
