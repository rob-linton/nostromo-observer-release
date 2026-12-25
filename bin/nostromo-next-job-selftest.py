#!/usr/bin/env python3
"""Self-test of bin/nostromo-next-job.py. It talks only to a fake broker it starts on 127.0.0.1, with a made-up
token and throwaway folders, and moves the clock by hand. Exit 0 = every check passed, 1 = one failed."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import contextlib
import datetime
import http.server
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("next_job", HERE / "nostromo-next-job.py")
nj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nj)

TOKEN = "demo-id"
T0 = datetime.datetime(2026, 12, 26, 12, 0).timestamp()
SCREEN = "▸ assistant: nothing open: I wait for L9\n[result] ok $1.20\n"
bad = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        bad.append(name)


class Fake(http.server.BaseHTTPRequestHandler):
    panes, reread, posts, refuse, auth_ok = [], {}, [], False, True

    def log_message(self, *a):
        pass

    def answer(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        Fake.auth_ok &= self.headers.get("Authorization") == "Bearer " + TOKEN
        parts = self.path.strip("/").split("/")
        if parts == ["panes"]:
            return self.answer(200, Fake.panes)
        if parts[-1] == "screen":
            return self.answer(200, {"text": SCREEN})
        p = next(p for p in Fake.panes if p["pane_id"] == parts[1])
        return self.answer(200, {**p, **Fake.reread})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.posts.append((self.path, body))
        self.answer(409 if Fake.refuse else 200, {"ok": not Fake.refuse})


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def pane(label="l1", state="idle", idle=130, **kw):
    return {"pane_id": "id-" + label, "label": label, "role": "worker", "headless": True, "headless_state": state,
            "idle_for_secs": idle, "connected": True, "ready": True, "paused": False, "user_active": False,
            "console_active": False, **kw}


class Case:
    """A fresh state folder, plan and lists file; pass_() runs one pass `at` seconds after T0."""

    def __init__(self, plan="PLAN_STATE: IN_FLIGHT\n"):
        self.d = pathlib.Path(tempfile.mkdtemp(dir=ROOT))
        (self.d / "token").write_text(TOKEN)
        (self.d / "plan.md").write_text(plan)
        self.lists = self.d / "lists.md"
        self.lists.write_text("rows\n")
        os.utime(self.lists, (T0 - 999, T0 - 999))
        self.files = self.d / "files"
        self.files.mkdir()
        Fake.reread, Fake.refuse, Fake.posts = {}, False, []

    def pass_(self, at, *panes, now=None, **kw):
        os.environ["NOSTROMO_MASTER_PLAN"] = str(self.d / "plan.md")
        os.environ["NOSTROMO_REPORTS_DIR"] = str(self.files)
        Fake.panes, before = list(panes), len(Fake.posts)
        broker = nj.Broker(f"http://127.0.0.1:{srv.server_port}", self.d / "token", kw.pop("panes_file", None))
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out):
            nj.Pass(broker, self.files, str(self.lists), now or T0 + at, **kw).run()
        return len(Fake.posts) - before

    def text(self, name):
        f = self.files / name
        return f.read_text() if f.exists() else ""


with tempfile.TemporaryDirectory(prefix="next-job-selftest.") as ROOT:
    c = Case()
    check("a due lane gets one send", c.pass_(0, pane()) == 1)
    path, body = Fake.posts[0]
    check("the send is one tagged line to that lane's /input, naming the lists file",
          path == "/panes/id-l1/input" and body["text"].startswith("[watchdog] ") and str(c.lists) in body["text"]
          and "\n" not in body["text"])
    check("never allow_controller, never an Enter", set(body) == {"text", "press_enter"} and not body["press_enter"]
          and not any(p.endswith("/control") for p, _ in Fake.posts))
    check("one log line for the send", c.text("next-job.log").count("send 1 of 2") == 1)
    check("a second idle inside the back-off gets none", c.pass_(180, pane()) == 0 and c.pass_(590, pane()) == 0)
    check("after the back-off, one second send", c.pass_(610, pane()) == 1)
    check("two fruitless sends: held, no third send", c.pass_(800, pane()) == 0 and "HELD" in c.text("next-job.log"))
    check("the held file names the lane and its last answer",
          "l1\t" in c.text("next-job-held.txt") and "nothing open: I wait for L9" in c.text("next-job-held.txt"))
    check("a held lane stays quiet for a day and is logged once",
          sum(c.pass_(t, pane()) for t in range(860, 87000, 3600)) == 0 and c.text("next-job.log").count("HELD") == 1)
    os.utime(c.lists, (T0 + 1, T0 + 1))
    check("a changed lists file ends the hold and allows a send",
          c.pass_(87000, pane()) == 1 and "l1\t" not in c.text("next-job-held.txt"))

    c = Case()
    for t in (0, 610, 800):
        c.pass_(t, pane())
    c.pass_(860, pane(state="working"))
    check("one minute of work does not end a hold", c.pass_(1100, pane()) == 0 and "l1\t" in c.text("next-job-held.txt"))
    for t in range(1200, 1561, 60):
        c.pass_(t, pane(state="working"))
    check("five minutes of work end a hold", "l1\t" not in c.text("next-job-held.txt") and c.pass_(1700, pane()) == 1)

    c = Case()
    c.pass_(0, pane())
    for t in (60, 120, 180):
        c.pass_(t, pane(state="working"))
    c.pass_(240, pane(idle=5))
    for t in (300, 360, 420):
        c.pass_(t, pane(state="working"))
    check("two short spells are not one of five minutes", c.pass_(560, pane()) == 0)
    c = Case()
    c.pass_(0, pane())
    c.pass_(60, pane(state="working"))
    c.pass_(420, pane(state="working"))
    check("samples six minutes apart are not one spell", c.pass_(560, pane()) == 0)

    for name, p in (("a working lane", pane(state="working")), ("a lane in error", pane(state="error")),
                    ("a paused lane", pane(paused=True)), ("a lane idle for 119 s", pane(idle=119)),
                    ("a lane somebody types in", pane(user_active=True)), ("a lane on a console", pane(console_active=True)),
                    ("a lane that is not ready", pane(ready=False)), ("a disconnected lane", pane(connected=False)),
                    ("the controller", pane(role="controller")), ("a pty worker", pane(state=None, headless=False))):
        check(f"{name} gets none", Case().pass_(0, p) == 0)

    c = Case()
    Fake.reread = {"headless_state": "working"}
    check("a lane that started work before the second read gets none", c.pass_(0, pane()) == 0)
    Fake.reread = {}
    check("and that did not count as a send", c.pass_(60, pane()) == 1 and "send 1 of 2" in c.text("next-job.log"))

    c = Case()
    (c.files / "next-job.off").touch()
    check("the off file: none", c.pass_(0, pane()) == 0)
    c.pass_(60, pane())
    check("why it is quiet is logged once, not every minute", c.text("next-job.log").count("next-job.off") == 1)
    (c.files / "next-job.off").unlink()
    check("the off file removed: a send", c.pass_(120, pane()) == 1)
    check("a plan that is not IN_FLIGHT: none", Case("PLAN_STATE: DONE\n").pass_(0, pane()) == 0)
    check("no plan line: none", Case("").pass_(0, pane()) == 0)
    c = Case()
    (c.files / "loop-events.jsonl").write_text('{"ts":"2026-12-26T00:00:00Z","action":"standdown","by":"operator"}\n')
    check("the loops stood down: none", c.pass_(0, pane()) == 0)
    c = Case()
    c.lists.unlink()
    check("no lists file: none", c.pass_(0, pane()) == 0)
    c = Case()
    last = datetime.datetime(2027, 1, 4, 23, 59).timestamp()
    check("the last day still sends", c.pass_(0, pane(), now=last) == 1)
    c = Case()
    check("the day after: none", c.pass_(0, pane(), now=last + 120) == 0)
    (c.files / "next-job.keep").touch()
    check("the day after with the keep file: a send", c.pass_(0, pane(), now=last + 180) == 1)

    c = Case()
    Fake.refuse = True
    c.pass_(0, pane())
    check("a refused send is logged and backs off too", "REFUSED" in c.text("next-job.log") and c.pass_(60, pane()) == 0)

    c = Case()
    check("a trial's lane list: only the named lane", c.pass_(0, pane("a"), pane("b"), only=["b"]) == 1
          and Fake.posts[0][0] == "/panes/id-b/input")
    c = Case()
    check("two due lanes get one send each", c.pass_(0, pane("a"), pane("b"), pane("c", "working")) == 2)

    c = Case()
    check("dry run: no POST", c.pass_(0, pane(), dry=True) == 0 and "would send" in c.out.getvalue())
    check("dry run writes only its own .dry files", {f.name for f in c.files.iterdir()} == {
        "next-job-state.dry.json", "next-job-state.dry.lock", "next-job.dry.log", "next-job-held.dry.txt"})
    check("dry run shows the back-off", c.pass_(180, pane(), dry=True) == 0 and "inside the back-off" in c.out.getvalue())
    c = Case()
    (c.d / "panes.json").write_text(json.dumps([pane()]))
    check("a fixture file of /panes is always a dry run",
          c.pass_(0, panes_file=str(c.d / "panes.json")) == 0 and "would send" in c.out.getvalue())

    check("every read carried the token", Fake.auth_ok)
    check("the token is in no file and no output", not any(
        TOKEN in f.read_text() for f in pathlib.Path(ROOT).rglob("*") if f.is_file() and f.name != "token"))

print(f"nostromo-next-job selftest: {'ALL PASS' if not bad else f'{len(bad)} FAILED'}")
sys.exit(1 if bad else 0)
