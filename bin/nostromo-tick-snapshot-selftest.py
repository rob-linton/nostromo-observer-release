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
      and "nodee train" in q["l3"]["suggested"]["why"])
check("files changed on two lanes' committed branches are an overlap even with clean trees",
      j5["overlaps"] == [{"file": "scripts/lane.sh", "lanes": ["l1", "l2"]}] and q["l1"]["git"]["dirty_count"] == 0)
txt3 = subprocess.run([sys.executable, str(TOOL), "--from-json", str(fx3), "--no-state-write"],
                      capture_output=True, text=True, env=ENV3).stdout
check("the text view names the slot queue, the train and the overlap",
      "lock slot1: holder l4" in txt3 and "waiters l1" in txt3 and "l3 1 pending" in txt3 and "scripts/lane.sh [l1, l2]" in txt3)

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

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: snapshot facts and suggested categories on a fixture fleet")
