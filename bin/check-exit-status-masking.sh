#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-exit-status-masking.sh — the mechanical defeater for the night's most common defect.
#
# # THE CONSEQUENCE, IN ONE SENTENCE
#
# An exit status is read from something OTHER than the command whose success was in question,
# so a failure — or an absent subject — reads as success.
#
# # Why this exists (2026-08-03)
#
# FOUR instances in one night, across three panes, and it outnumbered every other defect class:
#
#   1. `bash gate.sh --all 2>&1 | sed 's/^/  /'; echo "exit=$?"` — read `sed`'s status and
#      reported exit=0 for a run whose real verdict was 3. Committed while verifying a fix
#      about not confusing states.
#   2. `git log -1 "$GUARD"` with GUARD empty — silently resolves to HEAD, so the guard
#      reported its OWN commit's SHA and compared it against itself.
#   3, 4. Two more reading `tail`'s status as a gate's.
#
# EVERY ONE was caught by a NUMBER being implausible, never by a check. That is the argument
# for a mechanical detector: the defect is invisible to reading and visible only to arithmetic
# nobody performs. It is also entirely self-inflicted — none of these came from a dependency.
#
# # The constructions that produce it (the cross-product this greps)
#
#   C1 PIPE-THEN-READ   `cmd | filter` and the status is consumed — `$?` on the next line.
#   C2 PIPE-OR          `cmd | filter || fallback` — `||` binds to the LAST pipeline element,
#                       so the fallback fires on the FILTER's failure, not the command's.
#   C3 EMPTY-VAR SUBJECT — REMOVED 2026-08-03, DELIBERATELY.
#
#   "A gate that has cost four false-positive rounds and produced nothing is one that gets
#    switched off, and the cut should be a DECISION rather than an EROSION."
#
#   FOUR ROUNDS, ZERO TRUE POSITIVES. Each round fixed a REAL bug in the detector and produced a
#   NEW false-positive family — inverted (it matched the SAFE quoted form while missing the
#   dangerous bare one), then blind to command substitution resetting the quote context (23 of 27
#   hits), then unable to tell a revision from a `--` pathspec or a `-C` directory. The final two
#   survivors were false too: `pre-push-gates.sh` sets `BASE="${1:-origin/main}"`, and `:-`
#   substitutes on EMPTY as well as unset, so $BASE is non-empty by construction AND verified by
#   `rev-parse --verify` before use. A detector that keeps getting genuinely better while its
#   output keeps being wrong in a NEW way is MIS-SPECIFIED, not immature.
#
#   WHY IT IS NOT MERELY HARD: deciding "is this $VAR a REVISION argument" requires git's own
#   per-verb argument grammar — where `--` ends revisions, which flags take values, that `-C`
#   takes a path. That is a shell-and-git parser, not a gate.
#
#   THE HAZARD IS REAL AND IS NOW DELIBERATELY UNDETECTED. Do not read this as a claim that it
#   does not exist. Worked example, sampleproject's own: `git log -1 $GUARD` with GUARD blank — the
#   empty word vanishes before git sees it, git resolves HEAD, and the command SUCCEEDS against
#   the wrong subject (measured, git 2.52.0: rc=0, prints HEAD's sha). It reported the
#   controller's own commit as the guard commit, caught only because the answer was implausible.
#   THE REMEDY IS TO QUOTE IT — `"$GUARD"` aborts with rc=128 rather than lying — which is a
#   REVIEW RULE and a shellcheck concern (SC2086), not something this gate can carry.
#   C5 LOCAL SWALLOW    `local x=$(cmd)` — `local` returns its OWN status (0), discarding the
#                       command's. `local x; x=$(cmd)` preserves it.
#   C6 TRAILING-PIPE    the script's LAST command is a filtered pipeline, so the SCRIPT's own exit
#      EXIT             status is the filter's. There is no local reader to spot — the reader is
#                       EXTERNAL and invisible in the file: a task notification, a CI job, a
#                       caller's `&&`. Measured on run 31, twice: a task notification reported
#                       "exit code 0" while the command's own rc was 1, "because the command ended
#                       in a tail". Sixth instance of the class tonight, and the only one no
#                       in-file check could have caught.
#
# PIPEFAIL SUPPRESSES C1/C2/C6 AND IS CHECKED. Under `set -o pipefail` a pipeline returns the
# rightmost NON-ZERO status, so `false | tail` is rc=1 and none of the three masks anything.
# Measured 2026-08-03: ZERO of the 35 flagged files set it, so this suppresses nothing today —
# it is here so the gate does not start lying the moment someone fixes a file the right way.
#
# C4 (a guard whose input can dry up and pass vacuously) is deliberately NOT grepped: it needs
# judgement about whether the input can be empty, and a regex for it produces mostly noise.
# `check-gate-nonvacuity-floors.sh` is the instrument for that class.
#
# # Exit contract
#
#   0  no masking construction found in the scanned corpus
#   1  at least one found
#   2  CANNOT-TELL — nothing to scan, or the self-exclusion marker has vanished
#
# Usage:  check-exit-status-masking.sh [--self-test] [<dir> ...]
#
# NIST SI-11 (error handling), SA-11.

set -uo pipefail

R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# A line carrying this marker is documentation OF the defect, not an instance of it. Every
# example above is marked, so this script does not report itself.
EXCLUDE="masking-ok"

DEFAULT_DIRS=(
    "$(dirname "$R")/sampleproject3/scripts"
    "$R/bin"
    # The orchestrator's own skills. This is where the defect gets
    # INSTITUTIONALISED rather than merely committed: a `/tick` step that reads a
    # status from the wrong end of a pipe is re-run every ten minutes by every
    # ship. Added 2026-09-07 with the command-text corpus; without it the .md
    # scan would cover 22 blocks of incidental documentation and none of the
    # command text that actually runs.
    "$R/.nostromo-review-agent/commands"
)

usage() { sed -n '2,40p' "$0"; }

SELFTEST=0
DIRS=()
for a in "$@"; do
    case "$a" in
        --self-test) SELFTEST=1 ;;
        --help|-h)   usage; exit 0 ;;
        -*)          echo "unknown flag: $a" >&2; exit 2 ;;
        *)           DIRS+=("$a") ;;
    esac
done
[ "${#DIRS[@]}" -eq 0 ] && DIRS=("${DEFAULT_DIRS[@]}")

scan() {
    python3 - "$EXCLUDE" "$@" <<'PYEOF'
import os, re, sys

exclude = sys.argv[1]
dirs = sys.argv[2:]

# DISPLAY filters only. A pipeline ending in `grep -q`, `jq -e`, `wc` or `awk` is usually a
# PREDICATE — branching on its status is the correct idiom, not masking. Flagging those made
# the first version report 480 hits of which 197 were predicate-tailed and correct, and a gate
# that reds on correct work gets switched off (Rule 4). These ten are the ones nobody ever
# means to branch on: they reformat output and always succeed.
FILTERS = r"(tail|head|sed|tee|column|fold|tr|cut|sort|uniq)"
PIPE_TO_FILTER = re.compile(r"\|\s*" + FILTERS + r"\b")
SQ_SPAN        = re.compile(r"'[^']*'")
# A `"` is a LIVE boundary: `$?` EXPANDS inside double quotes, so
# `echo "REBASE_EXIT=$?"` reads the status exactly as `rc=$?` does. Until
# 2026-09-07 the boundary set was `(^|\s|;)` only, so that one form slipped
# through — and it is the form the orchestrator wrote THREE times in a day,
# reporting "clone pulled" while `git pull` was exiting 128, until the clone
# had drifted 11 commits behind and two PRs were audited against code that
# did not contain them. The guard existed, was healthy, scanned 387 files and
# was blind to the only shape actually being written. Coverage of a class is
# not coverage of the FORMS the class is written in.
# Single-quoted spans are stripped FIRST, because `$?` never expands inside
# them: that keeps `printf 'rc=$?\n'` fixtures DATA, which is what stops the
# added `"` boundary from re-opening the false-positive family C3 was cut for.
READS_STATUS   = re.compile(r'(^|[\s;"{(])(\w+=)?\$\?')
# The `||` must belong to the SAME command as the pipe. Splitting on `;` first is what stops
# `X="$(a | head -1)"; [ -n "$X" ] || fail` matching — there the `||` binds to `[ -n ]`, the
# pipeline ended two tokens earlier, and the code is correct.
# `|| true` and `|| :` are EXPLICIT SUPPRESSION, not a status read — the author is saying
# "I do not care whether this succeeded", which is a decision, not a masked check. Excluding
# them took the sweep from 193 C2 hits to the handful with a CONSEQUENTIAL fallback (echo
# FAIL / exit / fail / return), which is where the defect actually lives: a fallback that
# looks like it fires on failure and cannot.
PIPE_OR        = re.compile(r"\|\s*" + FILTERS + r"\b[^|;]*?(\|\||&&)\s*(?!true\b|:\s*$|:\s*;)\S")
LOCAL_SWALLOW  = re.compile(r"\blocal\s+\w+=\$\(")
PIPEFAIL       = re.compile(r"^\s*set\s+[-a-z]*o?\s*.*\bpipefail\b")
EXPLICIT_EXIT  = re.compile(r"^\s*exit\b")

# ── DATA IS NOT CODE, AND THE EXCLUSION MUST BE STRUCTURAL ────────────────────────────────────
#
# GAP 1, stated plainly because it is sharper than it sounds: FIXTURES INSIDE GATES ARE BY
# CONSTRUCTION THE DENSEST CONCENTRATION OF DEFECTIVE-LOOKING CODE IN THE TREE, and gate files are
# among the most likely to be scanned — so any source-scanning detector finds its own test data
# first and ranks it highest. Measured 2026-08-03: this detector reported
# `( cd backend && cargo test 2>&1 | tail -8 ) || {...}` as a live defect. It is line 372 of
# sampleproject3's OWN masked-exit gate, inside a `cat > "$dir/a2" <<'EOF'` heredoc — a deliberately
# broken sample written so THAT gate can prove it fires. Their gate was working; mine reported its
# test data as a finding, and the finding was relayed to the operator.
#
# GAP 2: an agreed marker cannot fix this. `masking-ok` excludes only THIS author's fixtures, and
# no detector can know another author's convention. An exclusion keyed on a magic string is
# satisfiable by writing the right word rather than by being the right thing — Rule 9's own lesson
# turned on the gate that was written to enforce it. So the exclusion is POSITIONAL: a heredoc
# body, or a quoted string being redirected into a file, is DATA. It is never executed, so it
# cannot mask anything.
HEREDOC_OPEN = re.compile(r"""<<-?\s*["']?([A-Za-z_][A-Za-z0-9_]*)["']?""")
WRITES_LITERAL = re.compile(r"""^\s*(printf|echo|cat)\s+.*["'].*["'].*>\s*\S""")

hits, scanned = [], 0
for d in dirs:
    for root, _, files in os.walk(d):
        for fn in sorted(files):
            if not fn.endswith(".sh"):
                continue
            p = os.path.join(root, fn)
            try:
                lines = open(p, errors="replace").read().splitlines()
            except OSError:
                continue
            scanned += 1
            has_pipefail = any(PIPEFAIL.match(l) for l in lines)

            # C6 — the SCRIPT's own exit status. Its last executable line decides what a task
            # notification, a CI job or a caller's `&&` will read, and nothing inside the file
            # reads it, so C1's next-line scan is structurally unable to see this.
            if not has_pipefail:
                for j in range(len(lines) - 1, -1, -1):
                    last = lines[j]
                    if not last.strip() or last.lstrip().startswith("#") \
                       or WRITES_LITERAL.match(last):
                        continue
                    # THREE NARROWINGS, each forced by a baseline arm going red. C6 fired on
                    # six correct fixtures before these: the pipeline must BE the command, not
                    # sit inside an assignment or a substitution, and its head must be something
                    # whose failure could matter.
                    bare = re.sub(r"\$\([^()]*\)", " ", last)          # not inside $( )
                    is_assign = re.match(r"\s*\w+=", bare)              # not an assignment
                    head = re.match(r"\s*([\w./-]+)", bare)
                    trivial = head and head.group(1) in (
                        "echo", "printf", "cat", "true", ":")           # cannot meaningfully fail
                    if exclude not in last and not EXPLICIT_EXIT.match(last) \
                       and not is_assign and not trivial \
                       and PIPE_TO_FILTER.search(bare):
                        hits.append((p, j + 1, "C6 TRAILING-PIPE EXIT", last.strip()[:96]))
                    break

            heredoc_delim = None
            for i, ln in enumerate(lines):
                # POSITIONAL EXCLUSION 1 — a heredoc BODY is data. Track the delimiter rather
                # than guessing: `<<'EOF'`, `<<EOF` and `<<-EOF` all open one.
                if heredoc_delim is not None:
                    if ln.strip() == heredoc_delim:
                        heredoc_delim = None
                    continue
                m_hd = HEREDOC_OPEN.search(ln)
                if m_hd:
                    heredoc_delim = m_hd.group(1)
                    continue
                # POSITIONAL EXCLUSION 2 — a quoted literal being redirected into a file is a
                # fixture being WRITTEN, not a command being run.
                if WRITES_LITERAL.match(ln):
                    continue
                if exclude in ln or ln.lstrip().startswith("#"):
                    continue
                # C1 — a pipe into a filter, and the NEXT non-blank line reads $?
                if PIPE_TO_FILTER.search(ln) and not has_pipefail:
                    for nxt in lines[i + 1:i + 3]:
                        if not nxt.strip():
                            continue
                        if READS_STATUS.search(SQ_SPAN.sub(" ", nxt)) and exclude not in nxt:
                            hits.append((p, i + 1, "C1 PIPE-THEN-READ", ln.strip()[:96]))
                        break
                # C2 — || or && after a pipe into a DISPLAY filter, same command only
                # STRIP COMMAND SUBSTITUTIONS FIRST. `[ "$(dig x | tail -1)" = "$ip" ] && {`
                # has its `&&` bound to `[`, not to the pipe two levels in; and
                # `X=$(cmd | head -1 || echo "?")` has its `||` INSIDE the substitution where it
                # is the author's deliberate default. Neither is masking. A subshell `( ... ) ||`
                # is left intact, because there the `||` really does bind to the pipeline.
                stripped = re.sub(r"\$\([^()]*\)", " ", ln)
                for seg in (stripped.split(";") if not has_pipefail else []):
                    if PIPE_OR.search(seg):
                        hits.append((p, i + 1, "C2 PIPE-OR", seg.strip()[:96]))
                        break
                # C5 — local swallows the command's status, but ONLY matters if something
                # then reads it. `local x=$(cmd)` with no status check is ordinary code; 59 of
                # the first version's hits were that, and none was a defect.
                if LOCAL_SWALLOW.search(ln):
                    for nxt in lines[i + 1:i + 3]:
                        if not nxt.strip():
                            continue
                        if READS_STATUS.search(SQ_SPAN.sub(" ", nxt)) and exclude not in nxt:
                            hits.append((p, i + 1, "C5 LOCAL SWALLOW", ln.strip()[:96]))
                        break

# ---- CORPUS 2: committed COMMAND TEXT (fenced shell blocks in markdown) -----
# The .sh walk above cannot see the corpus where this defect actually gets
# INSTITUTIONALISED: the orchestrator's own skills. A `/tick` step reading
# `git rebase ... | tail -4` then `echo "REBASE_EXIT=$?"` is committed text that
# every ship re-runs every ten minutes — and it lives in .md, which nothing here
# scanned. Measured 2026-09-07 across 231 tagged blocks: ZERO findings. So this
# corpus is PREVENTIVE, not a save, and is described that way rather than being
# presented as a catch.
#
# Only C1 and C2 are applied. C6 (a script's own trailing exit status) has no
# meaning in a doc block — there is no process whose status a caller reads — and
# asserting it would manufacture findings out of prose formatting. Only fences
# explicitly tagged bash/sh/shell count: a bare ``` fence is as often OUTPUT as
# commands, and judging output would be reporting on the wrong subject, which is
# the very defect this file exists to catch.
MD_FENCE_OPEN = re.compile(r"^\s*```(bash|sh|shell)\s*$")
MD_FENCE_ANY = re.compile(r"^\s*```")
md_blocks = 0
for d in dirs:
    for root, _, files in os.walk(d):
        for fn in sorted(files):
            if not fn.endswith(".md"):
                continue
            p = os.path.join(root, fn)
            try:
                lines = open(p, errors="replace").read().splitlines()
            except OSError:
                continue
            inblk, blk_pipefail = False, False
            for i, ln in enumerate(lines):
                if MD_FENCE_ANY.match(ln):
                    if inblk:
                        inblk = False
                    elif MD_FENCE_OPEN.match(ln):
                        inblk, blk_pipefail = True, False
                        md_blocks += 1
                    continue
                if not inblk or ln.lstrip().startswith("#") or exclude in ln:
                    continue
                if PIPEFAIL.match(ln):
                    blk_pipefail = True
                    continue
                if blk_pipefail:
                    continue
                if PIPE_TO_FILTER.search(ln):
                    for nxt in lines[i + 1:i + 3]:
                        if not nxt.strip():
                            continue
                        if MD_FENCE_ANY.match(nxt):
                            break
                        if READS_STATUS.search(SQ_SPAN.sub(" ", nxt)) and exclude not in nxt:
                            hits.append((p, i + 1, "C1 PIPE-THEN-READ (command text)",
                                         ln.strip()[:96]))
                        break
                for seg in re.sub(r"\$\([^()]*\)", " ", ln).split(";"):
                    if PIPE_OR.search(seg):
                        hits.append((p, i + 1, "C2 PIPE-OR (command text)", seg.strip()[:96]))
                        break

# NON-VACUITY: a scan that examined no file is not a clean corpus. BOTH corpora
# count — scanning only markdown is still a real scan — but examining neither is
# not a pass.
if scanned == 0 and md_blocks == 0:
    print("CANNOT-TELL: zero shell files AND zero tagged command-text blocks "
          "scanned — nothing was examined, which is not a pass.",
          file=sys.stderr)
    sys.exit(2)

for p, n, cls, txt in hits:
    print(f"  {cls}\n    {p}:{n}\n    {txt}")
print(f"\nscanned {scanned} shell file(s) + {md_blocks} command-text block(s); "
      f"{len(hits)} masking construction(s) found")
sys.exit(1 if hits else 0)
PYEOF
}

if [ "${SELFTEST}" = "1" ]; then
    t="$(mktemp -d)"; arms=0; fails=0
    _arm() { arms=$((arms+1))
        out="$(scan "$t" 2>&1)"; rc=$?
        if [ "$rc" = "$2" ] && printf '%s' "$out" | grep -q "$3"; then echo "  PASS  $1"
        else echo "  FAIL  $1 — rc=$rc want=$2; out: $(printf '%s' "$out" | tr '\n' ' ' | cut -c1-140)" >&2
             fails=$((fails+1)); fi; }

    # C1 — the instance from tonight, verbatim in shape.
    printf 'bash g.sh 2>&1 | sed "s/^/  /"\nrc=$?\n' > "$t/a.sh"
    _arm "C1: \$? after a pipe into sed is caught" 1 "C1 PIPE-THEN-READ"
    # C2 — || binding to the filter.
    printf 'rg -q x file | head -1 || echo FAIL\n' > "$t/a.sh"
    _arm "C2: || after a pipe into head is caught" 1 "C2 PIPE-OR"
    # C5 — local swallowing the status.
    # The status must actually be READ for this to mask anything — the fixture originally
    # omitted that and stopped firing when C5 was narrowed, which is the fixture going stale,
    # not the detector going blind. Caught by the arm.
    printf 'f() {\n  local x=$(cmd)\n  rc=$?\n}\n' > "$t/a.sh"
    _arm "C5: local x=\$(cmd) then reading \$? is caught" 1 "C5 LOCAL SWALLOW"

    # THE DIRECTION THAT COSTS. A gate that reds on correct work gets switched off, so the
    # safe forms must NOT match — without these the detector could pass every arm above by
    # flagging everything.
    printf 'out=$(cmd 2>&1); rc=$?\nprintf "%%s" "$out" | sed "s/^/  /"\n' > "$t/a.sh"
    _arm "BASELINE: capture-then-read is NOT flagged" 0 "0 masking"
    printf 'git log -1 "${GUARD:?need a ref}"\n' > "$t/a.sh"
    _arm "BASELINE: a guarded \${VAR:?} is NOT flagged" 0 "0 masking"
    printf 'f() {\n  local x\n  x=$(cmd)\n}\n' > "$t/a.sh"
    _arm "BASELINE: local x; x=\$(cmd) is NOT flagged" 0 "0 masking"
    printf 'echo hi | sed "s/a/b/"\n' > "$t/a.sh"
    _arm "BASELINE: a pipe whose status is never read is NOT flagged" 0 "0 masking"

    printf 'echo x | grep -qx y || fail "msg"\n' > "$t/a.sh"
    _arm "BASELINE: a predicate tail (grep -q) is NOT flagged" 0 "0 masking"
    printf 'X="$(grep -oE a f | head -1)"; [ -n "$X" ] || fail "none"\n' > "$t/a.sh"
    _arm "BASELINE: || bound to a LATER command is NOT flagged" 0 "0 masking"
    printf 'f() {\n  local x=$(cmd)\n  echo done\n}\n' > "$t/a.sh"
    _arm "BASELINE: local x=\$(cmd) with no status read is NOT flagged" 0 "0 masking"
    printf 'X=$(cmd | head -1 || true)\n' > "$t/a.sh"
    _arm "BASELINE: || true is explicit suppression, NOT flagged" 0 "0 masking"
    printf '( cargo test 2>&1 | tail -8 ) || { echo FATAL; exit 1; }\n' > "$t/a.sh"
    _arm "C2: a CONSEQUENTIAL fallback after a pipe IS flagged" 1 "C2 PIPE-OR"
    printf '[ "$(dig +short x | tail -1)" = "$ip" ] && echo yes\n' > "$t/a.sh"
    _arm "BASELINE: && bound to [ ] outside a \$( ) is NOT flagged" 0 "0 masking"
    printf 'H=$(git ls-remote origin main | cut -c1-7 || echo "?")\n' > "$t/a.sh"
    _arm "BASELINE: || INSIDE a \$( ) substitution is NOT flagged" 0 "0 masking"
    # C6 — the notification-layer instance: the SCRIPT's last command is a filtered pipeline,
    # so whatever reads the script's status (a task notification, a CI job, a caller's &&) reads
    # the filter's. Run 31 hit this twice; no in-file reader exists for C1 to find.
    printf '#!/usr/bin/env bash\ncargo test 2>&1 | tail -8\n' > "$t/a.sh"
    _arm "C6: a script ending in a filtered pipeline is caught" 1 "C6 TRAILING-PIPE"
    printf '#!/usr/bin/env bash\ncargo test 2>&1 | tail -8\nexit "${rc}"\n' > "$t/a.sh"
    _arm "BASELINE: an explicit trailing exit is NOT flagged" 0 "0 masking"
    # PIPEFAIL — under it a pipeline returns the rightmost non-zero status, so none of C1/C2/C6
    # masks anything. A gate that kept flagging a correctly-fixed file would train people to
    # ignore it (Rule 4).
    printf '#!/usr/bin/env bash\nset -uo pipefail\ncargo test 2>&1 | tail -8\n' > "$t/a.sh"
    _arm "BASELINE: pipefail suppresses C6 — the file is correct" 0 "0 masking"
    printf '#!/usr/bin/env bash\nset -uo pipefail\nbash g.sh | sed "s/^/ /"\nrc=$?\n' > "$t/a.sh"
    _arm "BASELINE: pipefail suppresses C1 too" 0 "0 masking"
    # GAP 1 — a heredoc body is DATA. This is sampleproject3's own gate fixture, verbatim, which
    # this detector reported as a live defect and which was relayed to the operator.
    # The fixture body uses C1 in a file WITHOUT pipefail: an earlier version put a pipefail
    # file here, so pipefail suppressed the construction and the arm passed WITHOUT heredoc
    # tracking doing anything — an arm passing for the wrong reason, which survived the
    # "heredoc tracking removed" mutation.
    { printf '#!/usr/bin/env bash\ncat > "$d/a2" <<%s\n' "<<'XEOF'" ;
      printf 'bash g.sh | sed "s/^/ /"\nrc=$?\nXEOF\n' ; } > "$t/a.sh"
    _arm "GAP1: a heredoc body is DATA, not a defect" 0 "0 masking"
    # ...and the CONTROL, so the suppression is not blanket: real code AFTER the heredoc closes
    # must still be caught, or this arm would pass by switching the detector off.
    { printf '#!/usr/bin/env bash\ncat > "$d/a2" <<%s\n' "<<'XEOF'" ;
      printf 'harmless\nXEOF\nbash g.sh | sed "s/^/ /"\nrc=$?\n' ; } > "$t/a.sh"
    _arm "CONTROL: code AFTER a heredoc closes is still caught" 1 "C1 PIPE-THEN-READ"
    # GAP 2 — a quoted literal redirected into a file is a fixture being written. This is the
    # shape THIS file's own arms use, and it is now excluded STRUCTURALLY rather than by the
    # `masking-ok` magic string, which only ever excluded one author's convention.
    printf '#!/usr/bin/env bash\nprintf %s > "$t/x.sh"\n' "'bash g.sh | sed s/a/b/'" > "$t/a.sh"
    _arm "GAP2: a literal written to a file is DATA, not a defect" 0 "0 masking"
    # ---- the 2026-09-07 miss: `$?` inside DOUBLE quotes -----------------------
    # The boundary set was `(^|\s|;)`, so a `"` before the name failed it and this
    # exact form went undetected while three instances of it shipped in one day.
    # `rc=$?` and bare `echo RC=$?` were caught the whole time; coverage of the
    # CLASS was never coverage of the FORMS the class gets written in.
    printf 'bash g.sh 2>&1 | sed "s/^/  /"\necho "RC=$?"\n' > "$t/a.sh"
    _arm "C1: \$? inside DOUBLE quotes is caught" 1 "C1 PIPE-THEN-READ"
    # MUST-NOT-FLAG. `${PIPESTATUS[0]}` is the CORRECT form. A detector that
    # flagged the remedy would train people to delete it, and the next reader
    # would restore the bug to make the gate quiet.
    printf 'bash g.sh 2>&1 | tail -4\nrc=${PIPESTATUS[0]}\n' > "$t/a.sh"
    _arm "MUST-NOT-FLAG: \${PIPESTATUS[0]} is the remedy" 0 "0 masking"
    # MUST-NOT-FLAG. A SINGLE-quoted span is data: `$?` never expands there. This
    # is what keeps the new `"` boundary from re-opening the false-positive family
    # C3 was deliberately cut for.
    printf 'bash g.sh | sed s/a/b/\nprintf %s\n' "'echo \"rc=\$?\"'" > "$t/a.sh"
    _arm "MUST-NOT-FLAG: \$? in a single-quoted literal is data" 0 "0 masking"

    # ---- corpus 2: committed COMMAND TEXT -------------------------------------
    rm -f "$t"/*.sh
    printf 'Step 3 — rebase:\n```bash\ngit rebase origin/main 2>&1 | tail -4\necho "REBASE_EXIT=$?"\n```\n' > "$t/a.md"
    _arm "COMMAND TEXT: the defect in a tagged block is caught" 1 "command text"
    # An UNTAGGED fence is as often OUTPUT as commands. Judging it would be
    # reporting on the wrong subject — this file's own founding defect.
    printf 'Example output:\n```\ngit rebase origin/main 2>&1 | tail -4\necho "REBASE_EXIT=$?"\n```\n' > "$t/a.md"
    _arm "MUST-NOT-FLAG: an untagged fence is not command text" 2 "CANNOT-TELL"
    # pipefail inside the block suppresses, exactly as it does in a .sh file.
    printf '```bash\nset -o pipefail\ngit rebase origin/main 2>&1 | tail -4\necho "RC=$?"\n```\n' > "$t/a.md"
    _arm "COMMAND TEXT: pipefail in the block suppresses" 0 "0 masking"

    # NON-VACUITY on the scan itself.
    rm -f "$t"/*.sh "$t"/*.md
    _arm "CANNOT-TELL: an empty corpus is not a pass" 2 "CANNOT-TELL"

    rm -rf "$t"
    [ "$arms" -ge 27 ] || { echo "VACUOUS self-test: $arms arms" >&2; exit 2; }
    echo "$arms arms, $fails failed"
    [ "$fails" -eq 0 ] && exit 0 || exit 1
fi

scan "${DIRS[@]}"
