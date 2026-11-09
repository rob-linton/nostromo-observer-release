# Headless stream and turn ownership

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
A headless worker has no pty; the term owns its `claude` process and feeds it stdin turns. Nothing starts
its next turn except a stdin turn: the XO's `send_input`, or the term's own `/effort current` and relayed
`/model` / `/effort` turns (which start no work). Bus events never reach it (`nostromo-stack` skill,
Bus.md). Effort, model and the opening turn: `nostromo-stack` skill, Effort.md.

- **A headless worker that ends its turn to wait for background work hangs.** It will not be re-invoked
  when a `run_in_background` task, a build, a Workflow or a Monitor finishes. Tell: `idle`, a dirty tree,
  and a transcript ending on "waiting for the build" while its `cargo` or `rustc` is still alive. The fix
  goes in the brief: block within the turn (run the job in the foreground under the cargo lock, or poll
  its result file in a bounded loop) and act in the same turn;
  if a background job is slow, abandon it and carry on with what you have.
  A Bash poll is cut at the tool's default limit (about 2 min foreground, about 30 min in the background)
  whatever its own loop says: pass an explicit `timeout` on a long poll, and use one poll that exits when
  any watched result lands.
- **The operator cannot type into a headless pane.** Never route an operator question as "answer in the
  lane's pane": ask it through the XO's own channels and relay the answer, so the operator-words reader
  (which reads only the XO's transcript) sees it too.
- **A running `Monitor` holds back `CronCreate` wakes in a headless session until it ends.** A crew
  session that relies on a scheduled wake must not leave a long `Monitor` open; bound it, or stop it before
  ending the turn.
- **A turn that ends takes its cleanup trap with it.** The shell that owns a `trap teardown EXIT` exits
  with the turn, so a trap protects nothing once the turn ends. A turn that starts something that costs
  money or must be reclaimed has to stay in the turn until that thing is gone; if it cannot finish, it
  tears the resource down first and reports second.
- **A headless worker ends its turn on a gate skill's closing `VERDICT=` line**, because it reads like a
  final answer, and being told not to does not stick. Fix it in the gate skill: say the verdict is a
  report, not the end of the turn, and keep the verdict line last where something parses it.
- **A cap kill leaves a headless worker in `headless_state: "error"`, not `idle`.** Check the account's
  usage before treating `error` as a fault: a plain `send_input` re-kick recovers it, with no respawn.
  - If it was running its own Workflow, the result survives the dead turn. Look for
    `/tmp/claude-<uid>/<project>/<session>/tasks/<taskid>.output` (a real `result` object means it
    finished) and `subagents/workflows/<runid>/journal.jsonl` (a line count that stopped growing means it
    died). Hand the pane the absolute path and tell it not to re-run the fan-out.
  - Put a ceiling of about 8 agents on any fan-out in a worker's brief: a worker cannot see fleet-wide cap
    burn. Keep large fan-outs for the XO.
  - Confirm from git and the worker's worklog what, if anything, the dead turn lost.
- **`C-c` on a working headless pane** goes as a stdin interrupt `control_request` (never SIGINT, which
  kills `claude -p`): the turn ends, the pane reads `idle` and takes the next turn. A term built before
  2026-11-06 ignores it (no kill, no interrupt) until it is rebuilt and relaunched. To redirect, you can
  also queue the next turn with `send_input`.
~~~~
