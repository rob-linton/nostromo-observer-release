# NOSTROMO Flag Bridge — operational runbooks (MASTER_PLAN [S7.7])

Eleven procedures for the things that go wrong (or that you do rarely enough to
get wrong). **Three of these happened on 2026-09-06 and were improvised each
time** — those are written as worked examples, not hypotheticals:

| Incident (2026-09-06) | Runbook |
|---|---|
| The console password was typed into a browser search box by our own automation and leaked to a search engine | [02 — stolen or lost console](02-stolen-or-lost-console.md) §"Leaked by our own tooling" |
| The same ship was re-docked **four times** because the console's paired-ship store is memory-only and every restart wiped it | [03 — backup and rotation](03-backup-and-rotation.md) §"What survives a restart" |
| A `nostromo-flagbridge` restart would have destroyed the operator's live dock, with nothing on disk to restore from | [06 — console host rebuild](06-console-host-rebuild.md) + [10 — console down](10-console-down.md), both pre-flight |
| The console reported a ship `online` while its data was **36 minutes stale**, its identity had never been read, and a pending question was silently absent from the fleet view | [10 — console down, or degraded](10-console-down.md) §"The console is up but cannot see a ship" |

## The runbooks

| # | Runbook | Trigger in one line |
|---|---|---|
| 01 | [Leaked Docking Code](01-leaked-docking-code.md) | A `nk1…` code reached a transcript, Slack, a screenshot, a pipe or a file |
| 02 | [Stolen or lost console](02-stolen-or-lost-console.md) | The console host, its password, or its session cookie is out of your control |
| 03 | [Backup and rotation](03-backup-and-rotation.md) | Nightly copy of the ship's 0600 state; restore; rotate the ship identity |
| 04 | [Adding a ship](04-adding-a-ship.md) | A new box/login joins the fleet |
| 05 | [Retiring a ship](05-retiring-a-ship.md) | A ship leaves the fleet (callsign and `<CALLSIGN>-q<n>` reuse) |
| 06 | [Console host rebuild](06-console-host-rebuild.md) | Bare host → a console with every ship re-docked |
| 07 | [Flag XO kill and respawn](07-flag-xo-kill-and-respawn.md) | The Flag XO is wedged, looping, or must be stopped |
| 08 | [Slack token rotation](08-slack-token-rotation.md) | A ship's Slack bot token is rotated or revoked |
| 09 | [Unexpected "new console paired"](09-unexpected-new-console-paired.md) | A console you did not dock appears bound to a ship |
| 10 | [Console down, or degraded](10-console-down.md) | The console is unreachable (what still works, recovery order) — **or** it is up and lying: a ship reads `online` while the console cannot see it |
| 11 | [Operator Slack id and scope](11-operator-slack-id-and-scope.md) | Add or remove an operator on chosen ships |

## Conventions used by every runbook

**Roles and where they live** (reviewnode, 2026-09-06):

| Thing | Login | Home / state dir | Service |
|---|---|---|---|
| A ship (broker + bridge + terms) | one unix login per ship, e.g. `operator2` | `/home/reviewer/.observer-term` | started by `/home/reviewer/src/cso-w1/broker/startup.sh` and `…/bridge/startup.sh` |
| The Flag Bridge console | `flag` | `/home/reviewer/.nostromo-flag` | `nostromo-flagbridge.service`, `https://127.0.0.1:8930` |
| The Flag XO (AI tier) | `flagxo` | `/home/reviewer/nostromo-flag`, env `/home/reviewer/.nostromo-flagxo.env` | `nostromo-flagxo.service` |

Paths are written **absolute for this box**. On another ship substitute the
login: the repo clone (`/home/reviewer/src/cso-w1`), the state dir
(`/home/reviewer/.observer-term`) and the broker port both change. The broker
port is `891N` where `N` is the session index from the login name (`operator2`
→ `8912`); it is `BROKER_BIND` in that login's repo-root `.env`, and
`$OBSERVER_TERM_BROKER_URL` when it is set.

**🔒 The dock CLI is OPERATOR-ONLY — all of it.**
`/home/reviewer/src/cso-w1/bin/nostromo-dock.sh` calls `refuse_unsafe_context`
**before** it dispatches any subcommand (`bin/nostromo-dock.sh:212`), so *every*
subcommand — including the read-only `list` — refuses when `$CLAUDECODE` is set
or stdout is not a terminal. An XO, a worker, a subagent or a script **cannot run
it**. It needs a human in an interactive shell. Where a step needs no secret in
the response, each runbook also gives an **agent-safe** HTTP equivalent against
the broker, e.g.

[Operational commands omitted from the review edition.]

**🔒 Secrets that must never be printed, echoed, piped, committed or pasted into
a chat:** a Docking Code (`nk1…`) and its credential, `FLAGBRIDGE_PASS`,
`FLAGBRIDGE_MCP_TOKEN`, `/home/reviewer/.observer-term/{token,mint.token,bridge.token,slack.token}`,
`~/.claude/.credentials.json`, and the TLS private keys. Copy them **file to
file** (`sudo cp` / `sudo install`), never through a variable you print. The
broker never logs a code or credential — audit rows carry only a `kid` or
`client_id` (`broker/src/routes.rs::audit_pairing_as`), and
`grep -c nk1 /home/reviewer/.observer-term/audit-*.jsonl` must stay `0`.

**🚨 Never type a secret through browser automation.** Chrome-MCP `fill` /
`type_text` / `press_key` send keystrokes to whatever has focus; on a fresh tab
that is the omnibox, so Enter submits the secret as a web search. This is how the
console password leaked on 2026-09-06. Read the credential into a variable and
POST it from **inside** the page with `evaluate_script`
(`fetch('/login',{method:'POST',…})`). `bin/flagbridge-gate.mjs` does it the
correct way and is the reference implementation.

**Verification standard.** Every runbook ends each step with a command whose
**output proves** the step worked, and says what to do when that proof fails.
"Should be fine" is not a verification. Where a step needs credentials or a
console/ship login this session cannot reach, it is marked **OPERATOR-ONLY**
with the exact command the operator runs.

## Known gaps these runbooks work around

Verified against `origin/main` on 2026-09-06 — each is a real limitation, not a
documentation shortcut:

1. **The console persists nothing about docked ships.** `FleetManager.ships` is a
   `DashMap` (`flagbridge/src/server.rs:209-213`) and the only files the console
   writes are its audit log, `hub-audit/`, `FLEET_STATUS.md` and its TLS identity.
   **Every `nostromo-flagbridge` restart loses every dock** and each ship must be
   re-docked by hand with a fresh Docking Code. Runbooks 06 and 10 carry this as a
   pre-flight.
2. **The console raises no "new console paired" alert.** `ShipSignals` and
   `attention_of` — including `AlertKind::NewConsole` — are referenced only by
   `flagbridge/src/fleet.rs` itself and its unit tests; nothing in the serve path
   builds a `ShipSignals`. Detection in runbook 09 is therefore **ship-side**
   (`GET /pairing` + the audit log), not a console notification.
3. **A ship's card health never ages, so `online` can mean "not heard from since
   it docked".** `dock()` sets `Health::Online` and only an inbound `Ev::Health`
   changes it; `derive_health` — which would mark a stale summary `degraded` — is
   called only from `mod tests`; and `failed_polls`, incremented every 30 s by
   `poll_ship_health`, is read only by the **Flag XO's** `classify_harness`, never
   by `/api/fleet`. A ship whose identity was never read also reports
   `open_questions: 0` on its card forever, because that count matches questions
   against an identity that is `None` — so its questions exist in the inbox but
   vanish from the wall and from the NEEDS YOU group. Runbook 10 carries the
   detection command and the recovery.
4. **A ship's `pairing.json`, `questions.json` and `console-identity.{key,crt}`
   do not exist until first use.** They are created on the first mint, the first
   question and the first `/identity` request respectively. On this box
   `console-identity.{crt,key}` appeared at 22:19 the moment a `GET /identity`
   was issued. An absent file means "never used", not "lost" — runbook 03 tells
   the two apart before you restore anything.

## Rehearsal record (MASTER_PLAN [S7.7])

[S7.7] requires each runbook **rehearsed once on the spare ship**. Every runbook
ends with a *Rehearsal* block: what to run, what proves it, and a line to record.
**No rehearsal has been performed yet** — all eleven are OPERATOR-ONLY (they need
a real terminal for the dock CLI, `sudo` on the console host, or a spare ship).
Record each outcome in this table as it happens.

| Runbook | Rehearsed (date) | Ship | Outcome / deviation from the written steps |
|---|---|---|---|
| 01 Leaked Docking Code | — | — | — |
| 02 Stolen or lost console | — | — | — |
| 03 Backup and rotation | — | — | — |
| 04 Adding a ship | — | — | — |
| 05 Retiring a ship | — | — | — |
| 06 Console host rebuild | — | — | — |
| 07 Flag XO kill and respawn | — | — | — |
| 08 Slack token rotation | — | — | — |
| 09 Unexpected new console paired | — | — | — |
| 10 Console down / degraded | — | — | — |
| 11 Operator Slack id and scope | — | — | — |
