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
  snapshot  nostromo-tick-snapshot.py            (per-pane facts + suggested category; JSON to tick-prelude/snapshot.json)
  plan      nostromo-plan-state.py --json ; nostromo-harness-backlog.py list --open --json
  xo        nostromo-tick-write.py --check-xo    (am I the XO, my pinned address, the Slack cursors)
  slack     GET /slack/raw for the ask, plan and inform channels since their cursors (read-only; cursors never move
            here): the operator's new messages printed in full, the ask poll merged into the corpus
            (slack-corpus-merge.py, not on --diagnose)
After the steps, with `usage`: one line per remote-hands lane (alive? on the box's ACTIVE account?), from box files only.
Then one QUIET=yes/no line: tick.md's quiet tick (every lane busy/queued at high confidence or skipped, no
lane-report item, no operator message, nothing for the operator), short of poll_answers(), an MCP call.
A lane-report file of at most LANE_INLINE_MAX bytes is printed inline, whole, saving the Read turn.

Usage:  nostromo-tick-prelude.py [--diagnose] [--only a,b] [--json]
  --diagnose  a hand-run for diagnosis: skips the side-effecting steps (disk, reap, guard install,
              account sync) and reads lane reports WITHOUT acking them.
Outputs: reports/orchestrator/tick-prelude/<step>.out (full text), tick-prelude.json (summary).
Env: NOSTROMO_PRELUDE_BIN (script dir; tests point it at stubs), NOSTROMO_REPORTS_DIR,
     NOSTROMO_PRELUDE_TIMEOUTS (JSON per-step timeout override, seconds), NOSTROMO_PRELUDE_SLACK_JSON (a file of
     {channel: /slack/raw payload} used instead of the broker; tests), NOSTROMO_FLEET_CHANNELS.
Exit 0 always: a failed step is reported, never raised (DIRECTIVE #1 — the tick must go on).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import concurrent.futures
import datetime
import getpass
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request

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
                 [PY, str(b / "nostromo-harness-backlog.py"), "list", "--open", "--json"],
                 [PY, str(b / "nostromo-harness-news.py"), "pending", "--json"]],
        "xo": [[PY, str(b / "nostromo-tick-write.py"), "--check-xo"]],
        "tokens": [[PY, str(b / "nostromo-token-kpi.py"), "tripwire"]],
        "slack": "slack",
    }
    s["snapshot"][0] += ["--write-json", str(reports_dir() / "tick-prelude" / "snapshot.json")]
    if diagnose:
        for k in ("disk", "reap", "guard"):
            s[k] = "skipped"
        s["usage"] = [s["usage"][1]]
    return s


TIMEOUTS = {"disk": 300, "reap": 120, "guard": 60, "usage": 240, "floor": 480, "lanes": 120, "mainci": 240,
            "snapshot": 120, "plan": 30, "xo": 20, "slack": 40, "tokens": 90}
LANE_INLINE_MAX = 8000   # bytes: a lane-report file this small is printed whole in the prelude, never in part
SLACK_TEXT_MAX = 2000    # chars of one operator message printed; the whole payload is in tick-prelude/slack.out
FROZEN_MIN = 30   # a usage reading older than this means the broker's poller has stopped (tick.md Step 0)


def stale_reading_min() -> float:
    """Minutes after which one account's usage reading is STALE: two broker poll intervals. The interval is the
    broker's own (broker/src/usage.rs UsageConfig: NOSTROMO_USAGE_POLL_SECS over usage-config.json's
    usage_poll_interval_secs, default 180 s, floor 10 s), so a reading that missed two polls is not current."""
    secs = None
    try:
        cfg = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")) / "usage-config.json"
        secs = int(json.loads(cfg.read_text()).get("usage_poll_interval_secs"))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        secs = int(os.environ["NOSTROMO_USAGE_POLL_SECS"])
    except (KeyError, ValueError):
        pass
    return 2 * max(10, secs or 180) / 60.0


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
    if spec == "slack":
        t0 = time.monotonic()
        out = slack_fetch(diagnose)
        return {"name": name, "results": [{"rc": 0, "out": json.dumps(out), "s": round(time.monotonic() - t0, 1)}]}
    res = []
    for argv in spec:
        per = timeout_for(name) if len(spec) == 1 else max(1, timeout_for(name) // len(spec))
        res.append(run(argv, per))
    return {"name": name, "results": res}


def slack_fetch(diagnose):
    """{kind: {channel, since, ok, error, latest_ts, operator: [{ts, text}]}} for the ask, plan and inform channels (operator
    replies to -inform posts, standing order 7 Nov; prelude-no-inform-poll): GET
    /slack/raw (the broker's slack_poll history) since each cursor in reports/orchestrator/slack-<kind>-cursor.json.
    Read-only: the cursors move only in the Step 8 write. No cursor, no fetch (tick.md: seed it to now). The ask
    payload is merged into the operator corpus through slack-corpus-merge.py's stdin, except on --diagnose."""
    fleet = os.environ.get("NOSTROMO_FLEET_CHANNELS") == "1"
    fx = os.environ.get("NOSTROMO_PRELUDE_SLACK_JSON")
    base = (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")
    try:
        tok = (pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")) / "token") \
            .read_text().strip()
    except OSError:
        tok = ""
    out = {}
    for kind in ("ask", "plan", "inform"):
        ch = f"nostromo-fleet-{kind}" if fleet else f"nostromo-{getpass.getuser()}-{kind}"
        rec = {"channel": ch, "since": None, "ok": False, "error": None, "latest_ts": None, "operator": []}
        out[kind] = rec
        try:
            rec["since"] = json.loads((reports_dir() / f"slack-{kind}-cursor.json").read_text()).get("since_ts")
        except (OSError, ValueError, AttributeError):
            pass
        if not rec["since"]:
            rec["error"] = "no cursor (seed it to now in the Step 8 write)"
            continue
        try:
            if fx:
                payload = json.loads(pathlib.Path(fx).read_text()).get(ch) or {}
            else:
                req = urllib.request.Request(f"{base}/slack/raw?channel={urllib.parse.quote(ch)}"
                                             f"&since={urllib.parse.quote(str(rec['since']))}",
                                             headers={"Authorization": f"Bearer {tok}", "Host": "127.0.0.1"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    payload = json.loads(r.read().decode())
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"[:160]
            continue
        if not payload.get("ok", True) or payload.get("error"):
            rec["error"] = str(payload.get("error") or "ok:false")[:160]
            continue
        rec["ok"], rec["latest_ts"] = True, payload.get("latest_ts")
        for m in payload.get("messages") or []:
            text = (m.get("text") or "").strip()
            if (m.get("author_kind") == "user" and m.get("is_operator") is True and text
                    and not text.startswith(("🛰️", ":satellite:"))):
                rec["operator"].append({"ts": m.get("ts"), "text": text})
        # panel-inform-extractor: the operator also rules in replies on -inform, and the intent check reads only this
        # corpus. From -inform only the operator messages kept above go in (never the tick's own mirror posts); the
        # ask payload goes in whole, as before.
        if not diagnose and (kind == "ask" or (kind == "inform" and rec["operator"])):
            body = payload if kind == "ask" else {"messages": rec["operator"]}
            got = run_stdin([PY, str(bin_dir() / "slack-corpus-merge.py")], json.dumps(body), 20)
            rec["corpus"] = (got.strip().splitlines() or ["?"])[-1][:160]
    return out


def run_stdin(argv, data, timeout):
    try:
        p = subprocess.run(argv, input=data, capture_output=True, text=True, timeout=timeout, cwd=str(REPO))
        return p.stdout or p.stderr
    except Exception as exc:  # noqa: BLE001
        return f"corpus merge failed: {type(exc).__name__}: {exc}"


def quiet_verdict(groups, lines):
    """tick.md's quiet tick, from this prelude's facts: every lane busy_progressing/queued_on_lock at high confidence
    or skipped, no lane-report item, no new operator message, and nothing for the operator (a new critical, a changed
    served version, usage pressure/frozen/failover, a disk ACTION, an unfiled red main run). poll_answers() is an MCP
    call the prelude cannot make, so it still decides."""
    # The token tripwire's "cost:" lines quote subagent descriptions; they never feed the verdict (advisory).
    why, text = [], "\n".join(ln for ln in lines if not ln.startswith("cost:"))
    if "snapshot" in groups:
        try:
            doc = json.loads((reports_dir() / "tick-prelude" / "snapshot.json").read_text())
            if doc.get("ts", "") < datetime.datetime.fromtimestamp(START).astimezone().isoformat()[:19]:
                raise ValueError("stale")
            for p in doc.get("panes") or []:
                sg = p.get("suggested") or {}
                if sg.get("category") is None:
                    continue
                if not (sg.get("category") in ("busy_progressing", "queued_on_lock") and sg.get("confidence") == "high"):
                    why.append(f"{p.get('label')} {sg.get('category')}/{sg.get('confidence')}")
        except (OSError, ValueError, TypeError):
            why.append("snapshot JSON unread")
    else:
        why.append("no snapshot")
    if "lanes" not in groups or not re.search(r"^lane reports: none new$", text, re.M):
        why.append("lane reports to act on" if "lanes" in groups else "lane reports not read")
    for kind, rec in ((json.loads(groups["slack"]["results"][0]["out"]) if "slack" in groups else {}) or {}).items():
        if rec.get("operator"):
            why.append(f"{len(rec['operator'])} operator message(s) in {kind}")
        elif not rec.get("ok"):
            why.append(f"slack {kind} unread")
    why += [f"{g} not run" for g in ("slack", "floor", "usage", "mainci") if g not in groups]
    for pat, w in (("NEW CRITICAL", "a new critical"), ("SERVED VERSION CHANGED", "served version changed"),
                   ("usage poller FROZEN", "usage poller frozen"), ("pressure=True", "usage pressure"),
                   ("\n  failover:", "a failover line"), ("new account(s) lent", "an account lent"),
                   ("disk: ACTION", "disk ACTION"), ("UNFILED", "an unfiled red main run"),
                   ("\ntip check RED", "the train tip check is red"),
                   ("floor: DID NOT REPORT", "the floor did not report"), ("xo: NO", "not the XO"),
                   (": DOES NOT FOLLOW", "a remote lane off the box's account"), (": DEAD", "a dead remote lane"),
                   (": UNKNOWN —", "a remote lane's account unknown"),
                   ("remote lanes: NOT CHECKED", "remote lanes not checked")):
        if pat in "\n" + text:
            why.append(w)
    if why:
        return f"QUIET=no ({'; '.join(why[:12])})"
    return "QUIET=yes (every lane busy/queued at high or skipped, no lane report, no operator message, nothing for " \
           "the operator) — unless poll_answers() returns an answer"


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
    if n == "tokens":
        # Advisory (nostromo-token-kpi.py tripwire): at most two lines, never part of the QUIET verdict.
        got = [ln for ln in last["out"].splitlines() if ln.startswith("cost:")][:2]
        return got if (got and not rc_bad) else [f"cost: tripwire did not report (rc {last['rc']}) — tokens.out"]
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
        # The operator's no-poll list (10 Dec 2026): an operator-chosen pause, never FROZEN, never a restart.
        np = lambda a: a.get("nopoll") is True  # noqa: E731
        np_words = lambda a: (f"until {a.get('nopoll_until') or 'removed'}"  # noqa: E731
                              + (f", {a['nopoll_reason']}" if a.get("nopoll_reason") else ""))
        left = lambda a: (f"{int(a['rate_limited_remaining_s']) // 60}m {int(a['rate_limited_remaining_s']) % 60}s left"  # noqa: E731
                          if isinstance(a.get("rate_limited_remaining_s"), (int, float)) and a["rate_limited_remaining_s"] > 0
                          else "stamp passed; the broker's next poll re-asks")
        # panelwf31bd0d:C0: "operator5 5h 58.0% (+9) ... measured 6.8m ago unmeasured: 429 back-off" (07:47, 5 Nov)
        # was reported as a current 58 % while the account burned on to its cap. A reading the broker could not
        # refresh (a 429 back-off, a broker state other than fresh) or older than two poll intervals is STALE: its
        # real state is unknown, and the line leads with that, never with the old percentage.
        stale_min = stale_reading_min()

        def stale_why(a):
            w = ["429 back-off"] if bo(a) else []
            if a.get("state") not in (None, "fresh") and not bo(a):
                w.append(f"broker state {a.get('state')}")
            if age(a) is None:
                w += [] if bo(a) else ["never measured"]
            elif age(a) > stale_min:
                w.append(f"older than two poll intervals ({stale_min:g}m)")
            return w or (["flagged stale by nostromo-usage"] if a.get("stale") else [])

        def fmt(a):
            why = stale_why(a)
            when = f"measured {age(a):g}m ago" if age(a) is not None else ""
            if np(a):
                return (f"{a.get('email')} paused (no-poll) {np_words(a)}; last reading 5h "
                        f"{a.get('five_hour_pct')}% wk {a.get('seven_day_pct')}%"
                        + (f" {when}" if when else " never taken")
                        + (" UNUSABLE" if a.get("unusable") else ""))
            if why:
                h5 = ("5h STALE, real state unknown ("
                      + (f"last reading {a.get('five_hour_pct')}% {when}; " if when else "") + f"{', '.join(why)})")
            else:
                h5 = (f"5h {a.get('five_hour_pct')}%"
                      + (f" ({a['delta_5h_pct']:+g})" if isinstance(a.get("delta_5h_pct"), (int, float)) else "")
                      + f" {when}")
            return (f"{a.get('email')} {h5} wk {a.get('seven_day_pct')}%"
                    + (f" cap in {a['projected_5h_cap_in_min']}m" if a.get("projected_5h_cap_in_min") is not None else "")
                    + (f" swap in {a['projected_swap_in_min']}m" if a.get("projected_swap_in_min") is not None else "")
                    + (f" unmeasured: 429 back-off until {a.get('rate_limited_until_local')} ({left(a)})" if bo(a) else "")
                    + (" UNUSABLE" if a.get("unusable") else ""))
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
        a_src = lambda a: a.get("usage_source")  # noqa: E731
        # A no-poll account is neither the frozen active reading nor part of "every account". Nor is an
        # account on its long-lived token (operator, 23 Dec 2026): the poller cannot read it at all.
        ll = lambda a: a.get("usage_unmeasurable") is True  # noqa: E731
        polled = [a for a in accts if not np(a) and not ll(a)]
        if act is not None and ll(act):
            res.insert(1, f"  usage: active {act.get('email')} runs on its long-lived token: "
                          + ("weekly from its own turns" if a_src(act) == "stream" else "usage unknown")
                          + " (the poller cannot read it; not FROZEN, no restart)")
        elif act is not None and np(act):
            res.insert(1, f"  usage PAUSED: active {act.get('email')} is on the operator's no-poll list "
                          f"{np_words(act)} (not FROZEN, no restart; bin/nostromo-usage-nopoll.py remove "
                          f"{act.get('email')} to resume); cap gates skip its numbers")
        elif act is not None and bo(act) and (age(act) is None or age(act) > FROZEN_MIN):
            res.insert(1, f"  usage UNMEASURED: active {act.get('email')} in a 429 back-off until "
                          f"{act.get('rate_limited_until_local')} ({left(act)}; Retry-After {act.get('retry_after_secs')}s); "
                          "the broker re-polls it itself, no restart (a restart cannot fix a 429); cap gates skip its numbers")
        elif (act is not None and old(act)) or (polled and all(old(a) for a in polled)):
            res.insert(1, f"  usage poller FROZEN: active reading "
                          f"{'never taken' if act is None or age(act) is None else str(age(act)) + 'm old'}"
                          f"{', every account older than ' + str(FROZEN_MIN) + 'm' if polled and all(old(a) for a in polled) else ''}"
                          " — tell the operator PRIORITY ONE: bin/nostromo-broker-restart-nobuild.sh, on their GO")
        # Every reserve, with a count (tick-prelude-reserve-slice-4: a [:4] cut with no count hid 3 of 7 reserves
        # and the XO reported "all four reserves" as the whole failover picture).
        spare = [a for a in accts if not a.get("active")]
        if spare:
            res.append(f"  reserves: {len(spare)} ({sum(1 for a in spare if not a.get('unusable'))} usable)")
        res += [f"  reserve {fmt(a)}" for a in spare]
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
               + (f" {', '.join(f.get('attention'))}" if f.get("attention") else "")
               + (f" (info gates failing: {', '.join(f.get('info_failing'))})" if f.get("info_failing") else "")
               + f" [{f.get('duration_s')}s"
               + (f"; cached {', '.join(cached)}" if cached else "") + "]"
               + (f" · {f.get('claims_waived')} claim(s) WAIVED, not re-run" if f.get("claims_waived") else "")
               + (f" · {f.get('claims_refuted')} merged green claim(s) REFUTED" if f.get("claims_refuted") else "")]
        if ne.get("error"):
            res.append(f"  new escalations: UNREAD ({str(ne.get('error'))[:120]})")
        elif ne.get("rows"):
            res.append(f"  new escalations since the last floor run: {len(ne['rows'])}: "
                       + ", ".join(str(r.get("id")) for r in ne["rows"][:12]))
        for s, g in (f.get("gates") or {}).items():
            if g.get("verdict") not in ("PASS", "VACUOUS", "SKIP"):   # SKIP: PROCESS: pilot turned it off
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
            # A short file is printed here WHOLE (never in part: a cut could hide a report) and saves the Read turn.
            try:
                body = pathlib.Path(path).read_text(errors="replace")
            except OSError:
                body = None
            if body is not None and len(body.encode()) <= LANE_INLINE_MAX:
                return ([f"lane reports: {total} new — the whole file {path} follows inline (cursor already advanced):"]
                        + [f"  | {l}" for l in body.rstrip("\n").splitlines()] + ["  | (end of lane reports)"])
            return ([f"lane reports: {total} new — Read {path} in full before acting (cursor already advanced)"]
                    + [f"  {l.strip()[:120]}" for l in out if l.startswith("  ")][:10])
        return [f"lane reports: {total} unread (diagnose run: cursor NOT advanced) — see {reports_dir() / 'tick-prelude' / 'lanes.out'}"]
    if n == "mainci":
        m = _json(last["out"])
        if not m:
            return [f"main CI: UNREAD this tick (rc={last['rc']})"]
        # GitHub's GraphQL budget, read by nostromo-main-ci.py from the GraphQL endpoint itself every tick (never
        # cached): at zero every gh pr call on the box fails, the build train's signer and merge loop included.
        budget = [f"  {m['gh_budget_line']}"] if isinstance(m.get("gh_budget_line"), str) else []
        if m.get("error") or not m.get("repos"):
            return [f"main CI: UNREAD this tick — {m.get('error') or 'no repository read'}; never report main as green"] + budget
        # A newest run still in progress is never green; one with a failed job is in `red` already
        # (prelude-main-ci-cache-green-over-failed-nightly).
        ip = m.get("in_progress") or []
        # A repo with no workflow run on main has no CI to be green (panelwf8fa802:M9, panelwfa722de:M5: samplecluster's
        # mainci.out read "workflows": [] while this printed "newest main runs green"); its gate is the build train.
        rres = m.get("results") or []
        none = [str(r.get("repo")) for r in rres if not r.get("error") and not r.get("workflows")
                and not r.get("unread_workflows")]
        # A branch the plan's CI_BRANCHES line names is judged like main (nostromo-main-ci.py); one no run was read
        # on has nothing to be green.
        norun = m.get("no_runs") or []
        named = [b for b in (m.get("branches") or []) if b != "main" and b not in norun]
        btag = lambda r: "" if (r.get("branch") or "main") == "main" else f" [{r.get('branch')}]"  # noqa: E731
        verdict = (f"{len(m.get('red') or [])} red" if m.get("red")
                   else "no red among the runs read" if m.get("unread") or ip
                   else None if rres and len(none) == len(rres)
                   else ("newest runs green on main, " + ", ".join(named) if named else "newest main runs green")
                   + (" on the repos that have CI" if none else ""))
        res = [f"main CI ({'cached ' + str(m.get('cached_age_min')) + 'm' if 'cached_age_min' in m else 'fresh'}): "
               + (verdict or "no CI")
               + (f", {len(ip)} in progress (not green yet)" if ip else "")
               + (f", {len(m.get('unread') or [])} UNREAD/stale (not green)" if m.get("unread") else "")
               + (f"; no run read on {', '.join(norun)} (not green)" if norun else "")
               + (f"; {', '.join(none)} has no CI workflow runs on main: not green, the build train is the gate"
                  if none else "")]
        for r in m.get("red") or []:
            verdict = (f"failing (in progress; failed: {', '.join(map(str, (r.get('failed_jobs') or [])[:4]))})"
                       if r.get("in_progress") else r.get("conclusion"))
            res.append(f"  RED {r.get('repo')} {r.get('name')}{btag(r)} run {r.get('run_id')} {verdict}"
                       + ("" if r.get("filed") else f" UNFILED -> file tick-main-ci-{r.get('run_id')} (outage)"))
        res += [f"  IN PROGRESS {r.get('repo')} {r.get('name')}{btag(r)} run {r.get('run_id')} {r.get('status')}"
                + (f" ({r.get('jobs_error')})" if r.get("jobs_error") else "") for r in ip[:4]]
        res += [f"  UNREAD {u}" for u in (m.get("unread") or [])[:4]]
        return res + budget
    if n == "xo":
        return [l for l in last["out"].strip().splitlines() if l.startswith(("xo:", "slack cursors:", "previous XO queue"))][:3] \
            or [f"xo: CHECK FAILED (rc={last['rc']}): {last['out'].strip()[:160]}"]
    if n == "slack":
        d = _json(last["out"]) or {}
        res = ["slack: " + " · ".join(
            f"{k} " + (f"{len(r['operator'])} new operator message(s) since {r['since']} (latest_ts {r.get('latest_ts') or 'none newer'})"
                       if r.get("ok") else f"UNREAD ({r.get('error')})")
            for k, r in d.items()) + " — the cursors move only in the Step 8 write"]
        for k, r in d.items():
            res += [f"  OPERATOR {k} {m['ts']}: {m['text'][:SLACK_TEXT_MAX]}"
                    + (" [cut; full text in tick-prelude/slack.out]" if len(m["text"]) > SLACK_TEXT_MAX else "")
                    for m in r.get("operator") or []]
            if r.get("corpus"):
                res.append(f"  {k} corpus: {r['corpus']} (Step 8 needs no slack_raw for it)")
        return res
    if n == "snapshot":
        return (last["out"].strip().splitlines() or [f"snapshot: no output (rc={last['rc']})"])[:40]
    if n == "plan":
        p = _json(rs[0]["out"]) if rs else None
        bl = _json(rs[1]["out"]) if len(rs) > 1 else None
        # The open TOTAL, with any since-count labelled as one: a status once said "Backlog: 1 open", a --since count,
        # while 89 were open (panelwfc8678e:M4).
        recent = None
        if isinstance(bl, list):
            cut = datetime.datetime.now().astimezone() - datetime.timedelta(hours=24)
            recent = 0
            for i in bl:
                try:
                    ft = datetime.datetime.fromisoformat(str((i or {}).get("first_ts")))
                    recent += (ft if ft.tzinfo else ft.astimezone()) >= cut
                except (ValueError, TypeError, AttributeError):
                    pass
        return [f"plan: {(p or {}).get('plan_state') or 'NONE'} · harness freeze {'ON' if (p or {}).get('frozen') else 'OFF'}"
                + (" · PROCESS: pilot (pilot rules, tick.md)" if (p or {}).get("process") == "pilot" else "")
                + (f" · harness backlog {len(bl)} open in total ({recent} of them first filed in the last 24 h)"
                   if isinstance(bl, list) else "")] + _news_line(rs)
    return [f"{n}: rc={last['rc']}" + (" (FAILED)" if rc_bad else "")]


def _news_line(rs):
    """The operator's pending policy orders (bin/nostromo-harness-news.py): one reminder line, or nothing."""
    news = _json(rs[2]["out"]) if len(rs) > 2 else None
    if not isinstance(news, list) or not news:
        return []
    return [f"HARNESS NEWS: {len(news)} operator policy order(s) not applied on this instance "
            f"({', '.join(str(n.get('id')) for n in news)}) — run /harness-news"]


def tip_check_lines():
    """The build train's own verdict on the branch tips: the last line of the log floor-config.json `tip_check_log`
    names (sampleproject: /var/tmp/l9-s89/tipcheck/stale.log, written every 10 min), with its age. The main-CI line reads
    GitHub only and cannot see a tip red (tick-prelude-main-ci-misses-tip-check: main red 17:52Z 14 Dec missed). No
    key, no line."""
    try:
        p = json.loads((reports_dir() / "floor-config.json").read_text()).get("tip_check_log")
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(p, str) or not p.strip():
        return []
    try:
        f = pathlib.Path(p.strip())
        size = f.stat().st_size
        with open(f, "rb") as fh:
            fh.seek(max(0, size - 4096))
            last = fh.read().decode(errors="replace").strip().splitlines()[-1]
        age = round((time.time() - f.stat().st_mtime) / 60)
    except (OSError, IndexError):
        return [f"tip check: UNREAD ({p}) — never report the branch tips as green"]
    red = " RED " in last
    return [f"tip check{' RED' if red else ''} (train, written {age}m ago{', NOT BEING WRITTEN' if age > 30 else ''}): {last[:400]}"]


REMOTE_TREND_TAIL = 8_000_000   # bytes of usage-trend.jsonl read for the box's account history (about 12 days)


def remote_lanes(groups) -> list:
    """One line per remote-hands lane (Documentation/harness/remote-hands.md): is its process alive, and is it on the
    box's ACTIVE Claude account? Only from files this box already has, never SSH: the wrapper's remote-map.conf and
    wrapper.log (each start: time, folder, pid), /proc, usage-trend.jsonl (the account the box was on when the lane
    started: a lane reads its token once, at start) and the XO's remote-vm-accounts.json (whose token the servers'
    files hold). FOLLOWS needs both to name the active account; anything unread is UNKNOWN, never FOLLOWS. A ship with
    no mapped lane prints nothing (remote-token-follow-not-in-prelude, remote-lane-dead-ssh-reads-idle)."""
    home = pathlib.Path(os.environ.get("NOSTROMO_REMOTE_HOME") or os.path.expanduser("~/.local/nostromo-remote"))
    try:
        rows = [ln.split("#", 1)[0].split() for ln in pathlib.Path(
            os.environ.get("NOSTROMO_REMOTE_MAP") or home / "remote-map.conf").read_text().splitlines()]
    except OSError:
        return []
    lanes = [(f[0].rstrip("/"), f[1]) for f in rows if len(f) >= 2]
    if not lanes:
        return []
    ug = groups.get("usage") or {}
    u = (_json(ug["results"][-1]["out"]) if ug.get("results") else None) or {}
    active = u.get("active") if isinstance(u.get("active"), str) else next(
        (a.get("email") for a in u.get("accounts") or [] if a.get("active")), None)
    starts = {}   # folder -> (time, pid) of its newest remote start
    try:
        for ln in pathlib.Path(os.environ.get("NOSTROMO_REMOTE_LOG") or home / "wrapper.log").read_text(
                errors="replace").splitlines():
            m = re.match(r"(\S+) remote\S* host=\S+ cwd=(\S+) pid=(\d+)", ln)
            if m:
                starts[m.group(2)] = (m.group(1), int(m.group(3)))
    except OSError:
        pass
    hist = []     # (time, the box's active account), oldest first
    try:
        with open(reports_dir() / "usage-trend.jsonl", "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - REMOTE_TREND_TAIL))
            for ln in fh.read().decode(errors="replace").splitlines()[1 if size > REMOTE_TREND_TAIL else 0:]:
                try:
                    r = json.loads(ln)
                    hist.append((datetime.datetime.fromisoformat(r["ts"]), next(
                        (a.get("email") for a in r.get("accounts") or [] if a.get("active")), None)))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        pass
    since = None
    for t, e in reversed(hist):
        if e != active:
            break
        since = t
    try:
        rec = json.loads((reports_dir() / "remote-vm-accounts.json").read_text())
    except (OSError, ValueError):
        rec = None
    m = re.search(r"[\w.+-]+@[\w.-]+", str((rec or {}).get("box_active") or ""))
    rec_email = m.group(0) if m else None
    panes = None
    if "snapshot" in groups:
        try:
            panes = {p.get("cwd"): p for p in json.loads(
                (reports_dir() / "tick-prelude" / "snapshot.json").read_text()).get("panes") or []}
        except (OSError, ValueError, AttributeError):
            panes = None
    day = lambda t: t.strftime("%d %b %H:%M")  # noqa: E731
    out, bad = [], 0
    for cwd, host in lanes:
        name, st = cwd.rsplit("/", 1)[-1], starts.get(cwd)
        if panes is not None and cwd not in panes:
            out.append(f"  {name} ({host}): no pane on the broker (not running; nothing to follow)")
            continue
        if not st:
            bad += 1
            out.append(f"  {name} ({host}): UNKNOWN — no remote start in wrapper.log (is it running here? "
                       "readlink ~/.local/bin/claude)")
            continue
        try:
            t0 = datetime.datetime.fromisoformat(st[0])
        except ValueError:
            t0 = None
        alive = None
        if os.path.isdir("/proc"):
            try:
                alive = os.readlink(f"/proc/{st[1]}/cwd") == cwd
            except OSError:
                alive = False
        at = next((e for t, e in reversed(hist) if t0 and t <= t0), None)
        head = f"  {name} ({host}) started {day(t0) if t0 else st[0]}"
        if alive is False:
            bad += 1
            hs = ((panes or {}).get(cwd) or {}).get("headless_state")
            out.append(f"{head}: DEAD — its ssh process (pid {st[1]}) is gone"
                       + (f" while the pane reads {hs}" if hs else "")
                       + "; send_input is accepted and never runs. Respawn it now (pane-ops), with "
                       f"`touch {home}/continue-next/{name}` first")
        elif not active:
            bad += 1
            out.append(f"{head}: UNKNOWN — the box's active account was not measured this tick")
        elif at is None:
            bad += 1
            out.append(f"{head}: UNKNOWN — older than the usage history read; treat as DOES NOT FOLLOW")
        elif at != active:
            bad += 1
            out.append(f"{head}: DOES NOT FOLLOW — it read its token when the box was on {at}")
        elif rec_email != active:
            bad += 1
            out.append(f"{head}: DOES NOT FOLLOW — the record says the server's token file is for "
                       f"{rec_email or 'an account it does not name by email'}")
        else:
            out.append(f"{head}: FOLLOWS {active}")
    res = [f"remote lanes: {len(lanes)} mapped, {bad} need action · box ACTIVE {active or 'UNMEASURED'}"
           + (f" since {day(since)}" if since else "")
           + (f" · server record ({str(rec.get('updated'))[:24]}): {rec_email or str(rec.get('box_active'))[:40]}"
              if isinstance(rec, dict) else " · server record UNREAD (reports/orchestrator/remote-vm-accounts.json)")] + out
    if any("DOES NOT FOLLOW" in ln for ln in out):
        res.append("  DOES NOT FOLLOW → Documentation/harness/remote-hands.md, \"What the XO does, every tick\" steps 2-5: "
                   "run `python3 bin/nostromo-remote-follow.py` now, without asking the operator (it writes the active "
                   "account's token to each server and the record), then restart each lane at its next idle with the "
                   "continue-next marker")
    return res


ORDER = ("xo", "plan", "snapshot", "floor", "usage", "tokens", "mainci", "lanes", "slack", "disk", "reap", "guard")
START = time.time()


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
    lines += tip_check_lines()
    if "usage" in groups:
        try:
            lines += remote_lanes(groups)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"remote lanes: NOT CHECKED ({type(exc).__name__}: {exc}) — do remote-hands.md step 1 by hand")
    try:
        lines.append(quiet_verdict(groups, lines))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"QUIET=no (verdict failed: {type(exc).__name__}: {exc})")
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
