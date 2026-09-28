#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-rerun-receipt — record that somebody INDEPENDENTLY re-ran a green claim.
#
# WHY THIS EXISTS. I7 `claim-vs-rerun` has been red all night: green claims get relayed
# onward and the relay adds authority without adding evidence. CLAUDE.md: "a controller
# endorsement is NOT a second observation". The fix cannot be "remember to write a receipt" —
# that is the resolution that keeps failing. This makes a conforming receipt one command.
#
# WHAT INDEPENDENCE MEANS HERE, and what it does NOT.
#
#   self          `by` is the claimant. Proves NOTHING about the claim — only that the
#                 claimant can repeat itself. This script REFUSES to record it as
#                 corroborating; it writes the row marked `self` and exits 3.
#   reproduced    a DIFFERENT actor ran the SAME command. Establishes the claim is
#                 reproducible by a second party: it was not fabricated, mistyped, or true
#                 only in the claimant's dirty working tree. Does NOT establish that the
#                 command measures the right property.
#   corroborated  a different actor AND a DIFFERENT ORACLE — a command that tests the same
#                 property by another route (read the source at HEAD instead of the PR body;
#                 probe a second instance; ask `gh pr checks` instead of re-running the
#                 suite). Catches a wrong script, which `reproduced` cannot.
#
# THE LIMIT, STATED IN EVERY ROW THIS WRITES. No tier proves the claim is CORRECT. If the
# underlying check cannot fail, re-running it — by anyone, by any route — reproduces the same
# wrong green. Two such checks were found in this repo on 2026-09-07 (a superset check that
# passed when pointed at itself; a matcher satisfied by a ship card). A receipt is evidence
# that a second party measured the same thing, not that the thing measured is the right one.
#
# AND `by` IS SELF-DECLARED. Within one trusted fleet nothing here is cryptographic; a
# determined claimant could write any name. What IS mechanically recorded is the working
# tree, the git HEAD, the measured exit status and the output hash — enough that a reviewer
# can see whether a re-run was genuinely independent rather than take the word for it.
#
# RUN THE COMMAND THE CLAIM ACTUALLY MADE. Learned on this tool's first real use: #392
# claimed "shellcheck -S warning clean"; re-running bare `shellcheck` (default severity,
# which includes info-level SC2317) exited 1, and the receipt read as "the claim does not
# reproduce" when w2's claim was true as stated. A receipt that runs a STRICTER command than
# the one claimed falsely impugns a correct claim — the mirror image of a self-receipt
# falsely supporting a wrong one. Pass --claimed-cmd to record what was claimed; when the
# command run does not CONTAIN it verbatim the row is marked `oracle_mismatch` so the exit
# code is never read as a verdict on the claim as stated.
#
# --claimed-cmd IS REQUIRED FOR A RECEIPT TO COUNT (panel wf_c9afd330-240 C1, reproduced).
# Without it `-- true` wrote a measured exit-0 receipt that discharged a claim it never re-ran.
# I7 now treats a row with no claimed_cmd as unusable ("oracle unstated"), and one whose `cmd`
# does not contain claimed_cmd verbatim as unusable ("oracle mismatch"). Wrapping the claimed
# command in extra assertions is fine; replacing it is not.
#
# --tree <path> is the tree the claim is about. The command RUNS there, and `clone` /
# `head_sha` are read from it (they used to record the caller's cwd, so a re-run of a worker
# worktree was stamped with the observer repo's HEAD). Default: the current directory.
#
# Usage:
#   bin/nostromo-rerun-receipt.sh --claim-ref '#420' --by w3 --claimed-by w1 \
#       --claimed-cmd '<the command the claim stated>' [--tree <tested checkout>] \
#       [--oracle same|different] [--expect green|red] [--note '...'] -- <command> [args...]
#
# --expect red RE-RUNS THE RED HALF (panel wf_16fc904b-e18 K6). A fix is proven by two runs:
# the test FAILS on the pre-fix tree and passes on the fixed one. Every receipt before this
# re-ran only the green half, so a claimed RED ("4 failed on base") was never re-measured,
# and a test that cannot fail would have passed every receipt. With --expect red, point
# --tree at the pre-fix checkout with the PR's test copied in; a NON-ZERO exit is the
# expected outcome and this script exits 0 when the RED reproduces, 1 when the pre-fix tree
# passes (the test did not detect the defect). I7 never counts a red receipt as green.
#
# --withdraw-waiver --claim-ref <ref> [--claim-ts <iso>] --by xo --reason '<>=40 chars>' voids earlier
# waivers on that ref (OD-64); the claim is then uncorroborated again until a measured re-run.
#
# --claim-ts <iso> PINS THE ROW TO ONE CLAIM (OD-61). A ref such as a pane label is shared by every
# tick's decision row for that lane, so an unpinned receipt clears all of them at once. Copy the
# claim's `ts` from the finding; I7 then matches the row only to the claim made at that time.
#
# --waive RECORDS A DECISION NOT TO RE-RUN (panel wf_0139ed28-138 C2). I7 now keeps an
# uncorroborated claim as a finding after it leaves the 24 h window (EXPIRED-UNCORROBORATED), so
# waiting no longer clears it. When a claim genuinely cannot or need not be re-run, write a waiver:
#   bin/nostromo-rerun-receipt.sh --waive --claim-ref '<a ref the finding prints>' --by xo \
#       [--claimed-by <lane>] --reason '<why, >= 40 characters>'
# No command runs. The row carries `waived: true` and no exit code; I7 never counts it as a
# re-run, and prints every waiver it honours on its own WAIVED line. A waiver by the claimant
# is refused (exit 3), as a self-receipt is.
#
# --artifact-read RECORDS THAT THE XO READ AN EVIDENCE-ONLY PR'S ARTIFACTS (the operator's
# approved method for old-plan claims, part (c), 2026-09-24; panels panel41f9:C9, paneld31b:C9).
# Some merged PRs only record a one-time live measurement (a cutover, a teardown, a production
# run) that can never be re-run. For those, the XO reads the committed evidence itself:
#   bin/nostromo-rerun-receipt.sh --artifact-read --claim-ref '<a printed ref>' --by xo \
#       --pr <number> --tree <a clone of that PR's repo> --artifact <path> [--artifact <path>...] \
#       --reason '<what the XO read and what it showed, >= 40 characters>'
# The PR must be MERGED and EVIDENCE-ONLY: every file it changed matches
# NOSTROMO_EVIDENCE_PATH_RE (default: under reports/ or docs/deployment-evidence/, or any path
# with an /evidence/ directory). Each --artifact must be one of those files; it is read at the
# merge commit (`git show <merge>:<path>`) and its sha256 and size are recorded. No command runs.
# I7 lists these on their own ARTIFACT-READ line and never counts them as a re-run. A PR that
# changed code is refused (exit 2): re-run its claim, or waive it.
#
# CARGO RE-RUNS NEED --train (panele159:C1): a command running cargo test/clippy/build/check is
# refused unless --train '<train run id, or why it is not a full build>' is given (#8078 ruling).
#
# PIPES INSIDE `bash -c` NEED pipefail (paneld31b:K2). This script measures the exit status of
# the command it runs, so `-- bash -c "<check> | tail -2"` records tail's status, not the
# check's. That command form is refused (exit 2) unless the script sets `pipefail`.
#
# Exit: the RE-RUN's own exit code (so the caller sees what the check did), except
#       2 = usage error, 3 = refused (self-receipt / self-waiver: by == claimed-by);
#       a waiver exits 0 once written.
set -uo pipefail

ORCH="${NOSTROMO_REPORTS_DIR:-$HOME/src/nostromo-observer/reports/orchestrator}"
LOG="${NOSTROMO_RERUN_LOG:-$ORCH/instruments/reruns.jsonl}"
CLAIM_REF="" BY="" CLAIMED_BY="" ORACLE="same" NOTE="" CLAIMED_CMD="" TREE="." EXPECT="green"
WAIVE=0 REASON="" ARTREAD=0 PR="" ARTIFACTS=() TRAIN="${NOSTROMO_RERUN_TRAIN:-}"
CLAIM_TS=""
WITHDRAW=0

while [ $# -gt 0 ]; do
  case "$1" in
    --claim-ref)  CLAIM_REF="${2:-}"; shift 2 ;;
    --by)         BY="${2:-}"; shift 2 ;;
    --claimed-by) CLAIMED_BY="${2:-}"; shift 2 ;;
    --oracle)     ORACLE="${2:-}"; shift 2 ;;
    --note)       NOTE="${2:-}"; shift 2 ;;
    --claimed-cmd) CLAIMED_CMD="${2:-}"; shift 2 ;;
    --tree)       TREE="${2:-}"; shift 2 ;;
    --expect)     EXPECT="${2:-}"; shift 2 ;;
    --log)        LOG="${2:-}"; shift 2 ;;
    --waive)      WAIVE=1; shift ;;
    --withdraw-waiver) WITHDRAW=1; shift ;;
    --artifact-read) ARTREAD=1; shift ;;
    --pr)         PR="${2:-}"; shift 2 ;;
    --artifact)   ARTIFACTS+=("${2:-}"); shift 2 ;;
    --reason)     REASON="${2:-}"; shift 2 ;;
    --train)      TRAIN="${2:-}"; shift 2 ;;
    --claim-ts)   CLAIM_TS="${2:-}"; shift 2 ;;
    --)           shift; break ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$CLAIM_REF" ] || { echo "--claim-ref is required (what claim this re-run is about)" >&2; exit 2; }
[ -n "$BY" ]        || { echo "--by is required (who ran it)" >&2; exit 2; }
# --claim-ts pins this row to the ONE claim made at that time (OD-61): I7 then matches it only to
# that claim, never to every claim that shares its ref (a pane label is shared by every tick's row).
if [ -n "$CLAIM_TS" ]; then
  python3 -c 'import sys,datetime; datetime.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00"))' "$CLAIM_TS" 2>/dev/null \
    || { echo "--claim-ts must be an ISO-8601 time, copied from the finding (got '$CLAIM_TS')" >&2; exit 2; }
fi
export NOSTROMO_RECEIPT_CLAIM_TS="$CLAIM_TS"

norm() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]//g'; }

# BUILD TRAIN (panele159:C1). The operator's sampleproject #8078 ruling puts every FULL Rust build on
# this box (fmt --check, workspace clippy, the haos-mcp suite, any full-workspace test run) on ONE
# build train (/var/tmp/build-train/BRIEF.md). The XO broke it three times with private cold
# targets, each time promising in prose not to. A re-run whose command runs cargo
# test/clippy/build/check is refused unless --train names the train run it rides on (or the
# reason it is not a full build, e.g. "single crate lib test, warm shared target"), >= 10 chars.
if [ "$WAIVE" -eq 0 ] && [ "$ARTREAD" -eq 0 ] && [ $# -gt 0 ]; then
  if printf '%s\n' "$*" | grep -Eq '(^|[^[:alnum:]_-])cargo([[:space:]]+[+][^[:space:]]+)?[[:space:]]+(test|clippy|build|check)([[:space:]]|$)'; then
    TRAIN_TRIM="$(printf '%s' "$TRAIN" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
    if [ "${#TRAIN_TRIM}" -lt 10 ]; then
      echo "REFUSED: this re-run runs cargo test/clippy/build/check. Full Rust builds on this box go through the ONE build train (sampleproject #8078; /var/tmp/build-train/BRIEF.md). Pass --train '<train run id, or why this is not a full build>' (>= 10 chars), or waive the claim." >&2
      exit 2
    fi
    NOTE="${NOTE:+$NOTE; }train: $TRAIN_TRIM"
  fi
fi

if [ "$ARTREAD" -eq 1 ]; then
  [ "$WAIVE" -eq 0 ] || { echo "--artifact-read and --waive are different records; pick one" >&2; exit 2; }
  [ $# -eq 0 ] || { echo "--artifact-read runs no command; drop the '-- <command>'" >&2; exit 2; }
  [ -n "$PR" ] || { echo "--artifact-read needs --pr <number>" >&2; exit 2; }
  [ "${#ARTIFACTS[@]}" -gt 0 ] || { echo "--artifact-read needs at least one --artifact <path>" >&2; exit 2; }
  [ -d "$TREE" ] || { echo "--tree is not a directory: $TREE" >&2; exit 2; }
  REASON_TRIM="$(printf '%s' "$REASON" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
  [ "${#REASON_TRIM}" -ge 40 ] || {
    echo "--artifact-read needs --reason of >= 40 characters saying what was read and what it showed (got ${#REASON_TRIM})" >&2
    exit 2; }
  if [ -n "$CLAIMED_BY" ] && [ "$(norm "$BY")" = "$(norm "$CLAIMED_BY")" ]; then
    echo "[artifact-read] REFUSED: by == claimed-by. The claimant cannot read its own evidence as a second observation." >&2
    exit 3
  fi
  case "$LOG" in /*) ;; *) LOG="$PWD/$LOG" ;; esac
  TREE="$(cd "$TREE" && pwd)"
  if [ -n "${NOSTROMO_ARTIFACT_PR_JSON:-}" ]; then
    PR_JSON="$(cat "$NOSTROMO_ARTIFACT_PR_JSON")" || { echo "cannot read NOSTROMO_ARTIFACT_PR_JSON" >&2; exit 2; }
  else
    PR_JSON="$(cd "$TREE" && gh pr view "$PR" --json state,files,mergeCommit 2>&1)" || {
      echo "gh pr view $PR failed in $TREE: $PR_JSON" >&2; exit 2; }
  fi
  mkdir -p "$(dirname "$LOG")"
  python3 - "$LOG" "$CLAIM_REF" "$BY" "$CLAIMED_BY" "$REASON_TRIM" "$PR" "$TREE" "$PR_JSON" \
      "${NOSTROMO_EVIDENCE_PATH_RE:-^(reports/|docs/deployment-evidence/)|/evidence/}" "${ARTIFACTS[@]}" <<'PY'
import datetime, hashlib, json, re, subprocess, sys
log, ref, by, claimed_by, reason, pr, tree, pr_json, ev_re = sys.argv[1:10]
wanted = sys.argv[10:]
try:
    info = json.loads(pr_json)
except Exception as e:
    sys.exit(print(f"[artifact-read] cannot parse the PR data: {e}", file=sys.stderr) or 2)
if str(info.get("state", "")).upper() != "MERGED":
    print(f"[artifact-read] REFUSED: PR {pr} is {info.get('state')!r}, not MERGED.", file=sys.stderr)
    sys.exit(2)
merge = (info.get("mergeCommit") or {}).get("oid") or ""
files = [f.get("path", "") for f in info.get("files") or []]
if not merge or not files:
    print(f"[artifact-read] REFUSED: PR {pr} has no merge commit or no files.", file=sys.stderr)
    sys.exit(2)
not_ev = [f for f in files if not re.search(ev_re, f)]
if not_ev:
    print(f"[artifact-read] REFUSED: PR {pr} is not evidence-only; it changed {len(not_ev)} "
          f"non-evidence file(s), e.g. {not_ev[:3]}. Re-run its claim, or waive it.", file=sys.stderr)
    sys.exit(2)
arts = []
for path in wanted:
    if path not in files:
        print(f"[artifact-read] REFUSED: {path} is not one of PR {pr}'s files.", file=sys.stderr)
        sys.exit(2)
    got = subprocess.run(["git", "-C", tree, "show", f"{merge}:{path}"], capture_output=True)
    if got.returncode != 0:
        print(f"[artifact-read] cannot read {path} at {merge[:12]} in {tree} (fetch it first): "
              f"{got.stderr.decode(errors='replace').strip()[:200]}", file=sys.stderr)
        sys.exit(2)
    arts.append({"path": path, "sha256": hashlib.sha256(got.stdout).hexdigest(), "bytes": len(got.stdout)})
row = {
    "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "claim_ref": ref,
    "artifact_read": True,
    "evidence_only": True,
    "pr": pr,
    "merge_commit": merge,
    "clone": tree,
    "artifacts": arts,
    "reason": reason,
    "by": by,
    "claimed_by": claimed_by or None,
    "exit_code": None,
    "proves": "that the XO read these committed evidence files at the merge commit (hashes recorded). "
              "It is NOT a re-run: the measurement they record happened once and is not repeated.",
    "written_by": "bin/nostromo-rerun-receipt.sh",
}
import os as _os
if _os.environ.get("NOSTROMO_RECEIPT_CLAIM_TS", "").strip():
    row["claim_ts"] = _os.environ["NOSTROMO_RECEIPT_CLAIM_TS"].strip()
with open(log, "a") as fh:
    fh.write(json.dumps(row) + "\n")
print(f"[artifact-read] claim={ref} by={by} PR {pr} @ {merge[:12]}: {len(arts)} artifact(s) read -> {log}")
PY
  exit $?
fi
if [ "$WITHDRAW" -eq 1 ]; then
  # --withdraw-waiver VOIDS earlier waivers on --claim-ref (only the one pinned to --claim-ts when
  # given). Waiver rows are append-only, so this later row is how a waiver is taken back (OD-64,
  # panel3ced:C0/C1). It discharges nothing: the claim is uncorroborated again until re-run.
  [ $# -eq 0 ] || { echo "--withdraw-waiver runs no command; drop the '-- <command>'" >&2; exit 2; }
  [ "$WAIVE" -eq 0 ] || { echo "--withdraw-waiver and --waive are different records; pick one" >&2; exit 2; }
  REASON_TRIM="$(printf '%s' "$REASON" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
  [ "${#REASON_TRIM}" -ge 40 ] || {
    echo "--withdraw-waiver needs --reason of >= 40 characters saying why (got ${#REASON_TRIM})" >&2; exit 2; }
  case "$LOG" in /*) ;; *) LOG="$PWD/$LOG" ;; esac
  mkdir -p "$(dirname "$LOG")"
  python3 - "$LOG" "$CLAIM_REF" "$BY" "$REASON_TRIM" <<'PY'
import json, sys, datetime, os
log, ref, by, reason = sys.argv[1:5]
row = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "claim_ref": ref,
       "withdraws_waivers": True, "reason": reason, "by": by, "exit_code": None,
       "proves": "NOTHING about the claim: earlier waivers on this ref stop counting, so the claim is "
                 "uncorroborated again until a measured re-run discharges it.",
       "written_by": "bin/nostromo-rerun-receipt.sh"}
if os.environ.get("NOSTROMO_RECEIPT_CLAIM_TS", "").strip():
    row["claim_ts"] = os.environ["NOSTROMO_RECEIPT_CLAIM_TS"].strip()
with open(log, "a") as fh:
    fh.write(json.dumps(row) + "\n")
print(f"[withdraw] claim={ref} by={by} earlier waiver(s) WITHDRAWN -> {log}")
PY
  exit $?
fi
if [ "$WAIVE" -eq 1 ]; then
  [ $# -eq 0 ] || { echo "--waive runs no command; drop the '-- <command>'" >&2; exit 2; }
  REASON_TRIM="$(printf '%s' "$REASON" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
  [ "${#REASON_TRIM}" -ge 40 ] || {
    echo "--waive needs --reason of >= 40 characters saying why this claim is not re-run (got ${#REASON_TRIM})" >&2
    exit 2; }
  if [ -n "$CLAIMED_BY" ] && [ "$(norm "$BY")" = "$(norm "$CLAIMED_BY")" ]; then
    echo "[waiver] REFUSED: by == claimed-by. The claimant cannot waive its own claim." >&2
    exit 3
  fi
  case "$LOG" in /*) ;; *) LOG="$PWD/$LOG" ;; esac
  mkdir -p "$(dirname "$LOG")"
  python3 - "$LOG" "$CLAIM_REF" "$BY" "$CLAIMED_BY" "$REASON_TRIM" <<'PY'
import json, sys, datetime
log, ref, by, claimed_by, reason = sys.argv[1:6]
row = {
    "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "claim_ref": ref,
    "waived": True,
    "reason": reason,
    "by": by,
    "claimed_by": claimed_by or None,
    "exit_code": None,
    "proves": "NOTHING about the claim: a waiver records a decision NOT to re-run it. I7 never "
              "counts it as a re-run; it only stops an uncorroborated claim being reported, and "
              "lists it on its own WAIVED line.",
    "written_by": "bin/nostromo-rerun-receipt.sh",
}
import os as _os
if _os.environ.get("NOSTROMO_RECEIPT_CLAIM_TS", "").strip():
    row["claim_ts"] = _os.environ["NOSTROMO_RECEIPT_CLAIM_TS"].strip()
with open(log, "a") as fh:
    fh.write(json.dumps(row) + "\n")
print(f"[waiver] claim={ref} by={by} WAIVED (not re-run) -> {log}")
PY
  exit $?
fi
[ $# -gt 0 ]        || { echo "no command given after --" >&2; exit 2; }
case "$ORACLE" in same|different) ;; *) echo "--oracle must be same|different" >&2; exit 2 ;; esac
case "$EXPECT" in green|red) ;; *) echo "--expect must be green|red" >&2; exit 2 ;; esac
[ -d "$TREE" ]      || { echo "--tree is not a directory: $TREE" >&2; exit 2; }
# Made absolute BEFORE the command runs in --tree, so a relative --log still means the caller's cwd.
case "$LOG" in /*) ;; *) LOG="$PWD/$LOG" ;; esac
TREE="$(cd "$TREE" && pwd)"
now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }

# paneld31b:K2: a pipe inside a shell's command string without pipefail reports the LAST command's
# status. panel8547:C4: the first form matched only `$1 == bash` AND `$2 == -c`, so `bash -ec`,
# `bash -lc` and `env bash -c` ran a pipe unchecked (a receipt recorded exit 0 for a script that did
# not exist), and 'pipefail' was accepted as a bare substring anywhere. Now: when ANY argument is a
# shell (bash/sh/zsh/dash, by basename), the whole command line is checked, and pipefail must be
# switched on as an option: `set [-flags ...] -<flags>o pipefail` or `-o pipefail` on the shell.
_shell_in_argv=0
for _a in "$@"; do
  case "${_a##*/}" in bash|sh|zsh|dash) _shell_in_argv=1; break ;; esac
done
if [ "$_shell_in_argv" = 1 ]; then
  _all="$*"
  if printf '%s' "$_all" | grep -Eq '(^|[^|])[|]([^|&]|$)' \
     && ! printf '%s' "$_all" | grep -Eq '(^|[;&[:space:](])set[[:space:]]+(-[A-Za-z]+[[:space:]]+)*-[A-Za-z]*o[[:space:]]+pipefail|(^|[[:space:]])-o[[:space:]]+pipefail'; then
    echo "REFUSED: the command pipes inside a shell without 'set -o pipefail' switched on, so the exit" \
         "code recorded would be the last command's, not the check's. Start the script with 'set -o pipefail;'." >&2
    exit 2
  fi
fi

# panelb181:C2: a shell command string reports the status of its LAST statement, so a check
# followed by `; true`, or written `check || true`, records exit 0 for a check that failed (the
# panel reproduced a green receipt whose own output tail showed the error). Refuse a final
# statement that forces the status: `true`, `:`, `exit 0`, `echo`/`printf`, a leading `!`, or a
# trailing `|| true|:|exit 0|echo|printf`. The rc-capture form (`...; exit $rc`) still passes, and
# `|| rc=1` inside a loop is fine when the script ends with `exit $rc`. Known limit: a script that
# ENDS on a loop (`done`) is not parsed; end it with `exit $rc`.
if [ "$_shell_in_argv" = 1 ]; then
  if ! python3 - "$*" <<'PY'
import re, sys
s = sys.argv[1]
last = [p.strip() for p in re.split(r"[;\n]", s) if p.strip()]
last = last[-1] if last else ""
# a one-statement script still carries the shell invocation in front of it
last = re.sub(r"^(env(\s+\w+=\S*)*\s+)?(\S*/)?(bash|sh|zsh|dash)(\s+-\S+)*\s+", "", last)
forcer = r"(true|:|exit[ \t]+0|echo\b.*|printf\b.*)"
bad = (re.fullmatch(forcer, last) or re.match(r"!\s", last)
       or re.search(r"\|\|\s*" + forcer + r"\s*$", last))
sys.exit(1 if bad else 0)
PY
  then
    echo "REFUSED: the shell command's last statement forces the exit status (e.g. '; true', '|| true'," \
         "'exit 0', 'echo', a leading '!'), so the receipt would not record the check's own exit code." \
         "End the script with the check itself, or capture it: '...; rc=\$?; ...; exit \$rc'." >&2
    exit 2
  fi
fi

# INDEPENDENCE IS DECIDED BEFORE THE RUN, so a self-re-run cannot be relabelled afterwards.
INDEPENDENCE="reproduced"
if [ -n "$CLAIMED_BY" ] && [ "$(norm "$BY")" = "$(norm "$CLAIMED_BY")" ]; then
  INDEPENDENCE="self"
elif [ "$ORACLE" = "different" ]; then
  INDEPENDENCE="corroborated"
fi

CMD_STR="$*"
# Provenance of the TESTED tree (panel wf_c9afd330-240 C1), not of the caller's cwd.
CLONE="$TREE"
HEAD_SHA="$(git -C "$TREE" rev-parse --short HEAD 2>/dev/null || echo unknown)"
# The repo-relative directory the command ran in ('' = repo root). claim-vs-rerun clears a PR
# claim only when these directories cover every code root the PR changed (panelwfda50:C2).
TREE_PREFIX="$(git -C "$TREE" rev-parse --show-prefix 2>/dev/null || echo "?")"
# panel5771:C2: a substring test on the joined command line let `env C='<claimed>' true`,
# `test -n '<claimed>'` or `python3 -c "'<claimed>'"` record a measured exit 0 for a check that never
# ran. The claimed command must RUN: its words must appear as consecutive argv elements, or as
# consecutive words of a shell's -c script (quoted strings stay one word, so a claimed command that
# only sits inside quotes does not count).
if [ -n "${CLAIMED_CMD// }" ]; then
  if ! python3 - "$CLAIMED_CMD" "$@" <<'PY2'
import shlex, sys, os
claimed, argv = sys.argv[1], sys.argv[2:]
try:
    want = shlex.split(claimed)
except ValueError:
    want = claimed.split()
# The script words below drop trailing shell punctuation (`|`, `;`, `&&`); normalise the claimed
# words the same way, or a claimed pipeline (`set -o pipefail; claude -p ... | grep ...`) can never
# match its own run. Quoted strings stay one word on both sides, so panel5771:C2 still holds.
want = [w.rstrip(";&|)") for w in want if w.rstrip(";&|)")]
shells = {"bash", "sh", "zsh", "dash"}
words, seen_shell, prev = [], False, ""
for a in argv:
    if seen_shell and prev.startswith("-") and not prev.startswith("--") and "c" in prev[1:]:
        try:
            parts = shlex.split(a, comments=True)
        except ValueError:
            parts = a.split()
        words += [w.rstrip(";&|)") for w in parts if w.rstrip(";&|)")]
    else:
        words.append(a)
    if os.path.basename(a) in shells:
        seen_shell = True
    prev = a
n = len(want)
ok = n > 0 and any(words[i:i + n] == want for i in range(len(words) - n + 1))
sys.exit(0 if ok else 1)
PY2
  then
    echo "REFUSED: the claimed command ('$CLAIMED_CMD') does not run as a command in the re-run: its words" \
         "must appear as consecutive arguments (or consecutive words of a shell -c script), not inside a" \
         "quoted string or an env assignment (panel5771:C2)." >&2
    exit 2
  fi
fi

# Milliseconds from python3: `date +%s%3N` is not portable — uutils coreutils (this box)
# ignores %3N and prints nanoseconds, so duration_ms read ~1e6 too high.
START_MS=$(now_ms)
OUT_FILE="$(mktemp)"

# Measure the exit status DIRECTLY. Reading it through a pipe reports the LAST command's
# status — that mistake reported a dirty rustfmt as clean in this repo on 2026-09-06.
# The subshell's `cd` confines the directory change to the command itself.
( cd "$TREE" && "$@" ) >"$OUT_FILE" 2>&1
EXIT_CODE=$?

END_MS=$(now_ms)
OUT_SHA="$(sha256sum <"$OUT_FILE" | cut -c1-16)"
OUT_TAIL="$(tail -c 400 "$OUT_FILE")"
rm -f "$OUT_FILE"

case "$INDEPENDENCE" in
  self)         PROVES="NOTHING — the claimant re-ran itself; recorded for the record and MUST NOT corroborate" ;;
  reproduced)   PROVES="the claim is REPRODUCIBLE by a second party (not fabricated, mistyped, or true only in the claimant's tree). Does NOT prove the command measures the right property." ;;
  corroborated) PROVES="the property holds under an INDEPENDENT oracle, so a wrong script would be caught. Still does NOT prove the property is the right one to measure." ;;
esac

mkdir -p "$(dirname "$LOG")"
python3 - "$LOG" "$CLAIM_REF" "$CMD_STR" "$EXIT_CODE" "$BY" "$CLAIMED_BY" \
             "$INDEPENDENCE" "$ORACLE" "$PROVES" "$NOTE" "$CLONE" "$HEAD_SHA" \
             "$START_MS" "$END_MS" "$OUT_SHA" "$OUT_TAIL" "$CLAIMED_CMD" "$EXPECT" "$TREE_PREFIX" <<'PY'
import json, sys, datetime
(log, ref, cmd, code, by, claimed_by, indep, oracle, proves, note,
 clone, head, t0, t1, out_sha, out_tail, claimed_cmd, expect, tree_prefix) = sys.argv[1:20]
# The SAME test claim-vs-rerun's _oracle_problem applies: the command run must CONTAIN the
# claimed command verbatim. An absent --claimed-cmd is "unstated", and I7 will not count it.
unstated = not claimed_cmd.strip()
mismatch = (not unstated) and claimed_cmd.strip() not in cmd
row = {
    "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "claim_ref": ref,
    "cmd": cmd,
    "exit_code": int(code),
    "by": by,
    "claimed_by": claimed_by or None,
    "independence": indep,
    "oracle": oracle,
    "proves": proves,
    "limits": "A receipt is evidence that a second party measured the same thing — NOT that "
              "the thing measured is the right one. A check that cannot fail reproduces its "
              "own wrong green under any re-run.",
    "clone": clone,
    "head_sha": head,
    "tree_prefix": None if tree_prefix == "?" else tree_prefix.strip("/"),
    "duration_ms": int(t1) - int(t0),
    "output_sha256": out_sha,
    "output_tail": out_tail[-400:],
    "claimed_cmd": claimed_cmd or None,
    "oracle_mismatch": mismatch,
    "note": note or None,
    "expect": expect,
    # For a red receipt: did the pre-fix tree fail, as the claim's RED half says it should?
    "red_reproduced": (int(code) != 0) if expect == "red" else None,
    "written_by": "bin/nostromo-rerun-receipt.sh",
}
import os as _os
if _os.environ.get("NOSTROMO_RECEIPT_CLAIM_TS", "").strip():
    row["claim_ts"] = _os.environ["NOSTROMO_RECEIPT_CLAIM_TS"].strip()
with open(log, "a") as fh:
    fh.write(json.dumps(row) + "\n")
mark = {"self": "REFUSED", "reproduced": "reproduced", "corroborated": "corroborated"}[indep]
print(f"[receipt] {mark} claim={ref} by={by} exit={code} expect={expect} -> {log}")
if expect == "red":
    print("[receipt] RED reproduced: the pre-fix tree fails, as claimed." if int(code) != 0 else
          "[receipt] RED NOT reproduced: the pre-fix tree PASSES, so this test did not detect "
          "the defect it was written for.")
if unstated:
    print("[receipt] ORACLE UNSTATED: no --claimed-cmd, so I7 will NOT count this receipt. "
          "Re-run with --claimed-cmd '<the command the claim stated>'.", file=sys.stderr)
if mismatch:
    print(f"[receipt] ORACLE MISMATCH: claimed {claimed_cmd!r} but ran {cmd!r}, which does not "
          f"contain it. This exit code is NOT a verdict on the claim as stated.", file=sys.stderr)
if indep == "self":
    print("[receipt] by == claimed-by. This does NOT corroborate anything and I7 will not "
          "count it. Have someone who did not make the claim re-run it.", file=sys.stderr)
PY

[ "$INDEPENDENCE" = "self" ] && exit 3
if [ "$EXPECT" = "red" ]; then
  [ "$EXIT_CODE" -ne 0 ] && exit 0
  exit 1
fi
exit "$EXIT_CODE"
