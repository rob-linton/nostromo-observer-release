> **Historical instructions.** This document describes the original environment. For the isolated example, use the [current README](README.md) and [security notes](SECURITY.md).

# NOSTROMO Flag Bridge — deploy runbook (reviewnode)

Operator runbook to stand up, redeploy and verify the Flag Bridge console (and the
Flag XO tier) on **reviewnode**. Every command matches the shipped scripts/units; read
`ARCHITECTURE.md` first for the topology. No cloud spend, nothing outside reviewnode.

> **State of play (2026-09-06 21:05 AEST, verified on the box — not from memory).**
> `origin/main` is **`source-revision-0398`**: #322–#333 (unified dashboard, responsive LCARS tiers
> + designed empty states, self-hosted fonts, liveness/reconcile/ranking, the a11y +
> multi-width gates, the LCARS login) **plus #327** (one ship shape, the JSON error
> contract, `DELETE /api/ships/:id` undock, login `next=`/`reason=expired` routing).
> **What `:8930` actually serves is NOT `main`.** Three console deploys happened
> tonight: `source-revision-0397` at 19:40 (served bytes == tree, proven per §5), w2's #327 build at
> 20:54:30, and then — 3 minutes later, 20:57:26 — a build from **w4's unmerged
> branch** (`w4/lcars-default-registration-hero`, taken from the working tree *before*
> it was rebased onto #327) that overwrote it. So the running binary
> (`/usr/local/bin/nostromo-flagbridge`, sha256 `f0bf7cb1…` == w4's
> `target/release` binary) has w4's **LCARS-default viewer** (served `app.js` hashes to
> w4 commit `45d6f79`, not to `main`) but the **pre-#327 server**: `DELETE
> /api/ships/:id` → `405`, unknown ship → `{"error":"no such ship"}`, no
> `?next=`/`reason=expired` (all probed live, §9). **Action for the deploy owner:**
> redeploy from `main` per §5 once w4's branch merges (or from `main` now), and run
> the §5 proof — this incident is exactly what the served-bytes check catches. The
> Flag XO unit is live under its own `flagxo` login with the runtime confinement proof
> green (§8). Still **operator-executed**: S2.12 Slack setup (§11) and the S7
> live-WireGuard rollout with the G-3/4/5/6/7 sign-offs (§10). The console has **no
> ship docked right now** — docking reviewnode's own ship needs its bridge on a
> non-loopback `BRIDGE_BIND` (S7.1), see §9.
>
> **Landing, not merged:** the **LCARS-by-default console theme** (w4's branch above —
> on `main` the console defaults to `crt`; only the login page defaults to LCARS,
> #333). It is *running* on reviewnode only because of the branch build described above.

> **Login names.** The console runs as **`flag`** — `User=flag`,
> `WorkingDirectory=/home/reviewer`, `EnvironmentFile=-/home/reviewer/.nostromo-flag/env`
> (`flagbridge/systemd/nostromo-flagbridge.service:13-15`, renamed from `flagbridge`
> in #277; the live unit on reviewnode is byte-identical to the tree's). Earlier revisions
> of this runbook said `flagbridge`; **that login does not exist on reviewnode**. The Flag
> XO login is **`flagxo`** everywhere.

## 0. Prerequisites

- reviewnode, with `sudo`. A Rust toolchain that already builds the repo (this doc was
  written against the clone at `/home/reviewer/src/cso-w1`; substitute yours).
- The box's `~/.cargo/config.toml` caps `jobs = 2` for every build under this login
  (the shared-box OOM/oversubscription discipline). A CLI `-j` overrides it — keep
  `-j 4` or lower, and always build under the shared `flock`.
- At least one running NOSTROMO ship harness (broker + bridge + term) whose bridge is
  reachable on a **non-loopback** `BRIDGE_BIND` — the console dials the bridge, never
  the broker (`ARCHITECTURE.md` → "The three placements").
- The existing Claude failover **pool** (the Flag XO is credentialled once against one
  pool account, MASTER_PLAN §13 rows 12/19 — **no new Max seat**). Automatic failover is
  per-login and never reaches this tier, so the credential is established by hand: §8b
  Path A mints a `claude setup-token` as the operator (no shell into `flagxo` needed),
  Path B is an interactive login as `flagxo`.

## 1. Build the console binary

The viewer (`flagbridge/viewer/` — `index.html`, `login.html`, `assets/*`) is
**embedded in the binary** (`rust-embed`, `flagbridge/src/server.rs:59-61`
`#[folder = "viewer/"]`). **Any viewer change therefore needs a rebuild + restart** —
there is nothing to copy onto disk. The dev helper builds + runs in the foreground
(`flagbridge/startup.sh`, `flock` + `nice`, serves `:8930`):

```bash
cd /home/reviewer/src/cso-w1/flagbridge
OBSERVER_PROFILE=release ./startup.sh
```

For the service install, build the release binary and place it where the unit
expects it (`ExecStart=/usr/local/bin/nostromo-flagbridge`):

```bash
cd /home/reviewer/src/cso-w1
git pull --rebase origin main            # deploy = a specific main SHA; note it
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build --release -j 4 \
  --bin nostromo-flagbridge --manifest-path flagbridge/Cargo.toml
sudo install -m 0755 flagbridge/target/release/nostromo-flagbridge /usr/local/bin/nostromo-flagbridge
```

## 2. Create the two logins

Separate logins so the Flag XO can never read console credentials (MASTER_PLAN §5
line 452; the unit's `User=` lines make it structural):

```bash
sudo useradd --create-home --shell /bin/bash flag         # the console daemon
sudo useradd --create-home --shell /bin/bash flagxo       # the Flag XO (AI tier)
```

## 3. Console state dir + env file

The unit reads `EnvironmentFile=-/home/reviewer/.nostromo-flag/env` (the leading `-`
means a missing file is tolerated — then the console logs a one-time password and
has no `/mcp` bearer, so do create it). The console keeps its identity + state under
`FLAGBRIDGE_DIR` (default `~/.nostromo-flag`, `flagbridge/src/server.rs:102-106`):
`console.key` / `console.crt` / `console-ca.crt` (§6), `audit/` (the hash-chained
audit, one `audit-YYYY-MM-DD.jsonl` per day), `FLEET_STATUS.md`. Create the env file
as `flag`:

```bash
sudo -u flag mkdir -p /home/reviewer/.nostromo-flag
sudo -u flag tee /home/reviewer/.nostromo-flag/env >/dev/null <<'ENV'
# Console viewer session password (browser login). If unset, a one-time password
# is logged at startup (flagbridge/startup.sh:23-25).
FLAGBRIDGE_PASS=<choose-a-strong-password>
# Bind (default 127.0.0.1:8930). Front with TLS/WireGuard before exposing.
FLAGBRIDGE_BIND=127.0.0.1:8930
# Bearer that guards the loopback /mcp the Flag XO uses. 32 random hex bytes.
# The SAME value goes in flagxo's env file (§8) so its `claude` can reach /mcp.
FLAGBRIDGE_MCP_TOKEN=<openssl rand -hex 32>
# --- NEVER set FLAGBRIDGE_FLAGXO here. ---
# The in-process Flag XO spawn (the AI running as the CONSOLE login — topology
# decision-6 REJECTED) was removed in #316: with FLAGBRIDGE_FLAGXO set the daemon
# REFUSES TO START (`reject_in_process_flagxo`, flagbridge/src/server.rs:1475).
# The Flag XO runs under its own `flagxo` login via nostromo-flagxo.service (§8).
# --- optional: Slack fleet channels for post_flag/post_bus (S2.12) ---
# FLAGBRIDGE_FLEET_INFORM=#nostromo-fleet-inform
# FLAGBRIDGE_FLEET_ASK=#nostromo-fleet-ask
# FLAGBRIDGE_FLEET_BUS=#nostromo-bus
ENV
sudo chmod 600 /home/reviewer/.nostromo-flag/env
```

(Those three keys — `FLAGBRIDGE_BIND`, `FLAGBRIDGE_PASS`, `FLAGBRIDGE_MCP_TOKEN` —
are exactly what reviewnode's env file carries today.) Other env the daemon reads
(`flagbridge/src/server.rs:98-144`): `FLAGBRIDGE_DIR`, `FLAGBRIDGE_TLS` (`0` =
plaintext loopback), `FLAGBRIDGE_CLIENT_ID`, `FLAGBRIDGE_POLL_MS`.

## 4. Install + enable the systemd unit

```bash
sudo install -m 0644 /home/reviewer/src/cso-w1/flagbridge/systemd/nostromo-flagbridge.service \
  /etc/systemd/system/nostromo-flagbridge.service
sudo systemctl daemon-reload
sudo systemctl enable --now nostromo-flagbridge
systemctl status nostromo-flagbridge          # active (running)
curl -sk https://127.0.0.1:8930/healthz        # -> ok   (drop -k with FLAGBRIDGE_TLS=0)
```

The unit is hardened: `User=flag`, `MemoryMax=256M` (bridge-class; first shed under
host pressure, §9.4.3), `NoNewPrivileges`, `ProtectSystem=strict`,
`ProtectHome=read-only`, `ReadWritePaths=/home/reviewer/.nostromo-flag`, `PrivateTmp`,
`Restart=on-failure`.

## 5. Redeploy the console to a new `main` (and PROVE it)

Every console-side merge (viewer or Rust) is deployed the same way. Because the viewer
is embedded (§1), "deployed" means **the served bytes equal the tree at the SHA you
built** — so prove that, don't infer it from a green build.

```bash
cd /home/reviewer/src/cso-w1
git pull --rebase origin main && git rev-parse --short HEAD        # the SHA you are deploying
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build --release -j 4 \
  --bin nostromo-flagbridge --manifest-path flagbridge/Cargo.toml
sudo install -m 0755 flagbridge/target/release/nostromo-flagbridge /usr/local/bin/nostromo-flagbridge
sudo systemctl restart nostromo-flagbridge
systemctl is-active nostromo-flagbridge                            # active
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8930/healthz   # 200

# served-bytes == tree: every public asset the binary serves must hash like the tree.
for f in app.js ranking.mjs wall.mjs fonts.css; do
  s=$(curl -sk https://127.0.0.1:8930/assets/$f | sha256sum | cut -c1-16)
  t=$(sha256sum flagbridge/viewer/assets/$f | cut -c1-16)
  echo "$f served=$s tree=$t $([ "$s" = "$t" ] && echo MATCH || echo DIFF)"
done
s=$(curl -sk https://127.0.0.1:8930/login | sha256sum | cut -c1-16)
t=$(sha256sum flagbridge/viewer/login.html | cut -c1-16)
echo "login.html served=$s tree=$t $([ "$s" = "$t" ] && echo MATCH || echo DIFF)"
```

All `MATCH` = the deploy is that SHA (this is how `source-revision-0397` was proven on
2026-09-06; `index.html` is session-gated, so the public `/login` + `/assets/*` are
the proof surface — `/assets/index.html` is refused with 404 without a session).
**Any `DIFF` means the box is not running `main`** — find which tree it IS running
by hashing the served file against candidate commits (`git show <sha>:<path> |
sha256sum`) and against the sibling clones' `flagbridge/target/release/` binaries.
That is how the 2026-09-06 20:57 deploy was traced to w4's unmerged branch (see the
state-of-play note at the top). A server-only change (like #327) leaves the assets
identical, so for those ALSO probe the behaviour (§9's contract checks) — a green
asset match does not prove a Rust change is live.

**What a restart resets, and what it does not:**

- **Every browser session is invalidated.** The session cookie
  (`nostromo_flag_session`) is HMAC-signed with a **random in-memory secret minted
  per process** (`flagbridge/src/server.rs::Auth::new`, `:864`), so after a restart
  every open console is logged out. On `main` (#327, `require_session`): a page
  request is redirected `303 → /login?next=<the page>&reason=expired` (the
  `reason=expired` only when a cookie *was* presented — the tell that the login
  expired rather than never happened) and the login page shows "Session expired —
  sign in to continue" and returns the operator to `next` after login; an `/api/*`
  request gets `401 {"ok":false,"status":401,"error":"unauthorized","reason":"expired"}`.
  Tell the operator to expect a re-login. (The pre-#327 build still on reviewnode at the
  time of writing redirects to a bare `/login` and answers `{"error":"unauthorized"}`.)
- **The TLS identity is NOT rotated.** `console.key` / `console.crt` /
  `console-ca.crt` are generated **once** and reloaded on every start
  (`tls.rs::load_or_generate_identity` — it only generates when a file is missing).
  reviewnode's identity dates from 2026-09-05 22:26 and is valid 397 days. So a restart
  never breaks the Flag XO's pinned CA — rotate deliberately, per §6.
- Ship registrations are in-memory: re-dock after a restart (§9).
- The Flag XO unit keeps running (it reconnects to `/mcp` on its next turn).

Rebuild + restart **`nostromo-flagxo`** (§8a/8d) only when `flagbridge/src/flagxo/**`,
`flagbridge/src/bin/nostromo-flagxo.rs` or the `nostromo-headless` crate change —
#322–#333 were console-only, so reviewnode's driver binary (installed 2026-09-06 13:13)
predates them by design.

## 6. TLS identity + the Flag XO's trust anchor

The console serves TLS on 8930 with a **private CA + a browser-valid leaf**
(`flagbridge/src/tls.rs::load_or_generate_identity`, #281) — not a bare self-signed
leaf, because two consumers disagree about what they will accept:

- the **browser** needs a well-formed leaf (`CN=nostromo-flag`, SANs `nostromo-flag`,
  `localhost`, `127.0.0.1`, `::1`, `CA:FALSE`, EKU serverAuth, ≤398-day validity) or
  Chrome shows `NET::ERR_CERT_INVALID` with no proceed link;
- the **Flag XO's `claude` MCP client (Node)** trusts the endpoint only via
  **`NODE_EXTRA_CA_CERTS`** — Node does **not** consult the OS trust store, and the
  file it is given must be a **CA** (a `CA:FALSE` leaf fails
  `UNABLE_TO_VERIFY_LEAF_SIGNATURE`).

So the console mints `console-ca.crt` (`CN=nostromo-flag-ca`, 0644 — the trust
anchor) and `console.crt` (the served **fullchain**: leaf then CA) + `console.key`
(0600) under `FLAGBRIDGE_DIR`. Give the flagxo `claude` the **CA file** — never the
served leaf:

```bash
# Copy the CA (public) to a flagxo-readable path and point flagxo's env (§8c) at it.
sudo install -o root -g root -m 0644 /home/reviewer/.nostromo-flag/console-ca.crt \
  /usr/local/share/nostromo/flagbridge-cert.pem     # reviewnode's live path
# then in /home/reviewer/.nostromo-flagxo.env:
#   NODE_EXTRA_CA_CERTS=/usr/local/share/nostromo/flagbridge-cert.pem
# Prove the anchor matches the served chain (same sha256 on both sides):
sudo sha256sum /home/reviewer/.nostromo-flag/console-ca.crt /usr/local/share/nostromo/flagbridge-cert.pem
openssl s_client -connect 127.0.0.1:8930 </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer
#   subject=CN = nostromo-flag   issuer=CN = nostromo-flag-ca
```

(The template `flagbridge/systemd/nostromo-flagxo.env.example` defaults to
`/home/reviewer/console-ca.crt`; either path is fine as long as the env file names the
file you installed. reviewnode uses the `/usr/local/share/nostromo/` path above — verified
sha256-identical to the console's CA on 2026-09-06.)

**Rotate the identity** (leaked key, or on a schedule): stop the console, delete the
three files, start it (a fresh CA + leaf is generated), re-copy the new
`console-ca.crt` to the flagxo path, then `sudo systemctl restart nostromo-flagxo`.
Browsers will see a new (still self-signed) issuer.

**Plaintext loopback (dev only):** `FLAGBRIDGE_TLS=0` on the console; then
`FLAG_BRIDGE_MCP_URL=http://127.0.0.1:8930/mcp` and no `NODE_EXTRA_CA_CERTS`.
Loopback ONLY — never with a non-loopback `FLAGBRIDGE_BIND`.

Either way the **`/mcp` bearer is the auth** (`FLAGBRIDGE_MCP_TOKEN`, constant-time,
`flagbridge/src/server.rs::require_mcp_bearer`); keep it out of logs.

## 7. Install the Flag XO runtime home

Lay the `flagxo-home/` templates into `/home/reviewer/nostromo-flag` (idempotent; backs
up any file it would overwrite; creates `plans/` + `reports/`). Run it as `flagxo` so
ownership is right:

```bash
sudo -u flagxo /home/reviewer/src/cso-w1/flagbridge/bin/install-flagxo-home.sh --dry-run
sudo -u flagxo /home/reviewer/src/cso-w1/flagbridge/bin/install-flagxo-home.sh
```

It installs `CLAUDE.md`, `FLEET_PLAN.md`, `.mcp.json`, **`.claude/settings.json`** and
`.claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md`
(`install-flagxo-home.sh:34-42`). `.mcp.json` points `flag-bridge` at
`${FLAG_BRIDGE_MCP_URL:-http://127.0.0.1:8930/mcp}` with `Authorization: Bearer
${FLAGBRIDGE_MCP_TOKEN}` — both values come from **flagxo's own env file** (§8c),
which the `nostromo-flagxo` process's `claude` inherits. `.claude/settings.json`
denies `Bash`/`WebFetch`/`WebSearch` and allows only `Read`/`Glob`/`Grep`,
`Write`/`Edit` under `//home/flagxo/nostromo-flag/**`, and `mcp__flag-bridge`.

## 8. Enable the Flag XO tier — the SEPARATE-LOGIN unit (S8.5)

The Flag XO runs **under its own `flagxo` login** via `nostromo-flagxo.service`. There
is no other supported way: the in-process spawn was removed and hard-gated in #316
(§3), so the AI can never share `FLAGBRIDGE_PASS`, the console TLS key or the human
`/input`+`/control` credentials. The `nostromo-flagxo` process spawns the `claude` as
`flagxo` **by construction** (no cross-login sudo, no privilege grant).

**8a. Build + install the driver binary** (`flagbridge/Cargo.toml` `[[bin]] name =
"nostromo-flagxo"`, `src/bin/nostromo-flagxo.rs`):

```bash
cd /home/reviewer/src/cso-w1
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build --release -j 4 \
  --bin nostromo-flagxo --manifest-path flagbridge/Cargo.toml
sudo install -m 0755 flagbridge/target/release/nostromo-flagxo /usr/local/bin/nostromo-flagxo
```

**8b. Log `flagxo`'s Claude in — TWO supported paths.** Automatic failover is per-login
and never reaches this tier (MASTER_PLAN §13 rows 12/19), so the Flag XO's credential is
established by hand once. Path A (**token — preferred**) needs no shell access to the
`flagxo` account at all; Path B (interactive) is the fallback. Either way, use **one
existing pool account** (no new Max seat).

**Path A — a long-lived token, minted by the operator as THEMSELVES (preferred).**
`claude setup-token` mints a long-lived OAuth token under whichever account is logged in
*where you run it*. It never needs to run as `flagxo`, so the operator needs no interactive
login as — and no shell into — that account. Run it anywhere you are already logged into
the pool account, then paste the value into flagxo's env file (§8c):

```bash
claude setup-token                       # as YOURSELF, anywhere. Prints a token; copy it.
# Then, as the operator (the value never appears on a command line or in shell history):
sudo -u flagxo tee -a /home/reviewer/.nostromo-flagxo.env >/dev/null <<'ENV'
CLAUDE_CODE_OAUTH_TOKEN=<paste the setup-token value>
ENV
sudo chmod 600 /home/reviewer/.nostromo-flagxo.env
sudo systemctl restart nostromo-flagxo
```

The unit's `EnvironmentFile` is inherited by the `claude` the driver spawns — the spawn at
`nostromo-headless/src/lib.rs:320-331` sets **no** `.env()` and **no** `.env_clear()`, so
the child gets the parent environment wholesale and **no code change is needed**. The token
is passed only in the environment, never in argv (`build_claude_args`), so it cannot leak
into `ps`.

**Why Path A is not merely more convenient — it removes the cause of the 2026-09-07
outage.** The Flag XO produced nothing for 21 hours while `systemctl` reported `active`.
Root cause, confirmed from the live file: `/home/reviewer/.claude/.credentials.json` had been
populated by copying the operator's own credentials (`bin/nostromo-credguard.sh
restore-flagxo`), so **two logins shared ONE OAuth grant**. Claude's refresh token
**rotates and is single-use**, so when one side refreshed, the other's became invalid; the
loser wrote back `accessToken: ""`, `refreshToken: ""`, `expiresAt: 0` — present-but-empty,
which passes a key-existence check. Every subsequent turn ended `Failed to authenticate`.

**Path A cannot re-enter that race at RUNTIME — this part is proven from the client
binary (v2.1.261).** A process authenticating from `CLAUDE_CODE_OAUTH_TOKEN` builds its
credential with **`refreshToken: null` hardcoded**, so it holds no refresh token to
rotate; its credential resolver **short-circuits before the disk read**, so it never reads
`.credentials.json`; the refresh writer bails `no_refresh_token` before it can `mkdir`,
lock or write; and the sole credentials-writing function has **no setup-token call site**.
There is therefore nothing for two files to race over.

🚨 **But be precise about the one thing that is NOT proven: the MINT step.**
`claude setup-token` authorizes against the **same OAuth `client_id`, the same claude.ai
authorize URL, and the same account** as an ordinary `/login` — only the requested `scope`
(`user:inference` alone) and `expires_in` (365 d) differ, and both are *request
parameters*. Anthropic's own docs say it "opens the same browser authorization flow as
`/login`". Whether the authorization server therefore issues an **independent** grant or
**supersedes** the existing one for that `(client_id, user)` pair **cannot be determined
from the client**, and no revoke endpoint exists in the binary to inspect. If it
supersedes, minting would invalidate *the operator's own* `/login` refresh token at its
next rotation.

**So take the 10-second precaution rather than assuming either way** — snapshot before
minting, and verify your own login still works after:

```bash
bin/nostromo-credguard.sh snapshot     # back up YOUR live creds first (never prints them)
claude setup-token                     # mint
claude auth status --json              # YOUR login must still read loggedIn:true
# if it does not:  bin/nostromo-credguard.sh restore
```

Nothing observed so far suggests it does supersede, and the runtime isolation above is
solid regardless — but this is the one link in the chain that is inference rather than
measurement, and it is cheap to cover.

**Path B — interactive device-code login (fallback).** Requires shell access as `flagxo`:

```bash
sudo -iu flagxo
cd ~/nostromo-flag && claude          # complete the device-code /login, then exit
exit
```

**Verify — non-interactively, and BOTH halves.** `claude auth status --json` is the
check that needs no TTY:

```bash
sudo -u flagxo env HOME=/home/reviewer claude auth status --json
# Path A healthy → {"loggedIn": true, "authMethod": "oauth_token", "apiProvider": "firstParty", …}
# Path B healthy → {"loggedIn": true, "authMethod": "claude.ai",   "subscriptionType": "max", …}
# BROKEN        → {"loggedIn": false, "authMethod": "none", …}   ← the 2026-09-07 state
```

🚨 **`auth status` alone is NOT sufficient — it reports that a token is PRESENT, not that
it WORKS.** Measured on reviewnode 2026-09-07: with a deliberately bogus
`CLAUDE_CODE_OAUTH_TOKEN`, `auth status --json` returned `"loggedIn": true,
"authMethod": "oauth_token"` while a real turn failed `401 OAuth access token is invalid`.
So always pair it with a live turn, and check the **output**, not the exit code:

```bash
sudo -u flagxo bash -lc 'cd ~/nostromo-flag && claude -p "reply OK"'   # must print a real reply
```

(An expired/absent credential shows in `journalctl -u nostromo-flagxo` as
`flagxo turn FAILED (not overflow): …` and, after `FAILURE_ALERT_THRESHOLD` consecutive
failures, `Flag XO: N consecutive turns FAILED`. Before that logging existed, an auth
failure was **byte-identical to success** in the journal — see `flagbridge/src/flagxo/driver.rs`
`failure_of`. Never copy or print `~/.claude/.credentials.json` or the token value.)

**Billing — it is the subscription, not API credits.** Established from the client binary
(v2.1.261), not from the help string: the setup-token branch forces
`loginWithClaudeAi = true`, so it authorizes against `CLAUDE_AI_AUTHORIZE_URL` (the
subscription endpoint) rather than the console/API one — the same endpoint an ordinary
`/login` uses, on the same account. Corroborating at runtime: `authMethod: "oauth_token"`,
`apiProvider: "firstParty"`, and the session's `system/init` reports `apiKeySource:
"none"`, i.e. Claude Code does **not** treat it as an API key (an `ANTHROPIC_API_KEY`
would be the credits path, and is a *different* variable this deployment never sets).
`RESEARCH.md` records the first-party docs as CONFIRMED that `setup-token` /
`CLAUDE_CODE_OAUTH_TOKEN` under one's own Pro/Max login is a sanctioned surface.

The scope is deliberately narrower than a full login — **`user:inference` only**, so this
credential can make model requests but cannot drive Remote Control or fetch claude.ai
connectors ("Long-lived tokens … are limited to inference-only for security reasons").
**Locally-configured MCP servers still work**, which is the whole of what the Flag XO
needs, so there is no capability gap for this tier. To see the meter move after minting:

```bash
sudo -u flagxo env HOME=/home/reviewer claude -p "/usage"   # subscription window, not credits
```

**Note the apparent contradiction with `term/lib/src/env.dart`, which STRIPS
`CLAUDE_CODE_OAUTH_TOKEN` from every pane.** That guard exists because a static token
"defeats account-failover (which swaps the creds FILE, expecting claude to re-read it)" —
a **failover** reason, not a billing one (`ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` are
the billing entries in that deny-list). Account failover **deliberately does not reach the
flagxo tier**, so that reason does not apply here; for a tier failover cannot swap, pinning
auth to a stable token is strictly better than a credentials file that can lose a rotation
race. The two rules agree.

**8c. Trust the console CA + write flagxo's env file.** Install the CA (§6), then write
the EnvironmentFile the unit reads (template:
`flagbridge/systemd/nostromo-flagxo.env.example`):

```bash
sudo -u flagxo tee /home/reviewer/.nostromo-flagxo.env >/dev/null <<'ENV'
FLAG_BRIDGE_MCP_URL=https://127.0.0.1:8930/mcp
FLAGBRIDGE_MCP_TOKEN=<the SAME token as the console's FLAGBRIDGE_MCP_TOKEN>
CLAUDE_CODE_OAUTH_TOKEN=<the `claude setup-token` value from §8b Path A; omit for Path B>
NODE_EXTRA_CA_CERTS=/usr/local/share/nostromo/flagbridge-cert.pem
FLAGBRIDGE_FLAGXO_HOME=/home/reviewer/nostromo-flag
# optional (driver defaults apply): FLAGBRIDGE_FLAG_ID=flagxo  FLAGBRIDGE_PSI_SHED=20
#   FLAGBRIDGE_FLEET_TICK_MS=1800000  FLAGBRIDGE_FLEET_REVIEW_MS=14400000
ENV
sudo chmod 600 /home/reviewer/.nostromo-flagxo.env
```

(reviewnode's file carries `FLAGBRIDGE_FLAGXO_HOME`, `FLAGBRIDGE_FLAG_ID`,
`FLAG_BRIDGE_MCP_URL`, `NODE_EXTRA_CA_CERTS`, `FLAGBRIDGE_PSI_SHED`,
`FLAGBRIDGE_MCP_TOKEN` — plus `CLAUDE_CODE_OAUTH_TOKEN` once §8b Path A is used. On a
`FLAGBRIDGE_TLS=0` console use `https://service.invalid/reference` and drop `NODE_EXTRA_CA_CERTS`.)

**Two secrets now live in this file** (`FLAGBRIDGE_MCP_TOKEN` and, under Path A,
`CLAUDE_CODE_OAUTH_TOKEN`), so `0600` + `flagxo`-owned is load-bearing, not hygiene.
Note the honest consequence for §8's confinement claim: the spawned `claude` inherits this
environment and can read it back (`/proc/self/environ`), so the Flag XO session *can* see
its own token. That is not new — the MCP bearer was already reachable the same way — but a
subscription credential is the higher-value secret. What bounds it: `--disallowedTools
Bash,WebFetch,WebSearch` removes the general exfiltration verbs, and a `setup-token` grant
is **inference-only** (the binary refuses it for Remote Control: "Long-lived tokens … are
limited to inference-only for security reasons") and is revocable on its own without
touching the operator's login. Prefer it over copying `~/.claude/.credentials.json`, which
grants strictly more and cannot be revoked separately.

**8d. Install + enable the unit:**

```bash
sudo install -m 0644 /home/reviewer/src/cso-w1/flagbridge/systemd/nostromo-flagxo.service \
  /etc/systemd/system/nostromo-flagxo.service
sudo systemctl daemon-reload
sudo systemctl enable --now nostromo-flagxo.service
systemctl status nostromo-flagxo               # active (running), After=nostromo-flagbridge
journalctl -u nostromo-flagxo -n 30            # "Flag XO driver starting (login flagxo)"
```

🚨 **`systemctl is-active` is NOT a health check for this tier, and neither is the
journal's start line.** Both said everything was fine for the 21 hours the Flag XO
produced nothing on 2026-09-07. Use `/api/flagxo` (§8e) or the `flagxo beat` journal line;
they are the only signals that distinguish a working Flag XO from a running one.

**8e. See what the Flag XO is doing — the beat.**

The console runs as `flag` with `ProtectHome=read-only` and `/home/reviewer` is `0750
flagxo:flagxo`, so **the console cannot read any file the driver writes**. The network is
the only channel, and the driver uses it: every 60 s it POSTs a self-report to
`/flagxo/beat` on the console, bearer-authed with the same `FLAGBRIDGE_MCP_TOKEN` it
already holds for `/mcp` (no new secret). The console re-serves it on the cookie-gated
`GET /api/flagxo`, and the viewer renders it as the **XO pill** in the command bar.

```bash
# From the browser session (cookie-gated), or with a session cookie:
curl -sk --cookie "$COOKIE" https://127.0.0.1:8930/api/flagxo | jq
# In the journal, once a minute, no console required:
journalctl -u nostromo-flagxo -f | grep 'flagxo beat'
```

**Read it as TWO axes — this is the whole point.** They are independent, and one green
light cannot carry both:

| field | axis | what it means |
|---|---|---|
| `state` | **transport** | `live` / `stale` / `dark` — is the driver reporting at all. Derived by the console from **its own receipt clock**, so a driver that stops POSTing goes dark on its own. |
| `working` | **work** | are its turns actually completing. `false` while `state:"live"` is the 2026-09-07 state exactly: driver alive, on cadence, every turn failing. |
| `ever_seen` | — | `false` = never heard from since this console booted (not the same claim as "it died"). |
| `beat.turns_ok` / `turns_failed` / `cost_usd_total` | work | `ok=0, failed=42, $0.00` over a day is proof of death that "the process is running" cannot argue with. |
| `beat.last_turn_ok` | work | **always read beside `last_turn_end_ms`, never instead of it.** The timestamp advances on failures too (a churning driver is not a stalled one), so freshness alone reads as health — which is precisely how the outage stayed invisible. |
| `beat.auth` | credential | `logged_in` / `auth_method` / `api_provider` / `subscription_type` only. **Presence, not validity** — see §8b: a bogus token reports `logged_in: true`. |
| `beat.lease_read` / `observe_only_peer` | gating | reported separately, never collapsed into `can_act`, so "the lease was never read" stays distinguishable from "a peer bridge holds it". |

A dead Flag XO still returns **`200 {"ok":true,"state":"dark"}`**: `ok` reports that the
*read* succeeded, never that the subject is healthy. Returning `ok:false` would make the
viewer render a transport error and hide the very fact the endpoint exists to show.

Optional env (defaults shown): `FLAGBRIDGE_BEAT_MS=60000`, and `FLAGBRIDGE_BEAT_URL` if
the beat must not be derived from `FLAG_BRIDGE_MCP_URL`'s origin.

The unit runs `User=flagxo`, `ExecStart=/usr/local/bin/nostromo-flagxo`,
`EnvironmentFile=/home/reviewer/.nostromo-flagxo.env` (no `-`: a missing file fails the
unit), `After=/Wants=nostromo-flagbridge`, `MemoryHigh=1500M` / `MemoryMax=2G` (+ the
driver's `FLAGBRIDGE_PSI_SHED` shed), `NoNewPrivileges`, `ProtectSystem=strict`
**paired with `ReadWritePaths=/home/reviewer`**, `PrivateTmp`. The `ReadWritePaths` is
load-bearing, **not** optional: `ProtectSystem=strict` mounts the whole filesystem
read-only except the listed paths, and the flagxo login writes throughout its home — the
driver's `~/nostromo-flag/reports` (hub-audit, `FLEET_STATUS.md`, `FLEET_PLAN.md`) and the
spawned `claude`'s `~/.claude` **and `~/.claude.json`** (a `$HOME` file, so a per-subdir
allow-list would miss it). Without the carve-out every write is `EROFS` and
`Restart=on-failure` crash-loops, and this tier — whose only enable path is the unit
(in-process spawn is hard-gated off) — never boots. The whole home is the narrowest
correct scope for a dedicated login; the rest of the OS stays read-only.
`ProtectHome` is deliberately NOT set — `claude` must write `~/.claude`; the doctrine home
(`~/nostromo-flag`, read-only except `reports/`) is enforced by file perms, which the
`ReadWritePaths` carve-out does not weaken.

**OS confinement is the real boundary (MASTER_PLAN §5 line 452).**
`.claude/settings.json`'s deny list binds only when `claude` runs **without**
`--dangerously-skip-permissions`, and the headless spawn forces bypass
(`install-flagxo-home.sh:92-98`) — so on top of the separate login the driver passes
**`--disallowedTools Bash,WebFetch,WebSearch`**, which DOES bind under bypass. Enforce
for the `flagxo` login: a dedicated login (§2, structural via `User=flagxo`);
read-only home except `reports/`; egress only to the console loopback `/mcp` and
Anthropic; **no credentials beyond its own** reachable from the session. Stated precisely,
because §8c's env file makes the loose form false: the session inherits — and can read back
from `/proc/self/environ` — exactly the two secrets scoped to it, `FLAGBRIDGE_MCP_TOKEN`
and (Path A) `CLAUDE_CODE_OAUTH_TOKEN`. It reaches **no** operator or console credential:
not `FLAGBRIDGE_PASS`, not the console TLS key, not `~/.claude/.credentials.json` of any
other login. Both of its own secrets are independently revocable without disturbing any
other login, and the `setup-token` grant is inference-only.

**Confinement evidence (S8.5 hard gate) — GREEN.**
`PLANS/nostromo-flag-bridge/research/flagxo-confinement.md` records the live
separate-login proof on reviewnode, including the **runtime** probe: a Bash attempt inside
the headless `flagxo` session was denied (`BASH_WAS_DENIED`) with the deny list
ignored — i.e. `--disallowedTools` binds under bypass. The in-crate check is
`flagbridge/tests/flagxo_confinement.rs`. Re-run the two Phase-0 conditions after any
driver change:

```bash
# (1) the console's HUMAN input route rejects a non-browser caller → 401
sudo -u flagxo curl -sk -o /dev/null -w '%{http_code}\n' \
  -X POST https://127.0.0.1:8930/api/questions/QID/answer   # expect 401 (no session cookie)
# (2) a Bash attempt inside the headless Flag XO session is denied — see the artifact
#     for the exact stdin-fed `claude -p … --disallowedTools Bash,WebFetch,WebSearch` probe.
```

## 9. Verify the console live (both halves)

- `curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8930/healthz` → `200`
  (`ok`); §5's served-bytes loop → all `MATCH`.
- **Login.** Browse `https://<console>:8930/` → you land on the designed LCARS login
  (`/login`, #333); sign in with `FLAGBRIDGE_PASS`. No session: a page redirects
  `303 → /login?next=<page>` (`&reason=expired` if a stale cookie was sent), `/api/*`
  answers `401` JSON; `/assets/index.html` is a 404.
- **API contract checks (#327 — a Rust change, so prove it behaviourally; the asset
  hashes cannot).** With a session cookie in a jar (`-c jar` on the login POST, never
  echo the password):
  ```bash
  curl -sk -b jar -w ' [%{http_code}]\n' https://127.0.0.1:8930/api/ships/does-not-exist
  #   {"ok":false,"status":404,"error":"unknown ship"} [404]   (pre-#327: {"error":"no such ship"})
  curl -sk -b jar -w ' [%{http_code}]\n' -X DELETE https://127.0.0.1:8930/api/ships/does-not-exist
  #   the same 404 JSON                                          (pre-#327: bare 405)
  curl -sk -w ' [%{http_code}]\n' -X DELETE https://127.0.0.1:8930/api/ships/x
  #   {"ok":false,"status":401,"error":"unauthorized"} [401]
  curl -sk -o /dev/null -w '%{redirect_url}\n' 'https://127.0.0.1:8930/?a=1'
  #   https://127.0.0.1:8930/login?next=%2F%3Fa%3D1                (pre-#327: …/login)
  curl -sk -o /dev/null -w '%{redirect_url}\n' -H 'Cookie: nostromo_flag_session=stale' https://127.0.0.1:8930/
  #   …/login?next=%2F&reason=expired
  ```
  On 2026-09-06 21:03 the live box answered the **pre-#327** forms on every line —
  the 20:57 branch build described at the top; re-run after the redeploy.
- **The dashboard** is one full-bleed page (#322): FLEET WALL (`#wall`) → SHIP
  drill-in → FLEET INBOX → DOCK → FLEET LINK roster, SETTINGS as a modal. With zero
  ships you get the designed empty states (a first-run hero with the three docking
  steps, a `NO SHIPS DOCKED` chip, `SHIP · NONE SELECTED`, an empty inbox line) — not
  blank panels (#325). Resize: two columns ≥1181 px; one interleaved column ≤1180; the
  LCARS rail becomes a sticky horizontal pill band ≤900; phone rules ≤700
  (`ARCHITECTURE.md` → "The console viewer"). Themes: `crt` (`main`'s default),
  `light`, `dark`, `lcars` — pick in SETTINGS (the rail's SETTINGS 88 pill under
  LCARS). The 20:57 branch build on reviewnode defaults to `lcars` (w4's unmerged change).
- **Liveness badge** (#330): the sweep shows `LIVE · updated Ns ago`; stop the console
  and it turns `STALE` after 8 s, then `LINK LOST` — the console never claims fresh
  data it does not have.
- **Dock a ship** (`code → verify → dock`): mint a Docking Code **on the ship** —
  its XO window's DOCKING panel, or `bin/nostromo-dock.sh mint [--scope view|control|xo]
  [--label TEXT] [--hours N]` (uses the term-only mint token `~/.observer-term/mint.token`,
  never the pane bearer; refuses to run inside Claude Code or a non-TTY so the code can't
  land in a transcript) — paste it into DOCK: **VERIFY** decodes it locally (endpoint,
  scope hint, fingerprint phrase — nothing sent yet; check the phrase against the ship),
  then **DOCK** posts `/api/dock`. The fleet card appears and the pin verifies
  (`403 cred-bound-elsewhere` if another console already consumed the code). Undock
  with `DELETE /api/ships/<instance_id>` (control/XO scope; #327) — it drops only the
  console's in-memory registration and audits `kind=undock`; revoke the ship-side
  credential on the ship (`bin/nostromo-dock.sh revoke`).
  **reviewnode gap:** its own ship's bridge is loopback-only, and the console dials the
  bridge over WireGuard, so docking reviewnode's own ship needs `BRIDGE_BIND=<wg-ip>:892N`
  + `BRIDGE_PASS` in that login's `.env` (S7.1) — a shared-infra change, operator call.
- **Flag XO:** `write_fleet_status` lands in `~/nostromo-flag/reports/`; every action
  `verb()` is refused `fleet-gate-not-passed` until the fleet gate passes. **Liveness is
  signed off on `/api/flagxo` reading `state:"live"` AND `working:true` (§8e), NOT on the
  `Flag XO driver starting` journal line** — that line, and `systemctl is-active`, were
  both present and green throughout the 21-hour silence of 2026-09-07, because a start
  message only ever proves a start. Confirm the beat is arriving *and* that turns are
  completing; either half alone is the defect this gate now exists to catch.
- **The UX gate (§8 of the console UX spec, #332):** `bin/flagbridge-gate.sh` drives the
  LIVE console over raw CDP (needs node ≥22 + a local Chrome; reads `FLAGBRIDGE_PASS`
  via `sudo -n cat` of `FLAGBRIDGE_ENV_FILE`, default `/home/reviewer/.nostromo-flag/env` —
  never printed) at **1680 / 1180 / 900 / 625 / 390 px × lcars / crt × empty /
  populated** (a deterministic synthetic 6-ship / 2-question fleet), and writes
  `reports/orchestrator/flagbridge-gate-<date>/{verdict.json,after-<w>-<state>-<theme>.png}`
  (`FLAGBRIDGE_GATE_OUT` to redirect; `FLAGBRIDGE_GATE_URL` for another console). Exit
  is non-zero on any failed check not tagged `expected_red` (that set is empty since
  #330). **Verdict against `source-revision-0397` on 2026-09-06 (Chrome 150): 206/210 checks pass,
  0 expected_red, 4 HARD failures → exit 1** — `min_font_12` at 625 and 390 px in the
  *empty* state on both themes (`min=11px (button.copy)`, the hero's copy button). That
  is a real open item for the viewer owner; the gate is doing its job.
- **Static gates** (no console needed):
  `cd flagbridge/viewer && node --test test/*.test.mjs` → 145 tests, 137 pass, 8 todo,
  0 fail on `source-revision-0397`; the a11y gate `A11Y_STRICT=1 node --test
  flagbridge/viewer/test/served_a11y.test.mjs` (#328) → 8 pass / 6 fail — the six P3
  items still open (`<h1>`/`<h2>` landmarks, labelled `<main>`/`<aside>`, the
  open-count live region, the on-accent focus outline, `--text-ghost` contrast,
  `aria-pressed` on the selected card); `cargo test --manifest-path flagbridge/Cargo.toml`
  under the `flock`.

## 10. Fleet rollout (S7) — runbook level

Per ship, in order **broker → bridge → skills** (never skills first):

1. **S7.1** In each login's repo-root `.env`: `BRIDGE_BIND=<wg-ip>:892N`, `BRIDGE_PASS`,
   `NOSTROMO_VPN_ADDR`, `NOSTROMO_CALLSIGN` (fleet-unique), `NOSTROMO_SLACK_OPERATORS`
   — the fastest path is `./setup.sh --vpn <wg-ip> --callsign <SHIP> --force` (prompts
   for `BRIDGE_PASS`; see `setup.sh`). Restart the bridge on its WG IP.
2. **S7.2** Upgrade the broker **one clone at a time** at a quiet point (bus queues
   drained); relaunch the XO so it re-reads CLAUDE.md.
3. **S7.3** Provision mirror ships with **unique hostname, machine-id and callsign** —
   `box-kit/provision-ship.sh` (it refuses to copy a callsign, guides the machine-id
   regenerate, and writes the ship `.env` via `setup.sh`).
4. **S7.4** Dock every ship from the console (§9); verify each per-ship order from
   `GET /identity`.
5. **S7.5** Channel migration `NOSTROMO_FLEET_CHANNELS=1` ship by ship at a quiet
   point; re-post open questions once with their ids; `NOSTROMO_INFORM_MIRROR=headline`
   only for ships with a paired console; archive the per-login channels after all ships
   switch.
6. **S7.6** Duplicate-callsign drill (two ships briefly claim one callsign → both alert,
   both refuse Slack answers until cleared).
7. **S7.7** Rehearse the runbooks once on the spare ship (leaked Docking Code; lost
   console; identity-key + `pairing.json`/`questions.json` backup/rotation; add/retire a
   ship; console rebuild (§5) + identity rotation (§6); Flag XO kill/respawn;
   Slack-token rotation).

### Gate sign-offs (live)

- **G-3** pairing: `POST /pairing/consume` twice — a second `client_id` → `403
  cred-bound-elsewhere`, the same → idempotent 200; a mint via the pane-env bearer is
  refused; `grep -c nk1 ~/.observer-term/audit-*.jsonl` = 0.
- **G-4** bridge evolution: through the real bridge, a `view` client gets 403 on input;
  a `control` client types a Crew pane but is refused `user-active`/`console-active` and
  outside the control window; a second console is refused `console-active`; a 2nd `C-c`
  within 5 s is refused `double-ctrl-c`.
- **G-5** fleet rollout: every ship's bridge on its WG IP with `BRIDGE_PASS`, brokers
  loopback-only, no two ships sharing `instance_id`/callsign/hostname.
- **G-6** console UX: fleet cards, MISSION, arm-to-type, the Fleet Inbox — plus the
  §9 UX gate green (today: 4 hard failures open) and the a11y gate green under
  `A11Y_STRICT=1` (today: 6 open).
- **G-7** Flag XO tier: FLEET_STATUS lines equal a `gh`/git ground-truth spot check per
  ship for two weeks (S8.6), zero false COMPLETE / false `verified`.

## 11. Slack setup (S2.12) — operator

One Slack app per ship + one for the Flag XO + one for the console; drop the tokens in
place; create the four fleet channels `#nostromo-fleet-{inform,ask,plan}` +
`#nostromo-bus` and invite the bots; capture the operator's Slack user id into every
ship's allowlist: set `NOSTROMO_SLACK_OPERATORS` in `.env` (comma-separated Slack user ids)
— the broker uses it as the allowlist, each id granted `answer`+`plan`, when
`~/.observer-term/slack-operators.json` is absent. Hand-author that JSON to override the env
var (the authoritative source; use it for per-ship scopes). See `broker/SLACK.md` for scopes.

---

**Do NOT** expose `FLAGBRIDGE_BIND` beyond loopback/WireGuard without TLS +
`FLAGBRIDGE_PASS`; never log `FLAGBRIDGE_MCP_TOKEN`, a Docking Code, or a ship
credential. The console holds only its own credentials + one `nkc1_` per ship — never
a ship's broker token, `BRIDGE_PASS`, TLS key, or Slack token (`SECURITY.md`).
