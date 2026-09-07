#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# NOSTROMO instrument runner + registry (OP-16, MASTER_PLAN §1b.16).
#
# Operator directive: "Add a plan to instrument as much as you can, don't rely
# in model intention." Every recurring fleet failure gets a MECHANICAL check.
#
# Runs all fourteen instruments, writes one verdict JSON per instrument plus a
# roll-up, and EXITS NON-ZERO if ANY instrument FAILS **or reports itself
# VACUOUS**. A vacuous instrument — one whose own input dried up — is a failure,
# never a pass: an instrument that goes green because it stopped measuring
# manufactures confidence, which is worse than having no instrument at all.
#
# Usage:
#   bin/nostromo-instruments.sh              # run all fourteen (~12 s), write rollup
#   bin/nostromo-instruments.sh --fast       # local-only tier (~0.3 s, no network)
#   bin/nostromo-instruments.sh --list       # print the registry + tiers
#   bin/nostromo-instruments.sh --only I8    # run one (by id or slug)
#   bin/nostromo-instruments.sh --selftest   # PROVE each instrument goes RED
#                                            # (exit 2) when its input is starved
#
# Reports-dir resolution (printed on every run so the source is never ambiguous):
#   1. $NOSTROMO_REPORTS_DIR if set
#   2. else the CONTROLLER repo's reports/orchestrator (the runtime files are
#      gitignored, so they only ever exist there — a worker clone never has them)
#   3. else the local clone's reports/orchestrator
#
# Env:
#   NOSTROMO_REPORTS_DIR      runtime dir read by the instruments (rung 1)
#   NOSTROMO_CONTROLLER_REPORTS  override the rung-2 controller path
#   NOSTROMO_INSTRUMENTS_DIR  where verdicts + rollup.json are written
#   NOSTROMO_REPO_ROOT        repo for the git/gh-based instruments
#   NOSTROMO_MASTER_PLAN      absolute path to MASTER_PLAN.md
# Per-instrument thresholds are documented in each instrument's docstring.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-python3}"

# ---- the registry: id | slug | tier ------------------------------------------
# TIERS are by COST and by FAILURE MODE, both measured (2026-09-06, this box):
#   local   — pure local file reads. I1 30ms · I4 68ms · I7 49ms · I8 57ms
#             I9 46ms · I10 46ms · I14 45ms => ~0.35 s for all seven.
#             Cannot hang.
#   network — git / gh / HTTP.      I2 7.1s · I5 2.0s · I3 1.1s · I6 0.2s
#             => ~10.4 s, and these are the only ones that can stall on a
#             flaky remote. Full run measured at 12.1 s.
# 12 s on a 600 s tick is ~2% duty, so the DEFAULT is still the full fourteen and
# nothing is silently sampled. `--fast` exists for when the fleet is loaded or
# the network is flaky: it runs the six local ones and says so in the roll-up.
REGISTRY=(
  "I1|idle-vs-open-work|local"
  "I2|unmerged-work|network"
  "I3|ux-render-signoff|network"
  "I4|lane-collision|local"
  "I5|controller-clone-fresh|network"
  "I6|fleet-inbox-live|network"
  "I7|claim-vs-rerun|local"
  "I8|plan-progress-numeric|local"
  "I9|turn-start-rate|local"
  "I10|escalation-aging|local"
  # The two AWS gates. Both read a real billing system and were wired to nothing until
  # 2026-09-07; I12 was already finding a live orphan that nothing surfaced.
  "I11|cloud-spend-groundtruth|network"
  "I12|current-plan-budget|network"
  "I13|ship-unlabelled|network"
  # The category-vocabulary guard. Added 2026-09-07 after the orchestrator stamped
  # panes `cap_killed_turn`, an invented category, which made every category-keyed
  # check silently blind to those panes while still counting them as covered.
  "I14|category-vocabulary|local"
  # The Fleet-Inbox end-to-end path. Added 2026-09-07 because the ledger's
  # fleet-inbox-bulletproof observable sat CHECK_BROKEN for four hours saying only
  # "STALE EVIDENCE … cannot prove LIVE compliance" — it was right to refuse, but
  # nothing regenerated the evidence. This PRODUCES it on every tick, so the
  # directive's freshness is prevented from lapsing rather than merely detected.
  "I15|inbox-path-e2e|local"
  "I16|visual-signoff|network"
  "I17|mockup-text-coverage|local"
  # The CONTROLLER's own recurring defects, made mechanical. Added 2026-09-07 after the operator
  # asked "how are you making sure they dont happen again?" and the measurement said: prose does
  # not prevent recurrence. `pkill -x, never -f` is in CLAUDE.md FOUR TIMES and a subagent used -f
  # anyway, killing all six workers; "measure $? DIRECTLY, never through a pipe" is in there too and
  # was repeated four times in one day. The defects that got a CHECK stopped recurring; the ones
  # that stayed prose did not. This one runs every tick without the orchestrator remembering.
  "I19|controller-self-defects|local"
  "I20|ux-issues-prioritised|local"
  "I21|deploy-current|local"
  # I18 is GATED, not per-tick, and the reason is not wall-clock (it measures 2.6 s).
  # The tick host has no flagbridge build, so as a tick instrument it would report
  # VACUOUS every tick — and a vacuous instrument is a FAILURE here, so the roll-up
  # would sit red for a reason that has nothing to do with docking. It also spawns
  # three processes and binds three ports per run, a different resource shape from
  # reading a file. Run it with --gated or --only I18.
  "I18|dock-path|gated"
  # The OP-1 auto-deploy liveness gate. Added 2026-09-07: auto-deploy replaced the manual
  # deploy-owner, and a SILENTLY dead timer (stopped/disabled/ExecStart script gone) puts
  # the console straight back to stale with nobody watching — the deployer's log records no
  # no-op poll and systemctl reports a stopped timer without complaint. Asserts three
  # liveness signals (timer active+enabled, heartbeat recency, check-deploy-current green);
  # network tier because it runs check-deploy-current (git fetch + TLS).
  "I22|flagbridge-autodeploy-live|network"
)

# ---- ONE thing that would clear each instrument ------------------------------
# A bare FAIL is not actionable. Each failing instrument prints the single next
# action that would turn it green.
remedy_for() {
  case "$1" in
    I1)  echo "nudge the idle pane with its next lane item — or tick the plan box if it is genuinely done" ;;
    I2)  echo "open a PR for the listed branch(es); merge the green PR that is sitting" ;;
    I3)  echo "render the merged UI PR and save the shot under reports/orchestrator/chrome-verify-<date>/" ;;
    I18) echo "read the named leg: dock_path_broken means the DOCKING sequence regressed (mint|decode|dock|fleet|question|answer) — run bin/nostromo-dock-rehearsal.py to see it step by step. ship_cannot_mint is the DALLAS-q5 signal, NOT a regression: set a reachable BRIDGE_BIND or NOSTROMO_VPN_ADDR. VACUOUS means the RIG did not boot (usually a missing binary) — it proves nothing either way" ;;
    I19) echo "fix the line the finding NAMES: an exit status read through a pipe (\$? after | head/tail/grep is the LAST command's status), a bare pkill -f (use -x; -f matches the caller and killed all six workers on 2026-09-07), or an operator directive spoken but never captured into operator-intent-ledger.json — run bin/check-directives-captured.py to see which" ;;
    I15) echo "a leg of the question path is broken — read reports/orchestrator/inbox-path-e2e/verdict.json: it names the leg (mint|inbox|visible|answer|ack|held|retried) and prints the evidence matched. VACUOUS means the broker binary is missing: cd broker && cargo build --bin nostromo-broker" ;;
    I4)  echo "give the overlapping file ONE owner — reassign the other lane" ;;
    I5)  echo "pull the stale clone: git -C <repo> pull --rebase (commit or stash first if dirty)" ;;
    I6)  echo "answer the pending fleet question(s); re-identify or prune the stale/ghost ship record" ;;
    I11) echo "no artifact? run python3 bin/aws-orphan-sweep.py (READ-ONLY). Artifact present but RED = running instances with no operator-approved permanent_allowlist; get that list signed off, do NOT self-approve it" ;;
    I12) echo "an instance tagged to a retired plan is still billing — hand the operator the id + \$/mo; TEARDOWN IS THEIR CALL" ;;
    I7)  echo "re-run the claimed check yourself, then record it with the CANONICAL helper, never a hand-rolled row: bin/nostromo-rerun-receipt.sh. On 2026-09-07 25 of 27 receipts were hand-rolled and bound to NOTHING; the 2 written by the helper were the 2 that counted" ;;
    I8)  echo "write plan_progress_pct as a NUMBER 0-100 in the super-tick row, never prose" ;;
    I9)  echo "reactivate at most 2 panes per tick — stagger the rest to the next tick" ;;
    I14) echo "fix the row the finding NAMES: use tick.md's closed values for that field (category/action/tick_bias_applied), or restore the missing provenance (master_plan_sha every row; screen_hash non-empty whenever one was read). Put nuance in reasoning_summary, never in a new field value" ;;
    I10) echo "close it with the CANONICAL helper, never a hand-rolled row: bin/nostromo-escalation-close.py --match '<reason>' --state resolved|superseded|stood_down --reason '<why, with evidence>'. Hand-rolling is how a good-faith stand-down went unread for 9h on 2026-09-07" ;;
    I13) echo "give the ship a NAME: re-dock it with a nickname (console-side, no deploy) — or set NOSTROMO_CALLSIGN in its .env and restart its broker" ;;
    I16) echo "OPEN the render AND the design with Read, compare region by region, and write reports/visual-signoff/pr-<N>.json in your OWN words — a count is not a look" ;;
    I17) echo "the mockup always shows this region but production emits it behind a data guard (or not at all) — make the emitter unconditional, or FIX THE PRODUCER so the field is always populated. Do NOT reach for conditional_ok to quiet a real subset: that is for a guard matching the DESIGN" ;;
    *)   echo "inspect the verdict JSON for this instrument" ;;
  esac
}

# ---- how to STARVE each instrument, for --selftest ---------------------------
# Each entry is the env that removes that instrument's real input, so we can
# prove it goes VACUOUS (exit 2) rather than quietly green. Emptying
# NOSTROMO_REPORTS_DIR is enough for the log-readers; the git/gh/network ones
# need their actual source pointed at nothing.
starve_env_for() {
  case "$1" in
    # I15 spawns a broker binary under repo_root(); it used to pin that root to its
    # own __file__, so nothing could starve it. Unpinned 2026-09-07 — this entry now
    # actually bites (the arm was previously unfailable, which is the same defect
    # class the instruments exist to catch).
    I2|I3|I15|I16|I17) echo "NOSTROMO_REPO_ROOT=$STARVE_NOTAREPO" ;;
    I5)    echo "NOSTROMO_REPO_ROOT=$STARVE_NOTAREPO NOSTROMO_CONTROLLER_REPO=$STARVE_NOTAREPO" ;;
    I6)    echo "NOSTROMO_INBOX_POLLER=$STARVE_EMPTY/no-such-poller.sh" ;;
    # Starve the AWS gates: point one at a repo with no reports dir, the other at a region
    # that cannot resolve. Both must go VACUOUS, never quietly green.
    I11)   echo "NOSTROMO_CONTROLLER_REPO=$STARVE_NOTAREPO" ;;
    I12)   echo "CURRENT_PLAN_REGION=xx-nowhere-1 AWS_EC2_METADATA_DISABLED=true" ;;
    I13)   echo "NOSTROMO_FLEET_JSON=$STARVE_EMPTY/no-such-fleet.json" ;;
    *)     echo "" ;;
  esac
}

instrument_path() { echo "$HERE/nostromo-instrument-$1.py"; }

json_field() { # json_field <file> <key>  -> prints value or empty
  "$PY" - "$1" "$2" <<'PY' 2>/dev/null
import json,sys
try:
    d=json.load(open(sys.argv[1]))
    v=d.get(sys.argv[2],"")
    print(v if not isinstance(v,(dict,list)) else json.dumps(v))
except Exception:
    pass
PY
}

# ---- --list ------------------------------------------------------------------
if [ "${1:-}" = "--list" ]; then
  printf '%-4s %-24s %-8s %s\n' ID SLUG TIER SCRIPT
  for e in "${REGISTRY[@]}"; do
    IFS='|' read -r id slug tier <<< "$e"
    printf '%-4s %-24s %-8s %s\n' "$id" "$slug" "$tier" "$(instrument_path "$slug")"
  done
  exit 0
fi

# ---- --selftest : prove every instrument can go RED ---------------------------
# This is the operator's requirement made mechanical: "prove each one by making
# its input empty and confirming it goes RED". We do NOT trust that an
# instrument's non-vacuity guard works because it was written to — we starve it
# and check the exit code.
if [ "${1:-}" = "--selftest" ]; then
  STARVE_EMPTY="$(mktemp -d)"
  STARVE_NOTAREPO="$(mktemp -d)"   # a real dir that is NOT a git repo
  OUT="$(mktemp -d)"
  trap 'rm -rf "$STARVE_EMPTY" "$STARVE_NOTAREPO" "$OUT"' EXIT
  : > "$STARVE_EMPTY/EMPTY-MASTER_PLAN.md"   # readable but contains no plan items

  echo "SELFTEST — starving each instrument; every one MUST exit 2 (vacuous)."
  echo "  empty input dir : $STARVE_EMPTY"
  bad=0; n=0
  for e in "${REGISTRY[@]}"; do
    IFS='|' read -r id slug tier <<< "$e"
    script="$(instrument_path "$slug")"
    n=$((n+1))
    if [ ! -f "$script" ]; then
      printf '  %-4s %-24s MISSING SCRIPT\n' "$id" "$slug"; bad=$((bad+1)); continue
    fi
    # shellcheck disable=SC2046
    env NOSTROMO_REPORTS_DIR="$STARVE_EMPTY" \
        NOSTROMO_INSTRUMENTS_DIR="$OUT" \
        NOSTROMO_MASTER_PLAN="$STARVE_EMPTY/EMPTY-MASTER_PLAN.md" \
        $(starve_env_for "$id") \
        "$PY" "$script" >"$OUT/$slug.starve.log" 2>&1
    rc=$?
    if [ "$rc" -eq 2 ]; then
      printf '  %-4s %-24s RED on empty input (exit 2) ✓\n' "$id" "$slug"
    else
      printf '  %-4s %-24s ✗ exit %s (expected 2) — NON-VACUITY GUARD BROKEN\n' "$id" "$slug" "$rc"
      sed -n '1,6p' "$OUT/$slug.starve.log" | sed 's/^/        /'
      bad=$((bad+1))
    fi
  done
  echo "SELFTEST: $((n-bad))/$n instruments correctly go RED when starved."
  [ "$bad" -eq 0 ] || { echo "SELFTEST FAILED: $bad instrument(s) do not fail loudly on empty input."; exit 1; }
  echo "SELFTEST PASSED."
  exit 0
fi

# ---- normal run --------------------------------------------------------------
ONLY=""; TIER_FILTER=""; RUN_TIER="full"
case "${1:-}" in
  --only) ONLY="${2:-}" ;;
  --fast) TIER_FILTER="local"; RUN_TIER="fast" ;;
  # --gated: ONLY the expensive tier. Excluded from every other run rather than
  # quietly slowing the tick.
  --gated) TIER_FILTER="gated"; RUN_TIER="gated" ;;
  --full|"") : ;;
esac

OUTDIR="${NOSTROMO_INSTRUMENTS_DIR:-}"
if [ -z "$OUTDIR" ]; then
  OUTDIR="${NOSTROMO_REPORTS_DIR:-$REPO/reports/orchestrator}/instruments"
fi
mkdir -p "$OUTDIR"
export NOSTROMO_INSTRUMENTS_DIR="$OUTDIR"

# Say OUT LOUD where the inputs came from. The runtime files only ever exist in
# the CONTROLLER's clone, so an instrument run from a worker clone used to go
# vacuous purely because of the cwd — indistinguishable from a subject that
# genuinely dried up. Printing the resolved source removes that ambiguity.
RESOLVED="$("$PY" - "$HERE" <<'PY' 2>/dev/null
import importlib.util, pathlib, sys
p = pathlib.Path(sys.argv[1]) / "nostromo-instrument-lib.py"
s = importlib.util.spec_from_file_location("nostromo_instrument_lib", p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print("%s\t%s" % (m.reports_dir(), m.reports_dir_origin()))
PY
)"
echo "reports dir : ${RESOLVED%%	*}"
echo "resolved via: ${RESOLVED##*	}"
echo "verdicts    : $OUTDIR"
echo ""

pass=0; fail=0; vac=0; missing=0; vac_wiring=0; vac_dried=0
ROWS=""; REMEDIES=""
printf '%-4s %-24s %-13s %8s  %s\n' ID SLUG STATUS CHECKED DETAIL

for e in "${REGISTRY[@]}"; do
  IFS='|' read -r id slug tier <<< "$e"
  script="$(instrument_path "$slug")"
  if [ -n "$ONLY" ] && [ "$ONLY" != "$id" ] && [ "$ONLY" != "$slug" ]; then continue; fi
  # --fast: run only the local-only tier. The skipped ones are NOT counted as
  # passing — the roll-up records tier=fast so a fast run can never be mistaken
  # for a full one (the ledger requires all fourteen).
  if [ -n "$TIER_FILTER" ] && [ "$tier" != "$TIER_FILTER" ]; then continue; fi
  # The gated tier NEVER runs by default — only when asked for, or by id.
  if [ -z "$TIER_FILTER" ] && [ -z "$ONLY" ] && [ "$tier" = "gated" ]; then continue; fi

  vfile="$OUTDIR/$slug.json"
  if [ ! -f "$script" ]; then
    # A missing instrument is a FAILURE of the programme, not a skip.
    "$PY" - "$vfile" "$id" "$slug" <<'PY'
import json,sys,datetime
json.dump({"instrument":sys.argv[3],"id":sys.argv[2],
 "ts":datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
 "status":"vacuous","checked":0,"findings":[],"finding_count":0,
 "detail":"VACUOUS — instrument script is MISSING; it cannot be measuring anything.",
 "inputs":[],"vacuous_reason":"script missing"}, open(sys.argv[1],"w"), indent=1)
PY
    printf '%-4s %-24s %-13s %8s  %s\n' "$id" "$slug" "vac:WIRING" 0 "script not found"
    missing=$((missing+1)); vac=$((vac+1)); vac_wiring=$((vac_wiring+1))
    ROWS="$ROWS$id|$slug|vacuous|0|input_missing|script missing"$'\n'
    continue
  fi

  "$PY" "$script" >"$OUTDIR/$slug.log" 2>&1
  rc=$?
  status="$(json_field "$vfile" status)"
  checked="$(json_field "$vfile" checked)"
  detail="$(json_field "$vfile" detail)"
  kind="$(json_field "$vfile" vacuous_kind)"
  # Trust the exit code over a stale/absent verdict file.
  if [ ! -f "$vfile" ] || [ -z "$status" ]; then
    status="vacuous"; checked="0"; kind="input_missing"
    detail="no verdict written (exit $rc); see $slug.log"
  fi
  case "$rc" in
    0) : ;;
    1) [ "$status" = "vacuous" ] || status="fail" ;;
    *) status="vacuous" ;;
  esac

  shown="$status"
  case "$status" in
    pass)    pass=$((pass+1)) ;;
    fail)    fail=$((fail+1)) ;;
    *)       vac=$((vac+1))
             # WIRING   = pointed at the wrong place (fix the wiring).
             # DRIED-UP = source present but empty (the real signal).
             if [ "$kind" = "input_missing" ]; then
               shown="vac:WIRING"; vac_wiring=$((vac_wiring+1))
             else
               shown="vac:DRIED-UP"; vac_dried=$((vac_dried+1))
             fi ;;
  esac
  printf '%-4s %-24s %-13s %8s  %s\n' "$id" "$slug" "$shown" "${checked:-0}" "${detail:0:88}"
  ROWS="$ROWS$id|$slug|$status|${checked:-0}|${kind}|${detail}"$'\n'
  if [ "$status" != "pass" ]; then
    REMEDIES="$REMEDIES  $id $slug -> $(remedy_for "$id")"$'\n'
  fi
done

# ---- roll-up -----------------------------------------------------------------
export ROLLUP_ROWS="$ROWS"
export ROLLUP_REPORTS="${RESOLVED%%	*}"
export ROLLUP_ORIGIN="${RESOLVED##*	}"
export ROLLUP_TIER="$RUN_TIER"
export ROLLUP_EXPECTED="${#REGISTRY[@]}"
"$PY" - "$OUTDIR/rollup.json" "$pass" "$fail" "$vac" "$missing" "$vac_wiring" "$vac_dried" <<'PY'
import json,os,sys,datetime
out,p,f,v,m = sys.argv[1],int(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]),int(sys.argv[5])
vw,vd = int(sys.argv[6]),int(sys.argv[7])
rows=[]
for line in os.environ.get("ROLLUP_ROWS","").splitlines():
    if not line.strip(): continue
    parts=line.split("|",5)
    if len(parts)<6: continue
    i,slug,status,checked,kind,detail=parts
    try: checked=int(checked)
    except ValueError: checked=0
    rows.append({"id":i,"instrument":slug,"status":status,"checked":checked,
                 "vacuous_kind":kind,"detail":detail})
tier=os.environ.get("ROLLUP_TIER","full")
try: expected=int(os.environ.get("ROLLUP_EXPECTED","10"))
except ValueError: expected=10
doc={"ts":datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
     "reports_dir":os.environ.get("ROLLUP_REPORTS",""),
     "reports_dir_origin":os.environ.get("ROLLUP_ORIGIN",""),
     "tier":tier,                    # "full" = all fourteen; "fast" = local-only subset
     "expected_total":expected,      # the ledger wants all fourteen enumerated
     "complete": (tier=="full" and len(rows)==expected),
     "total":len(rows),"passing":p,"failing":f,"vacuous":v,"missing":m,
     "vacuous_wiring":vw,"vacuous_dried_up":vd,
     # `ok` requires a COMPLETE full run: a fast run is never "ok" on its own,
     # so a cheap tick-time pass can never be mistaken for the hourly verdict.
     "ok": (f==0 and v==0 and len(rows)>0 and tier=="full" and len(rows)==expected),
     "instruments":rows}
tmp=out+".tmp"
json.dump(doc,open(tmp,"w"),indent=1); open(tmp,"a").write("\n")
os.replace(tmp,out)
PY

total=$((pass+fail+vac))
echo "----"
echo "ROLLUP[$RUN_TIER]: total=$total passing=$pass failing=$fail vacuous=$vac (wiring=$vac_wiring dried-up=$vac_dried) -> $OUTDIR/rollup.json"
if [ "$RUN_TIER" = "fast" ]; then
  echo "  NOTE: FAST tier — local-only instruments (I1 I4 I7 I8 I9 I10 I14). The four"
  echo "        network ones (I2 I3 I5 I6) were NOT run; rollup.ok stays false until"
  echo "        a full run. This is an explicit subset, not a silent sample."
fi
if [ "$vac_wiring" -gt 0 ]; then
  echo "  NOTE: $vac_wiring vacuous(WIRING) — input not found where we looked. That is a"
  echo "        WIRING bug (wrong reports dir), NOT evidence the subject dried up."
fi
if [ "$total" -eq 0 ]; then
  echo "RESULT: FAIL — no instruments ran at all (the runner itself is vacuous)."
  exit 1
fi
if [ "$fail" -gt 0 ] || [ "$vac" -gt 0 ]; then
  echo "RESULT: FAIL — $fail failing, $vac vacuous. A vacuous instrument is a FAILURE, not a pass."
  if [ -n "$REMEDIES" ]; then
    echo "ONE THING THAT WOULD CLEAR EACH:"
    printf '%s' "$REMEDIES"
  fi
  exit 1
fi
echo "RESULT: PASS — all $total instruments measured something and found no violations."
exit 0
