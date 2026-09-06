# 10 — Console down, or degraded

The console is a **viewer and a driver, not a dependency**. Every ship runs
without it. Fix it calmly, in the right order, and do not restart things that are
working.

Two different failures live here, and the second is the dangerous one:

- **Down** — the console is unreachable. Obvious, and nothing on the ships is
  affected. Start at "Recovery order" below.
- **Degraded** — the console is up, the page is green, and it is **lying about a
  ship**: reporting `online` while it has not heard from that ship in half an
  hour, and hiding that ship's open questions. Start at the next section.

## Trigger

- **Down:** `https://<console>:8930` is unreachable, returns 502/503, or the fleet
  view is empty when it should not be.
- **Degraded:** a ship's card looks healthy but its content never changes; the
  fleet "looks quiet" for longer than it should; a question you know was asked is
  not on any card; a card shows `UNIDENTIFIED · <id6>`; the inbox badge count does
  not match the sum of the cards.

## 🚨 The console is up but cannot see a ship (degraded)

**This happened on 2026-09-06:** the console reported a ship `online` while its
data was **36 minutes stale**, its identity had **never** been read, and a
pending question was silently missing from the fleet view. Nothing was broken in
a way any green indicator could show you. Here is exactly why, and what to check.

### Why a blind ship still reads `online`

Three code facts, each verifiable:

1. **A ship's health is only ever set by the ship itself.** `dock()` sets
   `Health::Online { rtt_ms: 0, path: Direct }` the moment the pairing succeeds
   (`flagbridge/src/server.rs:284-287`), and after that `health` changes **only**
   when an `Ev::Health` event arrives on that ship's stream (`run_ship`). If the
   stream goes quiet, the value **stays `online` indefinitely**. Nothing ages it.
2. **The function that would age it is not on the serve path.** `derive_health`
   (`flagbridge/src/fleet.rs:102`) turns a summary older than 3× the tick cadence
   into `Degraded` — but every call site is inside `mod tests`
   (`flagbridge/src/fleet.rs:329` onward). The card's value comes straight from
   `health_str(&s.health)`.
3. **The failed-poll counter is not read by the browser path.**
   `poll_ship_health` probes each ship every 30 s and increments `failed_polls`
   (`flagbridge/src/server.rs:767-786`), but the only consumer is the **Flag XO's**
   view: `classify_harness` calls a ship DARK after `DARK_POLLS = 3` failures,
   DARK if the summary is older than `DARK_SECS = 2 h` or never seen, and STALE
   past `STALE_SECS = 30 min` (`flagbridge/src/flagxo/mod.rs:25-27, 59-75`).
   **So the Flag XO can correctly call a ship DARK while the browser card still
   says `online`.**

### Why the question disappeared

A ship's card counts only the questions whose `instance_id` matches **that ship's
identity**:

```rust
let iid = s.identity.as_ref().map(|i| i.instance_id.as_str());
inbox.active_sorted().iter().filter(|q| Some(q.instance_id.as_str()) == iid && q.is_open())
```
(`FleetManager::open_questions_for`). When the identity was never read, `iid` is
`None`, the comparison is **never** true, and the card reports
`open_questions: 0` forever.

**The question is not lost** — `GET /api/questions` returns the whole inbox
(`questions_snapshot` → `active_sorted()` + `open_badge`), so it is still in the
FLEET INBOX panel and still answerable. What it is missing from is the **ship
card** and therefore the **NEEDS YOU** ranking group, which is what makes the
fleet look quiet.

### The distinction that matters: "healthy" vs "cannot see"

The sweep's `LIVE · updated 2s ago` badge is the **browser→console** poll only —
`markLinkOk()` fires after a successful `/api/fleet` + `/api/questions` fetch
(`flagbridge/viewer/assets/app.js:1310-1313`). It is a statement about *your
browser reaching the console*, and says **nothing** about whether the console can
reach any ship. A perfectly green `LIVE` badge over a fleet of blind cards is the
expected appearance of this failure.

### Check it (run this whenever the fleet looks quiet)

```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c '
import json, sys
ships = json.load(sys.stdin)["ships"]
print("label".ljust(14) + "health".ljust(10) + "ident".ljust(7)
      + "crew".ljust(6) + "openQ".ljust(6) + "summary_age")
for s in ships:
    age = s.get("summary_age_ms")
    age_txt = "NEVER" if age is None else str(round(age / 60000.0, 1)) + " min"
    flag = ""
    if s.get("health") == "online" and (age is None or age > 30 * 60 * 1000):
        flag += "   <-- ONLINE BUT BLIND"
    if not s.get("identified") or s.get("instance_id") is None:
        flag += "   <-- IDENTITY NEVER READ"
    print(str(s.get("label")).ljust(14) + str(s.get("health")).ljust(10)
          + str(s.get("identified")).ljust(7) + str(s.get("crew")).ljust(6)
          + str(s.get("open_questions")).ljust(6) + age_txt + flag)'
```

Against tonight's fleet that prints, unmistakably:

```
label         health    ident  crew  openQ summary_age
RIPLEY        online    True   2     0     0.1 min
DALLAS        online    False  0     0     36.0 min   <-- ONLINE BUT BLIND   <-- IDENTITY NEVER READ
```

Read it like this:

| What you see | What it means |
|---|---|
| `health=online`, `summary_age` NEVER or > 30 min | The console has not heard from that ship since it docked. **It is blind, not healthy.** |
| `ident=False` or `instance_id` null | Identity was never read: the card cannot count that ship's questions, and its drill-in link cannot be built. |
| `crew=0` on a ship you know has panes | The roster never arrived — same dead stream. |
| `openQ=0` on every card, but the inbox badge is non-zero | Questions exist that belong to a ship whose identity is unread. **This is the silently-lost case.** |

Then confirm the inbox mismatch directly:
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/questions \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);
print("open_badge:", d["open_badge"], "| questions in inbox:", len(d["questions"]));
[print("  ", q.get("id"), q.get("status"), "| ship:", q.get("instance_id"), "|", (q.get("question") or "")[:60]) for q in d["questions"]]'
```
Sum the cards' `open_questions` and compare with `open_badge`. **A shortfall is
the bug, not a coincidence** — those questions are unreachable from the wall.

Cross-check against the ship itself (on the ship's box), which is the honest
oracle:
[Operational commands omitted from the review edition.]
If the ship is healthy and has open questions the console is not showing on its
card, the fault is console-side and this section is your runbook.

### Recover

There is **no API to force an identity refresh** — identity is read once at
`dock()` and thereafter only from the stream. The fix is to re-establish the
ship's registration:

```bash
# 1. undock (control/XO scope; drops the registration and aborts its tasks)
curl -sk -b /tmp/flagjar -X DELETE https://127.0.0.1:8930/api/ships/<instance_id_or_endpoint> \
  -w ' [%{http_code}]\n'
```
**If `instance_id` is null on the card**, the ships map is keyed by the value
`dock()` fell back to — the **endpoint string** (`host:port`) — so use that as the
`:id`.

```bash
# 2. re-dock with a FRESH Docking Code (OPERATOR-ONLY on the ship)
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh mint --scope control --label "flag@reviewnode"
```
then DOCK in the browser (paste → VERIFY → DOCK).

**Answer the orphaned question first if it is urgent** — it is still live in the
inbox panel and still answerable there, and it can also be answered from Slack on
the ship. Undocking **drops that ship's questions from the console inbox**
(`undock` calls `inbox.remove_ship`), so answer before you undock, or answer via
Slack afterwards.

### Verify the recovery

```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;
[print(s.get("label"), "| health:", s.get("health"), "| identified:", s.get("identified"),
       "| instance_id:", s.get("instance_id"), "| crew:", s.get("crew"),
       "| openQ:", s.get("open_questions"), "| age_ms:", s.get("summary_age_ms"))
 for s in json.load(sys.stdin)["ships"]]'
```
Pass = `identified: true`, a non-null `instance_id`, `crew` matching the ship's
real pane count, and `summary_age_ms` small and **decreasing on the next poll**.
A `summary_age_ms` that does not move is the same failure again.

### If the recovery fails

- **The re-dock succeeds but identity is still null** — the ship's bridge answered
  the pairing but its `/api/identity` is not reachable. Check on the ship that the
  broker is up and the bridge was started **after** it (`bridge/startup.sh` pokes
  `GET /identity` to make the broker generate the console identity; a bridge that
  started first serves plaintext and a stale view).
- **The card never leaves `UNIDENTIFIED`** — the ship has no callsign
  (`NOSTROMO_CALLSIGN` unset → `callsign: null`) and no summary yet. Fix the
  callsign per runbook [04](04-adding-a-ship.md) and restart that ship's broker.
- **Questions still missing from the card after a clean re-dock** — compare the
  question's `instance_id` with the card's. They must be byte-identical; a
  question raised while the ship was blind carries the id the ship reported, which
  is the correct one.
- **It goes blind again within the hour** — that is a stream/transport fault on
  that ship, not a console bug. Restart the ship's bridge, then re-dock.

> **Standing caveat.** Until the console ages its own health (a `derive_health`
> call on the serve path) and counts questions for a ship whose identity is
> unread, this check is **manual**. Run it whenever the fleet looks quiet, and do
> not read a green card as "seen recently".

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
