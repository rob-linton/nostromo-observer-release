#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# nostromo-dock.sh — Docking Code CLI fallback (S3.7 / MASTER_PLAN §9.4.2 H12).
#
#   nostromo-dock.sh mint [--scope view|control|xo] [--label TEXT] [--hours N]
#   nostromo-dock.sh list
#   nostromo-dock.sh revoke <client-id | --code <kid>>
#   nostromo-dock.sh allow-control <on [hours] | off>
#   nostromo-dock.sh rotate-identity
#
# The primary way to mint a Docking Code is the XO window's DOCKING panel (H11);
# this is the shell fallback for the same broker pairing API (H3). It refuses to
# run inside Claude Code or when stdout is not a terminal, because a Docking Code
# is a live console credential and must never land in the -inform Slack mirror, a
# transcript, a pipe or a file (§8 T12, §9.5 "If a code leaks").
#
# CONTRACT: the routes + request/response JSON below follow MASTER_PLAN §9.4.2 H3
# and §9.5. The broker side (broker/src/pairing.rs) is w1's S3.2; until it lands,
# this CLI is static-checked only (bash -n + shellcheck) and its live behaviour is
# verified at gate G-3. If S3.2 names a field/route differently, reconcile HERE —
# w1 publishes any deviation through the controller.
#
# Env: OBSERVER_TERM_BROKER_URL (default http://127.0.0.1:8910),
#      NOSTROMO_REVIEW_OBSERVER_TERM_DIR        (default ~/.observer-term-review).
# Tokens: the widen-direction routes (mint / control-window / rotate) use the
#      term-only mint token (<dir>/mint.token, H11); the read/deny routes (list /
#      revoke) use the broker bearer (<dir>/token). A shell as this login can read
#      either — the token is friction + visibility, not a boundary (§9.5).

set -euo pipefail

PROG="nostromo-dock"
BROKER_URL="${OBSERVER_TERM_BROKER_URL:-http://127.0.0.1:8910}"
DIR="${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}"
MINT_TOKEN_FILE="$DIR/mint.token"
BEARER_TOKEN_FILE="$DIR/token"

die() {
  echo "$PROG: $*" >&2
  exit 1
}

usage() {
  sed -n '3,26p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

# --- refusals (H12): never inside Claude Code, never to a non-tty ------------
refuse_unsafe_context() {
  if [[ -n "${CLAUDECODE:-}" ]] || compgen -v 2>/dev/null | grep -q '^CLAUDE_CODE_'; then
    die "refusing to run inside Claude Code — a Docking Code is a secret and the
      controller conversation is mirrored to Slack. Mint it in the DOCKING panel
      or a real terminal shell."
  fi
  if [[ ! -t 1 ]]; then
    die "refusing — stdout is not a terminal. A Docking Code must not be piped or
      redirected into a file, log or transcript. Run this in an interactive shell."
  fi
}

read_token() { # file human-name
  local f="$1" name="$2" tok
  [[ -f "$f" ]] || die "$name not found at $f (is the broker running on this login?)"
  tok="$(cat "$f")"
  [[ -n "$tok" ]] || die "$name at $f is empty"
  printf '%s' "$tok"
}

# json_field <field> : read a JSON object on stdin, print the top-level field
# (empty if absent). python3 is present fleet-wide; no jq dependency.
json_field() {
  python3 -c 'import sys,json
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
v = d.get(sys.argv[1], "")
print(v if not isinstance(v, (dict, list)) else json.dumps(v))' "$1"
}

# http <METHOD> <path> <token-file> [json-body]
# Prints the response body to stdout; on a non-2xx status, prints the body's
# error (or the raw body) to stderr and returns 1 so the broker's own message
# (e.g. the exact .env fix on a loopback bind) reaches the operator verbatim.
http() {
  local method="$1" path="$2" token_file="$3" body="${4:-}" tok resp status payload
  tok="$(read_token "$token_file" "token")"
  local args=(--silent --show-error -X "$method"
    -H "Authorization: Bearer $tok" -w $'\n%{http_code}')
  if [[ -n "$body" ]]; then
    args+=(-H "Content-Type: application/json" --data "$body")
  fi
  resp="$(curl "${args[@]}" "$BROKER_URL$path")" || die "cannot reach the broker at $BROKER_URL (is it running?)"
  status="${resp##*$'\n'}"
  payload="${resp%$'\n'*}"
  if [[ "$status" =~ ^2[0-9][0-9]$ ]]; then
    printf '%s' "$payload"
    return 0
  fi
  local msg
  msg="$(printf '%s' "$payload" | json_field error)"
  [[ -n "$msg" ]] || msg="$payload"
  echo "$PROG: broker returned $status: $msg" >&2
  return 1
}

# render a Docking Code as a QR when qrencode is present, else upper-cased text
# (the Bech32 alphabet upper-cases into the QR alphanumeric mode). qrencode is
# absent on this box; the upper-case string still scans/copies.
show_qr() {
  local code="$1"
  if command -v qrencode >/dev/null 2>&1; then
    qrencode -t ansiutf8 "$code"
  else
    echo "  (qrencode not installed — scan the upper-case form below or copy the key)"
    printf '  %s\n' "$(printf '%s' "$code" | tr '[:lower:]' '[:upper:]')"
  fi
}

cmd_mint() {
  local scope="control" label="" hours=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --scope) scope="${2:?--scope needs a value}"; shift 2 ;;
      --label) label="${2:?--label needs a value}"; shift 2 ;;
      --hours) hours="${2:?--hours needs a value}"; shift 2 ;;
      *) die "mint: unknown argument '$1' (see: $PROG --help)" ;;
    esac
  done
  case "$scope" in view|control|xo) ;; *) die "mint: --scope must be view, control or xo" ;; esac
  [[ -n "$label" ]] || label="$(id -un)@$(hostname -s 2>/dev/null || hostname)"

  # Build the mint request (H3 POST /pairing/keys, mint token).
  local body
  body="$(python3 -c 'import sys,json
o={"scope":sys.argv[1],"label":sys.argv[2]}
if sys.argv[3]:
    o["hours"]=int(sys.argv[3])
print(json.dumps(o))' "$scope" "$label" "$hours")"

  local resp code kid fp
  resp="$(http POST /pairing/keys "$MINT_TOKEN_FILE" "$body")" || exit 1
  code="$(printf '%s' "$resp" | json_field code)"
  kid="$(printf '%s' "$resp" | json_field kid)"
  fp="$(printf '%s' "$resp" | json_field fingerprint)"
  [[ -n "$code" ]] || die "broker did not return a Docking Code (response: $resp)"

  echo
  echo "DOCKING CODE ($scope · $label)"
  echo "  $code"
  echo
  show_qr "$code"
  echo
  [[ -n "$fp" ]] && echo "  fingerprint: $fp"
  [[ -n "$kid" ]] && echo "  key id: $kid"
  echo
  echo "  This is a live credential, shown once. Copy it now; it will NOT be shown"
  echo "  again. Revoke it on this ship with:  $PROG revoke --code ${kid:-<kid>}"
}

cmd_list() {
  local resp
  resp="$(http GET /pairing "$BEARER_TOKEN_FILE")" || exit 1
  if command -v python3 >/dev/null 2>&1; then
    printf '%s' "$resp" | python3 -m json.tool 2>/dev/null || printf '%s\n' "$resp"
  else
    printf '%s\n' "$resp"
  fi
}

cmd_revoke() {
  [[ $# -ge 1 ]] || die "revoke: needs a client id, or --code <kid> for an unbound code"
  if [[ "$1" == "--code" ]]; then
    local kid="${2:?revoke --code needs a kid}"
    http DELETE "/pairing/keys/$kid" "$BEARER_TOKEN_FILE" >/dev/null || exit 1
    echo "$PROG: revoked code $kid"
  else
    local cid="$1"
    http DELETE "/pairing/clients/$cid" "$BEARER_TOKEN_FILE" >/dev/null || exit 1
    echo "$PROG: revoked console $cid (its live sockets close within ~1 s)"
  fi
}

cmd_allow_control() {
  [[ $# -ge 1 ]] || die "allow-control: expects 'on [hours]' or 'off'"
  local hours
  case "$1" in
    on)  hours="${2:-12}" ;;
    off) hours=0 ;;
    *)   die "allow-control: expects 'on [hours]' or 'off'" ;;
  esac
  http POST /pairing/control-window "$MINT_TOKEN_FILE" "{\"hours\": $hours}" >/dev/null || exit 1
  if [[ "$hours" == "0" ]]; then
    echo "$PROG: control window CLOSED (paired consoles degrade to view)"
  else
    echo "$PROG: control window OPEN for $hours h"
  fi
}

cmd_rotate_identity() {
  # Mints a new console TLS keypair + pin; every paired console gets pin-mismatch
  # and must re-pair (SSH changed-host-key semantics, §9.5). Route per H2/H3.
  http POST /pairing/rotate-identity "$MINT_TOKEN_FILE" >/dev/null || exit 1
  echo "$PROG: console identity rotated — every paired console must re-pair (pin changed)."
}

main() {
  [[ $# -ge 1 ]] || usage 1
  case "$1" in
    -h|--help|help) usage 0 ;;
  esac
  refuse_unsafe_context
  local sub="$1"; shift
  case "$sub" in
    mint)            cmd_mint "$@" ;;
    list)            cmd_list "$@" ;;
    revoke)          cmd_revoke "$@" ;;
    allow-control)   cmd_allow_control "$@" ;;
    rotate-identity) cmd_rotate_identity "$@" ;;
    *)               die "unknown command '$sub' (see: $PROG --help)" ;;
  esac
}

main "$@"
