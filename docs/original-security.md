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
  one of your worker repos).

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
`role=controller` pane, irrespective of caller. The controller can't be
puppeteered by itself or another controller; it can only be typed into by
the human at the keyboard.

### Active-controller enforcement

When more than one `role=controller` pane is registered, only the oldest is
"active". Non-active controllers receive an explicit
`inactive-controller` error on any send. Prevents accidental double-injection
when the user has two controller windows running with `/loop` in both.

### Soft auto-pause

After every local-user keystroke into a worker term, the broker marks that
pane `user_active=true` for 60 seconds. Any `send_input` / `send_control`
during that window is refused with `user-active`. This prevents the
orchestrator from talking over you while you're actively diagnosing or
typing.

### Hard pause

Cmd+P in any term window (or `/pause <label>` from the controller) sets
`paused=true`. Sends refuse with `paused` until cleared. Title bar shows
⏸.

### Ready gate

A pane is `ready=false` until the term-side detector sees stable prompt
output (typically ~3 seconds post-spawn). Sends to non-ready panes are
refused with `not-ready`. Prevents the orchestrator from typing into
Claude's startup sequence.

### Guard precedence

When multiple guards apply, refusal returns the first match in this order:
`role` → `inactive-controller` → `paused` → `user_active` → `ready`.
Returns the most-actionable error first so the controller stops retrying
on a clearly-blocked pane.

### Audit log

Every register / reconnect / send_input / send_control / set_pane_paused /
guard-rejection appends a row to `~/.observer-term/audit-YYYY-MM-DD.jsonl`
(daily-rolled, local timezone). Payload **bytes are not logged** — only
length and BLAKE3 hash. So you can post-mortem who-sent-what-when without
the audit log itself becoming a secret-leakage surface.

### Anti-self-modification (MASTER_PLAN denylist)

The orchestrator's master plan lists patterns that escalate rather than
auto-approve, including anything under this repo's own working tree (so a
worker can't rewrite the orchestrator that manages it).
This is policy enforced at the controller level (the controller refuses
to inject approvals when a worker proposes such a write). It is NOT
enforced server-side by the broker — the controller is trusted to honor
its own denylist.

### Reports & secrets

- Ring buffers (raw bytes + plain-text lines per pane) are RAM-only. The
  broker does not persist screen content to disk.
- `reports/orchestrator/escalations.jsonl` contains `screen_excerpt`
  truncated to 500 chars; the controller runs a redact pass against common
  secret formats (`AKIA[0-9A-Z]{16,}`, `sk-[A-Za-z0-9]{32,}`,
  `ghp_[A-Za-z0-9]{36,}`, `xox[bpa]-[A-Za-z0-9-]{20,}`).
- `.gitignore` excludes `reports/orchestrator/` and `~/.observer-term/`.

### Token in pty env (controller-only)

The controller term window injects `OBSERVER_TERM_TOKEN` into the spawned
pty's env so Claude's MCP client can authenticate. **Worker term windows
do NOT pass the token** — workers have no need to talk to the broker
themselves, so they don't get the credential.

Caveat: any tool running inside the controller's `claude` session
(`Bash`, child processes) can read `OBSERVER_TERM_TOKEN`. If the
controller's Claude leaks its env (e.g., prints it to a file the worker
later reads), the token is compromised. To rotate: `rm ~/.observer-term/token
&& pkill -x nostromo-broker && ./broker/startup.sh`, then relaunch term windows.

### Fleet-wide bus telemetry (NOSTROMO-LINK sidebar; posture change 2026-06-05)

The NOSTROMO-LINK mission-control UI is fed by a `GlobalBusFeed` frame the
broker broadcasts to **every connected pane**, not just a coordination
event's target. So a **worker** window's sidebar now receives, and displays,
**all panes' bus payloads** — whereas previously only the controller could
read the bus (`read_bus`/`publish_bus_event` are controller-only MCP; workers
have no MCP). This is an **explicit operator choice** for the single-user /
localhost deployment: bus payloads are cross-worker coordination nudges
(git-pull, memory-promote, heads-ups), not secrets, and every window is on the
same operator's screen. It does **not** widen the injection surface — the feed
is display-only telemetry (the term never writes it to the pty or acks it), and
publishing is still controller-only. To restrict the full feed to the
controller again, add a `role==Controller` filter in the single
`broadcast_global_feed` fan-out (`broker/src/bus.rs`); workers keep their own
targeted `BusEvent` deliveries either way. The activity banner shows only the
pane's **own** OSC title / topic — no cross-pane exposure there.

### Account-usage vault + failover (`usage.rs`; added 2026-08-19)

The per-account Max-usage panel + failover (see `broker/src/usage.rs`) touches
OAuth credentials, so it carries its own invariants:

- **The usage vault holds secrets.** `~/.observer-term/usage-accounts.json`
  stores each seen account's full `claudeAiOauth` object (access + rotating
  refresh tokens). It is written `0600` (atomic tmp+rename) and is **never**
  serialized outward: the `UsageFeed` frame, the `GET /usage` route, and the
  vault type's outward `AccountUsage` shape carry only derived numbers + labels
  (a unit test asserts no `access_token`/`refresh_token` can appear). Tokens
  never leave the machine and never reach a worker pane.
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
- **Failover is controller-gated and default-manual.** `set_auto_swap` /
  `swap_account` (WS) and `POST /usage/autoswap|swap` are honored only from the
  controller pane; auto-swap defaults **off** (`autoswap_default: false`). The
  operator flips AUTO/MANUAL from the controller's ACCOUNTS panel.
- **Trigger is quota-exhaustion, not rate-limit blips**, with a cooldown, so it
  can't thrash between accounts.

## What you can do

- Read `~/.observer-term/audit-*.jsonl` to see every privileged action.
- Set `BROKER_BIND=127.0.0.1:N` to a non-default port if you want isolation
  from a parallel broker.
- Add patterns to MASTER_PLAN.md's denylist to expand escalation scope.

## What you can't (and shouldn't try to) do

- Don't expose the broker over the network. Bearer auth on localhost is
  designed to keep local processes honest, not to defend against remote
  attackers.
- Don't run multiple controllers and expect both to act. Only the oldest
  is "active" by design — single source of truth for orchestration.
- Don't hand-edit `ORCHESTRATOR_STATUS.md`; it's clobbered every tick.
