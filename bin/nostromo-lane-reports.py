#!/usr/bin/env python3
"""Print each worker lane's end-of-turn reports that the XO has not yet read.

Why (adversary panel wf_867a5b27-365, critic K0, critical): list_panes carries state fields
only, never output text, so a lane's end-of-turn report ("PR #7987 merged as 200a2c610,
that's the SHA L2 needs", "these leaks are recorded for you to route", "which order do you
want?") reached the XO only if it happened to screen-read that pane at the right moment.
It usually didn't, and a merged step, a dropped PR, an unrouted leak list and an unrelayed
peer merge all followed from that one gap. This reads the reports from the lanes' own
transcripts, so every report reaches the XO once.

A turn starts at a user record that carries text (an injected instruction or a queued
prompt), not at a tool_result. The report of a turn is the LAST assistant text before the
next turn starts. The newest turn is printed too and marked "(latest; may still be
running)", so an idle lane's final report is never held back.

Usage:
  python3 bin/nostromo-lane-reports.py            # print unread reports, do not advance
  python3 bin/nostromo-lane-reports.py --ack      # write every unread report to a file, print only
                                                   # an index of it, and mark those reports as read
  python3 bin/nostromo-lane-reports.py --all      # ignore the cursor (re-read the last 6 h)

Lanes come from the broker's /panes (role != controller). The cursor is
reports/orchestrator/lane-report-cursor.json ({cwd: last_read_ts}). Exit 0 always, apart
from 2 when the broker cannot be read, which is COULD-NOT-LOOK, never "no reports".

Why --ack writes a file (escalation tick-1300:acked-unread-reports, 2026-09-24): the XO twice
advanced the cursor past reports it never saw, once by running the print and the --ack as two
calls (a report landing in between was acked unread) and once by piping the --ack run through
`head`, which cut off two lanes. With --ack, the reports that are marked read are exactly the ones
written to reports/orchestrator/lane-reports/<stamp>.txt, and stdout carries only a short index of
that file (per-lane counts and line numbers), so no pipe or tool-output limit can hide a report.
Read the file in full before acting on it.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import glob
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURSOR = os.path.join(ROOT, "reports/orchestrator/lane-report-cursor.json")
ACK_DIR = os.path.join(ROOT, "reports/orchestrator/lane-reports")
MAX_CHARS = 6000
WINDOW_H = 6


def lanes():
    tok_path = os.path.join(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.expanduser("~/.observer-term-review")), "token")
    broker = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910")
    tok = open(tok_path).read().strip()
    req = urllib.request.Request(broker + "/panes", headers={"Authorization": "Bearer " + tok})
    panes = json.load(urllib.request.urlopen(req, timeout=10))
    panes = panes if isinstance(panes, list) else panes.get("panes", [])
    return sorted({(p.get("label") or "", p["cwd"]) for p in panes
                   if p.get("role") != "controller" and p.get("cwd")})


def user_text(rec):
    if rec.get("type") == "queue-operation":
        return rec.get("content") if rec.get("operation") in ("enqueue", None) else None
    if rec.get("type") != "user":
        return None
    c = (rec.get("message") or {}).get("content")
    if isinstance(c, str):
        return c or None
    if isinstance(c, list):
        t = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        return t or None
    return None


def assistant_text(rec):
    if rec.get("type") != "assistant":
        return None
    c = (rec.get("message") or {}).get("content") or []
    t = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return t.strip() or None


def reports(cwd, since):
    d = os.path.expanduser("~/.nostromo-review-agent/projects/" + cwd.replace("/", "-"))
    files = sorted(glob.glob(d + "/*.jsonl"), key=os.path.getmtime)
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=WINDOW_H)).isoformat()
    out = []
    for f in files:
        if datetime.datetime.fromtimestamp(os.path.getmtime(f), datetime.timezone.utc).isoformat() < (since or cutoff):
            continue
        prompt, last, last_ts = None, None, None
        for line in open(f, errors="ignore"):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            ut = user_text(rec)
            if ut is not None:
                if last is not None:
                    out.append((last_ts, prompt, last, False))
                prompt, last, last_ts = ut, None, None
                continue
            at = assistant_text(rec)
            if at is not None:
                last, last_ts = at, rec.get("timestamp", "")
        if last is not None:
            out.append((last_ts, prompt, last, True))
    floor = since or cutoff
    return [r for r in out if (r[0] or "") > floor]


def main():
    ack = "--ack" in sys.argv
    every = "--all" in sys.argv
    try:
        ls = lanes()
    except Exception as e:  # noqa: BLE001
        print(f"lane-reports: COULD-NOT-LOOK: broker /panes unreadable ({e})")
        return 2
    try:
        cur = json.load(open(CURSOR))
    except (OSError, ValueError):
        cur = {}
    total = 0
    lines, index = [], []
    for label, cwd in ls:
        rs = reports(cwd, None if every else cur.get(cwd))
        index.append((label, len(rs), len(lines) + 2))
        lines.append(f"\n===== {label} ({cwd}): {len(rs)} unread report(s)")
        for ts, prompt, text, latest in rs:
            total += 1
            tag = " (latest; may still be running)" if latest else ""
            lines.append(f"--- {ts[:19]}Z{tag}\n    [in reply to] {(prompt or '')[:200]!r}")
            lines.append(text[:MAX_CHARS] + ("\n    [... truncated]" if len(text) > MAX_CHARS else ""))
        if ack and rs:
            cur[cwd] = max(r[0] for r in rs if r[0])
    body = "\n".join(lines)
    if not ack:
        print(body)
        print(f"\nlane-reports: {total} unread report(s) across {len(ls)} lane(s)"
              " — cursor NOT advanced (pass --ack once acted on)")
        return 0
    os.makedirs(ACK_DIR, exist_ok=True)
    out = os.path.join(ACK_DIR, datetime.datetime.now().strftime("lane-reports-%Y%m%d-%H%M%S.txt"))
    with open(out, "w") as fh:
        fh.write(body + "\n")
    # line numbers are 1-based positions of each lane header in the file
    starts, n = [], 1
    for chunk in lines:
        starts.append(n)
        n += chunk.count("\n") + 1
    hdr = [i for i, c in enumerate(lines) if c.startswith("\n===== ")]
    print(f"lane-reports: {total} report(s) across {len(ls)} lane(s) written to {out}")
    for (label, count, _), i in zip(index, hdr):
        print(f"  {label}: {count} report(s), from line {starts[i] + 1}")
    print("cursor advanced for exactly these reports. Read the whole file before acting on them.")
    tmp = CURSOR + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(cur, fh, indent=1)
    os.replace(tmp, CURSOR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
