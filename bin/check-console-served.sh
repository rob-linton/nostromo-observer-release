#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-console-served.sh — "is it actually on the operator's screen?"
#
# Operator, repeatedly: "Why do you keep telling me its done when it obviously is not."
#
# THE GAP THIS CLOSES. Every UX check in bin/ greps the working TREE. Not one of them fetches
# the console. Measured 2026-09-07: `grep -c curl` over the nine UX checks returns 0 for all
# nine, and five of them read a HARDCODED path into a different clone entirely. So a check can
# be green on code that is not on the operator's screen -- which is precisely the defect
# bin/check-deploy-current.sh was repaired for, closed for one check and for no other.
#
# WHAT THIS DOES. It fetches the SERVED console once, materialises those bytes as a viewer
# tree, and runs each existing check UNMODIFIED against them. The clauses are not
# reimplemented -- reimplementing them is how a runner drifts from the checks it claims to
# summarise, and then reports on something nobody else is measuring. Each check is copied into
# $SERVED/bin/ so the ones that derive their root from `dirname $0/..` pick up the served tree
# for free; the ones with a hardcoded absolute path have exactly that literal rewritten, and
# THE REWRITE IS ASSERTED TO HAVE LANDED before the check is trusted (an unrewritten copy
# would silently measure the tree again and report it as served).
#
# SOURCE vs RENDER, stated per item rather than blurred. A grep over served bytes proves the
# rule SHIPPED. It does not prove the page fits, that the bar renders purple, or that the badge
# is round -- for those the DOM must be laid out. Where a rendered measurement exists it comes
# from bin/flagbridge-gate.mjs (which already owns page_fits_viewport, including its "not
# measured is not a pass" discipline); where none exists the item says SOURCE so a reader can
# see which claims are weaker. Rust behaviour is not servable at all, so its deployment is
# answered by bin/check-deploy-current.sh -- does the running binary contain the commit.
#
# A MEASUREMENT THAT DID NOT RUN IS A FAILURE. Never a skip, never a silent green. That
# default is why the fit-to-window check was green over a page that scrolls.
#
# The console is TLS-only. Plain http returns HTTP 000, which reads like an outage.
#
# Exit: 0 every item holds on the SERVED console · 1 one or more do not · 2 CHECK_BROKEN.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
URL="${FLAGBRIDGE_URL:-https://127.0.0.1:8930}"
CONSOLE_HOME="${FLAGBRIDGE_HOME:-/home/reviewer/.nostromo-flag}"
RENDER="${FLAGBRIDGE_RENDER:-auto}"     # auto | off | <path to an existing verdict.json>
JSON_OUT="${FLAGBRIDGE_JSON:-}"

GREP() { command grep "$@"; }           # the shell may alias grep to ugrep

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
SERVED="$WORK/served"
mkdir -p "$SERVED/bin" "$SERVED/flagbridge/viewer/assets"

broken() { printf 'CHECK_BROKEN: %s\n' "$1"; exit 2; }

# ---- the item table -------------------------------------------------------------------
# name | served assets it needs | how the SERVED verdict is measured | gate check id (if any)
#   src  = the item also reads flagbridge/src (Rust) — not servable, deferred to the binary
# A check that ALREADY measures the served console is run NATIVELY, not through the
# fake-tree copy. check-bridge-fits-window renders https://127.0.0.1:8930 itself (--live) and
# calls $HERE/flagbridge-page-fit-measure.mjs; under a synthetic bin/ that helper is absent,
# node dies, and the check reports "does not fit" — a RED for the wrong reason, which is worse
# than a false green because a failure is normally trusted. Measured while building this.
ITEMS=(
  "check-bridge-fits-window|index|RENDER(native)|page_fits_viewport|native:--live"
  "check-purple-headers-only|index|SOURCE||tree"
  "check-ship-cards-collapsible|index,app|SOURCE||tree"
  "check-inbox-panel-band|index,app|SOURCE||tree"
  "check-right-panels-collapsible|index,app|SOURCE||tree"
  "check-tile-rows-and-cols|index,app|SOURCE||tree"
  "check-inbox-unread-badge|index,app|SOURCE||tree"
  "check-right-column-hideable|index,app|SOURCE||tree"
  "check-tile-full-ship-bridge|index,app,src|SOURCE+BINARY||tree"
)

# ---- fetch the served console ONCE ----------------------------------------------------
# Ten curls would let ten items disagree about what "the served console" is, mid-deploy.
fetch_note=""
app_ok=0; index_ok=0

code=$(curl -sk -m 20 -o "$SERVED/flagbridge/viewer/assets/app.js" -w '%{http_code}' "$URL/assets/app.js")
crc=$?
if [ "$crc" -ne 0 ]; then
  fetch_note="curl exit $crc on $URL/assets/app.js (TLS-only port; plain http gives 000 and reads like an outage)"
elif [ "$code" != "200" ]; then
  fetch_note="$URL/assets/app.js returned HTTP $code"
else
  app_ok=1
fi

# index.html is behind the session gate, so this logs in. The password is read into a
# variable and POSTed via `-d @-`; it is never echoed and never on a command line.
JAR="$WORK/jar"
pass="$(sudo -n cat "$CONSOLE_HOME/env" 2>/dev/null | sed -n 's/^FLAGBRIDGE_PASS=//p' | sed -e 's/^"//' -e 's/"$//' | head -1)"
[ -n "$pass" ] || pass="${FLAGBRIDGE_PASS:-}"
if [ -n "$pass" ]; then
  body="$(python3 -c 'import json,sys;print(json.dumps({"password":sys.argv[1]}))' "$pass")"
  unset pass
  lcode=$(printf '%s' "$body" | curl -sk -m 20 -c "$JAR" -H 'content-type: application/json' \
            -d @- -o /dev/null -w '%{http_code}' "$URL/login")
  unset body
  if [ "$lcode" = "200" ]; then
    icode=$(curl -sk -m 20 -b "$JAR" -o "$SERVED/flagbridge/viewer/index.html" -w '%{http_code}' "$URL/")
    if [ "$icode" = "200" ]; then index_ok=1; else fetch_note="$fetch_note; GET / returned HTTP $icode"; fi
  else
    fetch_note="$fetch_note; login returned HTTP $lcode"
  fi
else
  fetch_note="$fetch_note; no console password available (sudo -n cat $CONSOLE_HOME/env, or FLAGBRIDGE_PASS)"
fi

app_sha="-"; index_sha="-"
[ "$app_ok" = 1 ]   && app_sha=$(sha256sum "$SERVED/flagbridge/viewer/assets/app.js" | cut -c1-12)
[ "$index_ok" = 1 ] && index_sha=$(sha256sum "$SERVED/flagbridge/viewer/index.html" | cut -c1-12)
tree_app_sha=$(sha256sum "$REPO/flagbridge/viewer/assets/app.js" 2>/dev/null | cut -c1-12)
tree_index_sha=$(sha256sum "$REPO/flagbridge/viewer/index.html" 2>/dev/null | cut -c1-12)

echo "=== is it on the operator's screen? ==="
printf '        console      %s\n' "$URL"
printf '        app.js       served %s   tree %s   %s\n' "$app_sha" "$tree_app_sha" \
  "$([ "$app_sha" = "$tree_app_sha" ] && echo same || echo DIFFERENT)"
printf '        index.html   served %s   tree %s   %s\n' "$index_sha" "$tree_index_sha" \
  "$([ "$index_sha" = "$tree_index_sha" ] && echo same || echo DIFFERENT)"
[ -n "$fetch_note" ] && printf '        fetch        %s\n' "${fetch_note# ; }"
# BASE CURRENCY. The TREE column is only worth reading if the checkout is current: a tree 3
# commits behind reports FAIL for work that merged, and the table then blames the console for
# the checkout's staleness (observed while building this). The fetch is PART of the
# disclosure -- a comparison against a stale local ref cannot tell "current" from "could not
# look". This never fails the run; it labels the column so a reader knows what it describes.
git -C "$REPO" fetch origin main --quiet 2>/dev/null
tree_fetch_rc=$?
if [ "$tree_fetch_rc" -ne 0 ]; then
  printf '        tree age     UNKNOWN — git fetch exited %s, so "behind origin/main" could not be measured\n' "$tree_fetch_rc"
else
  behind=$(git -C "$REPO" rev-list --count HEAD..origin/main 2>/dev/null)
  if [ "${behind:-0}" -gt 0 ]; then
    printf '        tree age     %s commit(s) BEHIND origin/main — the TREE column describes a STALE checkout, not merged work\n' "$behind"
  else
    printf '        tree age     current with origin/main (%s)\n' "$(git -C "$REPO" rev-parse --short origin/main)"
  fi
fi
nhard=$(GREP -lF 'src/nostromo-observer' "$HERE"/check-{bridge-fits-window,purple-headers-only,ship-cards-collapsible,inbox-panel-band,right-panels-collapsible,tile-rows-and-cols,inbox-unread-badge,right-column-hideable,tile-full-ship-bridge}.sh 2>/dev/null | wc -l)
printf '        tree column  normalised to %s (%s of 9 checks hardcode a different clone and would otherwise be measuring it)\n' "$REPO" "$nhard"

# ---- is the deployed BINARY current? (the only answer for non-servable Rust) -----------
bin_verdict="NOT_MEASURED"; bin_detail="deploy-currency check did not run"
if [ -x "$HERE/check-deploy-current.sh" ]; then
  dc_out=$(bash "$HERE/check-deploy-current.sh" 2>&1); dc_rc=$?
  case "$dc_rc" in
    0) bin_verdict="CURRENT"; bin_detail=$(printf '%s' "$dc_out" | tail -1 | cut -c1-150) ;;
    1) bin_verdict="STALE";   bin_detail=$(printf '%s' "$dc_out" | tail -1 | cut -c1-150) ;;
    *) bin_verdict="BROKEN";  bin_detail=$(printf '%s' "$dc_out" | tail -1 | cut -c1-150) ;;
  esac
fi
printf '        binary       %s — %s\n' "$bin_verdict" "$bin_detail"

# The Rust half of an item is "on screen" exactly when the running binary contains the
# commit. If it does, the tree's src is a faithful stand-in and is materialised; if it does
# not, src is left ABSENT so the clause fails rather than reading a tree nobody is serving.
if [ "$bin_verdict" = "CURRENT" ]; then
  mkdir -p "$SERVED/flagbridge/src"
  cp -r "$REPO/flagbridge/src/." "$SERVED/flagbridge/src/" 2>/dev/null
fi

# ---- the rendered measurement ---------------------------------------------------------
VERDICT_JSON=""
if [ "$RENDER" = "off" ]; then
  render_note="disabled (FLAGBRIDGE_RENDER=off) — render-measured items report NOT MEASURED, which is a FAIL"
elif [ "$RENDER" != "auto" ] && [ -f "$RENDER" ]; then
  VERDICT_JSON="$RENDER"; render_note="read from $RENDER"
else
  gate_log="$WORK/gate.log"
  if FLAGBRIDGE_GATE_URL="$URL" timeout "${FLAGBRIDGE_GATE_TIMEOUT:-900}" bash "$HERE/flagbridge-gate.sh" >"$gate_log" 2>&1; then :; fi
  VERDICT_JSON=$(GREP -oE '^verdict: .*' "$gate_log" | tail -1 | sed 's/^verdict: //')
  if [ -n "$VERDICT_JSON" ] && [ -f "$VERDICT_JSON" ]; then
    render_note="measured by flagbridge-gate.mjs against $URL -> $VERDICT_JSON"
  else
    VERDICT_JSON=""; render_note="the gate produced no verdict.json ($(tail -1 "$gate_log" | cut -c1-110))"
  fi
fi
printf '        render       %s\n' "$render_note"
echo

# ---- run each item, TREE and SERVED ----------------------------------------------------
ROWS="$WORK/rows.tsv"; : >"$ROWS"
overall=0; measured=0

for spec in "${ITEMS[@]}"; do
  IFS='|' read -r name needs how gate_id mode <<<"$spec"
  script="$HERE/$name.sh"
  if [ ! -x "$script" ]; then
    printf '%s\t%s\tMISSING\tMISSING\t%s\tno such check script: %s\n' "$name" "$how" "$how" "$script" >>"$ROWS"
    overall=1; continue
  fi

  if [ "${mode%%:*}" = "native" ]; then
    nargs="${mode#native:}"
    # A native check hardcodes its own live target. If this runner was pointed somewhere else
    # (a rehearsal rig, a fixture), running it anyway would measure the REAL console and file
    # the answer under the rig — the wrong-subject defect, committed by the runner built to
    # expose it. Refuse and say so.
    if [ "$URL" != "https://127.0.0.1:8930" ]; then
      tv="n/a"; tdetail="native check, no separate tree verdict"
      sv=NOT_MEASURED
      sdetail="this check targets https://127.0.0.1:8930 internally, but the runner was pointed at $URL — it was NOT run, because its answer would describe a different console than this table claims to"
      case "$sv" in PASS) ;; *) overall=1 ;; esac
      measured=$((measured+1))
      printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$how(not run)" "$tv" "$sv" "$sdetail" >>"$ROWS"
      continue
    fi
    nout=$(bash "$script" $nargs 2>&1); nrc=$?
    case "$nrc" in 0) sv=PASS ;; 2) sv=BROKEN ;; *) sv=FAIL ;; esac
    sdetail=$(printf '%s' "$nout" | GREP -E '^(FAIL|PASS|CHECK_BROKEN)' | head -2 | tr '\n' ' ' | cut -c1-200)
    [ -n "$sdetail" ] || sdetail=$(printf '%s' "$nout" | head -1 | cut -c1-200)
    tv="n/a"; tdetail="this check measures the DEPLOYED console by design, so it has no separate tree verdict"
  else
  # --- TREE verdict, NORMALISED to THIS clone.
  # Five of these checks hardcode /home/reviewer/src/nostromo-observer, so run
  # bare they read the CONTROLLER's checkout while the SERVED column describes the live
  # console. Comparing those two answers a question nobody asked. The same rewrite used for
  # the served copy is applied here against $REPO, so both columns name the same subject and
  # a divergence means what it appears to mean.
  tcopy="$WORK/tree-bin/$name.sh"; mkdir -p "$WORK/tree-bin"
  sed "s|/home/reviewer/src/nostromo-observer|$REPO|g" "$script" >"$tcopy"; chmod +x "$tcopy"
  # The tree copy must sit where `dirname $0/..` still resolves to $REPO, so it is run from
  # a bin/ directory inside the real repo root rather than the scratch dir.
  tcopy2="$REPO/bin/.served-runner-tree-$name.sh"; cp "$tcopy" "$tcopy2"; chmod +x "$tcopy2"
  if GREP -qF 'src/nostromo-observer' "$tcopy2"; then
    tv=BROKEN; tout="the tree-normalisation rewrite did NOT land"
  else
    tout=$(bash "$tcopy2" 2>&1); trc=$?
    case "$trc" in 0) tv=PASS ;; 2) tv=BROKEN ;; *) tv=FAIL ;; esac
  fi
  rm -f "$tcopy2"
  tdetail=$(printf '%s' "$tout" | GREP -E '^(FAIL|PASS|CHECK_BROKEN)' | head -2 | tr '\n' ' ' | cut -c1-200)
  [ -n "$tdetail" ] || tdetail=$(printf '%s' "$tout" | head -1 | cut -c1-200)

  # --- SERVED verdict: same script, pointed at the fetched bytes.
  need_index=0; need_app=0; case "$needs" in *index*) need_index=1 ;; esac; case "$needs" in *app*) need_app=1 ;; esac
  sv=""; sdetail=""
  if [ "$need_index" = 1 ] && [ "$index_ok" != 1 ]; then
    sv=NOT_MEASURED; sdetail="index.html could not be fetched from $URL — not a pass"
  elif [ "$need_app" = 1 ] && [ "$app_ok" != 1 ]; then
    sv=NOT_MEASURED; sdetail="assets/app.js could not be fetched from $URL — not a pass"
  else
    copy="$SERVED/bin/$name.sh"
    # Rewrite ONLY the hardcoded clone literal. Checks that derive their root from
    # `dirname $0/..` need no rewrite at all, because the copy lives in $SERVED/bin.
    sed "s|/home/reviewer/src/nostromo-observer|$SERVED|g" "$script" >"$copy"
    chmod +x "$copy"
    # CONFIRM THE REWRITE LANDED. A copy still naming the real clone would measure the tree
    # and report it as served — the exact laundering this runner exists to stop.
    if GREP -qF 'src/nostromo-observer' "$copy"; then
      sv=BROKEN; sdetail="the served-tree rewrite did NOT land — copy still references the real clone, so its verdict would be a tree read mislabelled as served"
    else
      sout=$(bash "$copy" 2>&1); src=$?
      case "$src" in 0) sv=PASS ;; 2) sv=BROKEN ;; *) sv=FAIL ;; esac
      # A check that could not RUN did not measure anything. Reporting that as FAIL is a red
      # for the wrong reason, and a wrong red is worse than a false green because a failure
      # is normally believed. Any interpreter/module/command miss is BROKEN.
      if printf '%s' "$sout" | GREP -qE "Cannot find module|No such file or directory|command not found|ModuleNotFoundError|internal/modules/cjs/loader"; then
        sv=BROKEN
        sdetail="the copy could not RUN under the served tree (missing helper/interpreter), so nothing was measured: $(printf '%s' "$sout" | GREP -oE "Cannot find module[^\n]*|[^ ]*: command not found|No such file or directory[^\n]*" | head -1 | cut -c1-120)"
      fi
      sdetail=$(printf '%s' "$sout" | GREP -E '^(FAIL|PASS|CHECK_BROKEN)' | head -2 | tr '\n' ' ' | cut -c1-220)
      [ -n "$sdetail" ] || sdetail=$(printf '%s' "$sout" | head -1 | cut -c1-220)
    fi
  fi

  fi

  # --- fold in the rendered measurement, where the property is one the eye judges.
  how_shown="$how"
  if [ -n "$gate_id" ]; then
    if [ -n "$VERDICT_JSON" ]; then
      gres=$(python3 - "$VERDICT_JSON" "$gate_id" <<'PY'
import json,sys
try:
    v=json.load(open(sys.argv[1]))
except Exception as e:
    print("BROKEN\tcannot read verdict.json: %s" % e); raise SystemExit
want=sys.argv[2]
hits=[]
def walk(o):
    if isinstance(o,dict):
        i=o.get("id")
        if isinstance(i,str) and i.endswith(want):
            hits.append(o)
        for x in o.values(): walk(x)
    elif isinstance(o,list):
        for x in o: walk(x)
walk(v)
if not hits:
    print("BROKEN\tno check id ending '%s' in verdict.json — the rendered measurement did not run, which is not a pass" % want)
else:
    bad=[h for h in hits if not h.get("pass")]
    ev="; ".join((h.get("id","?")+": "+str(h.get("detail",""))[:90]) for h in (bad or hits)[:3])
    print(("FAIL\t" if bad else "PASS\t") + ("%d/%d rendered case(s) failed :: " % (len(bad),len(hits)) if bad else "%d rendered case(s) :: " % len(hits)) + ev)
PY
)
      grv=${gres%%$'\t'*}; grd=${gres#*$'\t'}
      case "$grv" in
        PASS)   [ "$sv" = PASS ] || : ;;
        FAIL)   sv=FAIL ;;
        BROKEN) [ "$sv" = PASS ] && sv=BROKEN ;;
      esac
      sdetail="$sdetail || RENDER $grv: $grd"
    else
      sv=NOT_MEASURED
      sdetail="$sdetail || RENDER NOT MEASURED ($render_note) — a rendered property this runner could not measure is a FAIL, not a pass"
      how_shown="$how(render missing)"
    fi
  fi

  # --- the Rust half, for the one item that has one.
  case "$how" in
    *BINARY*)
      sdetail="$sdetail || BINARY $bin_verdict"
      if [ "$bin_verdict" != "CURRENT" ]; then sv=$([ "$sv" = PASS ] && echo FAIL || echo "$sv"); fi
      ;;
  esac

  case "$sv" in PASS) ;; *) overall=1 ;; esac
  measured=$((measured+1))
  if [ "$tv" != "$sv" ]; then sdetail="TREE[$tv]: $tdetail  ||  SERVED[$sv]: $sdetail"; fi
  printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$how_shown" "$tv" "$sv" "$sdetail" >>"$ROWS"
done

# NON-VACUITY. A runner that measured nothing must not exit 0 -- a check that reports success
# exactly when it has stopped working is the failure this repo keeps rediscovering.
if [ "$measured" -lt 9 ]; then
  broken "only $measured item(s) were exercised; the table is meant to cover 9 and a short table reads as coverage it does not have"
fi

printf '%-32s %-22s %-8s %-14s %s\n' ITEM "MEASURED-ON" TREE SERVED EVIDENCE
printf '%-32s %-22s %-8s %-14s %s\n' "$(printf '%.0s-' {1..32})" "$(printf '%.0s-' {1..22})" "--------" "$(printf '%.0s-' {1..14})" "--------"
while IFS=$'\t' read -r n h t s d; do
  printf '%-32s %-22s %-8s %-14s %s\n' "$n" "$h" "$t" "$s" "$d"
done <"$ROWS"

if [ -n "$JSON_OUT" ]; then
  python3 - "$ROWS" "$JSON_OUT" "$URL" "$app_sha" "$index_sha" "$tree_app_sha" "$tree_index_sha" "$bin_verdict" <<'PY'
import json,sys
rows=[]
for line in open(sys.argv[1]):
    p=line.rstrip("\n").split("\t")
    if len(p)>=5:
        rows.append(dict(item=p[0],measured_on=p[1],tree=p[2],served=p[3],evidence=p[4]))
json.dump(dict(url=sys.argv[3],served_app_sha=sys.argv[4],served_index_sha=sys.argv[5],
               tree_app_sha=sys.argv[6],tree_index_sha=sys.argv[7],binary=sys.argv[8],
               items=rows), open(sys.argv[2],"w"), indent=2)
PY
  echo; echo "json: $JSON_OUT"
fi

echo
div=$(while IFS=$'\t' read -r n h t s d; do [ "$t" != "$s" ] && echo "$n"; done <"$ROWS")
if [ -n "$div" ]; then
  echo "TREE and SERVED DISAGREE on: $(echo "$div" | tr '\n' ' ')"
  echo "  a green in the tree is not a green on the operator's screen -- that gap is the whole point of this runner."
fi
if [ "$overall" = 0 ]; then
  echo "PASS: every item holds on the SERVED console at $URL"
else
  echo "FAIL: one or more items do not hold on the SERVED console at $URL"
fi
exit "$overall"
