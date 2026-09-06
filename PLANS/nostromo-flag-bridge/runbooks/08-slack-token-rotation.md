# 08 — Per-ship Slack token rotation

Slack goes through the **broker's own app token**, not the Claude account — that
is why a Claude account swap can no longer disable Slack. The token lives at
`/home/reviewer/.observer-term/slack.token` (0600) on each ship, or in
`$OBSERVER_SLACK_TOKEN`.

**🚨 The token is read ONCE, at broker startup.** `Slack::load(&dir)` is called
from `AppState::new` (`broker/src/state.rs:135`); the value is then held in the
process. **Replacing the file changes nothing until the broker restarts.** The
same is true of the operator allowlist (runbook
[11](11-operator-slack-id-and-scope.md)).

## Trigger

- The token leaked, or Slack revoked it.
- Scheduled rotation.
- The bot was reinstalled, or its scopes changed (`broker/SLACK.md`).

## Steps

**1. Mint the new token in Slack** — OPERATOR-ONLY, in the Slack app admin. Keep
the scopes from `broker/SLACK.md`. Do not paste the value into a chat, a
transcript, or a shell command that will be logged.

**2. Record what "working" looks like before you change anything**, so you can
tell a bad token from a bad channel afterwards:
[Operational commands omitted from the review edition.]

**3. Install the new token, file-to-file, never echoed.** Write it with an editor
(not `echo`, which lands in shell history):
```bash
cp -p /home/reviewer/.observer-term/slack.token \
      /home/reviewer/.observer-term/slack.token.bak-$(date +%F-%H%M)
nano /home/reviewer/.observer-term/slack.token     # replace the single line
chmod 600 /home/reviewer/.observer-term/slack.token
ls -l /home/reviewer/.observer-term/slack.token
```
The file holds the bare token on one line; the broker trims whitespace
(`broker/src/slack.rs:135`).

**4. Restart the broker so it re-reads the file.** Pick a quiet point — a broker
restart resets in-memory pane state and bus queues, and every term reconnects:
```bash
/home/reviewer/src/cso-w1/broker/startup.sh
```

**5. Repeat per ship.** Each ship has its own `~/.observer-term/slack.token`.
There is no fleet-wide rotation.

**6. Retire the old token in Slack** only after the verification below passes on
every ship — otherwise you lose the ability to tell "new token is wrong" from
"old token was revoked".

## Verify (the output has to prove it)

**a. The broker picked up a usable token:**
[Operational commands omitted from the review edition.]
Pass = `True`. This proves a **non-empty token is loaded** (`Slack::enabled` is
`token.is_some()`) — it does **not** prove Slack accepts it. Continue to (b).

**b. Slack actually accepts it** — a real API round-trip through the broker's own
token, using a channel the bot is in:
[Operational commands omitted from the review edition.]
Pass = a resolved channel id (e.g. `review-channel-1`), a `latest_ts` and a message
count — the broker resolved the channel name and read its history with the new
token. Fail = an error body naming the Slack error: `invalid_auth` /
`token_revoked` means the token is wrong; `not_in_channel` /
`channel_not_found` means the token is fine but the bot is not in that channel
(invite it — do not rotate again).

**c. The end-to-end path still works** — post one line to the fleet inform
channel from the XO's normal Slack path and confirm it lands. OPERATOR-ONLY (the
XO does this through the broker's `slack_send`); confirm by eye in Slack, then:
[Operational commands omitted from the review edition.]
Pass = your line is among the returned messages (the API returns newest first).

**d. The old token is dead** (after you revoke it in Slack): repeat (b) with the
old token restored to a scratch path and a scratch broker — or simply confirm in
the Slack admin that the old token shows as revoked. Do **not** leave the old
token installed anywhere; delete the `.bak` once (b) and (c) pass:
```bash
shred -u /home/reviewer/.observer-term/slack.token.bak-* 2>/dev/null; \
ls /home/reviewer/.observer-term/slack.token.bak-* 2>/dev/null || echo "backups removed"
```

## If the verification fails

- **`slack_enabled: False`** — the file is empty, unreadable, or the broker did
  not restart. Check `ls -l`, then confirm the broker's start time is after your
  edit: `pgrep -x nostromo-broker` and `ps -o lstart= -p <pid>`.
- **`invalid_auth`** — wrong token, or a trailing newline/space issue in a file
  the broker could not trim (it trims, so suspect a wrong value first). Re-paste.
- **`not_in_channel`** — the bot is not a member. Invite it to the four fleet
  channels (`#nostromo-fleet-{inform,ask,plan}`, `#nostromo-bus`) per
  `broker/SLACK.md`, then re-verify.
- **Slack works but operator replies stop being recognised** — that is the
  allowlist, not the token: runbook [11](11-operator-slack-id-and-scope.md).
- **You rotated and cannot restart the broker right now** — Slack keeps working on
  the old in-memory token until the restart. That is a window where the file and
  the running process disagree; note it and restart at the next quiet point.

## Rehearsal (S7.7)

On the spare ship: record `slack_enabled` and a successful `/slack/raw` read,
install a deliberately wrong token, restart, and confirm `/slack/raw` returns
`invalid_auth` while `slack_enabled` still reads `True` (proving why (a) alone is
not sufficient). Restore the good token. Record both observations in the README
table.
