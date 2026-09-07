#!/usr/bin/env bash
# Operator directive 2026-09-07:
#   "Keep tracking these little UX issues as i raise them and schedule them as a priority"
#
# Two properties, because tracking without prioritising is how a captured item rots in a ledger:
#   (1) EVERY operator UX observation is CAPTURED with a real observable — a ux-* ledger entry
#       carrying a check_cmd, not a prose note. A directive read and forgotten is the vacuity this
#       programme keeps rediscovering.
#   (2) EVERY captured UX item is DISPATCHED — it appears in a decision-log payload — rather than
#       sitting captured-but-unassigned. "Priority" that never reaches a pane is a filing system.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
L="$R/reports/orchestrator/operator-intent-ledger.json"
[ -r "$L" ] || { echo "CHECK_BROKEN: cannot read $L"; exit 2; }
python3 - "$R" <<'PY'
import json,os,sys,glob,datetime
R=sys.argv[1]
L=json.load(open(f"{R}/reports/orchestrator/operator-intent-ledger.json"))["directives"]
ux=[d for d in L if str(d.get("id","")).startswith("ux-")]

# NON-VACUITY: if there are no ux-* entries at all, this check is telling us nothing.
if not ux:
    print("FAIL: VACUOUS — zero ux-* directives in the ledger; the capture half has stopped working")
    sys.exit(1)

fail=0
# (1) every ux-* entry carries a real, runnable observable
noobs=[d["id"] for d in ux if not (d.get("check_cmd") or "").strip()]
if noobs:
    print(f"FAIL: {len(noobs)} ux-* directive(s) captured with NO check_cmd — tracked as prose, not as an observable: {', '.join(noobs[:6])}")
    fail=1
# the named script must actually exist, or the observable is a promise
missing=[]
for d in ux:
    cmd=(d.get("check_cmd") or "")
    for tok in cmd.split():
        if tok.startswith("bin/check-") or "/bin/check-" in tok:
            p=tok if os.path.isabs(tok) else os.path.join(R,tok)
            if not os.path.exists(p): missing.append((d["id"],tok))
if missing:
    for i,t in missing[:6]: print(f"FAIL: {i} names {t}, which does not exist")
    fail=1

# (2) every OPEN ux-* item has been dispatched — its id or its check name appears in a decision payload
logs=sorted(glob.glob(f"{R}/reports/orchestrator/orchestrator-*.jsonl"))[-2:]
payloads=[]
for f in logs:
    for line in open(f,errors="ignore"):
        try: r=json.loads(line)
        except Exception: continue
        payloads.append((r.get("payload") or "") + " " + (r.get("topic") or "") + " " + (r.get("reasoning_summary") or ""))
blob=" ".join(payloads).lower()
# A directive about the ORCHESTRATOR'S OWN behaviour has no pane to be dispatched to. Excluding it
# is not a loophole: it is still required to carry a runnable observable by clause (1) above, and the
# exclusion is explicit in the row rather than inferred, so it cannot silently swallow a build item.
open_ux=[d for d in ux if d.get("status") in ("VIOLATED","UNKNOWN") and d.get("scope")!="orchestrator"]
n_proc=sum(1 for d in ux if d.get("scope")=="orchestrator")
undispatched=[]
for d in open_ux:
    key=d["id"].replace("ux-","").replace("-"," ")
    chk=os.path.basename((d.get("check_cmd") or "").split()[-1]) if d.get("check_cmd") else ""
    if key not in blob and (not chk or chk.lower() not in blob):
        # a couple of distinctive words is enough; a whole-phrase match is too brittle
        words=[w for w in key.split() if len(w)>4]
        if not (words and all(w in blob for w in words[:2])): undispatched.append(d["id"])
if undispatched:
    print(f"FAIL: {len(undispatched)} open ux-* item(s) captured but never dispatched to a pane: {', '.join(undispatched[:6])}")
    fail=1

if not fail:
    print(f"PASS: {len(ux)} ux-* directives, all with runnable observables; {len(open_ux)} open build items all dispatched ({n_proc} orchestrator-process, no pane expected)")
sys.exit(fail)
PY
