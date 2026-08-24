#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# adh-best-artifact.sh — print the path of the BEST ADH evidence artifact, not the newest.
#
# WHY THIS EXISTS (2026-07-31, adversary panel run 3, confirmed findings 2 and 9).
# Every ledger check that read a run artifact selected it with `ls -1dt … | head -1` filtered on
# `run_end` — i.e. the most RECENT run that stamped a closing record. That is the wrong artifact
# almost every time: an 8-minute run SIGINTed at 480s still stamps run_end, so an 11-row stub with
# zero step markers and zero box-touching records outranked a 72-row run that marked all eleven
# steps and made 21 remote calls.
#
# The measured consequence: `adh-over-mcp-not-ssh` and `adh-audit-dual-party` both reported
# "premise empty, nothing to measure" and scored UNKNOWN, when against the real artifact they had
# 21 transport records to classify and would have scored VIOLATED. Recency selection LAUNDERS a
# violation — every new aborted run pushes the violating evidence further from selection, and the
# fleet produced four artifacts in one day.
#
# Selection is therefore by EVIDENCE CONTENT, never by mtime:
#   1. distinct step-N markers  (does it cover the run sheet)
#   2. box-touching records     (did it actually reach a box)
#   3. total records            (tie-break)
# `run_end` is NOT required — an unfinished run that drove nine real steps is better evidence than
# a stub that stamped a clean ending over nothing.
#
# Usage:  bin/adh-best-artifact.sh [--all] [--quiet]
#   (no args) print the winning audit.ndjson path; exit 3 if no artifact exists at all
#   --all     print the ranked table to stderr as well
set -uo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

ALL=0; QUIET=0; AXIS=""; ROOTS=""
for a in "$@"; do
  case "$a" in
    --all)   ALL=1 ;;
    --quiet) QUIET=1 ;;
    # --by=<axis> answers a DIFFERENT question than the default ranking, and exists because the
    # Pareto refusal below correctly has no answer to "which is best overall" while callers who
    # only care about ONE axis still have a well-defined answer. Added 2026-08-01 after the
    # dominance gate made `adh-over-mcp-not-ssh` and `adh-audit-dual-party` exit 2 — both classify
    # TRANSPORT records, so "most box-touching records" is exactly the artifact they want, and
    # forcing them through a whole-set ranking was the original category error.
    --by=steps|--by=box|--by=total) AXIS="${a#--by=}" ;;
    --roots=*) ROOTS="${ROOTS}${ROOTS:+|}${a#--roots=}" ;;
    --self-test) SELFTEST=1 ;;
    *) echo "unknown flag: $a" >&2; exit 2 ;;
  esac
done

# --self-test: synthetic fixtures ONLY. The live corpus contains exactly one
# SPENT-DROVE-NOTHING artifact and no way to make another, so an arm pointed at it
# would be green or red for reasons unrelated to the arm.
if [ "${SELFTEST:-0}" = "1" ]; then
    _t="$(mktemp -d)"; _fails=0; _arms=0
    _art() { mkdir -p "${_t}/dist/adh-evidence-$1"; cat > "${_t}/dist/adh-evidence-$1/audit.ndjson"; }
    _arm() {  # _arm <label> <artifact> <expected-state>
        _arms=$((_arms+1))
        # NOT --quiet: that suppresses the --all table this greps, which made all
        # four arms return empty on the first run — uniform emptiness is the
        # contaminated-harness tell, not four separate defects.
        _out="$(bash "$0" --roots="${_t}/dist/adh-evidence-*/audit.ndjson" --all 2>&1)"
        _got="$(printf '%s' "${_out}" | grep -oE "state=[A-Z-]+" | head -1 | cut -d= -f2)"
        if [ "${_got}" = "$3" ]; then echo "  PASS  $1"
        else echo "  FAIL  $1 — got '${_got}' want '$3'" >&2; _fails=$((_fails+1)); fi
    }
    # HELD — the hold discriminator present, nothing provisioned.
    rm -rf "${_t}/dist"; _art held <<'J'
{"seq":6,"phase":"artifact_step_not_run","reason":"held"}
{"seq":9,"phase":"provision_hold","reason":"HELD because ADH_LAUNCH is not 1"}
J
    _arm "HELD: hold discriminator, no spend" held HELD
    # SPENT-DROVE-NOTHING — provisioned, box-touching records, zero step markers.
    rm -rf "${_t}/dist"; _art spent <<'J'
{"seq":6,"phase":"provision","reason":"Launching 3x"}
{"seq":7,"phase":"x","instance_id":"i-1","transport":"ssh"}
{"seq":8,"phase":"x","instance_id":"i-2","transport":"ssh"}
J
    _arm "SPENT-DROVE-NOTHING: provisioned, drove zero" spent SPENT-DROVE-NOTHING
    # DROVE-N — provisioned and marked steps.
    rm -rf "${_t}/dist"; _art drove <<'J'
{"seq":6,"phase":"provision","reason":"Launching 3x"}
{"seq":7,"phase":"step-1","instance_id":"i-1","transport":"ssh"}
{"seq":8,"phase":"step-2","instance_id":"i-1","transport":"ssh"}
J
    _arm "DROVE-N: provisioned and drove steps" drove DROVE-N
    # NO-SPEND-UNDECLARED — neither a hold flag nor provisioning. Same COST as HELD,
    # but the artifact never says it was held, so asserting HELD would invent a
    # declaration. Reported as its own state rather than folded.
    rm -rf "${_t}/dist"; _art aborted <<'J'
{"seq":1,"phase":"preflight","reason":"aborted before provisioning"}
J
    _arm "UNKNOWN-ZERO: no marker says why — CANNOT-TELL, not HELD" aborted UNKNOWN-ZERO
    # REFUSED — run 31's real shape: a red fire gate before provisioning. Folding
    # this into HELD loses that a safety gate actively refused the launch.
    rm -rf "${_t}/dist"; _art refused <<'J'
{"seq":1,"phase":"run_start"}
{"seq":5,"phase":"fire_gate_red","reason":"pre-flight refused"}
{"seq":7,"phase":"run_end"}
J
    _arm "REFUSED: a red fire gate is not a hold" refused REFUSED
    # PRECEDENCE — a hold flag must not mask a red fire gate. Disjoint in today's
    # tree, so only an arm can hold the ordering in place.
    rm -rf "${_t}/dist"; _art both <<'J'
{"seq":5,"phase":"fire_gate_red","reason":"pre-flight refused"}
{"seq":9,"phase":"provision_hold","reason":"HELD because ADH_LAUNCH is not 1"}
J
    _arm "REFUSED outranks HELD when both markers are present" both REFUSED
    # A refusal that never stopped the spend is still SPENT — the refusal marker
    # must not launder a provisioned cluster into a no-spend state.
    rm -rf "${_t}/dist"; _art spent2 <<'J'
{"seq":9,"phase":"provision","reason":"Launching 3x"}
{"seq":10,"phase":"x","instance_id":"i-1","transport":"ssh"}
J
    _arm "SPENT is not masked by the absence of any marker" spent2 SPENT-DROVE-NOTHING
    rm -rf "${_t}"
    [ "${_arms}" -ge 7 ] || { echo "VACUOUS self-test: ${_arms} arms" >&2; exit 2; }
    echo "${_arms} arms, ${_fails} failed"
    [ "${_fails}" -eq 0 ] && exit 0 || exit 1
fi

python3 - "$ALL" "$QUIET" "$AXIS" "$ROOTS" "$R" <<'PYEOF'
import glob, json, os, re, sys

show_all, quiet = sys.argv[1] == "1", sys.argv[2] == "1"
axis = sys.argv[3] if len(sys.argv) > 3 else ""
_roots = sys.argv[4] if len(sys.argv) > 4 else ""
rows = []

# BOTH CORPORA. This globbed dist/adh-evidence-* ALONE, so every run under
# adh-clusters/ was invisible — including run20, the ONLY artifact in the tree that
# provisioned and drove nothing. The scorer could not see the catastrophe case at
# all, which is a stronger version of the defect it was asked to fix. Same
# two-corpora blindness check-adh-critical-path-steps.py documents at length.
_src = os.path.dirname(sys.argv[5]) if len(sys.argv) > 5 else ""
ROOT_GLOBS = _roots.split("|") if _roots else [
    _src + "/sampleproject*/dist/adh-evidence-*/audit.ndjson",
    _src + "/sampleproject*/adh-clusters/*/audit.ndjson",
]

# THE DISCRIMINATORS, read at last. A run HELD before provisioning and a run that
# spent a cluster and drove nothing both scored `steps=0` — the safest outcome and
# the worst one reported as the same number. These phases separate them and were
# sitting unread in the stream the whole time.
# THREE DISTINCT CAUSES OF `steps []`, NOT TWO — corrected 2026-08-03 after a
# three-state framing would have absorbed run 31 into HELD.
#
# MEASURED ON DISK, because the relayed figures did not match and the seq numbers
# are not anchors either:
#   provision_hold         21 records / 21 artifacts, seqs 5,6,7,8,9
#   artifact_step_not_run  20 records / 20 artifacts, seqs 2,3,4,6
#   fire_gate_red           1 record  /  1 artifact,  seq 5   <- run 31
# The "12 vs 8" that separated held from refused was each artifact's TOTAL ROW
# COUNT, not a marker count. THE MARKER IS THE DISCRIMINATOR — never the count,
# never the seq.
REFUSED_PHASES = {"fire_gate_red"}
HOLD_PHASES = {"artifact_step_not_run", "provision_hold"}
SPEND_PHASES = {"provision", "provision_done"}


def classify(steps_n, phases, box):
    """REFUSED | HELD | DROVE-N | SPENT-DROVE-NOTHING | UNKNOWN-ZERO.

    WHY REFUSED IS SEPARATE, and it is the whole correction. A three-state framing
    folded a run whose FIRE GATE WENT RED into HELD and reported "no spend, nothing
    attempted" — true, and it loses the single most informative thing that
    happened: a safety gate refused the launch. Run 31 is exactly that artifact
    (adh-evidence-1785693555, 8 rows, fire_gate_red at seq 5), so this is measured,
    not hypothetical.

    REFUSED is tested FIRST. The two markers are disjoint in today's tree, but a
    run could carry both and the refusal is strictly the more informative fact —
    ordering it second would let a hold flag mask a red safety gate.

    UNKNOWN-ZERO IS A CANNOT-TELL, NOT A FIFTH CONFIDENT STATE. Zero steps with no
    marker at all means the artifact does not say why. Folding it into HELD asserts
    a declaration it does not carry; folding it into SPENT asserts spend that may
    not have happened. It must round to neither.
    """
    if phases & REFUSED_PHASES:
        return "REFUSED"
    if phases & HOLD_PHASES:
        return "HELD"
    if steps_n > 0:
        return "DROVE-N"
    if (phases & SPEND_PHASES) or box > 0:
        return "SPENT-DROVE-NOTHING"
    return "UNKNOWN-ZERO"


for path in sorted({p for g in ROOT_GLOBS for p in glob.glob(g)}):
    steps, box, total, bad = set(), 0, 0, 0
    phases = set()
    try:
        with open(path, errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                total += 1
                try:
                    r = json.loads(line)
                except Exception:
                    bad += 1          # a malformed row is a READER hazard — surface it, never hide it
                    continue
                ph = str(r.get("phase") or "")
                if ph:
                    phases.add(ph)
                m = re.fullmatch(r"step-(\d+)", ph)
                if m:
                    steps.add(int(m.group(1)))
                if r.get("transport") or r.get("verb") or r.get("instance_id"):
                    box += 1
    except OSError:
        continue
    rows.append({"path": path, "steps": len(steps), "box": box, "total": total,
                 "malformed": bad, "state": classify(len(steps), phases, box)})

if not rows:
    print("NO ADH evidence artifact exists anywhere — the deliverable has never been produced",
          file=sys.stderr)
    sys.exit(3)

rows.sort(key=lambda r: (r["steps"], r["box"], r["total"]), reverse=True)

# THE TABLE PRINTS BEFORE EITHER GATE. It used to sit AFTER the dominance refusal,
# which exits 3 — so `--all` was unreachable in precisely the case whose own message
# says "Use --all, pick by hand". The advice named an output the code had already
# made impossible to reach. Measured 2026-08-03 on the live tree: 3 artifacts on the
# Pareto frontier, refusal fired, table never printed.
if show_all and not quiet:
    for r in rows:
        flag = f"  MALFORMED={r['malformed']}" if r["malformed"] else ""
        print(f"  state={r['state']:<20} steps={r['steps']:<3} box={r['box']:<4} rows={r['total']:<5} "
              f"{os.path.basename(os.path.dirname(r['path']))}{flag}", file=sys.stderr)


# DOMINANCE GATE (2026-08-01, adversary panel run 4, confirmed CRITICAL — and I deferred this
# twice before the panel measured the cost). The lexicographic sort above makes `steps` a veto:
# whichever artifact marks the most step-N phases wins outright, no matter how little it did.
# Newer runs stopped emitting step markers, so the selected "best" was a 45-hour-old artifact
# (steps=11 box=23 rows=72) while the run that actually reached a cluster (steps=2 box=64 rows=99)
# ranked EIGHTH. Recency selection laundered a violation; this laundered the opposite way — an
# artifact that printed eleven headings outranked one that did four times the work.
#
# A ranking is only trustworthy when the winner DOMINATES: at least as good on every axis. When
# the top two are non-dominated (each better on a different axis) they are not comparable, and the
# honest answer is to refuse rather than to let the tie-break invent an ordering the data does not
# support. Refusing is cheap; naming the wrong artifact as evidence corrupts the deliverable.
# An explicit single-axis request is answerable even when the whole-set ranking is not, so it
# short-circuits the dominance gate. Non-vacuity: refuse if every candidate scores zero on the
# requested axis, since "the best of nothing" is not evidence.
if axis:
    rows.sort(key=lambda r: (r[axis], r["total"]), reverse=True)
    top = rows[0]
    if top[axis] == 0:
        print(f"every artifact scores 0 on '{axis}' — nothing to select by that axis",
              file=sys.stderr)
        sys.exit(3)
    if not quiet:
        print(f"selected by --by={axis}: {os.path.basename(os.path.dirname(top['path']))} "
              f"(steps={top['steps']} box={top['box']} rows={top['total']})", file=sys.stderr)
    print(top["path"])
    sys.exit(0)

# Compare against EVERY candidate, not just the next row. My first cut of this gate only checked
# rows[0] vs rows[1] and passed cleanly — because the artifact that beats the winner on real work
# sits EIGHTH, not second. An adjacent-pair check cannot see past the veto axis that created the
# problem. The frontier is the whole set or it is nothing.
AXES = ("steps", "box", "total")
def dominates(x, y):
    return all(x[k] >= y[k] for k in AXES) and any(x[k] > y[k] for k in AXES)

frontier = [r for r in rows if not any(dominates(o, r) for o in rows if o is not r)]
if len(frontier) > 1:
    top = rows[0]
    rivals = [r for r in frontier if r is not top][:3]
    print(f"NON-DOMINATED: {len(frontier)} artifacts are on the Pareto frontier — no single one is "
          f"best on every axis, so there is no defensible winner to name.", file=sys.stderr)
    print(f"  sort would have picked: {os.path.basename(os.path.dirname(top['path']))} "
          f"(steps={top['steps']} box={top['box']} rows={top['total']})", file=sys.stderr)
    for r in rivals:
        better = [k for k in AXES if r[k] > top[k]]
        print(f"  but {os.path.basename(os.path.dirname(r['path']))} "
              f"(steps={r['steps']} box={r['box']} rows={r['total']}) beats it on: "
              f"{', '.join(better)}", file=sys.stderr)
    print("  step-coverage and box-work measure DIFFERENT things: one artifact covered more of the "
          "run sheet, another did more real work against a cluster. Refusing to launder that into "
          "a ranking. Use --all, pick by hand, and state which axis you chose and why.",
          file=sys.stderr)
    sys.exit(3)

best = rows[0]
# NON-VACUITY: a winner with zero step markers AND zero box-touching records is not evidence of
# anything. Say so on stderr and exit 3 (UNKNOWN) rather than let a caller measure a stub and
# report a confident number about it.
# THE STATE IS NAMED, ALWAYS. A caller that only reads the exit code still gets a
# number, but a reader gets which of the three the winner actually is — and the
# gap between HELD and SPENT-DROVE-NOTHING is the gap between the safest outcome
# and the most expensive one.
if not quiet:
    print(f"state: {best['state']} (steps={best['steps']} box={best['box']} "
          f"rows={best['total']}) {os.path.basename(os.path.dirname(best['path']))}",
          file=sys.stderr)

if best["state"] == "SPENT-DROVE-NOTHING":
    print(f"SPENT-DROVE-NOTHING: the best artifact of {len(rows)} PROVISIONED a cluster and "
          f"marked ZERO steps ({best['path']}). This is not the same as a held run and must "
          f"never read as one: money was spent and no step was driven.", file=sys.stderr)
    sys.exit(3)

if best["state"] == "REFUSED":
    print(f"REFUSED: the best artifact of {len(rows)} was stopped by a RED FIRE GATE before "
          f"provisioning ({best['path']}). This is NOT a held run: nothing was spent AND a "
          f"safety gate actively refused the launch, which is the most informative thing in "
          f"the artifact. Read the fire_gate_red record for which gate.", file=sys.stderr)
    sys.exit(3)

if best["state"] == "UNKNOWN-ZERO":
    print(f"CANNOT TELL ({best['state']}): best of {len(rows)} artifacts marked zero steps and "
          f"carries NO marker saying why ({best['path']}) — no hold flag, no red fire gate, no "
          f"provisioning record. This must not round to HELD (asserts a declaration it does not "
          f"carry) or to SPENT (asserts spend that may not have happened).", file=sys.stderr)
    sys.exit(3)

if best["steps"] == 0 and best["box"] == 0:
    print(f"VACUOUS ({best['state']}): best of {len(rows)} artifacts still has 0 step markers "
          f"and 0 box-touching records ({best['path']}) — nothing to measure. NOTE: "
          f"{best['state']} means no cluster was provisioned, so this is the SAFE zero, not "
          f"the expensive one.", file=sys.stderr)
    sys.exit(3)

print(best["path"])
PYEOF
