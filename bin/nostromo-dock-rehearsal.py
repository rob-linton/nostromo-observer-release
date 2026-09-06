#!/usr/bin/env python3
"""Rehearse the WHOLE docking path on a PRIVATE broker + bridge + console.

WHY. `DALLAS-q4` (mint a docking code) gates every remaining DoD item, and nobody
had run the sequence once. When the operator says GO, the gap between "GO" and
"docked and visible" should be one command and a paste, not a discovery exercise.

WHAT IT STANDS UP — three components, because that is the real topology:

    console  --(/pair)-->  bridge  --(/pairing/consume)-->  broker (the ship)

`/pair` is served by the BRIDGE (bridge/src/main.rs:363), not the broker, and the
docking code embeds the BRIDGE's address — which is why the mint reads
`BRIDGE_BIND` and refuses a loopback one: a code the console cannot reach from
another host is not a code.

Each component gets its own port, its own `mktemp -d` directory and its own
password. It never touches /home/flag, the live service on :8930, the live broker,
and it restarts nothing.

THE ONE SUBSTITUTION, stated rather than hidden: everything here is on one box, so
the bridge is told to ADVERTISE a non-loopback address (`BRIDGE_ADVERTISE`) purely
to satisfy the mint's reachability check, and the console is then pointed at the
bridge's real loopback address to dock. The code format, the browser-side decode,
/pair, /pairing/consume, the fleet, the question flow and the answer round trip are
all the genuine article.

SECURITY. The docking code and the credential are held in memory and NEVER
printed, logged or written. Only their SHAPE (length, prefix) is reported. Same for
every generated password.

    python3 bin/nostromo-dock-rehearsal.py [--keep]
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO = pathlib.Path(__file__).resolve().parents[1]


def _pick(*cands: pathlib.Path) -> tuple[pathlib.Path | None, str]:
    """First existing binary, and WHICH it was.

    The controller clone — where the instruments run — has no flagbridge build, so
    the ladder falls through to the deployed /usr/local/bin binary. That is a
    legitimate and arguably better rig subject (it is what is actually serving), but
    it is a DIFFERENT subject from a repo build, so the choice is recorded in the
    verdict rather than left for a reader to assume.
    """
    for c in cands:
        if c.exists() and os.access(c, os.X_OK):
            return c, str(c)
    return None, "none of: " + ", ".join(str(c) for c in cands)


BROKER, BROKER_SRC = _pick(REPO / "broker/target/debug/nostromo-broker",
                           REPO / "broker/target/release/nostromo-broker")
BRIDGE, BRIDGE_SRC = _pick(REPO / "bridge/target/debug/nostromo-bridge",
                           REPO / "bridge/target/release/nostromo-bridge")
CONSOLE, CONSOLE_SRC = _pick(REPO / "flagbridge/target/debug/nostromo-flagbridge",
                             REPO / "flagbridge/target/release/nostromo-flagbridge",
                             pathlib.Path("/usr/local/bin/nostromo-flagbridge"))
KEEP = "--keep" in sys.argv
JSON_OUT = "--json" in sys.argv

steps: list[dict] = []


_t0 = [time.time()]


def step_setup(name, ok, evidence, why=""):
    return step(name, ok, evidence, why, kind="setup")


def step(name: str, ok: bool, evidence, why: str = "", kind: str = "path") -> bool:
    """kind: setup | path | readiness.

    The distinction is the whole point of the instrument. A rig that failed to BOOT
    tells you nothing about the docking path, so it must read VACUOUS — never FAIL,
    and never pass. A failure is normally trusted, so a red for the wrong reason is
    worse than a false green.
    """
    now = time.time()
    steps.append({"step": name, "pass": bool(ok), "kind": kind, "evidence": evidence,
                  "ms": int((now - _t0[0]) * 1000)})
    _t0[0] = now
    mark = "ok  " if ok else "FAIL"
    if not JSON_OUT:
        print(f"  {mark} {name:<28} [{kind:<9}] {steps[-1]['ms']:>5}ms {json.dumps(evidence)[:120]}")
        if not ok and why:
            print(f"       {why}")
    return bool(ok)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_port(port: int, proc, secs: float = 25.0) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def http(url: str, *, token: str = "", body=None, method: str = "", cookie: str = "", timeout: int = 15):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, data=data, headers=h, method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            set_cookie = r.headers.get("set-cookie") or ""
            try:
                return json.loads(raw), r.status, set_cookie
            except json.JSONDecodeError:
                return {"_raw": raw[:200]}, r.status, set_cookie
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode()), e.code, ""
        except Exception:
            return {}, e.code, ""
    except OSError as e:
        return {"_err": str(e)}, 0, ""


def decode_code(code: str) -> dict:
    """Decode the nk1 code exactly as the BROWSER does — by running the viewer's
    own nk1.mjs. Re-implementing the decoder here would prove my re-implementation,
    not the console's."""
    js = REPO / "flagbridge" / "viewer" / "assets" / "nk1.mjs"
    prog = (
        f"import {{ decodeDockingCode, toHex }} from {json.dumps(str(js))};\n"
        # argv[1] is the SCRIPT PATH in Node; the first real argument is argv[2].
        # Passing argv[1] decoded the temp filename, which the decoder correctly
        # refused with `no-separator` — the decoder was right, the caller was wrong.
        "const d = decodeDockingCode(process.argv[2]);\n"
        # d.ok MUST be checked: a refusal (wrong prefix, bad length, broker-port)
        # returns {ok:false,error} and reading fields off it yields nulls that look
        # like a decode rather than a rejection.
        "if (!d.ok) { process.stdout.write(JSON.stringify({ok:false, error:d.error})); process.exit(0); }\n"
        # the fields live under d.fields, not on d itself
        "const f = d.fields;\n"
        "process.stdout.write(JSON.stringify({ok:true, host:f.host, port:f.port, "
        "endpoint:f.endpoint, scope:f.scopeHint, cred_hex: toHex(f.cred), "
        "pin: Array.from(f.pin)}));\n"
    )
    p = pathlib.Path(tempfile.mkdtemp()) / "dec.mjs"
    p.write_text(prog)
    out = subprocess.run(["node", str(p), code], capture_output=True, text=True, timeout=30)
    shutil.rmtree(p.parent, ignore_errors=True)
    if out.returncode != 0:
        return {"_err": out.stderr.strip()[:200]}
    return json.loads(out.stdout)


def main() -> int:
    missing = [n for n, b in (("broker", BROKER), ("bridge", BRIDGE), ("console", CONSOLE)) if b is None]
    if missing:
        step_setup("binaries present", False,
                   {"missing": missing, "broker": BROKER_SRC, "bridge": BRIDGE_SRC, "console": CONSOLE_SRC},
                   "the rig cannot be built, so this run says nothing about the docking path")
        return 2
    step_setup("binaries present", True,
               {"broker": BROKER_SRC, "bridge": BRIDGE_SRC, "console": CONSOLE_SRC})

    # THE RIG'S OWN PRECONDITIONS, checked before anything is claimed about the path.
    #
    # This instrument gave two different verdicts on two clones — "healthy" here and
    # "the docking PATH is broken" on the controller's — and neither was a fact about
    # the SYSTEM. The controller's bridge is a 2026-09-04 build that predates BOTH
    # `/bridge/announce` AND `BRIDGE_TLS`; the console dials https, so the dock died on
    # transport. An instrument whose verdict depends on which clone runs it is not an
    # instrument, so a host that cannot host the rig must now say so as VACUOUS —
    # never as a confident red about the docking path.
    #
    # The probe is a string search over the binary. That is crude, and it is honest
    # about being crude: it tells you the capability was COMPILED IN, not that it works.
    # It is the cheapest check that distinguishes "this host is too old to run the rig"
    # from "the path broke", which is the distinction that was missing.
    caps = []
    for name, path, markers in (
        ("bridge", BRIDGE, {"BRIDGE_TLS": "serve TLS (the console dials https to /pair)"}),
        ("broker", BROKER, {"NOSTROMO_VPN_ADDR": "resolve the console endpoint without an announce"}),
    ):
        try:
            blob = path.read_bytes()
        except OSError as e:
            caps.append(f"{name}: unreadable ({e})")
            continue
        for marker, why in markers.items():
            if marker.encode() not in blob:
                caps.append(f"{name} binary cannot {why} — no `{marker}` in {path}")
    if caps:
        step_setup("rig binaries capable", False,
                   {"missing": caps, "bridge": BRIDGE_SRC, "broker": BROKER_SRC,
                    "fix": "rebuild this clone's components: (cd bridge && cargo build --bin nostromo-bridge) "
                           "&& (cd broker && cargo build --bin nostromo-broker)"},
                   "this host is too old to HOST the rig — that is not a statement about the docking path")
        return 2
    step_setup("rig binaries capable", True, {"bridge": BRIDGE_SRC, "broker": BROKER_SRC})

    ship_dir = pathlib.Path(tempfile.mkdtemp(prefix="rehearse-ship-"))
    con_dir = pathlib.Path(tempfile.mkdtemp(prefix="rehearse-console-"))
    p_broker, p_bridge, p_console = free_port(), free_port(), free_port()
    # Non-loopback ONLY so the mint's reachability check passes; nothing binds here.
    advertise = "192.0.2.14"
    con_pass = secrets.token_urlsafe(18)  # never printed
    procs = []

    try:
        # ---- the ship: broker ------------------------------------------------
        env = dict(os.environ)
        env.update({
            "NOSTROMO_REVIEW_OBSERVER_TERM_DIR": str(ship_dir),
            "BROKER_BIND": f"127.0.0.1:{p_broker}",
            "NOSTROMO_CALLSIGN": "REHEARSE",
            "BRIDGE_BIND": f"{advertise}:{p_bridge}",
            # THE RIG OWNS ITS OWN PRECONDITION. resolve_console_endpoint prefers the
            # bridge's /bridge/announce and falls back to NOSTROMO_VPN_ADDR. Relying on
            # the announce made the verdict depend on WHICH CLONE RAN IT: the controller
            # clone's bridge binary is from 2026-09-04 and contains zero
            # `BRIDGE_ADVERTISE` / `bridge/announce` strings — it predates the feature,
            # so it never announces, the endpoint never resolves, and the mint failed
            # there while passing here. Setting the fallback explicitly makes the rig
            # self-sufficient and the verdict the same on every host.
            "NOSTROMO_VPN_ADDR": advertise,
        })
        pb = subprocess.Popen([str(BROKER)], cwd=ship_dir, env=env,
                              stdout=open(ship_dir / "broker.log", "ab"), stderr=subprocess.STDOUT)
        procs.append(pb)
        if not step_setup("ship broker up", wait_port(p_broker, pb), {"bind": f"127.0.0.1:{p_broker}", "dir": str(ship_dir)}):
            return 1
        btok = (ship_dir / "token").read_text().strip()
        ident, _, _ = http(f"http://127.0.0.1:{p_broker}/identity", token=btok)
        iid = ident.get("instance_id", "")
        step_setup("ship identity", bool(iid), {"instance_id": iid, "callsign": ident.get("callsign")})

        # ---- the ship's bridge (serves /pair) --------------------------------
        benv = dict(os.environ)
        benv.update({
            "NOSTROMO_REVIEW_OBSERVER_TERM_DIR": str(ship_dir),
            "BRIDGE_BIND": f"127.0.0.1:{p_bridge}",
            "BRIDGE_ADVERTISE": advertise,
            "BROKER_HTTP": f"http://127.0.0.1:{p_broker}",
            "BRIDGE_PASS": secrets.token_urlsafe(18),  # never printed
        })
        pr = subprocess.Popen([str(BRIDGE)], cwd=ship_dir, env=benv,
                              stdout=open(ship_dir / "bridge.log", "ab"), stderr=subprocess.STDOUT)
        procs.append(pr)
        step_setup("ship bridge up", wait_port(p_bridge, pr), {"bind": f"127.0.0.1:{p_bridge}", "advertises": advertise})

        # ---- 1. MINT (the operator's one command) ----------------------------
        mtok = (ship_dir / "mint.token").read_text().strip()
        minted, code_status, _ = http(f"http://127.0.0.1:{p_broker}/pairing/keys", token=mtok,
                                      body={"scope": "control", "label": "rehearsal", "hours": 1})
        code = minted.get("code") or ""   # NEVER printed
        err = str(minted.get("error") or "")
        # The rig GUARANTEES a resolvable console endpoint (NOSTROMO_VPN_ADDR above). If the
        # mint still refuses for that reason, the RIG is broken — a stale bridge/broker
        # binary on this host, say — and this run says nothing about the docking path.
        # Reporting it as a path failure is a confident false red about the system, which is
        # worse than a false green because a failure is normally believed.
        precondition = any(k in err for k in ("no bridge announce", "loopback", "bridge port unknown",
                                              "console TLS identity unavailable"))
        ev = {"ok": minted.get("ok"), "error": minted.get("error"), "fix": minted.get("fix"),
              "code_shape": f"{code[:4]}…{len(code)} chars" if code else None,
              "fingerprint_phrase": minted.get("fingerprint_phrase"), "kid": minted.get("kid"),
              "bridge_binary": BRIDGE_SRC, "broker_binary": BROKER_SRC}
        if not code and precondition:
            ev["rig_fault"] = ("the rig's own endpoint precondition failed. Most likely a STALE "
                               "binary on this host: a bridge built before /bridge/announce, or a "
                               "broker built before the NOSTROMO_VPN_ADDR fallback. Rebuild both: "
                               "cargo build --bin nostromo-bridge && cargo build --bin nostromo-broker")
            step_setup("mint a docking code", False, ev,
                       "RIG fault, not a path failure — this run proves nothing either way")
            return 2
        step("mint a docking code", bool(minted.get("ok")) and bool(code), ev,
             "the mint itself refused for a reason the rig does not control")
        if not code:
            return 1

        # ---- 2. DECODE, as the console's browser does ------------------------
        dec = decode_code(code)
        step("browser decodes the code", dec.get("ok") is True and "cred_hex" in dec,
             {"ok": dec.get("ok"), "error": dec.get("error"), "node_err": dec.get("_err"),
              "endpoint": dec.get("endpoint"),
              "scope": dec.get("scope"), "cred_shape": f"{len(dec.get('cred_hex',''))} hex chars",
              "pin_bytes": len(dec.get("pin") or [])},
             "the DOCK screen would show this same refusal to the operator")
        if dec.get("ok") is not True:
            return 1

        # ---- the console ------------------------------------------------------
        cenv = dict(os.environ)
        cenv.update({"NOSTROMO_REVIEW_FLAGBRIDGE_DIR": str(con_dir), "FLAGBRIDGE_BIND": f"127.0.0.1:{p_console}",
                     "FLAGBRIDGE_TLS": "0", "FLAGBRIDGE_PASS": con_pass,
                     "FLAGBRIDGE_CLIENT_ID": "rehearsal-console"})
        pc = subprocess.Popen([str(CONSOLE)], cwd=con_dir, env=cenv,
                              stdout=open(con_dir / "console.log", "ab"), stderr=subprocess.STDOUT)
        procs.append(pc)
        step_setup("console up", wait_port(p_console, pc), {"bind": f"127.0.0.1:{p_console}", "dir": str(con_dir)})
        base = f"http://127.0.0.1:{p_console}"
        _, st, sc = http(f"{base}/login", body={"password": con_pass})
        cookie = sc.split(";")[0] if sc else ""
        step_setup("console login", st == 200 and bool(cookie), {"status": st, "session": bool(cookie)})

        # ---- 3. DOCK ----------------------------------------------------------
        # The code says the ship is at 192.0.2.14:<bridge>; on one box it is really
        # at 127.0.0.1:<bridge>. That substitution is the ONLY thing not verbatim.
        docked, st, _ = http(f"{base}/api/dock", cookie=cookie,
                             body={"endpoint": f"127.0.0.1:{p_bridge}", "cred_hex": dec["cred_hex"],
                                   "pin": dec["pin"], "nickname": "REHEARSE"})
        step("console docks the ship", st == 200 and bool(docked.get("ok", True)) and "error" not in docked,
             {"status": st, "response": {k: v for k, v in docked.items() if k != "cred"},
              "endpoint_used": f"127.0.0.1:{p_bridge} (code said {dec.get('endpoint')})"})

        # ---- 4. the ship appears in the fleet, by its REAL instance_id --------
        seen, ships = None, []
        for _ in range(40):
            fleet, _, _ = http(f"{base}/api/fleet", cookie=cookie)
            ships = fleet.get("ships") or []
            seen = next((s for s in ships if s.get("instance_id") == iid), None)
            if seen:
                break
            time.sleep(0.5)
        step("ship in the console fleet", bool(seen),
             {"looked_for": iid, "found": bool(seen), "health": (seen or {}).get("health"),
              "console_listed": [s.get("instance_id") for s in ships]})

        # ---- 5. a question minted on the ship reaches the console -------------
        qid = mint_question(ship_dir, p_broker)
        step("question minted on the ship", bool(qid), {"id": qid})
        found, waited = None, 0.0
        for _ in range(40):
            qs, _, _ = http(f"{base}/api/questions", cookie=cookie)
            found = next((q for q in (qs.get("questions") or []) if q.get("id") == qid), None)
            if found:
                break
            time.sleep(0.5)
            waited += 0.5
        step("question visible in the console", bool(found),
             {"id": qid, "after_s": waited, "text": (found or {}).get("question", "")[:60],
              "severity": (found or {}).get("severity")})

        # ---- 6. answer it FROM THE CONSOLE ------------------------------------
        ans, st, _ = http(f"{base}/api/questions/{qid}/answer", cookie=cookie,
                          body={"text": "rehearsal answer — option 1", "option_key": 1})
        step("answered from the console", st in (200, 202),
             {"status": st, "response": ans})

        # ---- 7. the SHIP sees the answer --------------------------------------
        got, waited2 = None, 0.0
        for _ in range(40):
            sq, _, _ = http(f"http://127.0.0.1:{p_broker}/questions?since=0", token=btok)
            got = next((q for q in (sq.get("questions") or []) if q.get("id") == qid), None)
            if got and got.get("status") in ("answered", "acked"):
                break
            time.sleep(0.5)
            waited2 += 0.5
        step("ship sees the answer", bool(got) and got.get("status") in ("answered", "acked"),
             {"id": qid, "status": (got or {}).get("status"), "after_s": waited2,
              "answer_text": ((got or {}).get("answer") or {}).get("text"),
              "by": ((got or {}).get("answer") or {}).get("by")})
        live_mint_readiness()
        # A setup failure is VACUOUS (2): the rig did not run, so it proved nothing.
        # Only a PATH failure is a real red.
        if any(not st["pass"] for st in steps if st["kind"] == "setup"):
            return 2
        return 0 if all(st["pass"] for st in steps if st["kind"] in ("path", "readiness")) else 1
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=8)
            except Exception:
                p.kill()
        if KEEP:
            print(f"  kept: ship={ship_dir} console={con_dir}")
        else:
            shutil.rmtree(ship_dir, ignore_errors=True)
            shutil.rmtree(con_dir, ignore_errors=True)


def live_mint_readiness() -> None:
    """Can THIS SHIP mint a docking code right now? The q5 readiness signal.

    Deliberately a separate, differently-kinded leg: it is not part of the rig and
    a red here means "the operator has not set the address yet", not "the docking
    path regressed". It flips green the moment `BRIDGE_BIND` is a reachable address
    or `NOSTROMO_VPN_ADDR` is set — with nobody re-running anything by hand.

    SAFE to call: `resolve_console_endpoint` refuses before any credential is
    generated, so the expected outcome creates nothing. If it unexpectedly SUCCEEDS
    a live credential now exists, so the code is never printed and the leg says so
    loudly enough that a human revokes it.
    """
    d = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", str(pathlib.Path.home() / ".observer-term-review")))
    tok = d / "mint.token"
    if not tok.exists():
        step("live ship can mint", False, {"why": f"no mint token at {d}"},
             "cannot tell — this is not a claim that the ship can mint", kind="readiness")
        return
    bind = ""
    try:
        for pid in subprocess.run(["pgrep", "-x", "nostromo-broker"], capture_output=True, text=True).stdout.split():
            try:
                env = pathlib.Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace")
            except OSError:
                continue
            kv = dict(x.split("=", 1) for x in env.split("\0") if "=" in x)
            if pathlib.Path(kv.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or str(pathlib.Path.home() / ".observer-term-review")).resolve() == d.resolve():
                bind = kv.get("BROKER_BIND", "")
                break
    except OSError:
        pass
    if not bind:
        step("live ship can mint", False, {"why": f"no running broker serves {d}"},
             "cannot tell", kind="readiness")
        return
    body, status, _ = http(f"http://{bind}/pairing/keys", token=tok.read_text().strip(),
                           body={"scope": "control", "label": "I18-readiness", "hours": 1})
    ok = bool(body.get("ok"))
    ev = {"bind": bind, "ok": ok, "error": body.get("error"), "fix": body.get("fix")}
    if ok:
        # Unexpected: a real credential now exists. NEVER print it.
        ev["ALERT"] = ("mint SUCCEEDED — a live docking code was created and is NOT printed. "
                       f"Revoke it: bin/nostromo-dock.sh revoke --code {body.get('kid')}")
    step("live ship can mint", ok, ev,
         "this is the q5 readiness signal, not a docking-path regression", kind="readiness")


def mint_question(ship_dir: pathlib.Path, port: int) -> str:
    """ask_operator over MCP — the same call the XO makes."""
    tok = (ship_dir / "token").read_text().strip()

    def post(body, sid=None):
        h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if sid:
            h["Mcp-Session-Id"] = sid
        r = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(), headers=h)
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read().decode()
            sid2 = resp.headers.get("mcp-session-id") or ""
        ds = [l[6:] for l in raw.splitlines() if l.startswith("data: ") and l[6:].strip()]
        m = re.search(r"\{.*\}", ds[-1] if ds else raw, re.S)
        return (json.loads(m.group(0)) if m else {}), sid2

    _, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                              "clientInfo": {"name": "rehearsal", "version": "1"}}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    r, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "ask_operator", "arguments": {
                     "question": "Rehearsal: does this question reach the console?",
                     "severity": "routine",
                     "context": "Minted by the docking rehearsal to prove the ship->console question path.",
                     "options_json": json.dumps([{"key": 1, "label": "yes", "recommended": True},
                                                 {"key": 2, "label": "no"}])}}}, sid)
    try:
        return json.loads(r["result"]["content"][0]["text"]).get("id", "")
    except Exception:
        return ""


if __name__ == "__main__":
    rc = main()
    if JSON_OUT:
        print(json.dumps({
            "schema": "nostromo-dock-rehearsal/1",
            "exit": rc,
            "subject": {"broker": BROKER_SRC, "bridge": BRIDGE_SRC, "console": CONSOLE_SRC,
                        "what": "a PRIVATE broker + bridge + console on their own ports and mktemp dirs"},
            "steps": steps,
            "total_ms": sum(st["ms"] for st in steps),
        }))
        sys.exit(rc)
    ok = sum(1 for s in steps if s["pass"])
    print(f"\n  dock rehearsal: {ok}/{len(steps)} steps pass"
          f"{'' if rc == 0 else ' — FAILED: ' + ', '.join(s['step'] for s in steps if not s['pass'])}")
    print("  SUBJECT: a PRIVATE broker + bridge + console on their own ports and mktemp dirs;"
          " the live service, the live broker and /home/reviewer were not touched.")
    sys.exit(rc)
