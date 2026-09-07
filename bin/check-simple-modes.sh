#!/usr/bin/env bash
# bin/check-simple-modes.sh — OP-5.12 SIMPLE three-modes + toggle gate.
#
# The SIMPLE view must offer three modes switched from the title bar — ALL (every term, XO tile a
# distinct border), XOs (one XO per ship), and ZOOM (one term filling the view: an XO term
# interactive, a crew term read-only but scrollable) — with a visible ALL|XOs toggle and a ◂ BACK
# from ZOOM. This drives bin/check-simple-modes.mjs against a PRIVATE console (the operator's live
# console is never touched), points every per-pane ws at a fake server replaying ANSI-COLOURED
# output, and asserts the modes + toggle STRUCTURE and BINDING. Proven RED against origin/main.
# Add `--shot <dir>` to also write the per-mode renders. exec so node's exit code is the gate's.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/check-simple-modes.mjs" --assert "$@"
