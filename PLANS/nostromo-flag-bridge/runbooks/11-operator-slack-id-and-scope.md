# 11 — Adding or removing an operator's Slack id and scope

The allowlist is what turns a Slack message into **operator authority**. A
message carrying a `bot_id` is never the operator, whatever it says; a `user`
message is the operator only if its user id is in this ship's allowlist
(`broker/src/slack.rs::author_kind`). One entry per person, per ship — a teammate
can be an operator on chosen ships only.

## The file

`/home/reviewer/.observer-term/slack-operators.json`, read by
`load_operators` (`broker/src/slack.rs:42-56`). Both shapes are accepted:

```json
{ "operators": [ { "user": "review-actor-2", "scopes": ["answer", "plan"] } ] }
```
```json
[ { "user": "review-actor-2", "scopes": ["answer"] } ]
```

`scopes` are `answer` and/or `plan`. A missing or unparseable file yields an
**empty allowlist** — no operators, silently: Slack classification must never
fail a tick, so a typo does not raise an error, it just means nobody is an
operator any more. That is the failure mode to test for below.

**🚨 Two facts that bite:**

1. **The allowlist is read once, at broker startup** (`Slack::load` from
   `AppState::new`, `broker/src/state.rs:135`). Editing the file changes nothing
   until the broker restarts.
2. **Nothing writes this file for you.** `setup.sh`'s comment says
   `NOSTROMO_SLACK_OPERATORS` is "written into
   `~/.observer-term/slack-operators.json`", but no code in the tree does that —
   the variable is documented in `.env` and read by nothing that materialises the
   file. **Write it by hand** (below), and keep `.env` in step so a future
   automation agrees with reality.

**Live example of the failure mode (reviewnode, login `operator2`, 2026-09-06):**
`/home/reviewer/.observer-term/slack-operators.json` **does not exist**, so this
ship's allowlist is empty and the broker stamps `is_operator=False` on **every**
Slack message — including the operator's own:

```
user review-actor-4  is_operator=False  (2 msgs)
user review-actor-5    is_operator=False  (93 msgs)
user UQTRCSXA7    is_operator=False  (4 msgs)
```

Nothing errors, nothing warns; operator replies simply never count. That is what
"a missing file yields an empty allowlist, never an error" looks like from the
outside, and it is why verification (c) below is the check that matters.

## Trigger

- A teammate becomes an operator on one or more ships.
- Someone leaves, or must lose `plan` authority.
- Operator replies stopped being recognised (that is usually this file).

## Steps

**1. Get the person's Slack USER id** (`U…`, not a display name). OPERATOR-ONLY,
either from the Slack profile ("Copy member ID"), or by reading the `user` field
of a message they posted. `GET /slack/raw` returns
`{channel, latest_ts, messages:[{author_kind, bot_id, is_operator, text, ts, user}]}`
— the broker has already classified each author, so this shows you both the id and
how the ship currently sees it:
[Operational commands omitted from the review edition.]
A row with a `bot_id` is a bot — `author_kind` will not be an operator class and
`is_operator` is `false`, whatever the text says. Never add a bot id.

**2. Write the file** (per ship you want them on):
```bash
cp -p /home/reviewer/.observer-term/slack-operators.json \
      /home/reviewer/.observer-term/slack-operators.json.bak-$(date +%F-%H%M) 2>/dev/null
cat > /home/reviewer/.observer-term/slack-operators.json <<'JSON'
{
  "operators": [
    { "user": "review-actor-2", "scopes": ["answer", "plan"] },
    { "user": "review-actor-3", "scopes": ["answer"] }
  ]
}
JSON
chmod 600 /home/reviewer/.observer-term/slack-operators.json
python3 -m json.tool /home/reviewer/.observer-term/slack-operators.json
```
**Validate the JSON before restarting** (the `json.tool` line above) — an
unparseable file silently means "no operators".

**To remove someone**, delete their object and keep the rest. Do not leave an
empty `operators: []` unless you really mean "nobody is an operator on this
ship".

**3. Keep `.env` consistent** (documentation of intent, and what a future
automation would read):
```bash
grep -n 'NOSTROMO_SLACK_OPERATORS' /home/reviewer/src/cso-w1/.env
# NOSTROMO_SLACK_OPERATORS=review-actor-2,review-actor-3
```

**4. Restart the broker at a quiet point** so it re-reads the file:
```bash
/home/reviewer/src/cso-w1/broker/startup.sh
```

**5. Repeat per ship.** Scope is per ship by design — that is how a teammate gets
rights on some ships and not others.

## Verify (the output has to prove it)

**a. The file parses and holds who you think:**
```bash
python3 -c 'import json;d=json.load(open("/home/reviewer/.observer-term/slack-operators.json"));
ops=d["operators"] if isinstance(d,dict) else d;
print([(o["user"], o.get("scopes",[])) for o in ops])'
```
Pass = exactly the people and scopes you intend. A `KeyError`/`JSONDecodeError`
here is the same condition the broker would silently treat as "no operators" —
fix it before restarting.

**b. The broker restarted after the edit** (otherwise the change is not live):
```bash
ls -l --time-style=+%F\ %H:%M /home/reviewer/.observer-term/slack-operators.json
ps -o lstart= -p "$(pgrep -x nostromo-broker | head -1)"
```
Pass = the process start time is **after** the file's mtime.

**c. The broker classifies that person as the operator.** This is the decisive,
mechanical check and it needs no question: `/slack/raw` stamps `is_operator` on
every message using **this ship's allowlist**, so read back any message they have
already posted:
[Operational commands omitted from the review edition.]
Pass = the person's `U…` id appears with `is_operator: True`. Anyone you removed
must appear with `False` (or not at all). If they show `False` after a restart,
the id in the file does not match the id Slack sends.

**d. End-to-end (optional, OPERATOR-ONLY):** have them answer an open question in
`#nostromo-fleet-ask`, then check the ship recorded their provenance:
[Operational commands omitted from the review edition.]
Pass = the question's `status` is `answered` (or `acked`) and `by` reads
`slack:<their U… id>`. A question that stays `open` after their reply means the
id is not in the allowlist, or the broker did not restart.

## If the verification fails

- **Nobody is recognised as an operator any more** — the file is unparseable or
  the wrong shape, which yields an empty allowlist with no error. Run (a); fix the
  JSON; restart.
- **The right id is present but replies still do not count** — check the broker
  start time (b). Editing without restarting is the most common cause.
- **A bot's message was treated as an answer** — it cannot be: a `bot_id` author
  is never the operator. If it appears to have happened, the answer came through
  another path (the console, or a human at the pane) — check the question's
  provenance and the ship's audit log.
- **You added the display name instead of the id** — `@reviewer` is not `review-actor-2`.
  Only the `U…` id works.

## Rehearsal (S7.7)

On the spare ship: add an id, restart, confirm (a) and (b); deliberately corrupt
the JSON, restart, and confirm the allowlist silently becomes empty (this is the
failure mode worth having seen once); restore and re-verify. Record it in the
README table.
