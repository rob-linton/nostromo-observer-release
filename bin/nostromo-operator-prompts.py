#!/usr/bin/env python3
"""nostromo-operator-prompts.py — the operator's own words over a window, from every surface they use.

Moved out of /super-tick Step 1b.1 (harness v3) so the extractor is a tested script instead of ~90
lines of Python the loop re-reads every hour, and so its project dir comes from THIS repo's path
instead of a hardcoded ~/src/nostromo-observer.

The operator types into the CONTROLLER session, into other sessions in this repo's folder (the observer), into
sessions in the repos floor-config.json `operator_session_repos` names (the build-train optimiser: those
messages are prefixed "[typed in <repo>]"), and into Slack. A prompt typed while the
controller is mid-turn is QUEUED and written as three records (a `queue-operation` enqueue with
`content`, an `attachment` whose origin.kind=="human" carries `prompt`, and a user record whose text
is EMPTY), so reading `type=="user"` alone misses exactly the corrective messages typed over a busy
controller (2026-08-02: 42 of 44 queued prompts were invisible). Read all three shapes plus the Slack
corpus. Turns Claude Code stamps with a non-human turnOrigin ('scheduled' /loop and CronCreate fires,
'peer', 'task_notification', 'auto_continuation') are NOT the operator, and a queue enqueue whose text
matches one of those is dropped too (panelee88:K0); an explicit turnOrigin=="human" turn always counts.
An AskUserQuestion answer (a tool_result whose toolUseResult carries `answers`) is how the operator rules in
/blockers, so each answer counts as an operator message; isMeta companion rows (a Read image's caption, a skill
body) never do, and a one-character Slack answer ('1') does. Records of one text fold together only when they
land within FOLD_S seconds of each other (a queued prompt's three records); the same text typed again later
is a separate act and keeps its own timestamp (panelwf964117:M8, panelwfc2370a:M1).

Usage:  nostromo-operator-prompts.py [--hours 72] [--json]
Output: OPERATOR_MSGS=<n>  (and per-shape counts), then one "[ts] text" block per message.
NON-VACUITY: 0 messages is reported as VACUOUS, never as "no drift", and exits 2.
Env:    NOSTROMO_CLAUDE_PROJECTS (default ~/.nostromo-review-agent/projects), NOSTROMO_OBSERVER_REPO (default this repo),
        NOSTROMO_REPORTS_DIR (for slack-ask-corpus.jsonl and floor-config.json),
        NOSTROMO_OPERATOR_SESSION_REPOS (other repos whose sessions the operator types into; overrides the config).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import datetime
import glob
import json
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
FOLD_S = 120


def _when(ts):
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _fold(stamps):
    """One timestamp per burst: records of one text within FOLD_S of the previous record are one act."""
    out, last = [], None
    for ts in sorted(set(stamps)):
        w = _when(ts)
        if last is None or w is None or (w - last).total_seconds() > FOLD_S:
            out.append(ts)
        last = w
    return out


def _slash(t):
    # A typed slash command is recorded as '<command-message>…</command-message><command-name>/x</command-name>…';
    # render it as '[slash] /x <args>'. Only a record that STARTS with the markup is a slash command: a skill
    # body quoting this markup must not become one (st-20260926-2025:intent-extractor-body-as-slash).
    if not (t or "").lstrip().startswith(("<command-message>", "<command-name>")):
        return t
    m = re.search(r"<command-name>\s*(/?[^<\s]+)\s*</command-name>", t or "")
    if not m:
        return t
    a = re.search(r"<command-args>(.*?)</command-args>", t, re.S)
    return ("[slash] " + m.group(1) + (" " + a.group(1).strip() if a and a.group(1).strip() else "")).strip()


def extract(hours: float = 72.0) -> dict:
    repo = os.environ.get("NOSTROMO_OBSERVER_REPO") or str(REPO)
    projects = os.environ.get("NOSTROMO_CLAUDE_PROJECTS") or os.path.join(os.path.expanduser("~"), ".nostromo-review-agent", "projects")
    pdir = os.path.join(projects, repo.replace("/", "-"))
    reports = os.environ.get("NOSTROMO_REPORTS_DIR") or os.path.join(repo, "reports", "orchestrator")
    cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).isoformat()
    # operator-prompts-misses-optimiser-terminal (20 Dec 2026: an order typed at the build-train optimiser reached
    # the XO only second-hand): the operator also types into sessions that run in other repos, kept in another
    # project folder. The instance names those repos in floor-config.json `operator_session_repos` (the env
    # variable wins, os.pathsep-separated); their messages carry the repo's name. Never every folder: a crew
    # folder holds the XO's own injections, which carry no turnOrigin and would count as the operator's words.
    extra = os.environ.get("NOSTROMO_OPERATOR_SESSION_REPOS")
    if extra is None:
        try:
            with open(os.path.join(reports, "floor-config.json")) as fh:
                extra = json.load(fh).get("operator_session_repos") or []
        except Exception:  # noqa: BLE001
            extra = []
    else:
        extra = extra.split(os.pathsep)
    label = {pdir: ""}
    for x in extra if isinstance(extra, list) else []:
        x = str(x).strip().rstrip("/")
        if x:
            label.setdefault(os.path.join(projects, x.replace("/", "-")), f"[typed in {os.path.basename(x)}] ")
    seen, nonhuman, certain, src = {}, set(), {}, {}
    shapes = {"user": 0, "queued_attachment": 0, "queue_operation": 0, "slack": 0, "slash": 0, "answer": 0}
    errors = []
    files = [f for d in label for f in glob.glob(os.path.join(d, "*.jsonl"))]
    for f in files:                      # ALL files: a queued prompt may live in an older session
        try:
            fh = open(f, errors="ignore")
        except OSError as exc:
            errors.append(f"{f}: {exc}")
            continue
        with fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                ts = r.get("timestamp", "")
                if ts < cut:
                    continue            # filter by RECORD time, not file mtime
                typ, t, shape = r.get("type"), None, None
                tur = r.get("toolUseResult")
                if typ == "user" and isinstance(tur, dict) and isinstance(tur.get("answers"), dict):
                    notes = tur.get("annotations") if isinstance(tur.get("annotations"), dict) else {}
                    for q, ans in tur["answers"].items():
                        n = notes.get(q)
                        n = (n.get("notes") or "").strip() if isinstance(n, dict) else ""
                        t = f"[answer] {str(q).strip()[:300]} -> {ans}" + (f" (notes: {n})" if n else "")
                        shapes["answer"] += 1
                        certain.setdefault(t, []).append(ts)
                        src.setdefault(t, label[os.path.dirname(f)])
                    continue
                if typ == "attachment":
                    a = r.get("attachment") or {}
                    if (a.get("origin") or {}).get("kind") == "human":
                        t, shape = a.get("prompt") or a.get("text"), "queued_attachment"
                elif typ == "queue-operation":
                    t, shape = r.get("content") or r.get("prompt"), "queue_operation"
                elif typ == "user":
                    m = r.get("message") or {}
                    if m.get("role") == "user":
                        c = m.get("content")
                        t = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text") \
                            if isinstance(c, list) else str(c or "")
                        shape = "user"
                        if r.get("turnOrigin") not in (None, "human"):
                            if t and t.strip():
                                n = _slash(t.strip())
                                nonhuman.add(n)
                                if n.startswith("[slash] "):
                                    nonhuman.add(n[len("[slash] "):])  # its enqueue holds the bare command
                            continue
                        # isMeta rows are Claude Code's own companions (a Read image's '[Image: …]' caption, a skill
                        # body, a Skill-tool invocation), never typed by the operator (operator-prompts-counts-meta-images).
                        if r.get("isMeta") and r.get("turnOrigin") != "human":
                            continue
                if not t or not isinstance(t, str):
                    continue
                t = _slash(t.strip())
                if not t or t[0] in "<#":
                    continue
                if "system-reminder" in t[:300]:
                    continue
                if t.startswith(("**Cadence", "You are the", "This is an alias", "[Request")):
                    continue
                # The term's own [recovery] kickstarter and a compaction summary are recorded as human
                # turns; neither is the operator (escalation panelfbc0:K1).
                if t.startswith(("[recovery]", "This session is being continued from a previous conversation")):
                    continue
                if t.startswith("[slash]"):
                    shapes["slash"] += 1
                if shape:
                    shapes[shape] += 1
                if typ == "user" and r.get("turnOrigin") == "human":
                    certain.setdefault(t, []).append(ts)
                seen.setdefault(t, []).append(ts)
                src.setdefault(t, label[os.path.dirname(f)])
    corpus = os.path.join(reports, "slack-ask-corpus.jsonl")
    try:
        if os.path.exists(corpus):
            for line in open(corpus, errors="ignore"):
                try:
                    r = json.loads(line)
                    iso = datetime.datetime.fromtimestamp(float(r["ts"]), datetime.timezone.utc).isoformat()
                except Exception:  # noqa: BLE001
                    continue
                if iso < cut:
                    continue
                t = (r.get("text") or "").strip()
                if not t:               # a bare '1' is a multiple-choice ruling (panelwf2d3909:C4)
                    continue
                t = "[slack] " + t
                shapes["slack"] += 1
                seen.setdefault(t, []).append(iso)
    except Exception as exc:  # noqa: BLE001 — never silently swallow: a blind extractor is the defect
        errors.append(f"SLACK_CORPUS_READ_ERROR={exc}")
    msgs = []
    for t in set(seen) | set(certain):
        # an enqueue of the XO's own scheduled prompt is not the operator; an explicit human turn always is
        stamps = ([] if t in nonhuman else seen.get(t, [])) + certain.get(t, [])
        msgs += [(ts, src.get(t, "") + t) for ts in _fold(stamps)]
    msgs.sort()
    return {"count": len(msgs), "hours": hours, "project_dir": pdir, "project_dirs": list(label), "files": len(files),
            "shapes": shapes,
            "errors": errors, "messages": [{"ts": ts, "text": t} for ts, t in msgs]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=72.0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    d = extract(a.hours)
    if a.json:
        print(json.dumps(d, ensure_ascii=False))
    else:
        s = d["shapes"]
        print(f"OPERATOR_MSGS={d['count']} (window {a.hours:g} h; {d['files']} session file(s) in {d['project_dir']}; "
              f"user {s['user']} · queued {s['queued_attachment']} · enqueue {s['queue_operation']} · "
              f"slack {s['slack']} · slash {s['slash']} · answer {s['answer']})")
        for e in d["errors"]:
            print(f"WARN {e}")
        if d["count"] == 0:
            print("VACUOUS — extraction returned zero messages: this tells you nothing, never record it as 'no drift'.")
        for m in d["messages"]:
            print(f"\n[{m['ts'][:19]}] {m['text'][:2500]}")
    return 2 if d["count"] == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
