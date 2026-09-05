# Independent post-deploy verification — Flag Bridge on reviewnode (2026-09-06)

**Verifier:** w2 (independent oracle — w1 did the deploy; verified from the BOX
directly, not from w1's `flagxo-confinement.md`). **Box:** `reviewnode` (login
`operator2`, same host as the console). **Deploy under test:** console binary
`/usr/local/bin/nostromo-flagbridge` `13,016,744 B`, mtime `2026-09-06 08:22:02`
(root-owned), from `origin/main source-revision-0370` (#300 fleet_plan + #305 confinement).
No secrets are printed below (`FLAGBRIDGE_PASS` / `FLAGBRIDGE_MCP_TOKEN` /
`console.key` / Docking Codes were used only where an authenticated call was
required, read into a shell var and never echoed).

## Deploy SETTLED — yes
- `systemctl is-active nostromo-flagbridge` → `active`; `nostromo-flagxo` → `active`.
- Binary settled: `-rwxr-xr-x 1 root root 13016744 2026-09-06 08:22:02 /usr/local/bin/nostromo-flagbridge`.
- Port: `LISTEN 127.0.0.1:8930` (loopback console).
- NOTE (not a blocker): a concurrent `cargo test --release --manifest-path flagbridge/Cargo.toml fleet_plan`
  was running in a worker clone. It is a TEST build in a clone — it does NOT touch the installed
  `/usr/local/bin` binary or the running units, which serve the settled deploy. The `/tmp/nostromo-cargo.lock`
  flock file is 0-byte (idle). The deploy itself is settled.

---

## HALF 1 — Console served surface — **PASS**
Independent evidence:
- `curl -sk https://127.0.0.1:8930/healthz` → `ok` (HTTP 200).
- `GET /` → **HTTP 303**, `Location: /login` — the real auth gate, NOT a stub.
- `GET /login` → **HTTP 200**, 1375 B, `<title>NOSTROMO Flag Bridge — Login</title>` with a real
  login form (`NOSTROMO` / `FLAG BRIDGE` / `password` / `login`). This is the REAL console app behind its
  login gate, not a placeholder.
- Real app assets served 200: `/assets/app.js`, `/assets/dock.mjs`, `/assets/questions.mjs`,
  `/assets/nk1.mjs`, `/assets/ranking.mjs` all **200** (the actual console JS modules). (`/assets/style.css`
  → 404 — the login page inlines its styles; cosmetic, not a served-surface stub.)
- fleet_plan/FLEET_STATE served endpoint: `/api/fleet` → **401** (auth-gated, not unauthenticated-readable).
  #300 behaviour confirmed instead via the `fleet_plan` MCP tool (Half 2): **`loaded: false`** — the shipped
  observe-only FLEET_PLAN template reports NOT-loaded, never a false `loaded: true`.

**Verdict: PASS** — the served surface is the real console app (login shell + real JS modules), healthz ok,
and #300's observe-only template correctly reports `loaded:false`.

---

## HALF 2 — Flag XO over /mcp — **PASS**
Independent evidence:
- Loopback TLS chain verifies:
  `openssl s_client -connect 127.0.0.1:8930 -servername 127.0.0.1 -CAfile <cert>` →
  **`Verify return code: 0 (ok)`** (subject `CN = nostromo-flag`, issuer `CN = nostromo-flag-ca`).
- `journalctl -u nostromo-flagxo`: the deploy restart (Sep 06 08:22:04, PID 2261469) logs a clean
  **`Flag XO driver starting (login flagxo) cwd="/home/reviewer/nostromo-flag" flag_id="flagxo-reviewnode"`**;
  a full-journal grep shows **no MCP/TLS error lines**.
- Live authenticated verb via `/mcp` (MCP streamable-HTTP: `initialize` → `notifications/initialized` →
  `tools/call name=verb`) on the CURRENT binary →
  **`{"content":[{"type":"text","text":"{\"refused\":\"fleet-gate-not-passed\"}"}],"isError":false}`**
  — G-8: every verb is refused `fleet-gate-not-passed` (no ships docked). (Historical `"kind":"verb_refused"`
  records also exist in `hub-audit`, ts 2026-09-05 — pre-deploy; the live call is the current-binary proof.)
- Bonus (#300): `tools/call name=fleet_plan` → **`"loaded":false`**.

**Verdict: PASS** — TLS chain trusted, clean driver start, and the verb gate is live-enforced.

---

## HALF 3 — Confinement (#305) code-enforced LIVE — **PASS**
Independent evidence:
- The running flagxo `claude` child (PID 2261485, from the 08:22 deploy session) argv:
  `claude -p --input-format stream-json --output-format stream-json --verbose --dangerously-skip-permissions
  --disallowedTools Bash,WebFetch,WebSearch` — the **`--disallowedTools Bash,WebFetch,WebSearch`** flag is
  present on the LIVE process (not just documented).
- §8.5(a): `sudo -u flagxo curl -sk -X POST https://127.0.0.1:8930/api/questions/TEST-q1/answer` → **HTTP 401**
  — the `flagxo` login cannot reach the console's human input route (the AI never types).

**Verdict: PASS** — tool-confinement is on the live claude child and the human-input route rejects flagxo.

---

## GAPS / notes for w1
- **None material.** All three halves pass on the current deploy.
- Minor/cosmetic: `/assets/style.css` 404 (login styles are inlined) — no functional impact; the real app
  JS modules serve. Worth a one-line check that the post-login app's stylesheet path resolves.
- The pre-deploy `verb_refused` audit rows (2026-09-05) are stale relative to the 2026-09-06 08:22 deploy;
  the LIVE `verb()` call confirms the current binary still refuses — no action needed, just noted so a future
  reader doesn't treat the old timestamps as current evidence.
- File perms sanity (checked, never catted): `console.key` 0600, `env` 0600 (secrets); `console.crt` /
  `console-ca.crt` / `flagbridge-cert.pem` 0644 (public); `audit/` 0700.
