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
import hashlib
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURSOR = os.path.join(ROOT, "reports/orchestrator/lane-report-cursor.json")
ACK_DIR = os.path.join(ROOT, "reports/orchestrator/lane-reports")
MAX_CHARS = 6000
WINDOW_H = 6
# Remote hands (Documentation/harness/remote-hands.md): the lane's claude, and so its transcript, is on another
# machine. Its finished turns are read from the broker's copy of the lane's stream instead.
SEEN = os.path.join(ROOT, "reports/orchestrator/lane-report-remote-seen.json")   # {cwd: [ids already reported]}
REMOTE_FIRST_RUN = 3     # a remote lane read for the first time: only its newest 3 finished turns are reported
REMOTE_SEEN_KEEP = 500
BROKER = {}              # url, tok and ids ({cwd: pane_id} of the headless worker panes), filled by lanes()
MARKS = ("\u25b8 assistant: ", "[result] ", "  \u2699 ", "  \u21b3 tool_result", "[init] session=")


def lanes():
    tok_path = os.path.join(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.expanduser("~/.observer-term-review")), "token")
    broker = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910")
    tok = open(tok_path).read().strip()
    req = urllib.request.Request(broker + "/panes", headers={"Authorization": "Bearer " + tok})
    panes = json.load(urllib.request.urlopen(req, timeout=10))
    panes = panes if isinstance(panes, list) else panes.get("panes", [])
    BROKER.update(url=broker, tok=tok, ids={p["cwd"]: p.get("pane_id") for p in panes
                                            if p.get("headless") and p.get("cwd") and p.get("role") != "controller"})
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


def remote_prefixes():
    """The working folders whose claude runs on another machine: column one of the wrapper's remote-map.conf
    (tools/nostromo-remote/bin/claude reads the same file, with the same two overrides)."""
    home = os.environ.get("NOSTROMO_REMOTE_HOME") or os.path.expanduser("~/.local/nostromo-remote")
    out = []
    try:
        for line in open(os.environ.get("NOSTROMO_REMOTE_MAP") or os.path.join(home, "remote-map.conf")):
            f = line.split("#", 1)[0].split()
            if len(f) >= 2:
                out.append(f[0].rstrip("/") or "/")
    except OSError:
        pass
    return out


def is_remote(cwd, prefixes):
    return any(p == "/" or cwd == p or cwd.startswith(p + "/") for p in prefixes)


def parse_screen(text):
    """[(id, report)] for each FINISHED turn in a headless pane's rendered stream (nostromo-headless
    render_transcript), oldest first. The report is the last assistant text before the turn's `[result]` line; a
    turn that ended in ERROR with a message (a usage limit, say) is reported with that message. The id is the result
    line's running session cost plus a hash of the report: the stream carries no timestamps."""
    events, kind, buf = [], None, []
    for ln in text.split("\n") + [MARKS[4]]:
        m = next((k for k in MARKS if ln.startswith(k)), None)
        if m is None:
            if kind:
                buf.append(ln)
            continue
        if kind:
            events.append((kind, "\n".join(buf).strip()))
        kind, buf = (("assistant", [ln[len(m):]]) if m == MARKS[0] else ("result", [ln[len(m):]]) if m == MARKS[1]
                     else (None, []))
    out, last = [], None
    for kind, body in events:
        if kind == "assistant":
            last = body or last
            continue
        m = re.match(r"(ok|ERROR) \$([0-9.]+)(?: \u2014 )?(.*)", body, re.S)
        err, cost, tail = (m.group(1) == "ERROR", m.group(2), m.group(3).strip()) if m else (False, "?", "")
        rep = last
        if err and tail:
            rep = (last + "\n\n" if last else "") + "[this turn ended in ERROR] " + tail
        if rep:
            out.append((f"{cost}:{hashlib.sha1(rep.encode()).hexdigest()[:16]}", rep))
        last = None
    return out


def remote_reports(cwd):
    """parse_screen() of the broker's copy of a remote lane's stream (GET /panes/<id>/screen: the NDJSON ring the
    term ships, about the last 1 MB, wherever the lane's claude runs). Raises when it cannot be read."""
    pid = (BROKER.get("ids") or {}).get(cwd)
    if not pid:
        raise RuntimeError("no headless worker pane for this folder")
    req = urllib.request.Request(f"{BROKER['url']}/panes/{pid}/screen",
                                 headers={"Authorization": "Bearer " + BROKER["tok"]})
    return parse_screen(json.load(urllib.request.urlopen(req, timeout=20)).get("text") or "")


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
    try:
        seen = json.load(open(SEEN))
    except (OSError, ValueError):
        seen = {}
    prefixes = remote_prefixes()
    total = 0
    lines, index = [], []
    for label, cwd in ls:
        if is_remote(cwd, prefixes):
            try:
                rr = remote_reports(cwd)
            except Exception as e:  # noqa: BLE001
                total += 1   # counted, so the prelude never prints "none new" over a lane nobody read
                index.append((label, 1, len(lines) + 2))
                lines.append(f"\n===== {label} ({cwd}): 1 unread report(s) [remote hands]")
                lines.append(f"--- COULD-NOT-LOOK: this remote lane's reports were not read from the broker ({e}); "
                             "read_screen the pane this tick")
                continue
            had = set(seen.get(cwd) or [])
            new = [r for r in rr if every or r[0] not in had]
            skipped = 0
            if cwd not in seen and not every and len(new) > REMOTE_FIRST_RUN:
                skipped, new = len(new) - REMOTE_FIRST_RUN, new[-REMOTE_FIRST_RUN:]
            index.append((label, len(new), len(lines) + 2))
            lines.append(f"\n===== {label} ({cwd}): {len(new)} unread report(s) [remote hands: finished turns from the"
                         " broker's copy of the lane's stream, about the last 1 MB, no timestamps"
                         + (f"; first read, {skipped} older turn(s) not shown" if skipped else "") + "]")
            for rid, text in new:
                total += 1
                lines.append(f"--- remote turn, session cost ${rid.split(':')[0]}\n    [in reply to] (not in the stream)")
                lines.append(text[:MAX_CHARS] + ("\n    [... truncated]" if len(text) > MAX_CHARS else ""))
            if ack:
                seen[cwd] = (list(seen.get(cwd) or []) + [r[0] for r in rr if r[0] not in had])[-REMOTE_SEEN_KEEP:]
            continue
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
    for path, doc in ((CURSOR, cur), (SEEN, seen)):
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(doc, fh, indent=1)
        os.replace(tmp, path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
