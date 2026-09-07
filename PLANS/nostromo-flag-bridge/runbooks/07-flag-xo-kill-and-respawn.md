# 07 — Flag XO kill and respawn

The Flag XO is a headless `claude` session driven by the `nostromo-flagxo`
process under its **own login** (`flagxo`). Killing and respawning it is safe: it
holds no fleet state that matters — its output is `FLEET_STATUS.md` plus its
hub-audit log, and every action verb is refused `fleet-gate-not-passed` until a
fleet gate passes.

## Trigger

- The Flag XO is wedged (no turn for far longer than its fleet-tick cadence).
- It is looping, or its account's OAuth session expired.
- You are freeing memory on the box (it is capped `MemoryHigh=1500M` /
  `MemoryMax=2G`, and it PSI-sheds on host pressure).
- You changed `/home/reviewer/.nostromo-flagxo.env`, its runtime home, or rebuilt
  the console's TLS identity.

## Steps

**1. Look before you kill** — decide whether it is wedged or deliberately shed:
```bash
systemctl is-active nostromo-flagxo
sudo -u flagxo journalctl -u nostromo-flagxo -n 40 --no-pager | tail -20
sudo -u flagxo ls -l /home/reviewer/nostromo-flag/reports/
sudo -u flagxo tail -3 /home/reviewer/.nostromo-flag/FLEET_STATUS.md 2>/dev/null
```
A driver that is **shed** (host memory pressure above `FLAGBRIDGE_PSI_SHED`) is
working as designed: it stops dispatching heavy turns and resumes when pressure
clears. Check the pressure before blaming the driver:
```bash
cat /proc/pressure/memory
```

**2. Restart it** (the ordinary case — systemd owns the lifecycle,
`Restart=on-failure`, `RestartSec=5`):
```bash
sudo systemctl restart nostromo-flagxo
```

**3. If it will not die cleanly**, stop the unit and confirm no `claude` is left
behind under the flagxo login:
```bash
sudo systemctl stop nostromo-flagxo
pgrep -u flagxo -a -f 'nostromo-flagxo|claude' || echo "no flagxo processes"
sudo pkill -u flagxo -x claude 2>/dev/null
sudo systemctl start nostromo-flagxo
```

**4. If the credential is dead.** Automatic failover never reaches this login, so the
credential is established by hand. **Diagnose first — non-interactively:**

```bash
sudo -u flagxo env HOME=/home/reviewer claude auth status --json
#   {"loggedIn": false, "authMethod": "none", …}   ← dead
sudo -u flagxo bash -lc 'cd ~/nostromo-flag && claude -p "reply OK"'   # must print a real reply
```

🚨 **Run BOTH.** `auth status` reports that a credential is PRESENT, not that it WORKS: a
bogus `CLAUDE_CODE_OAUTH_TOKEN` makes it return `loggedIn: true, authMethod:
"oauth_token"` while every real turn fails `401 OAuth access token is invalid` (measured
on reviewnode, 2026-09-07). The live turn is the half that actually proves it.

**Fix — preferred (no shell into `flagxo` needed).** Mint a long-lived token as
*yourself*, under an existing pool account, and put it in flagxo's env file:

```bash
bin/nostromo-credguard.sh snapshot  # FIRST: back up your own creds (see the caveat below)
claude setup-token                  # as YOURSELF, anywhere. Copy the printed token.
claude auth status --json           # YOUR login must still read loggedIn:true
sudo -u flagxo tee -a /home/reviewer/.nostromo-flagxo.env >/dev/null <<'ENV'
CLAUDE_CODE_OAUTH_TOKEN=<paste it>
ENV
sudo chmod 600 /home/reviewer/.nostromo-flagxo.env
sudo systemctl restart nostromo-flagxo
```

⚠️ **Why the snapshot.** At RUNTIME this token cannot corrupt anything — a process using it
holds `refreshToken: null` and never reads or writes any credentials file (proven from the
client binary). But `setup-token` MINTS against the same OAuth `client_id`, the same
claude.ai authorize URL and the same account as `/login`; whether the server issues an
independent grant or supersedes the existing one cannot be told from the client. The
snapshot + re-check costs ten seconds and covers the one unproven link. See DEPLOY.md §8b.

**Fallback — interactive device-code login.** OPERATOR-ONLY, needs a TTY as `flagxo`:

```bash
sudo -iu flagxo
cd ~/nostromo-flag && claude        # complete the device-code /login, then exit
exit
sudo systemctl restart nostromo-flagxo
```

🚨 **Do NOT fix this by copying the operator's `~/.claude/.credentials.json` into
`/home/reviewer` (`bin/nostromo-credguard.sh restore-flagxo`).** That is what caused the
2026-09-07 outage, and it will cause it again: it makes two logins share ONE OAuth grant,
and Claude's refresh token **rotates and is single-use**, so whichever side refreshes
second loses and writes back `accessToken: ""` / `refreshToken: ""` / `expiresAt: 0` —
present-but-empty, so a key-existence check still passes while every turn fails to
authenticate. A `setup-token` credential is inference-only and, at runtime, provably
cannot enter that race (it carries `refreshToken: null` and never opens a credentials
file) — which is why it is the preferred fix even though its grant-level independence at
mint time is unproven.

Never print or copy `/home/reviewer/.claude/.credentials.json` through a variable —
file-to-file only, `0600`, owned by `flagxo`.

**4b. Confirm it actually recovered — not merely that it restarted.** `systemctl
is-active` and the `Flag XO driver starting` journal line were both green for the whole
21-hour silence, so neither is evidence. Watch the beat instead (DEPLOY.md §8e):

```bash
journalctl -u nostromo-flagxo -f | grep 'flagxo beat'
#   turns_failed climbing with last_turn_ok=false  → still broken, credential not fixed
#   turns_ok climbing and cost_usd_total > 0       → genuinely working
```
The console's XO pill shows the same two axes: a green dot with **FAILING** text means the
driver is beating and its turns are not completing — alive, but not working.

**5. Bring it back on station.** After a respawn the driver runs its own
`[recovery]` kickstarter (2-minute cooldown). The doctrine turn for a fresh start
is `/flag-standup` (in `/home/reviewer/nostromo-flag/.claude/commands/`), which
reads `CLAUDE.md` + `FLEET_PLAN.md`, reads the fleet lease once, and settles into
**observe-only** — a template `FLEET_PLAN.md` parses as `loaded=false`, so the
fleet state is `NONE` and the Flag XO watches without acting. That is the correct
resting state until the Captain hands over a fleet plan.

## Verify (the output has to prove it)

**a. The unit is up and the driver actually started:**
```bash
systemctl is-active nostromo-flagxo
sudo -u flagxo journalctl -u nostromo-flagxo --since '-5 min' --no-pager \
  | grep -c 'Flag XO driver starting (login flagxo)'
```
Pass = `active`, and the count is ≥ 1 (that line is emitted at start).

🚨 **That is a check that it STARTED, not that it WORKS, and on its own it is worth
almost nothing** — `active` plus this exact line were both true for every one of the 21
hours the Flag XO produced nothing on 2026-09-07. Treat step (a) as a precondition and
step (e) below as the actual pass.

**e. It is BEATING and its turns are COMPLETING** (the real gate — DEPLOY.md §8e):
```bash
sudo -u flagxo journalctl -u nostromo-flagxo --since '-3 min' --no-pager | grep 'flagxo beat'
```
Pass = a beat line within the last ~60 s AND `turns_failed` not climbing with
`last_turn_ok=false`. On the console, `/api/flagxo` must read `state:"live"` with
`work:"yes"` — `work:"no"` means the driver is alive and the tier is not working, and
`work:"unproven"` means no turn has completed yet (expected right after a restart, and
expected to resolve within one fleet-tick).

**b. It is running as the right login** — this is the security property, not a
detail:
```bash
systemctl show nostromo-flagxo -p User -p MainPID
ps -o user,pid,cmd -p "$(systemctl show nostromo-flagxo -p MainPID --value)"
pgrep -u flagxo -a -f claude | head -3
```
Pass = `User=flagxo`, and any `claude` it spawned is owned by `flagxo` — **never**
by `flag` or by your login. A `claude` under `flag` means someone enabled the
rejected in-process topology; the console refuses to start in that configuration
(`flagbridge/src/server.rs::reject_in_process_flagxo`), so investigate before
continuing.

**c. It can reach the console's `/mcp`:**
```bash
sudo -u flagxo journalctl -u nostromo-flagxo --since '-5 min' --no-pager \
  | grep -iE 'mcp|tls|certificate|unauthorized' | tail -5
```
Pass = no `UNABLE_TO_VERIFY_LEAF_SIGNATURE`, no `401`. Silence is a pass.

**d. It produced work after the respawn:**
```bash
sudo -u flagxo ls -l --time-style=+%H:%M /home/reviewer/nostromo-flag/reports/
sudo -u flag ls -l --time-style=+%H:%M /home/reviewer/.nostromo-flag/FLEET_STATUS.md
```
Pass = a timestamp after the restart, at or before its fleet-tick cadence
(default ~30 min, `FLAGBRIDGE_FLEET_TICK_MS`).

## If the verification fails

- **`activating (auto-restart)` in a loop** — the unit is crashing. The commonest
  cause is a missing `EnvironmentFile`: `nostromo-flagxo.service` reads
  `/home/reviewer/.nostromo-flagxo.env` **without** a leading `-`, so an absent file
  fails the unit. Check it exists, is `0600` and owned by `flagxo`.
- **`401` against `/mcp`** — `FLAGBRIDGE_MCP_TOKEN` in flagxo's env file no longer
  matches the console's. Re-copy the value file-to-file and restart both units.
- **TLS verification error** — `NODE_EXTRA_CA_CERTS` points at the served **leaf**
  instead of the **CA**. Point it at the console's `console-ca.crt`
  (`DEPLOY.md` §6) and restart.
- **It runs but never writes `FLEET_STATUS.md`** — expected while the fleet state
  is `NONE` (no `FLEET_PLAN.md` loaded). That is `/flag-standup`'s observe-only
  resting state, not a fault.
- **It is shed and stays shed** — the host is under memory pressure. Fix the
  pressure (the Flag XO is deliberately the first thing to yield); do not raise
  `FLAGBRIDGE_PSI_SHED` to force it back on.

## Rehearsal (S7.7)

Restart the unit, and record: the `Flag XO driver starting` line's timestamp, the
`User=flagxo` proof, and the first post-restart write under
`/home/reviewer/nostromo-flag/reports/`. Record it in the README table.
