#!/usr/bin/env bash
# Operator directive 2026-09-07:
#   "Show the number of unread messages in the inbox a a red circle with the number
#    in white inside"
#
# Three properties, each separately failable, because a badge that is present but grey,
# or red but square, or circular but showing a hardcoded 0, each satisfies a naive check
# while delivering none of what was asked. The count must be DATA-DRIVEN: a literal in the
# markup passes a presence test forever and is the present-but-empty class in another dress.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"
J="$R/flagbridge/viewer/assets/app.js"
for f in "$H" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done

fail() { echo "FAIL: $1"; exit 1; }

# 1. A badge element exists and is named for the unread count.
BADGE_RE='\b(unread|inbox)-?(badge|count|pip|dot)\b|\bbadge-unread\b'
grep -qiE "$BADGE_RE" "$H" || fail "no unread-count badge element in index.html (looked for $BADGE_RE)"

# 2. It is a CIRCLE. Extract the badge's own rule and test THAT, not the whole stylesheet —
#    a border-radius anywhere in 1100 lines of CSS is not evidence about this element.
rule=$(awk '/[.#][A-Za-z0-9_-]*(unread|inbox)[A-Za-z0-9_-]*(badge|count|pip)[^{]*\{/,/\}/' "$H" | tr -d '\n')
[ -n "$rule" ] || fail "VACUOUS: found a badge in the markup but no CSS rule for it"
printf '%s' "$rule" | grep -qE 'border-radius:[[:space:]]*(50%|999|9999|1e|100%)' \
  || fail "the unread badge is not a circle (its rule has no round border-radius): ${rule:0:120}"

# 3. RED ground, WHITE number — both, on that same rule.
printf '%s' "$rule" | grep -qiE 'background(-color)?:[^;]*(red|#[a-f0-9]*[c-f][0-9a-f]{0,1}[0-3]{2}|var\(--[a-z-]*(red|danger|alert|crit)[a-z-]*\)|rgb\([[:space:]]*[12][0-9]{2})' \
  || fail "the unread badge has no red background: ${rule:0:160}"
printf '%s' "$rule" | grep -qiE 'color:[[:space:]]*(#fff|#ffffff|white|var\(--[a-z-]*(white|on-accent)[a-z-]*\))' \
  || fail "the unread badge's number is not white: ${rule:0:160}"

# 4. The NUMBER IS DATA-DRIVEN — written from a count, never a literal in the markup.
grep -qE '(textContent|innerText)[[:space:]]*=[^;]*(unread|count)|(unread|count)[^;]{0,60}(textContent|innerText)' "$J" \
  || fail "the badge number is never written from data — a hardcoded literal passes forever"

# 5. NON-VACUITY: the badge must sit with the INBOX, not float anywhere in the page.
grep -qiE 'inbox[^\n]{0,400}'"$BADGE_RE"'|'"$BADGE_RE"'[^\n]{0,400}inbox' "$H" \
  || fail "VACUOUS: the badge is not anchored to the inbox region"

echo "PASS: the inbox carries a red circular badge whose white number is written from the unread count"
