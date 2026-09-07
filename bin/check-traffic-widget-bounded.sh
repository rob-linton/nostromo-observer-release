#!/usr/bin/env bash
# Operator 2026-09-07, with a screenshot: "the traffic widget is way too long and causing the ship
# bridge window to scroll". .tlog (index.html:835) sets font/colour/padding and NO height bound, so an
# append-only nudge log grows without limit and drags the page with it.
#
# NOTE this is the region check-bridge-fits-window.sh EXCLUDES as "append-only content scrolls by
# design" — so the document-level fit check passes while the operator's actual complaint stands. That
# exclusion is why this needs its own check rather than a clause there.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; V="$R/flagbridge/viewer/index.html"
[ -r "$V" ] || { echo "CHECK_BROKEN: cannot read $V"; exit 2; }
# The traffic log's OWN rule (or its container's) must bound height AND scroll internally.
rule=$(awk '/[.#][A-Za-z0-9_-]*(tlog|traffic)[A-Za-z0-9_-]*[^{]*\{/,/\}/' "$V" | tr -d '\n')
[ -n "$rule" ] || { echo "FAIL: VACUOUS — no .tlog/traffic rule found to bound"; exit 1; }
printf '%s' "$rule" | grep -qE 'max-height:[^;]*(px|vh|dvh|em|%)' \
  || { echo "FAIL: the TRAFFIC log has no max-height — an append-only feed grows the page without limit: ${rule:0:140}"; exit 1; }
printf '%s' "$rule" | grep -qE 'overflow(-y)?:\s*(auto|scroll)' \
  || { echo "FAIL: the TRAFFIC log is bounded but does not scroll internally — content would be clipped and unreachable"; exit 1; }
echo "PASS: the TRAFFIC log is height-bounded and scrolls internally"
