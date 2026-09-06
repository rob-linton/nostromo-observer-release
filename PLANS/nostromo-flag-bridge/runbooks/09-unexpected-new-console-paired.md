# 09 — Unexpected "new console paired"

A console you did not dock is bound to a ship. Either someone on your side paired
without telling you, or a Docking Code leaked and was consumed by someone else.
Both look identical at first; this runbook separates them.

## 🚨 How you actually find out (read this first)

**The console does not raise this alert today.** `AlertKind::NewConsole` and the
whole `attention_of` taxonomy exist in `flagbridge/src/fleet.rs`, but nothing on
the serve path builds a `ShipSignals` — the only callers are that file's own unit
tests. The console will not tell you. **Detection is ship-side**, and it is
either periodic or after the fact:

[Operational commands omitted from the review edition.]

Run (1) on every ship as part of a routine check until the console-side alert is
wired.

## Trigger

- A `client_id` in the LIVE list that you do not recognise.
- A `pairing_consume` audit row you cannot account for.
- A `403 cred-bound-elsewhere` when your own console tries to dock — **that is the
  loud tell**: someone else consumed the code first.

## Telling a real pairing from an attacker

Work these in order. Each line is evidence you can actually read.

| Evidence | Where | Reads as legitimate | Reads as hostile |
|---|---|---|---|
| **Did you mint a code in that window?** | your own record, plus `pairing_mint` rows in the ship's audit log | a mint you made minutes before the consume | a consume with **no** matching recent mint you can account for |
| **`minted_via`** | `codes[].minted_via` in `GET /pairing` | `term` (the XO DOCKING panel) or `cli` — whichever you used | a value that does not match how you mint |
| **`label`** | `clients[].label` | the label you typed at mint time (e.g. `flag@reviewnode`) | a default or unfamiliar label — the label is chosen by the **console**, so it is a hint, not proof |
| **`last_ip`** | `clients[].last_ip` | your console's WireGuard address | anything off-VPN or unknown |
| **`last_seen`** | `clients[].last_seen` | tracks your own console use | activity while your console was closed |
| **Actions taken** | `"kind":"send_input"` / `"send_control"` rows in the ship's audit log, and the console's own `audit/` | matches what you did | typing you did not do — treat as confirmed hostile |
| **Your own dock refused** | `403 cred-bound-elsewhere` | — | someone consumed your code first: **confirmed hostile** |

Two structural facts help you: a code binds to the **first** console that consumes
it and refuses every other one (`403 cred-bound-elsewhere`), and an unused code
expires on its own (10 min default, 24 h max). So a stranger can only be there if
they got a live code before you used it — or if someone on your side paired
legitimately.

## Steps

**If it is legitimate** (a teammate paired, you minted and forgot):

1. Record it — label, `client_id`, who and why — so the next check does not
   re-open the same question.
2. Confirm its scope is what that person should have:
[Operational commands omitted from the review edition.]
   Downgrade by revoking and re-minting at the scope you want — scope is fixed at
   mint time and `renew` never takes a scope argument.

**If it is hostile, or you cannot account for it — assume hostile:**

1. **Close the control window first** (fastest containment; every paired console
   degrades to read-only). OPERATOR-ONLY:
   ```bash
   /home/reviewer/src/cso-w1/bin/nostromo-dock.sh allow-control off
   ```
2. **Revoke that client** (agent-safe):
[Operational commands omitted from the review edition.]
3. **Revoke every outstanding unbound code** — you do not know which one leaked:
[Operational commands omitted from the review edition.]
4. **Rotate the ship's console identity** so a stolen pin is worthless, then
   re-pair your own console (runbook [03](03-backup-and-rotation.md) §Rotation).
5. **Read what it did** before you close the incident:
   ```bash
   grep -E '"kind":"(send_input|send_control)"' \
     /home/reviewer/.observer-term/audit-$(date +%F).jsonl | tail -40
   ```
6. **Check every other ship** — a leaked code is usually one of a batch, and the
   same console may be bound elsewhere (runbook [02](02-stolen-or-lost-console.md)).

## Verify (the output has to prove it)

[Operational commands omitted from the review edition.]
Pass = `LIVE` contains only consoles you can name, and `codes` is empty (or holds
only a code you just minted and are about to use).

Then prove the intruder cannot come back: attempt a dock with the old code from
any console and expect `401 revoked` (bound client) or `410 cred-expired`
(unbound code) — see runbook [01](01-leaked-docking-code.md) verification (b).

And confirm the revoke was recorded:
```bash
grep -c '"kind":"pairing_revoke"' /home/reviewer/.observer-term/audit-$(date +%F).jsonl
```

## If the verification fails

- **The client reappears as LIVE after a revoke** — it re-consumed a code that is
  still outstanding. Revoke the codes (step 3) before revoking the client again;
  a live code re-binds an idempotent re-pair for the same `client_id`.
- **You cannot tell whether it was legitimate** — treat it as hostile. Revoking
  and re-minting costs a minute; an unexplained live console does not expire for
  90 days (sliding).
- **`last_ip` is empty** — the record predates a dial-in, or the bridge did not
  stamp a source IP. Fall back to the audit-log timeline and the
  `cred-bound-elsewhere` test.

## Rehearsal (S7.7)

On the spare ship: mint a code, consume it from console A, then attempt to consume
it from console B and record the `403 cred-bound-elsewhere`. Then revoke A and
record its disappearance from LIVE. Record both observations in the README table.
