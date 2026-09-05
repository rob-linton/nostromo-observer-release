#!/bin/bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Panel-3 F0 (2026-08-09) / IR-3: make the intent-ledger verdict mechanically consequential.
# Run right after check-intent-ledger.sh --write. If VIOLATED>0 or CHECK_BROKEN>0, append ONE
# dedup'd escalation row per (day, violated-set) and fire a dedup'd operator notification.
# Exit status is the python's: a real python crash surfaces a NON-zero exit (no trailing
# `exit 0` masking it). A clean/already-escalated run still exits 0 via the python's own path.
set -u
R="$HOME/src/nostromo-observer/reports/orchestrator"
python3 - <<'PYX'
import json, datetime, hashlib, subprocess, os
R=os.path.expanduser("~/src/nostromo-observer/reports/orchestrator")
led=json.load(open(f"{R}/operator-intent-ledger.json"))
viol=sorted(x["id"] for x in led["directives"] if x.get("status")=="VIOLATED")
broken=sorted(x["id"] for x in led["directives"] if x.get("status")=="CHECK_BROKEN")
# w0d0srcnb critic-3 (2026-08-26): UNKNOWN was a laundering hole — "ledger clean" printed while the
# operator's core UI demands sit UNKNOWN (check_cmd null = uninstrumented, never MET, never escalated).
# UNKNOWN is NOT "clean": report it, and append a once-per-day dedup'd escalation row (durable record,
# NO notify — these need operator manual-verify, not hourly pings).
unproven=sorted(x["id"] for x in led["directives"]
                if x.get("status")=="UNKNOWN" and not x.get("check_cmd"))
if not viol and not broken:
    if not unproven:
        print("ledger clean — no escalation"); raise SystemExit(0)
    import hashlib as _h, datetime as _dt, os as _os, json as _j
    _day=_dt.date.today().isoformat()
    _key=_h.sha256((_day+"|UNK|"+",".join(unproven)).encode()).hexdigest()[:16]
    _mark=f"{R}/.ledger-unproven-dedup"
    _prev=open(_mark).read().strip() if _os.path.exists(_mark) else ""
    if _prev!=_key:
        _ts=_dt.datetime.now().astimezone().replace(microsecond=0).isoformat()
        _row={"ts":_ts,"pane_id":"controller","label":"intent-ledger","reason":"ledger_unproven",
              "screen_excerpt":f"0 VIOLATED but {len(unproven)} UNKNOWN/uninstrumented (unproven, NOT clean): {', '.join(unproven)[:300]}"}
        with open(f"{R}/escalations.jsonl","a") as _f: _f.write(_j.dumps(_row)+"\n")
        open(_mark,"w").write(_key)
    print(f"NOT clean: 0 VIOLATED / 0 CHECK_BROKEN but {len(unproven)} UNKNOWN/uninstrumented (unproven): {', '.join(unproven)[:200]}")
    raise SystemExit(0)
day=datetime.date.today().isoformat()
key=hashlib.sha256((day+"|"+",".join(viol+["B:"+b for b in broken])).encode()).hexdigest()[:16]
mark=f"{R}/.ledger-escalation-dedup"
prev=open(mark).read().strip() if os.path.exists(mark) else ""
if prev==key:
    print(f"already escalated today for this verdict set ({len(viol)}V/{len(broken)}B)"); raise SystemExit(0)
ts=datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
row={"ts":ts,"pane_id":"controller","label":"intent-ledger","reason":"ledger_verdict",
     "screen_excerpt":f"intent-ledger exit!=0: VIOLATED {len(viol)} ({', '.join(viol)[:250]}); CHECK_BROKEN {len(broken)} ({', '.join(broken)[:120]})"}
with open(f"{R}/escalations.jsonl","a") as f: f.write(json.dumps(row)+"\n")
open(mark,"w").write(key)
_m=f"intent-ledger: {len(viol)} VIOLATED, {len(broken)} CHECK_BROKEN"
if subprocess.run(["notify-send","super-tick",_m],capture_output=True).returncode!=0:
    subprocess.run(["osascript","-e",f'display notification "{_m}" with title "super-tick"'],capture_output=True)
print(f"escalation row appended + notified ({len(viol)}V/{len(broken)}B)")
PYX
