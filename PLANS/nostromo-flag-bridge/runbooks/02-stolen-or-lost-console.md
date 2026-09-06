# 02 — Stolen or lost console

The console holds, for every ship it has docked, a live `nkc1_` credential in
memory and a browser session cookie. It does **not** hold any ship's broker
token, `BRIDGE_PASS`, TLS key or Slack token (`SECURITY.md`). So the blast radius
is: *whoever holds the console can drive the panes that its scope allows, on
every ship it was docked to, until each ship revokes it.*

**Revocation is per ship. There is no fleet-wide kill switch.** Work the list.

## Trigger

- The console host (laptop, VM, phone with an open session) is lost or stolen.
- `FLAGBRIDGE_PASS` leaked — including **by our own tooling** (see below).
- A session you cannot account for is active against `:8930`.
- You are decommissioning a console host.

## Worked example — leaked by our own tooling (2026-09-06)

An automated browser pass logged into the console by *typing* `FLAGBRIDGE_PASS`
through Chrome DevTools Protocol. On a fresh tab the focused element was the
**omnibox**, not the password field, so the keystrokes went to the address bar
and Enter submitted the password as a **web search** — the console password left
the box to a third party.

**The rule that makes it not happen again: never type a secret through browser
automation.** No `fill`, `type_text` or `press_key` for credentials. Read the
credential into a variable and POST it from *inside* the page:

```js
// inside evaluate_script — the value never touches the keyboard or the omnibox
await fetch('/login', {
  method: 'POST',
  headers: { 'content-type': 'application/json' },
  body: JSON.stringify({ password: PASS }),
});
```

`bin/flagbridge-gate.mjs` is the reference implementation: it reads
`FLAGBRIDGE_PASS` via `sudo -n cat` into a variable and posts it from inside the
page, and neither the password nor the cookie is ever printed or written to its
verdict. After any suspected leak, run this runbook and rotate — a password that
reached a search engine is public.

## Steps

**1. Rotate the console password** (kills every existing session as a side
effect — the session secret is minted per process, `flagbridge/src/server.rs::Auth::new`).

OPERATOR-ONLY, on the console host, file-to-file, never echoing the value:
```bash
sudo -u flag cp -p /home/reviewer/.nostromo-flag/env /home/reviewer/.nostromo-flag/env.bak-$(date +%F-%H%M)
sudo -u flag nano /home/reviewer/.nostromo-flag/env    # change the FLAGBRIDGE_PASS= line, save
sudo chmod 600 /home/reviewer/.nostromo-flag/env
```
Generate the new value where it cannot be seen: `openssl rand -base64 24` in a
private terminal, paste into the editor.

**⚠️ Pre-flight before the restart:** the restart **destroys every dock** (the
console keeps its ships in memory only — README gap 1). Have a fresh Docking
Code ready per ship, or accept that the fleet view is empty until you re-dock.

```bash
sudo systemctl restart nostromo-flagbridge
```

**2. Revoke the console's credential on EVERY ship.** For each ship login, in an
interactive terminal on that box:

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh list      # find the console's client_id
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh revoke <client_id>
```

Agent-safe equivalent per ship:
[Operational commands omitted from the review edition.]

**3. Close each ship's control window** so anything you missed is read-only:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh allow-control off
```

**4. If the console host itself is in someone else's hands, also rotate each
ship's console TLS identity.** This changes the pin every paired console holds,
so *every* console must re-pair (SSH changed-host-key semantics) — it invalidates
stolen pins as well as stolen creds:

OPERATOR-ONLY, per ship:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh rotate-identity
# prints: console identity rotated — every paired console must re-pair (pin changed).
```
See runbook [03](03-backup-and-rotation.md) for what rotation touches on disk.

**5. Re-dock from the replacement console** with fresh codes — runbook
[01](01-leaked-docking-code.md) steps 4–5, once per ship.

## Verify (the output has to prove it)

**a. No ship still trusts the old console.** Run on every ship and read the whole
list — the point is the absence of a LIVE row for that console:
[Operational commands omitted from the review edition.]
Pass = the stolen console's `client_id` is not in `LIVE consoles` on **any** ship,
and no unbound code is left outstanding for it to consume.

**b. The old password is dead.** From the console host (this returns the status
only — it never prints a password):
```bash
curl -sk -o /dev/null -w '%{http_code}\n' -X POST https://127.0.0.1:8930/login \
  -H 'content-type: application/json' --data-binary '{"password":"the-old-one"}'
```
Pass = `401` (bad passwords get a 600 ms delay then
`401 {"ok":false,"status":401,"error":"unauthorized"}`,
`flagbridge/src/server.rs::login`). A `200` means the restart did not pick up the
new env file — check `sudo systemctl show nostromo-flagbridge -p ExecMainStartTimestamp`
against the time you edited it.

**c. Old sessions are dead:**
```bash
curl -sk -o /dev/null -w '%{http_code}\n' -H 'Cookie: nostromo_flag_session=<an old cookie>' \
  https://127.0.0.1:8930/api/fleet
```
Pass = `401`. (A page request instead gets `303 → /login?next=…&reason=expired`.)

**d. The revokes are recorded** on each ship:
```bash
grep -c '"kind":"pairing_revoke"' /home/reviewer/.observer-term/audit-$(date +%F).jsonl
```

## If the verification fails

- **A ship still lists the console as LIVE** — you revoked on the wrong box (each
  login has its own broker and its own `pairing.json`). Repeat on that ship. There
  is no cross-ship revoke.
- **You cannot reach a ship to revoke** (box down, network gone): the credential
  stays live until you can. Mitigate by closing its control window when it comes
  back, before anything else; if the ship stays unreachable, treat every pane on
  it as exposed and rotate its identity (step 4) at the first opportunity.
- **The console won't start after the env edit** — `journalctl -u nostromo-flagbridge -n 30`.
  A malformed env file leaves `FLAGBRIDGE_PASS` unset, which is not fatal: the
  console logs a **one-time password** at startup and keeps serving. Fix the file
  and restart rather than leaving it in that state.
- **The password leaked through automation again** — the automation is the defect.
  Fix the caller to POST from inside the page (see the worked example) before you
  re-run it.

## Rehearsal (S7.7)

On the spare ship: dock a throwaway console, revoke it by `client_id`, confirm it
disappears from LIVE and that its next API call fails; rotate the console
password on a scratch console and confirm the old one returns `401`. Record the
date, ship and observed status codes in the README table.
