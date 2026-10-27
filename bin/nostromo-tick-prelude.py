#!/usr/bin/env python3
"""nostromo-tick-prelude.py — /tick's whole deterministic front half in ONE call.

Harness v3. The v2 tick spent its first ~half (51 KB of a 104 KB loop file) on housekeeping and
measurement, each a separate tool call whose full output landed in the controller's context: disk
guard, rust-analyzer reaper, outside-guard timer check, account sync, usage, a sequential 7-gate
floor that could take minutes, lane reports, a hand-rolled main-CI loop, and per-pane git/screen/lock
gathering. This runs them CONCURRENTLY, each with a timeout, keeps every full output on disk, and
prints one compact summary with the lines the operator must hear surfaced verbatim (a disk RECOVER, a
failover warning, a new critical, a red unfiled main run, a changed production version).

Steps (grouped; a group runs in order, groups run concurrently):
  disk      bash reclaim-disk.sh                 (frees target/ dirs at >= 90% used)
  reap      bash reap-rust-analyzer.sh           (runaway rust-analyzer + orphan dart daemons)
  guard     outside-guard timer active? else install it
  usage     sync-claude-accounts.py sync  ->  nostromo-usage.py --json   (sync BEFORE measuring)
  floor     nostromo-floor.py --fast --json      (advisory; slow gates cached, see the floor)
  lanes     nostromo-lane-reports.py --ack       (the lanes' unread end-of-turn reports -> a file to Read)
  mainci    nostromo-main-ci.py --json --max-age-min 30
  snapshot  nostromo-tick-snapshot.py            (per-pane facts + suggested category)
  plan      nostromo-plan-state.py --json ; nostromo-harness-backlog.py list --open --json

Usage:  nostromo-tick-prelude.py [--diagnose] [--only a,b] [--json]
  --diagnose  a hand-run for diagnosis: skips the side-effecting steps (disk, reap, guard install,
              account sync) and reads lane reports WITHOUT acking them.
Outputs: reports/orchestrator/tick-prelude/<step>.out (full text), tick-prelude.json (summary).
Env: NOSTROMO_PRELUDE_BIN (script dir; tests point it at stubs), NOSTROMO_REPORTS_DIR,
     NOSTROMO_PRELUDE_TIMEOUTS (JSON per-step timeout override, seconds).
Exit 0 always: a failed step is reported, never raised (DIRECTIVE #1 — the tick must go on).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import concurrent.futures
import datetime
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable


def bin_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_PRELUDE_BIN") or pathlib.Path(__file__).resolve().parent)


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def run(argv, timeout):
    """Run one step in its own process group, so a timeout kills everything it started (a
    subprocess.run timeout kills only the direct child and orphans its children; shared-box skill, Processes.md)."""
    t0 = time.monotonic()
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             cwd=str(REPO), start_new_session=True)
    except Exception as exc:  # noqa: BLE001
        return {"rc": "error", "out": f"[failed to launch: {type(exc).__name__}: {exc}]", "s": 0.0}
    try:
        so, se = p.communicate(timeout=timeout)
        rc = p.returncode
        tail = ""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        rc, tail = "timeout", f"\n[TIMEOUT after {timeout}s: process group killed]"
        so, se = _drain_after_kill(p)
        if so is None:
            so, se = "", ""
            tail += " [output lost: a descendant outside the group still holds the pipes]"
    out = (so or "") + (("\n[stderr]\n" + se) if (se or "").strip() else "") + tail
    return {"rc": rc, "out": out, "s": round(time.monotonic() - t0, 1)}


def _drain_after_kill(p, grace: float = 5.0):
    """Collect a killed step's output, but never wait on it forever: a descendant that left the
    process group (setsid, a daemon) can hold the pipes open after the group is dead. -> (out, err),
    or (None, None) when the pipes did not close within `grace` seconds."""
    try:
        return p.communicate(timeout=grace)
    except subprocess.TimeoutExpired:
        for f in (p.stdout, p.stderr):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        return None, None


def steps(diagnose: bool) -> dict:
    b = bin_dir()
    s = {
        "disk": [["bash", str(b / "reclaim-disk.sh")]],
        "reap": [["bash", str(b / "reap-rust-analyzer.sh")]],
        "guard": "guard",
        "usage": [[PY, str(b / "sync-claude-accounts.py"), "sync"], [PY, str(b / "nostromo-usage.py"), "--json"]],
        "floor": [[PY, str(b / "nostromo-floor.py"), "--fast", "--json"]],
        "lanes": [[PY, str(b / "nostromo-lane-reports.py")] + ([] if diagnose else ["--ack"])],
        "mainci": [[PY, str(b / "nostromo-main-ci.py"), "--json", "--max-age-min", "30"]],
        "snapshot": [[PY, str(b / "nostromo-tick-snapshot.py")] + (["--no-state-write"] if diagnose else [])],
        "plan": [[PY, str(b / "nostromo-plan-state.py"), "--json"],
                 [PY, str(b / "nostromo-harness-backlog.py"), "list", "--open", "--json"]],
    }
    if diagnose:
        for k in ("disk", "reap", "guard"):
            s[k] = "skipped"
        s["usage"] = [s["usage"][1]]
    return s


TIMEOUTS = {"disk": 300, "reap": 120, "guard": 60, "usage": 240, "floor": 480, "lanes": 120, "mainci": 240,
            "snapshot": 120, "plan": 30}
FROZEN_MIN = 30   # a usage reading older than this means the broker's poller has stopped (tick.md Step 0)


def timeout_for(name) -> int:
    """TIMEOUTS, overridable per step by NOSTROMO_PRELUDE_TIMEOUTS='{"floor": 5}' (the selftest)."""
    try:
        o = json.loads(os.environ.get("NOSTROMO_PRELUDE_TIMEOUTS") or "{}")
        return int(o.get(name, TIMEOUTS[name]))
    except (ValueError, TypeError, AttributeError):
        return TIMEOUTS[name]


def run_group(name, spec, diagnose):
    if spec == "skipped":
        return {"name": name, "results": [], "skipped": True}
    if spec == "guard":
        if not shutil.which("systemctl"):
            return {"name": name, "results": [{"rc": 0, "out": "no systemctl on this host: outside guard not applicable", "s": 0}]}
        st = run(["systemctl", "--user", "is-active", "nostromo-outside-guard.timer"], 20)
        res = [st]
        if st["out"].strip().splitlines()[:1] != ["active"]:
            res.append(run(["bash", str(bin_dir() / "nostromo-outside-guard.sh"), "--install"], timeout_for("guard")))
        return {"name": name, "results": res}
    res = []
    for argv in spec:
        per = timeout_for(name) if len(spec) == 1 else max(1, timeout_for(name) // len(spec))
        res.append(run(argv, per))
    return {"name": name, "results": res}


def _json(out):
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if line.startswith(("{", "[")):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def summarize(g) -> list:
    n, rs = g["name"], g["results"]
    if g.get("skipped"):
        return [f"{n}: skipped (--diagnose)"]
    last = rs[-1] if rs else {"rc": "none", "out": ""}
    rc_bad = any(r["rc"] not in (0,) for r in rs)
    if n == "disk":
        out = last["out"].splitlines()
        # "/var/tmp cargo target": reclaim-disk-misses-var-tmp-targets (report-only rows and the /proc check).
        act = [l for l in out if re.search(r"RECOVER|ELSEWHERE|cleaned:|tmutil|every target/ is in use|/var/tmp cargo target", l)]
        warn = [l for l in out if "WARN" in l or "NOTE" in l]
        state = ("ACTION: note it in chat; re-nudge any lane that was building on a cleaned clone" if act
                 else "warn" if warn else "ok")
        return ([f"disk: {state} ({last['s']}s)" + ("" if last["rc"] == 0 else f" rc={last['rc']}")]
                + [f"  {h[:200]}" for h in (act + warn)[:6]])
    if n == "reap":
        out = last["out"].splitlines()
        tail = next((l for l in reversed(out) if l.startswith("reap-rust-analyzer:")), "")
        m = re.search(r"killed=(\d+)", tail)
        killed = int(m.group(1)) if m else None
        hits = [l for l in out if l.startswith("reap: ")]
        if killed == 0:
            return ["reap: nothing reaped"]
        return ([f"reap: killed={killed if killed is not None else '?'} (note it in chat)"
                 + ("" if last["rc"] == 0 else f" rc={last['rc']}")] + [f"  {h[:160]}" for h in hits[:4]])
    if n == "guard":
        return [f"outside guard: {rs[0]['out'].strip().splitlines()[0] if rs and rs[0]['out'].strip() else '?'}"
                + (f"; install rc={rs[1]['rc']}" if len(rs) > 1 else "")]
    if n == "usage":
        lines = []
        if len(rs) == 2:
            sync = rs[0]
            hits = [l for l in sync["out"].splitlines()
                    if re.match(r"(sync: )?failover:", l) or "new account(s) lent" in l]
            lines += [f"  {h[:200]}" for h in hits] + ([f"  account sync rc={sync['rc']} (note only)"] if sync["rc"] != 0 else [])
        u = _json(last["out"])
        if not u:
            return [f"usage: UNMEASURED this tick (rc={last['rc']})"] + lines
        if u.get("budget_pressure") is None and not u.get("accounts"):
            why = "; ".join(re.sub(r"^usage UNMEASURED this tick:\s*", "", str(r))
                            for r in (u.get("reasons") or []))[:200] or f"rc={last['rc']}"
            return [f"usage: UNMEASURED this tick — {why}"] + lines
        accts = u.get("accounts") or []
        act = next((a for a in accts if a.get("active")), None)
        age = lambda a: a.get("measured_age_min") if isinstance(a.get("measured_age_min"), (int, float)) else None  # noqa: E731
        bo = lambda a: a.get("backoff_429") is True  # noqa: E731  (nostromo-usage.py: a live 429 back-off, #982)
        fmt = lambda a: (f"{a.get('email')} 5h {a.get('five_hour_pct')}%"  # noqa: E731
                         + (f" ({a['delta_5h_pct']:+g})" if isinstance(a.get("delta_5h_pct"), (int, float)) else "")
                         + f" wk {a.get('seven_day_pct')}%"
                         + (f" cap in {a['projected_5h_cap_in_min']}m" if a.get("projected_5h_cap_in_min") is not None else "")
                         + (f" swap in {a['projected_swap_in_min']}m" if a.get("projected_swap_in_min") is not None else "")
                         + (f" measured {age(a):g}m ago" if age(a) is not None else "" if bo(a) else " never measured")
                         + (f" unmeasured: 429 back-off until {a.get('rate_limited_until_local')}" if bo(a) else "")
                         + (" STALE" if a.get("stale") else "") + (" UNUSABLE" if a.get("unusable") else ""))
        wr = u.get("weekly_runway") or {}
        head = (f"usage: pressure={u.get('budget_pressure')} active {fmt(act) if act else 'NONE'}"
                + (f" · weekly runway {wr.get('runway_h')}h vs reset in {wr.get('hours_to_next_weekly_reset')}h" if wr else ""))
        res = [head] + lines
        # The poller is FROZEN when the active account's reading (or every account's) is older than 30 min or
        # was never taken: the numbers above are then history, and the cap gates must not trust them.
        # An account in a 429 back-off is the broker waiting out Retry-After, which no restart fixes
        # (usage-429-prelude-display; the outside guard's bounces of 3, 12 and 13 Oct): it is unmeasured,
        # never FROZEN, and a fresh 429 on any account proves the poller ran, so "every account" is not frozen.
        old = lambda a: (age(a) is None or age(a) > FROZEN_MIN) and not bo(a)  # noqa: E731
        if act is not None and bo(act) and (age(act) is None or age(act) > FROZEN_MIN):
            res.insert(1, f"  usage UNMEASURED: active {act.get('email')} in a 429 back-off until "
                          f"{act.get('rate_limited_until_local')} (Retry-After {act.get('retry_after_secs')}s); "
                          "the broker re-polls it itself, no restart (a restart cannot fix a 429); cap gates skip its numbers")
        elif (act is not None and old(act)) or (accts and all(old(a) for a in accts)):
            res.insert(1, f"  usage poller FROZEN: active reading "
                          f"{'never taken' if act is None or age(act) is None else str(age(act)) + 'm old'}"
                          f"{', every account older than ' + str(FROZEN_MIN) + 'm' if accts and all(old(a) for a in accts) else ''}"
                          " — tell the operator PRIORITY ONE: bin/nostromo-broker-restart-nobuild.sh, on their GO")
        res += [f"  reserve {fmt(a)}" for a in accts if not a.get("active")][:4]
        res += [f"  reason: {r}" for r in (u.get("reasons") or [])[:3]]
        return res
    if n == "floor":
        f = _json(last["out"])
        if not f:
            return [f"floor: DID NOT REPORT (rc={last['rc']}) — run `python3 bin/nostromo-floor.py` and read it"]
        cached = [f"{s} {g.get('age_min')}m" for s, g in (f.get("gates") or {}).items() if g.get("cached")]
        ne = f.get("new_escalations") if isinstance(f.get("new_escalations"), dict) else {}
        crit = [r for r in ne.get("rows") or [] if str(r.get("severity")).lower() == "critical"]
        res = [f"floor ({f.get('mode')}): {f.get('close_or_block')}"
               + (f" {', '.join(f.get('attention'))}" if f.get("attention") else "") + f" [{f.get('duration_s')}s"
               + (f"; cached {', '.join(cached)}" if cached else "") + "]"
               + (f" · {f.get('claims_waived')} claim(s) WAIVED, not re-run" if f.get("claims_waived") else "")
               + (f" · {f.get('claims_refuted')} merged green claim(s) REFUTED" if f.get("claims_refuted") else "")]
        if ne.get("error"):
            res.append(f"  new escalations: UNREAD ({str(ne.get('error'))[:120]})")
        elif ne.get("rows"):
            res.append(f"  new escalations since the last floor run: {len(ne['rows'])}: "
                       + ", ".join(str(r.get("id")) for r in ne["rows"][:12]))
        for s, g in (f.get("gates") or {}).items():
            if g.get("verdict") not in ("PASS", "VACUOUS"):
                res.append(f"  {s}: {g.get('verdict')} — {str(g.get('line'))[:170]}")
        res += [f"  NEW CRITICAL, tell the operator: {r.get('id')}: {str(r.get('reason'))[:150]}" for r in crit]
        sv = f.get("served_version") or {}
        if sv.get("changed"):
            res.append(f"  SERVED VERSION CHANGED {sv.get('previous')} -> {sv.get('served')}: tell the operator")
        return res
    if n == "lanes":
        out = last["out"].strip().splitlines()
        if last["rc"] != 0:
            return [f"lane reports: COULD-NOT-LOOK (rc={last['rc']}): {(out or [''])[0][:160]}"]
        summ = next((l for l in out if l.startswith("lane-reports:")), "")
        m = re.search(r"lane-reports: (\d+) (?:unread )?report", summ)
        total = int(m.group(1)) if m else None
        path = next((mm.group(0) for l in out for mm in [re.search(r"/\S*lane-reports-\S+\.txt", l)] if mm), None)
        if total == 0:
            return ["lane reports: none new"]
        if path:
            return ([f"lane reports: {total} new — Read {path} in full before acting (cursor already advanced)"]
                    + [f"  {l.strip()[:120]}" for l in out if l.startswith("  ")][:10])
        return [f"lane reports: {total} unread (diagnose run: cursor NOT advanced) — see {reports_dir() / 'tick-prelude' / 'lanes.out'}"]
    if n == "mainci":
        m = _json(last["out"])
        if not m:
            return [f"main CI: UNREAD this tick (rc={last['rc']})"]
        if m.get("error") or not m.get("repos"):
            return [f"main CI: UNREAD this tick — {m.get('error') or 'no repository read'}; never report main as green"]
        # A newest run still in progress is never green; one with a failed job is in `red` already
        # (prelude-main-ci-cache-green-over-failed-nightly).
        ip = m.get("in_progress") or []
        res = [f"main CI ({'cached ' + str(m.get('cached_age_min')) + 'm' if 'cached_age_min' in m else 'fresh'}): "
               + (f"{len(m.get('red') or [])} red" if m.get("red")
                  else "no red among the runs read" if m.get("unread") or ip else "newest main runs green")
               + (f", {len(ip)} in progress (not green yet)" if ip else "")
               + (f", {len(m.get('unread') or [])} UNREAD/stale (not green)" if m.get("unread") else "")]
        for r in m.get("red") or []:
            verdict = (f"failing (in progress; failed: {', '.join(map(str, (r.get('failed_jobs') or [])[:4]))})"
                       if r.get("in_progress") else r.get("conclusion"))
            res.append(f"  RED {r.get('repo')} {r.get('name')} run {r.get('run_id')} {verdict}"
                       + ("" if r.get("filed") else f" UNFILED -> file tick-main-ci-{r.get('run_id')} (outage)"))
        res += [f"  IN PROGRESS {r.get('repo')} {r.get('name')} run {r.get('run_id')} {r.get('status')}"
                + (f" ({r.get('jobs_error')})" if r.get("jobs_error") else "") for r in ip[:4]]
        res += [f"  UNREAD {u}" for u in (m.get("unread") or [])[:4]]
        return res
    if n == "snapshot":
        return (last["out"].strip().splitlines() or [f"snapshot: no output (rc={last['rc']})"])[:40]
    if n == "plan":
        p = _json(rs[0]["out"]) if rs else None
        bl = _json(rs[1]["out"]) if len(rs) > 1 else None
        return [f"plan: {(p or {}).get('plan_state') or 'NONE'} · harness freeze {'ON' if (p or {}).get('frozen') else 'OFF'}"
                + (f" · harness backlog {len(bl)} open" if isinstance(bl, list) else "")]
    return [f"{n}: rc={last['rc']}" + (" (FAILED)" if rc_bad else "")]


ORDER = ("plan", "snapshot", "floor", "usage", "mainci", "lanes", "disk", "reap", "guard")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--diagnose", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    spec = steps(a.diagnose)
    if a.only:
        keep = {x.strip() for x in a.only.split(",") if x.strip()}
        spec = {k: v for k, v in spec.items() if k in keep}
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(spec))) as pool:
        groups = dict(zip(spec, pool.map(lambda kv: run_group(kv[0], kv[1], a.diagnose), spec.items())))
    total = round(time.monotonic() - t0, 1)
    outdir = reports_dir() / "tick-prelude"
    try:
        outdir.mkdir(parents=True, exist_ok=True)
        for n, g in groups.items():
            (outdir / f"{n}.out").write_text("\n\n".join(r["out"] for r in g["results"]))
    except OSError:
        pass
    lines = [f"PRELUDE {datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()} "
             f"({total}s{', diagnose' if a.diagnose else ''}) — full outputs in {outdir}/"]
    for n in ORDER:
        if n in groups:
            try:
                lines += summarize(groups[n])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"{n}: summary failed ({type(exc).__name__}: {exc}) — read {outdir}/{n}.out")
    summary = {"ts": datetime.datetime.now().astimezone().isoformat(), "duration_s": total, "diagnose": a.diagnose,
               "steps": {n: {"rc": [r["rc"] for r in g["results"]], "s": [r["s"] for r in g["results"]],
                             "skipped": bool(g.get("skipped"))} for n, g in groups.items()},
               "lines": lines}
    try:
        (reports_dir() / "tick-prelude.json").write_text(json.dumps(summary))
    except OSError:
        pass
    print(json.dumps(summary) if a.json else "\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
