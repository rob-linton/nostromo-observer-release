# 10 — Console down

The console is a **viewer and a driver, not a dependency**. Every ship runs
without it. Fix it calmly, in the right order, and do not restart things that are
working.

## Trigger

`https://<console>:8930` is unreachable, returns 502/503, or the fleet view is
empty when it should not be.

## What still works while the console is down

- **Every ship runs normally.** The XO's `/tick` loop, the workers, the terms, the
  broker and the bus are untouched — the console only ever dials *in*.
- **Slack is unaffected.** It goes through each ship's **broker** token, not the
  console: the operator can still read `-inform`, ask and answer questions in
  `-ask`, and hand over a new plan in `-plan`.
- **The Fleet Inbox still works.** Questions are broker-owned
  (`~/.observer-term/questions.json`); the console is just one of two ways to
  answer them. Answer in Slack instead.
- **Typing into a pane still works** — at the ship's own terminal, or through that
  ship's remote bridge viewer.

## What stops

- The **browser fleet view** (wall, drill-in, live pane terminal, DOCK).
- **Answering questions from the console** (`POST /api/questions/:id/answer`).
  Use Slack.
- **The Flag XO**, which reads the fleet only through the console's loopback
  `/mcp`. Its turns will fail while the console is down; it recovers on its own
  once the console is back (`Restart=on-failure`, plus its `[recovery]`
  kickstarter). See runbook [07](07-flag-xo-kill-and-respawn.md).
- **Nothing on the ships is lost** — no queue drains to the console, no ship
  blocks on it.

## 🚨 Pre-flight before you restart the console

**A restart destroys every dock** — the console's paired-ship store is memory
only (`FleetManager.ships` is a `DashMap`, `flagbridge/src/server.rs:209-213`),
and there is nothing on disk to restore. If the console is *degraded but still
serving*, a restart costs you every dock and needs a fresh Docking Code per ship
(OPERATOR-ONLY on each ship). Check what you are about to lose first:

```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;print("docked now:",[s.get("label") for s in json.load(sys.stdin)["ships"]])'
```

If that returns ships, restarting will drop them all. If the console is truly
down, there is nothing to lose — proceed.

The cookie jar used above comes from a login that never prints the password:
```bash
PASS=$(sudo -n awk -F= '/^FLAGBRIDGE_PASS=/{sub(/^[^=]*=/,"");print}' /home/reviewer/.nostromo-flag/env)
BODY=$(P="$PASS" python3 -c 'import json,os;print(json.dumps({"password":os.environ["P"]}))'); unset PASS
printf '%s' "$BODY" | curl -sk -c /tmp/flagjar -o /dev/null -w 'login %{http_code}\n' \
  -H 'content-type: application/json' -X POST https://127.0.0.1:8930/login -d @-; unset BODY
```

## Recovery order

Work top to bottom and **stop as soon as a step fixes it** — each step is more
disruptive than the last.

**1. Is it actually down, or just unauthenticated?** A `401` is not an outage:
```bash
curl -sk -o /dev/null -w 'healthz %{http_code}\n' https://127.0.0.1:8930/healthz
curl -sk -o /dev/null -w 'root    %{http_code} -> %{redirect_url}\n' https://127.0.0.1:8930/
```
`healthz 200` + `root 303 → /login` = the console is **up**; you are just logged
out (the session cookie secret is minted per process, so any restart logs
everyone out). Log in again — no restart needed.

**2. Is the service running?**
```bash
systemctl is-active nostromo-flagbridge
systemctl show nostromo-flagbridge -p ExecMainStartTimestamp -p MainPID
sudo journalctl -u nostromo-flagbridge -n 40 --no-pager | tail -20
```
A recent restart timestamp you did not perform explains an empty fleet view: the
docks are gone, and the fix is to re-dock, not to restart again.

**3. Is it listening?**
```bash
sudo ss -ltnp 'sport = :8930'
```
No listener + `active` = it is starting or wedged; no listener + `failed` = read
the journal.

**4. Start or restart it** (only now):
```bash
sudo systemctl restart nostromo-flagbridge
curl -sk -o /dev/null -w 'healthz %{http_code}\n' https://127.0.0.1:8930/healthz
```

**5. Re-dock every ship** — runbook [06](06-console-host-rebuild.md) step 5. This
is unavoidable after any restart.

**6. Restart the Flag XO last**, once the console answers:
```bash
sudo systemctl restart nostromo-flagxo
```

## Verify (the output has to prove it)

[Operational commands omitted from the review edition.]
Pass = (a) 200, (b) ≥ 1, (c) every ship listed `online`, (d) the ship's broker is
healthy and its XO is present — proving the outage was console-side only.

## If the verification fails

- **`healthz` fails but the unit is `active`** — it is bound to a different
  address. Check `FLAGBRIDGE_BIND` in `/home/reviewer/.nostromo-flag/env` against
  `ss -ltnp 'sport = :8930'`.
- **The unit restart-loops** — `journalctl -u nostromo-flagbridge -n 50`. A start
  refusal naming `FLAGBRIDGE_FLAGXO` is the hard gate: that variable enables the
  rejected in-process Flag XO topology and the console **refuses to start** with
  it set (`flagbridge/src/server.rs::reject_in_process_flagxo`). Remove it from
  the env file; run the Flag XO under its own login instead (`DEPLOY.md` §8).
- **`/api/fleet` is empty after re-docking** — the docks failed, not the console.
  Read the `502` reason per ship (runbook [06](06-console-host-rebuild.md) "If the
  verification fails").
- **The browser refuses the certificate** — the console regenerated its TLS
  identity because a file went missing. Re-export the CA to the Flag XO
  (`DEPLOY.md` §6) and accept the new certificate in the browser.
- **A ship is also down** — that is a separate incident; the console being down
  did not cause it. Ships are independent.

## Rehearsal (S7.7)

Stop `nostromo-flagbridge`, confirm from a ship that its broker, XO and Slack are
unaffected, confirm the Flag XO's journal shows `/mcp` failures, then start the
console, re-dock one ship and confirm everything returns. Record the observed
"what still worked" list in the README table.
