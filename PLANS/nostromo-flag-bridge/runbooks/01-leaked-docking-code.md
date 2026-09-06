# 01 — Leaked Docking Code

**A Docking Code IS the credential.** Anyone holding it can pair a console to the
ship until it binds to someone else, expires, or you revoke it. Treat a leak as
live until the verification below passes.

## Trigger

Any of:

- A `nk1…` string appears in a Slack channel, a Claude transcript, a terminal
  scrollback you shared, a screenshot, a log, a pasted diff, or a file.
- `bin/nostromo-dock.sh mint` was run with stdout redirected (the CLI refuses
  this, but a code minted from the XO DOCKING panel can still be copied away).
- The pairing list shows a `kid` you did not mint, or a `bound_client` you do not
  recognise (that is runbook [09](09-unexpected-new-console-paired.md) as well).

## Preconditions

You are in an **interactive terminal** on the ship's login (the dock CLI refuses
otherwise — see the README). The broker is up.

## Steps

**1. See what the leaked code is now** — unbound (still dangerous to everyone) or
already bound (a specific console holds a live credential).

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh list
```

Agent-safe equivalent (same data, no secret in the response):
[Operational commands omitted from the review edition.]

You get `codes[]` with `kid`, `scope`, `label`, `unbound_until`, `bound_client`,
`minted_via`, and `clients[]` with `client_id`, `scope`, `label`, `expires_at`,
`last_seen`, `last_ip`, `revoked`, `control_window_until`
(`broker/src/routes.rs::pairing_list`). Find the leaked code's `kid`. The code
itself is **not** in this output by design — match on `label`, `minted_via` and
mint time.

**2. Revoke it.** Revoking the *code* also revokes the client bound to it
(`DELETE /pairing/keys/:kid`).

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh revoke --code <kid>
```

If it had already bound and you want the console gone specifically:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh revoke <client_id>
# prints: revoked console <client_id> (its live sockets close within ~1 s)
```

Agent-safe equivalents:
[Operational commands omitted from the review edition.]

**3. Close the control window if the leaked code had `control` or `xo` scope**,
so that even a console you have not yet revoked degrades to read-only:

OPERATOR-ONLY:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh allow-control off
# prints: control window CLOSED (paired consoles degrade to view)
```

**4. Re-mint for the legitimate console** (a new code, new credential):

OPERATOR-ONLY — this prints a live secret, so it must be a real terminal you
control, and the value goes straight into the console's DOCK form:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh mint --scope control --label "flag@reviewnode"
```

**5. Re-dock the console.** In the browser at `https://<console>:8930`, DOCK →
paste the code → **VERIFY** (this decodes locally and shows the endpoint and the
five-word fingerprint phrase — nothing has been sent yet) → compare the phrase
with the ship's, then **DOCK**.

The ship's phrase, for the eyeball match:
[Operational commands omitted from the review edition.]

**6. Re-open the control window** if you closed it in step 3:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh allow-control on 12
```

## Verify (the output has to prove it)

**a. The code is gone from the ship's store.**
[Operational commands omitted from the review edition.]
Pass = the leaked `kid` is absent from `codes`, and any client that was bound to
it appears with `True` for revoked (or is absent).

**b. The old code no longer pairs.** This is the "confirm it 401s" step. Pairing
runs through the **bridge**, which refreshes its console peer cache from
`GET /pairing/clients/active` **once a second** and is fail-closed after 30 s
(`bridge/src/fanout.rs:448-458`, `bridge/src/main.rs:75-79`), so wait ~2 s, then
attempt to dock with the OLD code from the console UI. Expected outcomes
(`broker/src/routes.rs::pairing_consume`):

| What you revoked | Ship answers | The console shows |
|---|---|---|
| A bound client | `401 {"ok":false,"error":"revoked"}` | dock fails, `502` with `revoked` |
| An unbound code | `410 {"ok":false,"error":"cred-expired"}` | dock fails, `502` with `cred-expired` |
| Nothing (code still live) | `200` + `first_bind` | **the dock succeeds — the revoke did not land** |

**c. The revoke is in the audit log**, and no code ever was:
```bash
grep -c '"kind":"pairing_revoke"' /home/reviewer/.observer-term/audit-$(date +%F).jsonl
grep -c nk1 /home/reviewer/.observer-term/audit-*.jsonl   # must be 0
```

**d. The legitimate console is back**, from the console host:
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys; print([(s.get("label"), s.get("health")) for s in json.load(sys.stdin)["ships"]])'
```
(`/tmp/flagjar` is a cookie jar from a `POST /login`; see runbook
[10](10-console-down.md) for the login one-liner that never prints the password.)

## If the verification fails

- **The `kid` is still in `codes`** — the DELETE did not reach the broker. Check
  it is running (`curl -s http://127.0.0.1:8912/healthz`) and that you used the
  **broker bearer** (`token`), not `mint.token`: revoke and list are bearer
  routes, mint / control-window / rotate-identity are mint-token routes
  (`bin/nostromo-dock.sh:163-181`).
- **The old code still pairs after ~5 s** — the bridge is serving a stale peer
  cache or is pointed at a different broker. Restart the bridge only (it never
  touches the broker): `/home/reviewer/src/cso-w1/bridge/startup.sh`, then
  repeat verification (b).
- **You cannot identify which `kid` leaked** — revoke them all and re-mint one.
  A code is cheap; an unaccounted live credential is not.
- **The code leaked with `xo` scope** — also assume the XO pane could have been
  typed into. Read
  `/home/reviewer/.observer-term/audit-$(date +%F).jsonl` for
  `"kind":"send_input"` rows whose `caller_addr` is a console, and treat anything
  you did not authorise as an incident.

## Rehearsal (S7.7)

On the spare ship: mint a `view` code, list it, revoke it by `kid`, attempt a
dock with it from the console, and record that the ship answered `410
cred-expired` (or `401 revoked` if it had bound). Record the date, the ship, and
the observed status code in the README table.
