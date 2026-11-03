#!/usr/bin/env python3
"""nostromo-loop-stats.py — how the /tick loop is performing, and where the effort is going.

Harness v3. /super-tick Step 1d.2 used to ask the model to read ~24 h of decision log and
"adversarially critique the loop" by hand, and nothing measured the one ratio that mattered most:
how much of the fleet's output was harness work rather than product work. This measures it.

It reports, over a window (default 24 h):
  cadence      ticks (decision rows grouped by gaps > 5 min), rows per tick, dead windows > 45 min; a window
               the operator stood the loops down for (loop-events.jsonl) is reported as stood_down instead, and
               time the plan was not IN_FLIGHT (harness-freeze.jsonl plan_state_change rows) as at_rest. Each
               dead window names its loop-outage escalation row, or says it has none; a gap of 25-45 min
               between ticks is a missed tick
  categories   the category mix and the no-op share (action `none`)
  nudges       the same payload sent to the same pane >= 3 times (an ineffective nudge)
  missed hangs a pane whose screen_hash stayed identical for >= 4 ticks with no action and a
               category other than busy_stuck / drifting / queued_on_lock / done
  escalations  filed and closed, by class (delivery | harness | unclassed) and severity
  backlog      harness-backlog items opened, closed, and open now
  panel        adversary-panel fires and tokens (adversarial-cost.jsonl)
  floor        floor runs, median and p90 seconds, ATTENTION/BLOCKED share
  narrow       /tick's narrow self-check: rows against ticks, claims that did not hold, claims unverified
  progress     MASTER_PLAN's ticked [x] step rows over the steps in scope (a RETIRED or NOT_SELECTED row is
               out of scope), and the steps delivered since the window start, apart from any recount
  effort       commits to the observer (harness) repo, split panel-driven / promotion / other,
               against commits to the execution repo(s); harness_share = harness / (harness + product)

The model still writes the verdict; these are the facts it reasons from. Nothing here is a gate.

Usage: nostromo-loop-stats.py [--hours 24] [--json] [--exec-clone PATH ...] [--no-git]
Env:   NOSTROMO_REPORTS_DIR, NOSTROMO_INSTRUMENTS_DIR, NOSTROMO_OBSERVER_REPO (the harness repo; default
       this clone), OBSERVER_TERM_BROKER_URL, NOSTROMO_REVIEW_OBSERVER_TERM_DIR
Exit:  0 measured · 2 VACUOUS with the plan IN_FLIGHT (the loop was not running: an outage) ·
       3 VACUOUS at rest (no plan, or the plan COMPLETE: an empty log is expected)
Writes reports/orchestrator/loop-stats.json.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import collections
import datetime
import glob
import importlib.util
import json
import os
import pathlib
import re
import statistics
import subprocess
import sys
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
HARNESS_REPO = pathlib.Path(os.environ.get("NOSTROMO_OBSERVER_REPO") or REPO)   # the selftest points it at a fixture
# The instruments' shared lib, for the one plan-membership test of a PR (lib.plan_owns_pr).
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib",
                                            pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py"))
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)
TICK_GAP_MIN = 5
DEAD_WINDOW_MIN = 45
TICK_CADENCE_MIN = 15
MISSED_TICK_MIN = 25          # more than one cadence plus a tick's own run time: at least one fire missed
OUTAGE_FILE_SLACK_MIN = 120   # an outage row filed this long after a dead window ends still records it
NUDGE_REPEAT = 3
HANG_TICKS = 4
HANG_OK = {"busy_stuck", "drifting", "queued_on_lock", "done"}
CLOSE_STATES = {"resolved", "stood_down", "stood-down", "superseded", "closed", "done", "dropped"}
PANEL_RX = re.compile(r"\bpanel[0-9a-f]{4,}\b|\bwf_[0-9a-f]{6,}|\bwf[a-z0-9]{7,}\b|\bescalation\b|\btick-\d{3,4}:",
                      re.I)
PROMO_RX = re.compile(r"\bpromot|\bdoctrine\b|\bCLAUDE\.md\b", re.I)


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def instruments_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_INSTRUMENTS_DIR") or (reports_dir() / "instruments"))


def parse_ts(v):
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip().replace("Z", "+00:00")
    for cut in (None, 19):
        try:
            t = datetime.datetime.fromisoformat(s if cut is None else s[:cut])
            return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def jsonl(path):
    rows = []
    try:
        for line in pathlib.Path(path).read_text(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                rows.append(r)
    except OSError:
        pass
    return rows


def in_window(rows, since):
    out = []
    for r in rows:
        t = parse_ts(r.get("ts"))
        if t and t >= since:
            out.append((t, r))
    return sorted(out, key=lambda x: x[0])


def decision_rows(since):
    rows = []
    for f in sorted(glob.glob(str(reports_dir() / "orchestrator-*.jsonl"))):
        rows += jsonl(f)
    return in_window(rows, since)


def group_ticks(rows):
    ticks, cur, last = [], [], None
    for t, r in rows:
        if last is not None and (t - last).total_seconds() > TICK_GAP_MIN * 60:
            ticks.append(cur)
            cur = []
        cur.append((t, r))
        last = t
    if cur:
        ticks.append(cur)
    return ticks


def stood_down_spans(now):
    """[(from, to)]: each span the loops were stood down, /nostromo-standdown to the next /nostromo-standup (or
    now, while still down), from loop-events.jsonl, which those two commands append to. Read whole, not
    windowed: a stand-down that began before the window still covers it."""
    events = [(parse_ts(r.get("ts")), str(r.get("action") or "")) for r in jsonl(reports_dir() / "loop-events.jsonl")]
    spans, start = [], None
    for t, act in sorted((e for e in events if e[0]), key=lambda e: e[0]):
        if act == "standdown" and start is None:
            start = t
        elif act == "standup" and start is not None:
            spans.append((start, t))
            start = None
    if start is not None:
        spans.append((start, now))
    return spans


def at_rest_spans(now):
    """[(from, to)]: each span PLAN_STATE was not IN_FLIGHT, from the plan_state_change rows bin/nostromo-plan-state.py
    appends to harness-freeze.jsonl (read whole). Before the first change the state is that row's `from`; with no
    change on record the current state holds throughout. Time before the plan went IN_FLIGHT is rest, not an
    unsupervised in-flight window (panelwfc02e74:M1, panelwf8fa802:M7: 753 min of a NONE plan read as dead)."""
    rows = sorted(((parse_ts(r.get("ts")), r) for r in jsonl(reports_dir() / "harness-freeze.jsonl")
                   if r.get("action") == "plan_state_change"), key=lambda x: x[0] or now)
    rows = [(t, r) for t, r in rows if t]
    state = str(rows[0][1].get("from") or "NONE").upper() if rows else (plan_state() or "NONE")
    spans, start = [], None
    if state != "IN_FLIGHT":
        start = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    for t, r in rows:
        if str(r.get("to") or "NONE").upper() != "IN_FLIGHT":
            start = t if start is None else start
        elif start is not None:
            spans.append((start, t))
            start = None
    if start is not None:
        spans.append((start, now))
    return spans


def loop_outages():
    """[(id, [times])]: escalation rows that record a LOOP outage, filed rows first, each with the time it can be
    matched on. That is the outside guard's xo-silent rows and their closes, and a row the XO
    filed for a dead window (reason `outage` on the XO's own label). A lane's `outage` (a red build train on a crew
    label) is not a loop outage."""
    out = []
    for r in jsonl(reports_dir() / "escalations.jsonl"):
        rid = str(r.get("id") or r.get("closes") or "")
        label = str(r.get("label") or "").lower()
        if not ("xo-silent" in rid or "dead-window" in rid
                or (str(r.get("reason") or "").lower().startswith("outage") and label in ("xo", "ctrl", "controller"))):
            continue
        # A filed row matches on when it was filed; a close only on the gap it records (gap_from), never on when it
        # was written: a decision close of the 15 Oct outage was written inside the 31 Oct window.
        t = parse_ts(r.get("ts") if r.get("id") else r.get("gap_from"))
        if t:
            out.append((not r.get("id"), rid or "?", [t]))
    return [(rid, ts) for _, rid, ts in sorted(out, key=lambda o: o[0])]


def _outside(a, b, spans):
    """The parts of [a, b] that no span covers."""
    segs = [(a, b)]
    for s, e in spans:
        nxt = []
        for x, y in segs:
            if e <= x or s >= y:
                nxt.append((x, y))
                continue
            if s > x:
                nxt.append((x, s))
            if e < y:
                nxt.append((e, y))
        segs = nxt
    return segs


def _mins(segs):
    return sum((y - x).total_seconds() / 60 for x, y in segs)


def cadence(ticks, since, now, spans=(), rest=(), outages=()):
    starts = [tk[0][0] for tk in ticks]
    dead, stood, resting, missed = [], [], [], []
    edges = [since] + starts + [now]
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        gap = (b - a).total_seconds() / 60
        if gap <= MISSED_TICK_MIN:
            continue
        live = _outside(a, b, spans)
        segs = [s for x, y in live for s in _outside(x, y, rest)]
        if gap > DEAD_WINDOW_MIN and live != [(a, b)]:
            # An operator stand-down is not an outage (panelwf4abd4d:M3, panelwfdb891c:M6, panelwf9e4967:M6): the
            # window is reported as stood_down. A part outside every stand-down that is itself over the threshold
            # stays dead, so loops that never came back after /nostromo-standup still read as an outage.
            stood.append({"from": a.isoformat(timespec="minutes"), "to": b.isoformat(timespec="minutes"),
                          "minutes": round(gap), "stood_down_minutes": round(gap - _mins(live))})
        if gap > DEAD_WINDOW_MIN and segs != live:
            # Nor is time the plan was not IN_FLIGHT (no plan yet, or COMPLETE): reported as at_rest.
            resting.append({"from": a.isoformat(timespec="minutes"), "to": b.isoformat(timespec="minutes"),
                            "minutes": round(gap), "at_rest_minutes": round(_mins(live) - _mins(segs))})
        for x, y in segs:
            m = (y - x).total_seconds() / 60
            if m > DEAD_WINDOW_MIN:
                # loop-dead-window-no-outage-row-1013: a dead window says which loop-outage row records it, so one
                # with none is visible the same hour, not a day later.
                hit = next((rid for rid, ts in outages
                            if any(x <= t <= y + datetime.timedelta(minutes=OUTAGE_FILE_SLACK_MIN) for t in ts)), None)
                dead.append({"from": x.isoformat(timespec="minutes"), "to": y.isoformat(timespec="minutes"),
                             "minutes": round(m), "outage": hit})
            elif m > MISSED_TICK_MIN and i > 0:
                # tick-missed-0512: one missed fire (04:57 -> 05:27, 30 min) is under the dead threshold, so it
                # was invisible. The leading edge is skipped: it starts at the window, not at a tick.
                missed.append({"from": x.isoformat(timespec="minutes"), "to": y.isoformat(timespec="minutes"),
                               "minutes": round(m), "missed": max(1, round(m / TICK_CADENCE_MIN) - 1)})
    sizes = [len(tk) for tk in ticks]
    return {"ticks": len(ticks), "rows": sum(sizes),
            "rows_per_tick": round(sum(sizes) / len(sizes), 1) if sizes else 0,
            "dead_windows": sorted(dead, key=lambda d: -d["minutes"])[:8],
            "dead_minutes": sum(d["minutes"] for d in dead),
            "dead_without_outage_row": sum(1 for d in dead if not d["outage"]),
            "missed_ticks": sum(d["missed"] for d in missed),
            "missed_tick_gaps": sorted(missed, key=lambda d: -d["minutes"])[:8],
            "stood_down_windows": sorted(stood, key=lambda d: -d["minutes"])[:8],
            "stood_down_minutes": sum(d["stood_down_minutes"] for d in stood),
            "at_rest_windows": sorted(resting, key=lambda d: -d["minutes"])[:8],
            "at_rest_minutes": sum(d["at_rest_minutes"] for d in resting)}


def pane_name(r):
    return r.get("label") or r.get("pane_id") or "?"


def categories(rows):
    cats = collections.Counter(r.get("category") or "?" for _, r in rows)
    noop = sum(1 for _, r in rows if (r.get("action") or "none") == "none")
    return {"mix": dict(cats.most_common()), "noop_share": round(noop / len(rows), 2) if rows else None}


def repeated_nudges(rows):
    seen = collections.defaultdict(list)
    for t, r in rows:
        if r.get("action") != "send_input":
            continue
        payload = re.sub(r"\s+", " ", str(r.get("payload") or "")).strip()[:160]
        if payload:
            seen[(pane_name(r), payload)].append(t)
    out = [{"pane": p, "count": len(ts), "payload": pl[:120],
            "first": ts[0].isoformat(timespec="minutes"), "last": ts[-1].isoformat(timespec="minutes")}
           for (p, pl), ts in seen.items() if len(ts) >= NUDGE_REPEAT]
    return sorted(out, key=lambda x: -x["count"])


def missed_hangs(ticks):
    per = collections.defaultdict(list)       # pane -> [(tick_index, row)]
    for i, tk in enumerate(ticks):
        for _, r in tk:
            per[pane_name(r)].append((i, r))
    found = []
    for pane, seq in per.items():
        run, prev_hash = [], None
        for i, r in seq + [(None, {})]:
            h = r.get("screen_hash")
            quiet = (h and h == prev_hash and (r.get("action") or "none") == "none"
                     and (r.get("category") or "") not in HANG_OK)
            if quiet:
                run.append((i, r))
            else:
                if len(run) + 1 >= HANG_TICKS:
                    found.append({"pane": pane, "ticks": len(run) + 1,
                                  "categories": sorted({x.get("category") or "?" for _, x in run}),
                                  "until": str(run[-1][1].get("ts"))[:16]})
                run = []
            prev_hash = h
    return sorted(found, key=lambda x: -x["ticks"])


def _closes(r):
    if any(r.get(k) for k in ("resolution", "resolved", "resolved_at")):
        return True
    for k in ("state", "disposition"):
        if str(r.get(k) or "").lower() in CLOSE_STATES:
            return True
    return False


def escalations(since):
    rows = in_window(jsonl(reports_dir() / "escalations.jsonl"), since)
    filed = collections.Counter()
    closed = collections.Counter()
    sev = collections.Counter()
    for _, r in rows:
        cls = str(r.get("class") or "unclassed")
        if _closes(r):
            closed[cls] += 1
        else:
            filed[cls] += 1
            sev[str(r.get("severity") or "?").lower()] += 1
    return {"filed": dict(filed), "closed": dict(closed), "filed_by_severity": dict(sev),
            "filed_total": sum(filed.values()), "closed_total": sum(closed.values())}


def backlog(since):
    rows = jsonl(reports_dir() / "harness-backlog.jsonl")
    state = {}
    opened = closed = 0
    for r in rows:
        i, typ, t = r.get("id"), r.get("row_type") or r.get("type"), parse_ts(r.get("ts"))
        if not i:
            continue
        if typ == "item":
            state[i] = "open"
            opened += 1 if (t and t >= since) else 0
        elif typ == "close":
            state[i] = "closed"
            closed += 1 if (t and t >= since) else 0
        elif typ == "seen" and state.get(i) == "closed":
            state[i] = "open"
    return {"opened": opened, "closed": closed, "open_now": sum(1 for v in state.values() if v == "open"),
            "present": (reports_dir() / "harness-backlog.jsonl").is_file()}


def panel(since):
    rows = in_window(jsonl(reports_dir() / "adversarial-cost.jsonl"), since)
    by = collections.Counter(str(r.get("phase") or "?") for _, r in rows)
    toks = sum(int(r.get("tokens") or 0) for _, r in rows if str(r.get("tokens") or "0").isdigit())
    return {"fires": len(rows), "by_phase": dict(by), "tokens": toks}


def narrow(since, ticks):
    """Coverage of /tick's narrow self-check: how many ticks left a row, and how many claims failed."""
    rows = in_window(jsonl(reports_dir() / "adversarial-narrow.jsonl"), since)
    # Older rows hold claims as plain strings (no verdict); only dict claims carry `held` (st0231).
    claims = [c for _, r in rows for c in (r.get("claims_checked") or []) if isinstance(c, dict)]
    held_false = sum(1 for c in claims if c.get("held") is False)
    unverified = sum(1 for c in claims if c.get("held") == "unverified")
    return {"rows": len(rows), "ticks": len(ticks), "held_false": held_false, "unverified": unverified}


def plan_state():
    plan = pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md"))
    try:
        m = re.search(r"(?m)^`?PLAN_STATE:\s*`?([A-Za-z_]+)", plan.read_text(errors="replace"))
        return m.group(1).upper() if m else None
    except OSError:
        return None


STEP_RX = re.compile(r"^\s*- \[([ xX])\] \[(S\d+(?:\.\d+)*)\]\s*(.*)$", re.M)
OUT_OF_SCOPE_RX = re.compile(r"^\*\*[^*]+\*\*\s+(RETIRED|NOT_SELECTED)\b")
PROGRESS_HISTORY = 50


def progress(since, now, prev):
    """MASTER_PLAN's ledger delivery. A step row whose bold title is followed by RETIRED or NOT_SELECTED is out of
    scope on BOTH sides of the ratio (panelwfdc88d0:M1: the retired WP-D3-31, ticked, moved 1/128 to 2/129, a
    0.8-point delta for no new work). delta_ticked counts only steps in scope both now and at the baseline that
    became ticked, less any un-ticked; a step that entered or left scope is a recount, reported apart and never
    counted as delivery. The baseline is the newest snapshot at or before the window start, from the change-only
    history this carries forward in loop-stats.json (`prev`), so a run between super-ticks moves no baseline."""
    path = pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md"))
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    steps = {m.group(2): (m.group(1) != " ", OUT_OF_SCOPE_RX.match(m.group(3))) for m in STEP_RX.finditer(text)}
    if not steps:
        return None
    scope = sorted(k for k, (_, oos) in steps.items() if not oos)
    ticked = sorted(k for k in scope if steps[k][0])
    oos = collections.Counter(o.group(1) for _, o in steps.values() if o)
    hist = [h for h in ((prev or {}).get("progress") or {}).get("history") or []
            if isinstance(h, dict) and parse_ts(h.get("ts"))]
    if not hist or hist[-1].get("ticked") != ticked or hist[-1].get("scope") != scope:
        hist = (hist + [{"ts": now.isoformat(timespec="seconds"), "ticked": ticked, "scope": scope}])[-PROGRESS_HISTORY:]
    base = next((h for h in reversed(hist) if parse_ts(h["ts"]) <= since), hist[0])
    both = set(scope) & set(base.get("scope") or [])
    was = set(base.get("ticked") or []) & both
    now_t = set(ticked) & both
    return {"steps": len(steps), "scope": len(scope), "ticked": len(ticked),
            "pct": round(100 * len(ticked) / len(scope), 1) if scope else None,
            "out_of_scope": dict(oos), "baseline_ts": base["ts"],
            "delta_ticked": len(now_t - was) - len(was - now_t),
            "newly_ticked": sorted(now_t - was), "unticked": sorted(was - now_t),
            "recount": {"entered_scope": sorted(set(scope) - set(base.get("scope") or [])),
                        "left_scope": sorted(set(base.get("scope") or []) - set(scope))},
            "history": hist}


def floor(since):
    rows = in_window(jsonl(instruments_dir() / "floor-history.jsonl"), since)
    durs = sorted(float(r["duration_s"]) for _, r in rows if isinstance(r.get("duration_s"), (int, float)))
    flag = sum(1 for _, r in rows if r.get("close_or_block") in ("ATTENTION", "BLOCKED"))
    return {"runs": len(rows),
            "median_s": round(statistics.median(durs), 1) if durs else None,
            "p90_s": round(durs[min(len(durs) - 1, int(0.9 * len(durs)))], 1) if durs else None,
            "flagged_share": round(flag / len(rows), 2) if rows else None,
            "fast_runs": sum(1 for _, r in rows if r.get("run") == "fast")}


def git_log(cwd, since, ref):
    """First-parent commits on `ref` since `since`: [{sha, subject, body, files}].
    Each record STARTS with \x1e so its --name-only file list stays inside its own record."""
    p = subprocess.run(["git", "-C", str(cwd), "log", ref, "--first-parent", f"--since={since.isoformat()}",
                        "--format=%x1e%H%x1f%s%x1f%b%x1f", "--name-only"],
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "").strip()[:160] or f"git log rc={p.returncode}")
    commits = []
    for rec in p.stdout.split("\x1e")[1:]:
        parts = rec.split("\x1f")
        if len(parts) < 4:
            continue
        commits.append({"sha": parts[0].strip()[:9], "subject": parts[1], "body": parts[2],
                        "files": [ln.strip() for ln in parts[3].splitlines() if ln.strip()]})
    return commits


def plan_branch_prefix():
    """The plan's branch prefix (`PR/acp1-`): NOSTROMO_PLAN_BRANCH_PREFIX, else the commonest `PR/<tag>-` in MASTER_PLAN."""
    if os.environ.get("NOSTROMO_PLAN_BRANCH_PREFIX"):
        return os.environ["NOSTROMO_PLAN_BRANCH_PREFIX"]
    plan = pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md"))
    try:
        found = collections.Counter(re.findall(r"\bPR/[A-Za-z0-9]+-", plan.read_text(errors="replace")))
    except OSError:
        return None
    return found.most_common(1)[0][0] if found else None


def pr_heads(cwd, since):
    """{PR number: head branch} for PRs merged into main since `since` (NOSTROMO_PR_HEADS: a JSON fixture file)."""
    if os.environ.get("NOSTROMO_PR_HEADS"):
        return {int(k): v for k, v in json.loads(pathlib.Path(os.environ["NOSTROMO_PR_HEADS"]).read_text()).items()}
    day = since.astimezone(datetime.timezone.utc).date().isoformat()
    p = subprocess.run(["gh", "pr", "list", "--state", "merged", "--base", "main", "--search", f"merged:>={day}",
                        "--json", "number,headRefName", "--limit", "1000"],
                       cwd=str(cwd), capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "").strip()[:160] or f"gh pr list rc={p.returncode}")
    return {int(d["number"]): d["headRefName"] for d in json.loads(p.stdout)}


def head_of(c, heads):
    """A first-parent commit's PR head branch: from a merge commit's subject, else its squash suffix `(#N)`."""
    m = re.match(r"Merge pull request #(\d+) from [^/\s]+/(\S+)", c["subject"])
    if m:
        return m.group(2)
    m = re.search(r"\(#(\d+)\)\s*$", c["subject"])
    return heads.get(int(m.group(1))) if m else None


def pr_number(c):
    """A first-parent commit's PR number: a merge commit's `#N`, else its squash suffix `(#N)`."""
    m = re.match(r"Merge pull request #(\d+) ", c["subject"]) or re.search(r"\(#(\d+)\)\s*$", c["subject"])
    return int(m.group(1)) if m else None


def execution_slug():
    """floor-config's `execution_repo` (lowercased), the repo a bare `#N` plan cite names, or ''."""
    try:
        cfg = json.loads((reports_dir() / "floor-config.json").read_text())
    except (OSError, ValueError):
        return ""
    return str(cfg.get("execution_repo") or "").lower() if isinstance(cfg, dict) else ""


def ref_for(cwd):
    p = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--verify", "-q", "origin/main"],
                       capture_output=True, text=True, timeout=20)
    return "origin/main" if p.returncode == 0 else "HEAD"


def classify(c):
    text = c["subject"] + "\n" + c["body"]
    if PANEL_RX.search(text):
        return "panel_driven"
    if (c["files"] and all(pathlib.PurePath(f).name == "CLAUDE.md" for f in c["files"])) or PROMO_RX.search(c["subject"]):
        return "promotion"
    return "other"


def slot_clones():
    url = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910").rstrip("/")
    tok = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.expanduser("~/.observer-term-review"))) / "token"
    req = urllib.request.Request(url + "/slots", headers={"Authorization": f"Bearer {tok.read_text().strip()}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.load(r)
    slots = d.get("slots", d) if isinstance(d, dict) else d
    return [s["cwd"] for s in slots or [] if isinstance(s, dict) and s.get("cwd")]


def effort(since, exec_clones, audit=None):
    out = {"harness": None, "product": None, "harness_share": None, "notes": []}
    try:
        hc = git_log(HARNESS_REPO, since, ref_for(HARNESS_REPO))
        split = collections.Counter(classify(c) for c in hc)
        out["harness"] = {"commits": len(hc), **{k: split.get(k, 0) for k in ("panel_driven", "promotion", "other")}}
        if audit:
            out["harness"]["audit_fires"], out["harness"]["audit_tokens"] = audit["fires"], audit["tokens"]
    except Exception as exc:  # noqa: BLE001
        out["notes"].append(f"observer repo UNREAD: {exc}")
    if not exec_clones:
        try:
            exec_clones = slot_clones()
        except Exception as exc:  # noqa: BLE001
            out["notes"].append(f"execution clones UNREAD (broker /slots: {type(exc).__name__})")
            exec_clones = []
    by_remote = {}
    for c in exec_clones:
        p = subprocess.run(["git", "-C", c, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10)
        if p.returncode == 0 and p.stdout.strip():
            by_remote.setdefault(p.stdout.strip(), c)
    obs = subprocess.run(["git", "-C", str(HARNESS_REPO), "remote", "get-url", "origin"], capture_output=True, text=True,
                         timeout=10).stdout.strip()
    by_remote.pop(obs, None)
    if by_remote:
        # The product repo's main also carries other programmes' merges; only this plan's branches are the
        # fleet's product work (panelwf270701:M2 — counting all of main overstated it ~27x). A merge whose PR
        # MASTER_PLAN cites is the plan's too, whatever its branch (panelwf8f17e2:M2: 3 counted of 6 plan PRs).
        prefix = plan_branch_prefix()
        prefix_rx = re.compile("^" + re.escape(prefix)) if prefix else None
        exec_slug = execution_slug()
        total, fleet, per, attributed = 0, 0, {}, bool(prefix) or any(lib.plan_pr_cites())
        for remote, c in sorted(by_remote.items()):
            try:
                commits = git_log(c, since, ref_for(c))
                total += len(commits)
                if attributed:
                    heads = pr_heads(c, since)
                    slug = lib.origin_slug(c)
                    # A bare `#N` cite names the execution repo: floor-config's, else the only product repo.
                    bare = slug == exec_slug if exec_slug else len(by_remote) == 1
                    n = sum(1 for cm in commits
                            if lib.plan_owns_pr(pr_number(cm), head_of(cm, heads), prefix_rx, slug, bare))
                    per[remote] = n
                    fleet += n
            except Exception as exc:  # noqa: BLE001
                out["notes"].append(f"{remote} UNREAD: {exc}")
                attributed = False
        if not attributed:
            out["notes"].append("plan branch prefix unknown or PRs unread: product commits not attributed")
        out["product"] = {"commits": fleet if attributed else None, "repo_commits": total, "by_repo": per,
                          "branch_prefix": prefix}
    elif not out["notes"] or "execution clones UNREAD" not in " ".join(out["notes"]):
        out["notes"].append("no execution clone found (pass --exec-clone)")
    if out["harness"] is not None and out["product"] is not None and out["product"]["commits"] is not None:
        h, p = out["harness"]["commits"], out["product"]["commits"]
        out["harness_share"] = round(h / (h + p), 2) if (h + p) else None
        if h == 0 and plan_state() == "IN_FLIGHT":
            # panelwf78c547:C0: under the freeze no harness commit can land, so a commit share reads 0.0 while the
            # XO's own audit loop outspends the lanes. Zero commits is the freeze, not zero harness effort.
            out["harness_share"] = None
            out["notes"].append("harness frozen (plan IN_FLIGHT): 0 harness commits is the freeze, not zero harness "
                                f"effort; the audit spend is {(audit or {}).get('tokens', 0):,} tokens in "
                                f"{(audit or {}).get('fires', 0)} panel fire(s); no commit share")
    return out


def na(v, unit=""):
    return "n/a" if v is None else f"{v}{unit}"


def render(doc):
    c, cat = doc["cadence"], doc["categories"]
    L = [f"LOOP STATS last {doc['hours']}h (to {doc['ts'][:16]})",
         f"cadence: {c['ticks']} ticks, {c['rows']} rows ({c['rows_per_tick']}/tick), "
         f"{len(c['dead_windows'])} dead window(s) > {DEAD_WINDOW_MIN}m totalling {c['dead_minutes']}m"]
    L += [f"  dead {d['from']} -> {d['to']} ({d['minutes']}m) "
          + (f"outage row {d['outage']}" if d.get("outage") else "NO outage escalation row") for d in c["dead_windows"][:4]]
    if c.get("missed_ticks"):
        L.append(f"missed ticks (a {MISSED_TICK_MIN}-{DEAD_WINDOW_MIN} min gap on the {TICK_CADENCE_MIN}-min cadence): "
                 f"{c['missed_ticks']} in {len(c['missed_tick_gaps'])} gap(s)")
        L += [f"  missed {d['from']} -> {d['to']} ({d['minutes']}m, ~{d['missed']} tick(s))" for d in c["missed_tick_gaps"][:4]]
    if c.get("at_rest_windows"):
        L.append(f"at rest (PLAN_STATE not IN_FLIGHT, not an outage): {len(c['at_rest_windows'])} window(s), "
                 f"{c['at_rest_minutes']}m left out of the dead total")
        L += [f"  at_rest {d['from']} -> {d['to']} ({d['minutes']}m, {d['at_rest_minutes']}m at rest)"
              for d in c["at_rest_windows"][:4]]
    if c["stood_down_windows"]:
        L.append(f"stood down (operator /nostromo-standdown, not an outage): {len(c['stood_down_windows'])} window(s), "
                 f"{c['stood_down_minutes']}m left out of the dead total")
        L += [f"  stood_down {d['from']} -> {d['to']} ({d['minutes']}m, {d['stood_down_minutes']}m stood down)"
              for d in c["stood_down_windows"][:4]]
    L.append(f"categories: {', '.join(f'{k} {v}' for k, v in cat['mix'].items()) or 'none'} · no-op share {na(cat['noop_share'])}")
    L.append(f"repeated nudges (>= {NUDGE_REPEAT}x same pane+payload): {len(doc['repeated_nudges'])}")
    L += [f"  {n['pane']} x{n['count']} {n['first'][11:]}..{n['last'][11:]}: {n['payload'][:90]}" for n in doc["repeated_nudges"][:4]]
    L.append(f"possible missed hangs (same screen >= {HANG_TICKS} ticks, no action): {len(doc['missed_hangs'])}")
    L += [f"  {h['pane']} {h['ticks']} ticks as {'/'.join(h['categories'])} until {h['until']}" for h in doc["missed_hangs"][:4]]
    e, b, p, f = doc["escalations"], doc["backlog"], doc["panel"], doc["floor"]
    L.append(f"escalations: filed {e['filed_total']} {e['filed']} (severity {e['filed_by_severity']}) · closed {e['closed_total']} {e['closed']}")
    L.append(f"harness backlog: +{b['opened']} opened, {b['closed']} closed, {b['open_now']} open now"
             + ("" if b["present"] else " (no backlog file yet)"))
    L.append(f"panel: {p['fires']} fire(s) {p['by_phase']} · {p['tokens']:,} tokens")
    n = doc["narrow"]
    L.append(f"narrow self-check: {n['rows']} row(s) for {n['ticks']} tick(s) · held:false {n['held_false']} · "
             f"unverified {n['unverified']}")
    L.append(f"floor: {f['runs']} runs, median {na(f['median_s'], 's')} p90 {na(f['p90_s'], 's')}, "
             f"flagged {na(f['flagged_share'])}, fast {f['fast_runs']}")
    pg = doc.get("progress")
    if pg:
        rc = pg["recount"]
        L.append(f"progress: {pg['ticked']}/{pg['scope']} in-scope steps ticked ({na(pg['pct'], '%')}); out of scope "
                 f"{pg['out_of_scope'] or 0}; delivered since {pg['baseline_ts'][:16]}: {pg['delta_ticked']:+d}"
                 + (f" {pg['newly_ticked']}" if pg["newly_ticked"] else "")
                 + (f", un-ticked {pg['unticked']}" if pg["unticked"] else "")
                 + (f"; recount (not delivery): +{len(rc['entered_scope'])} entered scope, -{len(rc['left_scope'])} left"
                    if rc["entered_scope"] or rc["left_scope"] else ""))
    ef = doc["effort"]
    if ef is None:
        L.append("effort: skipped (--no-git)")
    else:
        h, pr = ef["harness"], ef["product"]
        L.append("effort: harness " + (f"{h['commits']} commits (panel-driven {h['panel_driven']}, promotion "
                                       f"{h['promotion']}, other {h['other']}), audit {h.get('audit_tokens', 0):,} tokens"
                                       if h else "UNREAD")
                 + " · product " + (f"{na(pr['commits'])} commits on {pr['branch_prefix'] or '?'}* or plan-cited, of "
                                    f"{pr['repo_commits']} on main {pr['by_repo']}" if pr else "UNREAD")
                 + (f" · harness_share {ef['harness_share']}" if ef["harness_share"] is not None else ""))
        L += [f"  note: {n}" for n in ef["notes"]]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--exec-clone", action="append", default=[])
    ap.add_argument("--no-git", action="store_true")
    a = ap.parse_args()
    now = datetime.datetime.now().astimezone()
    since = now - datetime.timedelta(hours=a.hours)
    rows = decision_rows(since)
    ticks = group_ticks(rows)
    try:
        prev = json.loads((reports_dir() / "loop-stats.json").read_text())
    except (OSError, ValueError):
        prev = None
    pan = panel(since)
    doc = {"ts": now.isoformat(timespec="seconds"), "hours": a.hours,
           "cadence": cadence(ticks, since, now, stood_down_spans(now), at_rest_spans(now), loop_outages()),
           "categories": categories(rows),
           "repeated_nudges": repeated_nudges(rows), "missed_hangs": missed_hangs(ticks),
           "escalations": escalations(since), "backlog": backlog(since), "panel": pan,
           "floor": floor(since), "narrow": narrow(since, ticks),
           "progress": progress(since, now, prev if isinstance(prev, dict) else None),
           "effort": None if a.no_git else effort(since, a.exec_clone, pan)}
    doc["plan_state"] = plan_state()
    doc["vacuous"] = not rows
    try:
        (reports_dir() / "loop-stats.json").write_text(json.dumps(doc))
    except OSError:
        pass
    print(json.dumps(doc) if a.json else render(doc))
    if not rows:
        # Exit 2 is "the loop was not running" only while a plan is in flight; at rest (no plan, or the plan
        # COMPLETE) an empty log is expected and is not an outage.
        at_rest = doc["plan_state"] != "IN_FLIGHT"
        print(f"VACUOUS: no decision rows in the last {a.hours}h under {reports_dir()}"
              + (f" — plan {doc['plan_state'] or 'absent'}: expected at rest, not an outage" if at_rest
                 else " — plan IN_FLIGHT: the loop was not running"), file=sys.stderr)
        return 3 if at_rest else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
