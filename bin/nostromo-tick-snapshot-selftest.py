#!/usr/bin/env python3
"""Self-test for bin/nostromo-tick-snapshot.py against a fixture fleet (no broker, no /proc).

Covers every suggestion path the tick relies on, including the one the loop kept getting wrong: a
lane whose open turn is only WAITING on the cargo lock (its flock child runs in a /var/tmp worktree,
so the owner is found through the process ancestry) is `queued_on_lock`, not `busy_progressing`.
Also: git dirty filtering, nudge history from the decision log, and screen-sample pacing (a second
run inside --min-sample-s must not count as another identical sample).
Run: python3 bin/nostromo-tick-snapshot-selftest.py   (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-tick-snapshot.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="snapshot-selftest-"))
(D / "rep").mkdir()
(D / "plan.md").write_text("# P\n`PLAN_STATE: IN_FLIGHT`\n")
T = datetime.datetime.now().astimezone().replace(microsecond=0)


def pane(pid, label, cwd, **kw):
    base = {"pane_id": pid, "label": label, "cwd": cwd, "role": "worker", "ready": True, "paused": False,
            "user_active": False, "console_active": False, "connected": True, "headless": True,
            "headless_state": "working", "idle_for_secs": 20}
    base.update(kw)
    return base


SPIN = "some output\n✻ Baking… (3m 2s · ↓ 1.2k tokens · esc to interrupt)\n"
fixture = {
    "panes": [
        pane("p1", "w1", "/src/sd1"),                                         # waiter via worktree child
        pane("p2", "w2", "/src/sd2", headless_state="idle"),
        pane("p3", "w3", "/src/sd3", idle_for_secs=5),                        # lock holder
        pane("p4", "w4", "/src/sd4", headless=False, headless_state=None),    # pty spinner
        pane("p5", "w5", "/src/sd5", user_active=True),
        pane("p6", "w6", "/src/sd6", headless=False, headless_state=None),    # permission prompt
        pane("p7", "w7", "/src/sd7", idle_for_secs=500),                      # stalled turn
        pane("p8", "w8", "/src/sd8", headless=False, headless_state=None),    # buffered input
        pane("p9", "w9", "/src/sd9", headless_state="error"),
        {"pane_id": "c1", "label": "xo", "cwd": "/obs", "role": "controller"},
    ],
    "slots": [{"cwd": f"/src/sd{i}"} for i in range(1, 10)],
    "screens": {"p4": SPIN, "p6": "Bash(rm -rf x)\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n",
                "p8": "done.\n╭────╮\n│ ❯ raise the PR and merge it green │\n╰────╯\n"},
    "lock_inode": 4242,
    "locks_text": ("1: FLOCK  ADVISORY  WRITE 300 00:1f:4242 0 EOF\n"
                   "1: -> FLOCK  ADVISORY  WRITE 200 00:1f:4242 0 EOF\n"
                   "2: FLOCK  ADVISORY  WRITE 999 00:1f:777 0 EOF\n"),
    "procs": {"300": {"cwd": "/src/sd3", "ppid": 1, "age_s": 240},
              "200": {"cwd": "/var/tmp/wt-sd1-x", "ppid": 150, "age_s": 720},
              "150": {"cwd": "/src/sd1", "ppid": 1, "age_s": 9000}},
    "git": {"/src/sd1": {"config --get remote.origin.url": "member8dc7eb7@example.invalid:ExampleOrg/sampleproject.git\n",
                         "rev-parse --abbrev-ref": "PR/w1-x\n", "rev-parse --short": "abc1234\n",
                         "status --porcelain": " M src/a.rs\n?? tmp.txt\n M target/debug/x\n M run.log\n",
                         "rev-list": "0\t2\n"}},
}
fx = D / "fixture.json"
fx.write_text(json.dumps(fixture))
rows = [{"ts": (T - datetime.timedelta(minutes=m)).isoformat(), "pane_id": "p2", "category": c, "action": a}
        for m, c, a in ((50, "idle_prompt", "send_input"), (20, "idle_prompt", "send_input"),
                        (10, "idle_prompt", "send_control"), (5, "busy_progressing", "none"))]
(D / "rep" / f"orchestrator-{T.strftime('%Y-%m-%d')}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
ENV = dict(os.environ, NOSTROMO_REPORTS_DIR=str(D / "rep"), NOSTROMO_MASTER_PLAN=str(D / "plan.md"))
ENV.pop("NOSTROMO_MERGE_QUEUE_DIR", None)   # only the merge-queue cases below set it


def snap(*extra):
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx), *extra],
                       capture_output=True, text=True, env=ENV)
    return json.loads(r.stdout)


j = snap("--min-sample-s", "0")
by = {p["label"]: p for p in j["panes"]}
sug = {k: v["suggested"]["category"] for k, v in by.items()}
check("the controller pane is excluded", "xo" not in by)
check("a lane whose open turn waits on the lock (flock in a worktree child) -> queued_on_lock",
      sug["w1"] == "queued_on_lock" and by["w1"]["lock"] == {"role": "waiter", "age_min": 12.0})
check("the lock holder is busy_progressing and named as holder",
      sug["w3"] == "busy_progressing" and j["lock"]["holder"]["owner_cwd"] == "/src/sd3")
check("a lock row on a different inode is ignored", len(j["lock"]["waiters"]) == 1)
check("headless idle -> idle_prompt; error -> error", sug["w2"] == "idle_prompt" and sug["w9"] == "error")
check("an open headless turn with no activity for 8 min -> busy_stuck", sug["w7"] == "busy_stuck")
check("a user_active pane is skipped with its reason",
      sug["w5"] is None and by["w5"]["skip_reason"] == "user_active")
check("pty permission prompt -> permission_prompt", sug["w6"] == "permission_prompt")
check("pty buffered input -> unclear, with the buffered text quoted",
      sug["w8"] == "unclear" and "raise the PR" in (by["w8"]["screen"]["prompt_buffered"] or ""))
check("pty spinner on a changed screen -> busy_progressing", sug["w4"] == "busy_progressing")
g = by["w1"]["git"]
check("git: target/ and *.log filtered, untracked counted, ahead parsed",
      g["dirty"] == ["src/a.rs"] and g["untracked_count"] == 1 and g["ahead"] == 2 and g["branch"] == "PR/w1-x")
check("history: nudges in the last 30 min and the last 3 categories",
      by["w2"]["history"]["nudges_30m"] == 2
      and by["w2"]["history"]["last_categories"] == ["idle_prompt", "idle_prompt", "busy_progressing"])
check("plan facts: IN_FLIGHT, freeze on, plan sha present with its tool",
      j["plan"]["state"] == "IN_FLIGHT" and j["plan"]["frozen"] and len(j["plan"]["master_plan_sha"] or "") == 12)
j2 = snap("--min-sample-s", "0")
check("a second sample of an identical spinner screen -> consecutive_same 2 -> busy_stuck",
      {p["label"]: p for p in j2["panes"]}["w4"]["suggested"]["category"] == "busy_stuck")
j3 = snap("--min-sample-s", "600")
w4 = {p["label"]: p for p in j3["panes"]}["w4"]["screen"]
check("a run inside --min-sample-s does not count as another sample", w4["consecutive_same"] == 2 and w4["sampled"] is False)
check("the latest snapshot is written for the model to Read", (D / "rep" / "tick-snapshot.json").is_file())
txt = subprocess.run([sys.executable, str(TOOL), "--from-json", str(fx), "--no-state-write"],
                     capture_output=True, text=True, env=ENV).stdout
check("the text view names the lock queue by lane", "holder w3" in txt and "waiters w1 12.0m" in txt)
bad = D / "down.json"
bad.write_text(json.dumps({"panes": [], "slots": []}))
check("an empty fleet still renders (no crash)", "panes=0" in subprocess.run(
    [sys.executable, str(TOOL), "--from-json", str(bad), "--no-state-write"], capture_output=True, text=True, env=ENV).stdout)

# Review fix #1: the spinner's elapsed time and token counter tick every second on a turn doing nothing.
R2 = D / "rep2"
R2.mkdir()
ENV2 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R2))


def spin(t, tok, body="compiling crate x"):
    return f"{body}\n✻ Baking… ({t} · ↓ {tok} tokens · esc to interrupt)\n5h: 4{t[0]}% used\n"


def fleet(screens, holder_cwd=None):
    f = {"panes": [pane("q1", "s1", "/src/s1", headless=False, headless_state=None),
                   pane("q2", "s2", "/src/s2", headless=False, headless_state=None),
                   pane("q3", "s3", "/src/s3", headless=False, headless_state=None),
                   pane("q4", "s4", "/src/s4", headless_state="working")],
         "slots": [], "screens": screens, "lock_inode": 4242,
         "locks_text": "1: FLOCK  ADVISORY  WRITE 900 00:1f:4242 0 EOF\n",
         "procs": {"900": {"cwd": holder_cwd or "/nowhere", "ppid": 1, "age_s": 600}}, "git": {}}
    path = D / f"fx-{len(list(D.glob('fx-*')))}.json"
    path.write_text(json.dumps(f))
    return path


def snap2(fx):
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx), "--min-sample-s", "0"],
                       capture_output=True, text=True, env=ENV2)
    return {x["label"]: x for x in json.loads(r.stdout)["panes"]}


snap2(fleet({"q1": spin("3m 2s", "1.2k"), "q2": spin("1m 0s", "900", "step A"), "q3": spin("2m 0s", "5k"),
             "q4": "[assistant] waiting on the workflow"}, holder_cwd="/src/s3"))
b = snap2(fleet({"q1": spin("9m 41s", "1.2k"), "q2": spin("5m 3s", "900", "step B"), "q3": spin("8m 0s", "5k"),
                 "q4": "[assistant] waiting on the workflow"}, holder_cwd="/src/s3"))
check("a spinner whose only change is its ticking counters hashes the same -> busy_stuck, token count frozen",
      b["s1"]["suggested"]["category"] == "busy_stuck" and "token count frozen" in b["s1"]["suggested"]["why"]
      and b["s1"]["screen"]["tokens"] == 1200)
check("changed content with a frozen token count stays busy_progressing but at LOW confidence (read it)",
      b["s2"]["suggested"]["category"] == "busy_progressing" and b["s2"]["suggested"]["confidence"] == "low")
check("a pty lane holding the cargo lock reads as building, not stuck",
      b["s3"]["suggested"]["category"] == "busy_progressing" and "cargo lock" in b["s3"]["suggested"]["why"])
check("a headless turn with an unchanged transcript for 2 samples drops to LOW confidence",
      b["s4"]["suggested"]["category"] == "busy_progressing" and b["s4"]["suggested"]["confidence"] == "low")
snap2(fleet({"q4": "[assistant] waiting on the workflow"}))
d = snap2(fleet({"q4": "[assistant] waiting on the workflow"}))
check("... and after 4 unchanged samples it is suggested busy_stuck", d["s4"]["suggested"]["category"] == "busy_stuck")

# Build queues the lanes really wait in (panelwf964117:M2, panelwf6ea0da:C4, panelwf665b57:C3) and committed overlaps
# (panelwf964117:K1). Under build-lock.sh the lock is held SHARED by exited flock children; jobs queue on slot files.
R3 = D / "rep3"
R3.mkdir()
ENV3 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R3))
ts = lambda m: (T - datetime.timedelta(minutes=m)).isoformat()  # noqa: E731
LK = "/tmp/nostromo-cargo.lock"
f3 = {"panes": [pane("r1", "l1", "/src/l1"), pane("r2", "l2", "/src/l2"), pane("r3", "l3", "/src/l3"),
                pane("r4", "l4", "/src/l4")],
      "slots": [], "screens": {k: "[assistant] polling the train" for k in ("r1", "r2", "r3", "r4")},
      "lock_inodes": {LK: 4242, LK + ".slot1": 5001, LK + ".slot2": 5002},
      "locks_text": ("1: FLOCK  ADVISORY  READ 111 00:1f:4242 0 EOF\n"        # exited flock child, shared
                     "2: FLOCK  ADVISORY  WRITE 400 00:1f:5001 0 EOF\n"       # l4 holds slot 1
                     "3: -> FLOCK  ADVISORY  WRITE 410 00:1f:5001 0 EOF\n"),  # l1 waits on slot 1
      "procs": {"400": {"cwd": "/src/l4", "ppid": 1, "age_s": 300}, "410": {"cwd": "/src/l1", "ppid": 1, "age_s": 420},
                "777": {"cwd": "/var/tmp/build-train", "ppid": 1, "age_s": 900}},
      "train": {"consumed": 2, "claims": [{"train_id": "t1", "pid": 777, "idx": [2], "done": False},
                                          {"train_id": "t0", "pid": 1, "idx": [0, 1], "done": True}],
                "queue": [{"lane": "l2", "ts": ts(300)}, {"lane": "l3", "ts": ts(290)},
                          {"lane": "l2", "ts": ts(40)}, {"lane": "l3", "ts": ts(25)}]},
      "git": {c: {"config --get remote.origin.url": "member8dc7eb7@example.invalid:ExampleOrg/sampleproject.git\n",
                  "rev-parse --abbrev-ref": f"PR/{c[-2:]}\n", "rev-parse --short": "abc\n", "status --porcelain": "",
                  "rev-list": "0\t0\n", "diff --name-only origin/main...HEAD": d}
              for c, d in (("/src/l1", "scripts/lane.sh\nsrc/a.rs\n"), ("/src/l2", "scripts/lane.sh\n"),
                           ("/src/l3", "src/b.rs\n"), ("/src/l4", "")) }}
fx3 = D / "fx3.json"
fx3.write_text(json.dumps(f3))


def snap3():
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx3), "--min-sample-s", "0"],
                       capture_output=True, text=True, env=ENV3)
    return json.loads(r.stdout)


snap3()
j5 = snap3()
q = {x["label"]: x for x in j5["panes"]}
check("a lane waiting on build-lock slot 1 -> queued_on_lock (the main lock shows only a dead shared holder)",
      q["l1"]["suggested"]["category"] == "queued_on_lock" and q["l1"]["lock"]["role"] == "waiter")
check("the slot-1 holder is named as holder", q["l4"]["lock"] == {"role": "holder", "age_min": 5.0, "slot": "slot1"})
check("train facts: l2 has 1 running entry, l3 1 pending; done and consumed entries do not count",
      j5["train"]["lanes"] == {"l2": {"pending": 0, "running": 1, "oldest_min": 40},
                               "l3": {"pending": 1, "running": 0, "oldest_min": 25}})
check("an unchanged turn with train work in flight -> queued_on_lock, not busy_progressing",
      q["l2"]["suggested"]["category"] == "queued_on_lock" and q["l3"]["suggested"]["category"] == "queued_on_lock"
      and "build train" in q["l3"]["suggested"]["why"])
check("files changed on two lanes' committed branches are an overlap even with clean trees",
      j5["overlaps"] == [{"file": "scripts/lane.sh", "lanes": ["l1", "l2"]}] and q["l1"]["git"]["dirty_count"] == 0)
txt3 = subprocess.run([sys.executable, str(TOOL), "--from-json", str(fx3), "--no-state-write"],
                      capture_output=True, text=True, env=ENV3).stdout
check("the text view names the slot queue, the train and the overlap",
      "lock slot1: holder l4" in txt3 and "waiters l1" in txt3 and "l3 1 pending" in txt3 and "scripts/lane.sh [l1, l2]" in txt3)
check("a claiming train's runner carries its age (was '?m')", (j5["train"].get("runner") or {}).get("age_min") == 15)

# train-liveness-false-no-runner (7 Nov 12:38 and 9 Nov 10:34): between trains claims.json is [] while both
# `build_train.py run --watch` slots live (cwd /var/tmp/build-train/runner-wt), and the snapshot printed "no runner".
# The slots are found by argv; a shell whose -c text only names the script is not one.
WATCH = ["python3", "scripts/build_train.py", "run", "--watch", "--interval", "60"]
f3w = dict(f3, train={"consumed": 4, "claims": [], "queue": f3["train"]["queue"]},
           procs=dict(f3["procs"], **{
               "2357002": {"cwd": "/var/tmp/build-train/runner-wt", "ppid": 1, "age_s": 55560, "cmdline": WATCH},
               "2417293": {"cwd": "/var/tmp/build-train/runner-wt", "ppid": 1, "age_s": 54360, "cmdline": WATCH},
               "2500000": {"cwd": "/src/l1", "ppid": 1, "age_s": 60,
                           "cmdline": ["/bin/zsh", "-c", "python3 scripts/build_train.py run --watch"]}}))


def snap_fx(name, fx):
    p = D / name
    p.write_text(json.dumps(fx))
    j = json.loads(subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(p), "--min-sample-s", "0"],
                                  capture_output=True, text=True, env=ENV3).stdout)
    t = subprocess.run([sys.executable, str(TOOL), "--from-json", str(p), "--no-state-write"],
                       capture_output=True, text=True, env=ENV3).stdout
    return j.get("train") or {}, next((ln for ln in t.splitlines() if ln.startswith("train liveness")), "")


trw, lnw = snap_fx("fx3w.json", f3w)
check("idle sampleproject train: both --watch slots are named (the -c shell is not), runner None, not stalled",
      [w["pid"] for w in trw.get("watchers") or []] == [2357002, 2417293] and trw.get("runner") is None
      and trw["watchers"][0] == {"pid": 2357002, "age_min": 926, "watch": True} and not trw["liveness"]["stalled"])
check("idle sampleproject train text: 'no train running, 2 slot(s) alive', never 'no runner'",
      "no train running, 2 slot(s) alive · pid 2357002 --watch up 926m, pid 2417293 --watch up 906m" in lnw
      and "no runner" not in lnw)
trq, lnq = snap_fx("fx3q.json", dict(f3w, train={"consumed": 2, "claims": [], "queue": f3["train"]["queue"]}))
check("slots alive but a line unclaimed 40 min -> STALLED, worded as unclaimed by a live slot, not 'no runner'",
      trq["liveness"]["stalled"] is True and trq["liveness"]["no_runner_min"] == 40
      and "STALLED: queued lines no live slot has claimed for 40m" in lnq and "no runner" not in lnq)
trn, lnn = snap_fx("fx3n.json", dict(f3, train={"consumed": 2, "claims": [], "queue": f3["train"]["queue"]}))
check("no slot process at all: still 'no runner' and STALLED",
      trn.get("watchers") == [] and "STALLED: queued lines with no runner for 40m" in lnn)
trb, lnb = snap_fx("fx3b.json", dict(f3w, train=f3["train"], procs=dict(f3w["procs"], **{
    "777": {"cwd": "/var/tmp/build-train/runner-wt", "ppid": 1, "age_s": 900, "cmdline": WATCH}})))
check("a claiming slot is the runner; the other live slot is listed idle",
      (trb.get("runner") or {}).get("pid") == 777
      and "runner pid 777 t1 15m · idle slot(s) pid 2357002 --watch up 926m, pid 2417293 --watch up 906m" in lnb)

# tick-snapshot-master-plan-sha-null: the XO's row writer read `snap.get("master_plan_sha")` at the top level while
# the snapshot nested it under `plan`, so rows carried null for a day (7 Oct). i14-plan-sha-unknown-after-plan-edit:
# every digest the snapshot stamps is appended once to master-plan-digests.jsonl so I14 still knows it after an edit.
R4 = D / "rep4"
R4.mkdir()
P4 = D / "plan4.md"
P4.write_text("# P\n`PLAN_STATE: COMPLETE`\n")
ENV4 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R4), NOSTROMO_MASTER_PLAN=str(P4))


def snap4(env=ENV4):
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(bad)], capture_output=True, text=True, env=env)
    return json.loads(r.stdout) if r.stdout.strip() else {"rc": r.returncode, "err": r.stderr[-300:]}


def history():
    h = R4 / "master-plan-digests.jsonl"
    return [json.loads(x) for x in h.read_text().splitlines()] if h.is_file() else []


j6 = snap4()
check("the snapshot stamps master_plan_sha at the top level too (the shape the row writer reads)",
      j6.get("master_plan_sha") and j6.get("master_plan_sha") == (j6.get("plan") or {}).get("master_plan_sha"))
snap4()
h1 = history()
import hashlib  # noqa: E402
full1 = hashlib.sha256(P4.read_bytes()).hexdigest()
check("each plan digest is recorded once in master-plan-digests.jsonl, full length with a timestamp",
      len(h1) == 1 and h1[0].get("sha256") == full1 and h1[0].get("ts"))
P4.write_text("# P\n`PLAN_STATE: COMPLETE`\nlive status edit\n")
snap4()
h2 = history()
check("a plan edit appends the new digest and keeps the old one",
      [x.get("sha256") for x in h2] == [full1, hashlib.sha256(P4.read_bytes()).hexdigest()])
BIN = D / "fakebin"
BIN.mkdir()
(BIN / "b3sum").write_text("#!/bin/sh\nprintf '\\377\\376 not hex\\n'\n")
(BIN / "b3sum").chmod(0o755)
j7 = snap4(dict(ENV4, PATH=f"{BIN}:{os.environ.get('PATH', '')}"))
check("a b3sum that misbehaves falls back to sha256 instead of dropping the sha",
      (j7.get("plan") or {}).get("master_plan_sha_tool") == "sha256" and len(j7.get("master_plan_sha") or "") == 12)

# panelwf7438f9:C4: lanes work in /var/tmp worktrees of their clone, but git facts came from the clone root (a stale
# main, branch_files_count 0), so `overlaps` was always empty. The lane's tree is the newest worktree of its clone that
# its own tool calls name; a tool RESULT listing every worktree must not count.
R5 = D / "rep5"
R5.mkdir()
TX = D / "projects"


def tx_rows(*paths, listing=None):
    out = []
    for p in paths:
        out.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": f"git -C {p} status && cargo test"}}]}})
    if listing:
        out.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": listing}]}})
    return "".join(json.dumps(r) + "\n" for r in out)


for cwd, body in (("/src/m1", tx_rows("/wt/m1-a/src", "/wt/m1-b", listing="/src/m1 abc [main]\n/wt/m1-a x [PR/a]\n")),
                  ("/src/m2", tx_rows("/wt/m2-x/backend/x.rs"))):
    pd = TX / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    pd.mkdir(parents=True)
    (pd / "s.jsonl").write_text(body)


def gitd(branch, files):
    return {"config --get remote.origin.url": "member8dc7eb7@example.invalid:ExampleOrg/sampleproject.git\n", "rev-parse --abbrev-ref": f"{branch}\n",
            "rev-parse --short": "abc\n", "status --porcelain": "", "rev-list": "0\t1\n",
            "diff --name-only origin/main...HEAD": files}


WTL = "worktree /src/{0}\nHEAD a\nbranch refs/heads/main\n\nworktree /wt/{0}-{1}\nHEAD b\nbranch refs/heads/PR/{1}\n\n"
f5 = {"panes": [pane("t1", "m1", "/src/m1"), pane("t2", "m2", "/src/m2"), pane("t3", "m3", "/src/m3")],
      "slots": [], "screens": {},
      "git": {"/src/m1": dict(gitd("main", ""), **{"worktree list": WTL.format("m1", "a")
                                                   + "worktree /wt/m1-b\nHEAD c\nbranch refs/heads/PR/b\n\n"}),
              "/wt/m1-a": gitd("PR/a", "docs/a.md\n"), "/wt/m1-b": gitd("PR/b", "src/shared.rs\nsrc/b.rs\n"),
              "/src/m2": dict(gitd("main", ""), **{"worktree list": WTL.format("m2", "x")}),
              "/wt/m2-x": gitd("PR/x", "src/shared.rs\n"),
              "/src/m3": dict(gitd("main", ""), **{"worktree list": "worktree /src/m3\nHEAD a\nbranch refs/heads/main\n\n"})}}
fx5 = D / "fx5.json"
fx5.write_text(json.dumps(f5))
r5 = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx5), "--min-sample-s", "0"], capture_output=True,
                    text=True, env=dict(ENV, NOSTROMO_REPORTS_DIR=str(R5), NOSTROMO_CLAUDE_PROJECTS=str(TX)))
j8 = json.loads(r5.stdout)
w = {x["label"]: x["git"] for x in j8["panes"]}
check("a lane's git facts come from the worktree its tool calls used last, not the clone root",
      w["m1"].get("branch") == "PR/b" and w["m1"].get("tree") == "/wt/m1-b" and w["m1"].get("tree_source") == "worktree"
      and w["m2"].get("tree") == "/wt/m2-x")
check("a tool result listing every worktree does not pick the lane's tree", w["m1"].get("tree") != "/wt/m1-a")
check("files two lanes change in their worktrees are an overlap", j8["overlaps"] == [{"file": "src/shared.rs", "lanes": ["m1", "m2"]}])
check("a lane with no worktree in its transcript falls back to the clone root and says so",
      w["m3"].get("tree") == "/src/m3" and w["m3"].get("tree_source") == "clone_root" and w["m3"].get("tree_why"))

# panelwf08dafe:C0 (also panelwf77643d:C0, panelwf776bdc:C0, panelwf4941ca:C7): build-lock.sh re-queues every POLL=5 s
# with a fresh `flock -w 5` child, so a waiter dated from the /proc/locks pid always read age_min 0.0 while its lane had
# waited 20+ min. A waiter (and a holder) is dated from the nearest build-lock.sh wrapper above that pid; a bare flock,
# or a shell that only MENTIONS build-lock.sh in its -c text, keeps the pid's own age.
R6 = D / "rep6"
R6.mkdir()
BL = ["bash", "/src/z1/scripts/build-lock.sh", "env", "CARGO_BUILD_JOBS=2", "cargo", "test"]
f6 = {"panes": [pane("u1", "z1", "/src/z1"), pane("u2", "z2", "/src/z2"), pane("u3", "z3", "/src/z3"),
                pane("u4", "z4", "/src/z4", headless=False, headless_state=None)],
      "slots": [], "screens": {"u4": SPIN},
      "lock_inodes": {LK: 4242, LK + ".slot1": 5001, LK + ".slot2": 5002},
      "locks_text": ("1: FLOCK  ADVISORY  WRITE 620 00:1f:5001 0 EOF\n"          # z2's wrapper holds slot 1
                     "2: -> FLOCK  ADVISORY  WRITE 610 00:1f:5001 0 EOF\n"       # z1 queued 25 min, child 2 s old
                     "3: -> FLOCK  ADVISORY  WRITE 640 00:1f:5001 0 EOF\n"       # z4 (pty) queued 20 min
                     "4: -> FLOCK  ADVISORY  WRITE 630 00:1f:4242 0 EOF\n"),     # z3: a bare flock, 3 min
      "procs": {"610": {"cwd": "/var/tmp/wt-z1", "ppid": 600, "age_s": 2, "cmdline": ["flock", "-w", "5", "6"]},
                "600": {"cwd": "/var/tmp/wt-z1", "ppid": 590, "age_s": 1500, "cmdline": BL},
                "590": {"cwd": "/src/z1", "ppid": 1, "age_s": 9000,
                        "cmdline": ["/bin/zsh", "-c", "scripts/build-lock.sh cargo test"]},
                "620": {"cwd": "/src/z2", "ppid": 615, "age_s": 1, "cmdline": ["flock", "-n", "6"]},
                "615": {"cwd": "/src/z2", "ppid": 1, "age_s": 1800,
                        "cmdline": ["/usr/bin/bash", "scripts/build-lock.sh", "--each", "cargo build"]},
                "640": {"cwd": "/src/z4", "ppid": 635, "age_s": 4, "cmdline": ["flock", "-w", "5", "6"]},
                "635": {"cwd": "/src/z4", "ppid": 1, "age_s": 1200, "cmdline": BL},
                "630": {"cwd": "/src/z3", "ppid": 625, "age_s": 180,
                        "cmdline": ["flock", "/tmp/nostromo-cargo.lock", "cargo", "test"]},
                "625": {"cwd": "/src/z3", "ppid": 1, "age_s": 7200,
                        "cmdline": ["/bin/zsh", "-c", "flock /tmp/nostromo-cargo.lock cargo test # not build-lock.sh"]}},
      "git": {}}
fx6 = D / "fx6.json"
fx6.write_text(json.dumps(f6))
r6 = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx6), "--min-sample-s", "0"], capture_output=True,
                    text=True, env=dict(ENV, NOSTROMO_REPORTS_DIR=str(R6)))
j9 = json.loads(r6.stdout)
z = {x["label"]: x for x in j9["panes"]}
check("a build-lock.sh waiter is dated from its wrapper (25 min), not its 2 s flock child",
      z["z1"]["lock"] == {"role": "waiter", "age_min": 25.0})
check("... and its lane, an open headless turn, grades queued_on_lock with the real wait in the why",
      z["z1"]["suggested"]["category"] == "queued_on_lock" and "25.0 min" in z["z1"]["suggested"]["why"])
check("a build-lock.sh slot holder is dated from its wrapper too",
      z["z2"]["lock"] == {"role": "holder", "age_min": 30.0, "slot": "slot1"})
check("a bare flock under a shell that only mentions build-lock.sh keeps its own age",
      z["z3"]["lock"] == {"role": "waiter", "age_min": 3.0})
check("a pty lane whose spinner turn waits on the lock grades queued_on_lock, not busy_progressing",
      z["z4"]["lock"] == {"role": "waiter", "age_min": 20.0} and z["z4"]["suggested"]["category"] == "queued_on_lock")

# Remote runs (panel findings 2026-10-10..14): lanes build on shared build VMs through the product repo's
# `scripts/build_train.py remote-run`, with stderr in a per-run file. The snapshot saw only the local cargo lock and the
# build-train queue, so it graded w-gate queued_on_lock for 9+ rows while its battery built on build1, and w-feed
# busy_progressing for an hour while its run only sat queued. The run's log says which: `REMOTE-RUN requesting <vm>`
# then `QUEUE HOLDER {...}\tWAITING {...}` lines while it waits for the VM lock (queued), `HELD` / `REMOTE-RUN START`
# once it builds (running), `REMOTE-RUN END rc=` / `REMOTE-RUN-EXIT=` when it is done (ended). The LAST marker wins.
R7 = D / "rep7"
R7.mkdir()
ENV7 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R7))
utc = lambda m: (T - datetime.timedelta(minutes=m)).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
HOLD = json.dumps({"id": "nodeb-operator1-4056810-5094", "holder_host": "nodeb-operator1", "lane": "train-owner",
                   "purpose": "train train-20261013T025920Z", "since_utc": utc(50)})
WAIT = json.dumps({"id": "nodec-operator1-310902-19202", "holder_host": "nodec-operator1", "lane": "train-owner",
                   "purpose": "remote-run 6efd175df00f89a63141dff00282d7e639b4f2f0", "since_utc": utc(25)})
LOG_Q = ("REMOTE-RUN dirs target=/home/reviewer/x/remote-target-v1 clone=$HOME/x/remote-clone\n"
         "REMOTE-RUN clone ready: x/remote-clone\n"
         "REMOTE-RUN requesting build1 builder@192.0.2.202:/tmp/BUILD-VM-IN-USE.lock (queue; then /tmp/rb-slot1.lock)\n"
         + f"QUEUE HOLDER {HOLD}\tWAITING {WAIT}\t\n" * 3)
LOG_R = (LOG_Q + "HELD\nDISKGUARD before 71 92521914368 /home/reviewer/x/remote-target-v2\n"
         f"REMOTE-RUN START host=nodee-build1 sha={'a' * 40} head={'a' * 40} cwd=. utc={utc(40)} pg=ok redis=PONG\n"
         "   Compiling nostromo-core v0.1.0\ntest suite::case_17 ... ok\n")
LOG_E = LOG_R + f"REMOTE-RUN END rc=1 secs=7102 utc={utc(2)} pg=ok redis=PONG load=0.96\nREMOTE-RUN-EXIT=1\n"
RR = ["python3", "scripts/build_train.py", "remote-run", "--sha", "a" * 40, "--", "cargo", "test"]
f7 = {"panes": [pane("v1", "v1", "/src/v1"), pane("v2", "v2", "/src/v2"), pane("v3", "v3", "/src/v3"),
                pane("v4", "v4", "/src/v4")],
      "slots": [], "screens": {k: f"[assistant] {k} waiting on the remote run" for k in ("v1", "v2", "v3", "v4")},
      "train": {"consumed": 0, "claims": [], "queue": [{"lane": "v2", "ts": ts(30)}]},
      "procs": {
          # v1: claude -> zsh -c -> timeout -> python, all on one log: ONE queued run, waiting 25 min
          "700": {"cwd": "/src/v1", "ppid": 1, "age_s": 9000, "cmdline": ["claude"]},
          "701": {"cwd": "/var/tmp/wt-v1", "ppid": 700, "age_s": 1500,
                  "cmdline": ["/bin/zsh", "-c", "timeout 3h python3 scripts/build_train.py remote-run --sha x 2>run/remote.err"]},
          "702": {"cwd": "/var/tmp/wt-v1", "ppid": 701, "age_s": 1500, "cmdline": ["timeout", "3h"] + RR,
                  "fds": {"2": "/var/tmp/v1/run/remote.err", "1": "pipe:[4242]"}},
          "703": {"cwd": "/var/tmp/wt-v1", "ppid": 702, "age_s": 1499, "cmdline": RR,
                  "fds": {"2": "/var/tmp/v1/run/remote.err", "1": "pipe:[4242]"}},
          # v2: stderr a pipe, stdout the log (fd 1 fallback); building on build1 for 40 min
          "710": {"cwd": "/src/v2", "ppid": 1, "age_s": 9000, "cmdline": ["claude"]},
          "711": {"cwd": "/var/tmp/wt-v2", "ppid": 710, "age_s": 4000, "cmdline": RR,
                  "fds": {"2": "pipe:[99]", "1": "/var/tmp/v2/run/remote.out"}},
          # v3: disowned (ppid 1, cwd outside the clone); found by its log under the pane's cwd
          "720": {"cwd": "/var/tmp/elsewhere", "ppid": 1, "age_s": 8000, "cmdline": ["/usr/bin/python3", "-u"] + RR[1:],
                  "fds": {"2": "/src/v3/run/remote.err"}},
          # v4: only a shell whose -c text NAMES the script; not a remote run
          "730": {"cwd": "/src/v4", "ppid": 1, "age_s": 600,
                  "cmdline": ["/bin/zsh", "-c", "python3 scripts/build_train.py remote-run --sha x 2>e"],
                  "fds": {"2": "/var/tmp/v4/e"}}},
      "files": {"/var/tmp/v1/run/remote.err": LOG_Q, "/var/tmp/v2/run/remote.out": LOG_R, "/src/v3/run/remote.err": LOG_E,
                "/var/tmp/v4/e": LOG_Q},
      "file_age_s": {"/var/tmp/v1/run/remote.err": 20, "/var/tmp/v2/run/remote.out": 60, "/src/v3/run/remote.err": 120},
      "git": {}}
fx7 = D / "fx7.json"
fx7.write_text(json.dumps(f7))


def snap7():
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx7), "--min-sample-s", "0"],
                       capture_output=True, text=True, env=ENV7)
    try:
        return json.loads(r.stdout)
    except ValueError:
        print(r.stderr[-800:])
        return {"panes": []}


j10a = snap7()
va = {x["label"]: x for x in j10a["panes"]}
j10 = snap7()                                               # second sample: every transcript unchanged
v = {x["label"]: x for x in j10["panes"]}
rr = {k: (x.get("remote_run") or {}) for k, x in v.items()}
cat7 = {k: x["suggested"]["category"] for k, x in v.items()}
check("a remote run whose log ends in QUEUE HOLDER lines is queued, on its VM, dated from its process (25 min)",
      rr.get("v1", {}).get("state") == "queued" and rr["v1"].get("vm") == "build1"
      and rr["v1"].get("log") == "/var/tmp/v1/run/remote.err" and rr["v1"].get("age_min") == 25.0)
check("... and names the VM lock's holder", "train-owner" in str(rr.get("v1", {}).get("holder")))
check("a timeout/python chain on one log is ONE run, and a shell that only names the script is none",
      rr.get("v1", {}).get("count") == 1 and not v["v4"].get("remote_run"))
check("a lane whose open turn only waits on a queued remote run -> queued_on_lock (moving and unchanged alike)",
      cat7["v1"] == "queued_on_lock" and va["v1"]["suggested"]["category"] == "queued_on_lock"
      and "build1" in v["v1"]["suggested"]["why"])
check("a log with REMOTE-RUN START after the queue lines is running, on the START host (fd 1 fallback)",
      rr.get("v2", {}).get("state") == "running" and rr["v2"].get("host") == "nodee-build1"
      and rr["v2"].get("log") == "/var/tmp/v2/run/remote.out" and rr["v2"].get("age_min") == 40.0)
check("... and its lane is busy, NOT queued_on_lock, even with train work pending on an unchanged turn",
      cat7["v2"] == "busy_progressing" and "remote run" in v["v2"]["suggested"]["why"])
check("a log ending REMOTE-RUN-EXIT is ended with its rc; a disowned run is found by its log under the pane cwd",
      rr.get("v3", {}).get("state") == "ended" and rr["v3"].get("rc") == 1 and rr["v3"].get("log") == "/src/v3/run/remote.err")
check("an ended remote run leaves the lane's category alone but says so",
      cat7["v3"] == "busy_progressing" and "remote run ended rc=1" in v["v3"]["suggested"]["why"])
check("a pane with no remote run keeps its category", cat7["v4"] == "busy_progressing" and v["v4"].get("remote_run") is None)
txt7 = subprocess.run([sys.executable, str(TOOL), "--from-json", str(fx7), "--no-state-write"],
                      capture_output=True, text=True, env=ENV7).stdout
check("the text view names each lane's remote run", "remote-run: v1 queued build1" in txt7
      and "v2 running nodee-build1" in txt7 and "v3 ended rc=1" in txt7)

# samplecluster (harness-review 2026-11-03). panelwfc02e74:K2: the train dir came only from the env, defaulting to sampleproject's
# stale /var/tmp/build-train; floor-config.json `build_train_dir` names samplecluster's, the env still wins.
R8 = D / "rep8"
R8.mkdir()
TD = D / "samplecluster-train"
(TD / "results").mkdir(parents=True)
(TD / "queue.jsonl").write_text("".join(json.dumps({"ts": ts(m), "lane": "n1", "pr": n, "sha": f"{n:040d}", "note": ""}) + "\n"
                                        for m, n in ((90, 1), (30, 2), (20, 3))))
(TD / "consumed").write_text("1\n")
(R8 / "floor-config.json").write_text(json.dumps({"build_train_dir": str(TD)}))
LIVE8 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R8), OBSERVER_TERM_BROKER_URL="http://127.0.0.1:9", NOSTROMO_REVIEW_OBSERVER_TERM_DIR=str(D))
LIVE8.pop("NOSTROMO_BUILD_TRAIN_DIR", None)


def live8(env):
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--no-state-write"], capture_output=True, text=True, env=env)
    try:
        return json.loads(r.stdout).get("train") or {}
    except ValueError:
        return {"err": r.stderr[-300:]}


t8 = live8(LIVE8)
check("K2: the train dir comes from floor-config.json build_train_dir (samplecluster's results format, its queue read)",
      t8.get("dir") == str(TD) and t8.get("queued") == 3 and t8.get("format") == "results")
check("K2: NOSTROMO_BUILD_TRAIN_DIR still overrides floor-config", live8(dict(LIVE8, NOSTROMO_BUILD_TRAIN_DIR=str(D / "none"))) == {})
# tick-snapshot-train-legacy-queue (17 sightings): a ship whose local train is retired (train2 runs on AWS) kept
# reading the dead /var/tmp/build-train spool and printed "STALLED 751m, 218 unbuilt claims" every tick.
# `build_train_dir: "none"` (or the env) switches the block off and says so, instead of naming a path that must not exist.
(R8 / "floor-config.json").write_text(json.dumps({"build_train_dir": "none"}))
check('OFF: floor-config build_train_dir "none" reads no train spool and reports the block as off', live8(LIVE8) == {"off": True})
_r8 = subprocess.run([sys.executable, str(TOOL), "--no-state-write"], capture_output=True, text=True, env=LIVE8)
check("OFF: the text view says the train block is off, never STALLED or a claim count",
      "train: not read" in _r8.stdout and "STALLED" not in _r8.stdout and "train liveness" not in _r8.stdout)
check('OFF: NOSTROMO_BUILD_TRAIN_DIR=none does the same from the env',
      live8(dict(LIVE8, NOSTROMO_BUILD_TRAIN_DIR="None")) == {"off": True})
(R8 / "floor-config.json").write_text(json.dumps({"build_train_dir": str(TD)}))

# samplecluster's train: newest registration per PR after the cursor; built when a results/<id>.json lists that PR head as a
# member, waiting when waiting.jsonl holds it, running when a live `train.sh run` has it in members.txt. Liveness:
# lines registered after the last run started, with no runner, for how long (tick-prelude-train-liveness).
# T1 (panelwf850c81:M0): lanes build through tools/build-train/remote-cargo, whose stderr markers say queued (lane job,
# builder, synced, all slots busy) / building (slot S of N) / done (exit N). panelwf8032ab:M5: a process in
# /var/tmp/samplecluster-<lane>/ belongs to that lane with no ancestor in its cwd. cargo-lock-orphan-holder: the lock pid has
# exited and an orphan `sleep` holds the file. T3: topics from the newest decision row; `starting` after a broker bounce.
R9 = D / "rep9"
R9.mkdir()
TX9 = D / "projects9"
for cwd, rowsx in (("/src/n6", [{"type": "user", "message": {"content": "go"}},
                                {"type": "assistant", "timestamp": "2026-11-03T00:29:45Z",
                                 "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "done"}]}},
                                {"type": "last-prompt"}, {"type": "queue-operation"}]),
                   ("/src/n7", [{"type": "assistant", "message": {"stop_reason": "tool_use", "content": []}},
                                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}}])):
    pd = TX9 / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    pd.mkdir(parents=True)
    (pd / "s.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rowsx))
RC = ["python3", "-I", "/var/tmp/samplecluster-n1/wt-a/tools/build-train/remote_cargo.py", "--lane", "n1", "--", "cargo", "xtask", "ci"]
LOG_RCQ = ("remote-cargo: another job of lane n1 is running; waiting for it\n"
           "[builder] 2026-11-03T06:23:10Z n1 SHARED samplecluster-x86-cross-build (--allow-shared, non-exclusive) purpose=x\n"
           "remote-cargo: synced 5857 files (0 pruned, 137 changed since the lane's last sync) at 8b92614893f0 in 13.6 s\n"
           "remote-cargo: all slots busy; waiting\n")
LOG_RCR = LOG_RCQ + "remote-cargo: lane n2 slot 3 of 4, -j 16, rustc 1.98.1 (48a229cea 2026-09-01)\ntest a ... ok\n"
LOG_RCE = LOG_RCR + "test result: ok.\nremote-cargo: exit 0 = cargo's own status\n"
f9 = {"panes": [pane("x1", "n1", "/src/n1"), pane("x2", "n2", "/src/n2"), pane("x3", "n3", "/src/n3"),
                pane("x4", "n4", "/src/n4"), pane("x5", "n5", "/src/n5"),
                pane("x6", "n6", "/src/n6", headless_state="starting", idle_for_secs=120, topic="31 Oct brief"),
                pane("x7", "n7", "/src/n7", headless_state="starting", idle_for_secs=120), pane("x8", "n8", "/src/n8")],
      "slots": [], "screens": {k: "[assistant] building" for k in ("x1", "x2", "x3", "x4", "x5")},
      "lock_inode": 4242,
      "locks_text": ("1: FLOCK  ADVISORY  WRITE 1651331 00:1f:4242 0 EOF\n"        # exited; its sleep child holds the file
                     "2: -> FLOCK  ADVISORY  WRITE 2823518 00:1f:4242 0 EOF\n"),   # n4's ci in /var/tmp/samplecluster-n4/wt-s1
      "fd_holders": {"/tmp/nostromo-cargo.lock": [1655525]},
      "procs": {"1655525": {"cwd": "/src/n5", "ppid": 1, "age_s": 200, "cmdline": ["sleep", "600"]},
                "2823518": {"cwd": "/var/tmp/samplecluster-n4/wt-s1", "ppid": 1, "age_s": 600,
                            "cmdline": ["cargo", "xtask", "ci", "-j", "2"]},
                # n1: orphaned (ppid 1), cwd and log only under /var/tmp/samplecluster-n1/: waiting for a builder slot
                "800": {"cwd": "/var/tmp/samplecluster-n1/wt-a", "ppid": 1, "age_s": 480, "cmdline": RC,
                        "fds": {"2": "/var/tmp/samplecluster-n1/ci.log", "1": "/var/tmp/samplecluster-n1/ci.log"}},
                "810": {"cwd": "/src/n2", "ppid": 1, "age_s": 900, "cmdline": ["timeout", "3000", "tools/build-train/remote-cargo",
                                                                               "--lane", "n2", "--", "cargo", "test"],
                        "fds": {"2": "/var/tmp/n2.log"}},
                "811": {"cwd": "/src/n2", "ppid": 810, "age_s": 900, "cmdline": RC[:2] + ["/src/n2/tools/build-train/remote_cargo.py"]
                        + RC[3:], "fds": {"2": "/var/tmp/n2.log"}},
                "820": {"cwd": "/src/n3", "ppid": 1, "age_s": 3000, "cmdline": RC, "fds": {"2": "/src/n3/ci.log"}},
                "830": {"cwd": "/tmp/remote-cargo-1000", "ppid": 1, "age_s": 9000,
                        "cmdline": ["/usr/bin/python3", "-I", "/src/n3/tools/build-train/remote_cargo.py", "reap"],
                        "fds": {"2": "/src/n3/reaper.log"}},
                "840": {"cwd": "/src/n8", "ppid": 1, "age_s": 30, "cmdline": RC, "fds": {"2": "/src/n8/ci.log"}}},
      "files": {"/var/tmp/samplecluster-n1/ci.log": LOG_RCQ, "/var/tmp/n2.log": LOG_RCR, "/src/n3/ci.log": LOG_RCE,
                "/src/n3/reaper.log": "", "/src/n8/ci.log": LOG_RCQ.splitlines(True)[1]},
      "train": {"consumed": 1, "dir": "/var/tmp/samplecluster-train",
                "queue": [{"ts": ts(600), "lane": "n2", "pr": 9, "sha": "a"},       # before the cursor: consumed
                          {"ts": ts(300), "lane": "n2", "pr": 10, "sha": "b"},      # built by train-old
                          {"ts": ts(200), "lane": "n3", "pr": 11, "sha": "c"},      # waiting on GitHub checks
                          {"ts": ts(120), "lane": "n3", "pr": 12, "sha": "d"},      # unbuilt, before the last run began
                          {"ts": ts(40), "lane": "n3", "pr": 13, "sha": "e0"},      # superseded by the next line
                          {"ts": ts(35), "lane": "n3", "pr": 13, "sha": "e"}],      # unbuilt since the last run began
                "results": [{"train_id": "train-" + (T - datetime.timedelta(minutes=60)).astimezone(datetime.timezone.utc)
                             .strftime("%Y%m%dT%H%M%SZ"), "verdict": "green", "age_min": 50,
                             "members": [{"pr": 10, "sha": "b", "lane": "n2"}]}],
                "waiting": [{"pr": 11, "sha": "c", "lane": "n3", "check": "approval"}]},
      "git": {}}
fx9 = D / "fx9.json"
fx9.write_text(json.dumps(f9))
(R9 / f"orchestrator-{T.strftime('%Y-%m-%d')}.jsonl").write_text(
    json.dumps({"ts": ts(30), "pane_id": "x6", "topic": "WP-M0-01 probe", "category": "idle_prompt"}) + "\n"
    + json.dumps({"ts": ts(5), "pane_id": "x6", "topic": "#539 B4/A7; #524 rebase", "category": "idle_prompt"}) + "\n"
    + json.dumps({"ts": ts(3), "pane_id": "x6", "topic": "", "category": "idle_prompt"}) + "\n")
ENV9 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R9), NOSTROMO_CLAUDE_PROJECTS=str(TX9))


def snap9(fx=fx9):
    r = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx), "--min-sample-s", "0"],
                       capture_output=True, text=True, env=ENV9)
    try:
        return json.loads(r.stdout)
    except ValueError:
        print(r.stderr[-1500:])
        return {"panes": [], "train": {}, "lock": {}}


j11 = snap9()
n = {x["label"]: x for x in j11["panes"]}
nrr = {k: (x.get("remote_run") or {}) for k, x in n.items()}
ncat = {k: x["suggested"]["category"] for k, x in n.items()}
tr9 = j11.get("train") or {}
check("samplecluster train: newest registration per PR after the cursor; built, waiting and superseded heads are not pending",
      tr9.get("lanes") == {"n3": {"pending": 2, "running": 0, "oldest_min": 120, "waiting": 1}})
check("samplecluster train liveness: no runner, 1 line registered after the last run began, no runner for 35 min -> STALLED",
      (tr9.get("liveness") or {}).get("new_unbuilt") == 1 and tr9["liveness"].get("no_runner_min") == 35
      and tr9["liveness"].get("stalled") is True and tr9.get("runner") is None
      and (tr9.get("last_train") or {}).get("verdict") == "green")
f9r = dict(f9, procs=dict(f9["procs"], **{"900": {"cwd": "/var/tmp/samplecluster-train", "ppid": 1, "age_s": 300,
                                                 "cmdline": ["bash", "/var/tmp/samplecluster-train/bin/x/tools/build-train/train.sh", "run"],
                                                 "fds": {"1": "/var/tmp/samplecluster-train/results/train-20261103T062035Z.log"}}}),
           files=dict(f9["files"], **{"/var/tmp/samplecluster-train/results/train-20261103T062035Z.log": ""}),
           train=dict(f9["train"], members=["13 e n3"]))
fx9r = D / "fx9r.json"
fx9r.write_text(json.dumps(f9r))
tr9r = snap9(fx9r).get("train") or {}
check("samplecluster train with a live `train.sh run`: its members.txt PRs are running, and the train is not stalled",
      (tr9r.get("lanes") or {}).get("n3", {}).get("running") == 1 and (tr9r.get("runner") or {}).get("pid") == 900
      and tr9r["runner"].get("train_id") == "train-20261103T062035Z" and not tr9r["liveness"]["stalled"])
check("T1: a remote-cargo job whose log ends 'all slots busy; waiting' is queued for a builder slot, found by its "
      "/var/tmp/samplecluster-<lane>/ cwd with no ancestor in the pane",
      nrr.get("n1", {}).get("state") == "queued" and "builder slot" in str(nrr["n1"].get("wait"))
      and nrr["n1"].get("age_min") == 8.0)
check("T1: ... and its lane grades queued_on_lock (waiting), not busy_progressing",
      ncat.get("n1") == "queued_on_lock" and "waiting for a builder slot" in n["n1"]["suggested"]["why"])
check("T1: 'lane L slot 3 of 4' is building on builder slot 3/4 (one run for timeout + python); busy_progressing",
      nrr.get("n2", {}).get("state") == "running" and nrr["n2"].get("host") == "builder slot 3/4"
      and nrr["n2"].get("count") == 1 and ncat.get("n2") == "busy_progressing")
check("T1: 'remote-cargo: exit 0 = ...' is ended rc=0; `remote_cargo.py reap` is not a job",
      nrr.get("n3", {}).get("state") == "ended" and nrr["n3"].get("rc") == 0 and nrr["n3"].get("count") == 1)
check("T1: a job whose log so far is only offcard_build's `[builder] ... SHARED` line (claimed, syncing) is queued",
      nrr.get("n8", {}).get("state") == "queued" and "builder" in str(nrr["n8"].get("wait")))
check("M5: a lock waiter in /var/tmp/samplecluster-n4/wt-s1 (ppid 1) is n4's, and n4 grades queued_on_lock",
      (j11.get("lock") or {}).get("waiters", [{}])[0].get("owner_cwd") == "/src/n4" and ncat.get("n4") == "queued_on_lock")
check("orphan holder: the exited lock pid's file holder is named (sleep 600, n5's) and n5 is NOT graded as holding it",
      (j11.get("lock") or {}).get("holder", {}).get("orphan_fd_holders") == [{"pid": 1655525, "cmd": "sleep 600",
                                                                             "owner_cwd": "/src/n5"}]
      and n["n5"].get("lock") is None)
check("T3: topic is the newest non-empty decision-row topic; the broker's spawn brief is kept as topic_brief",
      n["n6"].get("topic") == "#539 B4/A7; #524 rebase" and n["n6"].get("topic_brief") == "31 Oct brief"
      and "decision row" in n["n6"].get("topic_source", ""))
check("T3: headless_state=starting with a transcript whose last turn ended -> idle_prompt, not busy_progressing",
      ncat.get("n6") == "idle_prompt" and "last turn ended" in n["n6"]["suggested"]["why"])
check("T3: headless_state=starting mid-turn (last record a tool result) stays busy_progressing/low",
      ncat.get("n7") == "busy_progressing" and n["n7"]["suggested"]["confidence"] == "low")
txt9 = subprocess.run([sys.executable, str(TOOL), "--from-json", str(fx9), "--no-state-write"],
                      capture_output=True, text=True, env=ENV9).stdout
check("text view: the orphan holder by pid and command, the waiter by lane, train liveness, remote-cargo states",
      "held by orphan `sleep 600` pid 1655525 of n5" in txt9 and "waiters n4" in txt9
      and "STALLED: queued lines with no runner for 35m" in txt9
      and "n1 queued waiting for a builder slot" in txt9 and "n2 running builder slot 3/4" in txt9)

# tick-snapshot-train-retired (harness-review 2026-11-22): samplecluster replaced its two-slot train with a merge queue on 16-18
# Nov; floor-config's build_train_dir still named the dead train, so every lane read STALLED (no runner 8000+ min) and
# arm64 reds on main (only an arm_leg_end red in events.jsonl) never reached the XO. floor-config `merge_queue_dir` (env
# NOSTROMO_MERGE_QUEUE_DIR) wins when it holds a state.json.
MQ = D / "mq"
MQ.mkdir()
MAIN = "c0ffee" + "0" * 34


def zts(m):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")


(MQ / "state.json").write_text(json.dumps({
    "mode": "live", "saved_at": zts(2), "main": MAIN, "blocked": {}, "land_wait_since": {},
    "pipeline": {"backlog": [], "entries": {"21@" + "a" * 40: {"pr": 21, "sha": "a" * 40, "parent": None, "rank": 1},
                                            "22@" + "b" * 40: {"pr": 22, "sha": "b" * 40, "parent": None, "rank": 2}},
                 "units": [{"id": "u9", "members": ["21@" + "a" * 40], "state": "gating"}]},
    "meta": {"21@" + "a" * 40: {"lane": "n2", "registered_at": zts(70)},
             "22@" + "b" * 40: {"lane": "n3", "registered_at": zts(50)},
             "23@" + "c" * 40: {"lane": "n5", "registered_at": zts(90)},
             "24@" + "d" * 40: {"lane": "n6", "registered_at": zts(900)}},
    "arm": {"blocked_on": None, "done": {}, "green": "f" * 40}}))
(MQ / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in (
    {"at": zts(600), "event": "pipe_evicted", "key": "24@" + "d" * 40, "detail": "xtask-ci: old.log"},   # outside the window
    {"at": zts(40), "event": "arm_leg_start", "tag": "top", "revision": MAIN, "lane": "mq-8"},
    {"at": zts(30), "event": "landed", "key": "20@" + "e" * 40, "pr": 20, "commit": MAIN},
    {"at": zts(20), "event": "pipe_evicted", "key": "23@" + "c" * 40, "detail": "xtask-ci: /mq/logs/u8-xtask-ci.log"},
    {"at": zts(15), "event": "step_start", "unit": "u9", "step": "xtask-ci"},
    {"at": zts(10), "event": "arm_leg_end", "tag": "top", "revision": MAIN, "verdict": "red", "rc": 1,
     "log": "/mq/logs/arm-top.log"})) + "not json\n")
R10 = D / "rep10"
R10.mkdir()
(R10 / "floor-config.json").write_text(json.dumps({"build_train_dir": str(TD), "merge_queue_dir": str(MQ)}))
LIVE10 = dict(LIVE8, NOSTROMO_REPORTS_DIR=str(R10))


def live10(env=LIVE10, text=False):
    r = subprocess.run([sys.executable, str(TOOL), "--no-state-write"] + ([] if text else ["--json"]),
                       capture_output=True, text=True, env=env)
    if text:
        return r.stdout
    try:
        return json.loads(r.stdout).get("train") or {}
    except ValueError:
        return {"err": r.stderr[-300:]}


t10 = live10()
check("MQ1: floor-config merge_queue_dir wins over build_train_dir (format mq, the queue's dir, mode, main)",
      t10.get("format") == "mq" and t10.get("dir") == str(MQ) and t10.get("mode") == "live"
      and t10.get("main") == MAIN[:12] and t10.get("queued") == 2)
check("MQ2: per lane from meta[key].lane: n2's entry in a gating unit is running, n3's is pending (oldest 50m)",
      (t10.get("lanes") or {}).get("n2") == {"pending": 0, "running": 1, "oldest_min": 70}
      and (t10.get("lanes") or {}).get("n3") == {"pending": 1, "running": 0, "oldest_min": 50})
check("MQ3: a PR evicted 20 min ago shows on its lane with the reason; one evicted 10 h ago does not",
      ((t10.get("lanes") or {}).get("n5") or {}).get("evicted") == [{"pr": 23, "reason": "xtask-ci: /mq/logs/u8-xtask-ci.log",
                                                                     "age_min": 20}]
      and "n6" not in (t10.get("lanes") or {}) and [e["pr"] for e in t10.get("evicted") or []] == [23])
arm10 = t10.get("arm") or {}
check("MQ4: an arm_leg_end red on main shows as the arm status (red, revision, top leg); the leg is no longer running",
      arm10.get("red") is True and (arm10.get("last") or {}).get("verdict") == "red"
      and arm10["last"].get("revision") == MAIN[:12] and arm10.get("leg_running") is None)
check("MQ5: last landing and a fresh queue (events.jsonl just written) is not stalled",
      (t10.get("last_landed") or {}).get("pr") == 20 and (t10.get("last_landed") or {}).get("age_min") == 30
      and (t10.get("liveness") or {}).get("stalled") is False)
txt10 = live10(text=True)
check("MQ6: the text view names the queue, the arm red, the eviction on its lane and the lanes' queue entries",
      f"merge queue ({MQ}): mode live" in txt10 and "ARM RED" in txt10 and f"last RED on {MAIN[:12]} (top)" in txt10
      and "#23 n5 20m ago (xtask-ci:" in txt10 and "n5 0 pending/0 running/1 evicted" in txt10
      and "n2 0 pending/1 running" in txt10 and "active 0m ago" in txt10 and "train liveness" not in txt10)
old = (datetime.datetime.now() - datetime.timedelta(minutes=90)).timestamp()
os.utime(MQ / "events.jsonl", (old, old))
t10s = live10()
check("MQ7: events.jsonl unwritten for 90 min reads stalled (quiet 90m), and the text view says so",
      (t10s.get("liveness") or {}).get("stalled") is True and t10s["liveness"].get("quiet_min") == 90
      and "STALLED: no queue activity for 90m" in live10(text=True))
check("MQ8: NOSTROMO_MERGE_QUEUE_DIR overrides floor-config; a queue dir with no state.json falls back to the old "
      "train (build_train_dir, results format) unchanged",
      live10(dict(LIVE10, NOSTROMO_MERGE_QUEUE_DIR=str(D / "no-mq"))).get("format") == "results"
      and live10(dict(LIVE10, NOSTROMO_MERGE_QUEUE_DIR=str(D / "no-mq"))).get("dir") == str(TD))
# The pane rows: a lane's queue entry reaches train_suggest like a train line did (n2 is busy_progressing on a running
# remote build in fx9), and an evicted PR is on its lane's row.
j10 = subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx9), "--min-sample-s", "0",
                      "--no-state-write"], capture_output=True, text=True,
                     env=dict(ENV9, NOSTROMO_MERGE_QUEUE_DIR=str(MQ)))
try:
    n10 = {x["label"]: x for x in json.loads(j10.stdout)["panes"]}
except (ValueError, KeyError):
    n10 = {}
    print(j10.stderr[-1500:])
check("MQ9: pane rows carry the queue: n2's suggestion names its running entry, n5's row has its eviction",
      "build train: 0 pending, 1 running" in ((n10.get("n2") or {}).get("suggested") or {}).get("why", "")
      and ((n10.get("n5") or {}).get("train") or {}).get("evicted", [{}])[0].get("pr") == 23)

# The v3 train (tick-has-no-train-facts, 20 Dec): its rows live in <build_train_dir>/state.db, which the spool reader
# could not read, so the block was off and 12 of 14 lanes sat idle "waiting on rows" with nothing to check that against.
import sqlite3
import time
N3 = int(time.time())
V3 = [["l4mr17808-8ce4f838-n", "queued", N3 - 600, None, None], ["l4eq17785-7f27b9f9-3", "running", N3 - 1800, N3 - 1500, None],
      ["l12t17805-0afeaabb-4", "running", N3 - 2400, N3 - 2400, None], ["l2b58s17801-cfd0eb92-u", "ended", N3 - 6400, N3 - 6360, N3 - 6300],
      ["cover17488g1281-2c39d625-u", "running", N3 - 60, N3 - 60, None]]
R11 = D / "rep11"
R11.mkdir()
(R11 / "floor-config.json").write_text(json.dumps({"train_lane_labels": {"4": "sampleproject4", "2": "sampleproject2"}}))
fx11 = D / "fx11.json"
fx11.write_text(json.dumps({"panes": [pane("q4", "sampleproject4", "/src/q4", headless_state="idle", idle_for_secs=900),
                                      pane("q2", "sampleproject2", "/src/q2", headless_state="idle", idle_for_secs=1500),
                                      pane("q12", "remote-l12", "/src/q12")],
                            "slots": [], "train": {"dir": "/x/train-v3", "v3": V3}}))
E11 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R11))
j11v = json.loads(subprocess.run([sys.executable, str(TOOL), "--json", "--from-json", str(fx11), "--no-state-write"],
                                 capture_output=True, text=True, env=E11).stdout)
l11 = (j11v.get("train") or {}).get("lanes") or {}
b11 = {p["label"]: p["suggested"] for p in j11v["panes"]}
check("V3: rows are counted per lane from the tag (config map, else a label ending l<N>); cover rows carry no lane",
      j11v["train"].get("format") == "v3" and set(l11) == {"sampleproject4", "sampleproject2", "remote-l12"}
      and (l11["sampleproject4"]["pending"], l11["sampleproject4"]["running"], l11["sampleproject4"]["newest_start_min"]) == (1, 1, 25)
      and (l11["sampleproject2"]["pending"], l11["sampleproject2"]["running"], l11["sampleproject2"]["last_end_min"]) == (0, 0, 105))
check("V3: an ended turn with rows running stays idle_prompt and is told to take its next step, never queued_on_lock",
      b11["sampleproject4"]["category"] == "idle_prompt" and "1 running, 1 queued" in b11["sampleproject4"]["why"]
      and "give it its next plan step now" in b11["sampleproject4"]["why"])
check("V3: an ended turn whose rows all ended is told there is no row left to wait for",
      b11["sampleproject2"]["category"] == "idle_prompt" and "no row left to wait for" in b11["sampleproject2"]["why"])
check("V3: a moving turn with rows running keeps busy_progressing/high (no downgrade) and carries the fact",
      (b11["remote-l12"]["category"], b11["remote-l12"]["confidence"]) == ("busy_progressing", "high")
      and "own train rows: 1 running" in b11["remote-l12"]["why"])
TD3 = D / "train-v3"
TD3.mkdir()
con3 = sqlite3.connect(TD3 / "state.db")
con3.execute("PRAGMA journal_mode=WAL")
con3.execute("CREATE TABLE rows (tag TEXT PRIMARY KEY, state TEXT, queued_at INTEGER, started_at INTEGER, ended_at INTEGER)")
con3.executemany("INSERT INTO rows VALUES (?,?,?,?,?)", V3 + [["l3old-x-1", "ended", N3 - 90000, N3 - 90000, N3 - 80000]])
con3.commit()                    # left open: a live writer with its -wal present, as on the box
(R11 / "floor-config.json").write_text(json.dumps({"build_train_dir": str(TD3)}))
L11 = dict(E11, OBSERVER_TERM_BROKER_URL="http://127.0.0.1:9", NOSTROMO_REVIEW_OBSERVER_TERM_DIR=str(D))
L11.pop("NOSTROMO_BUILD_TRAIN_DIR", None)
t11 = live8(L11)
check("V3: a build_train_dir holding state.db is read live (format v3; rows that ended over 6 h ago are left out)",
      t11.get("format") == "v3" and set(t11.get("lanes") or {}) == {"L4", "L2", "L12"})
con3.close()

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: snapshot facts and suggested categories on a fixture fleet")
