#!/usr/bin/env bash
# Operator directive 2026-09-07:
#   "add to the UX changes list the ability to hide/show the right hand panel with
#    the inbox, dock registration form and fleet link"
#
# This is NOT the existing per-panel collapse (COLLAPSIBLE={dock,link}, already PASS via
# check-right-panels-collapsible.sh). The operator asked for ONE control that hides the
# WHOLE right column — and that column carries the INBOX, which index.html:845 explicitly
# left out of the per-panel machinery pending exactly this call.
#
# Word-boundary matching throughout: `col-hidden` must not be satisfied by `col-hidden-x`,
# the substring trap that let `height:100dvh` pass on `min-height:100dvh` (2026-09-07).
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"
J="$R/flagbridge/viewer/assets/app.js"
for f in "$H" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done

fail() { echo "FAIL: $1"; exit 1; }

# 1. The column container the toggle must target.
grep -qE '<aside[^>]*class="[^"]*\bcol\b' "$H" || fail "no <aside class=\"col\"> right column to hide"

# 2. A control that toggles the WHOLE column, distinct from the per-panel dock/link collapse.
#    Accept the obvious vocabulary variants on the READ side (fix-recorded-in-unread-vocabulary,
#    2026-09-07): a good-faith author may name it col/column/side/rail + hide/hidden/collapsed.
TOGGLE_RE='\b(col|column|side|rail)-(hidden|collapsed|hide)\b'
grep -qE "$TOGGLE_RE" "$J" || fail "no whole-column hide/show state in app.js (looked for $TOGGLE_RE)"

# 3. The state must actually be APPLIED to the column element, not merely declared.
grep -qE "(aside|\.col|column)[^\n]{0,120}classList|classList[^\n]{0,120}$TOGGLE_RE" "$J" \
  || fail "the column-hidden state is declared but never applied to the column element"

# 4. A user-reachable control, and it must not be the per-panel one.
grep -qE 'data-(collapse-col|hide-col|col-toggle)|\bid="colhide"|\bclass="[^"]*\bcolhide\b' "$H" \
  || fail "no dedicated hide/show control for the right column in index.html"

# 5. NON-VACUITY: the three regions the operator named must genuinely sit inside that column.
#    A control that hides an empty or unrelated container satisfies 1-4 and delivers nothing.
# NOTE the boundary is spelled out rather than \b: awk uses POSIX ERE, where \b is NOT a word
# boundary (gawk reads it as a backspace), so `\bcol\b` matched ZERO lines here and this clause
# could never pass however correct the markup was — proven by `echo 'the col here' | awk '/\bcol\b/'`
# printing nothing, and by the same awk without \b extracting the 56-line block correctly. The
# header's "word-boundary matching throughout" is right for the grep clauses above and was silently
# wrong for this one. `class="([^"]* )?col( [^"]*)?"` is the same intent in ERE both tools honour:
# it matches class="col" and class="a col b", and still refuses class="column".
col_block=$(awk '/<aside[^>]*class="([^"]* )?col( [^"]*)?"/,/<\/aside>/' "$H")
[ -n "$col_block" ] || fail "VACUOUS: the aside.col block extracted empty"
for want in 'id="dockview"' 'id="rosterview"'; do
  printf '%s' "$col_block" | grep -qF "$want" || fail "VACUOUS: $want is NOT inside the column the toggle hides"
done
printf '%s' "$col_block" | grep -qiE 'inbox' \
  || fail "VACUOUS: the INBOX is not inside the hideable column — the operator named it first"

echo "PASS: one control hides/shows the whole right column, and the inbox + dock form + fleet link are all inside it"
