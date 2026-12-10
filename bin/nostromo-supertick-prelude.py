#!/usr/bin/env python3
"""nostromo-supertick-prelude.py — /super-tick's whole measuring and reading front half in ONE call.

Measured over 62 super-tick runs (30 Oct - 3 Nov 2026): a median 7 XO turns at a median 580K tokens of
context each, about 3 of them spent only gathering facts (floor, snapshot, loop-stats, usage, backlog,
lane reports, operator prompts, cost report, panel marker), often by hand-written one-off scripts. Runs that
skipped a tool wrote the digest from memory: "No new operator messages" over a typed question
(panelwf850c81:M5/M6) and "No dead windows" over a 215-minute one (panelwfc6a618:M2). This runs every
input CONCURRENTLY, keeps the full outputs on disk, and prints one digest: what changed since the last
pass (or QUIET), the cap gates computed from the 5-hour AND the weekly figures, and the digest lines
taken from the tools' own output.

Steps (concurrent; each with a timeout):
  floor     nostromo-floor.py --json             (FULL run: refreshes the slow-gate cache /tick reuses)
  snapshot  nostromo-tick-snapshot.py --json --no-state-write
  loop      nostromo-loop-stats.py               (then loop-stats.json)
  usage     nostromo-usage.py --json
  backlog   nostromo-harness-backlog.py list --open --json ; list --delivery --open --since <since> --json
  lanes     nostromo-lane-reports.py --ack       (the file it names is printed inline, capped)
  operator  nostromo-operator-prompts.py --hours 72 --json
  plan      nostromo-plan-state.py --json
  cost      nostromo-adversarial-cost.py report
  prs       gh pr list -R <execution_repo>: merged since <since>; open count

Usage:  nostromo-supertick-prelude.py [--diagnose] [--json]
        nostromo-supertick-prelude.py --write-quiet   after a QUIET verdict: the minimal record
                                                      (digest, one JSONL row per lane, hints refreshed and
                                                      checked, the status file's Super-tick section)
  --diagnose  a hand-run: lane reports are read WITHOUT acking, and the state file is not updated.
Outputs: reports/orchestrator/super-tick-prelude/<step>.out, super-tick-prelude.json (state + summary).
Env: NOSTROMO_PRELUDE_BIN, NOSTROMO_REPORTS_DIR, NOSTROMO_PRELUDE_TIMEOUTS (as the tick prelude),
     NOSTROMO_MASTER_PLAN, NOSTROMO_STATUS_FILE, NOSTROMO_CLAUDE_PROJECTS (the selftest points them at fixtures).
Exit 0 always for the measuring run (a failed step is reported, and makes the verdict ACTIVE, never QUIET);
--write-quiet exits 2 when the saved verdict is not a fresh QUIET.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import concurrent.futures
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable
_spec = importlib.util.spec_from_file_location("nostromo_tick_prelude",
                                               pathlib.Path(__file__).resolve().with_name("nostromo-tick-prelude.py"))
TP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(TP)   # run(), summarize() and _json() are shared with /tick's prelude

SWAP_PCT = 90.0        # broker/src/usage.rs swap_threshold_pct, armed on five_hour AND seven_day
HEADROOM_5H = 90.0     # nostromo-usage.py HEADROOM_5H_MAX
PANEL_AGE_MIN = 120
PANEL_DEFAULT_MIN = 45
MIN_RUNWAY_H = 1.0     # weekly runway under this with no failover target: defer the fan-outs
MAX_QUIET = 2          # consecutive quiet runs before a full pass is forced (STALLING needs >= 2 runs)
QUIET_STATE_MAX_MIN = 30
LANE_REPORT_CAP = 12000
FLOOR_PREFIX = re.compile(r"reports=\S+ <- [^:]*:: ")   # the gate lines' repeated reports-dir preamble
TIMEOUTS = {"floor": 480, "snapshot": 120, "loop": 120, "usage": 120, "backlog": 30, "lanes": 120,
            "operator": 120, "plan": 30, "cost": 30, "prs": 60, "tokens": 240}


def now():
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def reports_dir() -> pathlib.Path:
    return TP.reports_dir()


def when(ts):
    if not ts:
        return None
    try:
        d = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.astimezone()


def timeout_for(n):
    try:
        return int(json.loads(os.environ.get("NOSTROMO_PRELUDE_TIMEOUTS") or "{}").get(n, TIMEOUTS[n]))
    except (ValueError, TypeError, AttributeError):
        return TIMEOUTS[n]


def load_json(p, default=None):
    try:
        return json.loads(pathlib.Path(p).read_text())
    except (OSError, ValueError):
        return default


def atomic_write(p: pathlib.Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(p)


def state_path():
    return reports_dir() / "super-tick-prelude.json"


def master_plan_path():
    return pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md"))


def status_path():
    return pathlib.Path(os.environ.get("NOSTROMO_STATUS_FILE") or (REPO / "ORCHESTRATOR_STATUS.md"))


def last_digest():
    ds = sorted(reports_dir().glob("super-tick-20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]-[0-9][0-9][0-9][0-9].md"))
    return ds[-1] if ds else None


def digest_time(p):
    m = re.search(r"(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})\.md$", str(p))
    if not m:
        return None
    return datetime.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}:00").astimezone()


# ------------------------------------------------------------------ the pure parts (selftested)
def failover_target(u):
    """A reserve the broker could swap onto: measured, usable, not in a 429 back-off, under the swap threshold
    on both windows, not on the operator's no-poll list (its row is a kept, Stale reading). None = no failover target."""
    for a in (u or {}).get("accounts") or []:
        if (a.get("active") or a.get("unusable") or a.get("never_measured") or a.get("backoff_429")
                or a.get("nopoll") is True):
            continue
        h5, d7 = a.get("five_hour_pct"), a.get("seven_day_pct")
        if h5 is not None and d7 is not None and h5 < HEADROOM_5H and d7 < SWAP_PCT:
            return a.get("email")
    return None


def active(u):
    return next((a for a in (u or {}).get("accounts") or [] if a.get("active")), None)


def weekly_gate(u):
    """The weekly half of both cap gates (supertick-cap-gate-ignores-weekly-threshold-no-failover,
    super-tick-step5-no-weekly-deferral): an active account at the weekly swap threshold, or a weekly runway
    under MIN_RUNWAY_H, with no failover target, defers the panel and Step 5."""
    a, wr = active(u), (u or {}).get("weekly_runway") or {}
    tgt = failover_target(u)
    wk = (a or {}).get("seven_day_pct")
    rh, reset_h = wr.get("runway_h"), wr.get("hours_to_next_weekly_reset")
    why = []
    if tgt is None and wk is not None and wk >= SWAP_PCT:
        why.append(f"active weekly {wk:g}% >= the {SWAP_PCT:g}% swap threshold, no failover target")
    if tgt is None and rh is not None and rh < MIN_RUNWAY_H:
        why.append(f"weekly runway {rh:g} h < {MIN_RUNWAY_H:g} h, no failover target")
    return {"active_weekly_pct": wk, "failover_target": tgt, "runway_h": rh, "reset_h": reset_h,
            "defer": bool(why), "why": why,
            "runs_out_before_reset": rh is not None and reset_h is not None and rh < reset_h}


def cap_numbers(u):
    """-> (deferral reasons from the 5-hour figures, measured?). Shared by the panel and Step 5."""
    a = active(u)
    if not u or u.get("budget_pressure") is None or a is None:
        return ["usage UNMEASURED: the cap gate cannot be shown open"], False
    out = []
    # No swap clause (operator, harness-review 2026-11-22; panel-gate-swap-starvation): an account swap due within
    # 90 min is not a cap, and with hourly swaps it kept Step 5 and the panel off most passes.
    cap, h5 = a.get("projected_5h_cap_in_min"), a.get("five_hour_pct")
    if a.get("nopoll") is True:
        out.append(f"active {a.get('email')} paused (no-poll) until {a.get('nopoll_until') or 'removed'}: unmeasured")
    elif a.get("backoff_429"):
        out.append(f"active {a.get('email')} in a 429 back-off: unmeasured")
    if h5 is not None and h5 >= 80:
        out.append(f"5h {h5:g}% >= 80%")
    return out + ([f"__cap:{cap}"] if cap is not None else []), True


def panel_gate(u, cost_min, age_min, changes):
    five, measured = cap_numbers(u)
    cap = next((int(x.split(":")[1]) for x in five if x.startswith("__cap:")), None)
    skip = [x for x in five if not x.startswith("__cap:")]
    if cap is not None and cap <= cost_min:
        skip.append(f"projected_5h_cap_in_min {cap} <= the panel's {cost_min} min")
    wg = weekly_gate(u)
    skip += wg["why"]
    if age_min is not None and age_min < PANEL_AGE_MIN:
        skip.insert(0, f"last fire {age_min:.0f} min ago < {PANEL_AGE_MIN}")
    if not changes:
        skip.insert(0, "no external change since the last pass (unchanged rest)")
    return {"open": not skip, "skip": skip, "external_only": wg["runs_out_before_reset"], "cost_min": cost_min,
            "age_min": age_min}


def step5_mode(u, changes, since_s):
    five, measured = cap_numbers(u)
    cap = next((int(x.split(":")[1]) for x in five if x.startswith("__cap:")), None)
    d = [x for x in five if not x.startswith("__cap:")]
    if cap is not None and cap < 90:
        d.insert(0, f"projected_5h_cap_in_min {cap} < 90")
    wg = weekly_gate(u)
    d += wg["why"]
    if d:
        return "step5-deferred: " + "; ".join(d)
    if not changes:
        return f"step5-deferred: at rest, no external change since {since_s}"
    if (u or {}).get("budget_pressure") or wg["runs_out_before_reset"]:
        why = (["budget_pressure"] if (u or {}).get("budget_pressure") else []) + (
            [f"weekly runway {wg['runway_h']:g} h < reset in {wg['reset_h']:g} h"] if wg["runs_out_before_reset"] else [])
        return "lean (" + "; ".join(why) + ")"
    return "full"


def plan_sha_ex_status(text):
    """MASTER_PLAN's sha without its live-status section, which the XO itself rewrites every pass."""
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            skip = "LIVE STATUS" in line.upper()
        if not skip:
            out.append(line)
    return hashlib.sha256("\n".join(out).encode()).hexdigest()[:16]


def lane_fp(snap):
    return {str(p.get("label")): [((p.get("suggested") or {}).get("category")), (p.get("git") or {}).get("branch"),
                                  (p.get("git") or {}).get("head"), p.get("connected")]
            for p in (snap or {}).get("panes") or []}


def changes_since(prev, cur, since):
    """-> (external changes, other reasons the run cannot be quiet). Both empty = QUIET."""
    ext, other = [], []
    if not prev:
        other.append("no previous prelude state: first pass")
    elif prev.get("quiet_streak", 0) >= MAX_QUIET:
        other.append(f"{prev.get('quiet_streak')} quiet passes in a row: a full pass is due")
    for m in cur["operator_new"]:
        ext.append(f"operator message [{m['ts'][:19]}] {m['text'][:120]!r}")
    if cur.get("operator_error"):
        other.append(f"operator prompts UNREAD: {cur['operator_error']}")
    if cur.get("merged") is None:
        other.append("merged PRs UNREAD (gh)")
    for pr in cur.get("merged") or []:
        ext.append(f"merged #{pr.get('number')} {str(pr.get('title'))[:80]}")
    if cur.get("lane_reports"):
        ext.append(f"{cur['lane_reports']} new lane report(s)")
    if cur.get("plan_state") != (prev or {}).get("plan_state") and prev:
        ext.append(f"PLAN_STATE {prev.get('plan_state')} -> {cur.get('plan_state')}")
    if prev and cur.get("plan_sha") != prev.get("plan_sha"):
        ext.append("MASTER_PLAN changed outside its live-status section")
    for r in cur["escalations_new"]:
        other.append(f"new escalation {r.get('id')} ({r.get('severity')})")
    for x in cur.get("delivery_new") or []:
        other.append(f"new delivery finding {x.get('id')}")
    if prev:
        a, b = prev.get("lanes") or {}, cur.get("lanes") or {}
        for lab in sorted(set(a) | set(b)):
            if a.get(lab) != b.get(lab):
                other.append(f"lane {lab}: {a.get(lab)} -> {b.get(lab)}")
        if prev.get("floor_verdict") != cur.get("floor_verdict"):
            other.append(f"floor {prev.get('floor_verdict')} -> {cur.get('floor_verdict')}")
        if prev.get("dead_windows") != cur.get("dead_windows"):
            other.append("loop-stats dead windows changed")
        if prev.get("budget_pressure") != cur.get("budget_pressure"):
            other.append(f"budget_pressure {prev.get('budget_pressure')} -> {cur.get('budget_pressure')}")
    if cur.get("loop_rc") == 2:
        other.append("loop-stats exit 2: no decision rows in 24 h while IN_FLIGHT (file an outage)")
    for n in cur.get("failed_steps") or []:
        other.append(f"step {n} failed or timed out")
    return ext, other


# ------------------------------------------------------------------ gathering
def steps(since_iso, repo, diagnose):
    b = TP.bin_dir()
    s = {
        "floor": [[PY, str(b / "nostromo-floor.py"), "--json"]],
        "snapshot": [[PY, str(b / "nostromo-tick-snapshot.py"), "--json", "--no-state-write"]],
        "loop": [[PY, str(b / "nostromo-loop-stats.py")]],
        "usage": [[PY, str(b / "nostromo-usage.py"), "--json"]],
        "backlog": [[PY, str(b / "nostromo-harness-backlog.py"), "list", "--open", "--json"],
                    [PY, str(b / "nostromo-harness-backlog.py"), "list", "--delivery", "--open", "--since", since_iso, "--json"]],
        "lanes": [[PY, str(b / "nostromo-lane-reports.py")] + ([] if diagnose else ["--ack"])],
        "operator": [[PY, str(b / "nostromo-operator-prompts.py"), "--hours", "72", "--json"]],
        "plan": [[PY, str(b / "nostromo-plan-state.py"), "--json"]],
        "cost": [[PY, str(b / "nostromo-adversarial-cost.py"), "report"]],
        "tokens": [[PY, str(b / "nostromo-token-kpi.py"), "kpi"]],
    }
    if repo:
        utc = when(since_iso).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        s["prs"] = [["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:>={utc}", "--limit", "50",
                     "--json", "number,title,mergedAt,headRefName"],
                    ["gh", "pr", "list", "-R", repo, "--state", "open", "--limit", "200", "--json", "number,headRefName,isDraft"]]
    return s


def run_group(name, spec):
    res = []
    for argv in spec:
        per = timeout_for(name) if len(spec) == 1 else max(1, timeout_for(name) // len(spec))
        res.append(TP.run(argv, per))
    return {"name": name, "results": res}


def ok(g, i=-1):
    rs = g.get("results") or []
    return bool(rs) and rs[i]["rc"] == 0


def esc_rows_since(since):
    out = []
    try:
        lines = (reports_dir() / "escalations.jsonl").read_text().splitlines()
    except OSError:
        return out
    for l in lines:
        try:
            r = json.loads(l)
        except ValueError:
            continue
        t = when(r.get("ts"))
        if r.get("id") and not r.get("closes") and t and t > since:
            out.append(r)
    return out


def memory_new(snap, since):
    root = pathlib.Path(os.environ.get("NOSTROMO_CLAUDE_PROJECTS") or os.path.expanduser("~/.nostromo-review-agent/projects"))
    out = []
    for p in (snap or {}).get("panes") or []:
        d = root / str(p.get("cwd") or "").replace("/", "-") / "memory"
        try:
            for f in d.glob("*.md"):
                if f.name != "MEMORY.md" and f.stat().st_mtime > since.timestamp():
                    out.append(f"{p.get('label')}:{f.stem}")
        except OSError:
            continue
    return out


def gather(a):
    t_now = now()
    prev = load_json(state_path())
    ld = last_digest()
    since = (when((prev or {}).get("ts")) or (digest_time(ld) if ld else None) or (t_now - datetime.timedelta(hours=1)))
    cfg = load_json(reports_dir() / "floor-config.json", {}) or {}
    repo = cfg.get("execution_repo") if re.match(r"^[\w.-]+/[\w.-]+$", str(cfg.get("execution_repo") or "")) else None
    spec = steps(since.isoformat(), repo, a.diagnose)
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(spec)) as pool:
        groups = dict(zip(spec, pool.map(lambda kv: run_group(*kv), spec.items())))
    outdir = reports_dir() / "super-tick-prelude"
    try:
        outdir.mkdir(parents=True, exist_ok=True)
        for n, g in groups.items():
            (outdir / f"{n}.out").write_text("\n\n".join(r["out"] for r in g["results"]))
    except OSError:
        pass
    J = {n: [TP._json(r["out"]) for r in g["results"]] for n, g in groups.items()}
    snap, usage, floor = J["snapshot"][0], J["usage"][0], J["floor"][0]
    op, plan = J["operator"][0] or {}, J["plan"][0] or {}
    loop_rc = groups["loop"]["results"][0]["rc"]
    loop = load_json(reports_dir() / "loop-stats.json", {}) if loop_rc in (0, 2, 3) else {}
    op_new = [m for m in op.get("messages") or [] if (when(m.get("ts")) or since) > since]
    mp_text = ""
    try:
        mp_text = master_plan_path().read_text()
    except OSError:
        pass
    lane_line = TP.summarize({"name": "lanes", "results": groups["lanes"]["results"]})
    m = re.search(r"(\d+) new", lane_line[0]) if lane_line else None
    failed = [n for n, g in groups.items() if n not in ("loop", "operator") and not ok(g, 0)]
    if loop_rc not in (0, 2, 3):
        failed.append("loop")
    cur = {
        "ts": t_now.isoformat(), "since": since.isoformat(), "duration_s": round(time.monotonic() - t0, 1),
        "plan_state": plan.get("plan_state"), "frozen": plan.get("frozen"), "process": plan.get("process"),
        "plan_sha": plan_sha_ex_status(mp_text) if mp_text else None,
        "lanes": lane_fp(snap), "lane_reports": int(m.group(1)) if m else 0,
        "operator_count": op.get("count"), "operator_shapes": op.get("shapes"),
        "operator_new": [{"ts": x["ts"], "text": x["text"]} for x in op_new],
        "operator_error": None if op else "no JSON from nostromo-operator-prompts.py",
        "merged": J["prs"][0] if "prs" in J and ok(groups["prs"], 0) else None,
        "open_prs": len(J["prs"][1]) if "prs" in J and isinstance(J["prs"][1], list) else None,
        "escalations_new": esc_rows_since(since),
        "delivery_new": J["backlog"][1] if len(J["backlog"]) > 1 and isinstance(J["backlog"][1], list) else [],
        "backlog_open": len(J["backlog"][0]) if isinstance(J["backlog"][0], list) else None,
        "floor_verdict": (floor or {}).get("close_or_block"), "loop_rc": loop_rc,
        "dead_windows": [f"{d.get('from')}->{d.get('to')} ({d.get('minutes')}m)"
                         for d in ((loop or {}).get("cadence") or {}).get("dead_windows") or []],
        "budget_pressure": (usage or {}).get("budget_pressure"), "failed_steps": failed,
        "memory_new": memory_new(snap, since),
        "panes": [{"pane_id": p.get("pane_id"), "label": p.get("label"), "cwd": p.get("cwd"),
                   "connected": p.get("connected"), "category": (p.get("suggested") or {}).get("category")}
                  for p in (snap or {}).get("panes") or []],
    }
    if not repo:
        cur["merged"] = None
    if (snap or {}).get("broker", {}).get("ok") is False:
        cur["failed_steps"].append("broker (snapshot: unreachable)")
    ext, other = changes_since(prev, cur, since)
    cur["changes_external"], cur["changes_other"] = ext, other
    cur["verdict"] = "ACTIVE" if (ext or other) else "QUIET"
    cur["quiet_streak"] = (prev or {}).get("quiet_streak", 0) if cur["verdict"] == "QUIET" else 0
    cm = re.search(r"mean duration (\d+(?:\.\d+)?) min", groups["cost"]["results"][0]["out"])
    cost_min = round(float(cm.group(1))) if cm else PANEL_DEFAULT_MIN
    mk = reports_dir() / ".adversary-panel-last"
    try:
        age = (t_now - when(mk.read_text().strip())).total_seconds() / 60.0
    except (OSError, TypeError):
        age = None
    since_s = since.strftime("%H:%M")
    cur["panel"] = panel_gate(usage, cost_min, age, ext)
    cur["step5"] = step5_mode(usage, ext, since_s)
    cur["weekly"] = weekly_gate(usage)
    return cur, groups, J, snap, usage, floor, loop, ld, mp_text, cfg, prev


# ------------------------------------------------------------------ rendering
def render(cur, groups, J, snap, usage, floor, loop, ld, mp_text, cfg):
    since_s = when(cur["since"]).strftime("%Y-%m-%d %H:%M")
    L = [f"SUPER-TICK PRELUDE {cur['ts']} ({cur['duration_s']}s) — full outputs in {reports_dir() / 'super-tick-prelude'}/",
         f"since: {since_s} (last pass; newest digest {ld.name if ld else 'NONE'})"]
    if cur["verdict"] == "QUIET":
        L.append(f"VERDICT: QUIET — nothing changed since {since_s} (quiet streak {cur['quiet_streak']}). Run "
                 "`python3 bin/nostromo-supertick-prelude.py --write-quiet`, post its -inform line, and stop.")
    else:
        L.append(f"VERDICT: ACTIVE — {len(cur['changes_external'])} external change(s), {len(cur['changes_other'])} other")
        opn = [c for c in cur["changes_external"] if c.startswith("operator message")]
        L += ([f"  ext: {len(opn)} operator message(s) (listed under INTENT input)"] if opn else [])
        L += [f"  ext: {c}" for c in cur["changes_external"] if c not in opn][:12]
        L += [f"  other: {c}" for c in cur["changes_other"][:12]]
    L.append(f"plan: {cur['plan_state'] or 'NONE'} · harness freeze {'ON' if cur['frozen'] else 'OFF'}"
             + (" · PROCESS: pilot (pilot rules, super-tick.md)" if cur.get("process") == "pilot" else ""))
    L.append("GATES (computed from nostromo-usage.py --json: 5-hour AND weekly figures)")
    L += ["  " + x for x in TP.summarize({"name": "usage", "results": groups["usage"]["results"]})[:6]]
    w = cur["weekly"]
    L.append(f"  weekly: active {w['active_weekly_pct']}% · failover target {w['failover_target'] or 'NONE'} · runway "
             f"{w['runway_h']} h vs reset in {w['reset_h']} h" + (f" · DEFER: {'; '.join(w['why'])}" if w["defer"] else ""))
    p = cur["panel"]
    L.append(f"  panel: {'OPEN' if p['open'] else 'SKIP'} (last fire {'never' if p['age_min'] is None else str(round(p['age_min'])) + ' min ago'};"
             f" measured duration {p['cost_min']} min)" + ("" if p["open"] else f" — {'; '.join(p['skip'])}")
             + (" · weekly runway ends before the reset: fire only for an external change" if p["external_only"] else ""))
    L.append(f"  Mode: {cur['step5']}")
    if ld:
        try:
            heads = [ln for ln in ld.read_text().splitlines() if re.match(r"(Mode:|INTENT_VERDICT|PLAN PROGRESS|LOOP)", ln)]
        except OSError:
            heads = []
        L += [f"previous digest {ld.name}:"] + [f"  | {ln[:240]}" for ln in heads[:4]]
    bl = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")) / "broker.log"
    try:
        tail = [re.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in bl.read_text(errors="replace").splitlines()[-200:]]
        bad = [ln for ln in tail if re.search(r"\b(WARN|ERROR)\b", ln)]
        L.append(f"broker.log (last 200 lines): {len(bad)} WARN/ERROR")
        L += [f"  {ln[:200]}" for ln in bad[-5:]]
    except OSError:
        L.append(f"broker.log: UNREAD ({bl})")
    tk = (groups.get("tokens") or {}).get("results") or []
    if tk:
        L.append("TOKENS per project, 24 h (nostromo-token-kpi.py kpi; the KPI is weighted cost per merged PR)")
        L += (["  " + x[:300] for x in (tk[-1].get("out") or "").strip().splitlines()[:8]] if tk[-1].get("rc") == 0
              else [f"  UNREAD (rc {tk[-1].get('rc')})"])
    L.append("DIGEST LINES (from the tools; never from memory)")
    sh = cur.get("operator_shapes") or {}
    L.append(f"  INTENT input: OPERATOR_MSGS={cur['operator_count']} in 72 h ("
             + " · ".join(f"{k} {v}" for k, v in sh.items()) + f"); {len(cur['operator_new'])} since {since_s}"
             + (": UNREAD, so INTENT_VERDICT is UNKNOWN" if cur.get("operator_error") else
                "; 0 in 72 h is VACUOUS (UNKNOWN), never 'no drift'" if not cur["operator_count"] else ""))
    L += [f"    [{m['ts'][:19]}] {m['text'][:300]}" for m in cur["operator_new"][:15]]
    c = (loop or {}).get("cadence") or {}
    dw = c.get("dead_windows") or []
    if cur["loop_rc"] not in (0, 2, 3) or not c:
        L.append(f"  LOOP: loop-stats did not report (rc={cur['loop_rc']}): UNREAD, never 'healthy'")
    else:
        L.append(f"  LOOP: {c.get('ticks')} ticks in 24 h, {c.get('rows_per_tick')} rows/tick; "
                 + (f"{len(dw)} dead window(s) > 45 min: " + ", ".join(cur["dead_windows"]) if dw else "no dead window > 45 min in 24 h")
                 + (f"; stood down {c.get('stood_down_minutes')} min (operator)" if c.get("stood_down_windows") else "")
                 + (" · EXIT 2: the loop stopped while IN_FLIGHT, file an outage" if cur["loop_rc"] == 2 else
                    " · exit 3: empty log at rest (expected)" if cur["loop_rc"] == 3 else ""))
        for d in dw:
            fil = [r.get("id") for r in esc_rows_since(when(d.get("from")) or now()) if "outage" in json.dumps(r).lower()
                   or "dead-window" in str(r.get("id"))]
            L.append(f"    dead {d.get('from')} -> {d.get('to')}: outage escalation "
                     + (", ".join(map(str, fil[:3])) if fil else "NONE FILED (file one now)"))
        L += ["    " + x for x in groups["loop"]["results"][0]["out"].strip().splitlines()[1:16]]
    L.append(f"  BACKLOG: {cur['backlog_open']} harness items open; new delivery findings since {since_s}: "
             + (", ".join(f"{x.get('id')} ({x.get('severity')})" for x in cur["delivery_new"][:10]) or "none"))
    L.append(f"  ESCALATIONS since {since_s}: " + (", ".join(f"{r.get('id')} · {r.get('severity')}" for r in cur["escalations_new"][:12]) or "none"))
    L.append("  FLOOR (advisory, full run):")
    fl = TP.summarize({"name": "floor", "results": groups["floor"]["results"]})
    L += ["    " + x.strip() for x in fl[:1] + [x for x in fl[1:] if re.search(r"NEW CRITICAL|SERVED VERSION|new escalations|UNREAD", x)]]
    L += [f"    {n:26} {g.get('verdict'):10} {FLOOR_PREFIX.sub('', str(g.get('line')))[:160]}" for n, g in ((floor or {}).get("gates") or {}).items()]
    mg = cur["merged"]
    L.append(f"PRS ({cfg.get('execution_repo') or 'no execution_repo'}): "
             + ("merged since: UNREAD" if mg is None else f"{len(mg)} merged since {since_s}")
             + (f" · {cur['open_prs']} open" if cur["open_prs"] is not None else ""))
    L += [f"  #{x.get('number')} {x.get('headRefName')} {str(x.get('title'))[:90]}" for x in (mg or [])[:20]]
    L.append("LANES (snapshot; bus health = connected)")
    try:
        _s = importlib.util.spec_from_file_location("nostromo_tick_snapshot", TP.bin_dir() / "nostromo-tick-snapshot.py")
        _m = importlib.util.module_from_spec(_s)
        with contextlib.redirect_stdout(io.StringIO()):
            _s.loader.exec_module(_m)
        L += ["  " + x for x in _m.render(snap).splitlines()[:30]] if snap else ["  snapshot: NO OUTPUT"]
    except (Exception, SystemExit):  # noqa: BLE001  (a stub or a broken module: fall back to the plain lines)
        L += [f"  {p['label']} {p['category']} connected={p['connected']} [id {p['pane_id']}]" for p in cur["panes"]]
    L.append("  step5 lanes: " + json.dumps([{"label": p["label"], "cwd": p["cwd"]} for p in cur["panes"]]))
    if cur["memory_new"]:
        L.append(f"  memory (4b) new since {since_s}: " + ", ".join(cur["memory_new"][:20]))
    L.append("PLAN SECTIONS (Read by section with integer offset/limit; never the whole file): "
             + " · ".join(f"{i + 1}:{ln[3:40]}" for i, ln in enumerate(mp_text.splitlines()) if ln.startswith("## "))[:1500])
    ls = TP.summarize({"name": "lanes", "results": groups["lanes"]["results"]})
    L += ["LANE REPORTS"] + ["  " + x for x in ls]
    path = next((mm.group(0) for r in groups["lanes"]["results"] for mm in [re.search(r"/\S*lane-reports-\S+\.txt", r["out"])] if mm), None)
    if path and cur["lane_reports"] and not any("inline" in x or "Read " in x for x in ls):
        # Printed WHOLE or not at all (a cut could hide a report), as /tick's prelude does.
        try:
            txt = pathlib.Path(path).read_text(errors="replace")
            L += [txt] if len(txt) <= LANE_REPORT_CAP else [f"  {len(txt)} chars: Read {path} in full before acting"]
        except OSError:
            L.append(f"  could not read {path}: Read it yourself")
    if p["open"]:
        obs = str(REPO)
        sd = cfg.get("execution_repo_dir") or str(REPO.parent / str(cfg.get("execution_repo") or "sampleproject").rsplit("/", 1)[-1])
        try:
            off = int((reports_dir() / ".adversary-panel-offset").read_text().strip() or 0)
        except (OSError, ValueError):
            off = 0
        L.append(f"PANEL FIRE (if the change is external): obs={obs} sd={sd} lensOffset={off}. In ONE message: Bash "
                 f"`echo {(off + 3) % 5} > reports/orchestrator/.adversary-panel-offset; date -u +%Y-%m-%dT%H:%M:%SZ > "
                 "reports/orchestrator/.adversary-panel-last` and Workflow({ scriptPath: \".nostromo-review-agent/workflows/adversary-panel.mjs\", "
                 f"args: {{ lensOffset: {off}, obs: \"{obs}\", sd: \"{sd}\" }} }}). On return: .nostromo-review-agent/commands/adversary.md Steps 2-3.")
    return L


# ------------------------------------------------------------------ the quiet record
def write_quiet() -> int:
    st = load_json(state_path())
    t = now()
    if not st or st.get("verdict") != "QUIET":
        print(f"REFUSED: the saved prelude verdict is {(st or {}).get('verdict')!r}, not QUIET: run the full pass")
        return 2
    age = (t - when(st["ts"])).total_seconds() / 60.0
    if age > QUIET_STATE_MAX_MIN:
        print(f"REFUSED: the QUIET verdict is {age:.0f} min old (> {QUIET_STATE_MAX_MIN}): re-run the prelude")
        return 2
    R = reports_dir()
    stamp = t.strftime("%Y-%m-%d-%H%M")
    run_id = f"st-{stamp}"
    prev_d = last_digest()
    prev_txt = prev_d.read_text() if prev_d else ""
    carry = lambda key: next((ln for ln in prev_txt.splitlines() if ln.startswith(key)), f"{key} (no earlier digest)")  # noqa: E731
    lines = st.get("summary_lines") or []
    pick = lambda key: [ln.strip() for ln in lines if ln.strip().startswith(key)]  # noqa: E731
    floor_i = next((i for i, ln in enumerate(lines) if ln.strip().startswith("FLOOR (advisory")), None)
    floor_lines = []
    if floor_i is not None:
        for ln in lines[floor_i + 1:]:
            if not ln.startswith("    "):
                break
            floor_lines.append(ln.strip())
    since_s = when(st["since"]).strftime("%H:%M")
    body = [f"# Super-tick digest {stamp}", "",
            f"Mode: quiet: nothing changed since {since_s} (no operator message, lane change, merge, lane report, "
            f"escalation or plan change); {st['step5']}. Panel: skipped (unchanged rest).", "",
            f"INTENT_VERDICT: carried from {prev_d.name if prev_d else 'NONE'}, 0 new operator messages since {since_s}. "
            + (pick("INTENT input")[0] if pick("INTENT input") else ""), "",
            f"PLAN PROGRESS: carried, delta 0 since {since_s}. " + carry("PLAN PROGRESS").replace("PLAN PROGRESS:", "Last:"), "",
            (pick("LOOP:")[0] if pick("LOOP:") else "LOOP: UNREAD"), "",
            "## Needs the operator", f"- Nothing new since {since_s}; see {prev_d.name if prev_d else 'the previous digest'}.", "",
            "## Floor (advisory)"] + floor_lines + ["",
            "## Adversary panel", "Skipped: unchanged rest.", "",
            "## Per lane"] + [f"- {p['label']}: {p['category']}, bus {'ok' if p['connected'] else 'disconnected'}, no action"
                               for p in st.get("panes") or []] + ["",
            "## Harness backlog", f"{st.get('backlog_open')} open, reviewed by the operator with /harness-review.", "",
            "## Counters", "PRs shipped this hour 0 · nudges 0 · escalation closes 0", ""]
    dp = R / f"super-tick-{stamp}.md"
    atomic_write(dp, "\n".join(body))
    prev_rows = {}
    for jf in sorted(R.glob("super-tick-20*.jsonl"))[-2:]:
        for ln in jf.read_text().splitlines():
            try:
                r = json.loads(ln)
                prev_rows[r.get("pane_id")] = r
            except ValueError:
                continue
    hp = R / "coordination-hints.json"
    hints = load_json(hp, {}) or {}
    valid = (t + datetime.timedelta(hours=1, minutes=5)).isoformat()
    rows, new_hints = [], {}
    for p in st.get("panes") or []:
        pr = prev_rows.get(p["pane_id"]) or {}
        sc = pr.get("super_category") or (hints.get(p["pane_id"]) or {}).get("super_category") or "on_plan"
        bias = pr.get("recommended_tick_bias") or (hints.get(p["pane_id"]) or {}).get("tick_bias") or "normal"
        rows.append({"ts": t.isoformat(), "run_id": run_id, "pane_id": p["pane_id"], "label": p["label"],
                     "super_category": sc, "prs_shipped_24h": None, "nudges_24h": None, "plan_fidelity_mismatches": None,
                     "gate_approaching": pr.get("gate_approaching"), "two_strike_count": pr.get("two_strike_count", 0),
                     "recommended_tick_bias": bias, "action_taken": "none", "action_payload_hash": None, "action_result": {},
                     "mode": "quiet", "bus_health": "ok" if p["connected"] else "disconnected", "memory_new_slugs": [],
                     "memory_promoted": [], "plan_progress_pct": pr.get("plan_progress_pct"), "plan_progress_delta": 0,
                     "plan_stalling": pr.get("plan_stalling", False), "tick_loop_verdict": pr.get("tick_loop_verdict"),
                     "harness_share": pr.get("harness_share"), "reasoning_summary": f"quiet: nothing changed since {since_s}"})
        h = dict(hints.get(p["pane_id"]) or {"super_category": sc, "tick_bias": bias, "two_strike_count": 0,
                                               "gate_approaching": None})
        h["valid_until"] = valid
        new_hints[p["pane_id"]] = h
    with open(R / f"super-tick-{t.strftime('%Y-%m-%d')}.jsonl", "a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))
    atomic_write(hp, json.dumps(new_hints, indent=1))
    chk = subprocess.run(["bash", str(TP.bin_dir() / "check-coordination-hints.sh")], capture_output=True, text=True)
    sp = status_path()
    sec = (f"## Super-tick (last: {t.isoformat()})\nquiet: nothing changed since {since_s}; {len(rows)} lane(s), no "
           f"actions, no operator items; {st['step5']}; digest {dp}\n")
    try:
        s = sp.read_text()
        m = re.search(r"^## Super-tick \(last:.*?(?=^## |\Z)", s, re.M | re.S)
        if m:
            s = s[:m.start()] + sec + "\n" + s[m.end():]
        else:
            m2 = re.search(r"^## ", s, re.M)
            s = (s[:m2.start()] + sec + "\n" + s[m2.start():]) if m2 else s + "\n" + sec
        atomic_write(sp, s)
        status = f"status: spliced into {sp}"
    except OSError as e:
        status = f"status: NOT written ({e})"
    st["quiet_streak"] = st.get("quiet_streak", 0) + 1
    st["verdict"] = "QUIET-WRITTEN"
    atomic_write(state_path(), json.dumps(st))
    print(f"QUIET RECORD {run_id}: digest {dp}; {len(rows)} JSONL row(s); hints refreshed to {valid} "
          f"(check-coordination-hints rc={chk.returncode}{': ' + chk.stdout.strip()[-200:] if chk.returncode else ''}); {status}")
    print(f"-inform line: 🛰️ super-tick {t.strftime('%H:%M')}: quiet, nothing changed since {since_s}; {st['step5']}; digest {dp.name}")
    return 0 if chk.returncode == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--diagnose", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-quiet", action="store_true")
    a = ap.parse_args()
    if a.write_quiet:
        return write_quiet()
    cur, groups, J, snap, usage, floor, loop, ld, mp_text, cfg, prev = gather(a)
    try:
        lines = render(cur, groups, J, snap, usage, floor, loop, ld, mp_text, cfg)
    except Exception as exc:  # noqa: BLE001
        lines = [f"SUPER-TICK PRELUDE render failed ({type(exc).__name__}: {exc}): read {reports_dir() / 'super-tick-prelude'}/",
                 f"VERDICT: ACTIVE (render failed)"]
        cur["verdict"] = "ACTIVE"
    cur["summary_lines"] = lines
    if not a.diagnose:
        try:
            atomic_write(state_path(), json.dumps(cur, default=str))
        except OSError:
            pass
    print(json.dumps(cur, default=str) if a.json else "\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
