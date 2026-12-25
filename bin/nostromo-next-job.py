#!/usr/bin/env python3
"""nostromo-next-job.py: one pass of the next-job timer, the net under the XO's rule "start the next job".

Why (operator, 25 Dec 2026: no lane idle until 4 January): a headless lane starts nothing by itself once its
turn has ended, and the XO sees an idle lane only on its next tick. The XO's lists file already tells every lane
to report a finished job and start the next one in the same turn. This catches the lane that stopped anyway: it
sends ONE fixed line that points at the lists file. It carries no job text and keeps no job state; the XO alone
writes the jobs, in the lists file.

A lane is DUE when the broker's /panes says: role worker, headless_state idle, idle_for_secs >= 120, connected,
ready, not paused, not user_active, not console_active. Its state is read again (GET /panes/<id>) just before the
send. Never a controller; allow_controller is never sent.

No Enter follows the line. Only a headless pane has a headless_state, so only a headless pane is ever due, and
there an input IS the submitted turn (pane-ops: "never follow it with enter"; term/lib/main.dart, InputCmd).

BACK-OFF. After a send, the count of sends to that lane goes back to 0 only when the lane has worked 5 minutes in
one spell, or the lists file has changed since the send. Until then: nothing for 10 minutes, then one second send;
if the lane is due again after that, it is HELD: no more sends, one log line, one row in next-job-held.txt (lane,
since when, its last answer). A hold ends on the same two things. A spell is counted from the one-minute samples,
so it reads up to two minutes short, never long.

It does nothing when: next-job.off exists; the plan is not IN_FLIGHT, or the loops are stood down
(bin/nostromo-plan-state.py); the lists file is missing; the date is past LAST_DAY and next-job.keep does not exist.

USAGE
  nostromo-next-job.py             one pass (what the timer runs)
  nostromo-next-job.py --dry-run   GET only. Decides and prints every lane; writes only its own three files with
                                   `.dry` in the name (state, log, held), so the back-off can be watched too
ENV (the timer's unit reads them from reports/orchestrator/next-job.env, if that file exists)
  NOSTROMO_NEXT_JOB_LISTS   the lists file, absolute (default DEFAULT_LISTS)
  NOSTROMO_NEXT_JOB_LANES   only these pane labels, comma separated (a trial); empty = every worker
  NOSTROMO_NEXT_JOB_DRY     1 = as --dry-run
  NOSTROMO_NEXT_JOB_DIR     where the files below live (default NOSTROMO_REPORTS_DIR, else reports/orchestrator)
  NOSTROMO_PANES_JSON_FILE  read /panes from this file; always a dry run
FILES: next-job.off, next-job.keep (switches, made by hand); next-job-state.json, next-job.log, next-job-held.txt
Exit 0 always, apart from 2 on a wrong argument. Self-test: bin/nostromo-next-job-selftest.py
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import fcntl
import importlib.util
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

BIN = pathlib.Path(__file__).resolve().parent
DEFAULT_LISTS = "/var/tmp/xo-handoff/LANE-LISTS-25DEC.md"
LAST_DAY = datetime.date(2027, 1, 4)   # the operator's reason names this day; next-job.keep overrides it
IDLE_SECS = 120
WORKED_SECS = 300
RETRY_SECS = 600
SPELL_GAP_SECS = 180   # samples further apart than this are not one spell (the timer was off)
LINE = ("[watchdog] your turn ended; take the next open job in your row of {lists} (the XO keeps a copy at this same "
        "path on every lane server) and go on; if nothing in your row is open, or the file is not there, answer in "
        "one line 'nothing open: <what you wait for>' and stop")


def load(name):
    """Import a dashed sibling script. Neither one used here does anything at import."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), BIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Broker:
    """The broker over HTTP. The token goes from its file into a request header in this process: never on a
    command line, never printed."""

    def __init__(self, url, token_file, panes_file=None):
        self.url, self.token_file, self.panes_file = url.rstrip("/"), token_file, panes_file

    def call(self, path, body=None):
        with open(self.token_file, encoding="utf-8") as fh:
            headers = {"Authorization": "Bearer " + fh.read().strip(), "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=15) as r:
            return json.load(r)

    def panes(self):
        if self.panes_file:
            with open(self.panes_file, encoding="utf-8") as fh:
                d = json.load(fh)
        else:
            d = self.call("/panes")
        return d if isinstance(d, list) else d["panes"]

    def pane(self, pid):
        if self.panes_file:
            return next(p for p in self.panes() if p.get("pane_id") == pid)
        return self.call(f"/panes/{pid}")

    def last_answer(self, pid):
        """The lane's last finished turn, one line, or '' when it cannot be read."""
        if self.panes_file:
            return ""
        try:
            turns = load("nostromo-lane-reports").parse_screen(self.call(f"/panes/{pid}/screen").get("text") or "")
            return " ".join(turns[-1][1].split())[:300] if turns else ""
        except Exception:  # noqa: BLE001 — only a convenience for the reader of the held file
            return ""


def not_due(p):
    """Why this pane is not due, or None when it is."""
    if p.get("role") != "worker":
        return "not a worker"
    if p.get("headless_state") != "idle":
        return f"state {p.get('headless_state')}"
    for field, want in (("connected", True), ("ready", True), ("paused", False), ("user_active", False),
                        ("console_active", False)):
        if p.get(field) is not want:
            return f"{field}={p.get(field)}"
    if (p.get("idle_for_secs") or 0) < IDLE_SECS:
        return f"idle {p.get('idle_for_secs')} s"
    return None


def worked(lane, p, now):
    """Take this sample into the lane's current working spell; True once the spell is WORKED_SECS long."""
    if p.get("headless_state") != "working":
        lane["spell_start"] = None
        return False
    if lane.get("spell_start") is None or now - lane.get("spell_last", 0) > SPELL_GAP_SECS:
        lane["spell_start"] = now
    lane["spell_last"] = now
    return now - lane["spell_start"] >= WORKED_SECS


def stamp(t):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


class Pass:
    def __init__(self, broker, files_dir, lists, now, dry=False, only=()):
        self.broker, self.dir, self.lists, self.now, self.only = broker, pathlib.Path(files_dir), lists, now, only
        self.dry = bool(dry or broker.panes_file)
        ext = ".dry" if self.dry else ""
        self.state_f = self.dir / f"next-job-state{ext}.json"
        self.log_f = self.dir / f"next-job{ext}.log"
        self.held_f = self.dir / f"next-job-held{ext}.txt"

    def log(self, text):
        line = f"{stamp(self.now)} {'DRY ' if self.dry else ''}{text}"
        with open(self.log_f, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if self.dry:
            print(line)

    def write(self, path, text):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    def save(self):
        self.write(self.state_f, json.dumps(self.state, indent=1))

    def quiet_reason(self):
        if (self.dir / "next-job.off").exists():
            return "next-job.off exists"
        day = datetime.datetime.fromtimestamp(self.now).date()
        if day > LAST_DAY and not (self.dir / "next-job.keep").exists():
            return f"past {LAST_DAY} and no next-job.keep"
        plan = load("nostromo-plan-state")   # its two readers below write nothing
        state, err = plan.read_state()
        if err or state != "IN_FLIGHT":
            return f"plan is {err or state}, not IN_FLIGHT"
        if plan.stood_down():
            return "the loops are stood down"
        if not os.path.isfile(self.lists):
            return f"no lists file at {self.lists}"
        return None

    def mode(self, text):
        """Log why the timer is quiet once, when it changes, not every minute."""
        if self.state.get("mode") != text:
            self.log(text)
            self.state["mode"] = text

    def run(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_f.with_suffix(".lock"), "w", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return   # another pass is running
            try:
                self.state = json.loads(self.state_f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.state = {}
            self.state.setdefault("lanes", {})
            why = self.quiet_reason()
            if why:
                self.mode(f"does nothing: {why}")
            else:
                try:
                    panes = self.broker.panes()
                except Exception as exc:  # noqa: BLE001
                    self.mode(f"does nothing: broker /panes unreadable ({type(exc).__name__})")
                else:
                    self.mode("on")
                    self.lanes(panes)
            self.save()

    def lanes(self, panes):
        lists_mtime = os.stat(self.lists).st_mtime
        for label, lane in self.state["lanes"].items():
            if lane.get("sends") and lane.get("lists_mtime") != lists_mtime:
                self.clear(label, lane, "the lists file changed")
        for p in sorted(panes, key=lambda p: p.get("label") or ""):
            label = p.get("label") or ""
            if p.get("role") != "worker" or (self.only and label not in self.only):
                continue
            lane = self.state["lanes"].setdefault(label, {"sends": 0})
            if worked(lane, p, self.now) and lane["sends"]:
                self.clear(label, lane, "it worked 5 minutes")
            verdict = self.lane(label, lane, p, lists_mtime)
            if self.dry:
                print(f"  {label}: {verdict}")
        rows = [f"{label}\t{stamp(v['held_since'])}\t{v.get('answer') or '(last answer not read)'}\n"
                for label, v in sorted(self.state["lanes"].items()) if v.get("held_since")]
        text = "# lanes the next-job timer no longer writes to: lane, held since, last answer\n" + "".join(rows)
        if not self.held_f.exists() or self.held_f.read_text(encoding="utf-8") != text:
            self.write(self.held_f, text)

    def clear(self, label, lane, why):
        if lane.get("held_since"):
            self.log(f"{label}: hold ended, {why}")
        lane.update(sends=0, held_since=None, answer=None)

    def lane(self, label, lane, p, lists_mtime):
        why = not_due(p)
        if why:
            return f"not due, {why}"
        if lane.get("held_since"):
            return f"held since {stamp(lane['held_since'])}"
        if lane["sends"] >= 2:
            lane.update(held_since=self.now, answer=self.broker.last_answer(p["pane_id"]))
            self.log(f"{label}: HELD, two sends and no 5 minutes of work after them; last answer: "
                     f"{lane['answer'] or '(not read)'}")
            return "held now"
        if lane["sends"] and self.now - lane["sent_at"] < RETRY_SECS:
            return f"due, but inside the back-off (sent {int(self.now - lane['sent_at'])} s ago)"
        try:
            why = not_due(self.broker.pane(p["pane_id"]))
        except Exception as exc:  # noqa: BLE001
            why = f"second read failed ({type(exc).__name__})"
        if why:
            return f"was due, no longer: {why}"
        # Counted and saved BEFORE the send: a send that fails or a pass that dies here still backs off.
        lane.update(sends=lane["sends"] + 1, sent_at=self.now, lists_mtime=lists_mtime, spell_start=None)
        self.save()
        result = "would send" if self.dry else self.send(p["pane_id"])
        self.log(f"{label}: send {lane['sends']} of 2 after {p['idle_for_secs']} s idle: {result}")
        return result

    def send(self, pid):
        try:
            self.broker.call(f"/panes/{pid}/input", {"text": LINE.format(lists=self.lists), "press_enter": False})
            return "sent"
        except urllib.error.HTTPError as exc:
            return f"REFUSED by the broker, http {exc.code}"
        except Exception as exc:  # noqa: BLE001
            return f"FAILED ({type(exc).__name__})"


def main():
    args = sys.argv[1:]
    if args not in ([], ["--dry-run"]):
        print("usage: nostromo-next-job.py [--dry-run]", file=sys.stderr)
        return 2
    env = os.environ
    broker = Broker(env.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910",
                    os.path.join(env.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review"), "token"),
                    env.get("NOSTROMO_PANES_JSON_FILE"))
    files = env.get("NOSTROMO_NEXT_JOB_DIR") or env.get("NOSTROMO_REPORTS_DIR") or BIN.parent / "reports/orchestrator"
    only = [x.strip() for x in env.get("NOSTROMO_NEXT_JOB_LANES", "").split(",") if x.strip()]
    Pass(broker, files, env.get("NOSTROMO_NEXT_JOB_LISTS") or DEFAULT_LISTS, time.time(),
         dry=bool(args) or env.get("NOSTROMO_NEXT_JOB_DRY") == "1", only=only).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
