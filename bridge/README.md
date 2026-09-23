# NOSTROMO Remote Bridge (`nostromo-bridge`)

Watch — and drive — the whole orchestrator fleet from your **phone** and your
**second laptop**, over your existing **WireGuard** tunnel, behind a username +
password. Every worker + the controller renders in **full colour** (exactly
what's on the Mac), and you can type into any pane, answer a picker, or hit
Ctrl-C remotely.

It is a **standalone sidecar**: it reverse-proxies the live `nostromo-broker`
and never opens a pane's term channel, so it cannot disturb the running fleet.
Starting, stopping, or crashing the bridge has **zero effect** on the workers.

**Headless (Phase C) workers** are supported (Phase D): a stream-json worker has
no pty screen — its `/output` carries NDJSON events, so the viewer renders a
compact coloured **transcript** (`[init]` / `▸ assistant` / `[result]` lines)
client-side instead of feeding raw JSON to xterm.js. Its status pill shows the
event-derived state (`STARTING` / `WORKING` / `idle` / `ERROR`), and when a
headless worker is the selected pane the input box sends a **turn** (the pty-only
keys — Enter/Esc/Tab/arrows/numeric-picker — are hidden; Ctrl-C still sends SIGINT
to interrupt the current turn). The roster carries `headless` + `headless_state`
straight from the broker's `/panes`.

```
phone / laptop ──HTTPS-ish over WireGuard──▶ nostromo-bridge :8911
                                              │  (login gate + xterm.js UI)
                                              ▼  loopback + bearer token
                                            nostromo-broker :8910  (untouched)
                                              ▼
                                            nostromo-term × N  (undisturbed)
```

## Quick start

1. **Set credentials** (other staff share the VPN, so this gate matters). In
   repo-root `.env`:
   ```
   BRIDGE_USER=captain
   BRIDGE_PASS=some-long-passphrase
   # optional: pin to your WireGuard IP instead of all interfaces
   # BRIDGE_BIND=192.0.2.204:8911
   ```

2. **Launch the bridge** (safe to run anytime; never touches the broker):
   ```
   ./bridge/startup.sh
   ```
   Re-running it cleanly kills and replaces any existing bridge.

3. **Open it** from the phone / laptop over WireGuard:
   ```
   http://<mac-wireguard-ip>:8911/
   ```
   Log in. On a laptop you get a live grid of all panes; tap a tile to focus and
   type. On the phone you get one pane at a time with a switcher, swipe between
   panes, an input bar, and Enter / Esc / Tab / ↑ / ↓ / Ctrl-C keys. Add it to
   your home screen for a full-screen app.

## Full colour — the one broker restart

The bridge works **immediately** in a colour-less fallback (it polls the
broker's plain-text screen endpoint). To get **full ANSI colour** — the exact
screen — the broker needs its one small additive endpoint
(`GET /panes/:id/output`, already in this tree). Deploy it with a **single**
broker restart, when convenient:

```
./broker/startup.sh        # rebuilds + restarts the broker ONCE
```

What happens: the broker process is replaced; each `nostromo-term` reconnects
and re-registers automatically, and the controller's `/tick` re-syncs on its
next cycle. The `claude` sessions inside the panes are **not** killed (the ptys
live in the term apps). After the restart the bridge **auto-upgrades to colour**
on its own — no bridge restart needed.

> The new broker endpoint is **read-only** and uses a `broadcast` channel that
> is completely separate from the term's single keystroke channel, so it cannot
> hijack a pane or affect injection / the bus / the orchestrator. See
> `broker/src/ws.rs::observe_handler`.

## Security

- **Password gate**: constant-time credential check, fixed failure delay, and an
  HMAC-signed `HttpOnly; SameSite=Strict` session cookie over a random
  per-process secret (restarting the bridge invalidates all sessions). Other
  staff who can reach `:8911` still can't see or drive the fleet without the
  password.
- **Broker stays loopback-only**: only the bridge faces the network. The browser
  never receives the broker bearer token.
- **Transport**: WireGuard already encrypts each peer↔Mac link. If you front the
  bridge with TLS, set `BRIDGE_SECURE_COOKIE=1` so the cookie is `Secure`.
- **Input** rides the broker's existing send-guards unchanged (`role →
  inactive-controller → paused → user_active → ready`); controller-pane input
  uses the broker's existing `allow_controller` opt-in, set automatically by the
  bridge only for the controller.

## Config (repo-root `.env`)

| Var | Default | Meaning |
|-----|---------|---------|
| `BRIDGE_BIND` | `127.0.0.1:8911` | Where the bridge listens. Loopback by default (safe on a shared host); set to your WireGuard IP to expose remotely, with `BRIDGE_PASS`. |
| `BRIDGE_USER` / `BRIDGE_PASS` | `captain` / `nostromo` | Login credentials. **Change these.** |
| `BROKER_HTTP` / `BROKER_WS` | `http://127.0.0.1:8910` / `ws://…` | Where the live broker is. |
| `BRIDGE_SECURE_COOKIE` | unset | `1` marks the session cookie `Secure` (use with TLS). |
| `BRIDGE_PROFILE` | `release` | `debug` for a faster-to-build unoptimized binary. |

Stop it: `pkill -x nostromo-bridge`.
