#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-watchdog-selftest.sh — regression guard for /nostromo-watchdog PART 3.
#
# WHY THIS EXISTS. On 2026-09-07 the watchdog's BEHIND-vs-DIVERGED test read the
# SHAPE of `git diff --numstat origin/main -- CLAUDE.md`. A modified line is always
# 1 insertion + 1 deletion, so a promotion that EXTENDED AN EXISTING BULLET — the
# common promotion — produced `1 2`, which the shape test called DIVERGED. It
# aborted the resync on a tree that was purely BEHIND, leaving the shared CLAUDE.md
# permanently stale while the controller reads that file AT LAUNCH. The catch was
# manual; this is the codification, so a revert to any shape-based test goes RED.
#
# It also drives PART 3's fast-forward block (the shared clone's resync, used in step 0
# and after each merge), since promotions now land in skill files as well.
#
# It drives the classifier EXTRACTED VERBATIM from the shipped skill markdown, not
# a retyped copy — so doc and behaviour cannot drift apart without failing here.
# Everything runs in a per-user throwaway dir. It never reads or writes any real
# clone, and never touches the controller's shared working tree.
#
# Usage: bin/nostromo-watchdog-selftest.sh          (exit 0 = pass, 1 = fail)
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/.." && pwd)"
SKILL="$REPO_ROOT/.nostromo-review-agent/commands/nostromo-watchdog.md"
ROOT="${TMPDIR:-/tmp}/nostromo-watchdog-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT"
CLASSIFY="$ROOT/classify.sh"
PASS=0; FAIL=0

ok()   { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

# ---------------------------------------------------------------- extract
[ -f "$SKILL" ] || { echo "FAIL  skill file missing: $SKILL"; exit 1; }
if python3 - "$SKILL" "$CLASSIFY" <<'PY'
import sys
src, dst = sys.argv[1], sys.argv[2]
s = open(src).read()
key = "Classify by COMMIT TOPOLOGY"
if key not in s:
    sys.exit("marker '%s' not found in skill" % key)
blk = s[s.index(key):].split("```")[1]
blk = "\n".join(l[3:] if l.startswith("   ") else l for l in blk.splitlines()).strip()
open(dst, "w").write(blk + "\n")
PY
then :; else echo "FAIL  could not extract the classifier from the skill"; exit 1; fi

# --- NON-VACUITY TEETH: a guard whose premise can go empty must fail LOUDLY.
# If extraction silently yielded nothing (or a shape test crept back in), every
# case below would still "run" and report a verdict, which is the worst outcome.
if [ ! -s "$CLASSIFY" ]; then bad "extracted classifier is EMPTY"; fi
grep -q 'rev-list --count' "$CLASSIFY" || bad "extracted classifier does not count commits — is it shape-based again?"
grep -q 'numstat' "$CLASSIFY" && bad "extracted classifier still reads a numstat SHAPE"
[ "$FAIL" = 0 ] || { echo "---- aborting: the thing under test is not what we think"; exit 1; }
ok "classifier extracted from the shipped skill and is commit-topology based"

# ---------------------------------------------------------------- helpers
verdict() { REPO="$1" bash "$CLASSIFY" 2>/dev/null | sed 's/.*: \([a-z]*\) .*/\1/'; }

setup() {                        # $1 = case name -> echoes the case dir
  local d="$ROOT/$1"; rm -rf "$d"; mkdir -p "$d"
  git init -q --bare "$d/origin.git"
  git -C "$d/origin.git" symbolic-ref HEAD refs/heads/main
  git init -q -b main "$d/seed"
  git -C "$d/seed" config user.email t@t; git -C "$d/seed" config user.name t
  printf -- '- bullet one\n- bullet two\n' > "$d/seed/CLAUDE.md"
  git -C "$d/seed" add CLAUDE.md; git -C "$d/seed" commit -qm base
  git -C "$d/seed" remote add origin "$d/origin.git"
  git -C "$d/seed" push -q -u origin HEAD:main
  git clone -q "$d/origin.git" "$d/shared"
  git -C "$d/shared" config user.email t@t; git -C "$d/shared" config user.name t
  # the clone MUST have a checked-out file, else every verdict below is noise
  [ -f "$d/shared/CLAUDE.md" ] || { echo "FAIL  harness broken: clone has no CLAUDE.md"; exit 1; }
  echo "$d"
}

# a promotion that EXTENDS an existing bullet: the exact shape that misfired
promote_extending_a_bullet() {   # $1 = case dir
  printf -- '- bullet one, now extended with the promoted learning\n- bullet two\n- bullet three (new)\n' > "$1/seed/CLAUDE.md"
  git -C "$1/seed" commit -qam promote; git -C "$1/seed" push -q origin HEAD:main
}

check() {                        # $1 label  $2 repo  $3 expected
  local got shape; got="$(verdict "$2")"
  shape="$(git -C "$2" diff --numstat origin/main -- CLAUDE.md | tr '\t' ' ')"
  if [ "$got" = "$3" ]; then ok "$(printf '%-38s -> %-9s (numstat %s)' "$1" "$got" "${shape:-none}")"
  else bad "$(printf '%-38s -> %-9s expected %s' "$1" "$got" "$3")"; fi
}

# ---------------------------------------------------------------- BEHIND (the bug)
d=$(setup caseA); promote_extending_a_bullet "$d"; git -C "$d/shared" fetch -q origin main
check "behind, promotion MODIFIED a line" "$d/shared" behind     # numstat 1 2; old test said diverged

d=$(setup caseF)
printf -- '- bullet one\n- bullet two\n- bullet three (new)\n' > "$d/seed/CLAUDE.md"
git -C "$d/seed" commit -qam add; git -C "$d/seed" push -q origin HEAD:main
git -C "$d/shared" fetch -q origin main
check "behind, promotion only ADDED" "$d/shared" behind

# ---------------------------------------------------------------- DIVERGED (must still fire)
d=$(setup caseB); promote_extending_a_bullet "$d"
printf -- '- bullet one\n- bullet two\n- LOCAL controller drift not on origin\n' > "$d/shared/CLAUDE.md"
git -C "$d/shared" fetch -q origin main
check "diverged: origin moved + local dirty" "$d/shared" diverged
# ...and prove the RED is FOR divergence, not some incidental difference
if git -C "$d/shared" show origin/main:CLAUDE.md | grep -qF 'LOCAL controller drift'
then bad "diverged red is incidental — origin/main already holds the local line"
else ok  "diverged red is genuine: the local line is absent from origin/main"; fi

d=$(setup caseE); promote_extending_a_bullet "$d"
printf -- '- bullet one\n- bullet two\n- committed local drift\n' > "$d/shared/CLAUDE.md"
git -C "$d/shared" commit -qam local-drift; git -C "$d/shared" fetch -q origin main
check "diverged: local COMMIT + origin moved" "$d/shared" diverged

# ---------------------------------------------------------------- AHEAD / IDENTICAL
d=$(setup caseC)
printf -- '- bullet one\n- bullet two\n- fresh local drift\n' > "$d/shared/CLAUDE.md"
git -C "$d/shared" fetch -q origin main
check "ahead: origin never moved" "$d/shared" ahead

d=$(setup caseD); git -C "$d/shared" fetch -q origin main
check "identical" "$d/shared" identical

# ---------------------------------------------------------------- STALE COPY (not drift)
# an earlier surgical resync left a copy of a version origin/main has had; origin then
# moved again. That is staleness: it must read behind, never diverged (a false page).
d=$(setup caseG); promote_extending_a_bullet "$d"; git -C "$d/shared" fetch -q origin main
git -C "$d/shared" show origin/main:CLAUDE.md > "$d/shared/CLAUDE.md"
printf -- '- bullet one, now extended with the promoted learning\n- bullet two\n- bullet three (new)\n- a later promotion\n' > "$d/seed/CLAUDE.md"
git -C "$d/seed" commit -qam later; git -C "$d/seed" push -q origin HEAD:main; git -C "$d/shared" fetch -q origin main
check "stale surgical copy, origin moved again" "$d/shared" behind

# ---------------------------------------------------------------- ledger hash form
# Defect 2: the promote ledger deduped by BASENAME, so an EDITED memory file could
# never be re-promoted. The fix keys it by content hash. Extract the hash form FROM
# THE SKILL (never retype it — a test that grades a copy of the doc is circular),
# substitute real paths for its placeholders, and prove it moves on an edit.
H="$ROOT/hash"; mkdir -p "$H/a" "$H/b"
printf 'one\n' > "$H/a/s.md"; printf 'two\n' > "$H/b/s.md"
python3 - "$SKILL" "$ROOT/hash.sh" "$H" <<'PY'
import sys
src, dst, h = sys.argv[1:4]
s = open(src).read()
key = "one slug; list its copies EXPLICITLY"
if key not in s:
    sys.exit("ledger hash snippet missing from skill")
line = [l for l in s[s.index(key):].splitlines() if l.startswith("cat $(")][0]
line = line.replace("<dirA>/<slug>.md", h + "/a/s.md") \
           .replace("<dirB>/<slug>.md", h + "/b/s.md")
if "<dir" in line or "<slug>" in line:
    sys.exit("unsubstituted placeholder in ledger hash snippet: " + line)
# a third clone that does NOT have the slug must be tolerated, not fatal
line = line.replace("2>/dev/null", h + "/missing/s.md 2>/dev/null")
open(dst, "w").write(line + "\n")
PY
[ -s "$ROOT/hash.sh" ] || { bad "could not extract the ledger hash form from the skill"; }
grep -q 'sha256sum' "$ROOT/hash.sh" || bad "extracted ledger form does not hash CONTENT — is it name-only again?"
h() { bash "$ROOT/hash.sh" 2>/dev/null; }
H1="$(h)"; printf 'one, now extended\n' > "$H/a/s.md"; H2="$(h)"
if [ -n "$H1" ] && [ "$H1" != "$H2" ]
then ok  "ledger hash moves when a memory file is EDITED (absent clone tolerated)"
else bad "ledger hash is blind to an edit — update-dedup defect is back"; fi

# ---------------------------------------------------------------- fast-forward the shared clone
# Promotions land in skill files, and a NEW file only reaches the shared clone by a
# fast-forward: a surgically written copy is untracked, and git refuses every later
# fast-forward over it, even when the bytes match; a CLAUDE.md that is dirty against
# HEAD blocks it the same way. The block is EXTRACTED VERBATIM from the skill.
FFB="$ROOT/ff.sh"
if python3 - "$SKILL" "$FFB" <<'PY'
import sys
src, dst = sys.argv[1], sys.argv[2]
s = open(src).read()
key = "Fast-forward the shared clone"
if key not in s:
    sys.exit("marker '%s' not found in skill" % key)
blk = s[s.index(key):].split("```")[1]
blk = "\n".join(l[3:] if l.startswith("   ") else l for l in blk.splitlines()).strip()
open(dst, "w").write(blk + "\n")
PY
then :; else bad "could not extract the fast-forward block from the skill"; fi
if [ ! -s "$FFB" ]; then bad "extracted fast-forward block is EMPTY"; fi
grep -q 'merge --ff-only' "$FFB" || bad "extracted block never fast-forwards"
grep -q 'rev-list --count origin/main..HEAD' "$FFB" || bad "extracted block does not check for local commits"
grep -q 'abbrev-ref HEAD' "$FFB" || bad "extracted block does not check the branch"
grep -q 'checkout -- CLAUDE.md' "$FFB" || bad "extracted block cannot heal a CLAUDE.md that blocks the fast-forward"

ff()   { REPO="$1" OVERWRITE_OK="$2" bash "$FFB" 2>/dev/null; }
blob() { git -C "$1" hash-object "$2"; }
at_origin() { [ "$(git -C "$1" rev-parse HEAD)" = "$(git -C "$1" rev-parse origin/main)" ]; }
promote_new_skill() {            # $1 = case dir: origin gains a NEW skill file (CLAUDE.md untouched)
  mkdir -p "$1/seed/.nostromo-review-agent/skills/demo"
  printf 'skill v1\n' > "$1/seed/.nostromo-review-agent/skills/demo/SKILL.md"
  git -C "$1/seed" add -A; git -C "$1/seed" commit -qm promote; git -C "$1/seed" push -q origin HEAD:main
}
ship_edits_claude_md() {         # $1 = case dir, $2 = a line another ship adds to CLAUDE.md
  printf -- '%s\n' "$2" >> "$1/seed/CLAUDE.md"
  git -C "$1/seed" commit -qam "another ship"; git -C "$1/seed" push -q origin HEAD:main
}

d=$(setup caseF1); promote_new_skill "$d"; out=$(ff "$d/shared" yes)
if printf '%s' "$out" | grep -q 'fast-forwarded' && at_origin "$d/shared" \
   && [ -f "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md" ] && [ -z "$(git -C "$d/shared" status --porcelain)" ]
then ok  "ff: a clean clone fast-forwards; the NEW skill file arrives; tree clean"
else bad "ff: a clean clone did not fast-forward cleanly ($out)"; fi

d=$(setup caseF2)
printf 'notes v1\n' > "$d/seed/notes.md"; git -C "$d/seed" add notes.md
git -C "$d/seed" commit -qm notes; git -C "$d/seed" push -q origin HEAD:main
git -C "$d/shared" pull -q --ff-only origin main
printf 'notes v1\nlocal edit in progress\n' > "$d/shared/notes.md"
promote_new_skill "$d"; out=$(ff "$d/shared" yes)
if printf '%s' "$out" | grep -q 'fast-forwarded' && grep -q 'local edit in progress' "$d/shared/notes.md" \
   && [ -f "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md" ]
then ok  "ff: an unrelated uncommitted edit survives the fast-forward"
else bad "ff: an unrelated uncommitted edit was lost or blocked the fast-forward ($out)"; fi

d=$(setup caseF3); ship_edits_claude_md "$d" "- from another ship"
git -C "$d/shared" fetch -q origin main; git -C "$d/shared" show origin/main:CLAUDE.md > "$d/shared/CLAUDE.md"
promote_new_skill "$d"; out=$(ff "$d/shared" yes)
if printf '%s' "$out" | grep -q 'fast-forwarded' && at_origin "$d/shared" \
   && [ -f "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md" ] && [ -z "$(git -C "$d/shared" status --porcelain)" ]
then ok  "ff: a stale identical copy of CLAUDE.md is healed, and the skill still arrives"
else bad "ff: a stale identical copy of CLAUDE.md kept the clone stuck ($out)"; fi

d=$(setup caseF4); ship_edits_claude_md "$d" "- ship A"
git -C "$d/shared" fetch -q origin main; git -C "$d/shared" show origin/main:CLAUDE.md > "$d/shared/CLAUDE.md"
ship_edits_claude_md "$d" "- ship B"; promote_new_skill "$d"; out=$(ff "$d/shared" yes)
if printf '%s' "$out" | grep -q 'fast-forwarded' && at_origin "$d/shared" && grep -q 'ship B' "$d/shared/CLAUDE.md"
then ok  "ff: an older stale copy is healed too; the clone reaches origin/main"
else bad "ff: an older stale copy blocked the clone ($out)"; fi

d=$(setup caseF5); H0=$(git -C "$d/shared" rev-parse HEAD)
printf -- '- written mid-flight\n' >> "$d/shared/CLAUDE.md"; KEPT=$(blob "$d/shared" CLAUDE.md)
ship_edits_claude_md "$d" "- upstream"; out=$(ff "$d/shared" no)
if printf '%s' "$out" | grep -q 'SKIPPED' && [ "$(blob "$d/shared" CLAUDE.md)" = "$KEPT" ] \
   && [ "$(git -C "$d/shared" rev-parse HEAD)" = "$H0" ]
then ok  "ff: a mid-flight write is kept byte for byte when upstream also changed CLAUDE.md"
else bad "ff: a mid-flight write was overwritten or the clone moved ($out)"; fi

d=$(setup caseF6); printf -- '- written mid-flight\n' >> "$d/shared/CLAUDE.md"; KEPT=$(blob "$d/shared" CLAUDE.md)
promote_new_skill "$d"; out=$(ff "$d/shared" no)
if printf '%s' "$out" | grep -q 'fast-forwarded' && [ "$(blob "$d/shared" CLAUDE.md)" = "$KEPT" ] \
   && [ -f "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md" ]
then ok  "ff: a mid-flight write survives a fast-forward that does not touch CLAUDE.md"
else bad "ff: a mid-flight write was lost, or the skill did not arrive ($out)"; fi

d=$(setup caseF7); git -C "$d/shared" checkout -q -b feature; KEPT=$(blob "$d/shared" CLAUDE.md)
ship_edits_claude_md "$d" "- upstream"; out=$(ff "$d/shared" yes)
if [ "$(git -C "$d/shared" rev-parse --abbrev-ref HEAD)" = feature ] \
   && [ "$(git -C "$d/shared" rev-list --count feature..origin/main)" -ge 1 ] \
   && [ "$(blob "$d/shared" CLAUDE.md)" = "$KEPT" ] && printf '%s' "$out" | grep -q 'SKIPPED'
then ok  "ff: a clone on another branch is left alone"
else bad "ff: a clone on another branch was moved or written ($out)"; fi

d=$(setup caseF8); printf 'local\n' > "$d/shared/local.txt"; git -C "$d/shared" add local.txt
git -C "$d/shared" commit -qm "local commit"; H0=$(git -C "$d/shared" rev-parse HEAD)
ship_edits_claude_md "$d" "- upstream"; out=$(ff "$d/shared" yes)
if [ "$(git -C "$d/shared" rev-parse HEAD)" = "$H0" ] && printf '%s' "$out" | grep -q 'refused' \
   && git -C "$d/shared" show origin/main:CLAUDE.md | cmp -s - "$d/shared/CLAUDE.md"
then ok  "ff: main with a local commit is never moved; CLAUDE.md is refreshed surgically"
else bad "ff: main with a local commit was moved, or CLAUDE.md not refreshed ($out)"; fi

d=$(setup caseF9); mkdir -p "$d/shared/.nostromo-review-agent/skills/demo"; printf 'my draft\n' > "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md"
promote_new_skill "$d"; out=$(ff "$d/shared" yes)
if grep -q 'my draft' "$d/shared/.nostromo-review-agent/skills/demo/SKILL.md" && printf '%s' "$out" | grep -q 'untracked'
then ok  "ff: an untracked collision refuses the fast-forward, keeps the file and names the reason"
else bad "ff: an untracked collision was clobbered or the reason hidden ($out)"; fi

echo "---- pass=$PASS fail=$FAIL"
[ "$FAIL" = 0 ]
