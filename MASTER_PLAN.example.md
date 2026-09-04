# Master plan

This file is the orchestrator's source of truth for what every worker is
supposed to be doing this run. The controller's `/tick` reads it on every loop
and uses it to decide whether each worker is on-track, idle, or off-plan.
Edit it by hand. Re-edit it whenever you re-task a worker.

> **This is a starter template.** Copy it to `MASTER_PLAN.md` (which is
> gitignored, so it stays private to your machine) and replace the placeholders
> with your own program:
>
> ```bash
> cp MASTER_PLAN.example.md MASTER_PLAN.md
> ```
>
> The `/report` command reads the **ACTIVE PROGRAM** heading below to name what
> the fleet is working on (`/status` gives a right-now snapshot and does not read
> the plan), and `/tick` reads the per-worker tasking to decide whether each pane
> is on-plan. The orchestrator keeps `MASTER_PLAN.md`'s live-status block current
> as work proceeds.

---

# 🟢 ACTIVE PROGRAM — <your program name here>

**Goal:** one or two sentences on what this program is delivering and its
definition of done.

**🟢 LIVE STATUS DELTA (<YYYY-MM-DD HH:MM>, source).** A short, factual snapshot
the orchestrator refreshes each pass: what's in flight, what just landed, what's
blocked, and any operator decision pending. Keep it to a few lines.

---

## Workers this run

Give each worker pane a clear, self-contained assignment. Refer to panes by the
label the term shows (e.g. `w1`, `w2`, …) — the controller maps labels to broker
pane IDs itself.

- **w1** — <repo / working tree> · <the deliverable this pane owns> · <branch or PR if known>
- **w2** — <repo / working tree> · <deliverable>
- **w3** — <repo / working tree> · <deliverable>
- **w4** — <repo / working tree> · <deliverable>

## Sequencing & gates

- List any ordering constraints (e.g. "w3 waits for w2's PR to merge").
- List any operator gates (spend approval, production access, destructive ops).

## Notes

- The orchestrator maintains the LIVE STATUS block above; preserve the historical
  prose when you refresh it.
- Anything private/machine-specific belongs here (this file is gitignored), never
  in the tracked docs.
