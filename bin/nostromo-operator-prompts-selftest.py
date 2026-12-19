#!/usr/bin/env python3
"""Self-test for bin/nostromo-operator-prompts.py on a throwaway project dir with every record shape.

Kept: a human turn, a queued prompt (attachment origin.kind=human, folded with its enqueue), a typed
slash command (twice, 6 h apart: two acts), an AskUserQuestion answer, Slack -ask corpus rows (a bare '1'
included). Dropped: a scheduled /loop turn AND its queue enqueue, an empty queued-user record, a
system-reminder, the term's [recovery] kickstarter, isMeta companions (a Read image caption, a skill body),
anything older than the window. Zero messages is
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
EARLIER = (now - datetime.timedelta(hours=6)).isoformat()
N_PLUS = (now + datetime.timedelta(seconds=2)).isoformat()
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
    # The same slash command typed again 6 h earlier is a second operator act, not a duplicate (panelwf964117:M8).
    {"type": "user", "timestamp": EARLIER, "turnOrigin": "human",
     "message": {"role": "user", "content": "<command-message>blockers</command-message><command-name>/blockers</command-name>"}},
    # A queued prompt's enqueue lands seconds after its attachment: one message, not two.
    {"type": "queue-operation", "timestamp": N_PLUS, "content": "queued: go the recommendation"},
    # A scheduled fire is recorded as command markup; its enqueue holds the bare command.
    {"type": "user", "timestamp": N, "turnOrigin": "scheduled",
     "message": {"role": "user", "content": "<command-message>super-tick</command-message>\n<command-name>/super-tick</command-name>"}},
    {"type": "queue-operation", "timestamp": N, "content": "/super-tick"},
    {"type": "queue-operation", "timestamp": EARLIER, "content": "/super-tick"},
    # A /blockers answer is a tool_result with toolUseResult.answers (panelwfc2370a:M1).
    {"type": "user", "timestamp": N, "toolUseResult": {"questions": [], "answers": {"Land the fix now?": "Land fix, malformed proof later"},
     "annotations": {"Land the fix now?": {"notes": "and tell w-xtr"}}},
     "message": {"role": "user", "content": [{"type": "tool_result", "content": "Your questions have been answered: ..."}]}},
    # The XO's Read of a PNG: the tool_result carries the image, and an isMeta turnCompanion row carries its
    # '[Image: …]' caption (07efc6da line 18374). Neither is the operator (operator-prompts-counts-meta-images).
    {"type": "user", "timestamp": N, "message": {"role": "user", "content": [{"type": "tool_result", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0K"}}]}]}},
    {"type": "user", "timestamp": N, "isMeta": True, "turnCompanion": True,
     "message": {"role": "user", "content": "[Image: original 2064x1152, displayed at 2000x1116. Multiply coordinates by 1.03 to map to original image.]"}},
    # A skill body and a Skill-tool invocation are isMeta companions too, not typed slash commands.
    {"type": "user", "timestamp": N, "isMeta": True, "turnCompanion": True,
     "message": {"role": "user", "content": [{"type": "text", "text": "Base directory for this skill: /x/.nostromo-review-agent/skills/pane-ops"}]}},
    {"type": "user", "timestamp": N, "isMeta": True, "turnCompanion": True,
     "message": {"role": "user", "content": "<command-message>workflow-authoring</command-message>\n<command-name>workflow-authoring</command-name>"}},
]
(P / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
# reviewer answers multiple-choice questions with a bare '1' (panelwf2d3909:C4): a one-character answer is a ruling.
(D / "rep" / "slack-ask-corpus.jsonl").write_text(json.dumps({"ts": str(time.time()), "text": "ship it"}) + "\n"
                                                  + json.dumps({"ts": str(time.time()), "text": "1"}) + "\n"
                                                  + json.dumps({"ts": str(time.time()), "text": "  "}) + "\n")
env = dict(os.environ, NOSTROMO_CLAUDE_PROJECTS=str(D / "projects"), NOSTROMO_OBSERVER_REPO=REPO,
           NOSTROMO_REPORTS_DIR=str(D / "rep"))
r = subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True, env=env)
j = json.loads(r.stdout)
texts = [m["text"] for m in j["messages"]]
check("exit 0 with messages", r.returncode == 0)
ANSWER = "[answer] Land the fix now? -> Land fix, malformed proof later (notes: and tell w-xtr)"
check("keeps the human turn, the queued prompt, both typed slash commands, the answer and the Slack row",
      sorted(texts) == sorted(["STOP DRIFTING and fix the deploy", "queued: go the recommendation",
                               "[slash] /blockers", "[slash] /blockers", ANSWER, "[slack] ship it", "[slack] 1"]))
check("a one-character Slack answer is kept; a blank one is not", "[slack] 1" in texts and j["shapes"]["slack"] == 2)
check("drops the Read image tool_result and its isMeta '[Image: …]' caption", not any("[Image" in t for t in texts))
check("drops isMeta skill bodies and Skill-tool invocation markup",
      not any(t.startswith("Base directory") or "workflow-authoring" in t for t in texts))
check("a repeated slash command keeps both timestamps",
      sorted(m["ts"] for m in j["messages"] if m["text"] == "[slash] /blockers") == sorted([EARLIER, N]))
check("a queued prompt's attachment and enqueue fold into one message", texts.count("queued: go the recommendation") == 1)
check("an AskUserQuestion answer is counted", j["shapes"].get("answer") == 1)
check("drops the scheduled /tick and its enqueue", not any(t.startswith("/tick") for t in texts))
check("drops the enqueue of a scheduled fire recorded as command markup",
      not any(t.endswith("/super-tick") for t in texts))
check("drops system-reminder, [recovery], empty and out-of-window records",
      not any(("system-reminder" in t) or t.startswith("[recovery]") or t == "" or "too old" in t for t in texts))
check("per-shape counts are reported", j["shapes"]["queued_attachment"] == 1 and j["shapes"]["slack"] == 2)
# operator-prompts-misses-optimiser-terminal (20 Dec 2026): the operator also types into a session that runs in
# another repo (the build-train optimiser); its folder is read only when the instance names that repo.
check("with no other repo named, only this repo's folder is read", j["project_dirs"] == [str(P)])
BT = D / "projects" / "-fake-src-build-train"
BT.mkdir()
(BT / "o1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in [
    {"type": "user", "timestamp": N, "turnOrigin": "human", "message": {"role": "user", "content": "remove the hold immediately"}},
    {"type": "user", "timestamp": N, "turnOrigin": "scheduled", "message": {"role": "user", "content": "/train-scorecard"}},
    {"type": "user", "timestamp": N, "turnOrigin": "peer", "message": {"role": "user", "content": "XO -> optimiser: note"}}]))
jo = json.loads(subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True,
                               env=dict(env, NOSTROMO_OPERATOR_SESSION_REPOS="/fake/src/build-train")).stdout)
to = [m["text"] for m in jo["messages"]]
check("a human turn typed in a named other repo's session is kept, labelled with that repo",
      "[typed in build-train] remove the hold immediately" in to and len(jo["project_dirs"]) == 2)
check("... its scheduled and peer turns are still dropped, and this repo's messages keep no label",
      not any("train-scorecard" in t or "optimiser: note" in t for t in to) and "STOP DRIFTING and fix the deploy" in to)
(D / "rep" / "floor-config.json").write_text(json.dumps({"operator_session_repos": ["/fake/src/build-train/"]}))
jc = json.loads(subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True, env=env).stdout)
check("the instance's floor-config.json names the other repos when the env variable is unset",
      "[typed in build-train] remove the hold immediately" in [m["text"] for m in jc["messages"]])
jn = json.loads(subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True,
                               env=dict(env, NOSTROMO_OPERATOR_SESSION_REPOS="")).stdout)
check("an empty env variable overrides the config: the other folder is not read",
      not any("remove the hold" in m["text"] for m in jn["messages"]))
(D / "rep" / "floor-config.json").unlink()
env2 = dict(env, NOSTROMO_CLAUDE_PROJECTS=str(D / "none"), NOSTROMO_REPORTS_DIR=str(D / "none"))
r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, env=env2)
check("zero messages is VACUOUS and exits 2", r.returncode == 2 and "VACUOUS" in r.stdout)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: operator-prompt extraction over every record shape, with the non-vacuity guard")
