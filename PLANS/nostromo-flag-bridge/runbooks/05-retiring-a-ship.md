# 05 — Retiring a ship

Retiring is the reverse of [04](04-adding-a-ship.md), plus two things that are
easy to forget: revoke the console's credential **on the ship** before the box
goes away, and decide what happens to its callsign.

## Trigger

A box is being decommissioned, a login is being closed, or a ship is leaving the
fleet.

## Steps

**1. Drain it.** Let the XO reach a checkpoint; make sure no worker is mid-PR.
Answer or withdraw its open questions first — once the ship is undocked from the
console, its Fleet-Inbox questions are dropped from the console
(`FleetManager::undock` calls `inbox.remove_ship`), and once the broker is gone
nothing can answer them at all:

[Operational commands omitted from the review edition.]

**2. Undock it from the console** (control or XO scope; a view console is
refused `403`):
```bash
curl -sk -b /tmp/flagjar -X DELETE https://127.0.0.1:8930/api/ships/<instance_id> \
  -w ' [%{http_code}]\n'
```
Expected `{"ok":true} [200]`; a second call is the idempotent `404`. This drops
the live registration and writes an `undock` audit row on the console. **No
on-disk evidence is removed.**

**3. Revoke every console credential on the ship** — do this *before* the box is
unreachable, or the credential stays live in whatever console holds it:

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh list
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh revoke <client_id>   # each one
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh allow-control off
```
Agent-safe equivalent: `DELETE http://127.0.0.1:8912/pairing/clients/<client_id>`
with the broker bearer.

**4. Archive the ship's state, then stop the services.** The audit and bus logs
are the fleet's record of what this ship did — keep them:
```bash
install -d -m 0700 /home/reviewer/retired-$(hostname -s)-$(date +%F)
cp -p /home/reviewer/.observer-term/audit-*.jsonl \
      /home/reviewer/.observer-term/bus-*.jsonl \
      /home/reviewer/.observer-term/questions.json \
      /home/reviewer/.observer-term/pairing.json \
      /home/reviewer/retired-$(hostname -s)-$(date +%F)/ 2>/dev/null
ls -l /home/reviewer/retired-$(hostname -s)-$(date +%F)/ | head
```

Stop the services (this login's processes only):
```bash
pkill -x nostromo-bridge
pkill -x nostromo-broker
pkill -x nostromo-term        # Linux: -x, never -f (a -f match kills the caller's shell)
```

**5. Destroy the credentials on the box** once the archive is safe elsewhere:
```bash
shred -u /home/reviewer/.observer-term/{token,mint.token,bridge.token,slack.token} 2>/dev/null
shred -u /home/reviewer/.observer-term/console-identity.key 2>/dev/null
ls -l /home/reviewer/.observer-term/ | grep -E 'token|console-identity' || echo "credentials gone"
```

**6. Slack.** Remove the ship's bot from the fleet channels if it had its own app,
and drop its entry from any operator-facing list. Its `[CALLSIGN]`-prefixed posts
stay in history — that is intended.

## Callsign and question-id reuse

Question ids are `<CALLSIGN>-q<n>` and the counter `n` lives in **that ship's**
`questions.json` (`broker/src/questions.rs`). A new ship that reuses a retired
callsign starts again at `q1`, so its ids will **collide with the retired ship's
ids in Slack history** — the same `RIPLEY-q3` can refer to two different
questions months apart.

- Prefer a fresh callsign for a new ship.
- If you must reuse one, wait until the retired ship's questions are closed and
  archived, and note the reuse date in the README rehearsal table so anyone
  reading old threads can tell the two apart.

## Verify (the output has to prove it)

**a. The console no longer lists it:**
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;print([s.get("instance_id") for s in json.load(sys.stdin)["ships"]])'
```
Pass = the retired `instance_id` is absent.

**b. Nothing is listening on the ship's ports:**
```bash
ss -ltn | grep -E '891[0-9]|892[0-9]' || echo "no broker/bridge listeners"
```
Pass = no line for this ship's `891N` / `892N`.

**c. No live console credential survives:** run before you stop the broker —
[Operational commands omitted from the review edition.]
Pass = `LIVE: []`.

**d. The archive is real:**
```bash
du -sh /home/reviewer/retired-*/ && ls /home/reviewer/retired-*/ | wc -l
```
Pass = non-zero size and the file count you expect.

## If the verification fails

- **The console still shows the ship** — the DELETE was refused. `403` means the
  console's scope is `view` (mint a `control` code, or undock from a control
  console); `404` means you used the wrong `instance_id` (read it from
  `/api/fleet`).
- **You stopped the broker before revoking** — the credential is still live in
  whatever console holds it, and you can no longer revoke it on the ship. Bring
  the broker back up just long enough to revoke, or treat every console that ever
  docked to this ship as compromised and rotate them (runbook
  [02](02-stolen-or-lost-console.md)).
- **`pkill -x nostromo-term` killed nothing but terms are still visible** — check
  for zombies (`ps -eo stat,cmd | grep nostromo-term`); a `<defunct>` intermediate
  from a detached window is not a live term.

## Rehearsal (S7.7)

On the spare ship: dock it, undock it via `DELETE /api/ships/:id`, confirm it
leaves `/api/fleet` and that a second DELETE returns `404`, revoke its clients and
confirm `LIVE: []`. Record the date and the two status codes in the README table.
