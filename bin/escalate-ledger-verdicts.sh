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
if not viol and not broken:
    print("ledger clean — no escalation"); raise SystemExit(0)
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
