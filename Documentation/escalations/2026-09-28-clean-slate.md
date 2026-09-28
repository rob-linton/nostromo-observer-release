# Escalation backlog clean slate — 2026-09-28

On 2026-09-28 the operator ruled at the terminal (`/blockers`):

1. **CLOSE-OR-BLOCK holds new dispatch.** No new block of work goes to a lane while an aged
   escalation or an uncorroborated green claim is open (q-harness-vs-plan, option c).
2. **One-time clean slate for the backlog filed before that ruling.** Old escalations are closed
   with written reasons and old unchecked green claims are waived; from then on the hold applies
   strictly to anything new.

Non-critical escalations were stood down with that reason. The escalation-aging gate accepts no
decision close (stand-down or operator-gated) on a **critical**, so each critical from the backlog
is listed here with its actual status. Each one is closed against the PR that adds this file,
and the close states which of the categories below applies. None of these closes claims more
than this table says.

## Fixed in the PR that adds this file

| Escalation | What changed |
|---|---|
| `panel3a3d:C0` | escalation-aging: a later instance that is itself closed no longer absorbs an earlier open row, and the strictest severity in an open streak sets the age threshold. A critical re-filed as minor and then stood down now still ages (selftest arms C3A-RED, C3A-RED-2, C3A-CONTROL; both RED arms fail on the previous code). |
| `t1705:guard-bounce-left-broker-dead` | `bin/nostromo-broker-restart-nobuild.sh` now requires a new pid that differs from the old one, then checks the same pid is still alive and answering 3 s later, before it reports success. |

## Condition has ended (checked 2026-09-28 11:35–12:10: broker answers /healthz, all six lanes connected)

| Escalation | Event |
|---|---|
| `tick2249:box-crash-2051` | whole-box crash and reboot, 2026-09-24 |
| `outage-20260924-1449-1558` | 69 min with no loop fire (loop-turn modal) |
| `outage-20260924-1605-1747` | 102 min with no loop fire (loop-turn modal) |
| `outside-guard:resume-failed-1790306116` | controller stopped on a usage limit, 2026-09-25 |
| `outage-20260925-1252-1338` | whole-fleet session-limit stop |
| `tick0935:xo-context-blackout` | controller stop 07:35–09:21, 2026-09-26 |
| `t1705:broker-down` | broker absent ~4–6 min, 2026-09-26 |
| `t1831:session-limit-cap-kill` | three lane turns ended on the session limit, 2026-09-26 |
| `panelwf63a9:C0-train-lock-starvation` | a 2026-09-24 build train starved behind lane jobs |
| `panelf27e:C0` | two runners for one build train, 2026-09-25. The missing already-ran check in the build-train owner script (which lives outside this repo) is carried as an open work item for the lane that owns it. |
| `xo0928:zero-budget-stall` | the XO answered ~20 loop fires with no-ops on a `total_tokens` reading of 0 and told the operator to restart. Real work resumed at 10:55 on 2026-09-28; the rule that the reading is not context exhaustion is in CLAUDE.md (#938). |

## Answered by the operator's 2026-09-28 rulings, or superseded by later work

| Escalation | Status |
|---|---|
| `panel7a83:K0-close-or-block-forces-nothing`, `panel2ff8:C0`, `panel3a3d:C1` | ruling 1 makes CLOSE-OR-BLOCK hold new dispatch |
| `panelf27e:C1`, `panelf27e:K2`, `panel3a3d:K1` | the backlog these describe is cleared by ruling 2; the harness-versus-plan question they raise is answered by ruling 1 |
| `panelf59e:C0-the-two-gaps-are-real-69-and-102-min-both-we` | the two gaps are filed as the critical outages above |
| `panel7a83:C0-p1-rulings-asked-after-merge` | the remaining P1 rulings are open operator questions; the operator was asked at the terminal on 2026-09-28 |
| `panel2e68:C1` | the operator was reached at the terminal on 2026-09-28; setting up Slack stays an open operator question |
| `panela433:K0` | a lane was dispatched to the critical-path pack work on 2026-09-25 |
| `panele21a:C0` | the floor runs from every loop fire in the current tick skill |
| `panelwf63a9:C6-summary-open-questions-empty` | the mission summary is built by `bin/nostromo-summary-build.py`, which lists the open questions |
| `panelwf63a9:K0-critical-supersede-downgrade` | escalation-aging refuses a supersede into a lower severity (SUPERSEDE_SEVERITY_RULES_SINCE) |
| `wf41_crit:c1-ledger-partial-flipped-as-shipped` | plan-ledger ticks are graded against merged PRs' own gap checks |
| `tick2250:sd-verifier-root-sudo` | no change was made by that command; the underlying risk (passwordless sudo for the dev login) stays open as operator question q-dev-passwordless-sudo |
