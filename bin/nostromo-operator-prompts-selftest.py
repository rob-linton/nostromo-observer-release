#!/usr/bin/env python3
"""Self-test for bin/nostromo-operator-prompts.py on a throwaway project dir with every record shape.

Kept: a human turn, a queued prompt (attachment origin.kind=human), a typed slash command, a Slack
-ask corpus row. Dropped: a scheduled /loop turn AND its queue enqueue, an empty queued-user record, a
system-reminder, the term's [recovery] kickstarter, anything older than the window. Zero messages is
VACUOUS (exit 2), never "no drift".
Run: python3 bin/nostromo-operator-prompts-selftest.py   (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-operator-prompts.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="opprompts-selftest-"))
REPO = "/fake/src/nostromo-observer"
P = D / "projects" / REPO.replace("/", "-")
P.mkdir(parents=True)
(D / "rep").mkdir()
now = datetime.datetime.now(datetime.timezone.utc)
N, OLD = now.isoformat(), (now - datetime.timedelta(hours=100)).isoformat()
rows = [
    {"type": "user", "timestamp": N, "turnOrigin": "human", "message": {"role": "user", "content": "STOP DRIFTING and fix the deploy"}},
    {"type": "user", "timestamp": N, "turnOrigin": "scheduled", "message": {"role": "user", "content": "/tick"}},
    {"type": "queue-operation", "timestamp": N, "content": "/tick"},
    {"type": "attachment", "timestamp": N, "attachment": {"origin": {"kind": "human"}, "prompt": "queued: go the recommendation"}},
    {"type": "user", "timestamp": N, "message": {"role": "user", "content": ""}},
    {"type": "user", "timestamp": N, "message": {"role": "user", "content": "<system-reminder>ignore</system-reminder>"}},
    {"type": "user", "timestamp": N, "message": {"role": "user", "content": "[recovery] kickstart the controller"}},
    {"type": "user", "timestamp": N, "turnOrigin": "human",
     "message": {"role": "user", "content": "<command-message>blockers</command-message><command-name>/blockers</command-name>"}},
    {"type": "user", "timestamp": OLD, "turnOrigin": "human", "message": {"role": "user", "content": "too old to count"}},
]
(P / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
(D / "rep" / "slack-ask-corpus.jsonl").write_text(json.dumps({"ts": str(time.time()), "text": "ship it"}) + "\n")
env = dict(os.environ, NOSTROMO_CLAUDE_PROJECTS=str(D / "projects"), NOSTROMO_OBSERVER_REPO=REPO,
           NOSTROMO_REPORTS_DIR=str(D / "rep"))
r = subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True, env=env)
j = json.loads(r.stdout)
texts = [m["text"] for m in j["messages"]]
check("exit 0 with messages", r.returncode == 0)
check("keeps the human turn, the queued prompt, the typed slash command and the Slack row",
      sorted(texts) == sorted(["STOP DRIFTING and fix the deploy", "queued: go the recommendation",
                               "[slash] /blockers", "[slack] ship it"]))
check("drops the scheduled /tick and its enqueue", not any(t.startswith("/tick") for t in texts))
check("drops system-reminder, [recovery], empty and out-of-window records",
      not any(("system-reminder" in t) or t.startswith("[recovery]") or t == "" or "too old" in t for t in texts))
check("per-shape counts are reported", j["shapes"]["queued_attachment"] == 1 and j["shapes"]["slack"] == 1)
env2 = dict(env, NOSTROMO_CLAUDE_PROJECTS=str(D / "none"), NOSTROMO_REPORTS_DIR=str(D / "none"))
r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, env=env2)
check("zero messages is VACUOUS and exits 2", r.returncode == 2 and "VACUOUS" in r.stdout)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: operator-prompt extraction over every record shape, with the non-vacuity guard")
