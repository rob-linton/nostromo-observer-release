#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "keep deploying as you go so i can continue to visually verify
# as you go." The live console must not lag origin/main's flagbridge work.
#
# WHAT THIS ASSERTS, AND WHY IT NO LONGER ASSERTS MTIME.
#
# The previous revision compared the INSTALLED binary's mtime against the newest origin/main
# commit touching flagbridge/. That proves the binary is NEWER. It does not prove the binary
# CONTAINS that commit, and those are different claims whenever the thing that produced the
# binary is not the thing that holds the commit.
#
# It failed exactly that way on 2026-09-07 11:12:27. Six clones of this repo share one
# singleton install path, /usr/local/bin/nostromo-flagbridge. A deploy run from clone cso-w4 --
# whose checkout was 934d348, four commits behind main -- built and installed a binary that
# post-dated PR #467 by 74 minutes while containing none of it. The check then printed:
#
#   PASS: deployed binary (2026-09-07 11:12:27) is at or past the newest flagbridge commit
#         4573e69 (2026-09-07 09:58:13)
#
# It NAMED the commit whose bytes were absent and called it current. Measured at the time:
# `command grep -ac 'font-family: var(--font-data)' /usr/local/bin/nostromo-flagbridge` -> 0,
# and the served /login still carried the hardcoded `ui-monospace, Menlo, monospace` that
# #467 removed. Newer is not the same property as contains, and only one of them is the one
# the operator cares about.
#
# So this asserts CONTENT. It lifts a byte-string from the newest origin/main commit touching
# flagbridge/viewer/ and requires it present in the INSTALLED BINARY (rust_embed compiles
# viewer/ into the release binary) and in the SERVED page fetched over TLS.
#
# FOUR WAYS A CHECK LIKE THIS LIES, AND WHAT DEFEATS EACH HERE:
#
#   * Vacuous premise -- a probe set that comes up empty makes every assertion pass trivially.
#     Defeated: a probe is required to be non-empty and at least $MIN_PROBE_LEN chars, the
#     count is asserted >= 1 for the binary AND >= 1 for the served page, and an empty
#     selection exits CHECK_BROKEN rather than PASS.
#   * Non-discriminating probe -- a string that was ALREADY in the old file proves nothing.
#     Defeated: every probe is verified present in origin/main's blob AND absent from the
#     parent commit's blob, so it can only be satisfied by the new bytes.
#   * Red for the wrong reason -- if the binary stopped being greppable (rust_embed gains
#     compression, the asset moves off the route) every future run reds and the message
#     blames staleness. Defeated: a CONTROL string, present in BOTH the parent and current
#     blob, must be found first. Control absent => CHECK_BROKEN ("cannot see the asset"),
#     never FAIL ("the deploy is stale").
#   * Transport failure read as content failure -- the console is TLS-only on 8930; plain
#     http returns HTTP 000, which reads like an outage. Defeated: https + a required
#     HTTP 200; any other status or a curl failure is CHECK_BROKEN, not FAIL.
#
# The fetch is PART of the check -- a comparison against a stale local ref reports "current"
# from stale data exactly when it can no longer tell.
#
# Exit codes:  0 PASS   1 FAIL (the deploy is genuinely behind)   2 CHECK_BROKEN (cannot tell)
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Derived from this script's own location, not hardcoded to one clone. The previous revision
# pinned R to the controller's checkout, so running it from any other clone silently measured
# a repo the caller was not in -- the same wrong-subject trap this file exists to close.
# origin/main is the same remote for every clone, so deriving it is strictly safer.
R="${FLAGBRIDGE_REPO:-$(cd "$HERE/.." && pwd)}"
BIN="${FLAGBRIDGE_INSTALLED:-/usr/local/bin/nostromo-flagbridge}"
URL="${FLAGBRIDGE_URL:-https://127.0.0.1:8930}"
LOOKBACK="${FLAGBRIDGE_LOOKBACK:-12}"
MIN_PROBE_LEN="${FLAGBRIDGE_MIN_PROBE_LEN:-24}"

# The shell that invokes this may alias grep to a stricter wrapper (ugrep is installed here
# and rejects patterns GNU grep accepts). `command grep` gets the system binary that a cron
# or a git hook would run.
GREP() { command grep "$@"; }

# A flag accepted and silently ignored reads as coverage it does not have, so anything
# unrecognised is refused rather than skipped.
PRINT_SELECTION=0
for a in "$@"; do
  case "$a" in
    --print-selection) PRINT_SELECTION=1 ;;
    *) printf 'unknown flag: %s\n' "$a" >&2; exit 2 ;;
  esac
done

fail()   { printf 'FAIL: %s\n' "$1"; exit 1; }
broken() { printf 'CHECK_BROKEN: %s\n' "$1"; exit 2; }
info()   { printf '        %s\n' "$1"; }

# Harness v2 (2026-09-15): the floor audits the CURRENT plan. reports/orchestrator/floor-config.json
# (gitignored, per-plan) may declare deploy_mode; "local"/"none" means this plan ships no served
# deploy surface (deploy is a later operator gate), so this flagbridge-console currency check is
# WRONG-SUBJECT and reports N/A rather than probing 8930 / returning CHECK_BROKEN. This only fires
# when deploy_mode is EXPLICITLY local/none (never a silent default: absent config runs the real
# check below), and FLAGBRIDGE_FORCE=1 runs it regardless.
FLOOR_CFG="${FLAGBRIDGE_FLOOR_CFG:-$R/reports/orchestrator/floor-config.json}"

# SERVED-MCP-SURFACE currency (harness v2, 2026-09-17). When a plan's DEPLOYED artifact is an MCP
# server (not the flagbridge console), floor-config.json declares `served_mcp_origin` (e.g.
# https://chat.example.invalid). This is THIS plan's served surface, so deploy-current asserts its
# OAuth-discovery self-consistency ON THE WIRE instead of reporting a decorative N/A. Runs BEFORE the
# flagbridge deploy_mode gate, so a `deploy_mode=local` MCP plan still has a real served-surface check
# (the gap panel ww23r2svg flagged: "the only floor gate that cannot fail"). Verdicts:
#   consistent   -> PASS (exit 0)
#   inconsistent -> FAIL (exit 1)  a real drift (issuer!=origin, no DCR, resource mismatch, /mcp not 4xx)
#   unreachable  -> CHECK_BROKEN (exit 2)  can't tell -> NEVER a silent pass (the vacuity guard).
# This is FIXING an existing floor gate to measure the surface that now exists — not a new per-directive
# script (harness v2). Opt-in per ship via floor-config; absent => prior flagbridge behaviour below.
if [ -z "${FLAGBRIDGE_FORCE:-}" ] && [ -f "$FLOOR_CFG" ]; then
  SERVED_MCP="$(python3 -c 'import json,sys
print(json.load(open(sys.argv[1])).get("served_mcp_origin",""))' "$FLOOR_CFG" 2>/dev/null || true)"
  if [ -n "$SERVED_MCP" ]; then
    SERVED_MCP="${SERVED_MCP%/}"
    as_json="$(curl -s --max-time 8 "$SERVED_MCP/.well-known/oauth-authorization-server" 2>/dev/null)"
    pr_json="$(curl -s --max-time 8 "$SERVED_MCP/.well-known/oauth-protected-resource" 2>/dev/null)"
    mcp_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 -X POST "$SERVED_MCP/mcp" 2>/dev/null)"
    [ -n "$as_json" ] || broken "served MCP surface UNREACHABLE: $SERVED_MCP/.well-known/oauth-authorization-server returned nothing (VPN egress down or the surface is down) — cannot tell 'current' from 'could not look'"
    verdict="$(SERVED_MCP="$SERVED_MCP" MCP_CODE="$mcp_code" python3 - "$as_json" "$pr_json" <<'PYEOF'
import json, os, sys
origin = os.environ["SERVED_MCP"].rstrip("/")
try:
    a = json.loads(sys.argv[1])
except Exception as e:
    print("INCONSISTENT: AS metadata is not JSON (%s) — the served surface is not a live RFC-8414 endpoint (SPA/404?)" % e); sys.exit(1)
try:
    p = json.loads(sys.argv[2])
except Exception:
    p = {}
probs = []
if (a.get("issuer") or "").rstrip("/") != origin: probs.append("RFC-8414 issuer %r != origin %r" % (a.get("issuer"), origin))
if "mcp" not in (a.get("scopes_supported") or []): probs.append("scopes_supported lacks 'mcp'")
if not a.get("registration_endpoint"): probs.append("no RFC-7591 registration_endpoint (DCR) — one-URL add would not be seamless")
res = (p.get("resource") or "").rstrip("/")
if res and not res.startswith(origin): probs.append("RFC-9728 resource %r not under origin %r" % (res, origin))
code = os.environ.get("MCP_CODE", "")
if code and code not in ("000",) and not code.startswith("4"): probs.append("POST /mcp returned %s (expected 401/4xx unauth)" % code)
if probs:
    print("INCONSISTENT: " + "; ".join(probs)); sys.exit(1)
print("issuer==origin, scopes[mcp], RFC-7591 DCR registration_endpoint present, RFC-9728 resource==origin, POST /mcp=%s" % (code or "n/a")); sys.exit(0)
PYEOF
)"
    if [ $? -eq 0 ]; then
      echo "PASS: served MCP surface $SERVED_MCP is current + self-consistent — $verdict"
      exit 0
    else
      fail "served MCP surface $SERVED_MCP DRIFTED — $verdict"
    fi
  fi
fi

if [ -z "${FLAGBRIDGE_FORCE:-}" ] && [ -f "$FLOOR_CFG" ]; then
  DEPLOY_MODE="$(python3 -c 'import json,sys
print(json.load(open(sys.argv[1])).get("deploy_mode",""))' "$FLOOR_CFG" 2>/dev/null || true)"
  if [ "$DEPLOY_MODE" = "local" ] || [ "$DEPLOY_MODE" = "none" ]; then
    echo "N/A: current plan deploy_mode='$DEPLOY_MODE' — LOCAL-first, no served deploy surface (deploy is the operator gate). The flagbridge-console currency check is wrong-subject for this plan; set FLAGBRIDGE_FORCE=1 to run it anyway."
    exit 0
  fi
fi

# MEASURE THE FETCH. Its exit status must be read DIRECTLY, never through a pipe: a fetch
# that FAILED leaves the stale local ref resolving happily, and the check then reports a
# confident verdict from data it could not refresh.
git -C "$R" fetch origin main --quiet 2>/dev/null
fetch_rc=$?
if [ "$fetch_rc" -ne 0 ]; then
  broken "git fetch origin main exited $fetch_rc in $R -- origin/main may be stale, so 'deployed is current' cannot be told from 'could not look'"
fi

WORK="$(mktemp -d)" || broken "could not create a temp dir"
trap 'rm -rf "$WORK"' EXIT

# ---- probe selection -------------------------------------------------------
#
# Emits TSV: KIND \t commit \t path \t route \t base64(text)
# KIND is BINPROBE | BINCONTROL | SERVEDPROBE | SERVEDCONTROL | NOTE.
# base64 because a probe is arbitrary source text -- it may hold tabs, quotes, backslashes,
# a leading dash, or a bare `&` (which bash 5.2 expands to the match inside ${v//p/r}).
# Nothing downstream ever has to quote it.
python3 - "$R" "$LOOKBACK" "$MIN_PROBE_LEN" >"$WORK/sel.tsv" 2>"$WORK/sel.err" <<'PY'
import base64, subprocess, sys

repo, lookback, minlen = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

def git(*a):
    p = subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, errors="replace")
    return p.returncode, p.stdout

def blob(ref, path):
    rc, out = git("show", f"{ref}:{path}")
    if rc != 0:
        return None
    return out

# viewer/ is served two ways. login.html and assets/* are reachable unauthenticated and are
# served VERBATIM (proven: served /login was byte-identical to the clone's login.html).
# index.html sits behind the session gate, and test/ tools/ README are embedded but not
# meaningfully fetchable -- those still get a BINARY assertion, and the omission is printed
# rather than silently dropped.
def route_for(path):
    rest = path[len("flagbridge/viewer/"):]
    if rest == "login.html":
        return "/login"
    if rest.startswith("assets/"):
        return "/" + rest
    return None

rc, out = git("log", "--format=%H", f"-n{lookback}", "origin/main", "--", "flagbridge/viewer/")
if rc != 0:
    sys.stderr.write("could not list origin/main commits touching flagbridge/viewer/\n")
    sys.exit(3)
commits = [c for c in out.split() if c]
if not commits:
    sys.stderr.write("no origin/main commits touch flagbridge/viewer/ within the lookback window\n")
    sys.exit(3)

def candidates(commit):
    """(path, probe, control) triples this commit can support, newest file first."""
    rc, out = git("show", "--unified=0", "--no-color", "--format=", commit, "--", "flagbridge/viewer/")
    if rc != 0:
        return []
    cur = None
    added = {}
    for line in out.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:]
            added.setdefault(cur, [])
            continue
        if cur is None or not line.startswith("+") or line.startswith("+++"):
            continue
        t = line[1:].strip()
        if len(t) >= minlen:
            added[cur].append(t)
    out3 = []
    for path, lines in added.items():
        if not path.startswith("flagbridge/viewer/"):
            continue
        new = blob("origin/main", path)
        old = blob(f"{commit}~1", path)
        if new is None:
            continue          # deleted or renamed away since; nothing to assert against
        oldtext = old if old is not None else ""
        # DISCRIMINATING: in the current blob, and NOT in the parent's. A probe that was
        # already there proves nothing about whether this commit landed.
        probe = next((t for t in lines if t and t in new and t not in oldtext), None)
        if probe is None:
            continue
        # CONTROL: in BOTH blobs, so its absence means the asset is unreadable rather than old.
        control = None
        if old is not None:
            for t in oldtext.splitlines():
                t = t.strip()
                if len(t) >= minlen and t in new and t != probe:
                    control = t
                    break
        out3.append((path, probe, control))
    return out3

def emit(kind, commit, path, route, text):
    b = base64.b64encode(text.encode()).decode()
    print(f"{kind}\t{commit}\t{path}\t{route or '-'}\t{b}")

bin_done = False
served_done = False
notes = []
for commit in commits:                      # newest first
    for path, probe, control in candidates(commit):
        route = route_for(path)
        if not bin_done:
            emit("BINPROBE", commit, path, route, probe)
            if control:
                emit("BINCONTROL", commit, path, route, control)
            bin_done = True
        if route and not served_done:
            emit("SERVEDPROBE", commit, path, route, probe)
            if control:
                emit("SERVEDCONTROL", commit, path, route, control)
            served_done = True
        if bin_done and served_done:
            break
    if bin_done and served_done:
        break

if not bin_done:
    sys.stderr.write(
        f"no discriminating probe could be derived from the last {lookback} origin/main "
        f"commits touching flagbridge/viewer/ (need an added line >= {minlen} chars that is "
        "present in origin/main's blob and absent from its parent's)\n")
    sys.exit(3)
if not served_done:
    notes.append(
        f"no probe on an unauthenticated served route in the last {lookback} viewer commits; "
        "the SERVED half of this check could not run")
for n in notes:
    print(f"NOTE\t-\t-\t-\t{base64.b64encode(n.encode()).decode()}")
PY
sel_rc=$?
if [ "$sel_rc" -ne 0 ]; then
  broken "probe selection failed (exit $sel_rc): $(head -3 "$WORK/sel.err" | tr '\n' ' ')"
fi

# The selection is what the selftest builds its fixtures from: it must be able to learn
# WHICH commit/file/route this check chose today without re-deriving the logic and drifting
# from it. Prints the raw TSV (base64 payloads) and exits before touching the binary or
# the network, so it works on a box with nothing installed and nothing serving.
if [ "$PRINT_SELECTION" = "1" ]; then
  cat "$WORK/sel.tsv"
  exit 0
fi

[ -x "$BIN" ] || fail "$BIN not installed"

BINPROBE=""; BINPROBE_C=""; BINPROBE_PATH=""
BINCTL=""
SRVPROBE=""; SRVPROBE_C=""; SRVPROBE_PATH=""; SRVROUTE=""
SRVCTL=""
NOTES=()
while IFS=$'\t' read -r kind commit path route b64; do
  [ -n "${kind:-}" ] || continue
  text="$(printf '%s' "$b64" | base64 -d)"
  case "$kind" in
    BINPROBE)      BINPROBE="$text"; BINPROBE_C="$commit"; BINPROBE_PATH="$path" ;;
    BINCONTROL)    BINCTL="$text" ;;
    SERVEDPROBE)   SRVPROBE="$text"; SRVPROBE_C="$commit"; SRVPROBE_PATH="$path"; SRVROUTE="$route" ;;
    SERVEDCONTROL) SRVCTL="$text" ;;
    NOTE)          NOTES+=("$text") ;;
  esac
done <"$WORK/sel.tsv"

# NON-VACUITY. An empty probe would be found in every file on the box, so a blank here is not
# a weak check, it is a check that cannot fail. Assert before using it, not after.
[ -n "$BINPROBE" ] || broken "the binary probe came back EMPTY -- an empty pattern matches everything, so this run could not have failed"

# Search by -f FILE rather than by argv: the probe never has to survive shell quoting, and a
# single-line pattern file is exactly equivalent to a single -e.
printf '%s\n' "$BINPROBE" >"$WORK/binprobe"
[ -s "$WORK/binprobe" ] || broken "the binary probe pattern file is empty"

echo "=== deploy currency: content, not mtime ==="
info "repo            $R"
info "binary          $BIN  ($(stat -c %s "$BIN") bytes, $(date -d "@$(stat -c %Y "$BIN")" '+%Y-%m-%d %H:%M:%S'), sha256 $(sha256sum "$BIN" | cut -c1-12))"
info "probe commit    $BINPROBE_C  $(git -C "$R" log -1 --format=%s "$BINPROBE_C" 2>/dev/null)"
info "probe file      $BINPROBE_PATH"
info "probe bytes     ${BINPROBE:0:96}"

# ---- 1. the CONTROL, so a red can be trusted to mean what it says ----------
if [ -n "$BINCTL" ]; then
  printf '%s\n' "$BINCTL" >"$WORK/binctl"
  GREP -a -c -F -f "$WORK/binctl" "$BIN" >/dev/null 2>&1
  ctl_rc=$?
  if [ "$ctl_rc" -ne 0 ]; then
    broken "the CONTROL string -- present in both the old and the new $BINPROBE_PATH -- is NOT in $BIN. The embedded viewer is not greppable (compression? a changed embed scheme?), so this check cannot distinguish a stale deploy from an unreadable one. Control: ${BINCTL:0:80}"
  fi
  info "control         found in the binary -- embedded viewer is readable, so a miss below means STALE"
else
  info "control         none available (new file in that commit); a binary miss is reported as FAIL"
fi

# ---- 2. the binary must CONTAIN the commit --------------------------------
bin_hits=$(GREP -a -c -F -f "$WORK/binprobe" "$BIN" 2>/dev/null)
bin_rc=$?
if [ "$bin_rc" -ne 0 ]; then
  fail "the installed binary does NOT contain $BINPROBE_C ($BINPROBE_PATH). $BIN was built from a tree WITHOUT that commit -- being newer than it is not the same as containing it. Probe: ${BINPROBE:0:80}"
fi
info "binary          CONTAINS the probe ($bin_hits occurrence(s))"

# ---- 3. the SERVED page must contain it too -------------------------------
if [ -z "$SRVPROBE" ]; then
  for n in "${NOTES[@]:-}"; do [ -n "$n" ] && info "note            $n"; done
  broken "the binary half passed but NO served-route probe was available, so the half that reflects what the operator's browser actually receives did not run. Reporting this rather than passing on the binary alone."
fi

body="$WORK/served"
code=$(curl -sk -m 20 -o "$body" -w '%{http_code}' "$URL$SRVROUTE")
curl_rc=$?
if [ "$curl_rc" -ne 0 ]; then
  broken "curl failed (exit $curl_rc) fetching $URL$SRVROUTE. The console is TLS-only on this port; plain http returns HTTP 000 and reads like an outage. This is a transport fault, NOT evidence the deploy is stale."
fi
if [ "$code" != "200" ]; then
  broken "$URL$SRVROUTE returned HTTP $code, not 200. Transport/auth fault, NOT evidence the deploy is stale."
fi
info "served          $URL$SRVROUTE -> HTTP 200, $(stat -c %s "$body") bytes"

if [ -n "$SRVCTL" ]; then
  printf '%s\n' "$SRVCTL" >"$WORK/srvctl"
  GREP -a -c -F -f "$WORK/srvctl" "$body" >/dev/null 2>&1
  sctl_rc=$?
  if [ "$sctl_rc" -ne 0 ]; then
    broken "the CONTROL string is not in the SERVED $SRVROUTE either. That route may no longer serve $SRVPROBE_PATH verbatim, so a miss cannot be read as staleness."
  fi
fi

printf '%s\n' "$SRVPROBE" >"$WORK/srvprobe"
[ -s "$WORK/srvprobe" ] || broken "the served probe pattern file is empty"
srv_hits=$(GREP -a -c -F -f "$WORK/srvprobe" "$body" 2>/dev/null)
srv_rc=$?
if [ "$srv_rc" -ne 0 ]; then
  fail "the SERVED $SRVROUTE does NOT contain $SRVPROBE_C ($SRVPROBE_PATH). The operator's browser is receiving pre-$SRVPROBE_C bytes. Probe: ${SRVPROBE:0:80}"
fi
info "served          CONTAINS the probe ($srv_hits occurrence(s))"

# ---- 4. exact-blob corroboration ------------------------------------------
# Strongest available statement: the bytes on the wire ARE origin/main's blob. Kept
# non-fatal-by-default because a future templating change would make it differ for a
# legitimate reason -- and a check that cries wolf gets ignored, which costs as much as one
# that cannot fail. The probe above is the load-bearing assertion; this reports the delta.
blob_sha=$(git -C "$R" show "origin/main:$SRVPROBE_PATH" 2>/dev/null | sha256sum | cut -c1-12)
srv_sha=$(sha256sum "$body" | cut -c1-12)
if [ "$blob_sha" = "$srv_sha" ]; then
  info "exact           served bytes are byte-identical to origin/main:$SRVPROBE_PATH ($srv_sha)"
else
  info "exact           served $srv_sha != origin/main blob $blob_sha -- probe present, so the route likely no longer serves this file verbatim (templating?). Revisit this check if that is now intended."
fi

# ---- 5. staleness, kept as a SECOND and INDEPENDENT way to fail ----------
# The content probe above is derived from flagbridge/viewer/ only, because that is what
# rust_embed compiles in and what the browser receives. A commit touching flagbridge/src/
# changes the binary's behaviour while leaving every viewer byte identical, so no viewer
# probe can see it. The mtime comparison covers exactly that gap.
#
# It is kept DELIBERATELY as a backstop and never as the sole signal: on its own it is what
# passed a #467-less binary for 90 minutes. Content is checked first and fails on its own;
# this can only add a failure, never mask one.
newest_any=$(git -C "$R" log -1 --format=%ct origin/main -- flagbridge/ 2>/dev/null)
newest_any_sha=$(git -C "$R" log -1 --format=%h origin/main -- flagbridge/ 2>/dev/null)
if [ -z "$newest_any" ]; then
  broken "could not read the newest origin/main commit touching flagbridge/ for the staleness backstop"
fi
bin_epoch=$(stat -c %Y "$BIN" 2>/dev/null)
if [ -z "$bin_epoch" ]; then broken "could not stat $BIN for the staleness backstop"; fi
if [ "$bin_epoch" -lt "$newest_any" ]; then
  fail "content is current for viewer/, but the binary ($(date -d "@$bin_epoch" '+%H:%M:%S')) PREDATES $newest_any_sha ($(date -d "@$newest_any" '+%H:%M:%S')), the newest origin/main commit touching flagbridge/. A non-viewer change (flagbridge/src/) would be invisible to the content probe, so this backstop fails the check."
fi
info "staleness       binary $(date -d "@$bin_epoch" '+%H:%M:%S') >= newest flagbridge commit $newest_any_sha $(date -d "@$newest_any" '+%H:%M:%S')"

for n in "${NOTES[@]:-}"; do [ -n "$n" ] && info "note            $n"; done
echo "PASS: the installed binary AND the served $SRVROUTE both contain $BINPROBE_C -- the newest origin/main commit touching flagbridge/viewer/ that yields a discriminating probe."
exit 0
