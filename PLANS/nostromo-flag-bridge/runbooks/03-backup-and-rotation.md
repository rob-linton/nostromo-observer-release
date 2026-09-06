# 03 — Identity key, `pairing.json` and `questions.json`: backup, restore, rotation

## What survives a restart, and what does not

This is the question that cost us four re-docks on 2026-09-06. Answer it before
you restart anything.

| State | Where | Survives a restart? |
|---|---|---|
| Ship pairing records (which consoles may dial in) | `/home/reviewer/.observer-term/pairing.json` (0600) | **YES** — `PairingStore::save` writes it on every mint/consume/revoke (`broker/src/pairing.rs:150-165`) |
| Fleet Inbox questions | `/home/reviewer/.observer-term/questions.json` (0600) | **YES** — `QuestionStore::save` (`broker/src/questions.rs:160-176`) |
| Ship console TLS identity (the pin consoles trust) | `/home/reviewer/.observer-term/console-identity.{key,crt}` | **YES** — generated once, then reloaded (`broker/src/identity.rs:171-190`) |
| Ship tokens | `…/{token,mint.token,bridge.token}` | **YES** |
| Slack token + operator allowlist | `…/slack.token`, `…/slack-operators.json` | **YES** on disk, but **read once at broker startup** (`broker/src/state.rs:135`) |
| Broker in-memory pane state, bus queues | — | **NO** |
| **The CONSOLE's docked ships** | **nowhere — memory only** | **🚨 NO** |

**🚨 The console's dock list is not persisted anywhere.** `FleetManager.ships` is
a `DashMap` (`flagbridge/src/server.rs:209-213`); the only things the console
writes to `/home/reviewer/.nostromo-flag` are `audit/`, `hub-audit/`,
`FLEET_STATUS.md` and its own TLS files. Restarting `nostromo-flagbridge`
therefore **destroys every dock**, and there is nothing to restore from — each
ship must be re-docked with a **fresh Docking Code** (the old one is already
bound; re-consuming it from the same `client_id` is an idempotent re-pair, but the
code itself was shown once and is not stored). On 2026-09-06 this bit four times
in one evening.

**Pre-flight before any console restart:**
```bash
ls -l /home/reviewer/.nostromo-flag/            # no ships.json / pairing store here — by design
sudo -u flag systemctl show nostromo-flagbridge -p ExecMainStartTimestamp
```
Then decide: if you restart, you lose the dock. Have a code ready per ship
(runbook [01](01-leaked-docking-code.md) step 4) or defer the restart.

## Backup — nightly copy of the ship's 0600 state

**Trigger:** once per ship, at setup; then nightly.

**Note:** `pairing.json`, `questions.json` and `console-identity.{key,crt}` do
**not exist until first use** — the first mint, the first question, and the first
`GET /identity` respectively. On this box `console-identity.{crt,key}` were
created the moment a `GET /identity` was issued (22:19, 2026-09-06). An absent
file means *never used*, not *lost*.

```bash
# One-shot backup, mode-preserving, into a 0700 dir on the same box.
install -d -m 0700 /home/reviewer/.observer-term-backup
for f in pairing.json questions.json console-identity.key console-identity.crt \
         token mint.token bridge.token slack.token slack-operators.json; do
  [ -f "/home/reviewer/.observer-term/$f" ] && \
    cp -p "/home/reviewer/.observer-term/$f" \
       "/home/reviewer/.observer-term-backup/$f.$(date +%F)"
done
ls -l /home/reviewer/.observer-term-backup/
```

**Nightly** (OPERATOR-ONLY — installs a user cron entry):
```bash
crontab -l 2>/dev/null > /tmp/ct.$$ ; \
echo '17 3 * * * install -d -m 0700 "$HOME/.observer-term-backup" && for f in pairing.json questions.json console-identity.key console-identity.crt token mint.token bridge.token slack.token slack-operators.json; do [ -f "$HOME/.observer-term/$f" ] && cp -p "$HOME/.observer-term/$f" "$HOME/.observer-term-backup/$f.$(date +\%F)"; done' >> /tmp/ct.$$ ; \
crontab /tmp/ct.$$ ; rm -f /tmp/ct.$$ ; crontab -l | tail -2
```

Keep the backup **on the same box and 0700** unless you have somewhere equally
protected: these files are credentials. Copy them file-to-file; never `cat` one.

**Verify the backup is real, not empty:**
```bash
ls -l /home/reviewer/.observer-term-backup/ | awk '{print $1, $5, $9}'
python3 -c 'import json;d=json.load(open("/home/reviewer/.observer-term-backup/pairing.json.'"$(date +%F)"'"));print("codes",len(d.get("codes",[])),"clients",len(d.get("clients",[])))'
```
Pass = each copy is non-zero, mode `-rw-------`, and `pairing.json` parses with
the same counts as the live file.

## Restore

**Trigger:** the state dir was wiped, the disk was restored from an image, or a
file is corrupt (the broker logs `pairing.json unreadable (…); starting empty` —
`broker/src/pairing.rs:141` — and **carries on with an empty store**, which looks
exactly like "no console has ever paired").

```bash
# Stop the broker first: it holds these in memory and will overwrite on next write.
pkill -x nostromo-broker
cp -p /home/reviewer/.observer-term-backup/pairing.json.<DATE>   /home/reviewer/.observer-term/pairing.json
cp -p /home/reviewer/.observer-term-backup/questions.json.<DATE> /home/reviewer/.observer-term/questions.json
cp -p /home/reviewer/.observer-term-backup/console-identity.key.<DATE> /home/reviewer/.observer-term/console-identity.key
cp -p /home/reviewer/.observer-term-backup/console-identity.crt.<DATE> /home/reviewer/.observer-term/console-identity.crt
chmod 600 /home/reviewer/.observer-term/{pairing.json,questions.json,console-identity.key}
/home/reviewer/src/cso-w1/broker/startup.sh
```

**Prove the restore worked** — not that the files exist, that the broker is
serving them:

[Operational commands omitted from the review edition.]

Pass = (2) the client count matches what you backed up, (3) the pin and the
five-word phrase are **identical to the ones the console recorded when it
docked**, and (4) open questions are listed with their `<CALLSIGN>-q<n>` ids.
The decisive one is (3): if the pin changed, the restore failed and every console
will get a pin mismatch on its next dial.

**End-to-end proof (OPERATOR-ONLY):** from the console, the previously docked
ship reconnects without re-docking:
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;print([(s.get("label"),s.get("health")) for s in json.load(sys.stdin)["ships"]])'
```
Pass = the ship is present and `online`.

## If the restore fails

- **The pin changed** (verification 3 differs) — you restored `console-identity.*`
  from the wrong date, or the broker regenerated it because one of the pair was
  missing (it only reuses the identity when **both** `.key` and `.crt` exist,
  `broker/src/identity.rs:177`). Restore both files together and restart.
- **`pairing.json` parses but the store is empty** — the broker started before you
  copied the file and overwrote it. Stop the broker, restore again, start.
- **The console reports a pin mismatch** — the identity is genuinely new. Every
  console must re-pair: mint a fresh code per console (runbook 01 step 4). There
  is no way to re-establish an old pin you no longer hold.
- **`console-identity.*` is gone with no backup** — accept the rotation: every
  console re-pairs. Also restart the **bridge** afterwards, because it serves TLS
  from these exact files (`bridge/src/main.rs:294-295`).

## Rotation (deliberate)

Rotate the ship's console identity when a console is stolen (runbook
[02](02-stolen-or-lost-console.md) step 4) or on a schedule.

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh rotate-identity
```

Verify the pin actually changed, then re-pair every console:
[Operational commands omitted from the review edition.]
Pass = a different pin and a different five-word phrase from the one you recorded
before. Then restart the bridge so it serves the new certificate:
`/home/reviewer/src/cso-w1/bridge/startup.sh` (it never touches the broker).

## Rehearsal (S7.7)

On the spare ship: take a backup, record the pin and client count, delete
`pairing.json` and both identity files, restart the broker (observe the empty
store and the **new** pin), restore from the backup, and confirm the pin and the
client list come back identical. Record the two pins (before / after restore) in
the README table.
