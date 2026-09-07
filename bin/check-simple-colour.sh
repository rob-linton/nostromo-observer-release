#!/usr/bin/env bash
# bin/check-simple-colour.sh — OP-5.13 SIMPLE-tile colour gate.
#
# The SIMPLE per-pane ws carries RAW ANSI bytes; the tiles must render them IN COLOUR (like Claude
# Code), not stripAnsi them to monochrome. This drives bin/check-simple-colour.mjs, which lifts
# `ansiRenderTail` out of app.js, proves it renders SGR foreground colour + bold as HTML spans while
# consuming the escapes + escaping HTML, and asserts flushSimple actually wires it into the tile
# (so a revert to stripAnsi/textContent goes RED). exec so the node exit code is the gate's.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/check-simple-colour.mjs" "$@"
