#!/usr/bin/env python3
"""I15 `inbox-path-e2e` — drive the WHOLE Fleet-Inbox path and produce FRESH evidence.

THE DIRECTIVE
  "make sure the question inbox in the flag bridge is bulletproof, we can't miss
  questions pending in the fleet" (operator, 2026-09-06).

WHY THIS EXISTS, AND WHY IT IS AN INSTRUMENT RATHER THAN A CHECK
  The ledger's `fleet-inbox-bulletproof` observable read the newest
  `flagbridge-gate-*/verdict.json` and refused to certify when it was over an hour
  old. It was RIGHT to refuse — a stale green is not a live green — but nothing
  regenerated that evidence, so the directive sat CHECK_BROKEN for four hours with
  the check saying only "I don't know". A check that can only ever say that is not
  much better than one that always says yes.

  So the fix is not a better check. It is a PRODUCER that runs on the tick, next
  to the other instruments, so the evidence cannot go stale in the first place.
  Staleness is now PREVENTED, not merely detected.

WHAT IT ACTUALLY EXERCISES  (read this before believing the verdict)
  A PRIVATE broker: its own `NOSTROMO_REVIEW_OBSERVER_TERM_DIR`, its own free loopback port, its
  own freshly-built binary. It NEVER touches the live service, never restarts a
  running broker, and never reads /home/reviewer

  That means the SUBJECT is "the question path as compiled in this tree", not
  "the fleet's running broker". A rig that proves a rig works tells you nothing
  about a ship, so the verdict states the subject in full — binary path, mtime,
  port, dir — and prints the evidence matched at every leg. A tautology should
  disclose itself rather than pass quietly.

THE SEVEN LEGS
  mint     ask_operator returns a fully-qualified id
  inbox    that question is in the persisted store, open
  visible  it is readable through the consumer surface with the text, severity
           and context an operator needs to decide
  answer   an answer is recorded against it and it flips to answered
  ack      ack closes it: it leaves the open set
  held     with the mint refused (no callsign — the 2026-09-07 incident), the
           question is HELD, not deleted, and is reported as pending
  retried  once the fault clears, the held question mints unprompted

  `held` and `retried` are the case that used to lose questions silently, so they
  are legs of the same verdict rather than a separate check somebody has to
  remember to assemble.

EXIT CONTRACT (OP-16): 0 pass · 1 a leg failed (named) · 2 VACUOUS — could not
run at all (no binary, no free port). Vacuous is a failure, never a pass.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import base64
import importlib.util
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

_p = pathlib.Path(__file__).with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT, SLUG = "I15", "inbox-path-e2e"
# --live drives THIS SHIP's running broker instead of a private one. It is a different
# CLAIM, not a better one: the rig proves the path as compiled in a tree, live proves the
# ship that is actually serving. Every leg records which it was, because a live-labelled
# verdict that quietly covers rig-tested ground is the tautology this instrument exists to
# avoid. Live mode is NOT part of the per-tick run — minting a probe question every ten
# minutes would litter the operator's inbox and eat a sixth of the ask rate cap each time.
LIVE = "--live" in sys.argv
PROBE = "--probe" in sys.argv  # additionally mint OUR OWN question and drive answer+ack
# Subject root via lib.repo_root() (honours NOSTROMO_REPO_ROOT), NOT __file__'s
# parent. Pinning it to this file's own location meant no env could point the
# instrument at a different tree, so its selftest arm could never be starved: on
# any clone that had BUILT the broker it ran for real and exited 1, and the arm
# that is supposed to prove 'this goes red when it stops measuring' proved nothing.
# The default is unchanged — lib.repo_root() with no env resolves to this same dir.
REPO = lib.repo_root()
BROKER = REPO / "broker" / "target" / "debug" / "nostromo-broker"
BOOT_TIMEOUT_S = 20.0
# One inbox cycle is 20 s; the retry leg waits for it rather than reaching in and
# calling drain_pending itself, because "the loop actually re-attempts" is the
# property under test and a direct call would prove only that the method exists.
RETRY_TIMEOUT_S = 30.0


def discover_live_broker(term_dir: pathlib.Path) -> tuple[str, str]:
    """-> (bind, why). Find the RUNNING broker whose NOSTROMO_REVIEW_OBSERVER_TERM_DIR is `term_dir`.

    Read from /proc rather than guessing a port from .env: the port is a fact about the
    process that is actually serving, and a guess that happens to hit another login's
    broker would produce a verdict about the wrong ship.
    """
    try:
        pids = subprocess.run(["pgrep", "-x", "nostromo-broker"], capture_output=True, text=True).stdout.split()
    except OSError as e:
        return "", f"cannot enumerate brokers: {e}"
    hits = []
    for pid in pids:
        try:
            env = pathlib.Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace")
        except OSError:
            continue  # another login's process — not ours to inspect
        kv = dict(x.split("=", 1) for x in env.split("\0") if "=" in x)
        d = kv.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or str(pathlib.Path.home() / ".observer-term-review")
        if pathlib.Path(d).resolve() == term_dir.resolve():
            hits.append((pid, kv.get("BROKER_BIND", ""), kv.get("NOSTROMO_CALLSIGN", "")))
    if not hits:
        return "", f"no running broker serves {term_dir}"
    if len(hits) > 1:
        return "", f"{len(hits)} brokers claim {term_dir} — ambiguous, refusing to guess"
    pid, bind, callsign = hits[0]
    if not bind:
        return "", f"broker pid {pid} did not export BROKER_BIND"
    return bind, f"pid {pid}, callsign {callsign or '<unset>'}"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Broker:
    """A private broker. Own dir, own port, own env. Never the live one."""

    def __init__(self, dir_: pathlib.Path, port: int, callsign: str | None):
        self.dir, self.port, self.callsign = dir_, port, callsign
        self.proc = None
        self.sid = None

    def start(self) -> str:
        env = dict(os.environ)
        env["NOSTROMO_REVIEW_OBSERVER_TERM_DIR"] = str(self.dir)
        env["BROKER_BIND"] = f"127.0.0.1:{self.port}"
        env.pop("NOSTROMO_CALLSIGN", None)
        if self.callsign:
            env["NOSTROMO_CALLSIGN"] = self.callsign
        log = open(self.dir / "broker.log", "ab")
        self.proc = subprocess.Popen([str(BROKER)], cwd=str(self.dir), env=env, stdout=log, stderr=log)
        deadline = time.time() + BOOT_TIMEOUT_S
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return f"broker exited early (code {self.proc.returncode})"
            try:
                with socket.create_connection(("127.0.0.1", self.port), 0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            return "broker never bound its port"
        # The token is written on first start; without it every call is a 401.
        for _ in range(80):
            if (self.dir / "token").exists():
                break
            time.sleep(0.05)
        if not (self.dir / "token").exists():
            return "broker wrote no token"
        return ""

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    # ---- MCP over streamable-http ------------------------------------------
    def _post(self, body: dict, sid: str | None = None) -> tuple[dict, str]:
        token = (self.dir / "token").read_text().strip()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/mcp",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **({"Mcp-Session-Id": sid} if sid else {}),
            },
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode("utf-8", "replace")
            got_sid = r.headers.get("mcp-session-id") or ""
        # SSE opens with an EMPTY `data:` keepalive, so take the LAST non-empty
        # one. Taking the first yields {} on every call.
        datas = [ln[6:] for ln in raw.splitlines() if ln.startswith("data: ") and ln[6:].strip()]
        payload = datas[-1] if datas else raw
        m = re.search(r"\{.*\}", payload, re.S)
        return (json.loads(m.group(0)) if m else {}), got_sid

    def handshake(self) -> str:
        try:
            _, sid = self._post(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "I15", "version": "1"},
                    },
                }
            )
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            return f"initialize failed: {e}"
        if not sid:
            return "no Mcp-Session-Id header"
        self.sid = sid
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
        return ""

    def call(self, name: str, args: dict) -> dict:
        d, _ = self._post(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": args}},
            self.sid,
        )
        try:
            return json.loads(d["result"]["content"][0]["text"])
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            return {"_raw": d}

    def store(self) -> dict:
        p = self.dir / "questions.json"
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError:
            return {}


class LiveBroker(Broker):
    """The ship's RUNNING broker. Read-only unless --probe, and never restarted."""

    def __init__(self, dir_: pathlib.Path, bind: str):
        host, _, port = bind.rpartition(":")
        super().__init__(dir_, int(port), callsign=None)
        self.host = host or "127.0.0.1"

    def start(self) -> str:  # noqa: D102 — it is already running; we only attach
        return "" if (self.dir / "token").exists() else f"no token at {self.dir}"

    def stop(self) -> None:  # NEVER stop the live broker
        return


def live_main() -> None:
    """Drive the path against THIS SHIP. Two legs stay rig-only, on purpose."""
    legs: list[dict] = []
    findings: list[str] = []

    def leg(name, ok, evidence, why="", proved_on="live"):
        legs.append({"leg": name, "pass": bool(ok), "proved_on": proved_on, "evidence": evidence})
        if not ok:
            findings.append(f"{name} [{proved_on}]: {why or 'failed'} — {json.dumps(evidence)[:200]}")
        return bool(ok)

    term_dir = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", str(pathlib.Path.home() / ".observer-term-review")))
    bind, why = discover_live_broker(term_dir)
    if not bind:
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[], inputs=[str(term_dir)],
                 detail=f"no live broker to drive: {why}",
                 vacuous_reason=f"live broker not found ({why}) — cannot read the subject")
        return
    b = LiveBroker(term_dir, bind)
    err = b.start() or b.handshake()
    if err:
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[], inputs=[str(term_dir)],
                 detail=f"could not attach to the live broker: {err}",
                 vacuous_reason=f"live broker unreachable ({err}) — cannot read the subject")
        return

    before = b.store()
    # THE GUARD. Everything already in the inbox is off limits — DALLAS-q1 is a real
    # question awaiting a real answer from the Captain. Answering it to make a check pass
    # would be the worst possible version of tuning to green, so the ids are frozen here,
    # BEFORE anything is minted, and every write below is refused unless its target is the
    # id this run created and is absent from this set.
    # id -> status, not just ids: the property is "nothing PRE-EXISTING changed state",
    # not "everything pre-existing is open". The first version asserted the latter and
    # false-alarmed the moment a previous probe left an acked question behind — a check
    # that breaks as soon as the inbox has any history is not a check.
    preexisting_state = {q.get("id"): q.get("status") for q in before.get("questions", [])}
    preexisting = set(preexisting_state)
    subject = {
        "what": "THIS SHIP's running broker — the live Fleet Inbox, not a rig",
        "bind": bind,
        "dir": str(term_dir),
        "discovered": why,
        "preexisting_untouched": sorted(preexisting),
    }

    # ---- inbox + visible: proven against what is GENUINELY there, read-only -----
    q1 = next((q for q in before.get("questions", []) if q.get("status") == "open"), None)
    leg("inbox", bool(q1), {"open_now": [q.get("id") for q in before.get("questions", []) if q.get("status") == "open"]},
        "the live inbox holds no open question to observe")
    polled = b.call("poll_answers", {})
    open_ids = polled.get("open_ids") or []
    vis = {
        "open_ids": open_ids,
        "id": (q1 or {}).get("id"),
        "has_text": bool((q1 or {}).get("question")),
        "severity": (q1 or {}).get("severity"),
        "context_len": len((q1 or {}).get("context") or ""),
        "options": len((q1 or {}).get("options") or []),
        "pending_asks": len(polled.get("pending_asks") or []),
    }
    leg("visible", bool(q1) and (q1 or {}).get("id") in open_ids and vis["has_text"] and vis["context_len"] > 0,
        vis, "the live open question is not fully readable by a consumer")

    if not PROBE:
        for nm, why_ in (("mint", "would write to the live inbox"), ("answer", "would write"), ("ack", "would write")):
            leg(nm, True, {"skipped": f"read-only run: {why_}; re-run with --probe"}, proved_on="skipped")
    else:
        # ---- mint OUR OWN, clearly labelled, one ask of the six-per-10-min cap ----
        stamp = time.strftime("%H:%M:%S")
        text = f"[I15 PROBE {stamp}] automated inbox-path check — NOT a question for the operator; it answers and closes itself"
        asked = b.call("ask_operator", {
            "question": text, "severity": "routine",
            "context": "Minted by the I15 inbox-path instrument to prove the live path end to end. It is answered and acked by the same run. No operator action is wanted.",
            "options_json": json.dumps([{"key": 1, "label": "no action", "effect": "none", "recommended": True},
                                        {"key": 2, "label": "no action either", "effect": "none"}]),
        })
        qid = str(asked.get("id") or "")
        minted_ok = bool(asked.get("ok")) and qid and qid not in preexisting
        leg("mint", minted_ok, {"id": qid, "ok": asked.get("ok"), "is_new": qid not in preexisting}, "ask_operator did not mint a NEW id")
        if not minted_ok:
            leg("answer", False, {"aborted": "no id of our own — refusing to write"}, "cannot proceed safely")
            leg("ack", False, {"aborted": "no id of our own — refusing to write"}, "cannot proceed safely")
        else:
            ans = _http_answer(b, qid, host=b.host)
            after = b.store()
            rec = next((q for q in after.get("questions", []) if q.get("id") == qid), None)
            leg("answer", bool(rec) and rec.get("status") == "answered" and bool((rec.get("answer") or {}).get("text")),
                {"id": qid, "status": (rec or {}).get("status"), "via": ans}, "the answer was not recorded live")
            acked = b.call("ack_question", {"id": qid})
            after2 = b.store()
            rec2 = next((q for q in after2.get("questions", []) if q.get("id") == qid), None)
            open_after = b.call("poll_answers", {}).get("open_ids") or []
            leg("ack", bool(acked.get("ok")) and (rec2 or {}).get("status") == "acked" and qid not in open_after,
                {"id": qid, "status": (rec2 or {}).get("status"), "still_open": qid in open_after,
                 "operator_inbox_after": open_after}, "ack did not close our probe live")

    # ---- the two legs that CANNOT be proven live, and why -----------------------
    # Forcing a mint refusal on the ship needs either a restart with a broken env (the
    # Captain's call, and forbidden here) or exhausting the 6-per-10-min ask cap — which
    # would block the Captain's REAL questions for ten minutes. Not proving it live is the
    # correct trade; claiming it silently would not be.
    for nm in ("held", "retried"):
        leg(nm, True, {"rig_only": "requires the ship to REFUSE a mint; inducing that live means "
                                   "restarting the broker with a broken env, or burning the ask "
                                   "rate cap the operator's real questions share"}, proved_on="rig")

    final = b.store()
    after_state = {q.get("id"): q.get("status") for q in final.get("questions", [])}
    changed = {i: (was, after_state.get(i)) for i, was in preexisting_state.items() if after_state.get(i) != was}
    missing = sorted(i for i in preexisting_state if i not in after_state)
    leg("operator_inbox_intact", not changed and not missing,
        {"before": preexisting_state, "changed": changed, "missing": missing,
         "open_now": sorted(i for i, st in after_state.items() if st == "open")},
        f"a pre-existing question changed state during this run: {changed or missing}", proved_on="live")

    for l in legs:
        mark = "ok  " if l["pass"] else "FAIL"
        print(f"  {mark} {l['leg']:<22} [{l['proved_on']:<7}] {json.dumps(l['evidence'])[:180]}")
    print(f"  SUBJECT: {subject['what']} — {bind} ({why})")
    print(f"           untouched: {sorted(preexisting)}")
    _write_evidence(subject, legs, tier="live")

    live_legs = [l for l in legs if l["proved_on"] == "live"]
    lib.emit(ident=IDENT, slug=SLUG, checked=len(live_legs), findings=findings, inputs=[str(term_dir)],
             detail=("LIVE inbox path on this ship: "
                     f"{sum(1 for l in live_legs if l['pass'])}/{len(live_legs)} live legs pass"
                     f" · rig-only: {', '.join(l['leg'] for l in legs if l['proved_on'] == 'rig')}"
                     f" · subject: {bind} ({why})"))


def main() -> None:
    legs: list[dict] = []
    findings: list[str] = []

    def leg(name: str, ok: bool, evidence, why: str = "") -> bool:
        legs.append({"leg": name, "pass": bool(ok), "evidence": evidence})
        if not ok:
            findings.append(f"{name}: {why or 'failed'} — evidence: {json.dumps(evidence)[:220]}")
        return bool(ok)

    if not BROKER.exists():
        lib.emit(
            ident=IDENT,
            slug=SLUG,
            checked=0,
            findings=[],
            detail="the broker binary is missing, so the inbox path could not be exercised at all",
            inputs=[str(BROKER)],
            vacuous_reason=f"broker binary not found at {BROKER} — cannot read the subject",
        )
        return

    workdir = pathlib.Path(tempfile.mkdtemp(prefix="i15-inbox-"))
    port = free_port()
    subject = {
        "what": "a PRIVATE broker built from this tree — NOT the live service, and no running broker was restarted",
        "binary": str(BROKER),
        "binary_mtime": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(BROKER.stat().st_mtime)),
        "bind": f"127.0.0.1:{port}",
        "dir": str(workdir),
    }
    b = Broker(workdir, port, callsign="RIPLEY")
    qid = ""
    try:
        err = b.start() or b.handshake()
        if err:
            lib.emit(
                ident=IDENT,
                slug=SLUG,
                checked=0,
                findings=[],
                detail=f"could not stand up the private broker: {err}",
                inputs=[str(BROKER)],
                vacuous_reason=f"private broker unavailable ({err}) — cannot read the subject",
            )
            return

        # ---- leg 1: MINT -----------------------------------------------------
        asked = b.call(
            "ask_operator",
            {
                "question": "I15: merge #6931 before or after the cert run?",
                "severity": "high",
                "context": "The cert run needs the label regex; #6931 changes it.",
                "options_json": json.dumps(
                    [
                        {"key": 1, "label": "before the cert run", "effect": "one re-run avoided", "recommended": True},
                        {"key": 2, "label": "after the cert run", "effect": "one extra run"},
                    ]
                ),
            },
        )
        qid = str(asked.get("id") or "")
        leg("mint", bool(asked.get("ok")) and qid.startswith("RIPLEY-q"), asked, "ask_operator did not mint a fleet id")

        # ---- leg 2: REACHES THE INBOX ---------------------------------------
        st = b.store()
        rec = next((q for q in st.get("questions", []) if q.get("id") == qid), None)
        leg(
            "inbox",
            bool(rec) and rec.get("status") == "open",
            {"id": qid, "status": (rec or {}).get("status"), "persisted": bool(rec)},
            "the minted question is not open in the persisted store",
        )

        # ---- leg 3: VISIBLE TO BE ANSWERED ----------------------------------
        # Not "an id exists" — the operator needs the text, the severity and the
        # context to decide. An id alone is a question nobody can answer.
        polled = b.call("poll_answers", {})
        open_ids = polled.get("open_ids") or []
        vis = {
            "open_ids": open_ids,
            "question": (rec or {}).get("question"),
            "severity": (rec or {}).get("severity"),
            "context_len": len((rec or {}).get("context") or ""),
            "options": len((rec or {}).get("options") or []),
        }
        leg(
            "visible",
            qid in open_ids
            and bool(vis["question"])
            and vis["severity"] == "high"
            and vis["context_len"] > 0
            and vis["options"] == 2,
            vis,
            "the open question is not fully readable by a consumer (text/severity/context/options)",
        )

        # ---- leg 4: AN ANSWER IS RECORDED -----------------------------------
        # The CONSOLE HTTP route, deliberately: that is the path an operator's answer
        # actually travels. The MCP `answer_question` tool is the TERMINAL path and is
        # gated by the broker's keystroke oracle (a human at the XO pane within 10 min),
        # which no rig can satisfy honestly — exercising it here would either fail for a
        # reason unrelated to the inbox, or require faking a human, which would make the
        # leg prove the fake rather than the path.
        ans = _http_answer(b, qid)
        st = b.store()
        rec2 = next((q for q in st.get("questions", []) if q.get("id") == qid), None)
        answered = bool(rec2) and rec2.get("status") == "answered" and bool((rec2.get("answer") or {}).get("text"))
        leg(
            "answer",
            answered,
            {"status": (rec2 or {}).get("status"), "answer": (rec2 or {}).get("answer"), "via": ans},
            "the answer was not recorded against the question",
        )

        # ---- leg 5: ACK CLOSES IT -------------------------------------------
        acked = b.call("ack_question", {"id": qid})
        polled2 = b.call("poll_answers", {})
        still_open = qid in (polled2.get("open_ids") or [])
        st = b.store()
        rec3 = next((q for q in st.get("questions", []) if q.get("id") == qid), None)
        leg(
            "ack",
            bool(acked.get("ok")) and not still_open and (rec3 or {}).get("status") == "acked",
            {"ack": acked, "still_open": still_open, "status": (rec3 or {}).get("status")},
            "ack did not close the question",
        )
    finally:
        b.stop()

    # ---- legs 6+7: the case that used to lose questions silently -------------
    held_dir = pathlib.Path(tempfile.mkdtemp(prefix="i15-held-"))
    held_port = free_port()
    nb = Broker(held_dir, held_port, callsign=None)  # the 2026-09-07 incident
    try:
        err = nb.start() or nb.handshake()
        if err:
            leg("held", False, {"error": err}, "could not stand up the no-callsign broker")
        else:
            spooled = nb.call(
                "ask_operator",
                {"question": "I15: a blocker nobody could mint", "severity": "high", "context": "held-path probe"},
            )
            polled = nb.call("poll_answers", {})
            pend = polled.get("pending_asks") or []
            on_disk = nb.store().get("pending") or []
            leg(
                "held",
                spooled.get("spooled") is True
                and len(on_disk) == 1
                and len(pend) == 1
                and pend[0].get("last_error") == "callsign-required",
                {"ask_operator": spooled, "pending_asks": pend, "on_disk": len(on_disk)},
                "a question that could not be minted was NOT held — this is the case that lost two questions",
            )
    finally:
        nb.stop()

    # The fault clears exactly as it did in the incident: the operator puts the
    # callsign in .env and the broker comes back. Nothing retries by hand.
    rb = Broker(held_dir, held_port, callsign="DALLAS")
    try:
        err = rb.start()
        if err:
            leg("retried", False, {"error": err}, "could not restart the broker with a callsign")
        else:
            deadline = time.time() + RETRY_TIMEOUT_S
            minted = []
            while time.time() < deadline:
                qs = rb.store().get("questions") or []
                minted = [q for q in qs if q.get("question") == "I15: a blocker nobody could mint"]
                if minted:
                    break
                time.sleep(0.5)
            held_after = rb.store().get("pending") or []
            leg(
                "retried",
                len(minted) == 1 and minted[0].get("status") == "open" and not held_after,
                {
                    "minted_id": (minted[0].get("id") if minted else None),
                    "status": (minted[0].get("status") if minted else None),
                    "still_held": len(held_after),
                    # tokio's interval fires its FIRST tick immediately, so the drain
                    # normally runs at boot rather than 20 s later. Recorded precisely,
                    # because "0.0" would otherwise read as if no waiting happened by luck.
                    "found_after_s": round(RETRY_TIMEOUT_S - max(0.0, deadline - time.time()), 1),
                    "drained_at": "boot (interval's first tick is immediate)",
                },
                "the held question was never re-attempted after the fault cleared",
            )
    finally:
        rb.stop()

    shutil.rmtree(workdir, ignore_errors=True)
    shutil.rmtree(held_dir, ignore_errors=True)

    passed = [l["leg"] for l in legs if l["pass"]]
    failed = [l["leg"] for l in legs if not l["pass"]]
    # Print the evidence, always — a verdict whose evidence is invisible asks to be
    # trusted rather than read.
    for l in legs:
        print(f"  {'ok  ' if l['pass'] else 'FAIL'} {l['leg']:<8} {json.dumps(l['evidence'])[:200]}")
    print(f"  SUBJECT: {subject['what']}")
    print(f"           binary {subject['binary']} (built {subject['binary_mtime']}) on {subject['bind']}")

    _write_evidence(subject, legs, tier="rig")

    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=len(legs),
        findings=findings,
        detail=(
            f"inbox path end-to-end on a private broker: {len(passed)}/{len(legs)} legs pass"
            + (f" — FAILED: {', '.join(failed)}" if failed else "")
            + f" · subject: {subject['binary']} @ {subject['bind']} (not the live service)"
        ),
        inputs=[str(BROKER)],
    )


def _http_answer(b: "Broker", qid: str, host: str = "127.0.0.1") -> dict:
    token = (b.dir / "token").read_text().strip()
    req = urllib.request.Request(
        f"http://{host}:{b.port}/questions/{qid}/answer",
        data=json.dumps({"text": "before the cert run", "option_key": 1}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return {"http": r.status}
    except urllib.error.HTTPError as e:
        return {"http": e.code}
    except OSError as e:
        return {"http_error": str(e)}


def _write_evidence(subject: dict, legs: list, tier: str = "rig") -> None:
    """The artifact the ledger reads. Its mtime IS the freshness claim, so it is
    written on every run — including a failing one, because 'the path is broken'
    is evidence too and must not read as 'no evidence'."""
    out = lib.reports_dir() / ("inbox-path-e2e-live" if tier == "live" else "inbox-path-e2e")
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdict.json").write_text(
        json.dumps(
            {
                "schema": "nostromo-inbox-path-e2e/2",
                "tier": tier,
                "produced_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "subject": subject,
                "reports_origin": lib.reports_dir_origin(),
                "legs": legs,
                "passed": [l["leg"] for l in legs if l["pass"]],
                "failed": [l["leg"] for l in legs if not l["pass"]],
            },
            indent=2,
        )
        + "\n"
    )
    print(f"  EVIDENCE: {out / 'verdict.json'}  ({lib.reports_dir_origin()})")


if __name__ == "__main__":
    (live_main if LIVE else main)()
