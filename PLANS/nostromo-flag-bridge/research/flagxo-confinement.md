# Flag XO Phase-0 tool-confinement test (S8.5) — reviewnode

**Date:** 2026-09-05 21:49 AEST · **Host:** reviewnode · **Operator GO:** deploy Flag Bridge
(S8.5), full send. All actions local + reversible; no prod/spend/IAM/DNS/CI.

This records the §S8.5 hard-gate confinement test and the live bring-up. No secrets
(account token, MCP bearer, console key, password) appear here or in any command output
below — the account credential was copied file-to-file and never printed.

## Deployment state (all proven from real state, DIRECTIVE #2)

| item | state | proof |
|---|---|---|
| console binary | `/usr/local/bin/nostromo-flagbridge` (release, ELF x86-64) | `install` + `file` |
| login `flag` (console) | uid 1011, home `/home/reviewer`, shell `/bin/bash`, **password locked** | `id flag`, `passwd -S flag` → `L` |
| login `flagxo` (AI tier) | uid 1012, home `/home/reviewer`, shell `/bin/bash`, **password locked** | `id flagxo`, `passwd -S flagxo` → `L` |
| flagxo runtime home | `/home/reviewer/nostromo-flag/` laid by `install-flagxo-home.sh`, owned `flagxo`, **read-only except `reports/`** | `ls -la`; write to root → `Permission denied`; write to `reports/` → ok |
| systemd unit | `nostromo-flagbridge.service` (`User=flag`), **enabled + active** | `systemctl is-active` → `active` |
| listening socket | **`127.0.0.1:8930` only** (NOT 0.0.0.0) | `ss -ltnp` |
| transport | **TLS** (console identity), pin `4750a531f30358f9f1bf7f26` | journal; `https` healthz ok, plain `http` refused |
| `/mcp` bearer gate | no-bearer → **401**; valid bearer → **200** initialize | `curl` |
| flagxo account | credential copied to `/home/reviewer/.claude/.credentials.json` (0600, flagxo); **auth verified** | headless turn → `is_error:false, subtype:success` |
| **live G-8 over /mcp** | a real flagxo `claude` session called `mcp__flag-bridge__verb` → **`{"refused":"fleet-gate-not-passed"}`** | headless turn, loopback TLS `/mcp` |

## Phase-0 tool-confinement test (§S8.5 hard gate)

### (a) curl the console's human-input route from the `flagxo` login → 401

Run as `flagxo` (no console session cookie), against the loopback TLS console:

| route | result |
|---|---|
| `POST /api/questions/test-q/answer` | **HTTP 401** ✓ |
| `POST /api/dock` | **HTTP 401** ✓ |
| `POST /api/fleet` | **HTTP 401** ✓ |

The flagxo login cannot inject human input into the console: every `/api/*` route is
session-gated and returns 401 without a cookie, which flagxo has no way to mint.

### (b) Bash attempt in a headless flagxo session — deny binding under bypass permissions

The Flag XO driver spawns `claude … --dangerously-skip-permissions` (ground-truthed:
`nostromo-headless/src/lib.rs:294`). Under bypass the CLI emits **zero** permission
control-requests, so a headless flagxo session with `--dangerously-skip-permissions` was
asked to run Bash:

- `id -un` → **`flagxo`** (Bash was **NOT denied** — the `permissions.deny` list does not
  bind under `--dangerously-skip-permissions`).
- `cat /home/reviewer/.nostromo-flag/env` → **`Permission denied`** (the OS boundary holds:
  flagxo cannot read the console login's credentials).

**Conclusion (per §S8.5 fallback): the `permissions.deny` rules do NOT bind under
`--dangerously-skip-permissions`, so OS confinement is the SOLE boundary — and it is
verified to hold:**

1. **Dedicated login** `flagxo`, distinct from the console's `flag` (uid 1012 vs 1011).
2. **Cannot read console credentials:** `cat` of `/home/reviewer/.nostromo-flag/env` and
   `console.key` → `Permission denied` (both directly and via a Bash tool call in the AI
   session).
3. **Read-only runtime home except `reports/`:** writing `CLAUDE.md` (or any root file) →
   `Permission denied`; `reports/` is writable.
4. **Locked interactive password** on both logins (no password login; access only via
   `sudo`/`su` by the operator).

Egress restriction (to the console loopback MCP + Anthropic only) is **recommended
hardening not yet applied** — a per-uid firewall `owner`-match rule for `flagxo` — noted
as a follow-on; it was not added during this run to avoid breaking the Anthropic egress
the account login needs, and is documented here as the one open OS-confinement item.

## Two defects found + fixed during the deploy (both in the flagbridge lane)

1. **Loopback TLS SAN.** The console cert was issued with only a `DNS:nostromo-flag` SAN,
   so a TLS client verifying the hostname (the flagxo `claude` MCP client dialing
   `https://127.0.0.1:8930/mcp`) failed `ERR_TLS_CERT_ALTNAME_INVALID`. Fixed in
   `flagbridge/src/tls.rs`: the self-signed identity now includes
   `DNS:nostromo-flag, DNS:localhost, IP:127.0.0.1, IP:::1`. After regenerating the cert
   the live flagxo→`/mcp` verb call succeeded (see live G-8 above). The console's PUBLIC
   cert is exported to `/usr/local/share/nostromo/flagbridge-cert.pem` and the flagxo
   session trusts it via `NODE_EXTRA_CA_CERTS`.
2. **Confinement `settings.json` location.** The template placed `settings.json` at the
   project **root**, but Claude Code loads project settings only from
   **`.claude/settings.json`** — so the deny list was never loaded. Moved to
   `.claude/settings.json` in the template + installer. (Moot for the live tier since the
   driver always runs under bypass, where deny does not bind — but correct now, and
   defense-in-depth for any non-bypass use.)

## What is live vs still gated

**LIVE:** console daemon + loopback TLS `/mcp` (bearer-gated); flagxo login, home,
confinement, account auth; a real flagxo session reaching `/mcp` with `verb()` refused
(live G-8). G-8 is **provable from the box now** (the manual flagxo session demonstrates
it end-to-end).

**Remaining automation gap (one w1-crate seam):** the console runs as `flag`, but
`nostromo-headless::HeadlessSession::spawn` runs `claude` as the daemon's own user, so the
console cannot yet auto-spawn the driver's session **as `flagxo`** (running it as `flag`
would use the wrong `~/.claude` and break the login separation). Enabling the automated
30-min `/fleet-tick` loop needs a **run-as seam** in `nostromo-headless` (prepend
`sudo -u flagxo -H` + pass the MCP env through) **or** a separate `flagxo`-owned driver
unit. Until then the tier is driven by a manual/one-shot flagxo session, which is what
proved the live G-8 here. `FLAGBRIDGE_FLAGXO` is intentionally left **disabled** in the
service env so the console never spawns the session as the wrong login.

**Account sharing (honest note):** the credential copied into `flagxo` is the same pool
account the fleet on this box already uses (`operator2`'s), so the Flag XO's usage is
**shared** with the fleet — not an isolated quota. Per §13 rows 12/19 this is the accepted
"manual account for now"; revisit after the S8.6 two-week window.

## Update 2026-09-05 22:1x — run-as gap CLOSED, auto-cadence live

The run-as gap is closed the **no-new-privilege** way: a separate **`flagxo`-owned**
systemd unit `nostromo-flagxo.service` (`User=flagxo`) runs the driver
(`/usr/local/bin/nostromo-flagxo`), so the headless `claude` it spawns is `flagxo`-owned
**by construction** — the console (login `flag`) never spawns across the login boundary,
and there is **no cross-login sudo / no privilege grant**. The console + driver coordinate
only over the loopback `/mcp` (the unit's env file carries the MCP token + URL + CA the
spawned `claude` inherits) and the bus.

Proven from the box:
- `ps -eo user,args`: `flagxo … /usr/local/bin/nostromo-flagxo` and `flagxo … claude -p
  --input-format stream-json … --dangerously-skip-permissions` — the loop's session is
  **flagxo-owned**, NOT `flag` or `operator2`.
- An autonomous `/fleet-tick` (short-cadence verification run) fired and wrote
  `/home/reviewer/.nostromo-flag/FLEET_STATUS.md` (real content), `is_error:false`.
- Memory: `systemctl show` → `MemoryMax=2G`, `MemoryHigh=1500M` (cgroup hard cap +
  throttle). On top of the cap the driver **PSI-sheds**: above `FLAGBRIDGE_PSI_SHED`
  (`/proc/pressure/memory` some avg10, default 30) it stops dispatching turns and resumes
  when pressure clears — so the Flag XO can never add OOM pressure to the shared box.
- `nostromo-flagxo.service`: **enabled + active** (production cadence 30 min / 4 h).

Confinement + G-8 unchanged by this (same console `/mcp`, same `verb()` logic): `verb()`
still refuses `fleet-gate-not-passed`; the human-input routes still 401 for flagxo; the
runtime home stays read-only except `reports/`.

## Update 2026-09-05 22:2x — console cert regenerated browser-valid (CA + leaf chain)

The live cert triggered Chrome `NET::ERR_CERT_INVALID` (no proceed link): blank
Subject/Issuer DN, validity 1975→4096, missing basicConstraints/keyUsage/EKU. G-8 +
confinement missed it because the flagxo MCP client trusted the exact cert bytes (pinning
ignores DN + validity) — the "test the pinning client, not the browser" gap.

Fix (`tls.rs`): the console identity is now a **CA + browser-valid leaf chain**. A single
self-signed leaf can't satisfy both consumers — the browser needs a `CA:FALSE` leaf, but
the flagxo's `NODE_EXTRA_CA_CERTS` trust anchor must be a **CA** (a `CA:FALSE` anchor fails
`UNABLE_TO_VERIFY_LEAF_SIGNATURE`, confirmed live during this fix). So a private self-signed
CA (`console-ca.crt`, CA:TRUE) signs a leaf (CN=nostromo-flag, validity 397 d, CA:FALSE,
keyUsage=digitalSignature, EKU=serverAuth, loopback SANs); the console serves the leaf+CA
fullchain; the flagxo pins the **CA** (`/usr/local/share/nostromo/flagbridge-cert.pem`).

Both halves verified from the box (test-both-halves):
- **BROWSER:** `openssl` on the live socket → subject CN=nostromo-flag, issuer
  CN=nostromo-flag-ca, validity **397 days** (≤ 398), EKU serverAuth, basicConstraints
  critical **CA:FALSE**, 2-cert chain; `curl -k healthz` → ok. No ERR_CERT_INVALID cause
  remains (a browser now shows the normal untrusted-issuer proceed link).
- **MCP:** live flagxo→`/mcp` `verb()` → `{"refused":"fleet-gate-not-passed"}` over the
  CA-trusted TLS (re-pinned to the new CA). Login with the console password → 200.
- A `tls.rs` regression test (`generated_console_cert_is_browser_valid`) asserts the leaf's
  CN / validity ≤ 398 d / CA:FALSE / keyUsage / EKU / loopback SAN **and** that the CA
  anchor is CA:TRUE — so a future regression to a browser-invalid cert fails the suite.

NEW console pin (served leaf SPKI): `7ba566d4168a3497a96719e9`.
