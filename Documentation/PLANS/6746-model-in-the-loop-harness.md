# PLAN — Model-in-the-loop UX verification harness (ExampleOrg/sampleproject issue #6746)

> **Status: ✅ COMPLETE** (2026-08-28). Every Definition-of-Done deliverable is
> merged to `origin/main` of **ExampleOrg/sampleproject**, the tracking issue is closed,
> and the fleet is stood down awaiting the next plan.
>
> **Why this file exists.** The live `MASTER_PLAN.md` at the repo root is
> **gitignored** (per-operator, `.gitignore` line 49), so a freshly-cloned
> NOSTROMO instance gets *no plan* from git. This is the **tracked, shareable
> copy** — the handoff package a second NOSTROMO instance needs to understand,
> reproduce, run, or continue this plan. To adopt it, copy the §6 wrapper into
> your own `MASTER_PLAN.md`.

---

## 0 · TL;DR for a fresh NOSTROMO instance

- **What it is:** a model-in-the-loop UX *verification harness* for the
  ExampleOrg/sampleproject Flutter apps (`frontend` + `chat`). A driving model (Claude
  Code, over MCP) can `find`/`tap`/`enter`/`screenshot`/`readFeed` against the
  **real native app** and read a debug-gated **observability truth-feed** to
  assert what actually happened — instead of paying tens-to-hundreds of K tokens
  per step to Chrome-MCP snapshots.
- **Current state:** DONE. All parts (A1/A2/A3/A4 + Part B + drive-coverage +
  Linux-compat + docs) merged; issue **#6746 CLOSED**. See §2 for the PR ledger.
- **The authoritative spec lives in ExampleOrg/sampleproject and is committed** (so any
  clone gets it on `git pull`): `gh issue view 6746` + the in-tree companion
  `Documentation/verification/modules/00-reference/model-in-the-loop-harness.md`.
- **To kick it off on a clean machine:** §5. In one breath —
  `git clone` the controller repo → `./setup.sh` → `./startup.sh` (spawn workers
  + controller) → copy §6 into `MASTER_PLAN.md` → in the controller Claude:
  `/orchestrate` + `/loop 10m /tick` (+ optional `/super-orchestrate`).
- **Verification runs on Linux x86_64** (operator directive 2026-08-28) — macOS
  is a secondary note. The core is platform-agnostic; the Linux-specific pieces
  all landed (§1, §4).

---

## 1 · What was built (the deliverable)

The harness is driven via **DTD + the Dart SDK `dart mcp-server` + `flutter_driver`**,
targeting widgets by **`ByValueKey`** on native (`flutter_driver` cannot find by
identifier) / the flt-semantics identifier on web. **Everything is gated behind
`kHaosTestBridge`** — dead-code-eliminated in release, so it never ships.

| Part | What it is | Where it lives (ExampleOrg/sampleproject, on `origin/main`) |
|---|---|---|
| **A1** | Frontend native-drive parity — `ByValueKey` handles on post-login surfaces | `frontend/lib/**` |
| **A2** | Portable `.mcp.json` — parameterized `dart` + `FLUTTER_ROOT` (no hardcoded macOS paths) | `frontend/.mcp.json`, `chat/.mcp.json`, root `.mcp.json` |
| **A3** | Model-callable command surface — `find/tap/enter/control/screenshot/semantics/widgetTree/readFeed/waitFor` via the driver `requestData` seam | `packages/haos_core/lib/src/testing/{test_bridge,test_gate,test_semantics,bridge_signals}.dart` |
| **A4** | macOS `integration_test` screenshot channel (`screencapture` fallback) | frontend/chat `integration_test` + macOS runner |
| **Part B** | Native observability **truth-feed** — debug-gated broadcast stream + bounded ring + `readFeed(since)`, native (not `window`-only) | `packages/haos_core/lib/src/testing/{haos_feed,feed_tail,feed_tail_io,feed_tail_stub,request_counter}.dart` |
| **Linux-compat (a)** | `chat/linux/` GTK desktop runner (drive chat natively via `-d linux`) | `chat/linux/**` |
| **Linux-compat (b)** | `Platform.isLinux` screenshot branch (`import`/`scrot`/`grim`) + headless `RenderRepaintBoundary` default | frontend/chat `test_driver` |
| **Linux-compat (c)** | Linux-PRIMARY harness docs (`-d linux` default; macOS secondary) | `frontend/NATIVE_BRIDGE.md`, `chat/NATIVE_BRIDGE.md`, launch-sequence HTML |

**The truth-feed is metadata-only** — enum names / coarse booleans / ids / error
codes; **no PII, tokens, or secrets** — emitted at the network tap points
(`packages/haos_core/lib/src/api/api_client.dart` and `chat/lib/core/net/haos_http.dart`).

---

## 2 · Completion state — PR ledger (all merged 2026-08-28)

| Part | PR | Branch |
|---|---|---|
| A1 (Part A / native-drive parity) | #6750 | `PR/frontend-native-drive-parity` |
| Spec/companion doc | #6749 | `docs/mitl-harness-spec` |
| A2 portable `.mcp.json` | #6752 | `PR/6746-a2-portable-mcp-json` |
| Part B native truth-feed | #6755 | `PR/native-observability-truth-feed` |
| A3 command surface + readFeed | #6762 | `PR/harness-command-surface` |
| A4 macOS screenshot channel | #6757 | `PR/6746-a4-macos-screenshot` |
| Linux-compat (a) chat/linux runner | #6766 | `PR/chat-linux-desktop-target` |
| Linux-compat (b) Linux screenshot + recipes | #6765 | `PR/6746-linux-harness-screenshot` |
| Harness-docs launch-sequence HTML | #6764 | `PR/6746-harness-docs-launch-sequence` |
| chat drive-coverage | #6753 | `PR/chat-postlogin-drive-handles` |
| chat drive-coverage 2 | #6759 | `PR/chat-drive-coverage-2` |
| frontend drive-coverage | #6754, #6756 | `PR/drive-coverage-post-login-a`, `…-screens` |
| frontend drive-coverage (deep) | #6761, #6763 | `PR/drive-coverage-post-login-a-deep`, `…-deep2` |

**Tracking issue #6746 → CLOSED** (final DoD step, done at handoff).
Two security defects were caught by the gatekeeper's adversarial review and
fixed *before* landing: a no-auth capability-token path leak into the debug feed
(fixed in the Part-B/A4 review chain), and an unguarded `Process.run` that broke
the "never fails the run" invariant. A CORS nit is tracked separately as **#6758**.

---

## 3 · The authoritative spec (committed in ExampleOrg/sampleproject — pull it)

A second instance does **not** rely on this file for the harness internals — the
source of truth is committed in the sampleproject repo and reaches every clone via
`git pull`:

- `gh issue view 6746 --repo ExampleOrg/sampleproject` — the full requirement.
- `Documentation/verification/modules/00-reference/model-in-the-loop-harness.md` — the in-tree companion spec (how the harness is driven, verb-by-verb).
- `frontend/NATIVE_BRIDGE.md` + `chat/NATIVE_BRIDGE.md` — Linux-primary per-app driving guides.
- `Documentation/verification/modules/verification-launch-sequence.html` — the launch-sequence walkthrough with a detailed "Test Harness — as built" section.

---

## 4 · Run environment (this fleet — and what a new one needs)

**Multi-instance model.** Several NOSTROMO stacks can run on one host; the only
shared resource is TCP ports. `./setup.sh` derives a **session index N (1–9)**
from the login name and writes a gitignored repo-root `.env` tagging every port's
last digit with N:

| service | family | this fleet (session 4, `operator4`) |
|---|---|---|
| observerd | `878N` | `127.0.0.1:8784` |
| broker | `891N` | `127.0.0.1:8914` |
| bridge | `892N` | `127.0.0.1:8924` |

Runtime dirs isolate automatically across different UNIX users (`$HOME` differs:
`~/.observer-term`, `~/.observer`).

**This fleet's clones** (each a separate ExampleOrg/sampleproject clone, one worker pane
each): `~/src/sampleproject` (frontend drive-cov 1st), `sampleproject2` (frontend
drive-cov 2nd), `sampleproject3` (chat lane + chat/linux), `sampleproject4`
(gatekeeper — adversarial review + `scripts/ship-merge.sh` squash-merge),
`sampleproject5` (Part B + A3), `sampleproject6` (A2 + A4 + docs + Linux screenshot).
A fresh instance can use any clone layout; the roles above are just how this run
was split.

**Linux x86_64 build box — apt deps beyond the base Flutter toolchain** (found
by the Linux build worker to get a green `flutter build linux`): **`libsecret-1-dev`**
(flutter_secure_storage), **`libwebkit2gtk-4.1-dev`** (webview), **`liblzma-dev`**
— plus the usual `clang cmake ninja-build pkg-config libgtk-3-dev`.

**Keychain/build-mode gate** (from CLAUDE.md doctrine, honored by the apps):
secure storage uses the OS keychain **only in `kReleaseMode`**; debug/profile/test
default to in-memory storage so a keychain modal can't block headless integration
tests.

---

## 5 · How to kick this plan off from a clean machine

```
# 1. Clone the controller stack (this repo) and configure ports for your session
git clone https://service.invalid/reference
cd nostromo-observer
./setup.sh                       # derives session N from your login → writes .env

# 2. (observerd only) install hooks with the session env sourced
( set -a; . ./.env; set +a; cd backend && cargo run -- install-hooks )

# 3. Clone the work repo(s) you will drive (one per worker pane)
#    git clone https://service.invalid/reference ~/src/sampleproject   (etc.)

# 4. Seed the plan: copy §6 of THIS file into MASTER_PLAN.md
cp MASTER_PLAN.example.md MASTER_PLAN.md   # then replace its body with §6 below
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md

# 5. Launch the stack (bounces broker, opens term windows)
./startup.sh                     # or ./term/startup.sh
#    In a term window: click "Spawn worker" (pick each sampleproject clone) and
#    "Spawn controller" (spawns claude in THIS repo, MCP auto-wired).

# 6. In the controller's Claude session:
/orchestrate                     # start the reactive tick loop
/loop 10m /tick                  # 10-min cadence
/super-orchestrate               # optional: hourly deep pass
/loop 1h /super-tick
```

Linux vs macOS: on Linux the term uses a GTK runner and `pkill -x nostromo-term`;
app shortcuts are **Ctrl+Shift+<key>** (not ⌘). Everything else is identical.
Because the harness core is platform-agnostic, drive the apps with `-d linux`
(native GTK) as the default; `-d macos` and `-d chrome` remain available.

---

## 6 · MASTER_PLAN wrapper (promote this into `MASTER_PLAN.md`)

```
# MASTER_PLAN — complete the model-in-the-loop UX harness (issue #6746)

## §1 · ACTIVE PROGRAM
Complete the model-in-the-loop UX verification harness — GitHub issue #6746
(ExampleOrg/sampleproject). Authoritative spec: `gh issue view 6746` + the in-tree
companion Documentation/verification/modules/00-reference/model-in-the-loop-harness.md.

Definition of Done (STOP oracle): #6746's parts (A2, A3, A4, Part B) all merged
to origin/main AND the LINUX-COMPAT deliverable landed (all verification runs on
a Linux x86_64 box — a macOS-only harness is NOT done), then the issue is closed.

Remaining deliverables (each a worker PR):
- A2 · portable .mcp.json (frontend + chat; drop hardcoded macOS paths).
- A4 · macOS integration_test screenshot channel (screencapture fallback).
- A3 · model-callable command surface (find/tap/enter/control/screenshot/
  semantics/widgetTree/readFeed/waitFor); find→ByValueKey native / flt-semantics
  id web. Depends on Part B's readFeed.
- Part B · native observability truth-feed (debug-gated broadcast + bounded ring
  + readFeed(since); native, not window-only; metadata-only tap points).
- LINUX-COMPAT: (a) chat/linux GTK runner; (b) Platform.isLinux screenshot branch
  + headless RenderRepaintBoundary default; (c) Linux-PRIMARY harness docs.

Guardrails (every worker):
- Everything behind kHaosTestBridge (dead-code-eliminated in release).
- No AI-attribution / Co-Authored-By / robot-emoji trailers in commits (§12).
- Never modify e2e/ Playwright (§13).
- Truth-feed metadata-only: enum names / booleans / ids / codes — no PII/tokens/secrets.
- Each PR references #6746 + its part; land green before stacking; verify from git.
- Every path in a worker injection is ABSOLUTE.

Machine STOP oracle: PLAN_STATE=COMPLETE when
`gh issue view 6746 --repo ExampleOrg/sampleproject --json state -q .state` == CLOSED,
OR all of A2/A3/A4/Part-B merged. Then stop and await a new plan.
```

---

## 7 · Guardrails (carry these into any continuation)

- **`kHaosTestBridge` gate** on all harness code — never ships in release.
- **No AI-attribution trailers** in ExampleOrg/sampleproject commits (CLAUDE.md §12).
  *(The controller repo — this repo — does use `Co-authored-by:` trailers; that
  rule is sampleproject-specific.)*
- **Never modify `e2e/`** Playwright (CLAUDE.md §13).
- **Truth-feed metadata-only** — no PII, tokens, or secrets.
- **Absolute paths** in every orchestrator→worker injection (a bare
  `MASTER_PLAN.md` resolves to nothing in a worker clone).
- **Verify from git/`gh`, never from prose** — a merged PR in a shared `main` log
  is not proof of authorship; ground each claim in real state.

---

## 8 · Caveats / known state at handoff

- **`QUICKSTART.md` is macOS-worded** (says "macOS", broker default `:8910`). The
  Linux path + multi-instance port scheme is in `CLAUDE.md` and §4–5 here. A
  follow-up to make QUICKSTART Linux-primary is *not* done (out of #6746 scope).
- **This fleet's 6 clones are parked on their (merged) PR branches**, 4–14 commits
  behind `origin/main` — working trees are **clean** and every branch maps to a
  merged PR (nothing uncommitted/unpushed). A new instance's clones are unaffected;
  to ready this fleet, each worker just needs `git checkout main && git pull --ff-only`.
- **Optional follow-ups offered, not done:** (1) sweep the ~22 module UX-test-plan
  docs + macOS-worded testing doctrine to Linux-primary; (2) CORS nit #6758
  (x-correlation-id in the Restricted-CORS allowlist).
