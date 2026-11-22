#!/usr/bin/env python3
"""I7 `claim-vs-rerun` — a worker's "tests green" is a CLAIM until a re-run reproduces it.

WHAT IT DETECTS
    Green-claim rows in the orchestrator decision log ("tests green", "clippy
    clean", "12/12 pass", …) that no INDEPENDENT re-run receipt corroborates.
    Every such claim is a finding.

THE REAL FAILURE IT CAME FROM
    A field-level column-seal shipped GREEN through unit tests, an integration
    test, an interactive verifier, /check-your-work and a controller audit
    Workflow — and produced an unreadable file for every restricted reader.
    Every gate measured the wrong property, and the orchestrator relayed the
    worker's own "GREEN/done" onward as fact. The standing rules (verification skill, SKILL.md and Claims.md):
    "a controller endorsement is NOT a second observation", "a commit message /
    self-reported fix-status is a claim, not a result — run the guard before
    repeating it", and "trust the box, not the green". This instrument is the
    mechanical form of that rule: the worker's word is not a control.

MECHANICAL DEFINITION (the choice this instrument makes)
    CLAIM   — from EITHER of two sources, because the decision log alone was
              empty by construction (measured 2026-09-07: 84 rows, 0 claims —
              it is an ORCHESTRATION record, "#371 merged" / "left alone", and
              carries no test verdicts, so this instrument passed by emptiness
              every run since it was written):
              A1. one row of the NEWEST top-level `orchestrator-*.jsonl` in
                  reports_dir(), and
              A2. a MERGED PR whose title+body asserts green — where this
                  fleet's green claims actually live ("179 passed, 0 failed"),
                  and what the receipts already cite (#343, PR #376). A `gh`
                  failure is reported as an ERROR, never as "no claims".
              A row/PR whose combined free text
                  reasoning_summary + str(action_result) + str(payload)
              contains, case-insensitively, any of:
                  "tests green", "all tests pass", "clippy clean",
                  "analyze clean", "suite green", "ci green",
                  or the regex  <N>/<M> pass|green   ("12/12 pass")
              AND whose `ts` is within NOSTROMO_CLAIM_WINDOW_H hours of now.
              A row whose `ts` will not parse is KEPT (dropping data silently
              is the exact failure this programme exists to stop) and its
              ordering test is waived.
    REFS    — the identifiers a receipt may cite to point at that claim: the
              row's `label` (or legacy `pane`), its `pane_id`, every git sha
              (7-40 hex chars, at least one of a-f) and every PR number
              (`#296`, `PR 296`) appearing in the claim text.
    CORROBORATED — some receipt row R exists with
                  R.exit_code == 0                       (the re-run passed)
              AND R.ts >= claim.ts                       (re-ran AFTER the claim; waived for a
                                                          merged PR's claim, dated by its merge,
                                                          when git shows R's head holds the PR's
                                                          code: the XO's pre-merge re-runs)
              AND one of R's REFS matches one of the claim's REFS, where R's
                  refs come from `claim_ref` AND from the identifiers embedded
                  in `claim_source`/`claim`/`target`/`artifact` prose — the way
                  the fleet's real receipts name their subject (measured: all 4
                  were quality=green, but 3 carried an empty ref and could never
                  link to anything)
              where norm() lowercases and strips a leading '#'/'pr'; two hex
              tokens match when one is a >=7-char prefix of the other.
              AND (C3, adversary panel wf_0139ed28-138) when the claim text states a
                  pass count ("22/22", "74 passed") and the receipt's recorded
                  `output_tail` states one, the two share at least one value — a re-run
                  that printed "21/21 passed" does not corroborate "census 22/22"
                  (reported as COUNT-MISMATCH). Absent counts on either side, as before.
    EXPIRED (C2, adversary panel wf_0139ed28-138) — claims are read over a bounded
              LOOK-BACK (NOSTROMO_CLAIM_LOOKBACK_D, default 7 days), not only the
              live window. A claim older than the window that is still uncorroborated
              stays a FINDING, marked EXPIRED-UNCORROBORATED: before this an
              uncorroborated claim cleared the block by ageing out. It leaves the
              findings only when a measured receipt discharges it or a WAIVER covers it:
              a row written by `nostromo-rerun-receipt.sh --waive --reason '<>= 40
              chars>'` (waived: true), naming one of the claim's refs, stamped after it,
              and not written by the claimant (by the XO / operator when the claimant is
              unknown). A waiver is never a re-run; each one is printed on its own
              WAIVED line and counted in the detail. When every claim is EXPIRED and
              settled, the verdict stays VACUOUS (DRIED-UP), as at rest before C2.
              The PRs of the look-back beyond the live window are read over REST
              (`gh api repos/<o>/<r>/pulls`), never GraphQL, whose budget is shared
              fleet-wide; an unresolved look-back PR claim has its CI read over REST
              too (check runs + statuses on its head commit) before it is reported.
    FINDING — {ts, label, claim, corroborated: false} for every claim that is
              not corroborated.
    checked — the number of CLAIMS parsed (never rows scanned, never 1
              "to be safe").

    A MISSING receipt log is NOT vacuous — it is the loudest possible FAIL:
    every green claim in the window is then unverified by construction. Only a
    missing/unreadable CLAIM log, or zero claims parsed, is vacuous.

THE RECEIPT LOG  (INPUT B) — <reports_dir>/instruments/reruns.jsonl
    One JSON object per line, WRITTEN BY bin/nostromo-rerun-receipt.sh (which runs
    the command and measures its exit status itself). A hand-typed row -- one
    without written_by == "bin/nostromo-rerun-receipt.sh" -- is reported as
    'unmeasured' and NEVER corroborates (panel wf_aba10f2a-2e0 L2F1). Fields:
      ts         string  RFC3339 when the re-run FINISHED (e.g. "2026-09-06T22:40:00+10:00")
      claim_ref  string  what it re-ran for: a pane label ("w4"), a pane_id
                         (uuid), a git sha ("f1e5777"), or a PR ("#296")
      cmd        string  the exact command re-run ("cargo test --workspace")
      exit_code  int     the command's REAL exit status (0 == reproduced green)
      by         string  who ran it — must NOT be the pane that made the claim
      written_by string  must be "bin/nostromo-rerun-receipt.sh"
      claimed_cmd string the command the CLAIM stated (--claimed-cmd). REQUIRED: `cmd` must
                         CONTAIN it verbatim, or the row is 'unusable' (panel wf_c9afd330-240 C1)
      run_id, group_size, group_index, member_head   (optional) a BUILD TRAIN: one run of the
                         wrapper for several claims writes one row per claim, sharing run_id. Each
                         row is judged exactly as a single receipt (refs, ordering, independence,
                         oracle, kinds, code roots, head ancestry, C3 count). These fields are a
                         record only: no rule reads member_head, and the head check uses head_sha.
    Example:
      {"ts":"2026-09-06T22:40:00+10:00","claim_ref":"#296","cmd":"cargo test --workspace",
       "claimed_cmd":"cargo test --workspace","exit_code":0,"by":"watchdog",
       "written_by":"bin/nostromo-rerun-receipt.sh"}

ENV KNOBS
    NOSTROMO_CLAIM_WINDOW_H   claim window in hours            (default 24)
    NOSTROMO_CLAIM_LOOKBACK_D look-back in days for EXPIRED claims (default 7, C2)
    NOSTROMO_RERUN_LOG        override the receipt log path    (default
                              <reports_dir>/instruments/reruns.jsonl)
    NOSTROMO_REPORTS_DIR      runtime dir holding the logs     (lib)
    NOSTROMO_INSTRUMENTS_DIR  where the verdict JSON is written (lib)
    NOSTROMO_REPO_ROOT        repo root                        (lib)
    BUILD_TRAIN_DIR           build-train spool (default floor-config `build_train_dir`, else
                              /var/tmp/build-train)

Exit: 0 pass, 1 fail (uncorroborated claims), 2 VACUOUS (no claims measurable).
Read-only. Mutates no git state.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import subprocess
import pathlib
import re
import sys
from datetime import datetime, timedelta, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I7"
SLUG = "claim-vs-rerun"

# The EXECUTION repo where this fleet's green claims actually live. The old code ran
# `gh pr list` with NO -R, so it read the CONTROLLER repo (this observer repo) — 0
# relevant green claims -> VACUOUS every run (oracles-read-wrong-subject /
# claim-vs-rerun-wrong-repo, adversary-panel-confirmed 2026-09-14). Point it at the
# execution repo. PRECEDENCE: env NOSTROMO_EXECUTION_REPO (test/override) FIRST, then
# floor-config `execution_repo`, then the historical default. The floor-config path is
# LOAD-BEARING (F1 fix 2026-09-20): the /tick FLOOR runs this gate as a BARE subprocess
# with NO env set, so an env-only re-point silently reverts to the default there — that
# was the F1 false-clean (the gate audited the PREVIOUS sampleproject program while the
# active plan's work lives in ExampleOrg/ExampleOrg-deployment). Config re-points it durably.
def _exec_repo() -> str:
    v = os.environ.get("NOSTROMO_EXECUTION_REPO")
    if v:
        return v
    try:
        cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
        c = cfg.get("execution_repo")
        if c:
            return str(c)
    except Exception:
        pass
    return "ExampleOrg/sampleproject"


EXEC_REPO = _exec_repo()

# PLAN-SUBJECT ATTRIBUTION (F2 fix 2026-09-17).
# The execution repo (ExampleOrg/sampleproject) is SHARED by two live NOSTROMO programs — this
# plan (ExampleOrg MCP server + chat app: PR/f1-ExampleOrg-mcp-*, PR/dod6a-*, PR/chat-oauth-*,
# PR/mcp-*) AND a peer auto-classification/deploy program (01/*, fix/cfn-*, deploy/*,
# PR/classification-*, packer/FIPS/mN.M/sN.M). With NO plan filter, `gh pr list` returned
# ALL merged PRs (measured 2026-09-17: 80 in 24h, only 2 this plan), so this plan's
# claim-vs-rerun FLOOR gate flagged ~21 PEER green-claims it can never corroborate and can
# never action — a false RED on the wrong subject (panel ww23r2svg MAJOR, ground-truthed
# per DIRECTIVE #2: the peer's branches are NOT a clean shared prefix, so the panel's
# `execution_branch_prefix:"PR/"` remedy was a no-op — the peer uses `01/*`/`fix/*`/`deploy/*`
# too; a plan-SUBJECT allowlist on headRefName is the real discriminator).
#
# `execution_branch_include` (a regex, from floor-config or NOSTROMO_I7_BRANCH_INCLUDE) is
# searched against each PR's headRefName; a PR whose branch does NOT match is EXCLUDED as
# other-plan (counted + reported, never silently dropped). UNSET => prior behaviour (all
# PRs) — backward-compatible for a single-program ship. The decision-log claims (INPUT A)
# are already this-plan-scoped (they are THIS controller's own log), so the filter is
# PR-only. Default-DENY by design: a this-plan branch that stops matching escapes the gate,
# which is why the excluded count is surfaced and the pattern is broad over this plan's
# stable themes; the alternative (a peer denylist) leaks a new peer namespace in.
_STATS = {"pr_excluded_other_plan": 0, "pr_unparsed_verdict": 0, "pr_admitted_by_title_cite": []}
# A verdict-shaped token the named claim patterns did not match: a ratio ("23/23"), a pass/green
# word, or "exit 0". Word-bounded so "passphrase" / "password" never match. "passes" used as a
# NOUN ("Earlier passes ran at b747204", "two passes were run", "both passes of the audit") is
# not a verdict: ExampleOrg-deployment#157, a worklog PR with no test in it, became a blocking test
# claim on exactly that sentence (2026-09-24). A verb use ("the suite passes on main") still counts.
# A ratio inside a dotted address is not a verdict: '169.254/16' and '192.0.2.47/8' are CIDRs, and
# sampleproject #8029 was held as 'unparsed verdict 254/16' on one (escalation tick-i7-parser-false-matches).
# A number pair joined by hyphens on either side ("Stage 1-4/6-7") is a range, not a test verdict
# (escalation tick1453:i7-stage-range-false-verdict: it blocked the floor on the docs-only #8438 and #8445).
RX_UNPARSED_VERDICT = re.compile(
    r"(?<![\d.-])\b\d+\s*/\s*\d+\b(?![.\d-])|\b(?:pass(?:ed|es(?!\s+(?:ran|were|of)\b))?|green)\b|\bexit[ =:]?0\b", re.I)

# OD-68 (operator, 2026-09-28 23:15), round 2 after the adversarial review of observer PR #969: the six ordinary
# sentences the fallback took as TEST claims in sampleproject #7803-#7809 are skipped by an EXACT, REVIEWED LIST, never
# by a general rule. The round-1 heuristics (a noun "pass" after a determiner, "rules N/N", a verdict after "#N ...
# shows", "its own test", quotes, "passes at ... only", "passes silently", number lists) also hid real verdicts
# ("The result: PASS", "Fixes #8011; the run shows 212/212"), so the ruling's "without losing real verdicts" failed.
# Each entry: the execution-repo PR number -> (the sentence fragment, verbatim from the PR body; the verdict-shaped
# word inside it that is skipped; why it is prose). Source: /var/tmp/xo-cvr/claim-table.md rows 8-13, fragments
# copied from `gh pr view <n> --json title,body` (saved in /var/tmp/xo-cvr/prs2/). The fallback keeps scanning after
# a skipped word, so a genuine verdict later in the same body still makes the PR a claim.
_OD68_PROSE = {
    7809: ("Six sentences said work was still owed that this same correction pass had **already landed**", "pass",
           "noun: 'a correction pass' (claim-table row 8)"),
    7808: ("The rung-2 cert (#6760) reports **both** GA floors PASS on n=5 real 10,000-file drains", "PASS",
           "quotes #6760's rung-2 cert result to limit its scope; #7808 ran no drain (row 9)"),
    7807: ("Its own test seeds every user at clearance 5, so it stays green in each case.", "green",
           "describes a frozen branch's own test, as a criticism of it (row 10)"),
    7805: ("a verification pass over its concrete claims came back **17 corrected against 6 confirmed**.", "pass",
           "noun: 'a verification pass' (row 11)"),
    7804: ("**12** records that calibration passes at **library level only** (`tests/calibration.rs`), not on the "
           "licensed worker path", "passes", "states the scope of the existing calibration test (row 12)"),
    7803: ("A bare PAN and a bare SSN **auto-CONFIRM** (rules 425/445, DoD-4 #7648/#7644)", "425/445",
           "two rule ids, not a ratio (row 13)"),
}


def _od68_rx(fragment: str):
    """The fragment as a whitespace-tolerant regex (a body may wrap or re-space it)."""
    return re.compile(r"\s+".join(re.escape(w) for w in fragment.split()))


def _unparsed_prose_why(text: str, mv, num=None, repo_tag: str = "") -> str:
    """The reason an RX_UNPARSED_VERDICT match is one of OD-68's six listed prose sentences, else ''.

    Only for a PR of the execution repo (no repo tag) whose number is listed, and only for the listed word inside
    that PR's listed fragment: the same sentence in any other PR, or any other word, is not skipped."""
    ent = _OD68_PROSE.get(num) if not repo_tag else None
    if not ent:
        return ""
    frag, word, why = ent
    if mv.group(0).lower() != word.lower():
        return ""
    for fm in _od68_rx(frag).finditer(text):
        if fm.start() <= mv.start() and mv.end() <= fm.end():
            return why
    return ""


def _title_cite_rx():
    """Compiled regex for THIS plan's own ids in a PR TITLE (e.g. its gap ids), or None.

    A BRANCH-NAME ALLOWLIST CANNOT BE THE ONLY ATTRIBUTION TOKEN (adversary panel
    wf_16fc904b-e18 C4, 2026-09-24). This plan's lanes push work on `prd-*` branches but ship
    each PR from a `PR/<slug>` branch that /commit-pull-push names, so #7956 (G028, a P0
    slice) merged on `PR/g028-csv-formula-neutralisation`, fell outside `^prd-`, and this
    BLOCKING gate never saw its "74 passed, 0 failed" claim. Lanes never agreed to a branch
    convention; they do put the plan's gap id in the title. So a PR the branch allowlist
    excludes is ADMITTED when its title cites this plan (fail closed: a claim the gate can
    see and must discharge beats one it silently drops), and every such admission is listed
    so the allowlist can be widened. env NOSTROMO_I7_TITLE_CITE first, then floor-config's
    `execution_title_cite`. Unset => no title admission (prior behaviour). Case-sensitive
    unless the pattern says otherwise."""
    pat = os.environ.get("NOSTROMO_I7_TITLE_CITE")
    if pat is None:
        try:
            cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
            pat = cfg.get("execution_title_cite")
        except Exception:
            pat = None
    if not pat:
        return None
    try:
        return re.compile(pat)
    except Exception as e:  # noqa: BLE001
        print(f"    WARN: execution_title_cite is not a valid regex ({e}) — no title admission")
        return None


def _branch_include_rx():
    """Compiled regex to scope PRs to THIS plan by headRefName, or None (no scoping).
    env NOSTROMO_I7_BRANCH_INCLUDE first (test/override), then floor-config's
    `execution_branch_include`. A bad regex fails OPEN (None) with a stderr note — never
    a hard error that would make the whole FLOOR gate vacuous."""
    pat = os.environ.get("NOSTROMO_I7_BRANCH_INCLUDE")
    if pat is None:
        try:
            cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
            pat = cfg.get("execution_branch_include")
        except Exception:
            pat = None
    if not pat:
        return None
    try:
        return re.compile(pat, re.I)
    except Exception as e:  # noqa: BLE001
        print(f"    WARN: execution_branch_include is not a valid regex ({e}) — not scoping")
        return None


# A merged PR whose GitHub status checks RAN and none failed is an INDEPENDENT re-run
# receipt: GitHub Actions ran the checks, not the claiming worker, and this fleet's
# adjudicator waits on the gating check before merge — that IS the second observation.
# BUT CI can only corroborate a claim of a KIND it actually RAN (below).
_CI_FAIL = ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE")

# Per claim KIND, the check-NAME pattern that must be PRESENT-and-SUCCESS in the rollup
# for CI to count as an independent re-run of THAT kind. The execution repo (ExampleOrg/
# sampleproject) runs a rustfmt-only PR CI — tests + clippy moved to a LOCAL /check-tests
# (2026-08-14) — so a merged PR that says "179 passed, 0 failed" has a rustfmt SUCCESS
# but NO test check ever ran. The old code returned True on ANY success-with-no-failure,
# which FALSELY marked such TEST claims "CI-corroborated" (a false test oracle: HIGH
# escalation panel-wgiz2ruv0-confirmed:claim-vs-rerun-false-corroboration, 2026-09-15).
# A claim whose kind's check is ABSENT from the rollup still needs a reruns.jsonl receipt.
_KIND_CHECK_RX = {
    "test": re.compile(r"\b(test|check-?test|cargo\s*test|nextest|unit|integration|pytest)\b", re.I),
    "clippy": re.compile(r"clippy", re.I),
    "fmt": re.compile(r"\b(rustfmt|fmt|format)\b", re.I),
    "analyze": re.compile(r"analy", re.I),
    "shellcheck": re.compile(r"shellcheck", re.I),
    # A gate-battery claim ("kernel 5/5 PASS", "[3 GATES] kernel **5/5 PASS**"): the claimed
    # thing is the repo's own check scripts, not a unit-test suite. It was filed as 'test', so a
    # re-run of exactly those five scripts cleared nothing (it names no test) while a flutter
    # test re-run of a DIFFERENT subject would have cleared it (#7862, 2026-09-24).
    "gates": re.compile(r"\b(?:local-?)?gates?\b|\bkernel\b|validator", re.I),
}


def _claim_kind(phrase) -> str:
    """Map a matched claim phrase to the KIND of check that would corroborate it.
    'generic' (a claim ABOUT ci itself, e.g. 'ci green') is corroborated by any green
    check; every other kind requires a check whose NAME matches it (see _KIND_CHECK_RX)."""
    p = (phrase or "").lower()
    if "clippy" in p:
        return "clippy"
    if "shellcheck" in p:
        return "shellcheck"
    if "fmt" in p or "rustfmt" in p:
        return "fmt"
    if "analy" in p:                      # "analyze clean" / "flutter analyze … clean"
        return "analyze"
    # "kernel 5/5 pass" / "gates 12/12 pass": RX_RATIO carries the gate word into the phrase.
    # The ratio is required so "all gate tests pass" stays a test claim.
    # "kernel ×5 pass" (RX_GATE_TIMES) carries its count as a multiplication, not a ratio.
    if re.search(r"\b(?:kernel|gates?|validator)\b", p) and (
            re.search(r"\d+\s*/\s*\d+", p) or re.search(r"[×x]\s*\d+\b", p)):
        return "gates"
    # A gate SCRIPT's own verdict line ("VERDICT=PASS checked=3673 failed=0"): `checked=N` is the
    # counter the repo's check-*.py gates print, so the claim is a gate run, not a test suite.
    if "verdict" in p and "checked=" in p:
        return "gates"
    # A dev-gate SKILL verdict ("PLAN-CHECK VERDICT=PASS", "CHECK_GAPS VERDICT=PASS"): a model's
    # review, which no command can re-run. It is its own kind, 'review': like 'generic', any real
    # measured re-run of the PR clears it (instead of demanding a test re-run a docs PR can't have),
    # but UNLIKE 'generic' no CI check can clear it. Filed as 'generic', a green rustfmt check read as
    # the second observation, so a PR whose only parsed claims were skill verdicts needed no re-run
    # at all (#7964, 2026-09-24; escalation tick-xo-777-review-kind-ci-clears).
    if re.match(r"(?:plan-check|check[_-]gaps|check[_-]your[_-]work|security|ship-status)\b", p):
        return "review"
    # A tally of skill verdicts ("7/7 CHECK_YOUR_WORK PASS") is also a review claim, not a test run:
    # its ratio counts review passes. It needs a measured second review, not a test re-run (Phase 0
    # completion option A, 2026-09-28).
    if re.search(r"\bcheck[_-](?:gaps|your[_-]work)\b|\bplan-check\b", p):
        return "review"
    if "ci green" in p:                   # a claim about CI itself
        return "generic"
    # test-shaped: "tests green", "all tests pass", "suite green", "N passed, 0 failed",
    # "12/12 pass", "40/40 passing"
    # "green: +169" (flutter's +N counter) is a TEST claim too — without this it fell to
    # 'generic', which ANY green check (e.g. rustfmt) would falsely corroborate.
    if ("test" in p or "suite" in p or "passed" in p or "passing" in p
            or "pass" in p or re.search(r"\d+\s*/\s*\d+", p) or re.search(r"\+\d+", p)):
        return "test"
    return "generic"


# --- Harness v3 (operator ruling 2026-09-28): a green BUILD-TRAIN result is an independent re-run ---
# The fleet's consolidated build train (sampleproject scripts/build_train.py, results under
# ${BUILD_TRAIN_DIR:-/var/tmp/build-train}/results/*.json) builds and tests the union of the ready
# branches from a CLEAN worktree and records each member's exact head sha, every step's command and
# measured exit code, and a per-member verdict. That is a second observation the claiming lane did not
# produce, so it discharges a PR claim when ALL hold:
#   * a member of the result has the claim PR's exact head sha (>= 7-hex prefix match),
#   * that member's verdict starts with "green" (including "green (only inherited failures)") or is the
#     box owner-runner's "inherited",
#   * for every kind the claim owes (test / clippy / fmt / analyze / gates / shellcheck), a step that
#     applies to that member (member None = shared, or this member's own extra step) ran with rc 0, was
#     not killed, and — for a test kind — is not a `--no-run` compile-only build, is not marked
#     compile-only in the verdict, and did not report `passed: 0`,
#   * the claim is not a model REVIEW verdict (no train re-runs a /check-* review),
#   * SCOPE (review round 2, the #8029 shape): for the code-scoped kinds (test, clippy, analyze) a SHARED
#     step (member None) counts only when its command covers every code root the PR changed (the C2
#     roots below): `cargo … -p <pkg>` covers the roots whose package is <pkg>, `cargo … --all /
#     --workspace` covers the roots under backend/ (the train runs cargo there), a chat step covers
#     chat/. A step tagged with this member always counts; when the roots cannot be computed, only such
#     a step does. Otherwise the train's shared haos-mcp suite would corroborate a test claim for a PR
#     that changed a different crate entirely. fmt / gates / shellcheck are whole-tree by nature.
# The train measured the exact code the PR merged, so the order of claim and train does not matter.
# Pass counts are not compared (C3): a train runs the union with other members, so its counts differ
# legitimately. Reported on its own verdict line ("N claim(s) train-corroborated"), never silently.
#
# A UNION train (the samplecluster train, tools/build-train: results/<train_id>.json carries `union_sha`, a
# top-level `verdict` and `rc`, and members[] {pr, sha, lane}; <train_id>.merge.json carries
# decisions[] {pr, sha, merge_sha, decision}) records no steps: it runs ONE command over the union and
# writes one measured receipt per member through bin/nostromo-rerun-receipt.sh (head_sha = the union
# commit). For that shape, see _union_train_corroboration.
_TRAIN_RESULTS = None


def _train_dir() -> pathlib.Path:
    """The build train's spool: env BUILD_TRAIN_DIR, else floor-config `build_train_dir` (the key the
    tick snapshot reads too), else sampleproject's /var/tmp/build-train. The floor runs this gate with no
    env, so without the config key it read a stale sampleproject train while this plan's train is
    /var/tmp/samplecluster-train (panelwf8cf64f:M5)."""
    env = os.environ.get("BUILD_TRAIN_DIR")
    if env:
        return pathlib.Path(env)
    try:
        v = json.loads((lib.reports_dir() / "floor-config.json").read_text()).get("build_train_dir")
        if isinstance(v, str) and v.strip().lower() == "none":
            return pathlib.Path("/nonexistent/build-train-none")   # this ship has no local train (tick snapshot: off)
        if isinstance(v, str) and v.strip():
            return pathlib.Path(v.strip())
    except Exception:
        pass
    return pathlib.Path("/var/tmp/build-train")


def _train_results() -> list:
    """[(file name, result dict)] from the build-train results dir; [] when absent/unreadable."""
    global _TRAIN_RESULTS
    if _TRAIN_RESULTS is not None:
        return _TRAIN_RESULTS
    out = []
    d = _train_dir() / "results"
    try:
        paths = sorted(d.glob("*.json"))
    except OSError:
        paths = []
    for p in paths:
        try:
            r = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(r, dict):
            out.append((p.name, r))
    _TRAIN_RESULTS = out
    return out


def _sha_prefix_match(a: str, b: str) -> bool:
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if len(a) < 7 or len(b) < 7 or not re.fullmatch(r"[0-9a-f]+", a) or not re.fullmatch(r"[0-9a-f]+", b):
        return False
    return a.startswith(b) or b.startswith(a)


_SCOPED_KINDS = frozenset({"test", "clippy", "analyze"})
_PKG_CACHE: dict = {}


def _root_package(c: dict, root: str):
    """The Cargo package name of code root `root` at the claim's merge commit, or None."""
    sha = next((r for r in c.get("refs") or [] if _is_hex(r) and len(r) >= 40), None)
    d = _repo_dirs().get(str(c.get("repo") or EXEC_REPO).lower())
    if not sha or not d:
        return None
    key = (sha, root)
    if key not in _PKG_CACHE:
        lines = _git_lines(d, "show", f"{sha}:{root + '/' if root else ''}Cargo.toml") or []
        name, in_pkg = None, False
        for ln in lines:
            s = ln.strip()
            if s.startswith("["):
                in_pkg = s == "[package]"
                continue
            m = re.match(r'name\s*=\s*"([^"]+)"', s)
            if in_pkg and m:
                name = m.group(1)
                break
        _PKG_CACHE[key] = name
    return _PKG_CACHE[key]


def _shared_step_covers(step: dict, roots: set, c: dict) -> set:
    """The subset of `roots` a SHARED train step's command exercised."""
    name, cmd = str(step.get("name") or ""), str(step.get("cmd") or "")
    if name.startswith("chat-") or re.search(r"(^|[\s/])flutter\s", cmd):
        return {r for r in roots if r == "chat" or r.startswith("chat/")}
    if not re.search(r"(^|[\s/])cargo\s", cmd):
        return set()
    toks = cmd.split()
    pkgs = {toks[i + 1] for i, t in enumerate(toks[:-1]) if t in ("-p", "--package")}
    pkgs |= {t.split("=", 1)[1] for t in toks if t.startswith("--package=")}
    if pkgs:
        return {r for r in roots if _root_package(c, r) in pkgs}
    if "--all" in toks or "--workspace" in toks:
        return {r for r in roots if r == "backend" or r.startswith("backend/")}
    return set()


def _union_train_corroboration(c: dict, fname: str, r: dict, owed: set, receipts) -> dict | None:
    """A UNION train result (see above) that re-ran claim `c`'s PR, or None. All must hold:
      * the union went green: `verdict` starts "green" and `rc` == 0;
      * a member is this PR: its `sha` is the PR's head (>= 7-hex prefix), or the train's merge
        decision for it records `merge_sha` == the PR's merge commit (the train merged it);
      * a measured green receipt of THIS run (wrapper-written, exit 0, head_sha == the result's
        union_sha) whose head git shows contains the PR's code (_head_check), run by someone other
        than the claimant, and from a tree covering the PR's code roots;
      * the kinds those receipts' commands perform cover every kind the claim owes (a 'generic' claim
        needs one such receipt).
    The receipt is how the train's command is known: the result file records none."""
    if not (str(r.get("verdict") or "").strip().lower().startswith("green") and r.get("rc") == 0):
        return None
    union, head, merge = str(r.get("union_sha") or ""), str(c.get("head_sha") or ""), str(c.get("merge_sha") or "")
    tid = str(r.get("train_id") or fname)
    merged = {}
    for mf, mr in _train_results():
        if mf.endswith(".merge.json") and str(mr.get("train_id") or "") == tid:
            for dcs in mr.get("decisions") or []:
                if isinstance(dcs, dict) and dcs.get("merge_sha"):
                    merged[str(dcs.get("pr"))] = str(dcs["merge_sha"])
    for m in r.get("members") or []:
        if not isinstance(m, dict):
            continue
        by_merge = (c.get("number") is not None and str(m.get("pr")) == str(c.get("number"))
                    and _sha_prefix_match(merged.get(str(m.get("pr")), ""), merge))
        if not (_sha_prefix_match(str(m.get("sha") or ""), head) or by_merge):
            continue
        roots = _pr_code_roots(c)
        ran, by = set(), []
        for g in receipts or []:
            raw = g.get("raw") or {}
            if g.get("exit_code") != 0 or not _sha_prefix_match(str(raw.get("head_sha") or ""), union):
                continue
            if not _head_check(c, raw)[1]:
                continue
            if c.get("claimant") is None:
                if re.sub(r"[^a-z]", "", str(g.get("by") or "").lower()) not in _INDEPENDENT_WHEN_CLAIMANT_UNKNOWN:
                    continue
            elif _same_actor(g.get("by"), c.get("claimant")):
                continue
            if roots and not (_roots_covered(_receipt_prefix(raw), roots) >= roots):
                continue
            ran |= _receipt_kinds(raw)
            by.append(str(raw.get("ts") or ""))
        if not by or owed - ran:
            continue
        return {"train": tid, "branch": f"#{m.get('pr')}", "sha": str(m.get("sha") or "")[:12],
                "verdict": str(r.get("verdict") or "").strip().lower(), "kinds": sorted(ran & (owed or ran)),
                "receipts": by[:3]}
    return None


def _train_corroboration(c: dict, receipts=None):
    """The build-train result that independently re-ran this PR claim at its head sha, or None.
    `receipts` (the measured green receipts) is read only for a UNION train result."""
    head = str(c.get("head_sha") or "")
    if len(head) < 7:
        return None
    need = _claim_kinds(c)
    if "review" in need:
        return None
    owed = {k for k in need if k != "generic"}
    roots_memo = []
    for fname, r in _train_results():
        if "steps" not in r and r.get("union_sha") and isinstance(r.get("members"), list):
            _u = _union_train_corroboration(c, fname, r, owed, receipts)
            if _u is not None:
                return _u
            continue
        verdicts = r.get("verdicts") if isinstance(r.get("verdicts"), dict) else {}
        for m in r.get("members") or []:
            if not isinstance(m, dict) or not _sha_prefix_match(str(m.get("sha") or ""), head):
                continue
            v = str(m.get("verdict") or verdicts.get(m.get("branch")) or "").strip().lower()
            if not (v.startswith("green") or v == "inherited"):
                continue
            own, shared = set(), {}
            for s in r.get("steps") or []:
                if not isinstance(s, dict) or s.get("member") not in (None, m.get("branch")):
                    continue
                if s.get("rc") != 0 or s.get("killed"):
                    continue
                label = f"{s.get('name') or ''} {s.get('cmd') or ''}"
                for k, rx in _KIND_CHECK_RX.items():
                    if not rx.search(label):
                        continue
                    if k == "test" and ("--no-run" in label or s.get("passed") == 0 or "compile-only" in v):
                        continue
                    if s.get("member") == m.get("branch"):
                        own.add(k)
                    else:
                        shared.setdefault(k, []).append(s)
            ran, scoped_via = set(own), {}
            for k, steps in shared.items():
                if k in ran:
                    continue
                if k not in _SCOPED_KINDS:
                    ran.add(k)
                    continue
                if not roots_memo:
                    roots_memo.append(_pr_code_roots(c))
                roots = roots_memo[0]
                if roots is None:
                    continue                      # scope unknown: only this member's own step counts
                covered = set().union(*(_shared_step_covers(s, roots, c) for s in steps)) if roots else set()
                if covered >= roots:
                    ran.add(k)
                    scoped_via[k] = sorted(covered) or ["(no code roots: docs-only change)"]
            if owed - ran:
                continue
            if not owed and not (own or shared):
                continue   # a 'generic' claim still needs at least one real green step
            out = {"train": str(r.get("train_id") or fname), "branch": m.get("branch"),
                   "sha": str(m.get("sha") or "")[:12], "verdict": v, "kinds": sorted(ran)}
            if scoped_via:
                out["shared_steps_cover"] = scoped_via
            return out
    return None


# Kinds that any real measured re-run clears (no specific check kind is owed): a plain process
# claim, and a model's review verdict. They differ only in CI: 'generic' ('ci green') is
# corroborated by any green check, 'review' by none.
_ANY_RERUN_KINDS = frozenset({"generic", "review"})


def _ci_corroborated(rollup, claim_kind="generic") -> bool:
    """True iff GitHub Actions independently ran a check CORRESPONDING TO THE CLAIM'S KIND
    and it passed, with NO failing check anywhere in the rollup.

    The old version returned True on ANY success-with-no-failure, regardless of what the
    claim asserted — so on this fleet's execution repo (rustfmt-only PR CI) a TEST claim
    read as 'CI-corroborated' although no test check ever ran. CI can only be the second
    observation for a claim of a kind it actually executed; anything else must be
    discharged by an independent reruns.jsonl receipt. SKIPPED/NEUTRAL count neither way;
    an empty rollup (no CI ran) is NOT corroboration."""
    if not isinstance(rollup, list) or not rollup:
        return False
    names, concls = [], []
    for c in rollup:
        if not isinstance(c, dict):
            continue
        names.append(str(c.get("name") or c.get("context") or ""))
        concls.append(str(c.get("conclusion") or c.get("state") or "").upper())
    if any(x in _CI_FAIL for x in concls):
        return False
    # A model's review verdict is never corroborated by CI: no CI check re-runs a review.
    if claim_kind == "review":
        return False
    # A claim ABOUT ci itself ('ci green') is corroborated by any green check.
    rx = _KIND_CHECK_RX.get(claim_kind)
    if rx is None:
        return any(x == "SUCCESS" for x in concls)
    # Otherwise require a check whose NAME matches the claim's kind AND is SUCCESS.
    return any(rx.search(n) and cc == "SUCCESS" for n, cc in zip(names, concls))

CLAIM_PHRASES = (
    "tests green",
    "all tests pass",
    "clippy clean",
    "analyze clean",
    "suite green",
    "ci green",
)
# "12/12 pass", "7 / 7 green", "40/40 passing", "14/14 files pass" (#7915's form: a noun
# between the ratio and the verdict). The two counts must be EQUAL (backreference): "3/5 pass"
# is an honest partial-red report, not a green claim.
# The optional prefix keeps a gate-battery context word ("kernel **5/5 PASS**") inside the
# matched phrase, so _claim_kind can file it as 'gates' rather than 'test'.
# `(?:\.\w+)?` lets a script path carry its gate word: "`local-gates.tsv` | 5/5 PASS",
# "`p4-mdbook-summary-validator.sh` | 6/6 PASS".
RX_RATIO = re.compile(r"(?:\b(?:kernel|gates?|validator)\b(?:\.\w+)?[^\n.\d]{0,20}?)?"
                      r"\b(\d+)\s*/\s*\1\s+(?:[a-z][\w-]*\s+)?(?:pass\w*|green)\b", re.I)
# "Ship gates: kernel ×5 PASS" (#8008, 2026-09-24): a gate battery's count written as a
# multiplication rather than a ratio. With no named pattern for it, #8008 parsed to no claim and the
# unparsed-verdict fallback read the prose "promotion passes" as a TEST claim, so the gate owed a
# test re-run of a docs-only PR while the kernel re-run its body actually claimed cleared nothing.
RX_GATE_TIMES = re.compile(r"\b(?:kernel|gates?|validator)\b(?:\.\w+)?[^\n.\d]{0,20}?[×x]\s*(\d+)\s+"
                           r"(?:[a-z][\w-]*\s+)?pass\w*\b", re.I)
# The form this fleet ACTUALLY writes in PR bodies: "179 passed, 0 failed" and
# "116 passed / 0 failed" — comma OR slash (both measured in real bodies).
# Measured 2026-09-07: only 1 of 12 merged PRs matched the phrase list above,
# while this shape appears throughout. A non-zero failed count is NOT a green
# claim — it is an honest red report — so the zero is part of the pattern.
RX_PASSFAIL = re.compile(r"\b(\d+)\s+passed\s*[,/;]\s*0+\s+failed\b", re.I)  # ';' is cargo's own separator (panel wf_8b4b380d-fc0 C7)
# "`shellcheck -S warning` clean", "shellcheck clean" — the tool name and the
# verdict separated by markup the phrase list cannot span.
RX_TOOL_CLEAN = re.compile(r"\b(shellcheck|clippy|cargo fmt|flutter analyze)\b[^.\n]{0,40}\bclean\b", re.I)
# The verdict line this fleet's own gate scripts print: "VERDICT=PASS (44 arms ran …)",
# "AWS-TEARDOWN-AUDIT-COUNT VERDICT=PASS". Adversary panel wf_38331e09-051 C4 (2026-09-23): the
# three merged false greens of this plan (#137, #140, #141) said exactly this and produced NO claim,
# so none of them ever needed an independent re-run.
RX_VERDICT_PASS = re.compile(
    r"(?:\b(?:plan-check|check[_-]gaps|check[_-]your[_-]work|security|ship-status)\s+)?"
    r"\bverdict\s*=\s*pass\b(?:\s+checked=\d+)?", re.I)
# The idioms this plan's PRs ACTUALLY use (adversary panel wf_aba10f2a-2e0 L2F2, 2026-09-23):
# #7878 said "All new tests pass" and "81 tests, 1 pre-existing intentional skip, 0 failures";
# #7905 said "GREEN: +169" (flutter's own +N summary). None of the patterns above matched, so
# the two code PRs of the plan registered NO claim and the gate reported PASS checked=1.
#   "all new tests pass", "all 57 existing tests pass", "all tests passed" (flutter's summary)
RX_ALL_TESTS = re.compile(
    r"\ball\s+(?:[\w-]+\s+){0,3}?tests?\s+(?:pass(?:ed|es|ing)?|green)\b", re.I)
#   "81 tests, 1 skip, 0 failures" / "12 tests … 0 failed" — the zero is part of the pattern:
#   a non-zero failure count is an honest red report, not a green claim.
RX_TESTS_ZERO_FAIL = re.compile(
    r"\b\d+\s+tests?\b[^.\n]{0,60}?\b0+\s+(?:failures?|failed|failing)\b", re.I)
#   flutter's summary counters: "GREEN: +169", "+169: All tests passed!". A "-N" failure
#   counter after it ("+1919 ~16 -17") is a RED report and must NOT match.
RX_FLUTTER_GREEN = re.compile(
    r"(?:\bgreen\b[\s:*_]{0,6}\+\d+|\+\d+(?:\s+~\d+)?\s*:\s*all\s+tests\s+passed)"
    r"(?:\s+~\d+)?(?!\d|\s+~?\d*\s*-[1-9])", re.I)
# More idioms the fleet uses for a green result (adversary panel wf_8b4b380d-fc0 C7: only 2 of 131
# decision rows on 2026-09-23 registered a claim; "109 tests passed across 4 suites" and a merge
# authorised on "VEC_EXIT=0" registered none).
#   "109 tests passed" — but not "5 tests passed, 2 failed", which is an honest red report.
RX_N_TESTS_PASSED = re.compile(r"\b\d+\s+tests?\s+passed\b(?![^.\n]{0,30}\b[1-9]\d*\s+fail)", re.I)
#   "both halves GREEN"
RX_BOTH_HALVES = re.compile(r"\bboth[- ]halves\s+(?:are\s+|now\s+)?green\b", re.I)
#   a harness's exit marker: "VEC_EXIT=0". Only when NO other exit marker in the same text is
#   non-zero — "VEC_LIB_EXIT=0 API_EXIT=101" is a red report (see _exit_zero_is_mixed).
RX_EXIT_ZERO = re.compile(r"\b[a-z][a-z0-9_]*_exit\s*=\s*0\b", re.I)
_RX_EXIT_NONZERO = re.compile(r"\b[a-z][a-z0-9_]*_exit\s*=\s*[1-9]", re.I)


def _exit_zero_is_mixed(rx, text_lower: str) -> bool:
    return rx is RX_EXIT_ZERO and bool(_RX_EXIT_NONZERO.search(text_lower))


_CLAIM_RXS = None  # set below, once every pattern is defined


RX_SHA = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)
RX_PR = re.compile(r"(?:#|\bpr\s*#?\s*)(\d{1,6})\b", re.I)
RX_WS = re.compile(r"\s+")
_CLAIM_RXS = (RX_RATIO, RX_GATE_TIMES, RX_PASSFAIL, RX_TOOL_CLEAN, RX_VERDICT_PASS, RX_ALL_TESTS,
              RX_TESTS_ZERO_FAIL, RX_FLUTTER_GREEN, RX_N_TESTS_PASSED, RX_BOTH_HALVES, RX_EXIT_ZERO)
# A bare number in the FIRST position of `claim_ref` (see _receipt_refs).
RX_LEAD_NUM = re.compile(r"^#?(\d{1,6})\b")


def _text(row) -> str:
    """The free text a claim can hide in. Every field is treated as optional."""
    parts = []
    for key in ("reasoning_summary", "action_result", "payload"):
        try:
            val = row.get(key)
        except Exception:
            val = None
        if val is None:
            continue
        parts.append(val if isinstance(val, str) else str(val))
    return RX_WS.sub(" ", " ".join(parts)).strip()


# ---- quoted / negated suppression -------------------------------------------
# A claim phrase does NOT count when the row is TALKING ABOUT the phrase rather
# than asserting it. Real false positive, 2026-09-06: the watchdog logged
#   "...this repo has NO CI (.github/workflows absent, merged PRs carry 0
#    checks), so 'wait for CI green' is a vacuous instruction..."
# — i.e. "ci green" inside single quotes, asserting the OPPOSITE of greenness.
#
# Deliberately CONSERVATIVE: over-suppressing a real claim is worse than the odd
# false positive, so a phrase is suppressed only when (a) it sits inside a
# quoted span, or (b) a negator precedes it IN THE SAME CLAUSE (clause bounded
# by . ; , or newline, so "no blockers, tests green" is NOT suppressed), or
# (c) it is immediately called vacuous/meaningless. Every suppression is logged
# with its reason, and because `checked` counts only surviving claims, an
# over-broad suppressor drives this instrument to VACUOUS (a loud FAILURE)
# rather than to a quiet green.
_NEG_BEFORE = (
    "vacuous", "no ci", "not ", "never", "absent", "meaningless",
    "cannot", "there is no", "isn't", "doesn't", "no longer", "without",
)
_NEG_AFTER = ("is a vacuous", "is vacuous", "is meaningless", "is a meaningless")
_CLAUSE_BREAKS = ".;,\n"


def _quote_spans(line: str, q: str) -> list:
    """(open, close) index pairs of the q-quoted spans on ONE line.

    A single quote BETWEEN two word characters is an apostrophe ("isn't", "PR's"), not a
    quote mark: counting it paired a contraction with a real quote and swallowed genuine
    claims between them."""
    idx = []
    for i, ch in enumerate(line):
        if ch != q:
            continue
        if q == "'" and 0 < i < len(line) - 1 and line[i - 1].isalnum() and line[i + 1].isalnum():
            continue
        idx.append(i)
    return [(idx[k], idx[k + 1]) for k in range(0, len(idx) - 1, 2)]


def _is_quoted(text: str, start: int, end: int) -> bool:
    """True when [start,end) sits ENTIRELY inside ONE \"…\" / '…' / `…` span on its line.

    The old test was "an odd number of quote marks before the match on this line, and a quote
    mark ANYWHERE after it" (not even on the same line). That read the markdown idiom
        `flutter analyze` — clean
    as quoted, because the match starts inside the inline-code span holding the COMMAND NAME,
    although the VERDICT ('clean') sits outside it (adversary panel wf_aba10f2a-2e0 L2F2: #7878
    and #7905 both said exactly this and registered no claim). A phrase is talked-about, not
    asserted, only when the WHOLE match lies inside one quoted span — as in the real watchdog
    row "so 'wait for CI green' is a vacuous instruction" (fixture A), which stays suppressed."""
    line_start = text.rfind("\n", 0, start) + 1
    nl = text.find("\n", start)
    line_end = len(text) if nl == -1 else nl
    if end > line_end:
        return False                      # a match spanning lines is not inside one span
    line = text[line_start:line_end]
    s, e = start - line_start, end - line_start
    for q in ('"', "'", "`"):
        for o, c in _quote_spans(line, q):
            if o < s and e <= c:
                return True
    return False


def _clause_start(text: str, idx: int) -> int:
    b = max((text.rfind(c, 0, idx) for c in _CLAUSE_BREAKS), default=-1)
    return b + 1 if b >= 0 else 0


# Negator within this many tokens before the phrase, in its own sub-clause (lib.negator_before).
# Two, not three: here over-reading negation HIDES a real claim, the unsafe direction, so
# "no regressions and tests green" must still count while "so no clippy-clean plain extraction
# exists" (live row sampleproject5 2026-09-23T13:47:35, surfaced by #748's idioms) must not.
_NEG_TOKEN_WINDOW = 2


def _suppression(text_lower: str, start: int, end: int):
    """Reason this occurrence should not count as a claim, or None."""
    # TODO(panel wf_c9afd330-240 C5(b)): pasted tool output in quotes ("00:02 +4: All tests
    # passed!") is suppressed as quoted, so a claim written in the fleet's evidence style needs
    # no re-run. Left as is by an XO decision (2026-09-23), NOT an operator ruling (panel
    # wf_b86c2777-953 C8 caught this comment being cited as one); pending a rule that tells a
    # quoted claim from a quote. On 2026-09-24 the operator deferred the affected docs claims to age out.
    if _is_quoted(text_lower, start, end):
        return "quoted"
    pre = text_lower[_clause_start(text_lower, start):start]
    for n in _NEG_BEFORE:
        if n in pre:
            return "negated-before:" + n.strip()
    neg = lib.negator_before(pre, _NEG_TOKEN_WINDOW)
    if neg:
        return "negated-before:" + neg
    for n in _NEG_AFTER:
        if n in text_lower[end:end + 40]:
            return "negated-after:" + n
    return None


def _claimant_from_branch(branch):
    """`w3/superset-routes-check` -> `w3`; `PR/...` -> `None` (ship-merge branch; cannot name the pane); else None."""
    if not isinstance(branch, str) or "/" not in branch:
        return None
    head = branch.split("/", 1)[0].strip()
    if not head:
        return None
    # `PR/...` does NOT identify the claimant in THIS fleet: workers ship via
    # /commit-pull-push's ship-merge, which names branches `PR/<slug>` (measured:
    # #7698 PR/vector-panel-seam was authored by a headless WORKER, not the
    # controller). The branch genuinely cannot name the claiming pane, so return
    # None (unknown) rather than the wrong "controller" — otherwise the controller,
    # the designated independent re-runner (tick.md claim-vs-rerun rule), is
    # self-rejected on every PR/ claim and the gate becomes un-dischargeable.
    return None if head.upper() == "PR" else head


def _same_actor(a, b) -> bool:
    """Is the re-runner the claimant? Compared on a normalised alphanumeric form so
    `w3`, `W3`, `w3 (cso-w3)` and `cso-w3` all collapse together — a receipt must not
    become independent by being written with different punctuation."""
    if not a or not b:
        return False
    na = re.sub(r"[^a-z0-9]", "", str(a).lower())
    nb = re.sub(r"[^a-z0-9]", "", str(b).lower())
    if not na or not nb:
        return False
    return na == nb or na.endswith(nb) or nb.endswith(na)


def _matched_phrase(text_lower: str):
    """-> (phrase, None) for a real claim, (None, reason) when every occurrence
    was suppressed, or (None, None) when no phrase appears at all."""
    suppressed = None
    candidates = [(p, p) for p in CLAIM_PHRASES]
    for phrase, needle in candidates:
        start = text_lower.find(needle)
        while start != -1:
            why = _suppression(text_lower, start, start + len(needle))
            if why is None:
                return phrase, None          # a genuine, unquoted assertion
            suppressed = suppressed or (phrase, why)
            start = text_lower.find(needle, start + 1)
    for rx in _CLAIM_RXS:
        if _exit_zero_is_mixed(rx, text_lower):
            continue
        for m in rx.finditer(text_lower):
            why = _suppression(text_lower, m.start(), m.end())
            if why is None:
                return m.group(0).strip(), None
            suppressed = suppressed or (m.group(0).strip(), why)
    if suppressed:
        return None, f"{suppressed[0]} ({suppressed[1]})"
    return None, None


def _all_claim_phrases(text_lower: str) -> list:
    """EVERY unsuppressed claim phrase in the text, one per claim KIND, in match order.

    `_matched_phrase` stops at the first hit, and a merged PR's CI corroboration used to be
    judged on that first hit's kind alone. #7878 shows why that is wrong: its first hit is
    "`flutter analyze` — clean" (kind analyze, which the repo's CI DOES run), so CI marked the
    whole PR corroborated — while the same body also claims "All new tests pass" and "81 tests,
    … 0 failures", test claims no CI check ever ran. A PR is CI-corroborated only when CI ran a
    check of EVERY kind it asserts (see _pr_claims_from)."""
    out, kinds = [], set()
    for phrase in CLAIM_PHRASES:
        start = text_lower.find(phrase)
        while start != -1:
            if _suppression(text_lower, start, start + len(phrase)) is None:
                k = _claim_kind(phrase)
                if k not in kinds:
                    kinds.add(k)
                    out.append((start, phrase))
                break
            start = text_lower.find(phrase, start + 1)
    for rx in _CLAIM_RXS:
        if _exit_zero_is_mixed(rx, text_lower):
            continue
        for m in rx.finditer(text_lower):
            if _suppression(text_lower, m.start(), m.end()) is None:
                ph = m.group(0).strip()
                k = _claim_kind(ph)
                if k not in kinds:
                    kinds.add(k)
                    out.append((m.start(), ph))
    return [ph for _, ph in sorted(out)]


# The ONE writer whose exit codes this gate believes. It runs the command itself and
# records `$?` measured DIRECTLY, plus the clone, HEAD, output hash and output tail.
_MEASURED_BY = "bin/nostromo-rerun-receipt.sh"


_KILLED_CODES = (124, 130, 137, 143)


def _receipt_quality(r: dict, code) -> str:
    """'green' | 'negative' | 'red' | 'unusable' | 'unmeasured'.

    MEASURED-ONLY (adversary panel wf_aba10f2a-2e0 L2F1, critical, 2026-09-23). This gate
    is BLOCKING, and the only thing that discharges it is a receipt. It used to take a
    receipt's `exit_code` -- or, failing that, a `verdict` word -- exactly as TYPED into
    reruns.jsonl, so the gate was only as honest as whoever typed the row. It went wrong on
    the first use that mattered: the XO's re-run of #7905 printed `flutter test rc=1`
    (the zero-leak governance test failed to load) and the hand-typed receipt said
    `"exit_code": 0`, while its own prose said "1 failed-to-load". [S1.4] was then marked
    done in MASTER_PLAN on the strength of it.

    So a receipt now counts only when `bin/nostromo-rerun-receipt.sh` wrote it: that script
    runs the command and records the exit status itself. A hand-typed row (no
    `written_by`) is 'unmeasured': reported, never green -- whatever its exit_code or
    verdict says. The verdict-prose fallback that used to read "CORROBORATED" as green is
    gone for the same reason: a typed word is not a measurement.

    Within a measured row: a self-receipt (independence == "self": the claimant re-ran
    itself) and an oracle mismatch (the command run is not the command claimed, so its exit
    code is no verdict on the claim as stated) are 'unusable'. Otherwise exit 0 is green and
    any other exit is negative.

    LIMIT, stated plainly: `written_by` is itself a field in a local file. This raises the
    bar from "type a 0" to "forge a whole row, output hash and all"; it is not
    cryptographic, the same trust boundary as the wrapper's own `by` field.

    THE ORACLE IS NOT OPTIONAL (panel wf_c9afd330-240 C1, reproduced). The wrapper only
    checked the oracle when `--claimed-cmd` was volunteered, so `-- true` with no
    `--claimed-cmd` wrote a measured, exit-0 receipt that discharged a claim it never
    re-ran. A measured row is now usable only when it states the claimed command AND the
    command it actually ran CONTAINS that claimed command verbatim (a wrapper that adds
    assertions around the claimed command is fine; `true` is not). See _oracle_problem.
    """
    if str(r.get("written_by", "")).strip() != _MEASURED_BY:
        return "unmeasured"
    # A WAIVER (C2, panel wf_0139ed28-138) is an explicit decision not to re-run a claim, written
    # by `nostromo-rerun-receipt.sh --waive`. It is never a re-run and never green: it only stops
    # an expired, uncorroborated claim from being reported, and is listed on its own line.
    # A WITHDRAWAL (panel3ced:C0/C1, OD-64): voids earlier waivers on the same ref (and, when it
    # carries claim_ts, only the waiver pinned to that claim). Written by `--withdraw-waiver`.
    if r.get("withdraws_waivers") is True:
        return "withdrawal" if r.get("written_by") == _MEASURED_BY else "unmeasured"
    if r.get("waived") is True:
        return "waived"
    # An ARTIFACT-READ (the approved method's part (c), panel41f9:C9): the XO read the committed
    # evidence of a MERGED, EVIDENCE-ONLY PR at its merge commit. Never a re-run; listed on its
    # own ARTIFACT-READ line. The wrapper refuses to write one for a PR that changed code.
    if r.get("artifact_read") is True:
        return "artifact_read" if (r.get("evidence_only") is True and r.get("artifacts")) else "unusable"
    if str(r.get("independence", "")).strip().lower() == "self" or _oracle_problem(r):
        return "unusable"
    # A RED-HALF receipt (`--expect red`, panel wf_16fc904b-e18 K6) re-ran the test on the
    # PRE-fix tree, where failing is the expected outcome. It is evidence about the claim's RED
    # half, never a green re-run: it must not discharge a green claim, and its non-zero exit is
    # not a negative verdict on one. It is counted and listed on its own line instead.
    if str(r.get("expect", "")).strip().lower() == "red":
        return "red"
    if code == 0:
        return "green"
    # A re-run stopped by a signal or a timeout (124 timeout, 130 SIGINT, 137 SIGKILL, 143 SIGTERM)
    # never finished, so it measured nothing: it is no verdict on the claim, not a failed test
    # (tick1417:pr7947-rerun-refused-cmd-not-named: two SIGTERM-killed runs refuted #7947 for days).
    if code in _KILLED_CODES:
        return "unusable"
    if code is not None:
        return "negative"
    return "unusable"


def _oracle_problem(r: dict) -> str:
    """'' when the receipt's re-run provably ran the claimed command, else why not.

    Old rows parse unchanged: a row with no `claimed_cmd` is 'unstated'. The row's own
    `oracle_mismatch: true` is still honoured (the writer saw a mismatch), so a row can only
    lose usability here, never gain it."""
    claimed = str(r.get("claimed_cmd") or "").strip()
    if not claimed:
        return "unstated"
    if claimed not in str(r.get("cmd") or "") or r.get("oracle_mismatch") is True:
        return "mismatch"
    # panel4e9b:C6 (1): `cargo test ... --no-run` compiles the tests and runs none, yet contains the
    # claimed `cargo test ...` text and exits 0. A compile-only re-run is no verdict on a test claim.
    if _NO_RUN_RX.search(str(r.get("cmd") or "")) and not _NO_RUN_RX.search(claimed):
        return "no-run"
    return ""


_NO_RUN_RX = re.compile(r"(?:^|\s)--no-run(?=\s|$|[;&|)])")


# The check KINDS a receipt's re-run actually performed, read from the command it states it
# re-ran (`claimed_cmd`, which _oracle_problem guarantees the run contains). A receipt clears only
# the claim kinds it performed: a shellcheck re-run is no verdict on "36/36 arms PASS", and a
# trivial command (`true`, `echo ok`) performs no check at all, so it clears nothing (adversary
# panel wf_8b4b380d-fc0 C1: `--claimed-cmd true -- true` discharged a PR's test claims).
_RECEIPT_KIND_RX = dict(_KIND_CHECK_RX)
_RECEIPT_KIND_RX["test"] = re.compile(
    r"\b(test|tests|check-?test|cargo\s*test|flutter\s*test|nextest|unit|integration|pytest)\b"
    r"|self-?test|test-[\w.-]+\.sh|_test\.(py|sh|dart)\b"
    # EXECUTING a script under a *harness* directory is a test run: "bash reports/w-aws/rehearsal-harness/run.sh
    # --all" asserts every scenario outcome ("13/13 PASS"). Only an execution counts (bash/sh prefix or ./), so
    # `shellcheck .../rehearsal-harness/run.sh` stays a lint and never clears a test claim (panel wf_8b4b380d-fc0 C1).
    r"|(?:\b(?:bash|sh)\s+|\./)[\w./-]*harness[\w.-]*/[\w.-]+\.sh\b", re.I)
# A read of GitHub's own CI record: `gh pr checks`, or bin/nostromo-main-ci-at.py for a claim that
# main CI was green at a time. It covers only a 'generic' claim (a claim ABOUT ci, e.g. "ci green");
# it is never a test, lint or gate re-run, so it clears nothing else (OD-61).
_RECEIPT_KIND_RX["ci"] = re.compile(r"\bgh\s+pr\s+checks\b|(?:^|[\s/])nostromo-main-ci-at\.py\b", re.I)
# A gate re-run executes the repo's own `scripts/check-*` scripts. A selftest harness is a test
# run, not a gate run, so it is excluded here.
# A measured SECOND REVIEW of a dev-gate skill verdict (Phase 0 completion option A, 2026-09-28): `claude -p`
# runs the review skill the claim names, and the same claimed command pipes its output into a grep for a
# PASS verdict, so the measured exit code IS the verdict (0 only when VERDICT=PASS is printed). A review run
# with no verdict grep measures nothing about the verdict and performs no check.
_REVIEW_SKILL_LABEL_RX = {
    "check-your-plan": r"\bplan-check\b", "dev-check-plan": r"\bplan-check\b",
    "check-your-work": r"\bcheck[_-]your[_-]work\b", "check-gaps": r"\bcheck[_-]gaps\b",
}
_RECEIPT_KIND_RX["review"] = re.compile(
    r"\bclaude\b[^|]*\s-p\b[^|]*/(?:check-your-plan|dev-check-plan|check-your-work|check-gaps)\b[^|]*"
    r"\|\s*grep\b[^|]*verdict=pass", re.I)
_RECEIPT_KIND_RX["gates"] = re.compile(
    r"scripts/(?:check-(?![\w.-]*self-?test)[\w.-]+|[\w.-]*validator[\w.-]*)\.(?:py|sh)\b"
    r"|local-gates\.tsv\s+kernel\b", re.I)


# `cargo xtask ci` is the samplecluster repo's own CI aggregate (tools/xtask/src/ci.rs, SEAM-01 §3.21): it runs
# `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets`, `cargo test --workspace --locked`
# and the feature-package clippy and tests, then the repo's check-* steps, and exits non-zero when any
# step fails. Its name carries none of the kind words, so the train's receipts for it cleared no kind.
_XTASK_CI_RX = re.compile(r"(?:^|[\s/])cargo\s+xtask\s+ci\b")
_XTASK_CI_KINDS = frozenset({"test", "clippy", "fmt"})


def _receipt_kinds(r: dict) -> set:
    cmd = str(r.get("claimed_cmd") or "")
    kinds = {k for k, rx in _RECEIPT_KIND_RX.items() if rx.search(cmd)}
    if _XTASK_CI_RX.search(cmd):
        kinds |= _XTASK_CI_KINDS
    return kinds


def _claim_kinds(c: dict) -> set:
    """The kinds a claim needs cleared. A PR claim lists every kind its body asserted; a
    decision-log claim has one phrase."""
    ks = set(c.get("kinds") or [_claim_kind(c.get("phrase", ""))])
    return ks or {"generic"}


# When the branch cannot name the claiming lane (this plan's `prd-*` branches), the only
# re-runner that is independent by construction is the XO: a lane's own receipt would be the
# claimant corroborating itself (panel wf_8b4b380d-fc0 C1).
_INDEPENDENT_WHEN_CLAIMANT_UNKNOWN = {"xo", "controller"}


# --- C2 (adversary panel wfda50): a re-run must cover the CODE the PR changed ----------------------
# A receipt used to discharge a PR claim whatever tree it ran in. The XO's receipt for sampleproject
# #8029 re-ran `cargo test` in tools/haos-ctl, while #8029's main change was 649 lines in
# tools/haos-cluster-config-installer plus its integration tests, none of which were re-run; the
# claim still read as corroborated. So a PR claim now lists its CODE ROOTS: for every changed file
# (docs and images excluded), the nearest directory at the merge commit holding a build manifest
# (Cargo.toml, pubspec.yaml, package.json, pyproject.toml, go.mod). A receipt covers a root when the
# directory it ran in (its `tree_prefix`, recorded by bin/nostromo-rerun-receipt.sh) is that root or
# an ancestor of it. The claim clears only when its receipts cover EVERY root.
# A receipt written before the wrapper recorded `tree_prefix` gets one derived from its `clone` path
# while that path still exists; one whose tree is gone keeps the old behaviour (covers all) and is
# counted on the verdict line as coverage-unknown, never silently.
_MANIFESTS = ("Cargo.toml", "pubspec.yaml", "package.json", "pyproject.toml", "go.mod")
_NON_CODE_RX = re.compile(r"\.(?:md|txt|png|jpe?g|gif|svg|webp|pdf|csv)$|(?:^|/)(?:docs?|Documentation)/", re.I)
_COV_STATS = {"coverage_unknown": 0, "roots_unavailable": []}
_ROOTS_CACHE: dict = {}
_PREFIX_CACHE: dict = {}
_REPO_DIRS = None


def _repo_dirs() -> dict:
    """slug (lowercase) -> local clone dir, from floor-config (execution_repo_dir + also_audit_repos)."""
    global _REPO_DIRS
    if _REPO_DIRS is not None:
        return _REPO_DIRS
    out = {}
    try:
        cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
    except Exception:
        cfg = {}
    dirs = []
    if cfg.get("execution_repo_dir"):
        out[str(EXEC_REPO).lower()] = str(cfg["execution_repo_dir"])
    for a in cfg.get("also_audit_repos") or []:
        d = (a.get("dir") or a.get("path")) if isinstance(a, dict) else a   # either key, as unmerged-work reads them
        if d:
            dirs.append(str(d))
    for d in dirs:
        try:
            url = subprocess.run(["git", "-C", d, "config", "--get", "remote.origin.url"],
                                 capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            continue
        m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url)
        if m:
            out.setdefault(m.group(1).lower(), d)
    _REPO_DIRS = out
    return out


def _git_lines(d: str, *args) -> list:
    """stdout lines of `git -C d args`, or None when git fails (the caller reports it)."""
    try:
        p = subprocess.run(["git", "-C", d, *args], capture_output=True, text=True, timeout=60)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    return [ln for ln in p.stdout.splitlines() if ln]


def _code_roots_at(changed: list, manifest_dirs: set) -> set:
    """Nearest manifest directory ('' = repo root) of each changed code file; files under no
    manifest are dropped (no build re-runs them)."""
    roots = set()
    for f in changed:
        if _NON_CODE_RX.search(f):
            continue
        parts = f.split("/")[:-1]
        while True:
            cand = "/".join(parts)
            if cand in manifest_dirs:
                roots.add(cand)
                break
            if not parts:
                break
            parts.pop()
    return roots


def _pr_code_roots(c: dict):
    """The code roots claim `c` changed, or None when they cannot be computed (not a PR claim,
    no local clone, the merge commit absent locally)."""
    if not c.get("number"):
        return None
    sha = next((r for r in c.get("refs") or [] if _is_hex(r) and len(r) >= 40), None)
    d = _repo_dirs().get(str(c.get("repo") or EXEC_REPO).lower())
    if not sha or not d:
        return None
    if sha in _ROOTS_CACHE:
        return _ROOTS_CACHE[sha]
    changed = _git_lines(d, "diff", "--name-only", sha + "^1", sha)
    files = _git_lines(d, "ls-tree", "-r", "--name-only", sha)
    if changed is None or files is None:
        _COV_STATS["roots_unavailable"].append(c.get("label"))
        _ROOTS_CACHE[sha] = None
        return None
    mdirs = {("/".join(f.split("/")[:-1])) for f in files if f.rsplit("/", 1)[-1] in _MANIFESTS}
    roots = _code_roots_at(changed, mdirs)
    _ROOTS_CACHE[sha] = roots
    return roots


def _receipt_prefix(raw: dict):
    """The repo-relative directory a receipt ran in ('' = repo root), or None if unknown."""
    p = raw.get("tree_prefix")
    if isinstance(p, str):
        return p.strip("/")
    clone = raw.get("clone")
    if not clone or not isinstance(clone, str):
        return None
    if clone in _PREFIX_CACHE:
        return _PREFIX_CACHE[clone]
    out = _git_lines(clone, "rev-parse", "--show-prefix") if os.path.isdir(clone) else None
    val = None
    if out is not None:
        val = (out[0] if out else "").strip("/")
    _PREFIX_CACHE[clone] = val
    return val


def _roots_covered(prefix, roots: set) -> set:
    if prefix is None:
        return set(roots)
    if prefix == "":
        return set(roots)
    return {r for r in roots if r == prefix or r.startswith(prefix + "/")}

# --- C3 (adversary panel wf_0139ed28-138): a re-run must reproduce the COUNT the claim stated ----
# ExampleOrg-deployment#209's body claimed "census 22/22"; the XO's measured re-run printed
# "21/21 passed" with exit 0, and the gate discharged the claim, because exit 0 was the whole
# verdict. A re-run that contradicts the claim's own numbers is not corroboration. So when the
# claim text carries a pass count and the receipt's recorded output tail carries one, the two
# must share at least one value; otherwise the receipt is reported as a count-mismatch and does
# not discharge. Absent counts on either side, a receipt is judged as before.
# A ratio N/M (N <= M, not part of a date or path) counts N passed; "N passed" / "N tests pass"
# counts N. Any overlap between the two sets is agreement, so a PR body listing several suites
# is not contradicted by a re-run of one of them. The gap between N and 'passed' is spaces or
# tabs only, never a newline: '\\s+' let 'runner exit 1' followed by a '  PASS' line read as
# '1 passed' and reported a correct 8/8 re-run of sampleproject #8026 as a COUNT-MISMATCH
# (escalation tick-i7-parser-false-matches).
_RX_COUNT_RATIO = re.compile(r"(?<![\d/.:])(\d{1,6})\s*/\s*(\d{1,6})(?![\d/.:])")
_RX_COUNT_PASSED = re.compile(
    r"\b(\d{1,6})[ \t]+(?:(?:unit|integration|e2e)[ \t]+)?(?:tests?[ \t]+|arms?[ \t]+|checks?[ \t]+|cases?[ \t]+|gates?[ \t]+)?"
    r"pass(?:ed|es|ing)?\b", re.I)


def _pass_counts(text) -> set:
    """The pass counts a text states: N from each N/M ratio (N <= M, M > 0) and each 'N passed'."""
    out = set()
    s = str(text or "")
    for m in _RX_COUNT_RATIO.finditer(s):
        n, tot = int(m.group(1)), int(m.group(2))
        if 0 < tot and n <= tot:
            out.add(n)
    for m in _RX_COUNT_PASSED.finditer(s):
        out.add(int(m.group(1)))
    return out


def _count_mismatch(c: dict, r: dict):
    """None when the claim and the receipt agree on a pass count (or either states none), else
    (claimed counts, re-run counts)."""
    claimed = _pass_counts(c.get("count_text") or c.get("text"))
    rerun = _pass_counts((r.get("raw") or {}).get("output_tail"))
    if claimed and rerun and not (claimed & rerun):
        return sorted(claimed), sorted(rerun)
    return None


# --- K0 (adversary panel wf_3da23902-b94): a PR claim is discharged only by a re-run of a
# check the PR itself NAMES. The C2 code-root test cannot see a wrong-subject re-run in a repo
# with no build manifests (ExampleOrg-deployment has none, so every changed file was dropped and
# any receipt covered the empty root set), and a receipt run from the repo root covers every
# root anywhere. So #264 (which never mentions test-entra-attach.sh) was discharged by a re-run
# of test-entra-attach.sh. Now the receipt's claimed_cmd must appear in the PR's own title or
# body: the whole command, or the file name of a script or path it runs.
_UNNAMED_CMDS = []
# Waivers voided by a later --withdraw-waiver row; printed on their own WITHDRAWN line.
_WITHDRAWN = []
# panelfbc0:C9: green re-runs that ran a DIFFERENT command after a measured re-run of the same
# claim failed (e.g. `shellcheck -S warning` after plain `shellcheck` failed). Never a discharge.
_WEAKENED = []
_KERNEL_CMD_RX = re.compile(r"local-gates\.tsv\s+kernel\b")
_KERNEL_CLAIM_RX = re.compile(r"\bkernel(?:\s+gates)?\W{0,6}\d+\s*/\s*\d+|\ball\s+\d+\s+kernel\s+gates\b"
                              r"|\bkernel(?:\s+gates)?\s+x\s*\d+\s+pass(?:ed)?\b")  # "kernel x5 PASS" (#8249)
_SCRIPT_TOKEN_RX = re.compile(r"\.(?:sh|py|ps1|rs|dart|js|ts|mjs|rb|pl)$", re.I)


def _cmd_named_in(claimed_cmd: str, text: str) -> bool:
    """True when `claimed_cmd` (or the file name of a script/path it runs) appears in `text`."""
    cc = " ".join(str(claimed_cmd or "").lower().split())
    t = " ".join(str(text or "").lower().split())
    if not cc or not t:
        return False
    if cc in t:
        return True
    # A measured second review names the check whose verdict the claim states: /check-your-plan for a
    # PLAN-CHECK verdict, /check-your-work for CHECK_YOUR_WORK, /check-gaps for CHECK_GAPS. A review of a
    # different skill does not name it.
    rv = re.search(r"/(check-your-plan|dev-check-plan|check-your-work|check-gaps)\b", cc)
    if rv and _RECEIPT_KIND_RX["review"].search(cc) and re.search(_REVIEW_SKILL_LABEL_RX[rv.group(1)], t):
        return True
    # "kernel 5/5 PASS" names the repo's kernel gate set: a re-run of every `kernel` row of the
    # manifest (bin/nostromo-rerun-manifest-gates.sh <manifest> kernel) is that check.
    if _KERNEL_CMD_RX.search(cc) and _KERNEL_CLAIM_RX.search(t):
        return True
    toks = cc.split(" ")
    # `cargo test -p haos-mcp`: the crate name in the body names the check.
    for i, tok in enumerate(toks[:-1]):
        if tok in ("-p", "--package"):
            crate = toks[i + 1].strip("'\"`")
            if len(crate) >= 4 and re.search(r"(?<![\w-])" + re.escape(crate) + r"(?![\w-])", t):
                return True
    for tok in toks:
        tok = tok.strip("'\"`()[]{},;")
        if "/" not in tok and not _SCRIPT_TOKEN_RX.search(tok):
            continue
        base = tok.rstrip("/").rsplit("/", 1)[-1]
        if len(base) >= 5 and base in t:
            return True
        # A body often names a check without its extension ("`check-python-version-floor` PASS").
        stem = _SCRIPT_TOKEN_RX.sub("", base)
        if len(stem) >= 8 and stem != base and re.search(r"(?<![\w-])" + re.escape(stem) + r"(?![\w-])", t):
            return True
    return False


_WRAPPER_WORDS = {"bash", "sh", "python3", "python", "env", "timeout", "nice", "command"}


def _pr_changed_files(c: dict):
    """The files PR claim `c` changed (from its merge commit in the local clone), or None."""
    sha = next((r for r in c.get("refs") or [] if _is_hex(r) and len(r) >= 40), None)
    d = _repo_dirs().get(str(c.get("repo") or EXEC_REPO).lower())
    if not sha or not d:
        return None
    out = _git_lines(d, "diff", "--name-only", sha + "^1", sha)
    return set(out) if out is not None else None


def _tool_run_on_diff(claimed_cmd: str, c: dict) -> bool:
    """A lint claim about the PR's own diff ("shellcheck clean") names no files. A re-run of the
    tool the body names, over files the PR changed and nothing else, is that check."""
    toks = [t.strip("'\"`") for t in str(claimed_cmd or "").split()]
    toks = [t for t in toks if t]
    while toks and toks[0] in _WRAPPER_WORDS:
        toks.pop(0)
    if not toks or "/" in toks[0]:
        return False
    tool = toks[0].lower()
    text = str(c.get("count_text") or c.get("text") or "").lower()
    if len(tool) < 4 or not re.search(r"(?<![\w-])" + re.escape(tool) + r"(?![\w-])", text):
        return False
    paths = [t for t in toks[1:] if "/" in t and not t.startswith("-")]
    if not paths:
        return False
    changed = _pr_changed_files(c)
    return bool(changed) and all(pth.lstrip("./") in changed for pth in paths)


_HEAD_MISMATCHES = []


def _head_problem(c: dict, raw: dict) -> str:
    """'' when the receipt ran on a tree that contains the PR's code, else why not
    (panel4e9b:C6 (3): a receipt's head_sha was never compared with the claim, so a re-run at an
    unrelated HEAD discharged it). Applies to PR claims only. The receipt's head must be the PR's
    head commit or its merge commit, or descend from one of them. A squash merge does not descend
    from the PR head, which is why the merge commit is accepted too.

    Fails CLOSED once the repo has a local clone configured (floor-config): a receipt with no
    head_sha, or heads that clone cannot resolve, does not discharge a PR claim. With no clone
    configured (the hermetic self-test fixtures) there is nothing to compare against."""
    return _head_check(c, raw)[0]


def _head_check(c: dict, raw: dict) -> tuple:
    """-> (problem, verified): `problem` is _head_problem's answer; `verified` is True only when git
    POSITIVELY showed the receipt's head is the PR head / merge commit, descends from one, or has its
    tree. The head is resolved in the configured clone and, when it is a git dir, in the receipt's own
    `clone`: a build-train receipt's head_sha is the train's union commit, which exists only in the
    train's clone (panelwfa722de:M4: d0acd582 for #428/#429 lives only in /var/tmp/samplecluster-train/repo).
    A full PR sha that is an ancestor of the union there is the PR's code whichever clone shows it."""
    if c.get("number") is None:
        return "", False
    bases = [str(x).strip().lower() for x in (c.get("merge_sha"), c.get("head_sha")) if x]
    if not bases:
        return "", False   # the claim carries no commit to compare against (old fetch shape)
    d = _repo_dirs().get(str(c.get("repo") or EXEC_REPO).lower())
    if not d:
        return "", False   # no local clone of this repo is configured (hermetic fixtures): cannot compare
    rh = str(raw.get("head_sha") or "").strip().lower()
    if not rh:
        return "no-head: the receipt records no head_sha", False
    dirs = [d]
    rc_dir = str(raw.get("clone") or "")
    if rc_dir and os.path.realpath(rc_dir) != os.path.realpath(d) and os.path.isdir(rc_dir):
        dirs.append(rc_dir)
    unknown = 0
    for b in bases:
        if rh.startswith(b[:9]) or b.startswith(rh):
            return "", True
        rcs = []
        for gd in dirs:
            try:
                p = subprocess.run(["git", "-C", gd, "merge-base", "--is-ancestor", b, rh],
                                   capture_output=True, text=True, timeout=30)
            except Exception:
                rcs.append(None)
                continue
            if p.returncode == 0:
                return "", True
            rcs.append(p.returncode)
            # A retro review re-applies the PR commit onto its parent (worktree at M^, cherry-pick M), which
            # makes a new commit with the SAME tree as M. Same tree is the same code, so it counts.
            try:
                t1 = subprocess.run(["git", "-C", gd, "rev-parse", "--verify", "-q", rh + "^{tree}"],
                                    capture_output=True, text=True, timeout=30)
                t2 = subprocess.run(["git", "-C", gd, "rev-parse", "--verify", "-q", b + "^{tree}"],
                                    capture_output=True, text=True, timeout=30)
                if t1.returncode == 0 and t2.returncode == 0 and t1.stdout.strip() \
                        and t1.stdout.strip() == t2.stdout.strip():
                    return "", True
            except Exception:
                pass
        if 1 not in rcs:
            unknown += 1
    if unknown == len(bases):
        return f"unverifiable: {' or '.join(dirs)} cannot resolve head {rh[:9]} or the PR commits", False
    return (f"wrong-head: the re-run ran at {rh[:9]}, which contains neither the PR head nor its merge commit",
            False)


def _norm_cmd(cmd) -> str:
    return " ".join(str(cmd or "").split())


def _weakens(failed: str, green: str) -> bool:
    """panelfbc0:C9: is `green` the failed check re-run with different options? True when the
    commands differ and every non-option word of `failed` (program, script, files) appears in
    `green`: `shellcheck -S warning a.sh` after `shellcheck a.sh` failed, or `cargo test` after
    `cargo test --features x` failed. Then only the identical command passing later clears it."""
    if not failed or not green or failed == green:
        return False
    need = {t for t in failed.split() if not t.startswith("-")}
    return bool(need) and need <= set(green.split())


def _discharge(c: dict, green: list, linked_refs: set, self_receipts: list, count_mismatches=None,
               uncovered_roots=None, negatives=None, counted=None):
    """Does the set of GREEN measured receipts clear claim `c`? -> (ok, kinds_covered).

    A receipt counts when it names one of the claim's refs, post-dates the claim, is not the
    claimant re-running itself (and, when the branch names no claimant, was run by the XO),
    and it clears only the check kinds its own re-run command performed. The claim is cleared
    once every kind it asserted is covered (panel wf_8b4b380d-fc0 C1).

    `counted`, when given, receives every receipt that passed every filter and counted toward the kind coverage (the
    superseded count-mismatch label is written only from one of these that printed a count the claim states)."""
    ok = False
    need = _claim_kinds(c)
    covered = set()
    # C2: the code roots the PR changed; empty/None = no coverage constraint (docs-only, not a PR).
    roots = _pr_code_roots(c) or set()
    covered_roots = set()
    _unknown_counted = False
    for r in green:
        hit = next((rr for rr in r["refs"] if _ref_match(rr, c["refs"])), None) if _pin_ok(r, c) else None
        if hit is None:
            continue
        linked_refs.add(hit)
        if c["ts_dt"] is not None:
            # A merged PR's claim is dated by its MERGE, so the XO's pre-merge re-run of the PR's own
            # code (a merged-tree receipt, a build-train run before the merge) predates it by design
            # (panelwf8fa802:M3, panelwf77a890:K0: #76's receipt 1 min before its merge never counted).
            # The order is waived only when git shows the receipt ran on a tree holding the PR's code;
            # the head check below still applies to every receipt.
            if (r["ts"] is None or r["ts"] < c["ts_dt"]) and not _head_check(c, r.get("raw") or {})[1]:
                continue  # re-run predates the claim: proves nothing
        # panelfbc0:C9: once a measured re-run of this claim FAILED, only the SAME command passing
        # later clears it (the tree changed). A different, weaker command (`shellcheck -S warning`
        # after `shellcheck` failed) is not a re-run of the refuted claim.
        # "The same check" = every non-option word of the failed command (program + files) is in the
        # green one, but the commands differ: the options changed. A green run of a different script
        # or tool on the same claim is a different check and is not affected.
        _rc = _norm_cmd((r.get("raw") or {}).get("cmd"))
        _wk = [n for n in (negatives or [])
               if _pin_ok(n, c) and any(_ref_match(rr, c["refs"]) for rr in n["refs"])
               and _weakens(_norm_cmd((n.get("raw") or {}).get("cmd")), _rc)]
        if _wk:
            _WEAKENED.append({"claim": c["label"], "cmd": _rc[:80], "by": r.get("by"),
                              "ts": (r.get("raw") or {}).get("ts"),
                              "failed": _norm_cmd((_wk[-1].get("raw") or {}).get("cmd"))[:80]})
            continue
        if c.get("claimant") is None and re.sub(r"[^a-z]", "", str(r.get("by") or "").lower()) \
                not in _INDEPENDENT_WHEN_CLAIMANT_UNKNOWN:
            self_receipts.append({
                "claim": c["label"], "claimant": None, "by": r.get("by"),
                "why": "claimant unknown (branch names no lane), so only an XO re-run is "
                       "independent by construction",
            })
            continue
        # INDEPENDENCE, ENFORCED. This rule was documented in this file's own header
        # ("by — who ran it; must NOT be the pane that made the claim") and no code
        # applied it, so the claimant could corroborate itself and read as green. That
        # is the same shape as a check that passes when pointed at itself. A re-run by
        # the claimant proves the claimant can repeat itself; it is not a second
        # observation, which is the entire point of this instrument.
        if _same_actor(r.get("by"), c.get("claimant")):
            self_receipts.append({
                "claim": c["label"], "claimant": c.get("claimant"), "by": r.get("by"),
                "why": "re-run by the claimant — not a second observation",
            })
            continue
        # C3: a re-run whose output states a different pass count than the claim did is no
        # corroboration of it (claimed 22/22, re-run printed 21/21).
        # A BUILD-TRAIN row (bin/nostromo-rerun-receipt.sh with several --claim-ref, one run for N
        # claims) is held to the SAME count check: its output tail is the whole run's, which is no
        # verdict on one member's stated count. The rule is not relaxed for it; the train's run_id is
        # only carried into the report so the fix (re-run that member alone) is obvious.
        mm = _count_mismatch(c, r)
        if mm is not None:
            if count_mismatches is not None:
                _raw = r.get("raw") or {}
                count_mismatches.append({"claim": c["label"], "claimed": mm[0], "rerun": mm[1],
                                         "by": r.get("by"), "ts": _raw.get("ts"),
                                         "run_id": _raw.get("run_id"), "group_size": _raw.get("group_size")})
            continue
        # panel4e9b:C6 (3): the re-run must have run on a tree that contains the PR's code.
        hp = _head_problem(c, r.get("raw") or {})
        if hp:
            _HEAD_MISMATCHES.append({"claim": c["label"], "why": hp, "by": r.get("by"),
                                     "ts": (r.get("raw") or {}).get("ts")})
            continue
        # K0: a PR claim is re-run only by a check the PR itself names.
        _cc = (r.get("raw") or {}).get("claimed_cmd")
        if c.get("number") is not None and not _cmd_named_in(_cc, c.get("count_text") or c.get("text")) \
                and not _tool_run_on_diff(_cc, c):
            _UNNAMED_CMDS.append({"claim": c["label"], "cmd": str((r.get("raw") or {}).get("claimed_cmd") or "")[:80],
                                  "by": r.get("by"), "ts": (r.get("raw") or {}).get("ts")})
            continue
        # CODE COVERAGE (C2): this receipt covers only the code roots under the tree it ran in.
        if roots:
            pref = _receipt_prefix(r["raw"])
            if pref is None and not _unknown_counted:
                _COV_STATS["coverage_unknown"] += 1
                _unknown_counted = True
            got = _roots_covered(pref, roots)
            if not got:
                if uncovered_roots is not None:
                    uncovered_roots.append({"claim": c["label"], "tree": pref, "roots": sorted(roots)})
                continue
            covered_roots |= got
        # KIND COVERAGE: this receipt clears only the kinds its re-run performed.
        covered |= _receipt_kinds(r["raw"])
        if counted is not None:
            counted.append(r)
        # An unparsed verdict names the command that produced it on its own line: an XO re-run whose
        # claimed_cmd IS that quoted command covers every kind the fallback assigned. Exact match only,
        # and only from the XO, so a lane cannot quote `true` next to "13/13" and clear itself.
        _vc = c.get("verdict_cmds") or []
        if _vc and str(r["raw"].get("claimed_cmd") or "").strip() in _vc \
                and re.sub(r"[^a-z]", "", str(r.get("by") or "").lower()) in _INDEPENDENT_WHEN_CLAIMANT_UNKNOWN:
            covered |= need
        want = need - _ANY_RERUN_KINDS
        if ((want and want <= covered) or (not want and covered)) and covered_roots >= roots:
            ok = True
            break
    if not ok and roots and covered and not (covered_roots >= roots) and uncovered_roots is not None:
        uncovered_roots.append({"claim": c["label"], "tree": "partial",
                                "roots": sorted(roots - covered_roots)})
    return ok, covered


MIN_WAIVER_REASON_CHARS = 40
_WAIVER_WRITERS_WHEN_CLAIMANT_UNKNOWN = _INDEPENDENT_WHEN_CLAIMANT_UNKNOWN | {"operator"}


def _waiver_for(c: dict, waivers: list):
    """The waiver row that covers claim `c`, or None. A waiver counts when it names one of the
    claim's refs, post-dates the claim, gives a reason of >= MIN_WAIVER_REASON_CHARS, and is not
    the claimant waiving itself (when the claimant is unknown, only the XO / operator may waive).
    The NEWEST covering waiver wins, so a later waiver replaces a void one instead of hiding behind
    it (escalation panel35f5:C4: a 14:43 waiver the XO had declared void kept being printed as the
    reason a claim was discharged, after the claim had been re-run)."""
    _order = sorted(enumerate(waivers), reverse=True,
                    key=lambda iw: (iw[1]["ts"] is not None, iw[1]["ts"] or 0, iw[0]))
    for _, w in _order:
        if not _pin_ok(w, c) or not any(_ref_match(rr, c["refs"]) for rr in w["refs"]):
            continue
        if c["ts_dt"] is not None and (w["ts"] is None or w["ts"] < c["ts_dt"]):
            continue
        if len(str(w["raw"].get("reason") or "").strip()) < MIN_WAIVER_REASON_CHARS:
            continue
        by = w.get("by")
        if c.get("claimant") is None:
            if re.sub(r"[^a-z]", "", str(by or "").lower()) not in _WAIVER_WRITERS_WHEN_CLAIMANT_UNKNOWN:
                continue
        elif _same_actor(by, c.get("claimant")):
            continue
        return w
    return None


# --- OPERATOR RULINGS: an exact, committed, reviewed list (OD-69; OD-70/OD-71 are added by the XO later) -------
# ROUND 3 of observer PR #969, the XO's two-strike reframe (2026-09-29). Two rounds of GENERAL rules each opened new
# holes: a `--ruling` log row cleared any claim on `ls` / `/bin/true` / `env true` evidence, a bare-digit ref ("5")
# bound unrelated claims to an OD line, and a command merely NAMING a test script (or `cat old.log || bash script`)
# counted as a test run. OD-68 held because it became an exact reviewed list, so rulings are one too.
#
# An operator ruling is ONE ENTRY in bin/nostromo-operator-rulings.json, committed beside this file and changed only by
# a reviewed PR. There is NO other way to record one: the wrapper has no --ruling mode, a `ruling` row in reruns.jsonl
# counts for nothing, and there is no environment override of the file's path. An entry clears a claim ONLY when:
#   - its claim matches EXACTLY: the same set of refs, the same claim_ts string and the same phrase;
#   - every evidence item names EXACTLY ONE reruns.jsonl row by its ts, and that row has the entry's claimed_cmd and
#     head_sha verbatim, was written by the wrapper, exited 0, is a real re-run (not a waiver / withdrawal /
#     artifact-read / red-half / self row), passes the oracle, post-dates the claim, and post-dates EVERY measured
#     FAILED re-run (pins ignored) on the claim's refs, or on the refs of any other claim that shares a ref with it (so
#     a refutation recorded on the lane's row still counts against the PR form of the same claim);
#   - the kinds the claim needs are covered by real re-runs plus the entry's own `covers_kinds`, nothing more.
# Anything else prints RULING-REJECTED with the reason and clears nothing. A file that exists but does not parse
# prints RULINGS-UNREADABLE and clears nothing (fail closed).
RULINGS_FILE = pathlib.Path(__file__).resolve().with_name("nostromo-operator-rulings.json")
_RULINGS_UNREADABLE = []


def _load_rulings() -> list:
    """The committed entries, or [] (with the reason in _RULINGS_UNREADABLE when the file exists but is unusable)."""
    _RULINGS_UNREADABLE.clear()
    if not RULINGS_FILE.is_file():
        return []
    try:
        doc = json.loads(RULINGS_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — any parse failure clears nothing
        _RULINGS_UNREADABLE.append(f"{RULINGS_FILE.name} does not parse: {type(exc).__name__}: {exc}"[:200])
        return []
    rows = doc.get("rulings") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        _RULINGS_UNREADABLE.append(f"{RULINGS_FILE.name} has no 'rulings' list")
        return []
    return rows


def _entry_problem(e) -> str:
    """'' when a rulings-file entry is well formed, else why not (a malformed entry clears nothing)."""
    if not isinstance(e, dict):
        return "the entry is not an object"
    if not re.fullmatch(r"OD-\d{1,5}", str(e.get("od") or "")):
        return f"'{e.get('od')}' is not an OD-<n> id"
    cl = e.get("claim")
    if not isinstance(cl, dict) or not isinstance(cl.get("refs"), list) or not cl["refs"] \
            or not all(isinstance(x, str) and x.strip() for x in cl["refs"]):
        return "claim.refs must be a non-empty list of strings"
    for k in ("claim_ts", "phrase"):
        if not isinstance(cl.get(k), str) or not cl[k].strip():
            return f"claim.{k} must be a non-empty string"
    ck = e.get("covers_kinds")
    if not isinstance(ck, list) or not ck or not all(isinstance(x, str) and x.strip() for x in ck):
        return "covers_kinds must be a non-empty list of kind names"
    ev = e.get("evidence")
    if not isinstance(ev, list) or not ev:
        return "names no evidence receipt"
    for it in ev:
        if not isinstance(it, dict) or not all(isinstance(it.get(k), str) and it[k].strip()
                                               for k in ("ts", "claimed_cmd", "head_sha")):
            return "every evidence item needs ts, claimed_cmd and head_sha"
    if not str(e.get("label") or "").strip():
        return "carries no label"
    if len(str(e.get("reason") or "").strip()) < MIN_WAIVER_REASON_CHARS:
        return f"reason is under {MIN_WAIVER_REASON_CHARS} characters"
    return ""


def _entry_matches(e, c: dict) -> bool:
    """EXACT match only: the same set of refs, the same claim_ts string and the same phrase."""
    cl = e.get("claim") if isinstance(e, dict) else None
    if not isinstance(cl, dict) or not isinstance(cl.get("refs"), list) or not str(c.get("ts") or "").strip():
        return False                   # a claim without a timestamp can never be matched exactly
    return (set(map(str, cl["refs"])) == set(map(str, c.get("refs") or []))
            and str(cl.get("claim_ts")) == str(c.get("ts")) and str(cl.get("phrase")) == str(c.get("phrase")))


def _related_refs(c: dict, claims: list) -> set:
    """The claim's refs plus the refs of every other claim that shares one of them (one hop)."""
    mine = set(c.get("refs") or [])
    out = set(mine)
    for o in claims:
        if o is not c and mine & set(o.get("refs") or []):
            out |= set(o.get("refs") or [])
    return out


def _ruling_negatives(c: dict, claims: list, negatives: list) -> list:
    """Measured FAILED re-runs on any related ref, pins IGNORED: a ruling must post-date every one of them."""
    rel = _related_refs(c, claims)
    return [n for n in negatives or [] if any(rr in rel for rr in n["refs"])]


def _ruling_evidence_problem(c: dict, e: dict, receipts: list, negs: list, covered: set) -> str:
    """'' when entry `e` (already matched to claim `c` and well formed) clears it, else why not."""
    last_fail = max((n["ts"] for n in negs if n.get("ts") is not None), default=None)
    for it in e["evidence"]:
        ev = it["ts"].strip()
        rows = [r for r in receipts if str((r.get("raw") or {}).get("ts") or "") == ev]
        if len(rows) != 1:
            return f"evidence {ev} matches {len(rows)} reruns.jsonl rows (needs exactly 1)"
        r, raw = rows[0], rows[0]["raw"]
        if str(raw.get("written_by", "")).strip() != _MEASURED_BY:
            return f"evidence {ev} is hand-typed, not measured"
        if any(raw.get(k) for k in ("waived", "withdraws_waivers", "artifact_read", "ruling")):
            return f"evidence {ev} is not a re-run"
        if str(raw.get("expect", "")).strip().lower() == "red" or \
                str(raw.get("independence", "")).strip().lower() == "self":
            return f"evidence {ev} is a red-half or self receipt"
        if str(raw.get("claimed_cmd") or "") != it["claimed_cmd"]:
            return (f"evidence {ev} ran claimed_cmd {str(raw.get('claimed_cmd') or '')[:60]!r}, "
                    f"not the entry's {it['claimed_cmd'][:60]!r}")
        if str(raw.get("head_sha") or "") != it["head_sha"]:
            return f"evidence {ev} ran at head {str(raw.get('head_sha') or '')[:12]!r}, not the entry's {it['head_sha'][:12]!r}"
        op = _oracle_problem(raw)
        if op:
            return f"evidence {ev} fails the oracle ({op})"
        if r.get("exit_code") != 0 or isinstance(raw.get("exit_code"), bool):
            return f"evidence {ev} exited {raw.get('exit_code')!r}, not 0"
        if c["ts_dt"] is not None and (r["ts"] is None or r["ts"] < c["ts_dt"]):
            return f"evidence {ev} predates the claim"
        if last_fail is not None and (r["ts"] is None or r["ts"] <= last_fail):
            return f"evidence {ev} does not post-date the measured FAILED re-run at {last_fail.isoformat()}"
    need = _claim_kinds(c) - _ANY_RERUN_KINDS
    left = sorted(need - set(covered or ()) - set(e["covers_kinds"]))
    if left:
        return f"kinds still uncovered after the ruling: {', '.join(left)} (covers_kinds is {e['covers_kinds']})"
    return ""


def _unusable_why(r: dict) -> str:
    if str(r.get("independence", "")).strip().lower() == "self":
        return "self-receipt: the claimant re-ran itself, which is not a second observation"
    problem = _oracle_problem(r)
    if problem == "unstated":
        return "oracle unstated: no --claimed-cmd"
    if problem == "mismatch":
        return "oracle mismatch: the command re-run does not contain the command claimed"
    if problem == "no-run":
        return "compile-only re-run: the command ran with --no-run, so no test executed"
    if r.get("exit_code") in _KILLED_CODES:
        return f"killed run (exit {r.get('exit_code')}): stopped by a signal or timeout before it finished, so no verdict"
    return "measured row with no exit_code"


def _norm_ref(value) -> str:
    """Lowercase, drop a leading '#'/'pr' so '#296', 'PR 296' and '296' unify."""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    s = value.strip().lower().lstrip("#").strip()
    if s.startswith("pr"):
        s = s[2:].lstrip("#-: ").strip()
    return s


def _is_hex(s: str) -> bool:
    return len(s) >= 7 and all(c in "0123456789abcdef" for c in s)


def _refs_for(row, text: str) -> list:
    """Every identifier a receipt could legitimately cite for this claim."""
    refs = []
    for key in ("label", "pane", "pane_id"):
        try:
            val = row.get(key)
        except Exception:
            val = None
        if isinstance(val, str) and val.strip():
            refs.append(_norm_ref(val))
    for tok in RX_SHA.findall(text):
        low = tok.lower()
        if any(c in "abcdef" for c in low):  # a bare 7-digit number is not a sha
            refs.append(low)
    for num in RX_PR.findall(text):
        refs.append(_norm_ref(num))
    out = []
    for r in refs:
        if r and r not in out:
            out.append(r)
    return out


def _receipt_refs(r: dict) -> list:
    """Every identifier THIS receipt points at.

    `claim_ref` is the documented field, but the receipts the fleet actually
    writes name their subject in prose instead — `claim_source: "PR #376 (a92b757)"`,
    `claim: "w3: OP-7 COLS control is WIRED"`. Measured 2026-09-07: all four real
    receipts were quality=green, yet three carried an EMPTY ref and so could never
    link to anything. Harvest the same identifiers from that prose that a claim
    exposes, so a receipt written the way people actually write them still counts.
    """
    refs = []
    # `claim_ref` VERBATIM, but only when it is short enough to BE an identifier —
    # a pane label ("w4"), a bare number, a sha. When a writer puts an informative
    # sentence there, the whole sentence became one opaque ref that could never
    # equal anything: measured 2026-09-07, `claim_ref: "402 (1faab7c) — I1 and I3
    # given a subject they can fail on"` was reported as an orphan while the claim
    # it answers was sitting in the window keyed `402`. Every independent re-run
    # the controller did that day counted for nothing.
    val = _norm_ref(r.get("claim_ref"))
    if val and len(val) <= 40:
        refs.append(val)
    # SUBJECT fields only — what the receipt says it RE-RAN. Commentary fields
    # (`verdict`, `note`, `method`, `result`, `limits`, `caveat`) are deliberately
    # NOT harvested: a PR cited while explaining a result is context, not the
    # subject. Measured on the live corpus, harvesting them would have produced
    # FOUR false binds, including a receipt whose subject is #447 and whose prose
    # mentions #453 — precisely the "a receipt about one PR must not discharge
    # another" case. Tightness here is worth more than a few extra matches.
    prose = " ".join(
        str(r.get(k, ""))
        for k in ("claim_ref", "claim_source", "claim", "claimed", "target", "artifact")
    )
    for tok in RX_SHA.findall(prose):
        low = tok.lower()
        if any(c in "abcdef" for c in low):
            refs.append(low)
    for num in RX_PR.findall(prose):
        refs.append(_norm_ref(num))
    # A LEADING bare number in `claim_ref` — and ONLY there. `RX_PR` needs a `#`
    # or a literal "PR", so `claim_ref: "402 (1faab7c) — I1 and I3 given a subject
    # they can fail on"` lost its 402 entirely and orphaned. That field exists to
    # NAME the claim, so a number in its first position is unambiguous.
    #
    # Deliberately NOT applied to `claim` / `claim_source` prose: there a leading
    # number is as likely to be a count ("19 tests passed") as a PR, and binding
    # on it is how a matcher starts discharging claims nobody re-ran.
    lead = RX_LEAD_NUM.match(str(r.get("claim_ref") or "").strip())
    if lead:
        refs.append(_norm_ref(lead.group(1)))
    out = []
    for x in refs:
        if x and x not in out:
            out.append(x)
    return out


def _also_audit_repos() -> list:
    """[(owner/name, short tag, compiled include)] for floor-config `also_audit_repos`.

    The claim side used to query ONLY `execution_repo`, so a plan whose lanes ship to a second
    repo (here Lane C's ExampleOrg/sampleproject) had every green claim on that repo unexamined
    (adversary panel wf_38331e09-051 C4). unmerged-work already audits these repos, each with
    its own `branch_include`; this reads the same list. An entry with NO `branch_include` is
    skipped with a note: that repo is shared with other programmes, and unfiltered it would
    flag PRs this plan can never action. `NOSTROMO_I7_ALSO_AUDIT=0` disables the extra repos."""
    if os.environ.get("NOSTROMO_I7_ALSO_AUDIT", "1").strip() in ("0", "false", "no", "off"):
        return []
    try:
        cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
    except Exception:
        return []
    out = []
    for a in cfg.get("also_audit_repos") or []:
        d = (a.get("dir") or a.get("path")) if isinstance(a, dict) else a   # either key, as unmerged-work reads them
        pat = a.get("branch_include") if isinstance(a, dict) else None
        if not d or not pat:
            print(f"    NOTE: also_audit_repos entry {d!r} has no branch_include - not audited for claims")
            continue
        try:
            url = subprocess.run(["git", "-C", str(d), "config", "--get", "remote.origin.url"],
                                 capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            url = ""
        m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url)
        if not m:
            print(f"    NOTE: cannot resolve a GitHub repo for {d!r} - not audited for claims")
            continue
        slug = m.group(1)
        if slug.lower() == str(EXEC_REPO).lower():
            continue
        try:
            rx = re.compile(pat, re.I)
        except Exception as e:  # noqa: BLE001
            print(f"    WARN: branch_include for {slug} is not a valid regex ({e}) - not audited")
            continue
        out.append((slug, slug.split("/")[-1].lower(), rx))
    return out


def _fetch_prs(repo, now, window_h: float):
    """-> (prs, error-or-None) for PRs merged in the live window (GraphQL, every field)."""
    argv = _pr_fetch_argv(now, window_h, repo)
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001 — any failure is reported, never swallowed
        return None, f"gh unavailable: {e}"
    if out.returncode != 0:
        return None, f"gh exited {out.returncode}: {(out.stderr or '').strip()[:160]}"
    try:
        prs = json.loads(out.stdout or "[]")
    except Exception as e:  # noqa: BLE001
        return None, f"gh output unparseable: {e}"
    if not isinstance(prs, list):
        return None, f"merged-PR source is not a PR list ({type(prs).__name__})"
    return prs, None


# The C2 LOOK-BACK beyond the live window is read over REST, never GraphQL: the GraphQL budget is
# shared fleet-wide and ran out on 2026-09-24 (a 7-day `gh pr list` with statusCheckRollup is a
# costly GraphQL query), while the look-back needs only the PR list itself. REST lists closed PRs
# by most recently updated; a PR merged inside the look-back was updated no earlier than its merge,
# so paging stops at the first page whose last PR was updated before the look-back start.
_REST_MAX_PAGES = 30


_REST = None   # lib.RestGuard for this run (cache + budget); created on first use


def _rest():
    global _REST
    if _REST is None:
        _REST = lib.RestGuard()
    return _REST


REST_SKIPPED = "REST guard skipped the call"


def _gh_api_json(path: str, timeout: int = 60):
    """-> (json, None) or (None, error) for one REST GET through `gh api`. Every call passes the
    run's RestGuard first; a refused call is the error REST_SKIPPED (UNREAD, never a pass)."""
    if not _rest().allow():
        return None, REST_SKIPPED
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True,
                             timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return None, f"gh unavailable: {e}"
    if out.returncode != 0:
        return None, f"gh api exited {out.returncode}: {(out.stderr or '').strip()[:160]}"
    try:
        return json.loads(out.stdout or "null"), None
    except Exception as e:  # noqa: BLE001
        return None, f"gh api output unparseable: {e}"


def _fetch_prs_rest(slug: str, since, until):
    """PRs of `slug` merged in [since, until), over REST, shaped like `gh pr list --json` rows
    (no statusCheckRollup). -> (prs, error-or-None); a page cap reached before the look-back
    start is reported as truncation."""
    prs, last_updated = [], None
    for page in range(1, _REST_MAX_PAGES + 1):
        got, err = _gh_api_json(f"repos/{slug}/pulls?state=closed&sort=updated&direction=desc"
                                f"&per_page=100&page={page}")
        if err:
            return None, err
        if not isinstance(got, list):
            return None, f"REST pulls list for {slug} is not a list"
        if not got:
            return prs, None
        for p in got:
            if not isinstance(p, dict):
                continue
            m = _aware(lib.parse_ts(p.get("merged_at")))
            if m is None or not (since <= m < until):
                continue
            prs.append({"number": p.get("number"), "title": p.get("title") or "",
                        "body": p.get("body") or "", "mergedAt": p.get("merged_at"),
                        "mergeCommit": {"oid": p.get("merge_commit_sha") or ""},
                        "headRefName": (p.get("head") or {}).get("ref") or "",
                        "_head_sha": (p.get("head") or {}).get("sha") or ""})
        last_updated = _aware(lib.parse_ts(got[-1].get("updated_at"))) if isinstance(got[-1], dict) else None
        if last_updated is not None and last_updated < since:
            return prs, None
    return prs, (f"REST look-back for {slug} stopped at its {_REST_MAX_PAGES}-page cap before "
                 f"reaching {since.isoformat()}: the look-back is TRUNCATED")


def _late_ci_ok(c: dict):
    """C2: a look-back PR claim is fetched without its CI rollup. Before such a claim is reported,
    read that one PR's CI over REST (check runs + commit statuses on its head commit) and apply the
    same kind-aware CI test as a live claim. -> True / False, or None when it cannot be read."""
    if not c.get("rollup_unknown") or not c.get("repo") or not c.get("number"):
        return None
    if os.environ.get("NOSTROMO_I7_PR_JSON"):
        return None   # hermetic fixture run: never reach the network
    g = _rest()
    sha = c.get("head_sha")
    if not sha:
        hkey = f"head:{c['repo']}:{c['number']}"
        sha = g.get(hkey)
        if not sha:
            pr, err = _gh_api_json(f"repos/{c['repo']}/pulls/{c['number']}")
            if err == REST_SKIPPED:
                c["_ci_unread"] = REST_SKIPPED
            sha = ((pr or {}).get("head") or {}).get("sha") if not err else None
            if sha and (pr or {}).get("merged_at"):
                g.put(hkey, sha)   # a merged PR's head never moves
    if not sha:
        return None
    # A merged commit's CI is fixed once every check has finished, so its rollup is cached by sha
    # (backlog floor-instruments-burn-github-rest-quota: re-reading it every run burned ~770 REST
    # calls a run). A rollup with a check still running is not cached, and an unread one never is.
    ckey = f"ci:{c['repo']}:{sha}"
    rollup = g.get(ckey)
    if not isinstance(rollup, list):
        runs, err1 = _gh_api_json(f"repos/{c['repo']}/commits/{sha}/check-runs?per_page=100")
        stat, err2 = (None, err1) if err1 else _gh_api_json(f"repos/{c['repo']}/commits/{sha}/status")
        if err1 or err2:
            if REST_SKIPPED in (err1, err2):
                c["_ci_unread"] = REST_SKIPPED
            return None   # unknown CI is not CI-corroborated (fail closed)
        rollup = [{"name": r.get("name"), "conclusion": str(r.get("conclusion") or r.get("status") or "").upper()}
                  for r in (runs or {}).get("check_runs") or [] if isinstance(r, dict)]
        rollup += [{"context": s.get("context"), "state": str(s.get("state") or "").upper()}
                   for s in (stat or {}).get("statuses") or [] if isinstance(s, dict)]
        settled = all(str(r.get("status") or "completed").lower() == "completed"
                      for r in (runs or {}).get("check_runs") or [] if isinstance(r, dict)) \
            and not any(x.get("state") == "PENDING" for x in rollup if "state" in x)
        if settled:
            g.put(ckey, rollup)
    return all(_ci_corroborated(rollup, _claim_kind(ph)) for ph in c.get("phrases") or [c["phrase"]])


def _pr_claims(now, window_h: float, lookback_h=None) -> tuple:
    """INPUT A2 — merged PRs whose body asserts green.

    The decision log is an ORCHESTRATION record ("#371 merged", "left alone"): it
    carries no test verdicts, and structurally will not (measured 2026-09-07: 84
    rows, 0 green claims). This fleet's green claims live in PR bodies — "cargo
    test 116 passed / 0 failed" — and that is exactly what the receipts cite
    (#343, PR #376). Pointing the claim side here is what makes the instrument
    measure something real instead of passing by emptiness.

    Returns (claims, error). A `gh` failure is an ERROR, never an empty list:
    "no claims" and "could not ask" must never look the same.
    """
    # HERMETICITY. `NOSTROMO_I7_PR_JSON` supplies the merged-PR set from a file
    # instead of the network. Without it a fixture cannot isolate this instrument:
    # pointing it at a fixture reports dir still pulled the LIVE GitHub, so the
    # committed fixtures measured 13 claims where they asserted 1 and had been
    # FAILING on main — the behavioural guarantees A-D were unpinned while looking
    # like they were covered. An explicit empty array is a legitimate fixture
    # ("no PRs"), which is why this is a path and not a boolean: a boolean would
    # make "no claims" and "did not ask" identical again.
    _STATS["pr_excluded_other_plan"] = 0
    _STATS["pr_unparsed_verdict"] = 0
    _STATS["pr_admitted_by_title_cite"] = []
    lookback_h = max(float(window_h), float(lookback_h or window_h))
    fixture = os.environ.get("NOSTROMO_I7_PR_JSON")
    if fixture:
        try:
            prs = json.loads(pathlib.Path(fixture).read_text())
        except Exception as e:  # noqa: BLE001
            return [], f"NOSTROMO_I7_PR_JSON unreadable at {fixture}: {e}"
        claims, _ = _pr_claims_from(prs, now, lookback_h)
        return claims, (_coverage_error(prs, now, lookback_h) or None)
    # Two fetches per repo. The LIVE window over GraphQL with every field, exactly as before. The
    # rest of the C2 LOOK-BACK over REST (_fetch_prs_rest), without CI: the GraphQL budget is shared
    # fleet-wide and a 7-day statusCheckRollup query exhausted it on 2026-09-24; an expired claim
    # needs its CI only if it is still unresolved, when _late_ci_ok reads that one PR's CI over REST.
    # A clipped result in either range is reported as truncation, never read as "no more claims".
    notes, claims = [], []
    repos = [(EXEC_REPO, "", False)] + [(slug, tag, rx) for slug, tag, rx in _also_audit_repos()]
    for slug, tag, rx in repos:
        pre = f"{slug}: " if tag else ""
        prs, err = _fetch_prs(slug, now, window_h)
        if err:
            if not tag:
                return [], err          # the execution repo is the primary source: blind = error
            notes.append(pre + err)
            continue
        if _coverage_error(prs, now, window_h):
            notes.append(pre + _coverage_error(prs, now, window_h))
        seen = {p.get("number") for p in prs if isinstance(p, dict)}
        if lookback_h > window_h:
            older, err = _fetch_prs_rest(slug, now - timedelta(hours=lookback_h),
                                         now - timedelta(hours=window_h))
            if err and older is None:
                notes.append(f"{pre}look-back fetch: {err}")
            else:
                if err:
                    notes.append(f"{pre}{err}")
                prs = prs + [p for p in older if isinstance(p, dict) and p.get("number") not in seen]
        more, _ = _pr_claims_from(prs, now, lookback_h, include_rx=(rx if tag else False),
                                  repo_tag=tag, repo_slug=slug)
        claims.extend(more)
    return claims, ("; ".join(notes) or None)


def _coverage_error(prs: list, now, window_h: float) -> str:
    """'' when the merged-PR list provably covers the window, else why not.

    COVERAGE, ASSERTED (panel wf_c9afd330-240 C5): a result that FILLS the fetch limit is only
    complete if it reaches back past the window start. If the oldest PR returned is still younger
    than the window start, the window was clipped, and main() reports CANNOT-SEE instead of a
    verdict over part of it (the old fixed --limit 80 covered ~13 h of the 24 h window)."""
    if len(prs) < _PR_FETCH_LIMIT:
        return ""
    from datetime import timedelta
    window_start = now - timedelta(hours=float(window_h))
    merged = [_aware(lib.parse_ts(p.get("mergedAt"))) for p in prs if isinstance(p, dict)]
    merged = [t for t in merged if t is not None]
    oldest = min(merged) if merged else None
    if oldest is not None and oldest <= window_start:
        return ""
    return (f"merged-PR fetch hit its {_PR_FETCH_LIMIT}-PR limit and its oldest PR "
            f"({oldest.isoformat() if oldest else 'undated'}) is younger than the {window_h}h "
            f"window start ({window_start.isoformat()}): the window is TRUNCATED")


# The merged-PR fetch must cover the WHOLE claim window. It used to be a fixed
# `--limit 80`, which on this shared execution repo covered about 21 h of the 24 h window
# (adversary panel wf_aba10f2a-2e0 L2F2: 85 PRs fell in the window). It now asks GitHub
# for exactly the PRs merged since the window start (a `merged:>=` search, UTC, with a
# 1-hour margin that the local window filter trims), under a limit far above any realistic
# 24 h volume; filling that limit is reported as possible truncation, never silence.
_PR_FETCH_LIMIT = 1000


def _pr_fetch_argv(now, window_h: float, repo: str = None) -> list:
    start = (now.astimezone(timezone.utc) - timedelta(hours=float(window_h) + 1.0))
    return ["gh", "pr", "list", "-R", repo or EXEC_REPO, "--state", "merged",
            "--search", "merged:>=" + start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--limit", str(_PR_FETCH_LIMIT),
            "--json", "number,title,body,mergedAt,mergeCommit,headRefName,headRefOid,statusCheckRollup"]


def _pr_claims_from(prs, now, window_h: float, include_rx=False, repo_tag: str = "",
                    repo_slug: str = "") -> tuple:
    """Build claims from an already-parsed merged-PR list.

    Split out so the network path and the fixture path share ONE
    implementation. A fixture that exercised a copy of this logic would
    grade itself and drift the moment the real one changed.
    """
    claims = []
    cutoff_min = window_h * 60.0
    if include_rx is False:          # the execution repo: its own allowlist
        include_rx = _branch_include_rx()
    cite_rx = _title_cite_rx()
    cite_slug = repo_slug or ("" if repo_tag else _exec_repo())
    for pr in prs:
        # WHO MADE THIS CLAIM. Every PR in this fleet is authored by the same GitHub
        # account (measured 2026-09-07: 12/12 = review-maintainer), so `author` cannot identify a
        # claimant and an independence rule built on it would be vacuous. The BRANCH PREFIX
        # identifies a `w<N>/...` worker; `PR/...` (this fleet's ship-merge convention) cannot name the pane -> None.
        num = pr.get("number")
        if not num:
            continue
        # PLAN-SUBJECT filter (F2): on the shared execution repo, exclude a PR whose branch
        # is not this plan's. Counted + surfaced, never silently dropped. A PR MASTER_PLAN cites
        # is this plan's whatever its branch (panelwf813d7b:M7: #9289 on PR/l6-lake-coi-row-9241);
        # a bare cite names the execution repo only, so an also-audit repo needs `owner/repo#N`.
        if include_rx is not None and not lib.plan_owns_pr(num, pr.get("headRefName"), include_rx,
                                                           cite_slug, bare=not repo_tag):
            if cite_rx is None or not cite_rx.search(str(pr.get("title") or "")):
                _STATS["pr_excluded_other_plan"] += 1
                continue
            # ADMITTED BY TITLE CITE (C4): the branch is outside the allowlist, the title is this
            # plan's. Listed when inside the window, so the allowlist gap is loud, not silent.
            _t = _aware(lib.parse_ts(pr.get("mergedAt")))
            if _t is None or abs((now - _t).total_seconds()) / 60.0 <= cutoff_min:
                _STATS["pr_admitted_by_title_cite"].append(
                    f"{repo_tag}#{num} ({pr.get('headRefName')})" if repo_tag
                    else f"#{num} ({pr.get('headRefName')})")
        text = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
        phrases = _all_claim_phrases(text.lower())
        if not phrases:
            # UNPARSED-VERDICT FALLBACK (adversary panel wf_5be893e7-3c5 C0). A merged plan PR that states
            # results in an idiom no pattern above knows ("23/23 ·", "**355/355**", "DRILL PASS", "exit 0")
            # must not read as "no claim": that let #7922 and #7952 merge with no re-run while the gate
            # said PASS. It becomes ONE test-kind claim, so the PR needs at least one measured test re-run.
            # OD-68: skip ordinary sentences and keep scanning, so a genuine verdict LATER in the body still
            # makes the PR a claim, and its phrase is that verdict, not the first prose word.
            mv = None
            for _m in RX_UNPARSED_VERDICT.finditer(text):
                if _unparsed_prose_why(text, _m, num, repo_tag):
                    _STATS["pr_unparsed_prose_skipped"] = _STATS.get("pr_unparsed_prose_skipped", 0) + 1
                    continue
                mv = _m
                break
            if not mv:
                continue
            phrases = [f"unparsed verdict {mv.group(0).strip().lower()} (test)"]
            _STATS["pr_unparsed_verdict"] += 1
            # The command the verdict line itself quotes (`jq -c .` gives 13/13): re-running THAT
            # command, measured by the XO, is the second observation this fallback owes, whatever
            # its kind (panel wf_867a5b27-365: #203's JSON-validity count could only be cleared by
            # a test run no one had claimed, so the floor stayed BLOCKED after a faithful re-run).
            _ls = text.rfind("\n", 0, mv.start()) + 1
            _le = text.find("\n", mv.end())
            quoted_cmds = [q.strip() for q in re.findall(r"`([^`\n]+)`", text[_ls:_le if _le >= 0 else len(text)])
                           if q.strip()]
        else:
            quoted_cmds = []
        # CI corroborates the PR only if it ran a check of EVERY claimed kind; report the
        # first phrase CI did NOT cover (that is the one still owing a re-run).
        rollup = pr.get("statusCheckRollup")
        uncovered = [ph for ph in phrases if not _ci_corroborated(rollup, _claim_kind(ph))]
        phrase = uncovered[0] if uncovered else phrases[0]
        ts = _aware(lib.parse_ts(pr.get("mergedAt")))
        if ts is not None:
            age = (now - ts).total_seconds() / 60.0
            if age > cutoff_min or age < -cutoff_min:
                continue
        # A second audited repo tags its refs (e.g. "sampleproject#7917"): PR numbers are per
        # repo, so a bare "159" could name a PR in either and one receipt would discharge both.
        refs = [_norm_ref(f"{repo_tag}#{num}" if repo_tag else str(num))]
        sha = (pr.get("mergeCommit") or {}).get("oid") if isinstance(pr.get("mergeCommit"), dict) else None
        if isinstance(sha, str) and sha:
            refs.append(sha.lower())
        claims.append(
            {
                "ts": pr.get("mergedAt") or "",
                "ts_dt": ts,
                "label": f"PR {repo_tag}#{num}" if repo_tag else f"PR #{num}",
                "claimant": _claimant_from_branch(pr.get("headRefName")),
                "phrase": phrase,
                "text": text[:400],
                "count_text": text,   # the whole title + body, for the C3 count comparison
                "refs": refs,
                "ci_ok": not uncovered,
                "kinds": sorted({_claim_kind(ph) for ph in phrases}),
                "verdict_cmds": quoted_cmds,
                # C2: a look-back PR was fetched without its rollup; _late_ci_ok fetches it only if
                # the claim is otherwise still unresolved.
                "rollup_unknown": "statusCheckRollup" not in pr,
                "phrases": phrases,
                "number": num,
                "repo": repo_slug,
                "head_sha": pr.get("_head_sha") or pr.get("headRefOid") or "",
                "merge_sha": sha if isinstance(sha, str) else "",
            }
        )
    return claims, None


def _pin_ok(r: dict, c: dict) -> bool:
    """A receipt or waiver that carries `claim_ts` (bin/nostromo-rerun-receipt.sh --claim-ts) is
    about ONE claim: it matches only the claim made at that time. Without it a ref shared by many
    claims (a pane label, a pane_id) discharged every claim of that lane at once (OD-61)."""
    ct = (r.get("raw") or {}).get("claim_ts")
    if not ct:
        return True
    pt = _aware(lib.parse_ts(ct))
    cd = _aware(c.get("ts_dt"))
    return pt is not None and cd is not None and abs((pt - cd).total_seconds()) < 1.0


def _ref_match(receipt_ref: str, claim_refs: list) -> bool:
    if not receipt_ref:
        return False
    for cr in claim_refs:
        if receipt_ref == cr:
            return True
        if _is_hex(receipt_ref) and _is_hex(cr):
            if receipt_ref.startswith(cr) or cr.startswith(receipt_ref):
                return True
    return False


def _aware(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _newest_claim_log(reports: pathlib.Path):
    """Newest top-level orchestrator-*.jsonl (mtime, then name). None if absent."""
    try:
        cands = [p for p in reports.glob("orchestrator-*.jsonl") if p.is_file()]
    except Exception:
        return None
    if not cands:
        return None

    def key(p):
        try:
            return (p.stat().st_mtime, p.name)
        except Exception:
            return (0.0, p.name)

    return sorted(cands, key=key)[-1]


def _older_claim_logs(reports: pathlib.Path, newest, window_h: float) -> list:
    """Every orchestrator-*.jsonl other than `newest` modified within the window, oldest first."""
    cutoff = datetime.now(timezone.utc).timestamp() - window_h * 3600.0
    out = []
    try:
        for p in reports.glob("orchestrator-*.jsonl"):
            try:
                if p.is_file() and p != newest and p.stat().st_mtime >= cutoff:
                    out.append(p)
            except Exception:
                continue
    except Exception:
        return []
    return sorted(out, key=lambda p: p.name)


def main() -> None:
    reports = lib.reports_dir()
    window_h = lib.env_int("NOSTROMO_CLAIM_WINDOW_H", 24)
    if window_h <= 0:
        window_h = 24
    # C2 (adversary panel wf_0139ed28-138, critical): a claim nobody re-ran used to leave the
    # 24 h window and stop blocking, so the cheapest discharge was to wait. Claims are now read
    # over a bounded LOOK-BACK (default 7 days); one older than the window that is still
    # uncorroborated stays a finding (EXPIRED-UNCORROBORATED) until a measured receipt discharges
    # it or an explicit waiver (`nostromo-rerun-receipt.sh --waive`) covers it.
    lookback_d = lib.env_int("NOSTROMO_CLAIM_LOOKBACK_D", 7)
    if lookback_d <= 0:
        lookback_d = 7
    lookback_h = max(float(window_h), lookback_d * 24.0)

    rerun_env = os.environ.get("NOSTROMO_RERUN_LOG")
    rerun_path = (
        pathlib.Path(rerun_env) if rerun_env else reports / "instruments" / "reruns.jsonl"
    )

    claim_log = _newest_claim_log(reports)
    if claim_log is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"no orchestrator-*.jsonl decision log in {reports}",
            inputs=[reports, rerun_path],
        )

    rows = lib.read_jsonl(claim_log)
    # The window is 24 h, not "since local midnight" (panel wf_8b4b380d-fc0 C3): also read every
    # OLDER decision log touched inside the window, so yesterday's claims stay in view until
    # they are really out of it. The ts cutoff below still decides which rows count.
    if rows is not None:
        for older in _older_claim_logs(reports, claim_log, lookback_h):
            rows = (lib.read_jsonl(older) or []) + rows
    if rows is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"decision log unreadable: {claim_log}",
            inputs=[claim_log, rerun_path],
        )

    now = datetime.now(timezone.utc)
    cutoff_min = lookback_h * 60.0   # claims are READ over the look-back (C2)
    live_min = window_h * 60.0       # ... and are LIVE inside the window; older ones are expired

    # ---- INPUT A: parse the claims -------------------------------------
    claims = []
    suppressed = []  # quoted/negated phrase hits — logged, never silently dropped
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = _text(row)
        if not text:
            continue
        phrase, suppressed_why = _matched_phrase(text.lower())
        if not phrase:
            if suppressed_why:
                suppressed.append(
                    {
                        "ts": row.get("ts") if isinstance(row.get("ts"), str) else "",
                        "label": str(row.get("label") or row.get("pane") or "?"),
                        "why": suppressed_why,
                        "excerpt": text[:160],
                    }
                )
            continue
        ts_raw = row.get("ts")
        ts = _aware(lib.parse_ts(ts_raw))
        if ts is not None:
            age = (now - ts).total_seconds() / 60.0
            if age > cutoff_min or age < -cutoff_min:
                continue  # outside the window
        label = row.get("label") or row.get("pane") or row.get("pane_id") or "?"
        claims.append(
            {
                "ts": ts_raw if isinstance(ts_raw, str) else "",
                "ts_dt": ts,
                "label": str(label),
                # For a decision-log claim the claimant IS the row's pane label. Without
                # this the independence rule silently could not fire on log-sourced claims —
                # caught by the RED proof, which is why the proof is run before the green
                # is trusted rather than after.
                "claimant": str(label) if label and label != "?" else None,
                "phrase": phrase,
                "text": text,
                "refs": _refs_for(row, text),
            }
        )

    # INPUT A2 — merged PRs that assert green (where this fleet's claims live), over the look-back.
    pr_claims, pr_err = _pr_claims(now, window_h, lookback_h)
    claims.extend(pr_claims)
    # EXPIRED = older than the live window (C2). An undateable claim cannot be proven old: live.
    for c in claims:
        t = c.get("ts_dt")
        c["expired"] = t is not None and (now - t).total_seconds() / 60.0 > live_min

    # A gh failure must NEVER read as "no claims" — that is the very confusion this
    # instrument exists to stop. Surface it in the reason.
    pr_note = f"; PR claim source UNAVAILABLE ({pr_err})" if pr_err else ""

    if not claims:
        excl = _STATS.get("pr_excluded_other_plan") or 0
        excl_note = (
            f"; {excl} PR(s) excluded as OTHER-PLAN via execution_branch_include "
            f"(this plan made 0 in-window green claims — expected while it is at DIRECTIVE-#0 rest; "
            f"reactivates automatically on its next green-claim PR)"
            if excl else ""
        )
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"0 green claims in the last {window_h}h (or older within the {lookback_d}d "
                f"look-back) of {claim_log.name} or in merged PRs{pr_note} "
                f"({len(rows)} rows scanned){excl_note} — nothing to corroborate"
            ),
            inputs=[claim_log, rerun_path],
        )

    # ---- INPUT B: the independent re-run receipts -----------------------
    receipts_raw = lib.read_jsonl(rerun_path)
    receipts = []
    for r in receipts_raw or []:
        if not isinstance(r, dict):
            continue
        try:
            code = r.get("exit_code")
            code = int(code) if code is not None and not isinstance(code, bool) else None
        except Exception:
            code = None
        receipts.append(
            {
                "refs": _receipt_refs(r),
                "exit_code": code,
                "ts": _aware(lib.parse_ts(r.get("ts"))),
                "by": r.get("by") or r.get("rerun_by"),
                "cmd": r.get("cmd"),
                "quality": _receipt_quality(r, code),
                "raw": r,
            }
        )
    # A receipt counts as GREEN only when bin/nostromo-rerun-receipt.sh measured exit 0
    # (see _receipt_quality). History: a verdict-only receipt once counted too
    # (2026-09-06, the #343 shape); that path trusted a typed word and was removed
    # 2026-09-23 (panel wf_aba10f2a-2e0 L2F1).
    green = [r for r in receipts if r["quality"] == "green" and r["refs"]]
    waivers = [r for r in receipts if r["quality"] == "waived" and r["refs"]]
    # Withdrawn waivers stop counting (OD-64: the operator ordered waivers withdrawn, and a waiver
    # row is append-only, so a later withdrawal row is the only way to take one back).
    _withdrawals = [r for r in receipts if r["quality"] == "withdrawal" and r["refs"]]
    _WITHDRAWN.clear()
    if _withdrawals:
        _kept = []
        for w in waivers:
            wd = next((x for x in _withdrawals
                       if x["ts"] is not None and w["ts"] is not None and x["ts"] > w["ts"]
                       and any(rr in w["refs"] for rr in x["refs"])
                       and (not (x.get("raw") or {}).get("claim_ts")
                            or (x.get("raw") or {}).get("claim_ts") == (w.get("raw") or {}).get("claim_ts"))),
                      None)
            if wd is None:
                _kept.append(w)
            else:
                _WITHDRAWN.append({"refs": w["refs"], "waived_at": (w.get("raw") or {}).get("ts"),
                                   "withdrawn_at": (wd.get("raw") or {}).get("ts"), "by": wd.get("by")})
        waivers = _kept
    art_reads = [r for r in receipts if r["quality"] == "artifact_read" and r["refs"]]
    rulings = _load_rulings()   # the committed, exact operator-rulings list (never reruns.jsonl rows)
    # A measured green-expected re-run that FAILED. A waiver over such a claim hides a refutation,
    # so it is labelled REFUTED on its WAIVED line and counted (panel41f9:C5).
    negatives = [r for r in receipts if r["quality"] == "negative" and r["refs"]]

    # ---- the check ------------------------------------------------------
    findings = []
    linked_refs = set()
    self_receipts = []
    ci_corroborated = []
    train_corroborated = []  # v3: PR claims a green build-train result re-ran at their head sha
    count_mismatches = []   # C3: receipts whose re-run printed a different pass count
    uncovered_roots = []    # C2 (panelwfda50): receipts whose tree missed code the PR changed
    waived = []             # C2: claims an explicit waiver covers (never a re-run)
    artifact_read = []      # part (c): evidence-only claims the XO read the artifacts of
    ruled = []              # OD-70/OD-71: claims an operator ruling clears on measured evidence (never a re-run)
    ruling_rejected = []    # a ruling that names a claim but fails a check: printed, never silent
    n_expired_findings = 0
    for c in claims:
        if c.get("ci_ok"):
            # CI is the independent re-runner: GitHub Actions ran the gating checks and
            # none failed. A decision-log claim never sets ci_ok, so it still needs a
            # reruns.jsonl receipt below.
            ci_corroborated.append(c["label"])
            continue
        _tr = _train_corroboration(c, green)
        if _tr is not None:
            # v3: a green build-train result at the PR's exact head sha is the independent re-run.
            train_corroborated.append({"claim": c["label"], **_tr})
            continue
        n_mm = len(count_mismatches)
        n_ur = len(uncovered_roots)
        _counted = []
        ok, covered = _discharge(c, green, linked_refs, self_receipts, count_mismatches,
                                 uncovered_roots, negatives, _counted)
        need = _claim_kinds(c)
        if ok:
            # A receipt printed a count the claim does not state, but a receipt that counted toward clearing the claim
            # printed one it DOES state (OD-69, #7901: an older receipt printed [8], the 2026-09-28 one 183). Only then
            # is the older mismatch marked superseded, naming that receipt and its count. A claim cleared by a
            # receipt that states no count keeps its mismatch live and counted, exactly as before (round 2: the
            # review of PR #969 found the label asserting a count agreement nobody had checked). Count checking itself
            # is unchanged: a mismatched receipt still clears nothing.
            _claimed = _pass_counts(c.get("count_text") or c.get("text"))
            _match = next(((r, sorted(_claimed & _pass_counts((r.get("raw") or {}).get("output_tail"))))
                           for r in _counted if _claimed & _pass_counts((r.get("raw") or {}).get("output_tail"))),
                          None)
            if _match is not None:
                for _mm in count_mismatches[n_mm:]:
                    _mm["superseded"] = {"ts": (_match[0].get("raw") or {}).get("ts"), "counts": _match[1]}
            continue
        _hit = [e for e in rulings if _entry_matches(e, c)]
        if _hit:
            _e = _hit[0]
            _why = _entry_problem(_e) or ("more than one rulings-file entry matches this claim" if len(_hit) > 1 else "")
            _negs = _ruling_negatives(c, claims, negatives)
            if not _why:
                _why = _ruling_evidence_problem(c, _e, receipts, _negs, covered)
            if not _why:
                ruled.append({"claim": c["label"], "claim_ts": c["ts"], "od": str(_e["od"]).upper(),
                              "label": str(_e.get("label") or "")[:120], "by": RULINGS_FILE.name,
                              "at": "committed", "evidence": [str(it["ts"]) for it in _e["evidence"]],
                              "reason": str(_e.get("reason") or "")[:160]})
                # A claim with a measured failed re-run is printed RULED-REFUTED ("refuted, then repaired"), never a
                # plain RULED line; its evidence has already been required to post-date every such failure.
                if _negs:
                    ruled[-1]["refuted"] = True
                    ruled[-1]["refuted_at"] = max((n["ts"] for n in _negs if n.get("ts") is not None), default=None)
                continue
            ruling_rejected.append({"claim": c["label"], "od": str(_e.get("od")),
                                    "why": _why})
        ar = _waiver_for(c, art_reads)
        if ar is not None:
            artifact_read.append({"claim": c["label"], "claim_ts": c["ts"], "by": ar.get("by"),
                                  "read_at": ar["raw"].get("ts"), "pr": ar["raw"].get("pr"),
                                  "merge": str(ar["raw"].get("merge_commit") or "")[:12],
                                  "n": len(ar["raw"].get("artifacts") or []),
                                  "reason": str(ar["raw"].get("reason") or "")[:160]})
            continue
        w = _waiver_for(c, waivers)
        if w is not None:
            # A failed re-run stops refuting once the SAME check (same claimed command) passed LATER
            # with a command that is not a weakening of the failed one (xo0928:refute-deadlock). Without
            # this, a claim whose PR names no command could never clear: its green re-run is CMD-NOT-NAMED,
            # while an earlier harness-only failure of that same command still refuted it forever.
            def _refute_lifted(n):
                ncc = _norm_cmd((n.get("raw") or {}).get("claimed_cmd"))
                nc = _norm_cmd((n.get("raw") or {}).get("cmd"))
                for g in green:
                    if (g.get("ts") is not None and n.get("ts") is not None and g["ts"] > n["ts"]
                            and _pin_ok(g, c) and any(_ref_match(rr, c["refs"]) for rr in g["refs"])
                            and ncc and _norm_cmd((g.get("raw") or {}).get("claimed_cmd")) == ncc
                            and not _weakens(nc, _norm_cmd((g.get("raw") or {}).get("cmd")))):
                        return True
                return False
            refuted = any(_pin_ok(n, c) and any(_ref_match(rr, c["refs"]) for rr in n["refs"]) and not _refute_lifted(n)
                          for n in negatives)
            waived.append({"claim": c["label"], "claim_ts": c["ts"], "by": w.get("by"),
                           "waived_at": w["raw"].get("ts"), "expired": c["expired"],
                           "refuted": refuted,
                           "reason": str(w["raw"].get("reason") or "")[:160]})
            # panelabae:C9: a plain waiver cannot discharge a claim whose own measured re-run FAILED;
            # only a later green re-run can. The one exception is a claim that is simply false (a
            # merged PR's claim that no re-run will ever reproduce): a waiver written AFTER the
            # refuting receipt whose reason starts "REFUTED:" records that the claim is false. It is
            # printed on its own REFUTED-ACKNOWLEDGED line and counted in the verdict, every run.
            if not refuted:
                continue
            _neg_ts = max((n["ts"] for n in negatives if n.get("ts") is not None
                           and _pin_ok(n, c) and any(_ref_match(rr, c["refs"]) for rr in n["refs"])), default=None)
            if str(w["raw"].get("reason") or "").startswith("REFUTED:") and w.get("ts") is not None \
                    and _neg_ts is not None and w["ts"] > _neg_ts:
                waived[-1]["acknowledged"] = True
                continue
        if c.get("rollup_unknown") and _late_ci_ok(c):
            ci_corroborated.append(c["label"])   # a look-back PR whose CI did run every claimed kind
            continue
        missing = sorted((need - _ANY_RERUN_KINDS) - covered) if covered else []
        snippet = c["text"][:140]
        refs = ", ".join(c["refs"][:6]) or "none"
        mm_note = "".join(
            f' [count-mismatch: claimed {"/".join(map(str, m["claimed"]))} passed, re-run by '
            f'{m["by"]} printed {"/".join(map(str, m["rerun"]))}]'
            for m in count_mismatches[n_mm:][:2])
        _ur = uncovered_roots[n_ur:]
        if _ur:
            mm_note += (f' [code not re-run: {", ".join((_ur[-1]["roots"] or ["?"])[:4])}'
                        f' (receipt tree: {_ur[0]["tree"] if _ur[0]["tree"] != "" else "repo root"})]')
        if c["expired"]:
            n_expired_findings += 1
        findings.append(
            {
                "ts": c["ts"],
                "label": c["label"],
                "claim": ("[EXPIRED-UNCORROBORATED: older than the live window, never re-run] "
                          if c["expired"] else "")
                         + f'"{c["phrase"]}" [refs: {refs}]'
                         + (f' [kinds still uncovered: {", ".join(missing)}]' if missing else "")
                         + (" [CI UNREAD: REST guard skipped the look-back CI read]"
                            if c.get("_ci_unread") == REST_SKIPPED else "")
                         + mm_note
                         + f' :: {snippet}',
                "corroborated": False,
            }
        )

    # WAIVERS and COUNT MISMATCHES each get their own line, printed before ANY verdict (the rest
    # verdict below included), so a claim that was waived rather than re-run, or a re-run that
    # contradicted the claim's own count, is never hidden behind the verdict.
    for x in train_corroborated:
        print(f"    TRAIN-CORROBORATED {x['claim']}: {x['train']} member {x['branch']}@{x['sha']} "
              f"verdict '{x['verdict'][:60]}' ran {', '.join(x['kinds']) or 'no kinds'}")
    for x in ruled:
        if x.get("refuted"):
            _at = x["refuted_at"].isoformat() if x.get("refuted_at") is not None else "?"
            print(f"    RULED-REFUTED {x['claim']} by {x['od']} \"{x['label']}\" (claimed {x['claim_ts']}) "
                  f"({x['by']}) — a measured re-run of this claim FAILED at {_at}; cleared by an operator ruling on "
                  f"{len(x['evidence'])} pinned evidence receipt(s) dated after that failure {x['evidence']}, never as "
                  f"reproduced :: {x['reason']}")
            continue
        print(f"    RULED {x['claim']} by {x['od']} \"{x['label']}\" (claimed {x['claim_ts']}) on "
              f"{len(x['evidence'])} pinned evidence receipt(s) {x['evidence']} ({x['by']}) — an operator ruling, "
              f"not a re-run of the claim :: {x['reason']}")
    for x in ruling_rejected:
        print(f"    RULING-REJECTED {x['claim']} {x['od']}: {x['why']} — the claim stays open")
    for why in _RULINGS_UNREADABLE:
        print(f"    RULINGS-UNREADABLE {why} — no operator ruling clears any claim this run")
    for x in waived:
        tag = ("REFUTED-ACKNOWLEDGED" if x.get("acknowledged") else "WAIVED-REFUTED") if x["refuted"] else "WAIVED"
        why = (" — a measured re-run of this claim FAILED; the claim is refuted, not corroborated"
               if x["refuted"] else " — NOT re-run")
        print(f"    {tag} {x['claim']} (claimed {x['claim_ts']}{', expired' if x['expired'] else ''}) "
              f"by={x['by']} at {x['waived_at']}{why} :: {x['reason']}")
    for x in artifact_read:
        print(f"    ARTIFACT-READ {x['claim']} (claimed {x['claim_ts']}) by={x['by']} at {x['read_at']}: "
              f"{x['n']} evidence file(s) of evidence-only PR {x['pr']} read at {x['merge']} — NOT a re-run "
              f":: {x['reason']}")
    _seen_ur = set()
    for u in uncovered_roots:
        k = (u["claim"], u["tree"])
        if k in _seen_ur or len(_seen_ur) >= 8:
            continue
        _seen_ur.add(k)
        print(f"    CODE-NOT-COVERED {u['claim']}: receipt tree "
              f"{u['tree'] if u['tree'] else 'repo root'} does not contain {', '.join(u['roots'][:4])}"
              " — a re-run in another crate does not corroborate this PR")
    if _COV_STATS["coverage_unknown"] or _COV_STATS["roots_unavailable"]:
        print(f"    COVERAGE-UNKNOWN: {_COV_STATS['coverage_unknown']} claim(s) cleared by a receipt whose tree "
              f"no longer exists (old behaviour, covers all); code roots not computable for "
              f"{len(_COV_STATS['roots_unavailable'])} PR claim(s)"
              + (f" ({', '.join(map(str, _COV_STATS['roots_unavailable'][:4]))})"
                 if _COV_STATS["roots_unavailable"] else ""))
    _seen_hd = set()
    for u in _HEAD_MISMATCHES:
        k = (u["claim"], u["why"])
        if k in _seen_hd or len(_seen_hd) >= 8:
            continue
        _seen_hd.add(k)
        print(f"    HEAD-MISMATCH {u['claim']}: receipt by {u['by']} at {u['ts']} — {u['why']}")
    _seen_un = set()
    _seen_wk = set()
    for u in _WEAKENED:
        k = (u["claim"], u["cmd"])
        if k in _seen_wk or len(_seen_wk) >= 8:
            continue
        _seen_wk.add(k)
        print(f"    WEAKENED-RERUN {u['claim']}: '{u['cmd']}' by {u['by']} at {u['ts']} passed, but '{u['failed']}' "
              "had FAILED on this claim; only the same command passing later clears it")
    for u in _UNNAMED_CMDS:
        k = (u["claim"], u["cmd"])
        if k in _seen_un or len(_seen_un) >= 8:
            continue
        _seen_un.add(k)
        print(f"    CMD-NOT-NAMED {u['claim']}: re-run of '{u['cmd']}' by {u['by']} at {u['ts']} — the PR "
              "never names that check, so it does not corroborate the PR")
    for mm in count_mismatches[:8]:
        _train = (f" (build train {mm['run_id']}, {mm['group_size']} claims: its output is the whole run's; "
                  "re-run this claim alone)") if mm.get("run_id") else ""
        print(f"    COUNT-MISMATCH {mm['claim']}: claimed {mm['claimed']} passed, re-run by {mm['by']} "
              f"at {mm['ts']} printed {mm['rerun']} — the receipt does not corroborate the claim{_train}"
              + (f" (superseded: the receipt of {mm['superseded']['ts']}, which counted toward clearing the claim, "
                 f"printed {mm['superseded']['counts']}, a count the claim states)" if mm.get("superseded") else ""))

    # C2: only EXPIRED claims, every one corroborated / waived / CI-covered = the fleet is at rest.
    # Keep the pre-C2 verdict for that state (VACUOUS DRIED-UP, which does not block) instead of
    # turning an old, settled claim into a PASS.
    n_live = sum(1 for c in claims if not c["expired"])
    if n_live == 0 and not findings and not pr_err:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(f"0 green claims in the last {window_h}h of {claim_log.name} or in merged PRs; "
                    f"{len(claims)} older claim(s) in the {lookback_d}d look-back are all corroborated, "
                    f"waived ({len(waived)}, {sum(1 for x in waived if x['refuted'])} refuted), "
                    f"ruled ({len(ruled)}), "
                    f"artifact-read ({len(artifact_read)}) or CI-covered — nothing to corroborate")[:200],
            inputs=[claim_log, rerun_path],
        )

    # ORPHAN receipts: a re-run was recorded, is usable, but matches NO claim in
    # the window. Never drop that silently — "a receipt that exists but does not
    # match" is the same mechanism-not-in-the-path failure as having no receipt.
    # It is reported, not counted as a violation: the usual cause is that the
    # claim lived somewhere this instrument cannot see (a PR/commit message
    # rather than the decision log), which is a coverage gap, not a broken promise.
    # WHY a receipt is orphaned decides what to do about it, and the three reasons
    # are not the same problem. Reporting them as one line read as "your re-runs
    # count for nothing" when the dominant cause was that the PR being re-run
    # never asserted a green this instrument can see. Measured 2026-09-07: 80 PRs
    # merged in the window, only 15 bodies trip a green-claim pattern, and the
    # PRs the receipts answer (#403 #409 #415 #425 #447 #453 #456) trip NONE.
    # So most orphans are a CLAIM-SIDE coverage gap, not a malformed receipt.
    claimed_prs = {c for c in linked_refs if c.isdigit()}
    def _orphan_why(refs):
        digits = [x for x in refs if x.isdigit()]
        if digits and not (set(digits) & claimed_prs):
            return ("no_claim_for_that_pr",
                    "the PR(s) named made no green claim this instrument can see "
                    "(a PR body that never asserts a verdict produces no claim to discharge)")
        return ("no_matching_claim_in_window",
                "the identifiers named match no claim inside the window")
    orphans = []
    for r in receipts:
        if not (r["refs"] and r["quality"] == "green"):
            continue
        if any(rr in linked_refs for rr in r["refs"]):
            continue
        kind, why = _orphan_why(r["refs"])
        orphans.append({"claim_refs": r["refs"], "by": r["by"], "quality": r["quality"],
                        "kind": kind, "why": why,
                        "write_with": "bin/nostromo-rerun-receipt.sh"})
    # RED-half receipts (K6): listed and counted so "has anyone re-run a RED half?" is a number
    # in every verdict, not a question an adversary has to ask.
    red_half = [
        {"claim_refs": r["refs"], "by": r["by"],
         "reproduced": bool(r["exit_code"] not in (0, None))}
        for r in receipts
        if r["quality"] == "red"
    ]
    unusable = [
        {"claim_refs": r["refs"], "by": r["by"], "why": _unusable_why(r["raw"])}
        for r in receipts
        if r["quality"] == "unusable"
    ]
    # Hand-typed receipts are reported by name so a re-run that WAS done but typed in
    # by hand is visible (and redone through the wrapper), not silently dropped.
    unmeasured = [
        {"claim_refs": r["refs"], "by": r["by"]}
        for r in receipts
        if r["quality"] == "unmeasured"
    ]
    # A green receipt that names NOTHING linkable is its own coverage gap: the
    # re-run happened but can never be attached to what it corroborated.
    unreferenced = [
        {"by": r["by"], "quality": r["quality"], "why": "no claim_ref and no ref in its prose"}
        for r in receipts
        if r["quality"] == "green" and not r["refs"]
    ]

    checked = len(claims)
    if receipts_raw is None:
        why = f"no rerun receipt log at {rerun_path.name}"
    elif not green:
        why = f"{len(receipts)} receipts, 0 usable"
    else:
        why = f"{len(green)} usable receipt(s)"
    if pr_err and not findings:
        # BLIND ON ONE OF THE SOURCES (panel wf_c9afd330-240 C5): a gh fetch failed or a merged-PR
        # window was truncated, so the claims it could see cannot make this a PASS. With findings
        # it stays FAIL (already blocking, with the note in its detail).
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(f"PR claim source UNAVAILABLE ({pr_err}); the {checked} claim(s) it could "
                    f"see were corroborated, but the merged-PR claims cannot all be seen")[:200],
            inputs=[claim_log, "gh pr list (merged PRs)"],
        )
    extra = ""
    if pr_err:  # e.g. a truncated fetch: never let it hide behind a pass
        extra += f"; PR claim source UNAVAILABLE: {pr_err}"
        print(f"    PR claim source UNAVAILABLE: {pr_err}")
    if _STATS.get("pr_unparsed_verdict"):
        extra += f"; {_STATS['pr_unparsed_verdict']} PR(s) held as an unparsed verdict (no named claim pattern matched)"
    if _STATS.get("pr_unparsed_prose_skipped"):
        extra += (f"; {_STATS['pr_unparsed_prose_skipped']} verdict-shaped word(s) in PR prose skipped as ordinary "
                  f"sentences (OD-68)")
    if _STATS.get("pr_excluded_other_plan"):
        extra += f"; {_STATS['pr_excluded_other_plan']} PR(s) excluded as other-plan (execution_branch_include)"
    if _STATS.get("pr_admitted_by_title_cite"):
        extra += (f"; {len(_STATS['pr_admitted_by_title_cite'])} PR(s) admitted by a title cite "
                  f"although the branch allowlist excludes them")
        for a in _STATS["pr_admitted_by_title_cite"][:8]:
            print(f"    ADMITTED BY TITLE CITE {a} — execution_branch_include missed this plan's PR; widen it")
    if suppressed:
        extra += f"; {len(suppressed)} quoted/negated hit(s) suppressed"
    if orphans:
        extra += f"; {len(orphans)} orphan receipt(s) match no claim"
    if red_half:
        extra += (f"; {len(red_half)} RED-half receipt(s), "
                  f"{sum(1 for x in red_half if x['reproduced'])} reproduced")
    else:
        extra += "; 0 RED-half receipts"
    if unusable:
        extra += f"; {len(unusable)} unusable receipt(s)"
    if unmeasured:
        extra += (f"; {len(unmeasured)} hand-typed receipt(s) ignored "
                  f"(re-run via {_MEASURED_BY})")
    if self_receipts:
        extra += f"; {len(self_receipts)} SELF-receipt(s) rejected (claimant re-ran itself)"
    if ci_corroborated:
        extra += f"; {len(ci_corroborated)} claim(s) CI-corroborated (merged-PR checks passed)"
    if train_corroborated:
        extra += f"; {len(train_corroborated)} claim(s) train-corroborated (green build train at the PR head)"
    # C2/C3 counts lead the detail (it is clipped at 200 chars), so they can never be pushed off it.
    c2c3 = ""
    if n_expired_findings:
        c2c3 += f", {n_expired_findings} EXPIRED-UNCORROBORATED"
    if waived:
        n_ref = sum(1 for x in waived if x["refuted"])
        n_ack = sum(1 for x in waived if x.get("acknowledged"))
        c2c3 += f"; {len(waived)} WAIVED (not re-run" + (f", {n_ref} REFUTED" if n_ref else "") \
            + (f", {n_ack} acknowledged FALSE" if n_ack else "") + ")"
    # OD-70/71: AFTER the WAIVED count, never before it: the detail is clipped at 200 characters and
    # nostromo-floor.py reads "(\d+) WAIVED" from it, so anything placed ahead could push that count off.
    if ruled:
        _n_rr = sum(1 for x in ruled if x.get("refuted"))
        c2c3 += f"; {len(ruled)} RULED (operator ruling, not re-run" + (
            f", {_n_rr} over a refuted claim" if _n_rr else "") + ")"
    if ruling_rejected:
        c2c3 += f"; {len(ruling_rejected)} ruling(s) REJECTED"
    if _RULINGS_UNREADABLE:
        c2c3 += "; RULINGS-UNREADABLE"
    if artifact_read:
        c2c3 += f"; {len(artifact_read)} ARTIFACT-READ (evidence-only, not re-run)"
    if count_mismatches:
        _live_mm = sum(1 for x in count_mismatches if not x.get("superseded"))
        c2c3 += f"; {_live_mm} receipt(s) count-mismatch" + (
            f" (+{len(count_mismatches) - _live_mm} superseded)" if _live_mm != len(count_mismatches) else "")
    if _UNNAMED_CMDS:
        c2c3 += f"; {len({(u['claim'], u['cmd']) for u in _UNNAMED_CMDS})} receipt(s) re-ran a check the PR never names"
    if _WEAKENED:
        c2c3 += f"; {len({(u['claim'], u['cmd']) for u in _WEAKENED})} receipt(s) re-ran a weaker command after a failed re-run"
    if _HEAD_MISMATCHES:
        c2c3 += f"; {len({(u['claim'], u['why']) for u in _HEAD_MISMATCHES})} receipt(s) ran on a tree without the PR's code"
    detail = (
        f"{checked} green claims ({n_live} in {window_h}h, {checked - n_live} older in the "
        f"{lookback_d}d look-back); {len(findings)} lack an independent re-run{c2c3} "
        f"({why}){extra}."
    )
    # Log the suppressions and the orphans on stdout so they are never invisible:
    # the operator must be able to see what the suppressor swallowed and why.
    for s in suppressed[:6]:
        print(f"    suppressed [{s['why']}] {s['label']} {s['ts']} :: {s['excerpt'][:110]}")
    for o in orphans[:6]:
        print(f"    orphan receipt refs={o['claim_refs']} by={o['by']} "
              f"[{o['kind']}] — {o['why']}")
    for x in red_half[:6]:
        print(f"    RED-half receipt refs={x['claim_refs']} by={x['by']} "
              f"{'RED reproduced' if x['reproduced'] else 'RED NOT reproduced: the pre-fix tree passed'}")
    for u in unusable[:6]:
        print(f"    unusable receipt refs={u['claim_refs']} — {u['why']}")
    for wd in _WITHDRAWN:
        print(f"    WITHDRAWN waiver refs={wd['refs']} (waived {wd['waived_at']}) by={wd['by']} at {wd['withdrawn_at']}"
              " — no longer discharges its claim")
    for u in unmeasured[:6]:
        print(f"    unmeasured receipt refs={u['claim_refs']} by={u['by']} — hand-typed, "
              f"no written_by={_MEASURED_BY}; its exit code was typed, not measured")
    for sr in self_receipts[:6]:
        print(f"    SELF-RECEIPT REJECTED {sr['claim']} claimant={sr['claimant']} "
              f"by={sr['by']} — {sr['why']}")
    if _REST is not None:
        _REST.save()
        print(f"    {_REST.note()}" + (" — the CI-UNREAD findings were not checked, not failed"
                                       if _REST.skipped else ""))
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail[:200],
        inputs=[claim_log, rerun_path],
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous exiting with the contract's code
    except Exception as exc:  # never raise — an unhandled error is not a pass
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument error: {type(exc).__name__}: {exc}",
                inputs=[lib.reports_dir()],
            )
        except SystemExit:
            raise
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: hard error: {exc}")
            sys.exit(2)
