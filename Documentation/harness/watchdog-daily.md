# NOSTROMO watchdog: the daily run (PART 3, PART 4 and PART 5)

`/nostromo-watchdog` (`.claude/commands/nostromo-watchdog.md`) reads this file only on a fire whose
`bin/nostromo-watchdog-fire.py` line says `daily: due ...`, and reads just the VERIFY steps on a fire whose
`relay:` line says `pending`. Everything below moved here verbatim from that command on 2026-11-03, so the
hourly fire no longer carries it; the command's own rules (you run inside the controller, one bounce per
fire, the authorized actions) still apply. A fire that reads this file runs PART 3, then PART 4, then
PART 5, and reports one line for each.

`REPO="$(git rev-parse --show-toplevel)"` · `TOK=$(cat "${OBSERVER_TERM_DIR:-$HOME/.observer-term}/token")` · `BROKER="${OBSERVER_TERM_BROKER_URL:-http://127.0.0.1:8910}"`

- **Harness v3 (operator rulings 2026-09-28) and the CLAUDE.md shrink
  (`Documentation/harness/claude-md-shrink-plan.md`): nothing here grows CLAUDE.md or
  pulls a crew lane off the plan.** A learning goes to the skill or path rule that owns
  it; CLAUDE.md takes only an always-on one-liner, and only while it stays within 200
  lines and 20,000 characters. While `python3 bin/nostromo-plan-state.py --check`
  exits 3 (`PLAN_STATE: IN_FLIGHT`, harness frozen), PART 3 and PART 4 write their
  batch as a proposal file and stop: no commit, no PR, no crew dispatch. The
  operator lands proposals with `/harness-review`. At rest, the watchdog commits the
  observer batch itself and may dispatch ONE idle lane for a worker-repo batch.
- **"Relay to the controller" now means act as the controller and dispatch
  directly.** Wherever a step below says to inject a `[watchdog]` directive into
  the controller (the old external-watchdog `allow_controller` path), instead —
  because you ARE the controller — dispatch the in-tree worker yourself with your
  normal controller tools. Don't try to inject into your own pane via the broker.

---

## PART 3 — Promote NEW session-memory learnings to the skill or rule that owns them

**Runs once per calendar day.** Run `date '+%Y-%m-%d'`; if
`memory-promote-state.json` `last_batch_date` equals it, report `memory: skipped
(batch ran today)` and go to PART 4. Otherwise run the batch below and set
`last_batch_date` when it finishes. Check the freeze first:
`python3 bin/nostromo-plan-state.py --check; FROZEN=$?` (3 = frozen). Keeps durable doctrine in the RIGHT repo's
skills instead of only in per-machine session memory. **Two destinations, routed by
content (operator directive 2026-08-05):**
- **Generic NOSTROMO / orchestrator learnings** (pane-driving, escalation,
  verification discipline, build/test policy — applies to any fleet) → **this
  (observer) repo's owning skill or path rule**, chosen from the CLAUDE.md skills
  index and the skill descriptions (a pane-driving tell → `pane-ops`, a
  check-writing trap → `verification`, a shared-box build trap → `shared-box`); a
  fact about one area of code → `.claude/rules/<area>.md`; a rarer `/tick`
  procedure → `Documentation/harness/tick-reference.md`; CLAUDE.md only for an
  always-on one-liner within its budget. The `skill-authoring` skill is the
  placement rule. With no clear owner, write it to the proposal file for
  `/harness-review` instead. The watchdog commits these itself, scoped, docs-only.
- **Program-private learnings** (sampleproject / HAOS / jackaroo / ADH / NAS /
  cluster / customer / absolute-path specifics — from ANY clone, INCLUDING the
  observer's own memory dir) → the **sampleproject repo's owning skill file**
  (`.claude/skills/<Skill>/…`), or a path-scoped `.claude/rules/<area>.md` for an
  invariant tied to one area. Its CLAUDE.md takes a promotion only when the rule
  applies to every session and fits one line (that repo's placement rule: every fact
  has one home, and its CLAUDE.md regrew from 138 KB to 347 KB in ten weeks when
  promotions landed there). The watchdog
  NEVER commits to the private sampleproject repo itself (controller-orchestrates +
  direct-the-in-tree-worker) — it writes a proposal + relays ONE `[watchdog]`
  directive to the controller to have an in-tree sampleproject worker land it. Program
  learnings go there because that is where the program's lanes read them, not for
  secrecy (this repo is private too, operator 2026-09-30); don't also copy them into
  this repo.

**Dedup ledger — a runtime state file, NOT an in-CLAUDE.md manifest.** The
already-examined set lives in `reports/orchestrator/memory-promote-state.json`
(gitignored), shape `{ "observer_examined":{slug:hash,…},
"sampleproject_examined":{slug:hash,…}, "sampleproject_relay_pending":false }`.
**Keyed by slug → CONTENT HASH, not a bare list of slugs.** A memory file is
edited far more often than it is created — the doctrine is literally "update that
file rather than creating a duplicate" — so a ledger that remembers only the name
marks a slug examined FOREVER and can never see an update. Every learning added
to an existing memory file was therefore invisible to promotion (2026-09-07). The
hash is `sha256` of every clone's copy of that slug concatenated in sorted-path
order, so it moves when ANY clone's copy changes or a new clone gains the slug:
```
# one slug; list its copies EXPLICITLY (absent ones are dropped by ls, not fatal)
cat $(ls -1 <dirA>/<slug>.md <dirB>/<slug>.md 2>/dev/null | sort) | sha256sum | cut -d' ' -f1
```
No arrays, no process substitution — the Bash tool runs zsh, where bash-only
syntax fails SILENTLY as a no-op and would hand you a stable-looking hash that
never moves. Verified: editing one copy moves the hash; a non-existent dir is
tolerated.
**Legacy migration (one-time).** A ledger whose `*_examined` is still a JSON
ARRAY predates hashing: seed each listed slug with its CURRENT hash and carry on.
That deliberately does not re-promote unchanged slugs (which would churn the
15-per-fire cap for many fires); the honest cost is that a slug edited BEFORE the
migration and never promoted stays missed once. Say so in the report line if that
migration happens this fire.

The old `<!-- nostromo-memory-manifest -->`
comment is ABANDONED as the gate: deleting it in the public-scrub is precisely
what silently disabled promotion for weeks. Missing state file = first run
(nothing pre-excluded). This ledger is the source of truth for "what's new";
never gate on a CLAUDE.md comment again.

0. **Reconcile observer-CLAUDE.md against origin/main FIRST — fast-forward if
   behind, bank if ahead, never `reset --hard`.** The worktree commit path (step 6) lands
   on origin/main WITHOUT updating the shared working tree, so after any prior
   promotion the shared clone (whose CLAUDE.md the controller reads AT LAUNCH, and
   whose skills it reads when it loads them) falls *behind* origin/main — that
   staleness must be healed, or the promotions never reach the fleet.
   **Classify by COMMIT TOPOLOGY, never by the shape of a line diff.** A modified line is always
   1 insertion + 1 deletion, so a numstat of `1 2` is what you get when a prior
   promotion EXTENDED AN EXISTING BULLET and this tree is simply behind — the `+`
   line is the OLD version of that bullet, not local drift. The old shape test
   called that DIVERGED and aborted the resync (2026-09-07). Likewise a CLAUDE.md
   left dirty by an earlier surgical resync is a stale copy of a version origin/main
   has had, not drift; read as drift it turns into a false DIVERGED (and a false
   page) the next time origin moves.

   ```
   git -C "$REPO" fetch origin main --quiet
   # commits touching CLAUDE.md that only WE have / only ORIGIN has
   LOCAL_ONLY=$(git -C "$REPO" rev-list --count origin/main..HEAD -- CLAUDE.md)
   REMOTE_ONLY=$(git -C "$REPO" rev-list --count HEAD..origin/main -- CLAUDE.md)
   # uncommitted edits to the shared file? (0 = none, 1 = present)
   git -C "$REPO" diff --quiet HEAD -- CLAUDE.md && DIRTY=0 || DIRTY=1
   # ...unless the file is a copy of a CLAUDE.md origin/main has had (a stale surgical resync)
   if [ "$DIRTY" = 1 ]; then
     W=$(git -C "$REPO" hash-object CLAUDE.md)
     STALE=$(git -C "$REPO" log -n 50 --format=%H origin/main -- CLAUDE.md \
       | while read -r c; do [ "$(git -C "$REPO" rev-parse "$c:CLAUDE.md" 2>/dev/null)" = "$W" ] && echo yes && break; done)
     [ "$STALE" = yes ] && DIRTY=0
   fi
   if git -C "$REPO" diff --quiet origin/main -- CLAUDE.md; then STATE=identical
   elif [ "$DIRTY" = 0 ] && [ "$LOCAL_ONLY" = 0 ];      then STATE=behind
   elif [ "$REMOTE_ONLY" = 0 ];                          then STATE=ahead
   else                                                       STATE=diverged; fi
   echo "CLAUDE.md: $STATE (local_only=$LOCAL_ONLY remote_only=$REMOTE_ONLY dirty=$DIRTY)"
   ```
   Save the verdict for the later steps (Bash calls do not share shell state):
   `mkdir -p "$REPO/reports/orchestrator" && printf 'STATE=%s\nS0_BLOB=%s\n' "$STATE" "$(git -C "$REPO" rev-parse origin/main:CLAUDE.md)" > "$REPO/reports/orchestrator/memory-promote-run.env"`
   - **identical** or **behind** — nothing local can be lost: every commit we have
     touching the file is on origin/main, and any uncommitted copy is one origin/main
     has had. Run the **fast-forward block** below with `OVERWRITE_OK=yes` (an
     identical clone may still be behind on other files, or hold a stale copy that
     blocks fast-forwards; the block heals both). Go to step 1.
   - **ahead** — we hold content origin/main does not and origin has not moved.
     Bank via the **step-6 worktree flow** — its cp of the current working-tree
     CLAUDE.md carries these additions onto a commit without touching the shared
     tree's OTHER uncommitted files (bin scripts / commands / MASTER_PLAN /
     ORCHESTRATOR_STATUS). The old `git reset --hard origin/main` realign is
     **BANNED** (it destroys that work). Go to step 1.
   - **diverged** — BOTH sides moved: origin/main advanced AND we hold content it
     does not (uncommitted edits that are not a stale copy, or local commits
     touching the file that origin lacks). A naive cp-bank would REVERT origin/main
     lines; a naive resync would LOSE the controller's additions. Do NEITHER: ABORT
     PART 3, `osascript` the operator that CLAUDE.md needs a manual 3-way merge,
     report `memory: CLAUDE.md diverged from origin/main — manual merge needed` and
     END.

   **Fast-forward the shared clone** (step 0, and after the step-6 merge). Inputs:
   `REPO`, and `OVERWRITE_OK=yes` only when the caller has proved the shared
   CLAUDE.md holds nothing origin/main lacks. `merge --ff-only` refuses rather than
   overwrite a local change, and it is the only way a NEW skill file reaches the
   clone: a surgically written new file is untracked, and git refuses every later
   fast-forward over it, even when the bytes match (git 2.52, tested 2026-09-30).
   A CLAUDE.md that is dirty against HEAD blocks the fast-forward the same way, even
   when its bytes equal origin/main's, which is what the surgical fallback leaves;
   so when the file provably holds nothing new, restore HEAD's copy first.
   ```
   git -C "$REPO" fetch origin main --quiet
   BR_NOW=$(git -C "$REPO" rev-parse --abbrev-ref HEAD)
   if [ "$BR_NOW" != main ]; then
     echo "resync SKIPPED: the shared clone is on $BR_NOW, not main; left alone"
   else
     FF=no; WHY="main has commits origin/main lacks"
     if [ "$(git -C "$REPO" rev-list --count origin/main..HEAD)" = 0 ]; then
       [ "$OVERWRITE_OK" = yes ] && git -C "$REPO" checkout -- CLAUDE.md
       if WHY=$(git -C "$REPO" merge --ff-only --quiet origin/main 2>&1); then FF=yes; fi
     fi
     if [ "$FF" = yes ]; then
       echo "resync: shared clone fast-forwarded to origin/main"
     elif [ "$OVERWRITE_OK" = yes ]; then
       git -C "$REPO" show origin/main:CLAUDE.md > "$REPO/CLAUDE.md"
       echo "resync: fast-forward refused ($(printf '%s\n' "$WHY" | head -n 1)); CLAUDE.md resynced surgically; skills and rules stay behind until the clone can fast-forward"
     else
       echo "resync SKIPPED: fast-forward refused ($(printf '%s\n' "$WHY" | head -n 1)); CLAUDE.md holds a write origin/main lacks"
     fi
   fi
   ```
   Put the refusal reason in the report line; a clone that keeps refusing needs the
   operator (usually another session's uncommitted edit to a file upstream changed).
   The block is the ONLY clone-advancing step here and it runs only on `main` with
   no local commits: **NEVER `reset --hard`**, and never a bare `git pull` (it follows
   whatever branch is checked out).
   **Editing the classifier or this block? Run `bin/nostromo-watchdog-selftest.sh`
   first** — it drives both, extracted verbatim from this file, on throwaway repos:
   behind / ahead / diverged / identical (including the `1 2` shape that broke it and
   a stale surgical copy), and the fast-forward in a clean clone, with an unrelated
   edit, with a stale copy, with a mid-flight write, on another branch, with a local
   commit, and against an untracked collision.

1. **Locate memory dirs (all clones + this repo) + load the ledger.**
   Durable learnings live in EACH repo's own per-clone memory dir (Claude Code
   keys it by cwd, `/`→`-`), so scan every worker pane's memory dir **plus** this
   repo's (observer/controller) — not just this one. Build the dir list
   dynamically from the broker's reported worker cwds, so new clones are picked
   up automatically and nothing is hardcoded:
   ```
   # Claude Code stores memory at:
   #   $HOME/.claude/projects/<cwd-with-every-'/'-as-'-'>/memory
   # Derive one memory dir per pane cwd — this repo, then each worker from /panes.
   cwd_to_memdir() { printf '%s/.claude/projects/%s/memory\n' \
     "$HOME" "$(printf '%s' "$1" | sed 's#/#-#g')"; }

   # GET /panes returns a BARE ARRAY. `(.panes // .)[]` does NOT survive that: jq
   # evaluates `.panes` against the array FIRST and throws "Cannot index array with
   # string \"panes\"" before `//` can supply the alternative. The error goes to
   # stderr, the pipeline emits NOTHING, and MEMDIRS silently collapses to this
   # repo alone — which had this watchdog scanning 1 of 7 memory dirs while
   # reporting success (2026-09-07). Branch on type instead.
   # (/panes is the only bare-array broker endpoint; /slots, /questions, /usage
   # and /identity are wrapper objects, so indexing THOSE by key is correct.)
   SEL='if type=="array" then .[] else (.panes // [])[] end'
   PANES_JSON="$(curl -s -H "Authorization: Bearer $TOK" "$BROKER/panes")"
   WORKERS=$(printf '%s' "$PANES_JSON" | jq "[ $SEL | select(.role != \"controller\") ] | length")
   CWDF="${TMPDIR:-/tmp}/nostromo-watchdog-cwds-$(id -un).$$"
   printf '%s' "$PANES_JSON" \
     | jq -r "$SEL | select(.role != \"controller\") | .cwd // empty" \
     | sort -u > "$CWDF"
   NCWDS=$(grep -c . "$CWDF" || true)

   MEMDIRS=("$(cwd_to_memdir "$(pwd)")")                       # this repo (observer/controller)
   while IFS= read -r wcwd; do
     [ -n "$wcwd" ] && MEMDIRS+=("$(cwd_to_memdir "$wcwd")")  # one per worker cwd
   done < "$CWDF"                                             # a FILE, not <(…): the
                                                              # Bash tool runs zsh, where
                                                              # process substitution can
                                                              # mis-parse silently
   rm -f "$CWDF"

   # NON-VACUITY GUARD — a SHORT list must fail loudly, never proceed quietly.
   # Memory consolidation is the daily batch's whole job, so scanning a subset while
   # reporting success is the same defect class as a check that cannot fail.
   if ! printf '%s' "$WORKERS" | grep -qE '^[0-9]+$'; then
     echo "watchdog: FAIL — could not read worker panes from $BROKER/panes (curl/jq failed)"
   elif [ "$WORKERS" -gt 0 ] && [ "$NCWDS" -eq 0 ]; then
     echo "watchdog: FAIL — $WORKERS worker pane(s) reported but ZERO cwds resolved; the enumeration is BLIND"
   elif [ "${#MEMDIRS[@]}" -ne "$((NCWDS + 1))" ]; then
     echo "watchdog: FAIL — ${#MEMDIRS[@]} memory dirs for $NCWDS worker cwd(s) + this repo"
   else
     echo "watchdog: memory dirs OK — ${#MEMDIRS[@]} (this repo + $NCWDS worker cwd(s), $WORKERS worker pane(s))"
   fi
   ```
   **If that block prints `FAIL`, STOP the fire here** — report the line as the
   watchdog's result and do NOT continue to step 2. Promoting from a partial dir
   list is worse than not promoting: it marks slugs examined that were never read,
   so the miss becomes permanent. A count lower than the worker-pane count is a
   fault to fix, never a subset to proceed with. (Fewer unique cwds than worker
   panes is legitimate — two panes may share a clone — which is why the guard
   compares dirs against resolved **cwds**, and separately fails when workers
   exist but no cwd resolved at all.)
   (Resolves to the observer/controller repo + one memory dir per worker pane's
   reported cwd.)
   Each dir may or may not exist — skip absent ones silently.
   Read `reports/orchestrator/memory-promote-state.json` (empty `observer_examined`
   / `sampleproject_examined` sets if the file is absent = first run). **Record each
   slug's origin clone(s)** while listing — a slug present ONLY in sampleproject*
   dirs is a strong program-private signal for the routing in step 3. Do NOT gate
   on the old `<!-- nostromo-memory-manifest -->` comment (its deletion in the
   scrub is what silently disabled promotion) — the ledger is the gate now.
2. **Compute NEW per destination.** Union all `*.md` basenames (excl `MEMORY.md`)
   across `MEMDIRS`, deduped by basename (the same slug synced across clones is one
   learning), and compute each slug's content hash as above. A slug is NEW for a
   destination when it is **absent from that ledger OR its hash differs from the
   recorded one** — an UPDATED memory file is new work, not a seen one.
   `NEW_observer = { s | observer_examined[s] != hash(s) }`; likewise
   `NEW_sampleproject`. If BOTH are empty AND step 0 had nothing to bank →
   `memory: no new learnings to promote` and END PART 3. Read a NEW slug from the
   observer copy if present, else the first clone that has it.
   **CLAUDE.md budget (operator rulings 2026-09-28 and 2026-09-30).** CLAUDE.md loads into every
   session and general-purpose agent here, so it takes a promotion only as a one-line always-on rule,
   and only while the batch leaves it at 200 lines and 20,000 characters or less (`wc -l`, `wc -m`);
   anything else goes to the owning skill. Skills load on demand, so a promotion there has no
   net-zero rule, but it still refines an existing entry before adding one, and keeps the skill's
   `SKILL.md` router near 150 lines (detail goes to a context file). Report CLAUDE.md's before/after
   `wc -m` in the report line.
   **Wait for the new skills.** If `git -C "$REPO" cat-file -e
   origin/main:.claude/skills/pane-ops/SKILL.md` fails after step 0's fetch (the skills PR
   has not landed), the observer route is HELD: this fire's slugs come from
   `NEW_sampleproject` only, each is recorded in `sampleproject_examined` whatever its route,
   and `observer_examined` is left alone, so every held observer slug is promoted once
   the skills exist. This overrides the "record all 15 as examined" rule below for the
   observer ledger. Report `memory: observer route waiting for the new skills (N slugs
   held)`.
   **Per-fire batch cap — keep the fire cheap.** Classify at most **15** NEW slugs
   this fire, **oldest-modified first** (`ls -tr`), so a slug waits at most
   backlog/15 fires: newest-first starved the same old slugs for six fires while
   the backlog grew from 39 to 60, an operator order of 18 Nov among them
   (watchdog-memory-cap-starves-old-slugs). Record all 15 as examined regardless
   of disposition; the remainder drain over subsequent fires. This bounds a large
   first-run backlog (e.g. the ~116 observer-only slugs outstanding as of
   2026-08-05) to a steady incremental drain instead of a heavy full-scan every
   hour. Report the remaining backlog count so the drain is visible.
3. **Classify each NEW slug (Read it in full) → a ROUTE + disposition:**
   - `generic_doctrine` / `generic_tell` → route **observer**, PROMOTE — a
     team-shareable orchestration rule / pane-driving tell NOT already in the
     observer repo (`generic_tell` → the `pane-ops` skill).
   - `program_private` → route **sampleproject**, RELAY — sampleproject / HAOS /
     jackaroo / ADH / NAS / cluster / customer content, OR a slug whose origin is
     ONLY sampleproject* clones.
   - `machine_or_operator` → **exclude** personal items (billing, trademark) and
     paths that mean something on one machine only. A lab or box fact that a lane
     will need again is not excluded: it goes to the owning skill (usually
     `shared-box`), dated, with the command that re-measures it.
     `stale_project_status` → **exclude** (ephemeral snapshot;
     MASTER_PLAN/ORCHESTRATOR_STATUS track live state). `already_present` →
     **exclude** (content-grep the DESTINATION repo's CLAUDE.md, `.claude/skills/`
     and `.claude/rules/`, plus `Documentation/harness/tick-reference.md` for the
     observer, to confirm).
   A large first run (>8 NEW slugs) MAY fan classification via a `Workflow`
   (Explore, schema-validated, **waves of 2**); 1–8 inline. **When in doubt whether
   a learning is generic or program-specific, route it to sampleproject**, where the
   program's lanes will read it.
4. **Observer route — distil (do NOT touch the shared files yet).** For each
   observer-PROMOTE slug, pick its TARGET FILE (the destinations at the top of PART 3:
   the owning skill's `SKILL.md` or context file, a `.claude/rules/<area>.md`,
   `Documentation/harness/tick-reference.md`, or rarely CLAUDE.md), find the entry
   it refines there, and write the merged entry (old text → new text); only a rule
   with no existing home becomes a new entry. Write it the `skill-authoring` way:
   BRIEF, LEAD WITH THE RULE, one clause of why; strip operator name / customer
   names; NO backstory, history, or preamble (operator directive 2026-08-05). The
   edits are applied in the worktree (step 6), NEVER to the shared working tree (the
   controller may be editing it concurrently). Add every examined slug (promoted
   AND excluded-for-observer) to `observer_examined` **as `slug: hash`, recording
   the hash you actually read this fire** — never a bare slug, or the update
   blindness returns.
5. **sampleproject route — proposal + ONE controller relay (never a direct SD
   commit).** **While FROZEN, write the proposal file (below) and STOP this step:**
   list it in `reports/orchestrator/claudemd-proposals/<YYYY-MM-DD>.md` for
   `/harness-review`, dispatch no lane, leave `sampleproject_relay_pending` false. At
   rest, if any `program_private` NEW slug AND `sampleproject_relay_pending ==
   false`:
   - Write the distilled program bullets to
     `reports/orchestrator/memory-promote-sampleproject-<YYYY-MM-DD>.md` — each bullet
     BRIEF and to the point (one tight sentence, two at most; lead with the rule; no
     backstory/preamble) — each with a TARGET FILE: the skill that owns the surface
     (match the paths in `.claude/hooks/skillgate-map.json` or the skill
     descriptions), or a `.claude/rules/<area>.md`; the sampleproject CLAUDE.md only for
     an always-on one-liner. The worker merges each bullet into its target (refining
     an existing entry before adding a new one), never into a CLAUDE.md doctrine
     section, and writes no `<!-- examined -->` manifest (the dedup ledger is the JSON
     file above). ONE clone only (byte-identical across siblings; the rest pick it up
     on `git pull --rebase`).
   - You ARE the controller here (this loop runs in the controller), so dispatch it
     DIRECTLY: pick an in-tree sampleproject worker and instruct it — with your normal
     controller tools — to read that file and land it as a sampleproject-repo PR,
     verifying each bullet against the tree, and report PR#/SHA. (No `allow_controller`
     self-injection — that was the old external-watchdog path, now removed.)
   - Set `sampleproject_relay_pending = true`, add the relayed slugs to
     `sampleproject_examined` (again as `slug: hash`), write the ledger. If you cannot dispatch the worker this
     fire, leave the ledger UNCHANGED and retry next fire.
   - **VERIFY while pending** (each fire, cheap): `git -C <sampleproject-clone> fetch
     origin main --quiet` then grep origin/main's sampleproject `CLAUDE.md`,
     `.claude/rules/` and `.claude/skills/` for the advice; if present clear the
     flag, else surface it still-outstanding. One
     relay per batch — don't re-inject while pending.
6. **While FROZEN: the proposal path, no commit.** Write every step-4 change (the
   target bullet's current text, the merged text, the slug and its hash) and any
   step-0 bank to `reports/orchestrator/claudemd-proposals/<YYYY-MM-DD>.md`, with
   the before/after character count. The freeze hook refuses the worktree commit
   below; do not work around it. Record the slugs as examined with disposition
   `proposed`, then go to step 7.
   **At rest: commit path — ISOLATED WORKTREE, observer repo, instruction files ONLY**
   (the fix for the `reset --hard` hazard). Only if step 0 (drift) OR step 4
   (promotions) has something to land. Bash calls do not share shell state, so the
   step-0 verdict and the `BEFORE` hash live in the run file:
   ```
   RUN="$REPO/reports/orchestrator/memory-promote-run.env"; . "$RUN"   # STATE, S0_BLOB
   BR=PR/nostromo-memory-promote-<YYYY-MM-DD-HHMM>
   WT="$(mktemp -d)/wt"; git -C "$REPO" fetch origin main --quiet
   git -C "$REPO" worktree add --quiet -b "$BR" "$WT" origin/main
   # a bank copies the shared CLAUDE.md only while origin/main still holds the copy step 0
   # saw; otherwise the cp would revert another ship's newer edit (next fire re-classifies)
   BANKED=no
   if [ "$STATE" = ahead ] && [ "$(git -C "$REPO" rev-parse origin/main:CLAUDE.md)" = "$S0_BLOB" ]; then
     cp "$REPO/CLAUDE.md" "$WT/CLAUDE.md" && BANKED=yes
   fi
   printf 'BANKED=%s\nBEFORE=%s\n' "$BANKED" "$(git -C "$REPO" hash-object CLAUDE.md)" >> "$RUN"
   ```
   Then Edit the step-4 target files under `$WT` — the WORKTREE copies, NEVER the
   `$REPO` ones — and stage everything in the (isolated) worktree:
   ```
   git -C "$WT" add -A
   STAGED=$(git -C "$WT" diff --cached --name-only)
   if [ -z "$STAGED" ] || printf '%s\n' "$STAGED" \
        | grep -vqE '^(CLAUDE\.md|\.claude/skills/.+|\.claude/rules/.+|Documentation/harness/tick-reference\.md)$'; then
     echo "ABORT: nothing staged, or a path outside the instruction files:"; printf '%s\n' "$STAGED"
   fi
   ```
   On `ABORT`, stop: `git -C "$REPO" worktree remove --force "$WT"; git -C "$REPO" branch -D "$BR"`.
   Otherwise:
   ```
   git -C "$WT" commit -F <msgfile>; git -C "$WT" push -u origin "$BR"
   gh -R review-maintainer/nostromo-observer pr create --head "$BR" --base main --fill
   git -C "$REPO" worktree remove --force "$WT"
   gh -R review-maintainer/nostromo-observer pr merge <n> --squash --delete-branch
   git -C "$REPO" branch -D "$BR" 2>/dev/null     # gh -R may leave the local branch behind
   ```
   Message: promotions → `docs(skills): promote N generic NOSTROMO learnings from
   session memory`; bank-only → `docs(claude): bank CLAUDE.md doctrine drift`.
   **The shared working tree is never stashed, reset, switched, or `git add`-ed** —
   the controller's other uncommitted files are untouched by construction.
   **Then resync the shared clone:** run the **fast-forward block** from step 0, with
   `OVERWRITE_OK=yes` only when the shared CLAUDE.md is provably in origin/main now —
   unchanged since `BEFORE`, and either clean at step 0 or just banked:
   ```
   . "$REPO/reports/orchestrator/memory-promote-run.env"   # STATE, BANKED, BEFORE
   AFTER=$(git -C "$REPO" hash-object CLAUDE.md)
   OVERWRITE_OK=no
   if [ -n "$BEFORE" ] && [ "$AFTER" = "$BEFORE" ] \
      && { [ "$STATE" = identical ] || [ "$STATE" = behind ] || [ "$BANKED" = yes ]; }; then
     OVERWRITE_OK=yes
   fi
   ```
   A hash that MOVED means the controller wrote fresh drift mid-flight: the block then
   leaves CLAUDE.md alone, and next fire's step 0 banks that drift. No build
   validation (markdown only). Write the updated ledger last.
7. **Report** one line, e.g. `memory: proposed N entries (pane-ops ×2, verification ×1;
   CLAUDE.md 11,469 chars, unchanged) → claudemd-proposals/<date>.md for /harness-review`,
   or `memory: observer route waiting for the new skills (N slugs held)`, or `memory: promoted N generic → observer #X · relayed M
   program → sampleproject (worker to land) · examined K · excluded J`, or `memory: no
   new learnings to promote`, or `memory: banked CLAUDE.md drift → #X`, or `memory:
   SD relay still pending (grep origin/main)`, or `memory: SD relay refused
   (user_active) — retry next fire`.

---

## PART 4 — Analyse Claude Code transcript logs for recurring errors that written guidance can prevent

Runs AFTER PART 3. This scan reads the on-disk session transcripts
(`~/.claude/projects/**/*.jsonl`, GBs) so it is **heavy — gate it to at most ONCE
per calendar day**; the hourly fire otherwise stays cheap and skips this part.
State file: `reports/orchestrator/watchdog-logscan-state.json` (gitignored runtime),
shape `{ "last_scan_date":"YYYY-MM-DD", "actioned_signatures":[…normalized…],
"relay_pending":false }`. **Run `date '+%Y-%m-%d'` first** (injected date can lag a
day). **If `last_scan_date == today` → skip; report `logscan: skipped (ran today)`
and END PART 4.** Otherwise:

1. **Collect the window.** All `~/.claude/projects/**/*.jsonl` (top-level AND
   `subagents/`) modified in the last **14 days** (`find … -mtime -14`, NOT
   `-newermt` with a relative timestamp — this box's `find` is `bfs` 4.1.1, which
   rejects `-newermt "-14 days"` as an invalid timestamp and, with stderr
   suppressed, silently returns zero files; `-mtime -14` works under bfs AND GNU
   findutils). Pre-filter each file for lines containing `"is_error":true` and
   only JSON-parse those — the
   rest is ~99% of the bytes; skipping it is what makes the scan affordable.

2. **Bucket + normalize.** For each errored `tool_result`, take the first line of its
   content and normalize so recurring shapes collapse: UUID→`<UUID>`, hex-id→`<HEX>`,
   `/Users/…`→`<PATH>`, digits→`N`. `Counter` the normalized signatures; note the
   subagent (`/subagents/` in path) vs main-session split. (Reference recipe: the
   Python aggregator the operator ran 2026-07-06 — extract `content[]` items where
   `type=="tool_result" && is_error`, `norm()` the first line, count.)

3. **Filter to what written guidance can prevent.** KEEP a signature only if ALL hold: (a) count
   ≥ **25** in the window; (b) it is preventable by a written instruction —
   Read/Edit/path/cwd/tool-name/large-file hygiene; (c) NOT already in
   `actioned_signatures`; (d) NOT already covered — content-grep the worker repo's
   CLAUDE.md, `.claude/skills/` and `.claude/rules/` for a distinctive keyword from the
   signature and drop if present.
   **EXCLUDE (never fixable by written guidance):** bare `Exit code N`; user-rejected tool uses
   (`user doesn't want to proceed`); server-side guard rejections (`user-active`,
   `role`, `paused`); Workflow `StructuredOutput` / `must have required property`
   schema mismatches (those are `/report` + `/super-tick` prompt-authoring fixes, not
   doctrine); and infra timeouts (Flutter Driver, browser-already-running, network).
   Log what was excluded and why.

4. **If NO kept signatures** → set `last_scan_date=today`, write state, report
   `logscan: <N> errored results scanned · no new fixable pattern` and END.

5. **If kept signatures exist** → build proposed entries for the worker repo: one
   tight bullet per signature — **lead with the rule**, then the trigger + the
   count/context in parens; strip paths/UUIDs. Give each a TARGET FILE chosen by
   that repo's placement rule (sampleproject: its `SkillAuthoring` skill), usually the
   skill that owns the tool or surface, and its CLAUDE.md only for an always-on
   one-liner; the worker refines an existing entry before adding one, never
   duplicates. Write it to
   `reports/orchestrator/logscan-<label>-claudemd-<YYYY-MM-DD>.md` with a short
   provenance header + placement note (land on ONE clone — the files are
   byte-identical across sibling clones, the rest pick them up on `git pull
   --rebase`; docs-only, no build).

6. **While FROZEN, stop at the proposal file**: add a pointer to it in
   `reports/orchestrator/claudemd-proposals/<YYYY-MM-DD>.md`, set
   `last_scan_date=today`, add the kept signatures to `actioned_signatures`, and do
   NOT dispatch a lane (it would pull crew off the plan onto a doc PR). **At rest,
   dispatch it DIRECTLY** (action (c)) — you ARE the controller (this loop runs in
   it), so pick ONE idle in-tree worker and instruct it, with your normal controller tools,
   to read that file and **land the entries as a worker-repo PR**, verifying the wording
   against the current file, and report PR#/SHA. **The watchdog NEVER commits to the
   worker repo itself** (per controller-orchestrates-never-executes +
   direct-the-in-tree-worker doctrine); it only writes the proposal file and dispatches.
   Then add the kept signatures to `actioned_signatures`, set `last_scan_date=today` +
   `relay_pending=true`, write state. (No `allow_controller` self-injection — the old
   external-watchdog path is gone.)

7. **VERIFY** (each fire while `relay_pending`, cheaply): after a
   `git -C <worker-clone> fetch origin main --quiet`, grep `origin/main`'s
   worker-repo CLAUDE.md, `.claude/skills/` and `.claude/rules/` for the advice; if
   present, clear `relay_pending`; else surface
   that the relay is still outstanding. **One relay per episode** — don't re-inject
   while `relay_pending` and the worker is acting.

8. **Report** one line: `logscan: scanned <N> errored results (14d) · kept <K> new
   pattern(s) · relayed to the worker repo's owning skills`, or `logscan: … · no
   new fixable pattern`, or `logscan: skipped (ran today)`.

**Guardrails:** the heavy scan is once/day (the cadence gate is mandatory — never
scan every fire); the only state-change is a controller injection (never a direct
worker-repo commit); `actioned_signatures` dedup means the same advice is never
relayed twice; a threshold of 25+ keeps one-off noise out.

---

## PART 5 — Relay the token advice

`bin/nostromo-watchdog-fire.py` already wrote it on this fire: its `tokens:` line names
`reports/orchestrator/token-advice-<date>.md` (from `bin/nostromo-token-kpi.py advise`, every project the fleet
ran in the last 24 h). Read that file.

- **A project other than this harness:** put its top three items, one line each, into the next nudge of one
  lane working on it, as advice for the project's own skills, scripts and briefs. The lane decides and lands
  any change through its own gates. Skip an item you relayed for the same project in the last three days.
- **This harness:** file each item that is not already open with
  `python3 bin/nostromo-harness-backlog.py add --id tokens-<slug> --severity minor --source token-advice
  --title '<item>' --evidence <advice file>`. Never edit the harness here; `/harness-review` lands it.
- Report one line: `tokens: <n> item(s); relayed to <lanes>; <k> filed`. Never `AskUserQuestion`.

## Authorized state-changing actions (daily)

The full terms of actions (a) and (c) from the command's list; action (b), the broker bounce, stays there.

(a) **Promote NEW durable session-memory learnings to the RIGHT repo's owning skill
    or path rule, routed by content** (PART 3, once a day; CLAUDE.md only for an
    always-on one-liner within its budget; while the plan is IN_FLIGHT only as a
    proposal file, never a commit or a dispatch). Generic NOSTROMO/orchestrator
    learnings → the observer repo's owning skill or rule, committed via an isolated
    `git worktree` (instruction files only; the shared tree is never
    stashed/reset/switched, so the controller's other uncommitted files are safe),
    then the shared clone is fast-forwarded when that is safe. Program learnings
    (sampleproject / HAOS / jackaroo / ADH / …) → the sampleproject repo's owning skill,
    delivered by dispatching an in-tree sampleproject worker directly (you ARE the
    controller; the watchdog never commits to the sampleproject repo itself). Dedup via
    the `memory-promote-state.json` ledger, not a scrubable in-file manifest.
(c) **Land a worker-repo guidance improvement from a transcript-log audit** (PART 4
    — at most once/day, when a recurring preventable error pattern crosses the count
    threshold and isn't already covered: write the proposed entries, each with its
    target file, and dispatch an in-tree worker to land the worker-repo PR directly;
    the watchdog never commits to the worker repo itself, and dedups via
    `actioned_signatures`).
