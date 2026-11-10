# Orchestrator v2 — security model

This describes what the broker defends against, what it doesn't, and where
the trust boundaries are. Read before exposing the broker to anything
beyond your single-user macOS account.

## Threat model

The broker is a single-user, single-host tool. It assumes:

- Only you have an interactive login on this Mac.
- Your shell environment is trusted.
- Anything inside your `~` (including `~/.local/`, `~/.config/`, etc.) is
  trusted in the sense that the OS already grants those files to your user.

The broker is hardened against:

- **Any other localhost-accessible process** trying to puppeteer panes via
  the HTTP/WS/MCP surface (other apps, browser pages via DNS-rebinding,
  rogue dev servers, supply-chain compromise inside a tool installed in
  one of your Crew repos).

It is **not** hardened against:

- Root malware on the box.
- A process running as your user that can `ptrace` the broker or read
  `~/.observer-term/token`.
- Physical access.
- Network access from another host (broker binds 127.0.0.1 only; we don't
  enforce this with anything stronger than bind selection).

## Defenses

### Bearer token + Host allowlist

- All routes (HTTP + WS upgrade + MCP) require
  `Authorization: Bearer <token>`. Token is 32 random bytes hex-encoded.
- Token file `~/.observer-term/token` is created atomically with mode 0o600
  under `umask(0o077)` at broker startup.
- Bearer comparison is constant-time.
- `Host` header allowlist (`127.0.0.1`, `localhost`, with or without port)
  defends against DNS-rebinding from a malicious web page that resolves
  `evil.com` to `127.0.0.1`. Bad `Host` → 403.

### Role guards (server-side)

The broker refuses any `send_input` / `send_control` whose target is a
`role=controller` pane, irrespective of caller. The XO can't be
puppeteered by itself or another XO; it can only be typed into by
the human at the keyboard. (XO is the display name; the wire role stays
`controller`.)

### Active-XO enforcement

When more than one `role=controller` pane is registered, only the oldest is
"active". Non-active XOs receive an explicit
`inactive-controller` error on any send. Prevents accidental double-injection
when the user has two XO windows running with `/loop` in both.

### Soft auto-pause

After every local-user keystroke into a Crew term, the broker marks that
pane `user_active=true` for 60 seconds. Any `send_input` / `send_control`
during that window is refused with `user-active`. This prevents the
orchestrator from talking over you while you're actively diagnosing or
typing.

### Hard pause

Cmd+P in any term window (or `/pause <label>` from the XO) sets
`paused=true`. Sends refuse with `paused` until cleared. Title bar shows
⏸.

### Ready gate

A pane is `ready=false` until the term-side detector sees stable prompt
output (typically ~3 seconds post-spawn). Sends to non-ready panes are
refused with `not-ready`. Prevents the orchestrator from typing into
Claude's startup sequence.

### Console driver lease + double-Ctrl-C guard (H7, added 2026-09-04)

A remote **console** (Flag Bridge) types into a pane by proxying `/panes/:id/input`
+ `/control` through the bridge, which stamps `origin{kind,client_id,label}`
server-side (H9) — a client can't forge it (the routes require the broker bearer
and the bridge deserialises typed bodies). A **human** console write takes a 60 s
**driver lease** on the pane (`console_active`), renewed per keystroke and
released on disarm/switch/socket-close (or lapse); while it holds, **any other
console and the MCP XO (wire role `controller`) are refused `console-active`**, so `/tick` never
types over a live console operator (it treats `console_active` exactly like
`user_active`). For 5 min after the last human keystroke the bus withholds its
300 ms auto-Enter (the dormant-buffer hazard). `submit:true` makes the broker
send the separated Enter itself (audited `submitted`) so a text-then-Enter pair
can't be split by a dropped hop. A **second `C-c` to any pty pane within 5 s** is
refused `double-ctrl-c` unless `confirm_exit:true` (a double Ctrl-C exits Claude
Code). Origins are recorded in the audit (`caller_addr` = `console:<client_id>`);
the code/credential are never logged.

### Guard precedence

When multiple guards apply, refusal returns the first match in this order:
`role` → `inactive-controller` → `paused` → `user_active` → `console_active`
→ `ready`. Returns the most-actionable error first so the XO stops
retrying on a clearly-blocked pane. (`double-ctrl-c` is a separate, key-specific
refusal raised by the control handlers, not part of this precedence chain.)

### Audit log

Every register / reconnect / send_input / send_control / set_pane_paused /
guard-rejection appends a row to `~/.observer-term/audit-YYYY-MM-DD.jsonl`
(daily-rolled, local timezone). Payload **bytes are not logged** — only
length and BLAKE3 hash. So you can post-mortem who-sent-what-when without
the audit log itself becoming a secret-leakage surface.

### Anti-self-modification (MASTER_PLAN denylist)

The orchestrator's master plan lists patterns that escalate rather than
auto-approve, including anything under this repo's own working tree (so a
Crew session can't rewrite the orchestrator that manages it).
This is policy enforced at the XO level (the XO refuses
to inject approvals when a Crew session proposes such a write). It is NOT
enforced server-side by the broker — the XO is trusted to honor
its own denylist.

### Reports & secrets

- Ring buffers (raw bytes + plain-text lines per pane) are RAM-only. The
  broker does not persist screen content to disk.
- `reports/orchestrator/escalations.jsonl` contains `screen_excerpt`
  truncated to 500 chars; the XO runs a redact pass against common
  secret formats (`AKIA[0-9A-Z]{16,}`, `sk-[A-Za-z0-9]{32,}`,
  `ghp_[A-Za-z0-9]{36,}`, `xox[bpa]-[A-Za-z0-9-]{20,}`).
- `.gitignore` excludes `reports/orchestrator/` and `~/.observer-term/`.

### Token in pty env (XO-only)

The XO term window injects `OBSERVER_TERM_TOKEN` into the spawned
pty's env so Claude's MCP client can authenticate. **Crew term windows
do NOT pass the token** — the Crew has no need to talk to the broker
themselves, so they don't get the credential.

Caveat: any tool running inside the XO's `claude` session
(`Bash`, child processes) can read `OBSERVER_TERM_TOKEN`. If the
XO's Claude leaks its env (e.g., prints it to a file the Crew
later reads), the token is compromised. To rotate: `rm ~/.observer-term/token
&& pkill -x nostromo-broker && ./broker/startup.sh`, then relaunch term windows.

### Fleet-wide bus telemetry (NOSTROMO-LINK sidebar; posture change 2026-06-05)

The NOSTROMO-LINK mission-control UI is fed by a `GlobalBusFeed` frame the
broker broadcasts to **every connected pane**, not just a coordination
event's target. So a **Crew** window's sidebar now receives, and displays,
**all panes' bus payloads** — whereas previously only the XO could
read the bus (`read_bus`/`publish_bus_event` are XO-only MCP; the Crew
have no MCP). This is an **explicit operator choice** for the single-user /
localhost deployment: bus payloads are cross-Crew coordination nudges
(git-pull, memory-promote, heads-ups), not secrets, and every window is on the
same operator's screen. It does **not** widen the injection surface — the feed
is display-only telemetry (the term never writes it to the pty or acks it), and
publishing is still XO-only. To restrict the full feed to the
XO again, add a `role==Controller` filter in the single
`broadcast_global_feed` fan-out (`broker/src/bus.rs`); the Crew keep their own
targeted `BusEvent` deliveries either way. The activity banner shows only the
pane's **own** OSC title / topic — no cross-pane exposure there.

### Account-usage vault + failover (`usage.rs`; added 2026-08-19)

The per-account Max-usage panel + failover (see `broker/src/usage.rs`) touches
OAuth credentials, so it carries its own invariants:

- **Sessions in this repo cannot read the token files.** `bin/nostromo-vault-guard.py` (a PreToolUse hook in
  `.claude/settings.json`, which also covers subagents and Workflow agents) refuses Read, Grep and Glob on
  the vault, the credguard backup and `~/.claude/.credentials.json`, and Bash on the two `~/.observer-term`
  files or the whole directory. It stops the plain paths, not a deliberately obfuscated one.
- **The usage vault holds secrets.** `~/.observer-term/usage-accounts.json`
  stores each seen account's full `claudeAiOauth` object (access + rotating
  refresh tokens). It is written `0600` (atomic tmp+rename) and is **never**
  serialized outward: the `UsageFeed` frame, the `GET /usage` route, and the
  vault type's outward `AccountUsage` shape carry only derived numbers + labels
  (a unit test asserts no `access_token`/`refresh_token` can appear). Tokens
  never leave the machine and never reach a Crew pane.
- **Never refreshes the active login.** The poller reads
  `~/.claude/.credentials.json` fresh every cycle to identify the *current*
  login and uses that account's file token directly — it only ever mints tokens
  (via the OAuth refresh grant) for *inactive* accounts, whose rotating refresh
  token the vault alone holds. This is what prevents rotating Claude Code's live
  token dead (the concurrent-refresh forced-`/login` failure).
- **Failover writes the credentials file under Claude's own lock.** A swap
  overwrites `~/.claude/.credentials.json` (atomic, `0600`) while holding a
  `proper-lockfile`-compatible mkdir lock at `${configDir}.lock` — the same
  mutex Claude Code takes for its refresh, so a swap can't interleave with a
  concurrent token rotation. A plain `flock` would NOT interlock and is not used.
- **Failover is XO-gated and default-manual.** `set_auto_swap` /
  `swap_account` (WS) and `POST /usage/autoswap|swap` are honored only from the
  XO pane (wire role `controller`); auto-swap defaults **off** (`autoswap_default: false`). The
  operator flips AUTO/MANUAL from the XO's ACCOUNTS panel.
- **Trigger is quota-exhaustion, not rate-limit blips**, with a cooldown, so it
  can't thrash between accounts.

### Flag Bridge — Docking Code pairing & console identity (H2/H3, added 2026-09-04)

The **Flag Bridge** console dials a ship's WireGuard-bound bridge endpoint and pairs with
a **Docking Code** (`nk1…`). The credential lifecycle is broker-owned (`pairing.rs`) and
the console TLS identity is broker-generated (`identity.rs`). Display names are XO / Crew /
Flag Bridge / Docking Code / Mission; the **wire values `controller`/`worker` are frozen**
(pin tests). Shipped threats + controls (the full table, incl. the S4-bridge threats T1/
T4/T5/T8/T9/T13/T14/T18 that land with the bridge evolution, is MASTER_PLAN §9.8):

| Threat | Control (shipped) | Residual |
|---|---|---|
| The code **is** the credential; a leaked code | **first-use binding** — the first `client_id` to consume binds it; a different one is `403 cred-bound-elsewhere`; the ship keeps only `sha256(cred)` (constant-time compare); an unused code expires (10 min default, 24 h max); revoke + re-mint | a console that pairs before the legitimate one holds a live cred until revoked |
| Stolen paired laptop (durable cred) | 90-day **sliding** expiry (never resurrected past expiry — S3.2c); ship-side revoke is immediate (bridge 1 Hz cache drops it → 401 ≤2 s); control window closeable per ship | control window open-for-life by decision until revoked |
| Impostor ship harvests the cred | the console verifies `sha256(SPKI)[:12] == pin` (from `/identity.console`) **before** sending the cred; 96-bit pin in the code, widened to 256 after first contact | 2^96 second-preimage in a ≤10-min window |
| XO model (wire role `controller`) mints + leaks a code | mint needs the **term-only mint token**, not the pane-env bearer (mint/renew/control-window reject the broker bearer); the code + cred are **never** logged/audited (`grep -c nk1 audit-*.jsonl = 0` — rows carry `kid`/`client_id`); CLI refuses under `CLAUDECODE`/non-tty | a shell as the login can read the mint token; the mint is audited + visible within a tick |
| Bot post laundered as operator authority | `bot_id` is **never** OPERATOR class; operator `user` allowlist (`slack-operators.json`); `is_operator` computed in the broker; FLAG needs `🚩` + a recorded `bot_id` | the operator's own Slack account is the root |
| XO closes its own question (a prompt suggestion that looks like a GO) | `answer_question` needs the broker's **keystroke oracle** (a human at the XO pane within 10 min); a `high` answer needs the quoted operator text verbatim in the pane ring; the raw answer route is bridge-only, human origin | a human who typed within 10 min lends a keystroke |
| A question answered twice / in two places | one broker-owned record; **first answer wins**, the second is refused with where/when; ids are fleet-unique (`<CALLSIGN>-q<n>`) | a same-second race; the loser is told |
| Duplicate identity on cloned mirrors | `instance_id` = UUIDv5(machine-id ‖ login), re-derived each start; fixed fleet channel names (no per-login collision) | mirrors need unique hostnames/machine-ids/callsigns (box-kit) |

**The broker never logs or transmits a Docking Code or a raw credential** — only `kid` /
`client_id` / `sha256(cred)`. The console (w4) never holds a ship's broker bearer, Slack
token, or TLS key. Caller-class tokens: `mint.token` (widen), `bridge.token` (consume /
clients-active), the broker bearer (list / delete) — all 0600, `Host:127.0.0.1`.

## What you can do

- Read `~/.observer-term/audit-*.jsonl` to see every privileged action.
- Set `BROKER_BIND=127.0.0.1:N` to a non-default port if you want isolation
  from a parallel broker.
- Add patterns to MASTER_PLAN.md's denylist to expand escalation scope.

## What you can't (and shouldn't try to) do

- Don't expose the broker over the network. Bearer auth on localhost is
  designed to keep local processes honest, not to defend against remote
  attackers.
- Don't run multiple XOs and expect both to act. Only the oldest
  is "active" by design — single source of truth for orchestration.
- Don't hand-edit `ORCHESTRATOR_STATUS.md`; it's clobbered every tick.
