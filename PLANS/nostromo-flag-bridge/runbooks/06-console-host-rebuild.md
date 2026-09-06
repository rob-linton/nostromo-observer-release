# 06 — Console host rebuild

From a bare host to a console with every ship re-docked. The build and install
steps are the runbook in `/home/reviewer/src/cso-w1/DEPLOY.md` — this file is
the **rebuild path**: what to preserve, what you cannot preserve, and the
re-docking loop that ends it.

## 🚨 Pre-flight — read this before you restart or rebuild anything

**The console's paired-ship store is memory only.** `FleetManager.ships` is a
`DashMap` (`flagbridge/src/server.rs:209-213`); nothing about a dock is written to
disk. So:

- A **restart** of `nostromo-flagbridge` loses every dock, and there is no file to
  restore. On 2026-09-06 this cost four re-docks in one evening.
- A **rebuild** loses them too — but that is expected, and this runbook plans for
  it.

Confirm the position before you act, so nobody is surprised:
```bash
ls -l /home/reviewer/.nostromo-flag/          # console.crt/key/ca, env, audit/, hub-audit/, FLEET_STATUS.md
                                          # there is NO ship/pairing store here — that is the point
sudo -u flag systemctl is-active nostromo-flagbridge
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;print("docked now:",[s.get("label") for s in json.load(sys.stdin)["ships"]])'
```

**What you lose on restart/rebuild:** every dock, every browser session (the
cookie secret is minted per process). **What you keep:** the console's TLS
identity (`console.crt`/`console.key`/`console-ca.crt` — generated once and
reloaded, `flagbridge/src/tls.rs::load_or_generate_identity`), the audit log, and
`FLEET_STATUS.md`.

**Before you start the rebuild, have one Docking Code per ship ready** — or
schedule the rebuild when you can reach each ship's terminal, because minting is
OPERATOR-ONLY on the ship.

## Trigger

The console host is being reinstalled, replaced, migrated, or has been
compromised (runbook [02](02-stolen-or-lost-console.md) first).

## Steps

**1. Preserve, if the old host is still readable** (all OPERATOR-ONLY, file to
file, never printed):
```bash
sudo install -d -m 0700 /root/flag-rescue
sudo cp -p /home/reviewer/.nostromo-flag/env            /root/flag-rescue/env
sudo cp -p /home/reviewer/.nostromo-flag/console.key    /root/flag-rescue/console.key
sudo cp -p /home/reviewer/.nostromo-flag/console.crt    /root/flag-rescue/console.crt
sudo cp -p /home/reviewer/.nostromo-flag/console-ca.crt /root/flag-rescue/console-ca.crt
sudo cp -rp /home/reviewer/.nostromo-flag/audit         /root/flag-rescue/audit
sudo ls -l /root/flag-rescue
```
Keeping `console.{key,crt}` + `console-ca.crt` means the rebuilt console keeps the
**same TLS identity**, so the Flag XO's `NODE_EXTRA_CA_CERTS` anchor and any
browser exception still apply. Dropping them is also fine — you then re-export the
new CA (DEPLOY.md §6) and the Flag XO needs the new file.

**2. Build and install the console on the new host** — `DEPLOY.md` §0–§4:
prerequisites, `cargo build --release --bin nostromo-flagbridge` under
`flock /tmp/nostromo-cargo.lock`, `sudo install` to
`/usr/local/bin/nostromo-flagbridge`, create the `flag` and `flagxo` logins, write
`/home/reviewer/.nostromo-flag/env`, install and enable
`nostromo-flagbridge.service`.

**3. Restore the identity and env** (if you preserved them in step 1), before the
first start, so no fresh identity is generated:
```bash
sudo install -d -o flag -g flag -m 0700 /home/reviewer/.nostromo-flag
sudo install -o flag -g flag -m 0600 /root/flag-rescue/env            /home/reviewer/.nostromo-flag/env
sudo install -o flag -g flag -m 0600 /root/flag-rescue/console.key    /home/reviewer/.nostromo-flag/console.key
sudo install -o flag -g flag -m 0644 /root/flag-rescue/console.crt    /home/reviewer/.nostromo-flag/console.crt
sudo install -o flag -g flag -m 0644 /root/flag-rescue/console-ca.crt /home/reviewer/.nostromo-flag/console-ca.crt
sudo systemctl start nostromo-flagbridge
```

**4. Verify the daemon before you touch any ship** — `DEPLOY.md` §5 (the
served-bytes proof) and §9 (the live checks):
```bash
curl -sk -o /dev/null -w 'healthz %{http_code}\n' https://127.0.0.1:8930/healthz
openssl s_client -connect 127.0.0.1:8930 </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer
```

**5. Re-dock every ship.** For each ship, OPERATOR-ONLY on that ship's terminal:
```bash
/home/reviewer/src/cso-w1/bin/nostromo-dock.sh mint --scope control --label "flag@<new-host>"
```
then in the console DOCK → paste → **VERIFY** (compare the five-word fingerprint
phrase against the ship's `GET /identity` → `console.fingerprint_phrase`) →
**DOCK**. Repeat per ship, then tick each one off against your fleet list.

Old console credentials from the previous host are still live on every ship —
revoke them now (runbook [02](02-stolen-or-lost-console.md) step 2) unless the old
host is being kept as a second console on purpose.

**6. Re-point the Flag XO** at the console (`DEPLOY.md` §6–§8): if the TLS
identity changed, re-export the CA to the flagxo trust path named in
`/home/reviewer/.nostromo-flagxo.env` (`NODE_EXTRA_CA_CERTS`), then
`sudo systemctl restart nostromo-flagxo`.

## Verify (the output has to prove it)

**a. Every ship is back, none missing:**
```bash
curl -sk -b /tmp/flagjar https://127.0.0.1:8930/api/fleet \
  | python3 -c 'import json,sys;s=json.load(sys.stdin)["ships"];
print(len(s),"ships");
print([(x.get("label"),x.get("health"),x.get("identified")) for x in s])'
```
Pass = the count equals your fleet list, every `health` is `online`, every
`identified` is `true`.

**b. Each ship agrees it is paired to THIS console** (run on each ship):
[Operational commands omitted from the review edition.]
Pass = exactly one non-revoked client, whose `label` names the new console.

**c. The Flag XO can still reach `/mcp`:**
```bash
sudo -u flagxo journalctl -u nostromo-flagxo -n 20 --no-pager | tail -5
```
Pass = a recent `Flag XO driver starting (login flagxo)` and no TLS/`/mcp` errors.
A `UNABLE_TO_VERIFY_LEAF_SIGNATURE` means the trust anchor is the leaf, not the
CA — fix per `DEPLOY.md` §6.

**d. The console's own record of the re-docks:**
```bash
sudo -u flag grep -c '"kind":"pair"' /home/reviewer/.nostromo-flag/audit/audit-$(date +%F).jsonl
```
Pass = one row per ship you docked.

## If the verification fails

- **A ship is missing from `/api/fleet`** — its dock failed. The console returns
  `502` with the ship's reason: `cred-expired` (mint a fresh code),
  `cred-bound-elsewhere` (the code was already consumed by another console —
  mint a new one), or a pin mismatch (the ship's bridge is serving a different
  certificate; restart the bridge after the broker on that ship).
- **The browser refuses the console certificate with no proceed link** — the
  identity you restored is not a CA+leaf chain. Delete
  `/home/reviewer/.nostromo-flag/console.{crt,key}` and `console-ca.crt`, restart the
  console so it generates a fresh chain, and re-export the CA to flagxo
  (`DEPLOY.md` §6).
- **Everything docks but the dock vanishes after a restart** — that is the known
  behaviour at the top of this file, not a fault. Do not go looking for a corrupt
  store; there is no store.

## Rehearsal (S7.7)

On the spare console: stop the service, confirm `/api/fleet` is empty on restart,
re-dock one ship, and record how long the whole loop took per ship (that number is
what makes the "do we restart now?" decision). Record it in the README table.
