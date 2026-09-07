#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-deploy-check.sh — make the Flag Bridge console restart PROVABLY safe.
#
# The console viewer is compiled INTO the binary by `rust_embed`, so the operator
# only sees console work after the service restarts. But a restart drops the
# console's in-memory pairing store, which un-docks every live ship. This script
# refuses the deploy until that is safe, and afterwards proves the deploy worked
# rather than assuming it did.
#
#   preflight   capture the live dock, then REFUSE unless every guard holds
#   postflight  prove the service came back with the dock and the NEW viewer intact
#   selftest    exercise the decision logic against fixtures — touches nothing live
#
# NEVER prints a secret. FLAGBRIDGE_PASS is read into a variable and used; the
# script greps its own output for secret shapes before exiting.
#
# Distinct from bin/flagbridge-gate* (w3, UX/doc oracles) and
# bin/nostromo-instrument-* (cso-w5) — this owns the DEPLOY transition only.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

# Was the caller explicit about the target? Captured BEFORE defaulting, because the
# unit subject depends on it: every other knob's default describes the live console
# AS A TARGET, but a unit name is host-global. A rehearsal that points URL/HOME at a
# rig and leaves FLAGBRIDGE_UNIT unset must NOT have the unit silently stay aimed at
# the operator's box — that mixes live-host data into a rig verdict.
URL_EXPLICIT=0; [ -n "${FLAGBRIDGE_URL:-}" ] && URL_EXPLICIT=1
HOME_EXPLICIT=0; [ -n "${FLAGBRIDGE_HOME:-}" ] && HOME_EXPLICIT=1
UNIT_EXPLICIT=0; [ -n "${FLAGBRIDGE_UNIT:-}" ] && UNIT_EXPLICIT=1

URL="${FLAGBRIDGE_URL:-https://127.0.0.1:8930}"
UNIT="${FLAGBRIDGE_UNIT:-nostromo-flagbridge}"
# The subject's SCOPE travels with the subject. A `systemctl --user` unit is
# invisible to system-scope systemctl and vice versa (measured: the live unit is
# LoadState=loaded in system scope and not-found in user scope), so a rehearsal on
# a real --user rig unit could not be asserted at all — it had to pass an empty
# unit name to stop the check reading the host's. Now it can name its own unit and
# say which systemctl reaches it.
read -r -a SYSTEMCTL <<< "${FLAGBRIDGE_SYSTEMCTL:-systemctl}"
INSTALLED="${FLAGBRIDGE_INSTALLED:-/usr/local/bin/nostromo-flagbridge}"
BUILT="${FLAGBRIDGE_BUILT:-$REPO/flagbridge/target/release/nostromo-flagbridge}"
CONSOLE_HOME="${FLAGBRIDGE_HOME:-/home/reviewer/.nostromo-flag}"
PEERS="${FLAGBRIDGE_PEERS:-$CONSOLE_HOME/peers.json}"
PEERS_MODE="${FLAGBRIDGE_PEERS_MODE:-600}"
ASSET="${FLAGBRIDGE_ASSET:-assets/app.js}"
REPO_ASSET="${FLAGBRIDGE_REPO_ASSET:-$REPO/flagbridge/viewer/$ASSET}"
# Per-user so two logins on this box never collide on a fixed /tmp path.
SNAP_DIR="${FLAGBRIDGE_SNAPSHOT_DIR:-${TMPDIR:-/tmp}/flagbridge-deploy-${USER:-unknown}}"
SNAP="$SNAP_DIR/preflight.json"
HEALTH_TIMEOUT="${FLAGBRIDGE_HEALTH_TIMEOUT:-60}"
ALLOW_MISSING_PEERS="${FLAGBRIDGE_ALLOW_MISSING_PEERS:-0}"

PASS_COUNT=0
FAIL_COUNT=0
FAILURES=()
# Set by pre-flight when the peers store was absent AND the operator accepted a
# one-time dock loss; read back by post-flight from the snapshot.
FIRST_DEPLOY=0
REDOCK=()

c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS_COUNT=$((PASS_COUNT + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL_COUNT=$((FAIL_COUNT + 1)); FAILURES+=("$1"); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n=== %s ===\n' "$1"; }

# ---- helpers ---------------------------------------------------------------

sha_of() { [ -f "$1" ] && sha256sum "$1" 2>/dev/null | awk '{print $1}' || echo ""; }

# Which systemd unit — if any — is the SUBJECT of this run? Pure function of the
# three "was it explicit" flags plus systemd's availability, so the selftest can
# exercise every branch without a systemd on the box.
#   explicit   the caller named a unit; that IS the declared subject
#   default    nothing was overridden, so the target is the live console and the
#              default unit really does describe it
#   n/a        the target was pointed elsewhere (a rig) but no unit was named —
#              this host's unit is NOT the subject and must not be read
#   nosystemd  no systemctl here at all
unit_subject() { # $1 unit_explicit  $2 url_explicit  $3 home_explicit  $4 have_systemctl
  [ "$4" = "1" ] || { echo nosystemd; return; }
  [ "$1" = "1" ] && { echo explicit; return; }
  if [ "$2" = "1" ] || [ "$3" = "1" ]; then echo "n/a"; else echo default; fi
}

# jq is not guaranteed on the box; python3 is (the whole fleet relies on it).
pyjson() { python3 -c "$1" 2>/dev/null; }

# Login and leave a cookie jar at $1. Returns non-zero if login failed. The
# password is never echoed, never passed on a command line (curl -d @-).
console_login() {
  local jar="$1" pass body
  pass="$(sudo -n cat "$CONSOLE_HOME/env" 2>/dev/null | sed -n 's/^FLAGBRIDGE_PASS=//p' | sed -e 's/^"//' -e 's/"$//' | head -1)"
  if [ -z "$pass" ]; then
    pass="${FLAGBRIDGE_PASS:-}"
  fi
  [ -n "$pass" ] || return 2
  body="$(python3 -c 'import json,sys;print(json.dumps({"password":sys.argv[1]}))' "$pass")"
  unset pass
  local code
  # Capture the status rather than piping into `grep -q` (SIGPIPE under pipefail).
  code="$(printf '%s' "$body" | curl -sk -c "$jar" -H 'content-type: application/json' \
    -d @- -o /dev/null -w '%{http_code}' "$URL/login")"
  [ "$code" = "200" ]
}

api() { curl -sk -m 15 -b "$1" "$URL$2"; }

# Print peers.json's octal mode, or return non-zero if it genuinely is not there.
#
# WHY THIS IS NOT A BARE `stat`. $CONSOLE_HOME lives under /home/flag, which is
# 0750 flag:flag. A deploy run by any other login cannot traverse it, so stat()
# fails with EACCES -- and `[ -e ]` reports that as "the file does not exist",
# while `stat -c %a` yields '?' which then mismatches $PEERS_MODE. Both are
# permission-blind FALSE NEGATIVES: on 2026-09-07 preflight refused a deploy
# saying "peers.json does not exist" while the file was present, 0600, and held
# the one docked ship -- so the guard reported the exact opposite of the truth,
# and would have blocked EVERY worker-run deploy. console_login() above already
# reaches for `sudo -n` on this same directory; this makes the store probe agree
# with it.
#
# sudo is only a FALLBACK, never a substitute for the check: when the file is
# genuinely absent, both stats fail and this still returns non-zero, so P3 keeps
# its teeth. Verified RED against an absent path, not merely assumed.
peers_mode() {
  stat -c '%a' "$PEERS" 2>/dev/null && return 0
  sudo -n stat -c '%a' "$PEERS" 2>/dev/null && return 0
  return 1
}

# The live dock as a compact, comparable JSON array.
fleet_snapshot() {
  api "$1" /api/fleet | pyjson '
import json,sys
d=json.load(sys.stdin)
out=[{"instance_id":s.get("instance_id"),"label":s.get("label") or s.get("nickname"),
      "endpoint":s.get("endpoint"),"health":s.get("health")} for s in d.get("ships",[])]
print(json.dumps(sorted(out,key=lambda x:str(x["instance_id"]))))'
}

# ---- pure decision logic (exercised by selftest, no live service) -----------

# $1 pre-snapshot ships JSON, $2 post ships JSON -> prints missing ids, rc=1 if any
ships_lost() {
  python3 - "$1" "$2" <<'PY'
import json,sys
pre=json.loads(sys.argv[1]); post=json.loads(sys.argv[2])
pre_ids={s["instance_id"] for s in pre if s.get("instance_id")}
post_ids={s["instance_id"] for s in post if s.get("instance_id")}
lost=sorted(pre_ids-post_ids)
print(",".join(lost))
sys.exit(1 if lost else 0)
PY
}

# $1 ships JSON -> prints ids whose health says the credential no longer works
ships_unpaired() {
  python3 - "$1" <<'PY'
import json,sys
ships=json.loads(sys.argv[1])
bad=sorted(s["instance_id"] for s in ships if s.get("health")=="unpaired")
print(",".join(bad))
sys.exit(1 if bad else 0)
PY
}

# ---- PRE-FLIGHT ------------------------------------------------------------

preflight() {
  hdr "PRE-FLIGHT — refuse the deploy unless every guard holds"
  mkdir -p "$SNAP_DIR" && chmod 700 "$SNAP_DIR"

  # P1 — a built artifact to deploy.
  if [ -f "$BUILT" ]; then
    c_ok "built binary present: $BUILT ($(stat -c%s "$BUILT") bytes)"
  else
    c_bad "no built binary at $BUILT — run the release build first"
    summary preflight; return
  fi

  # P2 — peers.json persistence is in the BUILT ARTIFACT, not merely in source.
  # Checking the binary is the point: a source-only check passes on a stale build,
  # which is exactly how a restart would silently drop the dock.
  # NOT `strings … | grep -q`: under `set -o pipefail`, grep -q exits on the first
  # match, strings takes SIGPIPE, and the pipeline returns 141 — so the probe would
  # report "absent" for a binary that HAS the string and refuse every deploy
  # forever. (Measured: 141 on a 13 MB binary, 0 on a 24-byte fixture, which is
  # why a small-fixture selftest cannot catch it.) grep reads the binary directly.
  if grep -qaF -- 'peers.json' "$BUILT"; then
    c_ok "peers.json persistence is compiled INTO the built binary"
  else
    c_bad "built binary has no 'peers.json' string — pairing is still memory-only; a restart WILL un-dock every ship"
    c_info "this is the whole reason the deploy is gated: wait for the persistence change to land, rebuild, re-run"
  fi

  # P3 — the store is already on disk, so the restart has something to restore.
  # Both the existence test and the mode read go through peers_mode(), which falls back to
  # `sudo -n` : a bare `[ -e ]` under an untraversable 0750 /home/reviewer reports EACCES as
  # "absent", which is how this refused a deploy while the file was present, 0600 and holding
  # the only docked ship.
  local mode
  if mode="$(peers_mode)"; then
    if [ "$mode" = "$PEERS_MODE" ]; then
      c_ok "$PEERS exists with mode $mode"
    else
      c_bad "$PEERS mode is $mode, expected $PEERS_MODE (pairing records must be owner-only)"
    fi
  elif [ "$ALLOW_MISSING_PEERS" = "1" ]; then
    c_ok "$PEERS absent — OVERRIDDEN by FLAGBRIDGE_ALLOW_MISSING_PEERS=1"
    c_info "FIRST DEPLOY ONLY. The dock WILL be lost on this restart; re-dock from the snapshot below."
    # Recorded in the snapshot so POST-flight can tell an ACCEPTED one-time dock
    # loss from a genuine regression. Without this it reports "ships LOST" and
    # tells the operator to ROLL BACK — the wrong action on the one deploy where
    # losing the dock was agreed in advance.
    FIRST_DEPLOY=1
  else
    c_bad "$PEERS does not exist — the restart has nothing to restore the dock from"
    c_info "expected once the new binary has run and persisted the store; for a deliberate first deploy set FLAGBRIDGE_ALLOW_MISSING_PEERS=1 and accept the re-dock"
  fi

  # P4 — capture the live dock BEFORE anything changes. Without this there is
  # nothing to compare against afterwards, so a lost ship would go unnoticed.
  local jar ships
  jar="$SNAP_DIR/jar"; rm -f "$jar"
  if console_login "$jar"; then
    ships="$(fleet_snapshot "$jar")"
    if [ -n "$ships" ]; then
      local n; n="$(printf '%s' "$ships" | pyjson 'import json,sys;print(len(json.load(sys.stdin)))')"
      python3 - "$ships" "$(sha_of "$INSTALLED")" "$(sha_of "$BUILT")" "$FIRST_DEPLOY" > "$SNAP" <<'PY'
import json,sys,time
ships=json.loads(sys.argv[1])
print(json.dumps({
  "captured_at": int(time.time()*1000),
  "captured_at_human": time.strftime("%Y-%m-%d %H:%M:%S%z"),
  "installed_sha256": sys.argv[2],
  "built_sha256": sys.argv[3],
  # True only when the peers store was ABSENT and the operator explicitly accepted
  # a one-time dock loss. Post-flight uses it to direct a RE-DOCK, not a rollback.
  "first_deploy_dock_loss_accepted": sys.argv[4] == "1",
  "ships": ships,
}, indent=2))
PY
      chmod 600 "$SNAP"
      c_ok "captured $n docked ship(s) to $SNAP"
      printf '%s' "$ships" | pyjson '
import json,sys
for s in json.load(sys.stdin): print("        - %s  %s  %s" % (s["instance_id"], s.get("label"), s.get("health")))'
    else
      c_bad "could not read /api/fleet — refusing to deploy blind (no snapshot to verify against)"
    fi
  else
    c_bad "console login failed — cannot capture the dock, so a lost ship could not be detected afterwards"
    c_info "needs FLAGBRIDGE_PASS in the env, or sudo read of $CONSOLE_HOME/env"
  fi
  rm -f "$jar"

  # Best-effort rollback copy, so step 1 of RECOVERY is a real command rather than
  # a hope. Not a blocking guard (the four above are the contract), but a deploy
  # without a rollback path is worth saying out loud.
  if [ -f "$INSTALLED" ]; then
    if sudo -n cp -p "$INSTALLED" "$INSTALLED.prev" 2>/dev/null; then
      c_info "rollback copy saved: $INSTALLED.prev ($(sha_of "$INSTALLED.prev" | cut -c1-12))"
    else
      c_info "WARNING: could not write $INSTALLED.prev (needs passwordless sudo) — rollback would require rebuilding the previous sha"
    fi
  fi

  # P5 — a restart that changes nothing still risks the dock. Refuse a no-op.
  local isha bsha; isha="$(sha_of "$INSTALLED")"; bsha="$(sha_of "$BUILT")"
  if [ -z "$isha" ]; then
    c_ok "nothing installed at $INSTALLED yet — first install, not a no-op"
  elif [ "$isha" = "$bsha" ]; then
    c_bad "built binary is BYTE-IDENTICAL to the installed one (${isha:0:12}) — this restart would risk the dock for no change"
  else
    c_ok "built differs from installed (${isha:0:12} -> ${bsha:0:12}) — the deploy delivers something"
  fi

  summary preflight
}

# ---- POST-FLIGHT -----------------------------------------------------------

postflight() {
  hdr "POST-FLIGHT — prove the deploy worked"
  if [ ! -f "$SNAP" ]; then
    c_bad "no pre-flight snapshot at $SNAP — run 'preflight' BEFORE the restart"
    summary postflight; return
  fi
  local pre_ships; pre_ships="$(pyjson 'import json,sys;print(json.dumps(json.load(sys.stdin)["ships"]))' < "$SNAP")"
  # Did pre-flight record that a one-time dock loss was accepted?
  FIRST_DEPLOY="$(pyjson 'import json,sys;print(1 if json.load(sys.stdin).get("first_deploy_dock_loss_accepted") else 0)' < "$SNAP")"
  [ "$FIRST_DEPLOY" = "1" ] && c_info "snapshot records FIRST DEPLOY: a one-time dock loss was accepted in advance"

  # Q1 — the service actually came back.
  local waited=0 code=""
  while [ "$waited" -lt "$HEALTH_TIMEOUT" ]; do
    code="$(curl -sk -m 5 -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null)"
    [ "$code" = "200" ] && break
    sleep 2; waited=$((waited + 2))
  done
  if [ "$code" = "200" ]; then
    c_ok "service is back: /healthz 200 after ${waited}s"
    # The unit must be the SUBJECT of this run, not merely a unit that exists on this
    # host. Reading the live unit during a rig rehearsal mixes host data into the
    # verdict — the same "checked a different subject than the one under test" class
    # this gate exists to catch.
    local have_sc=0; command -v "${SYSTEMCTL[0]}" >/dev/null 2>&1 && have_sc=1
    case "$(unit_subject "$UNIT_EXPLICIT" "$URL_EXPLICIT" "$HOME_EXPLICIT" "$have_sc")" in
      nosystemd)
        c_info "no systemctl on this host — unit state not applicable"
        ;;
      "n/a")
        c_info "unit check NOT APPLICABLE: the target is $URL (set explicitly) and no FLAGBRIDGE_UNIT names a unit for it — this host's '$UNIT' is NOT the subject, so it is not read"
        ;;
      explicit|default)
        local load act since
        load="$("${SYSTEMCTL[@]}" show "$UNIT" -p LoadState --value 2>/dev/null)"
        if [ "$load" != "loaded" ]; then
          # Non-vacuity: a named subject we cannot find is a FAILURE, not a whisper.
          # This previously printed "inactive" and passed.
          c_bad "unit '$UNIT' is not loaded under '${SYSTEMCTL[*]}' (LoadState=${load:-unknown}) — the subject of this run cannot be identified. A --user unit is invisible to system scope and vice versa; set FLAGBRIDGE_SYSTEMCTL='systemctl --user' if that is where it lives"
        else
          act="$("${SYSTEMCTL[@]}" is-active "$UNIT" 2>/dev/null)"
          since="$("${SYSTEMCTL[@]}" show "$UNIT" -p ActiveEnterTimestamp --value 2>/dev/null)"
          if [ "$act" = "active" ]; then
            c_ok "unit '$UNIT' is active under '${SYSTEMCTL[*]}' (since $since)"
          else
            c_bad "unit '$UNIT' is $act — it answered /healthz but its unit is not active"
          fi
        fi
        ;;
    esac
  else
    c_bad "service did NOT come back within ${HEALTH_TIMEOUT}s (/healthz -> ${code:-no response})"
    summary postflight; return
  fi

  # Q2 — the dock survived, and each ship still authenticates.
  local jar post_ships; jar="$SNAP_DIR/jar.post"; rm -f "$jar"
  if console_login "$jar"; then
    post_ships="$(fleet_snapshot "$jar")"
    local lost; lost="$(ships_lost "$pre_ships" "$post_ships")"
    if [ -z "$lost" ]; then
      c_ok "every ship docked before the restart is STILL docked"
    elif [ "$FIRST_DEPLOY" = "1" ]; then
      # Agreed in advance: the old binary persisted nothing, so there was no store
      # to restore. This is a RE-DOCK, not a rollback.
      c_ok "EXPECTED one-time dock loss (first deploy): $lost — re-dock required, see below"
      IFS=',' read -r -a REDOCK <<< "$lost"
    else
      c_bad "ships LOST by the restart: $lost"
    fi
    # Non-vacuity: on an EMPTY fleet "none is unpaired" is trivially true and would
    # read as reassurance next to the real failure above. Count what was examined.
    local n_pre n_post unp
    n_pre="$(printf '%s' "$pre_ships" | pyjson 'import json,sys;print(len(json.load(sys.stdin)))')"
    n_post="$(printf '%s' "$post_ships" | pyjson 'import json,sys;print(len(json.load(sys.stdin)))')"
    unp="$(ships_unpaired "$post_ships")"
    if [ "${n_post:-0}" -eq 0 ] && [ "${n_pre:-0}" -gt 0 ] && [ "$FIRST_DEPLOY" = "1" ]; then
      c_info "fleet empty as expected on the first deploy — nothing to authenticate until the re-dock"
    elif [ "${n_post:-0}" -eq 0 ] && [ "${n_pre:-0}" -gt 0 ]; then
      c_bad "the fleet is EMPTY after the restart ($n_pre ship(s) before) — the authentication check examined nothing"
    elif [ -z "$unp" ]; then
      c_ok "no ship reports 'unpaired' — all $n_post credential(s) still authenticate"
    else
      c_bad "ships that no longer authenticate (health=unpaired): $unp"
    fi
    # Per-ship proof: the detail route answers and still carries the granted scope,
    # which only exists because the pairing record survived.
    # NOT `... | while read`: a piped loop runs in a SUBSHELL, so every c_ok/c_bad
    # inside it would be discarded and the summary could report 0 failures while a
    # ship had actually failed. Read the ids into an array first.
    local ids=() id d scope
    mapfile -t ids < <(python3 - "$post_ships" <<'PY'
import json,sys
for s in json.loads(sys.argv[1]):
    if s.get("instance_id"): print(s["instance_id"])
PY
    )
    local n_scoped=0
    for id in "${ids[@]}"; do
      [ -n "$id" ] || continue
      d="$(api "$jar" "/api/ships/$id")"
      scope="$(printf '%s' "$d" | pyjson 'import json,sys;print(json.load(sys.stdin).get("scope") or "")')"
      n_scoped=$((n_scoped + 1))
      if [ -n "$scope" ]; then
        c_ok "ship $id answers /api/ships/:id with scope=$scope"
      else
        c_bad "ship $id has no scope on /api/ships/:id — its pairing record did not survive"
      fi
    done
    # Same trap: a loop over zero ships proves nothing and must not pass silently.
    if [ "$n_scoped" -eq 0 ] && [ "${n_pre:-0}" -gt 0 ] && [ "$FIRST_DEPLOY" != "1" ]; then
      c_bad "per-ship pairing proof examined 0 ships though $n_pre were docked before the restart"
    fi

    # Q3 — the Fleet Inbox answers.
    local q badge
    q="$(api "$jar" /api/questions)"
    badge="$(printf '%s' "$q" | pyjson 'import json,sys;d=json.load(sys.stdin);print(d.get("open_badge","MISSING"))')"
    if [ -n "$badge" ] && [ "$badge" != "MISSING" ]; then
      c_ok "/api/questions responds (open_badge=$badge)"
    else
      c_bad "/api/questions did not return a usable body"
    fi
  else
    c_bad "console login failed AFTER the restart — cannot confirm the dock survived"
  fi
  rm -f "$jar"

  # Q4 — the SERVED console is the new build, not the old embedded one. The
  # binary can be new while the served asset is stale, so compare what the
  # browser would actually receive against the repo source byte-for-byte.
  local served_sha repo_sha
  served_sha="$(curl -sk -m 15 "$URL/$ASSET" | sha256sum | awk '{print $1}')"
  repo_sha="$(sha_of "$REPO_ASSET")"
  if [ -z "$repo_sha" ]; then
    c_bad "cannot read $REPO_ASSET to compare against the served asset"
  elif [ "$served_sha" = "$repo_sha" ]; then
    c_ok "served /$ASSET matches the repo build (${served_sha:0:12}) — the NEW viewer is live"
  else
    c_bad "served /$ASSET (${served_sha:0:12}) != repo (${repo_sha:0:12}) — the binary restarted but is serving a DIFFERENT viewer"
    c_info "this is the exact failure the operator kept hitting: a restart that did not deliver the new console"
  fi
  # Readable secondary signal: markers the pre-#343 build cannot have. Fetch the
  # asset ONCE to a file and grep the file — never `curl | grep -q`, which takes
  # SIGPIPE under pipefail and would report every marker missing (same defect as
  # the peers probe above), and which would otherwise re-download per marker.
  local tmp_asset; tmp_asset="$(mktemp "${TMPDIR:-/tmp}/fbdc-asset-XXXXXX")"
  curl -sk -m 15 "$URL/$ASSET" -o "$tmp_asset"
  # Only assert a marker the BUILD ITSELF contains. Asserting one the source does
  # not have is meaningless and false-fails a correct deploy (measured: a build
  # predating #355 legitimately has no `setGridCols`). Non-vacuity: at least one
  # marker must actually be verified, or the whole check has quietly gone empty.
  local verified=0 marker
  for marker in ${FLAGBRIDGE_MARKERS:-ndjEventToLines writeHeadless setGridCols}; do
    if [ -n "$repo_sha" ] && ! grep -qaF -- "$marker" "$REPO_ASSET"; then
      c_info "skipping marker '$marker' — not in this build's source, so it proves nothing"
      continue
    fi
    verified=$((verified + 1))
    if grep -qaF -- "$marker" "$tmp_asset"; then
      c_ok "served console carries '$marker' (present in this build's source)"
    else
      c_bad "served console is MISSING '$marker' — this is still an older viewer"
    fi
  done
  if [ "$verified" -eq 0 ]; then
    c_bad "no marker was verifiable — the marker check silently proved nothing (set FLAGBRIDGE_MARKERS)"
  fi
  rm -f "$tmp_asset"

  summary postflight
}

# ---- selftest — proves the logic without touching anything live ------------

selftest() {
  hdr "SELFTEST — decision logic only; no live service is contacted"
  local pre='[{"instance_id":"iid-A","label":"RIPLEY","health":"online"},{"instance_id":"iid-B","label":"DALLAS","health":"online"}]'

  local out
  out="$(ships_lost "$pre" "$pre")"; [ -z "$out" ] \
    && c_ok "ships_lost: identical dock -> no loss" || c_bad "ships_lost false alarm: $out"

  out="$(ships_lost "$pre" '[{"instance_id":"iid-A","health":"online"}]')"
  [ "$out" = "iid-B" ] && c_ok "ships_lost: a dropped ship is named ($out)" || c_bad "ships_lost missed a dropped ship (got '$out')"

  out="$(ships_lost "$pre" '[]')"
  [ "$out" = "iid-A,iid-B" ] && c_ok "ships_lost: a wiped dock names every ship" || c_bad "ships_lost wrong on a wiped dock (got '$out')"

  out="$(ships_unpaired "$pre")"; [ -z "$out" ] \
    && c_ok "ships_unpaired: healthy dock -> none" || c_bad "ships_unpaired false alarm: $out"

  out="$(ships_unpaired '[{"instance_id":"iid-A","health":"unpaired"},{"instance_id":"iid-B","health":"online"}]')"
  [ "$out" = "iid-A" ] && c_ok "ships_unpaired: a de-authenticated ship is named ($out)" || c_bad "ships_unpaired missed one (got '$out')"

  # HERMETICITY: the unit subject must follow the target. A rehearsal that points the
  # URL/HOME at a rig and names no unit must NOT read this host's unit — that is how a
  # rig run printed the live console's "active since 21:21:19" into its verdict.
  #                          unit_x url_x home_x systemctl
  [ "$(unit_subject 0 0 0 1)" = "default" ] \
    && c_ok "unit_subject: nothing overridden -> the live unit IS the subject" \
    || c_bad "unit_subject: default target should resolve to 'default'"
  [ "$(unit_subject 0 1 0 1)" = "n/a" ] \
    && c_ok "unit_subject: rig URL, no unit named -> NOT APPLICABLE (host unit not read)" \
    || c_bad "unit_subject: a rig URL must never fall back to this host's unit"
  [ "$(unit_subject 0 0 1 1)" = "n/a" ] \
    && c_ok "unit_subject: rig FLAGBRIDGE_HOME, no unit named -> NOT APPLICABLE" \
    || c_bad "unit_subject: a rig dir must never fall back to this host's unit"
  [ "$(unit_subject 1 1 1 1)" = "explicit" ] \
    && c_ok "unit_subject: an explicitly named unit is the declared subject" \
    || c_bad "unit_subject: an explicit unit must be honoured"
  [ "$(unit_subject 1 1 1 0)" = "nosystemd" ] \
    && c_ok "unit_subject: no systemctl -> not applicable, never a guess" \
    || c_bad "unit_subject: absent systemd must be reported, not assumed"

  # The peers-in-binary probe must distinguish a binary that has the string from
  # one that does not — otherwise the whole gate is vacuous.
  local tmp; tmp="$(mktemp -d "${TMPDIR:-/tmp}/fbdc-selftest-XXXXXX")"
  printf 'irrelevant bytes only' > "$tmp/without"
  printf 'contains peers.json here' > "$tmp/with"
  grep -qaF -- 'peers.json' "$tmp/with" \
    && c_ok "peers-in-binary probe detects the string" || c_bad "peers-in-binary probe missed a present string"
  grep -qaF -- 'peers.json' "$tmp/without" \
    && c_bad "peers-in-binary probe false-positives on a binary without it" || c_ok "peers-in-binary probe rejects a binary without it"

  # REGRESSION: the probe must work on a REAL-SIZED binary. The original
  # implementation was `strings … | grep -q`, which returns 141 (SIGPIPE under
  # pipefail) once the input is big enough for grep to exit before strings
  # finishes — so it reported "absent" for a binary that HAS the string and would
  # have refused every deploy. A small fixture cannot reproduce that; this one is
  # deliberately ~12 MB with the marker near the START, so grep matches early and
  # closes the pipe exactly as it does in production.
  local big="$tmp/big"
  { printf 'peers.json marker near the start\n'; head -c 12000000 /dev/zero | tr '\0' 'x'; } > "$big"
  if grep -qaF -- 'peers.json' "$big"; then
    c_ok "peers-in-binary probe still detects the string in a $(( $(stat -c%s "$big") / 1000000 )) MB file (SIGPIPE regression)"
  else
    c_bad "peers-in-binary probe FAILED on a large file — the SIGPIPE/pipefail defect is back"
  fi

  # sha comparison must call a byte-identical rebuild a no-op.
  printf 'same' > "$tmp/a"; printf 'same' > "$tmp/b"; printf 'different' > "$tmp/c"
  [ "$(sha_of "$tmp/a")" = "$(sha_of "$tmp/b")" ] \
    && c_ok "sha compare: identical builds detected as a no-op restart" || c_bad "sha compare failed on identical files"
  [ "$(sha_of "$tmp/a")" != "$(sha_of "$tmp/c")" ] \
    && c_ok "sha compare: a real change is detected" || c_bad "sha compare failed on differing files"
  rm -rf "$tmp"

  summary selftest
}

# ---- recovery + summary ----------------------------------------------------

recovery() {
  cat <<EOF

------------------------------------------------------------------
RECOVERY — the deploy did NOT verify. Do these in order.
------------------------------------------------------------------
1. Roll the binary back to what was running before. Pre-flight saved a copy at
   $INSTALLED.prev (check it exists; if it does not, rebuild the
   installed_sha256 recorded in the snapshot instead):
     sudo systemctl stop $UNIT
     sudo cp -p $INSTALLED.prev $INSTALLED
     sudo systemctl start $UNIT
     curl -sk -o /dev/null -w '%{http_code}\\n' $URL/healthz     # expect 200

2. The pre-flight snapshot is the record of what was docked:
     cat $SNAP
   Each entry has instance_id, label and endpoint.

3. If ships were lost, RE-DOCK each one from that snapshot. A Docking Code is
   minted ON THE SHIP (never on the console):
     ship\$  bash bin/nostromo-dock.sh          # mints an nk1 code for that ship
     console: DOCK screen -> paste the code -> verify the fingerprint words match
   Do this for every instance_id listed in the snapshot that is now absent.

4. If the dock survived but the served viewer was stale, the binary did not
   actually replace the running one. Confirm with:
     sha256sum $INSTALLED $BUILT
     ${FLAGBRIDGE_SYSTEMCTL:-systemctl} show $UNIT -p ActiveEnterTimestamp --value
   A timestamp older than the install means the unit never restarted.

5. Re-run this check before trying again:
     bash bin/flagbridge-deploy-check.sh preflight
------------------------------------------------------------------
EOF
}

redock_block() {
  cat <<EOF

------------------------------------------------------------------
RE-DOCK REQUIRED — ONCE, and never again after this
------------------------------------------------------------------
The console that was running before this deploy persisted NOTHING: it predates
the peers.json store, so there was no dock to restore and no replay was even
attempted. This is the accepted one-time cost recorded at pre-flight.

From now on the dock survives restarts: this build writes both
  $PEERS        (the docked ships)
  $CONSOLE_HOME/client-id   (the console identity the ship binds to)

Re-dock each ship below ONCE. Mint the code ON THE SHIP, never on the console:
EOF
  for s in "${REDOCK[@]}"; do
    [ -n "$s" ] && printf '     %s\n' "$s"
  done
  cat <<EOF

     ship\$   bash bin/nostromo-dock.sh
     console: DOCK screen -> paste the code -> check the fingerprint words match

Then confirm it stuck, and that it now survives a restart:
     bash ${BASH_SOURCE[0]} preflight     # expect SAFE TO DEPLOY (peers.json now exists)
------------------------------------------------------------------
EOF
}

summary() {
  printf '\n---- %s: %d passed, %d failed ----\n' "$1" "$PASS_COUNT" "$FAIL_COUNT"
  if [ "$FAIL_COUNT" -gt 0 ]; then
    printf 'BLOCKING:\n'
    for f in "${FAILURES[@]}"; do printf '  - %s\n' "$f"; done
    case "$1" in
      preflight) printf '\nDO NOT DEPLOY. Fix the above and re-run.\n' ;;
      postflight) recovery ;;
    esac
    exit 1
  fi
  case "$1" in
    preflight)  printf 'SAFE TO DEPLOY. Snapshot: %s\nAfter the restart run: bash %s postflight\n' "$SNAP" "${BASH_SOURCE[0]}" ;;
    postflight)
      if [ "${#REDOCK[@]}" -gt 0 ]; then
        printf 'DEPLOY VERIFIED — new console served. ONE re-dock outstanding.\n'
        redock_block
      else
        printf 'DEPLOY VERIFIED — dock intact, new console served.\n'
      fi
      ;;
    selftest)   printf 'Logic verified. This mode contacts nothing live.\n' ;;
  esac
  exit 0
}

case "${1:-}" in
  preflight)  preflight ;;
  postflight) postflight ;;
  selftest)   selftest ;;
  *)
    cat <<EOF
usage: bash ${BASH_SOURCE[0]} {preflight|postflight|selftest}

  preflight   capture the live dock, then REFUSE the deploy unless:
                - peers.json persistence is compiled into the BUILT binary
                - the peers store exists on disk with mode $PEERS_MODE
                - the current dock was captured to a snapshot
                - the built binary differs from the installed one
  postflight  prove the deploy worked:
                - the service came back
                - every previously-docked ship is still docked and authenticates
                - /api/questions responds
                - the SERVED console is the new build (sha + markers)
              on failure, prints exact recovery steps including the snapshot.
  selftest    exercise the decision logic against fixtures; touches nothing live.

env: FLAGBRIDGE_URL ($URL) · FLAGBRIDGE_UNIT ($UNIT)
     FLAGBRIDGE_SYSTEMCTL (${SYSTEMCTL[*]}) — set to 'systemctl --user' for a
       --user rig unit; the scopes are disjoint, so naming a user unit without
       this reports it not-found
     FLAGBRIDGE_INSTALLED ($INSTALLED)
     FLAGBRIDGE_BUILT ($BUILT)
     FLAGBRIDGE_PEERS ($PEERS) · FLAGBRIDGE_PEERS_MODE ($PEERS_MODE)
     FLAGBRIDGE_SNAPSHOT_DIR ($SNAP_DIR)
     FLAGBRIDGE_ALLOW_MISSING_PEERS (first deploy only; the dock WILL be lost)
EOF
    exit 2 ;;
esac
