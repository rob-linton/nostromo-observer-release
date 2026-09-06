# 04 — Adding a ship

A "ship" is one unix login running its own broker (loopback), bridge (WireGuard
IP) and term windows. Adding one is: unique identity → ports → services → dock →
Slack.

## Trigger

A new box or a new login joins the fleet (MASTER_PLAN [S7.1]/[S7.3]).

## Steps

**1. On a NEW box only — make the machine unique before anything else.** The
broker derives `instance_id = UUIDv5(machine-id ‖ login)` on every start, so a
cloned VM produces a **duplicate ship**. `box-kit/provision-ship.sh` checks this
and previews the fixes (it never changes hostname or machine-id without
`--apply`):

OPERATOR-ONLY (needs `sudo` for the hostname / machine-id change):
```bash
bash /home/reviewer/src/cso-w1/box-kit/provision-ship.sh \
  --callsign RIPLEY --vpn 192.0.2.163 --dry-run
bash /home/reviewer/src/cso-w1/box-kit/provision-ship.sh \
  --callsign RIPLEY --vpn 192.0.2.163 --apply
```
It refuses to reuse a source ship's callsign (`--from-callsign`), so a cloned box
cannot silently inherit one.

**2. Clone the repo and give the login its own ports.** `setup.sh` derives a
session index 1–9 from the login name (`operator2` → 2) and writes a gitignored
repo-root `.env` with `observerd 878N`, `broker 891N`, `bridge 892N`:

```bash
git clone <repo-url> /home/reviewer/src/cso-w1
cd /home/reviewer/src/cso-w1
./setup.sh --print                                  # preview, writes nothing
./setup.sh --vpn 192.0.2.163 --callsign RIPLEY        # writes .env
# ./setup.sh --session 3 --force                    # force an index / regenerate
```

`.env` must end up with `BRIDGE_BIND=<wg-ip>:892N`, `BRIDGE_PASS`,
`NOSTROMO_VPN_ADDR`, `NOSTROMO_CALLSIGN` and (once you have it)
`NOSTROMO_SLACK_OPERATORS` — that is MASTER_PLAN [S7.1].

**⚠️ `NOSTROMO_CALLSIGN` is load-bearing.** The broker reads it from the
environment (`broker/src/identity.rs:71`); a ship without one reports
`callsign: null` and **refuses `ask_operator` and mint**. It must be
fleet-unique. (This very box currently reports `callsign: null` — see the
verification below for how to spot it.)

**3. Start the services, broker first:**
```bash
/home/reviewer/src/cso-w1/broker/startup.sh     # kills any old broker, builds, waits for /healthz
/home/reviewer/src/cso-w1/bridge/startup.sh     # bridge only; never touches the broker
```
The bridge serves TLS from the broker's console identity
(`/home/reviewer/.observer-term/console-identity.{crt,key}`) and pokes
`GET /identity` once to make the broker generate it
(`bridge/src/main.rs:280-300`). If those files cannot be loaded it falls back to
plaintext HTTP and the broker's mint refuses `tls:false` — so a bridge started
before the broker must be restarted.

**4. Dock it from the console.** OPERATOR-ONLY (prints a live credential; must be
an interactive terminal on the ship):
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh mint --scope control --label "flag@reviewnode"
```
In the console: DOCK → paste → **VERIFY** → compare the five-word fingerprint
phrase with the ship's → **DOCK**.

**5. Slack** — add the operator to this ship's allowlist (runbook
[11](11-operator-slack-id-and-scope.md)) and drop the bot token in place (runbook
[08](08-slack-token-rotation.md), `broker/SLACK.md` for scopes).

## Verify (the output has to prove it)

**a. The ship's identity is unique and complete:**
[Operational commands omitted from the review edition.]
Pass = `callsign` is **not** `None`, `instance_id` differs from every other
ship's, `login`/`hostname` are this box, and `console.pin` is present.
A `callsign: None` here is the [S7.1] gap — fix `.env` and restart the broker
before docking, or the ship cannot ask the operator anything.

**b. The listeners are where they belong** — bridge on the WireGuard IP, broker
on loopback only (this is exit gate G-5):
```bash
ss -ltn | grep -E '891[0-9]|892[0-9]'
```
Pass = the broker line is `127.0.0.1:891N` and the bridge line is
`<wg-ip>:892N`. A broker on `0.0.0.0` is a security failure — stop it and fix
`BROKER_BIND` before continuing.

**c. No collision with an existing ship.** From any other ship, compare:
[Operational commands omitted from the review edition.]
Pass = all three differ from the new ship's.

**d. It is docked and live** (from the console):
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;print([(s.get("label"),s.get("health"),s.get("identified")) for s in json.load(sys.stdin)["ships"]])'
```
Pass = the new ship appears with `health: online` and `identified: true`. A card
reading `UNIDENTIFIED · <id6>` means it docked but has not reported a crew roster
or Mission summary yet — wait one poll, then check the ship's XO is running.

**e. The pairing is recorded on the ship:**
```bash
grep -c '"kind":"pairing_consume"' /home/reviewer/.observer-term/audit-$(date +%F).jsonl
```
Pass = at least 1.

## If the verification fails

- **`callsign: null`** — `NOSTROMO_CALLSIGN` is not in the environment the broker
  was started with. It is read at process start: fix `.env` and re-run
  `broker/startup.sh`. Editing `.env` alone changes nothing.
- **Duplicate `instance_id`** — the box was cloned and kept its machine-id. Re-run
  `box-kit/provision-ship.sh --apply`, reboot if it asks, restart the broker, and
  re-check. Two ships sharing an `instance_id` will overwrite each other in the
  console's ship map (it is keyed by `instance_id`).
- **The dock fails with `502`** — read the reason in the response body: a pin
  mismatch means the bridge is serving a different certificate than the code
  promises (restart the bridge after the broker), `cred-expired` means the code
  aged out (default 10 min; mint another).
- **The bridge is on loopback instead of the WG IP** — `BRIDGE_BIND` was not
  picked up. Confirm it is in `.env` and restart the bridge.

## Rehearsal (S7.7)

On the spare box: run `provision-ship.sh --dry-run`, `setup.sh --print`, then a
real bring-up, and record the new ship's `instance_id`, callsign and the two
listener lines in the README table.
