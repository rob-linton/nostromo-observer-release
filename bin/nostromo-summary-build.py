#!/usr/bin/env python3
"""nostromo-summary-build.py — compose the Mission summary from MEASURED sources (escalation panelabae:C2).

The summary used to be hand-maintained between ticks. That carried a 22:52 usage reading into a 01:26
push, left `loops.tick.last_fire` at a tick 30 min old, reported the watchdog as `unknown` with a
record on disk, counted 1 escalation in an hour that had 4, and quoted a hand-written floor string.
This builder reads each field from the record that measures it, every run:

  attention.usage      this tick's prelude measurement (tick-prelude/usage.out, <= 10 min old), else
                       bin/nostromo-usage.py --json run now (never an older reading)
  attention.floor      the newest row of instruments/floor-history.jsonl, verbatim, with a `stale` flag
                       when escalations.jsonl was written after it
  loops.*.last_fire    tick: newest decision row or floor run; super_tick: newest super-tick digest;
                       watchdog: newest memwatch sample ("unknown" only when there is none)
  escalations_1h       escalation rows filed (not close rows) in the hour before generated_at
  attention.main_ci    the red newest-main runs from main-ci.json (tick prelude cache), with its age
  operator_items       every open entry of slack-open-questions.json, plus `xo_note` if given
  plan.*               MASTER_PLAN.md: sha256[:12], PLAN_STATE line, DoD boxes ([x] vs [ ] **DoD-)
  plan.summary         carried from the previous file (super-tick refreshes it hourly)
  workers              the broker's /panes (non-controller), state fields only

Usage: bin/nostromo-summary-build.py [--xo-note TEXT] [--push-out FILE]
Writes reports/orchestrator/harness-summary.json atomically. With --push-out, also writes a trimmed
payload (<= ~2.5 KB, ASCII) for set_harness_summary. Exit 0 on success; a source that cannot be read
is published as unmeasured, never replaced by an older value.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime, glob, hashlib, json, os, re, subprocess, sys, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OR = os.path.join(REPO, "reports", "orchestrator")
NOW = datetime.datetime.now().astimezone().replace(microsecond=0)


def _iso(dt):
    return dt.isoformat() if dt else "unknown"


def _parse(ts):
    try:
        d = datetime.datetime.fromisoformat(str(ts).replace("+1000", "+10:00"))
        return d if d.tzinfo else d.astimezone()
    except Exception:
        return None


def _last_json_line(path):
    try:
        for line in reversed(open(path, errors="ignore").read().splitlines()):
            if line.strip():
                return json.loads(line)
    except Exception:
        return None


def main_ci():
    """attention.main_ci: the newest `main` run of each workflow that is red, from the cache
    bin/nostromo-main-ci.py writes (the tick prelude refreshes it at most every 30 min), with its age.
    An unreadable or failed read is published as such, never as an empty red list."""
    try:
        d = json.load(open(os.path.join(OR, "main-ci.json")))
    except Exception as e:
        return {"read": False, "error": f"main-ci.json unreadable: {e}"}
    age = None
    t = _parse(d.get("ts"))
    if t is not None:
        age = max(0.0, round((NOW - t).total_seconds() / 60, 1))
    red = []
    for res in d.get("results") or []:
        for w in res.get("workflows") or []:
            if (w.get("conclusion") or "") in ("failure", "timed_out", "startup_failure"):
                red.append({"repo": res.get("repo"), "name": w.get("name"), "run_id": w.get("run_id")})
    unread = [r.get("repo") for r in d.get("results") or [] if r.get("error") or r.get("stale")]
    ok = bool(d.get("repos")) and not d.get("error")
    return {"read": ok, "age_min": age, "repos": d.get("repos") or [], "red": red, "unread": unread,
            "error": d.get("error")}


def prelude_usage(max_age_min=10):
    """The usage object THIS tick's prelude measured (tick-prelude/usage.out), when the prelude ran in
    the last `max_age_min` minutes and its usage step succeeded. Re-measuring here would append a
    second usage-trend snapshot minutes after the first and shrink every delta toward zero."""
    try:
        pre = json.load(open(os.path.join(OR, "tick-prelude.json")))
        age = (NOW - _parse(pre["ts"])).total_seconds() / 60
        if age < 0 or age > max_age_min or (pre["steps"].get("usage") or {}).get("rc", [None])[-1] != 0:
            return None
        text = open(os.path.join(OR, "tick-prelude", "usage.out")).read()
        for line in reversed(text.splitlines()):
            if line.strip().startswith("{"):
                u = json.loads(line)
                u.setdefault("source", f"tick prelude, {round(age, 1)} min ago")
                return u
    except Exception:
        return None
    return None


def usage():
    got = prelude_usage()
    if got is not None:
        return got
    try:
        out = subprocess.run([sys.executable, os.path.join(REPO, "bin", "nostromo-usage.py"), "--json"],
                             capture_output=True, text=True, timeout=60)
        return json.loads(out.stdout)
    except Exception as e:
        return {"budget_pressure": None, "reasons": [f"usage UNMEASURED this tick: {e}"]}


def aged_set():
    """The OVERDUE-escalation set as the escalation-aging gate measured it (harness v3: advisory, it no
    longer blocks anything; before v3 this was the CLOSE-OR-BLOCK set). (panelfad1:C7: a status and a
    digest called the set "5, all operator-owned" while the gate reported 19, 14 of them XO-owned).
    Read from the gate's own verdict file, never counted by hand: the count, a split by severity and by
    owner (label "operator", an "opq:" id, or an operator_gated close = the operator's; everything
    else is the XO's to close), and the ids.
    A verdict file older than the last escalation write is flagged stale."""
    vpath = os.path.join(OR, "instruments", "escalation-aging.json")
    esc = os.path.join(OR, "escalations.jsonl")
    try:
        v = json.load(open(vpath))
    except Exception as e:
        return {"count": None, "error": f"escalation-aging verdict unreadable: {e}"}
    sev, label, op_gated = {}, {}, set()
    try:
        for line in open(esc, errors="ignore"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            i = str(r.get("id") or "").strip().lower()
            st = str(r.get("state") or "").strip().lower()
            if r.get("closes"):
                # An operator_gated close marks the escalation as waiting on the operator, even when the
                # gate does not honour it (a critical can only be resolved or superseded) (panel355c:K7).
                if st == "operator_gated":
                    op_gated.add(str(r["closes"]).strip().lower())
                continue
            # A row filed with state "open" is a finding, not a close; before panel355c:K7 any row with
            # a state key was skipped, so those findings showed severity "?".
            if i and st in ("", "open"):
                sev[i] = str(r.get("severity") or "?").lower()
                label[i] = str(r.get("label") or "").lower()
    except Exception:
        pass
    # An escalation named on an open operator-decision line (MASTER_PLAN "- **OD-<n> ...") waits on
    # the operator, which the close CLI cannot record for a critical (panel355c:K7).
    try:
        for line in open(os.path.join(REPO, "MASTER_PLAN.md"), errors="ignore"):
            if re.match(r"-\s+\*\*OD-\d+", line):
                op_gated.update(x.lower() for x in re.findall(r"panel[0-9a-z]+:[A-Za-z][A-Za-z0-9_-]*", line))
    except Exception:
        pass
    ids, by_sev, by_owner = [], {}, {"operator": 0, "xo": 0}
    for f in v.get("findings") or []:
        m = re.search(r"--match '([^']+)'", str(f.get("close_with") or ""))
        i = m.group(1) if m else str(f.get("label") or "?")
        ids.append(i)
        s_ = sev.get(i.lower(), "?")
        by_sev[s_] = by_sev.get(s_, 0) + 1
        owner = "operator" if (label.get(i.lower()) == "operator" or i.lower().startswith("opq:")
                               or i.lower() in op_gated) else "xo"
        by_owner[owner] += 1
    stale = bool(os.path.exists(esc) and os.path.getmtime(esc) > os.path.getmtime(vpath))
    return {"count": len(ids), "by_severity": by_sev, "by_owner": by_owner, "ids": ids,
            "stale_vs_escalations": stale}


def aged_line(a):
    if a.get("count") is None:
        return f"Overdue escalations (advisory): UNKNOWN ({a.get('error')})"
    sev = ", ".join(f"{k} {n}" for k, n in sorted(a["by_severity"].items()))
    return (f"Overdue escalations (advisory): {a['count']} aged ({sev}); XO-owned {a['by_owner']['xo']}, "
            f"operator-owned {a['by_owner']['operator']}" + (" [STALE: re-run the floor]" if a["stale_vs_escalations"] else ""))


def floor():
    row = _last_json_line(os.path.join(OR, "instruments", "floor-history.jsonl")) or {}
    ts = _parse(row.get("ts"))
    esc = os.path.join(OR, "escalations.jsonl")
    stale = bool(ts and os.path.exists(esc) and os.path.getmtime(esc) > ts.timestamp())
    return {"close_or_block": row.get("close_or_block", "UNKNOWN"), "blocking": row.get("blocking", []),
            "mode": row.get("mode", "blocking" if row.get("close_or_block") == "BLOCKED" else "unknown"),
            "attention": row.get("attention", row.get("blocking", [])),
            "at": _iso(ts), "stale_vs_escalations": stale, "aged": aged_set()}


def loops():
    dec = sorted(glob.glob(os.path.join(OR, "orchestrator-*.jsonl")))[-1:]
    cands = [_parse((_last_json_line(p) or {}).get("ts")) for p in dec]
    cands.append(_parse((_last_json_line(os.path.join(OR, "instruments", "floor-history.jsonl")) or {}).get("ts")))
    tick = max([c for c in cands if c], default=None)
    digests = sorted(glob.glob(os.path.join(OR, "super-tick-*.md")), key=os.path.getmtime)
    st = datetime.datetime.fromtimestamp(os.path.getmtime(digests[-1])).astimezone() if digests else None
    wd = _parse((_last_json_line(os.path.join(OR, "nostromo-memwatch.jsonl")) or {}).get("ts"))
    return {"tick": {"cadence_s": 900, "last_fire": _iso(tick)}, "super_tick": {"last_fire": _iso(st)},
            "watchdog": {"last_fire": _iso(wd)}}


def escalations_1h():
    n = 0
    try:
        for line in open(os.path.join(OR, "escalations.jsonl"), errors="ignore"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("closes") or r.get("label") == "resolution":
                continue
            t = _parse(r.get("ts"))
            if t and 0 <= (NOW - t).total_seconds() <= 3600:
                n += 1
    except OSError:
        return None
    return n


def plan():
    p = os.path.join(REPO, "MASTER_PLAN.md")
    try:
        text = open(p, errors="ignore").read()
    except OSError:
        return {"loaded": False}
    name = next((l.lstrip("# ").strip() for l in text.splitlines() if l.startswith("# ")), "")
    state = (re.search(r"^`?PLAN_STATE:\s*([A-Za-z_]+)", text, re.M) or [None, "UNKNOWN"])[1]
    done = len(re.findall(r"^- \[x\] \*\*DoD-", text, re.M | re.I))
    todo = len(re.findall(r"^- \[ \] \*\*DoD-", text, re.M))
    return {"loaded": True, "name": name, "state": state,
            "master_plan_sha": hashlib.sha256(text.encode()).hexdigest()[:12],
            "master_plan_sha_tool": "sha256", "dod": {"total": done + todo, "done": done}}


def operator_items():
    try:
        d = json.load(open(os.path.join(OR, "slack-open-questions.json")))
    except Exception:
        return ["open questions UNREAD"]
    qs = d["questions"] if isinstance(d, dict) else d
    # List every question that is NOT closed. An allow-list of open statuses dropped the
    # 'terminal-only' questions (the ones this host could only show in the terminal), which
    # were the operator decisions behind most of the aged criticals (panel2f18:C5). An
    # unknown status is shown, never hidden.
    closed = ("resolved", "answered", "withdrawn", "pre_decided", "closed", "superseded")
    return [f"{q.get('id')}: {str(q.get('question', ''))[:90]}" for q in qs
            if str(q.get("status") or "open").lower() not in closed]


def workers():
    try:
        tok = open(os.path.expanduser(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", "~/.observer-term-review") + "/token")).read().strip()
        url = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910") + "/panes"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
        panes = json.load(urllib.request.urlopen(req, timeout=5))
    except Exception as e:
        return [{"error": f"panes UNREAD: {e}"}]
    return [{k: p.get(k) for k in ("label", "pane_id", "cwd", "headless", "headless_state", "idle_for_secs")}
            for p in panes if p.get("role") != "controller"]


def main():
    args = sys.argv[1:]
    note = args[args.index("--xo-note") + 1] if "--xo-note" in args else ""
    push_out = args[args.index("--push-out") + 1] if "--push-out" in args else ""
    path = os.path.join(OR, "harness-summary.json")
    try:
        prev = json.load(open(path))
    except Exception:
        prev = {}
    pl = plan()
    pl["summary"] = (prev.get("plan") or {}).get("summary", "")
    u = usage()
    doc = {"schema": "nostromo.harness-summary/1", "generated_at": _iso(NOW), "generator": "tick",
           "loops": loops(), "plan": pl, "workers": workers(),
           "attention": {"floor": floor(), "operator_items": operator_items(),
                         "escalations_1h": escalations_1h(), "usage": u, "main_ci": main_ci(), "xo_note": note},
           "recent": prev.get("recent", {})}
    tmp = path + ".tmp"
    json.dump(doc, open(tmp, "w"), indent=1)
    os.replace(tmp, path)
    if push_out:
        accts = [f"{str(a.get('email', ''))[:18]} act={int(bool(a.get('active')))} 5h={a.get('five_hour_pct')} "
                 f"wk={a.get('seven_day_pct')} {a.get('state')}" for a in (u.get("accounts") or [])]
        push = {k: doc[k] for k in ("schema", "generated_at", "generator", "loops", "workers")}
        push["plan"] = {k: pl[k] for k in ("loaded", "name", "state", "master_plan_sha", "dod") if k in pl}
        fl = dict(doc["attention"]["floor"])
        ag = dict(fl.get("aged") or {})
        ag.pop("ids", None)   # the push is size-capped (~2 KB); the full id list stays in harness-summary.json
        fl["aged"] = ag
        push["attention"] = {"floor": fl, "escalations_1h": doc["attention"]["escalations_1h"],
                             "operator_items": [i[:60] for i in doc["attention"]["operator_items"]],  # never truncate the list
                             "usage": {"budget_pressure": u.get("budget_pressure"), "accounts": accts},
                             "main_ci": {"read": doc["attention"]["main_ci"].get("read"),
                                         "age_min": doc["attention"]["main_ci"].get("age_min"),
                                         "red": [f"{r['name']} {r['run_id']}"[:48] for r in doc["attention"]["main_ci"].get("red", [])]},
                             "xo_note": note[:300]}
        s = json.dumps(push, ensure_ascii=True)
        open(push_out, "w").write(s)
        print(f"push payload {len(s)} bytes -> {push_out}")
    print(aged_line(doc["attention"]["floor"]["aged"]))
    print(f"summary written: floor={doc['attention']['floor']['close_or_block']} "
          f"tick={doc['loops']['tick']['last_fire']} esc_1h={doc['attention']['escalations_1h']} "
          f"usage_pressure={u.get('budget_pressure')}")


if __name__ == "__main__":
    main()
