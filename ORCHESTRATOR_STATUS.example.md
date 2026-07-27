# Orchestrator status

> **This is a starter template.** Copy it to `ORCHESTRATOR_STATUS.md` (which is
> gitignored, so it stays private to your machine):
>
> ```bash
> cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md
> ```
>
> After that, you don't edit this file by hand — the controller's `/tick`
> **rewrites `ORCHESTRATOR_STATUS.md` every loop** with the live state below.
> It's the operator-facing snapshot of where the fleet is right now.

**Tick:** <YYYY-MM-DD HH:MM> (local)

## 🚨 Operator items

Anything that needs a human decision — spend approval, production/shared-infra
authorization, a destructive operation, or a genuine blocker no worker can
resolve. Empty is good.

## ✅ Merged this block

- Short bullets for each PR/commit that landed since the last block.

## Agents

One line per worker pane: label — state · what it's doing · dirty-file count /
branch. States mirror `/tick`'s categories (busy_progressing, idle_prompt,
busy_stuck, drifting, error, …).

- **w1** — <state> · <current task> · <branch / dirty count>
- **w2** — <state> · <current task> · <branch / dirty count>
- **w3** — <state> · <current task> · <branch / dirty count>
- **w4** — <state> · <current task> · <branch / dirty count>
