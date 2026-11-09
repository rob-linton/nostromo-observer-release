#!/usr/bin/env python3
"""I8 `close-without-fix` — a prose close that CLAIMS a fix landed but points at nothing checkable.

ADDED under an EXPLICIT one-time operator authorization (2026-09-17: "just this once do the
tooling") as the structural control for the adversary panel's recurring F6 / completeness-critic
finding: the self-correction loop CLOSES escalations WITHOUT actually fixing anything. Because
CLOSE-OR-BLOCK is satisfied by a close-ROW, a close that merely CLAIMS "REAL FIX LANDED" /
"REAL EDIT LANDED" — with no code, file, PR, or commit behind it — games the forcing function.
This makes that mechanically detectable. It is NOT a re-instrumentation of the tick (harness-v2
"do not re-instrument" stands); it is one operator-sanctioned FLOOR gate for exactly this class.

WHAT IT DETECTS
  Close/resolution rows in `<reports>/escalations.jsonl` (the SAME file escalation-aging reads —
  both escalation rows AND close/resolution rows live in it) whose human-written justification
  CLAIMS a fix but references NO artifact verifiable OFFLINE. One FINDING per such row.

THE CHECK (mechanical, $0, OFFLINE — no network, no gh)
  For each close/resolution row whose ts/closed_at is within a recent window (default 7 days):
   1. justification text = close_reason  OR  resolution  OR  reason.
   2. EXEMPT (win over fix-claim) if the text carries an advisory/ruling/supersede/stand-down
      marker (superseded, shadowed, non-load-bearing, known-accepted-limitation, retired,
      archived, duplicate, by-decision; advisory, stand-down/stood-down, transient, expired).
      An operator-gated or superseded close is legitimately closed by DECISION, not by a code
      delta — flagging it would be the false-positive that gets the whole gate ignored.
      An OPERATOR marker ("operator ruled / ruling / gated / directive / decision / accepted")
      exempts ONLY when the close cites an `OD-<n>` that appears in MASTER_PLAN.md
      (lib.master_plan_path()): a bare "operator ruled" is a claim of authority anyone can type
      (C5b, adversary panel wf_8b4b380d-fc0). Unverified, the close is judged like any other.
   3. FIX-CLAIMING if (and only if, once not exempt) the text carries a fix-claim marker
      (real fix/edit, fix/edit landed, "landed", real surface/state change, implemented, wrote,
      fixed, root-cause-fixed, corrected, commit, merged, added). Word-boundary matched on a
      normalised string so `stand_down`/`Stand-Down` etc. all reduce alike and a marker can't
      match a substring of a longer word (`unresolved` != `resolved`).
   4. A fix-claiming row is BACKED iff at least ONE cited artifact is evidence of THIS fix: made
      inside the escalation's own window, [filed − 6 h, close + 10 min] (C4, adversary panel
      wf_8b4b380d-fc0). `filed` is the ts of the escalation row the close names (its `closes` /
      `resolved:<x>` / `ref` target — the start of the open streak the close ends); the − 6 h slack
      allows recording an incident after its fix already merged. A close whose escalation cannot
      be found has no window, and nothing backs it (fail closed: "unwindowable"). Before C4 any
      fleet PR merged in the last 7 days backed any close, so a critical closed "Fixed by #7935"
      passed on an unrelated peer-programme refactor.
        * a named FILE that is git-TRACKED in the observer repo or the execution repo (floor-config
          `execution_repo_dir`, else a local clone whose origin is `execution_repo`), by exact path,
          path suffix or basename, with a commit touching it inside the window. Nothing under
          reports/orchestrator/ and no loop-written runtime file (escalations.jsonl, pane-state.json,
          orchestrator-*.jsonl, harness-summary.json, …) ever counts: the loop rewrites them every
          tick, so a fresh mtime proves nothing (C4c). MASTER_PLAN.md / ORCHESTRATOR_STATUS.md never
          back either (panel wf_c9afd330-240 C0). OR
        * a PR `#<2-5 digits>` that MERGED inside the window — in the observer repo; in the
          execution repo only on a branch matching floor-config `execution_branch_include`; in an
          `also_audit_repos` repo only on a branch matching that entry's `branch_include`. The
          execution-repo attribution is read by claim-vs-rerun's own functions, so the two gates
          cannot drift apart. A peer-programme PR never backs (C4a/C4b). A fabricated number does
          not back (F1, panel whrm62j6s). gh UNAVAILABLE -> the PR cannot be verified and does NOT
          back ("pr-unverifiable"; it used to be counted unverified — a fail-open). Each PR is
          looked up over REST (`gh api repos/<o>/<r>/pulls/<n>`) first and GraphQL second; when
          neither answers, the rejection is "pr-lookup-failed" (CANNOT-SEE), never "not a PR"
          (2026-09-24: a GraphQL rate limit made the real #739 read as absent). Test hook:
          `NOSTROMO_I8_PR_JSON` (see _pr_views). OR
        * a commit SHA that resolves in THIS repo with a committer date inside the window.
      AND (C1, adversary panel wf_0139ed28-138; closes at/after LINK_REQUIRED_SINCE) the artifact
      must NAME the escalation: the PR's title or body, the message of a commit that touched the
      cited file in the window, or the cited SHA's own message must contain the escalation's `id`
      (for an id-less legacy escalation, the first 40 characters of its reason, which must be at
      least 12 characters long to be distinctive). Before C1 the window was the whole test, so
      "corrected in CLAUDE.md" (touched almost hourly) or "FIXED by #804" (an unrelated docs PR)
      backed any close. Rejections: "pr-unlinked", "file-unlinked", "sha-unlinked", "unlinkable".
      A PR links only by the title and body it had WHEN IT MERGED (panele7d7:C0): a name added by
      a later edit or rename is "pr-linked-after-merge", and an edit history GitHub cannot return
      is "pr-edit-history-unreadable" (CANNOT-SEE).
   5. FINDING (FAIL) — a fix-claiming close that is NOT backed. The finding's `kind` names the
      first failed rule (see KIND_ORDER) and its `why` lists every cited artifact's rejection:
        * "no-artifact"      — references nothing checkable at all (or only an unresolvable `#n`), OR
        * "names-absent-file"— names a file path that does not exist anywhere, OR
        * "names-only-ledger-file" — cites only MASTER_PLAN.md / ORCHESTRATOR_STATUS.md, OR
        * "names-runtime-file" / "name-not-git-backed" — cites runtime state or an untracked file, OR
        * "file-out-of-window" / "sha-out-of-window" / "pr-out-of-window" — the artifact is real but
          was not made inside this escalation's window, OR
        * "pr-peer-programme" — the PR belongs to another programme, OR
        * "pr-unverifiable" / "unwindowable" — the gate could not tie the artifact to this fix, OR
        * "unverified-operator-ruling" / "laundered-standdown" — see steps 2 and 4.

  SCOPE. SHAs resolve offline in THIS repo only (a worker-clone SHA won't resolve — cite the PR#).
  PR numbers resolve over gh in the observer, execution and also-audit repos.

PART OF CLOSE-OR-BLOCK (operator directive 2026-09-18, /blockers — promoted advisory->blocking).
A fix-CLAIMING close with no checkable artifact that lands AT/AFTER the block-cutoff
(2026-09-18T00:03:32+00:00) drives a non-zero exit and BLOCKS the operator surface exactly like
escalation-aging, until it is re-closed with a real checkable artifact (an existing file / a
`#<PR>` / a resolvable commit SHA) OR re-closed as an EXEMPT decision-close (advisory /
operator-gated / superseded / stood-down). Pre-cutoff fix-claim closes are GRANDFATHERED — SURFACED
for review, non-blocking (#682 forward-cutoff, so the promotion does not wall on history). So a
non-zero exit is BLOCKING for post-cutoff findings and advisory for pre-cutoff ones — read the
detail line's `blocking` vs `pre-cutoff advisory` split, never assume advisory.

NON-VACUITY GUARDS (a green here must mean "measured and clean")
  * file missing / unreadable                 -> VACUOUS (exit 2), per the lib contract.
  * any line that will not parse              -> VACUOUS(CANNOT-SEE) naming the line numbers
    (panel wf_c9afd330-240 C4) — the floor reads that as a blind gate and BLOCKS.
  * file readable but zero rows               -> checked=0, lib forces VACUOUS.
  * rows present but ZERO close rows in window -> checked=0 -> VACUOUS, with the count of total
    rows and in/out-of-window closes stated in the detail. A scan that matched no close rows is
    NEVER a confident PASS.
  `checked` is the real number of close rows examined (in window). Never padded.

ENV KNOBS
  NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D  which closes are EXAMINED: those stamped in the last N days
                                        (default 7). Evidence is judged by the escalation's own
                                        window (step 4), never by this.
  NOSTROMO_REPORTS_DIR                  runtime dir holding escalations.jsonl + floor-config.json (lib)
  NOSTROMO_MASTER_PLAN                  MASTER_PLAN.md the OD-<n> ids are checked against (lib)
  NOSTROMO_I8_PR_JSON                   test hook: PR views instead of gh (see _pr_views)
  NOSTROMO_I8_LINK_SINCE                test hook: the ISO instant C1's link rule starts at (default
                                        LINK_REQUIRED_SINCE; the /tick FLOOR runs with no env)
  NOSTROMO_REPO_ROOT / NOSTROMO_INSTRUMENTS_DIR  (via lib)

EXIT  0 = pass, 1 = unbacked fix-claiming closes, 2 = VACUOUS (a FAILURE).
Read-only: reads the escalations log, floor-config and MASTER_PLAN.md, walks the tree for
basenames, runs `git ls-files/log/show` and `gh pr view`; mutates nothing.

close_backed() is the same backing test as a library call: escalation-aging uses it to decide
whether a `resolved` close may stand (C5c: within 5 minutes of filing; C0, panel wf_0139ed28-138:
every resolved close at/after its BACKING_REQUIRED_SINCE, whatever the gap).
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import importlib.util
import json
import os
import pathlib
import re
import sys
import time

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I8"
SLUG = "close-without-fix"

# --- vocabulary (normalised, word-boundary matched) --------------------------------------------
# Exempt markers split into STRONG and WEAK (harness hardening, operator GO 2026-09-18 /blockers
# "targeted hardening pass"). The recurring panel finding: CLOSE-OR-BLOCK is satisfiable by a bare
# stand-down marker, so a SELF-FIXABLE defect can be laundered closed with prose ("stood down") and
# no code delta. The fix is NOT to require an artifact on every exempt close — a genuine operator
# decision / supersession legitimately has none — but to distinguish the two:
#
#   STRONG_EXEMPT — a close carrying external DECISION authority (an operator ruling/gate, a
#   supersession, a duplicate/retire, a by-decision, or the technical fact non-load-bearing). This
#   IS a legitimate close without a code delta; it ALWAYS wins, exactly as before.
#
#   WEAK_EXEMPT — the stand-down family a session can assert about its OWN work (advisory, stand
#   down, known gap, transient). A close carrying ONLY a weak marker is still fine UNLESS it also
#   CLAIMS a fix AND references no checkable artifact — that combination is the laundering vector
#   (a self-fixable defect "stood down" while claiming it was handled), and it is now FLAGGED.
#
# Corpus-safe (proven zero-flip on the live escalations.jsonl 2026-09-18): every existing exempt
# fix-claiming close carries a STRONG marker (operator gate/ruled, superseded, by-directive) or an
# artifact, so none flips; the change only future-proofs against a bare-stand-down fix-claim.
STRONG_EXEMPT = (
    "superseded", "supersedes", "shadowed",
    "non load bearing", "known accepted limitation", "retired", "archived", "duplicate",
    "wont fix", "will not act", "by decision",
)
# OPERATOR authority is STRONG only when it is checkable (C5b, adversary panel wf_8b4b380d-fc0):
# the close must cite an `OD-<n>` that MASTER_PLAN.md actually carries. "Operator ruled" on its
# own is a sentence anyone can type, and it used to exempt a fix-claiming close outright.
OPERATOR_MARKERS = (
    "operator accepted", "operator constrained", "operator ruled", "operator ruling",
    "operator directive", "operator decision", "operator gated", "operator gate",
)
WEAK_EXEMPT = (
    "advisory", "stand down", "stood down", "known gap", "transient", "expired",
)
# Union kept for any external reference / back-compat (e.g. a caller importing EXEMPT_MARKERS).
EXEMPT_MARKERS = STRONG_EXEMPT + OPERATOR_MARKERS + WEAK_EXEMPT
OD_RE = re.compile(r"(?<![A-Za-z0-9])OD-(\d{1,5})(?![0-9])", re.I)
# Fix-claim markers: the text asserts a change was actually made.
FIX_MARKERS = (
    "real fix", "real edit", "fix landed", "edit landed", "landed", "real surface change",
    "real state change", "root cause fixed", "implemented", "wrote", "fixed", "corrected",
    "commit", "committed", "merged", "ff merged", "added", "patched", "registered fix",
    # Paraphrases that passed as decision closes while asserting a change was made
    # (escalation panelfbc0:U2: "now carries", "moved", "capped", "now says").
    "now carries", "now says", "now reads", "now names", "moved", "capped", "rewritten",
    "re-ticked", "removed", "updated", "edited",
)

FALSEY = {"", "false", "no", "0", "none", "null", "unresolved", "open", "pending"}
CLOSE_STATES = {"resolved", "superseded", "stood_down", "cleared", "closed"}
# States/statuses/dispositions that mean the row is STILL OPEN — never a close.
OPEN_MARKERS = {"open", "carried", "pending", "surfaced_operator", "known_gap", "acknowledged"}
CLOSE_DISPOSITIONS = {
    "resolved", "superseded", "stood_down", "cleared", "closed", "operator_gated",
    "root_cause_fixed", "record_corrected", "fixed", "fixing_now", "fixed_now",
    "corrected_now", "mitigated_now",
}

# File-path tokens: a name (with optional dir prefix) ending in a code/doc/data extension,
# with a trailing anchor so `.jsonl` is captured whole (not truncated to `.json`, which is a
# substring of it — the "a pattern can match the thing it excludes" class).
_FILE_EXT = (
    "jsonl", "json", "py", "md", "sh", "hcl", "rs", "dart", "js", "ts", "yaml", "yml",
    "txt", "pem", "toml", "html", "htm",
)
FILE_RE = re.compile(
    r"([A-Za-z0-9._/\-]+\.(?:" + "|".join(sorted(_FILE_EXT, key=len, reverse=True)) + r"))(?![A-Za-z0-9])"
)
PR_RE = re.compile(r"#(\d{2,5})(?!\d)")
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b")

_SKIP_DIRS = {
    ".git", "target", "node_modules", "build", ".dart_tool", ".pub-cache", "worktrees",
    ".venv", "venv", "dist", "__pycache__", ".next", ".cache",
}


def _norm(text) -> str:
    """Lowercase; `_`/`-` -> space; collapse whitespace (same normaliser as escalation-aging)."""
    return re.sub(r"\s+", " ", re.sub(r"[_\-]+", " ", str(text).lower())).strip()


def _has_marker(text, markers) -> bool:
    n = _norm(text)
    return any(re.search(r"\b" + re.escape(_norm(m)) + r"\b", n) for m in markers)


def _s_get(row, key) -> str:
    try:
        v = row.get(key)
    except Exception:
        return ""
    if v is None or isinstance(v, (dict, list, tuple, set)):
        return ""
    return str(v).strip()


# --- file-existence index (basename-anywhere) --------------------------------------------------
_INDEX_CACHE: tuple | None = None


def _search_roots() -> list:
    """Roots to walk for file existence: the instrument's repo, the runtime reports dir, and the
    checkout that OWNS that reports dir (so a runtime file named by basename — harness-summary.json,
    reruns.jsonl — and a tracked file named by basename — MASTER_PLAN.md, super-tick.md — both
    resolve, whether or not the reports dir and the code tree are the same clone)."""
    roots = []
    try:
        roots.append(lib.repo_root())
    except Exception:
        pass
    try:
        rd = lib.reports_dir()
        roots.append(rd)
        roots.append(rd.parent.parent)  # the checkout root owning <root>/reports/orchestrator
    except Exception:
        pass
    seen, uniq = set(), []
    for r in roots:
        try:
            rp = pathlib.Path(r).resolve()
        except Exception:
            continue
        if str(rp) in seen:
            continue
        seen.add(str(rp))
        uniq.append(rp)
    return uniq


def _build_index() -> tuple:
    global _INDEX_CACHE
    if _INDEX_CACHE is not None:
        return _INDEX_CACHE
    exact, base = set(), set()
    base_to_paths: dict = {}  # basename -> [absolute paths], for git-history corroboration (#3)
    for root in _search_roots():
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        try:
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in _SKIP_DIRS]
                for fn in fns:
                    base.add(fn)
                    base_to_paths.setdefault(fn, []).append(os.path.join(dp, fn))
                    try:
                        exact.add(os.path.relpath(os.path.join(dp, fn), root))
                    except Exception:
                        pass
        except Exception:
            continue
    _INDEX_CACHE = (exact, base, base_to_paths)
    return _INDEX_CACHE


def _strip_path_prefix(token: str) -> str:
    """Drop leading "./" and "/" prefixes only. The old `.lstrip("./")` removed EVERY leading
    '.' and '/' character, so a dot-prefixed repo path lost its dot: `.mcp.json` became
    `mcp.json` (absent everywhere) and `.nostromo-review-agent/commands/tick.md` became `claude/...`, and a
    genuinely backed close read as names-absent-file (panel wf_81328085-274)."""
    token = token.strip()
    while token.startswith("./") or token.startswith("/"):
        token = token[2:] if token.startswith("./") else token[1:]
    return token


def _file_present(token: str) -> bool:
    """Does a file with this token EXIST — by exact relative path, or by basename anywhere?
    Used only for MESSAGING (distinguishing 'names an absent file' from 'names a present file
    that is not git-backed'). Backing a fix-claim uses _file_check, which is stricter (#3, C4c)."""
    token = _strip_path_prefix(token)
    if not token:
        return False
    exact, base, _paths = _build_index()
    if token in exact:
        return True
    return os.path.basename(token) in base


# Files that ALWAYS exist and that the loop rewrites itself every tick, so naming one proves
# nothing landed: "Fixed: … corrected, see MASTER_PLAN.md" turned a live critical green through
# the exact-path arm (adversary panel wf_c9afd330-240 C0, reproduced). Matched on the basename,
# so any path ending in one of them is covered.
ALWAYS_PRESENT_BASENAMES = frozenset(("MASTER_PLAN.md", "ORCHESTRATOR_STATUS.md"))

# Loop-written runtime state (C4c, adversary panel wf_8b4b380d-fc0). #758's denylist named only
# the two files above, so escalations.jsonl, pane-state.json, orchestrator-*.jsonl and
# harness-summary.json — all rewritten every tick, so always "recent" — each backed a close. The
# tracked-file rule below already excludes them (they are gitignored); these two checks are the
# belt-and-braces that keep a runtime path out even if one is ever tracked somewhere.
RUNTIME_DIR_RE = re.compile(r"(^|/)reports/orchestrator(/|$)")
RUNTIME_BASENAME_RE = re.compile(
    r"^(?:escalations\.jsonl|pane-state\.json|harness-summary\.json|reruns\.jsonl"
    r"|floor-history\.jsonl|floor-config\.json|coordination-hints\.json|notification-dedup\.json"
    r"|memory-sync-state\.json|slack-channels\.json|slack-open-questions\.json"
    r"|slack-setup-notice\.json|usage-trend\.jsonl|git-push-broadcasts\.jsonl"
    r"|adversarial-narrow\.jsonl|(?:orchestrator|super-tick|bus|audit)-\d{4}-\d{2}-\d{2}[^/]*)$"
)


def _is_ledger_file(token: str) -> bool:
    return os.path.basename(_strip_path_prefix(token)) in ALWAYS_PRESENT_BASENAMES


def _is_runtime_path(token: str) -> bool:
    t = _strip_path_prefix(token).replace("\\", "/")
    return bool(RUNTIME_DIR_RE.search(t) or RUNTIME_BASENAME_RE.match(os.path.basename(t)))


# --- the escalation's evidence window (C4a) ------------------------------------------------------
EVIDENCE_SLACK_BEFORE = datetime.timedelta(hours=6)    # a fix may merge before its incident is filed
EVIDENCE_SLACK_AFTER = datetime.timedelta(minutes=10)  # and be cited moments after it lands


def _utc(t):
    if t is None:
        return None
    return t.replace(tzinfo=datetime.timezone.utc) if t.tzinfo is None else t


def _parse(value):
    try:
        return _utc(datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00")))
    except Exception:
        return None


def _iso(t) -> str:
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if t else "?"


def evidence_window(filed_at, close_at=None):
    """[filed − 6 h, close + 10 min], or None when the escalation's filing time is unknown."""
    filed_at = _utc(filed_at)
    if filed_at is None:
        return None
    end = _utc(close_at) or datetime.datetime.now(datetime.timezone.utc)
    return (filed_at - EVIDENCE_SLACK_BEFORE, end + EVIDENCE_SLACK_AFTER)


def _gitdate(t) -> str:
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S +0000")


# --- the LINK between an artifact and the escalation (C1, adversary panel wf_0139ed28-138) -------
# The window alone was the whole test, so an artifact that merely happened in the window backed
# the close: "corrected in CLAUDE.md" (a docs file touched almost every hour by memory-promotion
# PRs) and "FIXED by #804" (a docs PR) both backed a made-up escalation, and two live closes were
# backed only by #767, a PR that fixed neither fault. An artifact now backs a close only when it
# NAMES the escalation: the PR's title or body, the message of a commit that touched the cited
# file, or the cited SHA's own message must contain the escalation's `id` (for an id-less legacy
# escalation, the first LINK_REASON_PREFIX_CHARS characters of its reason, which must be at least
# MIN_LINK_REASON_CHARS long to be distinctive). The window stays as a second condition.
# Closes stamped before LINK_REQUIRED_SINCE are judged as before (history is kept).
# NOSTROMO_I8_LINK_SINCE overrides the instant (tests only: the /tick FLOOR runs this with no env).
LINK_REQUIRED_SINCE = datetime.datetime(2026, 9, 24, 2, 0, 0, tzinfo=datetime.timezone.utc)
MIN_LINK_ID_CHARS = 4
MIN_LINK_REASON_CHARS = 12
LINK_REASON_PREFIX_CHARS = 40


def link_required_since():
    raw = os.environ.get("NOSTROMO_I8_LINK_SINCE", "").strip()
    return _parse(raw) if raw and _parse(raw) is not None else LINK_REQUIRED_SINCE


def link_tokens(esc_rows) -> list:
    """The normalised names an artifact must contain to be linked to these escalation rows: each
    row's `id`, else a distinctive prefix of its `reason`. [] when none of them can be named."""
    out = []
    for r in esc_rows or ():
        if not isinstance(r, dict):
            continue
        rid = _norm(_s_get(r, "id"))
        if rid:
            if len(rid) >= MIN_LINK_ID_CHARS and rid not in out:
                out.append(rid)
            continue
        n = _norm(_s_get(r, "reason"))
        if n.startswith("resolved:"):
            continue
        if len(n) > LINK_REASON_PREFIX_CHARS:
            cut = n[:LINK_REASON_PREFIX_CHARS]
            if n[LINK_REASON_PREFIX_CHARS].isalnum():   # never end the prefix mid-word
                cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
            n = cut.strip()
        if len(n) >= MIN_LINK_REASON_CHARS and n not in out:
            out.append(n)
    return out


def links(text, tokens) -> str:
    """The first token `text` names (delimiter-anchored on the normalised text), or ''."""
    n = _norm(text or "")
    for t in tokens or ():
        if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", n):
            return t
    return ""


class Link(list):
    """The tokens an artifact must name, plus the escalation's filing time and its own text. A PR that
    merged BEFORE the escalation was filed cannot name it; it links the other way round, when the
    escalation names the PR (close-without-fix-prefinding-fix: panelwfad5963:C1/C4 cite #9516)."""
    filed_at = None
    esc_text = ""


def link_for(close_at, esc_rows, filed_at=None):
    """None when this close predates LINK_REQUIRED_SINCE (no link needed, history kept), else the
    tokens an artifact must name. An undateable close cannot be proven old, so it needs a link."""
    if close_at is not None and close_at < link_required_since():
        return None
    out = Link(link_tokens(esc_rows))
    out.filed_at = _utc(filed_at)
    out.esc_text = "\n".join(str(v) for r in esc_rows or () if isinstance(r, dict)
                             for k, v in r.items() if isinstance(v, str) and k not in ("closes", "close_reason"))
    return out


def _link_desc(link) -> str:
    return ", ".join(repr(t) for t in (link or [])[:2]) or "(nothing nameable)"


# --- where evidence may live: the observer repo and the execution repo ---------------------------
_CFG = None


def _floor_cfg() -> dict:
    global _CFG
    if _CFG is None:
        try:
            _CFG = json.loads((lib.reports_dir() / "floor-config.json").read_text())
        except Exception:
            _CFG = {}
        if not isinstance(_CFG, dict):
            _CFG = {}
    return _CFG


_CVR = None
_CVR_ERR = ""


def _cvr():
    """claim-vs-rerun (I7), imported so the execution repo, its `execution_branch_include` and the
    `also_audit_repos` allowlists are read by ONE implementation for both gates: a second copy is
    how two gates start attributing the same PR to different plans. A load failure is printed and
    leaves only the observer repo able to back a close (fail closed, never open)."""
    global _CVR, _CVR_ERR
    if _CVR is None and not _CVR_ERR:
        try:
            p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-claim-vs-rerun.py")
            spec = importlib.util.spec_from_file_location("nostromo_i7_for_i8", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _CVR = mod
        except Exception as exc:  # noqa: BLE001
            _CVR_ERR = f"{type(exc).__name__}: {exc}"
            print(f"    WARN: I8 cannot load claim-vs-rerun ({_CVR_ERR}) - execution-repo "
                  "PRs and files cannot back a close")
    return _CVR


def _origin_slug(path) -> str:
    rc, out, _e = lib.run(["git", "-C", str(path), "remote", "get-url", "origin"], timeout=6)
    m = re.search(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$", out.strip()) if rc == 0 else None
    return m.group(1) if m else ""


def _exec_slug() -> str:
    cvr = _cvr()
    return str(cvr._exec_repo() or "") if cvr is not None else ""


_EXEC_CLONE = ()  # () = not looked up yet; None = no local clone


def _exec_clone():
    """A local clone of the execution repo: floor-config `execution_repo_dir` (the key
    unmerged-work reads), else any also-audit dir or sibling clone whose origin IS the
    execution repo. A directory whose origin is some other repo is never trusted."""
    global _EXEC_CLONE
    if _EXEC_CLONE != ():
        return _EXEC_CLONE
    _EXEC_CLONE = None
    slug = _exec_slug().lower()
    if slug:
        cfg = _floor_cfg()
        cands = [cfg.get("execution_repo_dir"), cfg.get("execution_repo_path")]
        cands += [a.get("dir") if isinstance(a, dict) else a for a in cfg.get("also_audit_repos") or []]
        try:
            cands.append(str(lib.repo_root().resolve().parent / slug.split("/")[-1]))
        except Exception:
            pass
        for c in cands:
            if c and os.path.isdir(str(c)) and _origin_slug(c).lower() == slug:
                _EXEC_CLONE = pathlib.Path(str(c))
                break
    return _EXEC_CLONE


def _evidence_repos() -> list:
    repos = []
    try:
        repos.append(lib.repo_root())
    except Exception:
        pass
    ex = _exec_clone()
    if ex is not None and all(str(ex) != str(r) for r in repos):
        repos.append(ex)
    return repos


_TRACKED: dict = {}


def _tracked(repo) -> tuple:
    """(set of tracked paths, {basename: [paths]}) for one repo — `git ls-files`, cached."""
    key = str(repo)
    if key not in _TRACKED:
        rc, out, _e = lib.run(["git", "-C", key, "ls-files", "-z"], timeout=60)
        paths = {p for p in out.split("\0") if p} if rc == 0 else set()
        paths = {p for p in paths if not RUNTIME_DIR_RE.search(p)}
        by_base: dict = {}
        for p in paths:
            by_base.setdefault(os.path.basename(p), []).append(p)
        _TRACKED[key] = (paths, by_base)
    return _TRACKED[key]


def _tracked_matches(token: str) -> list:
    """[(repo, relpath)] for a cited file: an exact tracked path, a path the token is a suffix
    of (or that is a suffix of an absolute token), or — for a bare name — a basename match."""
    tok = _strip_path_prefix(token)
    out = []
    for repo in _evidence_repos():
        paths, by_base = _tracked(repo)
        if tok in paths:
            out.append((repo, tok))
        elif "/" in tok:
            out += [(repo, p) for p in paths if p.endswith("/" + tok) or tok.endswith("/" + p)]
        else:
            out += [(repo, p) for p in by_base.get(tok, ())]
    return out


_TOUCH_CACHE: dict = {}
_REFS_CACHE: dict = {}


def _landed_refs(repo) -> list:
    """HEAD plus the remote default branch: a shared execution clone's HEAD is often a lane's
    branch, behind origin/main, where the fix the close cites actually landed. Deliberately not
    `--all`: another programme's unmerged branch is not this fix landing."""
    key = str(repo)
    if key not in _REFS_CACHE:
        refs = ["HEAD"]
        for ref in ("origin/HEAD", "origin/main", "origin/master"):
            rc, _o, _e = lib.run(["git", "-C", key, "rev-parse", "--verify", "-q", ref], timeout=6)
            if rc == 0:
                refs.append(ref)
                break
        _REFS_CACHE[key] = refs
    return _REFS_CACHE[key]


def _touches_in(repo, rel: str, win) -> list:
    """[(sha, message)] of the commits on a landed ref that touched this tracked file inside the
    window (committer date), newest first."""
    key = (str(repo), rel, win)
    if key not in _TOUCH_CACHE:
        rc, out, _e = lib.run(["git", "-C", str(repo), "log", *_landed_refs(repo),
                               f"--since={_gitdate(win[0])}", f"--until={_gitdate(win[1])}",
                               "--format=%H%x1f%B%x1e", "--", rel], timeout=20)
        got = []
        if rc == 0:
            for rec in out.split("\x1e"):
                sha, _sep, msg = rec.strip().partition("\x1f")
                if sha:
                    got.append((sha, msg))
        _TOUCH_CACHE[key] = got
    return _TOUCH_CACHE[key]


def _file_check(token: str, win, link=None):
    """-> (True, what) when a cited file backs the close, else (False, (kind, why)).
    `link` (C1): None = no link needed; else a commit touching the file in the window must also
    name one of these tokens in its message."""
    tok = _strip_path_prefix(token)
    if not tok:
        return False, ("no-artifact", f"{token!r} is not a path")
    if _is_ledger_file(tok):
        return False, ("names-only-ledger-file",
                       f"{tok} always exists and the loop edits it itself, so it proves nothing landed")
    if _is_runtime_path(tok):
        return False, ("names-runtime-file",
                       f"{tok} is loop-written runtime state (reports/orchestrator/ or a per-tick "
                       f"log), never evidence of a fix")
    hits = _tracked_matches(tok)
    if not hits:
        if _file_present(tok):
            return False, ("name-not-git-backed",
                           f"{tok} exists but is not git-tracked in the observer or execution repo")
        return False, ("names-absent-file", f"{tok} does not exist")
    if win is None:
        return False, ("unwindowable", f"{tok} is tracked, but this close's escalation window is unknown")
    touched = False
    for repo, rel in hits:
        commits = _touches_in(repo, rel, win)
        if not commits:
            continue
        touched = True
        if link is None:
            return True, f"{rel} (committed in window)"
        for sha, msg in commits:
            t = links(msg, link)
            if t:
                return True, f"{rel} (committed in window by {sha[:9]}, whose message names {t!r})"
    if touched:
        return False, ("file-unlinked",
                       f"{tok} was committed in this escalation's window, but no commit that touched "
                       f"it names the escalation ({_link_desc(link)}) in its message")
    return False, ("file-out-of-window",
                   f"{tok} is tracked, but no commit touched it in this escalation's window "
                   f"{_iso(win[0])}..{_iso(win[1])}")


_SHA_CACHE: dict = {}


def _sha_info(sha: str):
    """(committer time, message) of a commit in THIS repo, or None when the hex is not a commit here."""
    if sha not in _SHA_CACHE:
        try:
            repo = lib.repo_root()
        except Exception:
            repo = pathlib.Path(".")
        rc, out, _e = lib.run(["git", "-C", str(repo), "show", "-s", "--format=%cI%n%B",
                               sha + "^{commit}"], timeout=10)
        info = None
        if rc == 0 and out.strip():
            first, _nl, msg = out.strip().partition("\n")
            t = _parse(first)
            info = (t, msg) if t is not None else None
        _SHA_CACHE[sha] = info
    return _SHA_CACHE[sha]


def _sha_time(sha: str):
    """Committer time of a commit in THIS repo, or None when the hex is not a commit here."""
    info = _sha_info(sha)
    return info[0] if info else None


def _sha_check(sha: str, win, link=None):
    """None when the hex is not a commit in this repo (noise, as before); else (backs, detail).
    The same window as a PR (C4): an old, unrelated commit that happens to resolve no longer
    backs a close. With `link` (C1), its message must also name the escalation."""
    info = _sha_info(sha)
    if info is None:
        return None
    t, msg = info
    if win is None:
        return False, ("unwindowable", f"{sha} resolves, but this close's escalation window is unknown")
    if win[0] <= t <= win[1]:
        if link is not None and not links(msg, link):
            return False, ("sha-unlinked", f"{sha} was committed {_iso(t)}, inside the window, but its "
                                           f"message does not name the escalation ({_link_desc(link)})")
        return True, f"{sha} (committed {_iso(t)})"
    return False, ("sha-out-of-window",
                   f"{sha} was committed {_iso(t)}, outside this escalation's window "
                   f"{_iso(win[0])}..{_iso(win[1])}")


# --- PR-number resolution (F1, panel whrm62j6s; C4, panel wf_8b4b380d-fc0) --------------------
# F1: a PR number must RESOLVE (a fabricated #99999 used to back a close). C6 then required it to
# have merged in the last 7 days — but sampleproject merges peer programmes' PRs by the dozen each
# day, so "Fixed by #7935 (merged)" on an unrelated classification refactor still backed a
# critical. C4: the PR must have merged inside THIS escalation's window, and a PR in a shared repo
# must be on one of THIS plan's branches.
_GH_OK = None
_REPOS = None
_VIEW_CACHE: dict = {}


def _gh_available():
    global _GH_OK
    if _GH_OK is None:
        # `gh auth token` reads the stored credential locally and makes no API call. `gh auth
        # status` validates the token against the API, so it fails while GitHub rate-limits the
        # account, which made this whole PR arm "blind" and reported backed closes as unbacked
        # (escalation tick0539:github-api-rate-limited, 2026-09-25 05:39). A lookup that then
        # fails on the rate limit is reported per PR as pr-lookup-failed (CANNOT-SEE).
        rc, _o, _e = (1, "", "")  # Credential lookups disabled in review.
        _GH_OK = rc == 0
    return _GH_OK


def _pr_repos() -> list:
    """[(slug, role, include_rx)]: the observer repo (any branch — it is this harness's own repo),
    the execution repo (branch must match `execution_branch_include`), and each also-audit repo
    that carries a `branch_include`. Nothing else: a repo with no plan allowlist cannot tell this
    plan's PRs from a peer programme's, so its PRs never back a close."""
    global _REPOS
    if _REPOS is None:
        repos = []
        try:
            obs = _origin_slug(lib.repo_root())
        except Exception:
            obs = ""
        if obs:
            repos.append((obs, "observer", None))
        cvr = _cvr()
        if cvr is not None:
            ex = _exec_slug()
            if ex and ex.lower() != obs.lower():
                repos.append((ex, "execution", cvr._branch_include_rx()))
            for slug, _tag, rx in cvr._also_audit_repos():
                if slug.lower() not in {r[0].lower() for r in repos}:
                    repos.append((slug, "also-audit", rx))
        _REPOS = repos
    return _REPOS


def _pr_views(n: str):
    """Yield (slug, role, include_rx, view) for each configured repo in which PR #n exists —
    LAZILY, in _pr_repos() order, so _pr_check stops at the first view that backs and the gh
    path costs about one call per PR, as before C4. Views are cached per (repo, n). Raises
    _GhBlind when the PR arm cannot look at all (gh unavailable).

    A repo whose lookup FAILED (both the REST and the GraphQL source errored) yields a view
    {"_lookup_failed": "<why>"}: that is CANNOT-SEE, never evidence the PR does not exist
    (2026-09-24: with the GraphQL budget exhausted, `gh pr view` failed and #739, a real merged
    PR, was reported "not a PR", which un-backed an honoured close and flipped two gates to FAIL).

    Test hook NOSTROMO_I8_PR_JSON: a JSON file mapping "<n>" to one view or a list of views,
    each {"repo": "<owner/name>", "state", "mergedAt", "headRefName", "title", "body"}. A view with no `repo` is
    an observer-repo PR. A view whose repo is not one of _pr_repos() is kept, as "unconfigured",
    so the selftest can prove a PR from an unlisted repo never backs. A view carrying
    `"lookup_failed": true` simulates a lookup that could not be answered."""
    repos = _pr_repos()
    fx = os.environ.get("NOSTROMO_I8_PR_JSON")
    if fx:
        try:
            got = json.loads(pathlib.Path(fx).read_text()).get(n) or []
        except Exception:
            got = []
        got = [got] if isinstance(got, dict) else got
        obs = next((r[0] for r in repos if r[1] == "observer"), "")
        for v in got:
            if not isinstance(v, dict):
                continue
            slug = str(v.get("repo") or obs)
            if v.get("lookup_failed"):
                v = {"_lookup_failed": "simulated: the REST and GraphQL lookups both failed"}
            hit = next((r for r in repos if r[0].lower() == slug.lower()), None)
            yield (slug, hit[1], hit[2], v) if hit else (slug, "unconfigured", None, v)
        return
    if not _gh_available():
        raise _GhBlind()
    for slug, role, rx in repos:
        key = (slug, n)
        if key not in _VIEW_CACHE:
            cached = _merged_cache_get(slug, n)
            if cached is not None:
                _VIEW_CACHE[key] = cached
            else:
                _VIEW_CACHE[key] = _lookup_pr(slug, n)
                _merged_cache_put(slug, n, _VIEW_CACHE[key])
        if _VIEW_CACHE[key] is not None:
            yield slug, role, rx, _VIEW_CACHE[key]


# Disk cache of MERGED PR views (escalation tick0648:i8-floor-timeout). A merged PR's state,
# mergedAt, head branch, title and body are what this gate reads, and after the merge only a
# later edit of the title or body can change them. Looking up every cited PR on every run took
# 95 of 103 s (127 sequential GitHub calls on 2026-09-25), past the floor's 120 s per-gate
# timeout, so each floor run reported this gate as GATE-ERROR. Only MERGED views are cached;
# open, closed, absent and failed lookups are always asked again. Entries expire after
# NOSTROMO_I8_PR_CACHE_TTL_H hours (default 24) so an edited PR body is picked up within a day.
# NOSTROMO_I8_NO_PR_CACHE=1 disables the cache.
_MERGED_CACHE = None


def _merged_cache_path():
    return lib.reports_dir() / "instruments" / "i8-merged-pr-cache.json"


def _merged_cache_load():
    global _MERGED_CACHE
    if _MERGED_CACHE is None:
        _MERGED_CACHE = {}
        if os.environ.get("NOSTROMO_I8_NO_PR_CACHE") != "1":
            try:
                _MERGED_CACHE = json.loads(_merged_cache_path().read_text())
            except Exception:
                _MERGED_CACHE = {}
    return _MERGED_CACHE


def _merged_cache_ttl_s():
    try:
        return float(os.environ.get("NOSTROMO_I8_PR_CACHE_TTL_H", "24")) * 3600
    except ValueError:
        return 24 * 3600


def _merged_cache_get(slug: str, n: str):
    ent = _merged_cache_load().get(f"{slug.lower()}#{n}")
    if not isinstance(ent, dict) or not isinstance(ent.get("view"), dict):
        return None
    try:
        age = time.time() - float(ent.get("at", 0))
    except (TypeError, ValueError):
        return None
    if age < 0 or age > _merged_cache_ttl_s():
        return None
    return ent["view"]


def _merged_cache_put(slug: str, n: str, view):
    if os.environ.get("NOSTROMO_I8_NO_PR_CACHE") == "1":
        return
    if not isinstance(view, dict) or view.get("_lookup_failed"):
        return
    if str(view.get("state", "")).upper() != "MERGED":
        return
    cache = _merged_cache_load()
    cache[f"{slug.lower()}#{n}"] = {"at": time.time(), "view": view}
    path = _merged_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(cache))
        os.replace(tmp, path)
    except OSError:
        pass  # the cache only saves time; failing to write it never changes a verdict


def _lookup_pr(slug: str, n: str):
    """One PR's view in one repo -> the view dict, None when the PR does not exist there, or
    {"_lookup_failed": why} when neither source could answer.

    REST first (`gh api repos/<o>/<r>/pulls/<n>`, the core REST budget), GraphQL (`gh pr view`)
    only when REST fails for a reason other than 404: the GraphQL budget is shared fleet-wide and
    is the one that runs out. A 404 from REST, or GraphQL's "Could not resolve to a PullRequest",
    is absence; anything else (rate limit, network, auth) is a failed lookup, never absence."""
    rc, o, e = lib.run(["gh", "api", f"repos/{slug}/pulls/{n}"], timeout=15)
    if rc == 0:
        try:
            d = json.loads(o)
            merged = d.get("merged_at")
            state = "MERGED" if merged else ("OPEN" if str(d.get("state")).lower() == "open" else "CLOSED")
            return {"state": state, "mergedAt": merged, "headRefName": (d.get("head") or {}).get("ref"),
                    "title": d.get("title") or "", "body": d.get("body") or ""}
        except Exception as exc:  # noqa: BLE001 — fall through to GraphQL
            e = f"REST output unparseable: {exc}"
    elif "HTTP 404" in (e or "") or "Not Found" in (e or ""):
        return None
    rest_why = (e or "").strip().splitlines()[-1:] or [f"rc={rc}"]
    rc2, o2, e2 = lib.run(["gh", "pr", "view", n, "-R", slug, "--json",
                           "state,mergedAt,headRefName,title,body"], timeout=15)
    if rc2 == 0:
        try:
            return json.loads(o2)
        except Exception:
            pass
    if "Could not resolve to a PullRequest" in (e2 or ""):
        return None
    gql_why = (e2 or "").strip().splitlines()[-1:] or [f"rc={rc2}"]
    return {"_lookup_failed": f"REST: {rest_why[0][:100]}; GraphQL: {gql_why[0][:100]}"}


class _GhBlind(Exception):
    """gh is unavailable: the PR arm cannot look."""


def _pr_check(n: str, win, link=None):
    """-> (True, what) when PR #n backs the close, else (False, [(kind, why), ...])."""
    rej, seen, failed = [], 0, []
    try:
        for slug, role, rx, v in _pr_views(n):
            if v.get("_lookup_failed"):
                failed.append(("pr-lookup-failed",
                               f"#{n} could not be looked up in {slug} ({v['_lookup_failed']}): "
                               f"CANNOT-SEE, not evidence that the PR is absent"))
                continue
            seen += 1
            ok, why = _pr_view_backs(n, slug, role, rx, v, win, link)
            if ok:
                return True, why
            rej.append(why)
    except _GhBlind:
        return False, [("pr-unverifiable", f"#{n} cannot be verified: gh has no stored credential, "
                                           f"so the PR arm is blind and does not count it (fail "
                                           f"closed; CANNOT-SEE, not evidence the PR is absent)")]
    if not seen and failed:
        return False, failed
    if not seen:
        return False, [("pr-unresolved", f"#{n} is not a PR in the observer, execution or "
                                         f"also-audit repos")]
    return False, rej + failed


def _pr_view_backs(n, slug, role, rx, v, win, link=None):
    """-> (True, what) when this one view of PR #n backs the close, else (False, (kind, why)).
    Attribution is checked before the window: a peer programme's PR is not this fix at any time."""
    head = str(v.get("headRefName") or "")
    if str(v.get("state", "")).upper() != "MERGED":
        return False, ("pr-unresolved", f"#{n} in {slug} is {v.get('state') or 'not merged'}")
    if role == "unconfigured":
        return False, ("pr-peer-programme", f"#{n} is in {slug}, which is not the observer, "
                                            f"execution or an also-audit repo")
    # A PR MASTER_PLAN cites is this plan's whatever its branch (panelwf813d7b:M7: #9289 on
    # PR/l6-lake-coi-row-9241 under `^PR/secfix-`). A bare cite names the execution repo only.
    cited = role != "observer" and lib.plan_cites_pr(n, slug, bare=(role == "execution"))
    if role != "observer" and rx is None and not cited:
        return False, ("pr-peer-programme", f"#{n} is in the {role} repo {slug}, which has no valid "
                                            f"branch allowlist, so it cannot be tied to this plan")
    if role != "observer" and not cited and not lib.plan_branch_matches(rx, head):
        return False, ("pr-peer-programme", f"#{n} in {slug} is on branch {head!r}, outside this "
                                            f"plan's allowlist {rx.pattern!r} (another programme's PR)")
    m = _parse(v.get("mergedAt"))
    if m is None:
        return False, ("pr-unresolved", f"#{n} in {slug} has no parseable mergedAt")
    if win is None:
        return False, ("unwindowable", f"#{n} merged {_iso(m)}, but this close's escalation "
                                       f"window is unknown")
    if not win[0] <= m <= win[1]:
        return False, ("pr-out-of-window", f"#{n} in {slug} merged {_iso(m)}, outside this "
                                           f"escalation's window {_iso(win[0])}..{_iso(win[1])}")
    if link is not None:
        # The link must be in the title and body AS THEY STOOD WHEN THE PR MERGED. A name edited
        # in after the merge shows only that someone typed it later, not that the fix was built
        # for the escalation (panele7d7:C0 / panel89b9:C3: three merged PRs had escalation ids
        # added to their bodies seconds before resolved closes cited them).
        hist = _edit_history(slug, n, v)
        if hist.get("_failed"):
            return False, ("pr-edit-history-unreadable",
                           f"#{n} in {slug}: its edit history could not be read ({hist['_failed']}), "
                           f"so the text it had at merge is unknown: CANNOT-SEE, not a backing")
        title, body = _text_at_merge(v, hist, m)
        t = links(f"{title}\n{body}", link)
        if not t:
            if links(f"{v.get('title') or ''}\n{v.get('body') or ''}", link):
                return False, ("pr-linked-after-merge",
                               f"#{n} in {slug} merged {_iso(m)}; its title or body names the "
                               f"escalation only in text edited in AFTER the merge "
                               f"({_link_desc(link)}), which does not back a close")
            filed = getattr(link, "filed_at", None)
            if filed is not None and m < filed and re.search(r"#" + re.escape(str(n)) + r"(?!\d)",
                                                             getattr(link, "esc_text", "")):
                return True, (f"#{n} ({slug}, merged {_iso(m)}, before the escalation was filed at "
                              f"{_iso(filed)}; the escalation itself names #{n})")
            return False, ("pr-unlinked", f"#{n} in {slug} merged {_iso(m)}, inside the window, but "
                                          f"its title and body do not name the escalation "
                                          f"({_link_desc(link)})")
        return True, f"#{n} ({slug}, merged {_iso(m)}, names {t!r} at merge)"
    return True, f"#{n} ({slug}, merged {_iso(m)})"


_EDIT_CACHE: dict = {}
_EDIT_QUERY = ("query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n)"
               "{userContentEdits(first:100){nodes{editedAt diff}} timelineItems(itemTypes:"
               "[RENAMED_TITLE_EVENT],first:100){nodes{... on RenamedTitleEvent{createdAt "
               "previousTitle currentTitle}}}}}}")


def _edit_history(slug: str, n: str, v) -> dict:
    """-> {"edits": [(when, body)], "renames": [(when, previous, current)]} for PR #n, or
    {"_failed": why}. `edits` are the body revisions GitHub keeps (each `diff` is the full body
    of that revision; measured on #904 2026-09-26). An empty `edits` list means the body was
    never edited, so the current body is the body at merge.

    Test hook: under NOSTROMO_I8_PR_JSON a view may carry `"edits": [{"at", "body"}]`,
    `"renames": [{"at", "from", "to"}]` or `"edit_history_failed": true`; absent keys mean no
    edits and no renames."""
    if os.environ.get("NOSTROMO_I8_PR_JSON"):
        if v.get("edit_history_failed"):
            return {"_failed": "simulated: the edit-history lookup failed"}
        return {"edits": [(_parse(e.get("at")), str(e.get("body") or ""))
                          for e in (v.get("edits") or []) if isinstance(e, dict)],
                "renames": [(_parse(r.get("at")), str(r.get("from") or ""), str(r.get("to") or ""))
                            for r in (v.get("renames") or []) if isinstance(r, dict)]}
    key = (slug.lower(), str(n))
    if key in _EDIT_CACHE:
        return _EDIT_CACHE[key]
    owner, _, name = slug.partition("/")
    rc, o, e = lib.run(["gh", "api", "graphql", "-f", f"query={_EDIT_QUERY}", "-f", f"o={owner}",
                        "-f", f"r={name}", "-F", f"n={n}"], timeout=20)
    out = None
    if rc == 0:
        try:
            pr = json.loads(o)["data"]["repository"]["pullRequest"]
            out = {"edits": [(_parse(x.get("editedAt")), str(x.get("diff") or ""))
                             for x in (pr.get("userContentEdits") or {}).get("nodes") or []],
                   "renames": [(_parse(x.get("createdAt")), str(x.get("previousTitle") or ""),
                                str(x.get("currentTitle") or ""))
                               for x in (pr.get("timelineItems") or {}).get("nodes") or [] if x]}
        except Exception as exc:  # noqa: BLE001 — reported as a failed lookup below
            e = f"unparseable GraphQL answer: {exc}"
    if out is None:
        why = (e or "").strip().splitlines()[-1:] or [f"rc={rc}"]
        return {"_failed": why[0][:160]}  # not cached: a later call may succeed
    _EDIT_CACHE[key] = out
    return out


def _text_at_merge(v, hist, merged) -> tuple:
    """-> (title, body) as they stood at `merged`. The title is the previousTitle of the first
    rename after the merge, else the current title. The body is the newest revision edited at or
    before the merge; when the body has revisions but none that old, it is unknown and reads ""."""
    title = str(v.get("title") or "")
    later = sorted((r for r in hist.get("renames") or [] if r[0] is not None and r[0] > merged),
                   key=lambda r: r[0])
    if later:
        title = later[0][1]
    edits = [x for x in hist.get("edits") or [] if x[0] is not None]
    if not edits:
        return title, str(v.get("body") or "")
    before = [x for x in edits if x[0] <= merged]
    return title, (max(before, key=lambda x: x[0])[1] if before else "")


# --- close-row model ---------------------------------------------------------------------------
def _is_close_row(row) -> bool:
    """A genuine CLOSURE/RESOLUTION record (not an open escalation).

    Union of the signals escalation-aging treats as closures, plus an explicit close-class
    `state`/`disposition`. Any row whose state/status/disposition explicitly says OPEN is NOT a
    close, even if it carries a resolution-shaped field."""
    if not isinstance(row, dict):
        return False
    st = _norm(_s_get(row, "state"))
    status = _norm(_s_get(row, "status"))
    disp = _norm(_s_get(row, "disposition"))
    if st in OPEN_MARKERS:
        return False
    if _s_get(row, "label").lower() == "resolution":
        return True
    if _s_get(row, "reason").startswith("resolved:"):
        return True
    if "close_reason" in row or "closes" in row:
        return True
    if st in CLOSE_STATES:
        return True
    if disp in CLOSE_DISPOSITIONS:
        return True
    for f in ("resolution", "resolved", "resolved_at"):
        if f in row and _norm(row.get(f)) not in FALSEY:
            # A row that is otherwise an OPEN escalation but happens to carry a resolution-shaped
            # field is NOT a close (born-resolved / carried shapes).
            if status in OPEN_MARKERS or disp in ("carried", "code_bug", "ledger_defect",
                                                  "sink_fossil", "steer_heeded"):
                return False
            return True
    return False


def _justification(row) -> str:
    # `evidence` is where the kind:"resolution"/ref/disposition shape writes its reason; without
    # it such a close was never read at all.
    return (_s_get(row, "close_reason") or _s_get(row, "evidence") or _s_get(row, "resolution")
            or _s_get(row, "reason"))


def _ident(row) -> str:
    """Which escalation this close names — for a human and for the finding."""
    return (_s_get(row, "closes") or _s_get(row, "reason") or _s_get(row, "id") or "(unnamed)").strip()


def _target_of(row) -> str:
    """The escalation a close row points at: `closes` (the close CLI), else `resolved:<x>`,
    else the disposition shape's `ref`."""
    t = _s_get(row, "closes")
    if not t:
        r = _s_get(row, "reason")
        t = r[len("resolved:"):] if r.lower().startswith("resolved:") else ""
    return (t or _s_get(row, "ref")).strip()


def _close_ts(row) -> str:
    return _s_get(row, "closed_at") or _s_get(row, "ts")


def _parse_close_ts(row):
    """The close row's instant, or None when it has no parseable timestamp."""
    raw = _close_ts(row)
    return _parse(raw) if raw else None


# --- which escalation a close names: resolved to the escalation ROW, keyed canonically ---------
# A close names its escalation by `closes` (the close CLI), a legacy `resolved:<x>` reason, or the
# disposition shape's `ref`. Before #767 the close CLI wrote the escalation's REASON PROSE there;
# since #767 it writes the escalation's `id`. Keyed by that raw string, the two never meet: a later
# id-keyed close could not supersede or retract an earlier prose-keyed one, so an honest re-close
# written with today's CLI could never discharge a first draft written with yesterday's. So each
# close is resolved to the escalation row it names, and keyed by that row's canonical identity:
# its `id` when it has one, else its `reason`. The escalation-aging gate needs no such step: it
# already looks a finding's closes up under both its reason and its id.
_RESOLVE: dict = {"rows": None, "table": None, "memo": {}}


def _esc_key(row) -> str:
    """An escalation row's canonical identity: its `id` when it has one, else its `reason`."""
    return (_s_get(row, "id") or _s_get(row, "reason")).strip().lower()


def _is_born(row) -> bool:
    """A BORN-RESOLVED escalation: one row that is both the escalation and its own close (it
    carries a resolution, its own `id`, and names no OTHER escalation via `closes` /
    `resolved:<x>` / `ref`). It is an escalation for naming and windowing purposes, and a close
    for fix-claim purposes. Without this, such a row never entered the id table: a later close
    BY ITS ID resolved to nothing, and when several born rows shared one reason (the close CLI
    then refuses the prose), no honest close could ever withdraw or back its claim (2026-09-24,
    three ids sharing 'five_hour_cap_killed_four_lanes')."""
    return (isinstance(row, dict) and _is_close_row(row) and bool(_s_get(row, "id").strip())
            and not _target_candidates(row))


def _target_candidates(row) -> list:
    """Every name a close row gives its escalation, in the order they are tried: `closes`, then the
    legacy `resolved:<x>` reason, then `ref`; each also without a trailing " (…)" note."""
    raw = [_s_get(row, "closes")]
    r = _s_get(row, "reason")
    if r.lower().startswith("resolved:"):
        raw.append(r[len("resolved:"):])
    raw.append(_s_get(row, "ref"))
    out = []
    for t in raw:
        t = t.strip().lower()
        for f in (t, t.split(" (")[0].strip()):
            if f and f not in out:
                out.append(f)
    return out


def _esc_table(rows: list):
    """({id: canonical key}, {reason: [(canonical key, filed ts)]}) over every non-close row,
    built once per rows list."""
    if _RESOLVE["rows"] is not rows:
        by_id, by_reason = {}, {}
        for r in rows:
            if not isinstance(r, dict) or (_is_close_row(r) and not _is_born(r)):
                continue
            k = _esc_key(r)
            if not k:
                continue
            rid = _s_get(r, "id").strip().lower()
            if rid:
                by_id.setdefault(rid, k)
            rs = _s_get(r, "reason").strip().lower()
            if rs:
                by_reason.setdefault(rs, []).append((k, _parse(_s_get(r, "ts"))))
        _RESOLVE.update(rows=rows, table=(by_id, by_reason), memo={})
    return _RESOLVE["table"]


def resolve_escalation(rows: list, idx: int):
    """The canonical identity (lower-cased `id`, else `reason`) of the escalation the close at
    rows[idx] names, or None when it names nothing resolvable.

    Each name the close gives (_target_candidates) is tried in order: an escalation whose `id`
    equals it (exact, case-insensitive) wins; else the escalations filed by the close whose
    `reason` equals it. A name that fits escalations with DIFFERENT identities is not resolved and
    stops the search: the close does not say which one it meant, and guessing could let a close on
    one escalation discharge a claim on another. An unresolved close keeps its raw-name key."""
    by_id, by_reason = _esc_table(rows)
    memo = _RESOLVE["memo"]
    if idx in memo:
        return memo[idx]
    close_t = _parse_close_ts(rows[idx])
    out = None
    for t in _target_candidates(rows[idx]):
        if t in by_id:
            out = by_id[t]
            break
        keys = {k for k, ts in by_reason.get(t, ())
                if close_t is None or ts is None or ts <= close_t}
        if len(keys) == 1:
            out = keys.pop()
            break
        if keys:
            break  # ambiguous: this name fits more than one escalation
    memo[idx] = out
    return out


def _index_keys(rows: list, idx: int) -> tuple:
    """The keys the supersession and retraction indexes file the close at rows[idx] under: its raw
    name (the key before this resolver, kept so nothing that linked then stops linking now), plus
    ("esc", <canonical identity>) when the name resolves to exactly one escalation. Two closes are
    on the same finding when they share any key."""
    keys = [("raw", _ident(rows[idx]))]
    k = resolve_escalation(rows, idx)
    if not k and _is_born(rows[idx]):
        k = _esc_key(rows[idx])   # a born-resolved row IS its escalation
    if k:
        keys.append(("esc", k))
    return tuple(keys)


def _named_rows(rows: list, idx: int) -> list:
    """[(row, ts)] of the escalation rows the close at rows[idx] names, filed at or before it:
    every row of the escalation it resolves to (same canonical identity, which covers a re-file
    under the same id with new prose), plus every row whose `id` or `reason` equals its raw name
    (case-insensitive, with and without a trailing "(…)" note)."""
    close = rows[idx]
    t = _target_of(close).lower()
    if not t:
        return []
    forms = {t, t.split(" (")[0].strip()}
    k = resolve_escalation(rows, idx)
    close_t = _parse_close_ts(close)
    out = []
    for i, r in enumerate(rows):
        if i == idx or not isinstance(r, dict) or (_is_close_row(r) and not _is_born(r)):
            continue
        names = {x for x in (_s_get(r, "id").lower(), _s_get(r, "reason").lower()) if x}
        if not (names & forms) and not (k is not None and _esc_key(r) == k):
            continue
        ts = _parse(_s_get(r, "ts"))
        if ts is not None and (close_t is None or ts <= close_t):
            out.append((r, ts))
    return out


def _filed_at(rows: list, idx: int):
    """When the escalation that rows[idx] closes was filed: the first row of the open streak the
    close ends. Escalation rows are the ones _named_rows() finds. A re-file after an EARLIER close
    (one naming the same escalation, by raw name or by resolved identity) starts a new streak, so
    the window then starts at the re-file; a second close of a still-open streak keeps the first
    filing, so a corrected re-close is judged against the same window as the draft it replaces.
    None when no such row (with a parseable ts) exists — the close then has no window."""
    close = rows[idx]
    if _is_born(close):   # filed and closed in one row: its window opens at its own ts
        return _parse(_s_get(close, "ts"))
    t = _target_of(close).lower()
    if not t:
        return None
    forms = {t, t.split(" (")[0].strip()}
    close_t = _parse_close_ts(close)
    k = resolve_escalation(rows, idx)
    filed = [ts for _r, ts in _named_rows(rows, idx)]
    if not filed:
        return None
    prior = []
    for j, r in enumerate(rows):
        if j == idx or not isinstance(r, dict) or not _is_close_row(r):
            continue
        pt = _parse_close_ts(r)
        if pt is None or (close_t is not None and pt >= close_t):
            continue
        if _target_of(r).lower() in forms or (k is not None and resolve_escalation(rows, j) == k):
            prior.append(pt)
    reopened = [p for p in prior if any(f > p for f in filed)]
    if reopened:
        cut = max(reopened)
        return min(f for f in filed if f > cut)
    return min(filed)


# --- OD-<n>: the only operator authority this gate can check (C5b) ----------------------------
def _od_verified(just: str, target: str = ""):
    """-> (True, "OD-<n>") when the text cites an open OD whose MASTER_PLAN.md line names the
    escalation this close targets, else (False, why). The check itself lives in the shared lib,
    so escalation-aging's operator_gated rule uses it too (panele159:C4)."""
    t = (target or "").strip()
    # a prose `closes` (a reason sentence, not an id) cannot be named on an OD line; skip the name test
    return lib.od_verified(just, [t] if t and len(t) <= 80 and " " not in t else None)


# --- retraction: a fix claim WITHDRAWN by a later honoured decision close ---------------------
# Some fixes are genuine but can never be backed: a floor-config value, a MASTER_PLAN record
# correction, a status or harness-summary rewrite, a lane instruction — all gitignored runtime
# state (C4c). The only honest re-disposition of such a close is a decision close that withdraws
# the fix claim. Without this path that re-close could never clear I8, and the floor would sit
# BLOCKED for the whole examine window. A retraction discharges the earlier claim only when
# escalation-aging would HONOUR it too — the same predicate (close_problem_rows) — and when it
# carries no fix marker of its own: a later close that still claims a fix must be BACKED.
_I10 = None
_I10_ERR = ""


def _i10():
    """escalation-aging (I10), imported for its honour predicate so the two gates cannot disagree
    about what an honoured decision close is. A load failure leaves no retraction path (fail closed:
    nothing is discharged) and is printed."""
    global _I10, _I10_ERR
    if _I10 is None and not _I10_ERR:
        try:
            p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-escalation-aging.py")
            spec = importlib.util.spec_from_file_location("nostromo_i10_for_i8", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _I10 = mod
        except Exception as exc:  # noqa: BLE001
            _I10_ERR = f"{type(exc).__name__}: {exc}"
            print(f"    WARN: I8 cannot load escalation-aging ({_I10_ERR}) - no fix claim can be "
                  "retracted this run")
    return _I10


# A DECISION close that says outright it is not a fix ("an operating decision, not a fix", "no
# harness fix landed", "no fix claimed") claims none, whatever change it reports: its "moved" or
# "landed" describes what happened, not a fix of this escalation. Without this the honest stand-down
# that withdrew an unbacked fix claim was itself read as an unbacked fix claim, so it could never
# retract the first one (close-without-fix-stood-down-panel-counted: panelwf46be9e:C1, 2026-10-07).
# A resolved close is never read this way: only a decision close may disclaim.
NO_FIX_RX = re.compile(r"\bnot a fix\b|\bno fix\b|\bno (?:[a-z0-9]+ )?fix(?:es)? (?:landed|claimed|made)\b"
                       r"|\bno code artifact\b")


def _claims_fix(row, just) -> bool:
    """True when close `row` (justification `just`) claims a fix: a fix marker, unless it is a
    decision close that disclaims one (NO_FIX_RX). escalation-aging unloadable: the marker decides."""
    if not _has_marker(just, FIX_MARKERS):
        return False
    i10 = _i10()
    if i10 is None or i10._close_state(row) not in i10.DECISION_STATES:
        return True
    return not NO_FIX_RX.search(_norm(just))


def _escalation_rows(rows: list, idx: int) -> list:
    """[(row, ts)] of the escalation rows the close at rows[idx] names, filed at or before it
    (see _named_rows: its resolved escalation's rows plus raw-name matches)."""
    return _named_rows(rows, idx)


def retraction_problem(rows: list, idx: int, esc_names=None):
    """None when rows[idx] RETRACTS the fix claims on the escalation it names, else why not.

    A retraction is a decision close (stood_down / superseded / operator_gated) that carries NO fix
    marker and that escalation-aging honours for EVERY escalation row it names: reason >= 40 chars,
    stamped >= 5 min after filing, a superseded close naming another existing escalation, an
    operator_gated close citing an OD-<n> that MASTER_PLAN.md carries (close_problem_rows), and,
    after ID_CLOSE_CUTOFF, an id-bearing escalation named by its id rather than its reason."""
    i10 = _i10()
    if i10 is None:
        return f"escalation-aging could not be loaded ({_I10_ERR})"
    row = rows[idx]
    state = i10._close_state(row)
    if state not in i10.DECISION_STATES:
        return f"its state is {state!r}, not a decision close"
    if _claims_fix(row, _justification(row)):
        return "it still claims a fix, so it must be backed rather than retract"
    escs = _escalation_rows(rows, idx)
    if not escs:
        return "no escalation row it names was filed before it"
    names = esc_names if esc_names is not None else i10.escalation_names(rows)
    close_t = _parse(_s_get(row, "ts")) or _parse_close_ts(row)   # I10 times a close by its `ts`
    targets = set(_target_candidates(row))
    id_cutoff = getattr(i10, "ID_CLOSE_CUTOFF", None)
    for er, ets in escs:
        # escalation-aging's other honour rule, which lives in its analyze() rather than in
        # close_problem_rows(): after ID_CLOSE_CUTOFF an id-bearing escalation closes only by its
        # id, so a close that reaches it through its reason prose is not honoured, and retracts
        # nothing here either.
        eid = _s_get(er, "id").strip().lower()
        if (eid and eid not in targets and id_cutoff is not None and close_t is not None
                and close_t >= id_cutoff):
            return ("escalation-aging does not honour it (id-row-closed-by-shared-reason: it "
                    f"reaches {eid!r} by its reason; after ID_CLOSE_CUTOFF an id-bearing escalation "
                    "closes only by its id)")
        p = i10.close_problem_rows(row, close_t, er, ets, names, backed_fn=close_backed)
        if p is not None:
            return f"escalation-aging does not honour it ({p[0]}: {p[1]})"
    return None


# --- backing: one implementation for the per-row verdict, the supersession index and I10 -----
def assess(just: str, win, link=None) -> dict:
    """Every checkable artifact the justification cites, judged against the evidence window and,
    when `link` is a list (C1: the close is at/after LINK_REQUIRED_SINCE), against the escalation's
    names: an artifact backs only if it NAMES the escalation. `link=None` judges by window alone.

    -> {"backed": bool, "backing": [what backed it], "rejections": [(kind, why)], "cited": n}.
    A cheap arm that backs (a file, a SHA) skips the gh lookups."""
    files = list(dict.fromkeys(FILE_RE.findall(just)))
    prs = list(dict.fromkeys(PR_RE.findall(just)))
    shas = list(dict.fromkeys(SHA_RE.findall(just)))
    backing, rej, cited = [], [], len(files)
    for f in files:
        ok, x = _file_check(f, win, link)
        if ok:
            backing.append(x)
        else:
            rej.append(x)
    for s in shas:
        r = _sha_check(s, win, link)
        if r is None:
            continue
        cited += 1
        if r[0]:
            backing.append(r[1])
        else:
            rej.append(r[1])
    if not backing:
        for p in prs:
            cited += 1
            ok, x = _pr_check(p, win, link)
            if ok:
                backing.append(x)
                break
            rej.extend(x)
    if (link is not None and not link and not backing
            and any(k.endswith("-unlinked") for k, _w in rej)):
        rej.insert(0, ("unlinkable", "the escalation this close names has no id and no reason of "
                                     f">= {MIN_LINK_REASON_CHARS} characters, so no artifact can "
                                     "name it: give the escalation an id and re-close it"))
    return {"backed": bool(backing), "backing": backing, "rejections": rej, "cited": cited}


def close_backed(close_row, filed_at, close_at=None, esc_row=None, esc_rows=None) -> tuple:
    """Library entry point (escalation-aging, C5c / C0): is this close backed by an artifact made
    inside the window of the escalation filed at `filed_at` AND, for a close at/after
    LINK_REQUIRED_SINCE, linked to that escalation (C1)? The escalation is `esc_rows` / `esc_row`;
    with neither, the name the close gives it (`closes` / `resolved:<x>` / `ref`) stands in.
    -> (bool, assess() result)."""
    close_at = close_at or _parse_close_ts(close_row)
    rows = list(esc_rows or ([esc_row] if isinstance(esc_row, dict) else []))
    if not rows:
        t = _target_of(close_row)
        if t:
            rows = [{"id": t} if len(t) <= 60 and " " not in t else {"reason": t}]
    a = assess(_justification(close_row), evidence_window(filed_at, close_at),
               link_for(close_at, rows, filed_at))
    return a["backed"], a


# First failed rule wins when a close cites several artifacts that each fail differently. The
# attribution failures come first: they say the artifact is not THIS plan's fix at all.
# The C1 link failures come after the window failures: an artifact outside the window is not this
# fix whatever it names; one inside it that does not name the escalation is the C1 case.
KIND_ORDER = (
    "unwindowable", "pr-peer-programme", "pr-out-of-window", "pr-unverifiable", "pr-lookup-failed",
    "pr-edit-history-unreadable", "names-runtime-file", "file-out-of-window", "sha-out-of-window",
    "unlinkable", "pr-linked-after-merge", "pr-unlinked",
    "file-unlinked", "sha-unlinked", "name-not-git-backed", "names-absent-file",
    "names-only-ledger-file",
)


def analyze(path: pathlib.Path):
    rows, dropped = lib.read_jsonl_counted(path, objects_only=True)
    if rows is None:
        return {"vacuous": f"{path} is missing or unreadable"}
    if dropped:
        # An unparseable line may be a close row this gate cannot scrutinise (panel
        # wf_c9afd330-240 C4): CANNOT-SEE, never a pass over what happened to parse.
        return {"vacuous": lib.dropped_lines_reason(path, dropped)}

    total = len(rows)
    if total == 0:
        return {"vacuous": f"{path} is readable but holds 0 rows"}

    window_d = lib.env_int("NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D", 7)
    window_min = window_d * 24 * 60.0

    # BLOCKING CUTOFF (operator directive 2026-09-18, /blockers — I8 promoted advisory->blocking).
    # I8 became part of CLOSE-OR-BLOCK at the #681 merge (2026-09-18T00:03:32Z). A blocking rule
    # must enforce FORWARD, not retroactively wall on closes written under the prior advisory
    # regime. So a fix-claiming close with NO checkable artifact whose ts is BEFORE the cutoff is
    # still surfaced (advisory, counted separately) but does NOT drive the blocking (non-zero) exit;
    # only closes at/after the cutoff block. Override with NOSTROMO_CLOSE_WITHOUT_FIX_BLOCK_SINCE
    # (an ISO instant); set it empty to make ALL findings blocking (retroactive).
    block_since_raw = os.environ.get("NOSTROMO_CLOSE_WITHOUT_FIX_BLOCK_SINCE", "2026-09-18T00:03:32+00:00")
    block_since = None
    if block_since_raw.strip():
        try:
            block_since = datetime.datetime.fromisoformat(block_since_raw.replace("Z", "+00:00"))
            if block_since.tzinfo is None:
                block_since = block_since.replace(tzinfo=datetime.timezone.utc)
        except Exception:
            block_since = None  # unparseable cutoff -> treat as no cutoff (all findings block)

    def _is_pre_cutoff(close_ts: str) -> bool:
        if block_since is None or not close_ts:
            return False
        try:
            t = datetime.datetime.fromisoformat(close_ts.replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=datetime.timezone.utc)
            return t < block_since
        except Exception:
            return False  # unparseable close ts -> not provably pre-cutoff -> block (surface it)

    closes = [(i, r) for i, r in enumerate(rows) if _is_close_row(r)]
    n_close_total = len(closes)

    # Recent window: a close with a parseable ts newer than the window is examined; an out-of-window
    # close is skipped; a close with NO parseable ts is examined (cannot prove it is old, so err
    # toward examining it — a fix-claim with no ts is exactly the shape worth surfacing).
    examined, n_out_of_window = [], 0
    for i, r in closes:
        age = lib.age_minutes(_close_ts(r))
        if age is not None and age > window_min:
            n_out_of_window += 1
            continue
        examined.append((i, r))

    # One assessment per examined close, against ITS escalation's window (C4) and, from
    # LINK_REQUIRED_SINCE, the escalation's own names (C1). Shared by the supersession index and
    # the verdict so both apply the same bar.
    _assessed: dict = {}

    def assessed(i, r):
        if i not in _assessed:
            esc_rows = [er for er, _ts in _named_rows(rows, i)]
            # A close that names an escalation by its id links to THAT escalation only, never to
            # every other row that shares its reason enum ("outage").
            by_id = [er for er in esc_rows if _s_get(er, "id").strip().lower()
                     in set(_target_candidates(r))]
            esc_rows = by_id or esc_rows
            if _is_born(r):
                esc_rows.append(r)   # a born-resolved row IS its escalation
            if not esc_rows:
                t = _target_of(r)
                esc_rows = [{"id": t} if len(t) <= 60 and " " not in t else {"reason": t}] if t else []
            close_at = _parse_close_ts(r)
            _assessed[i] = assess(_justification(r), evidence_window(_filed_at(rows, i), close_at),
                                  link_for(close_at, esc_rows, _filed_at(rows, i)))
        return _assessed[i]

    checked = len(examined)  # real close rows examined — never padded
    if checked == 0:
        if n_close_total == 0:
            reason = (f"{total} rows read from {path.name}, but 0 are close/resolution rows — "
                      "no close to scrutinise")
        else:
            reason = (f"{total} rows read from {path.name}; {n_close_total} close rows, but all are "
                      f"older than the {window_d}d window — none recent to scrutinise")
        return {"vacuous": reason}

    # --- supersession index -------------------------------------------------------------------
    # The ledger is APPEND-ONLY, so a citation corrected after the fact can only ever arrive as a
    # LATER row. Without a discharge path, a first-draft close whose citation was inadequate blocks
    # the operator surface for the whole window even after it has been re-closed properly — an
    # always-red gate, which costs exactly what an always-green one does. So: a fix-claiming close
    # is DISCHARGED when a LATER close row for the SAME finding is itself BACKED by a checkable
    # artifact. This does NOT lower the bar — the superseding row must clear this gate's own
    # artifact check — it just judges the CURRENT state of the record instead of a stale draft.
    # (Mirrors the supersede rule the sibling escalation-aging gate already applies.)
    # "The SAME finding" = a shared _index_keys() key: the same raw name, or the same escalation
    # once each close's name is resolved to the escalation row it names (a prose-keyed close and
    # an id-keyed close on one escalation are the same finding).
    backed_by_key: dict = {}   # key -> latest backed close ts
    for i, r in examined:
        if not assessed(i, r)["backed"]:
            continue
        t = _parse_close_ts(r)
        if t is None:
            continue
        for k in _index_keys(rows, i):
            if k not in backed_by_key or t > backed_by_key[k]:
                backed_by_key[k] = t

    # --- retraction index ------------------------------------------------------------------------
    # The other honest discharge: a LATER close on the same finding that WITHDRAWS the fix claim —
    # an honoured decision close with no fix marker (retraction_problem). Kept apart from the
    # backed supersession above and reported apart, so a reader sees how many fix claims were
    # withdrawn rather than proven.
    retracted_by_key: dict = {}   # key -> (ts, state, close ts as written, what it closes)
    i10 = _i10()
    if i10 is not None:
        esc_names = i10.escalation_names(rows)
        for i, r in examined:
            if retraction_problem(rows, i, esc_names) is not None:
                continue
            t = _parse_close_ts(r)
            if t is None:
                continue
            v = (t, i10._close_state(r).replace(" ", "_"), _close_ts(r), _ident(r))
            for k in _index_keys(rows, i):
                if k not in retracted_by_key or t > retracted_by_key[k][0]:
                    retracted_by_key[k] = v

    findings = []            # BLOCKING: fix-claiming, no artifact, at/after the cutoff
    pre_cutoff_advisory = []  # same shape but BEFORE the cutoff — surfaced, non-blocking
    retracted = []            # fix claims WITHDRAWN by a later honoured decision close
    superseded = []           # fix claims discharged by a later BACKED close
    n_exempt = n_fixclaim = n_backed = n_weak_laundered = 0
    n_superseded = n_operator_unverified = 0
    for i, r in examined:
        just = _justification(r)
        strong = _has_marker(just, STRONG_EXEMPT)
        weak = _has_marker(just, WEAK_EXEMPT)
        fix = _claims_fix(r, just)
        operator = _has_marker(just, OPERATOR_MARKERS)
        od_ok, od_why = _od_verified(just, _target_of(r)) if operator and not strong else (False, "")

        # A STRONG decision/supersession/duplicate close ALWAYS wins — legitimately closed without
        # a code delta (a supersession, a by-decision). An OPERATOR ruling wins only when its
        # OD-<n> is on record in MASTER_PLAN.md (C5b); otherwise it is judged like any other close.
        if strong or od_ok:
            n_exempt += 1
            continue
        if operator:
            n_operator_unverified += 1

        # Backing evidence, computed up front: a WEAK-marker close needs it to stay exempt (#1),
        # and a non-exempt fix-claim needs it to be backed — by an artifact made inside this
        # escalation's window (C4; see step 4 of the docstring).
        a = assessed(i, r)
        has_artifact = a["backed"]

        # A WEAK stand-down-family close (advisory/stand-down/known-gap/transient) is a legitimate
        # close UNLESS it ALSO claims a fix AND references no checkable artifact — that combination is
        # the laundering vector this hardening closes (#1): a self-fixable defect stood down on prose.
        if weak:
            if not (fix and not has_artifact):
                n_exempt += 1
                continue
            n_weak_laundered += 1  # falls through to be flagged (kind: laundered-standdown)

        if not fix:
            continue  # a close that does not CLAIM a fix is not this gate's concern
        n_fixclaim += 1

        if has_artifact:
            n_backed += 1
            continue

        # Discharged by a LATER backed close on the same finding (supersession index), or WITHDRAWN
        # by a LATER honoured decision close on it (retraction index). When both exist, the LATEST
        # one is the current state of the record and names the discharge; on a tie (typically ONE
        # stand-down that withdraws the claim and happens to cite a tracked file) it is reported as
        # the retraction it says it is, never as a proven fix.
        _t = _parse_close_ts(r)
        _keys = _index_keys(rows, i)
        _esc = resolve_escalation(rows, i)
        _later = max((backed_by_key[k] for k in _keys if k in backed_by_key), default=None)
        _ret = max((retracted_by_key[k] for k in _keys if k in retracted_by_key),
                   key=lambda v: v[0], default=None)
        _sup_ok = _t is not None and _later is not None and _later > _t
        _ret_ok = _t is not None and _ret is not None and _ret[0] > _t
        # OD-39 (operator ruling 2026-09-28): a claim keyed on a reason SHARED by several
        # escalations resolves to none of them, so no later close could ever withdraw it. It is
        # withdrawn when EVERY escalation with that reason filed before the claim has a later
        # honoured decision close BY ITS ID. "Every" keeps a close on one of them from discharging
        # a claim about the others.
        if not _ret_ok and _esc is None and _t is not None:
            _by_id, _by_reason = _esc_table(rows)
            for _name in _target_candidates(r):
                _ks = {k for k, ts in _by_reason.get(_name, ()) if ts is None or ts <= _t}
                if len(_ks) > 1:
                    _rets = [retracted_by_key.get(("esc", k)) for k in _ks]
                    if all(v is not None and v[0] > _t for v in _rets):
                        _ret = max(_rets, key=lambda v: v[0])
                        _ret_ok = True
                    break
        if _ret_ok and (not _sup_ok or _ret[0] >= _later):
            retracted.append({"closes": _ident(r)[:120], "claim_ts": _close_ts(r) or "(no ts)",
                              "retracted_by": _ret[2], "state": _ret[1],
                              "retracted_by_closes": _ret[3][:120], "escalation": _esc})
            continue
        if _sup_ok:
            n_superseded += 1
            superseded.append({"closes": _ident(r)[:120], "claim_ts": _close_ts(r) or "(no ts)",
                               "superseded_at": _iso(_later), "escalation": _esc})
            continue

        rej = a["rejections"]
        detail = "; ".join(w for _k, w in rej[:4])
        kinds = [k for k, _w in rej]
        if weak:
            kind = "laundered-standdown"
            why = ("claims a fix but is exempted ONLY by a weak stand-down marker "
                   "(advisory / stand-down / known-gap / transient) with NO checkable artifact "
                   "— a self-fixable defect stood down on prose")
        elif operator:
            kind = "unverified-operator-ruling"
            why = (f"claims a fix and operator authority, but {od_why} (an operator ruling "
                   f"exempts only with an OD id on record), and no artifact backs it")
        elif kinds and all(k == "names-only-ledger-file" for k in kinds):
            kind = "names-only-ledger-file"
            why = ("claims a fix but its only citation is MASTER_PLAN.md / ORCHESTRATOR_STATUS.md, "
                   "which always exist and are edited by the loop itself, so they prove nothing landed")
        else:
            kind = next((k for k in KIND_ORDER if k in kinds), "no-artifact")
            why = ("claims a fix but references NO verifiable artifact (no tracked file, merged PR "
                   "or commit SHA)" if kind == "no-artifact" else
                   "CANNOT-SEE: a PR it cites could not be looked up (GitHub unreachable or "
                   "rate-limited), so this gate cannot tell whether it backs the close; re-run "
                   "when GitHub answers" if kind in ("pr-lookup-failed", "pr-unverifiable",
                                                     "pr-edit-history-unreadable") else
                   "claims a fix but nothing it cites is evidence of THIS fix, made inside this "
                   "escalation's window")
        if detail:
            why += " :: " + detail
        cts = _close_ts(r) or ""
        entry = {
            "closes": _ident(r)[:120],
            "escalation": _esc,
            "ts": cts or "(no ts)",
            "state": _s_get(r, "state") or _s_get(r, "disposition") or "(none)",
            "kind": kind,
            "why": why[:600],
            "justification": just[:200],
        }
        (pre_cutoff_advisory if _is_pre_cutoff(cts) else findings).append(entry)

    findings.sort(key=lambda d: (d["kind"] != "no-artifact", d["closes"]))
    return {
        "checked": checked,
        "findings": findings,
        "pre_cutoff_advisory": pre_cutoff_advisory,
        "block_since": block_since_raw if block_since is not None else "(none)",
        "window_d": window_d,
        "total_rows": total,
        "n_close_total": n_close_total,
        "n_out_of_window": n_out_of_window,
        "n_exempt": n_exempt,
        "n_fixclaim": n_fixclaim,
        "n_backed": n_backed,
        "n_weak_laundered": n_weak_laundered,
        "n_superseded": n_superseded,
        "superseded": superseded,
        "n_operator_unverified": n_operator_unverified,
        "n_retracted": len(retracted),
        "retracted": retracted,
    }


def main() -> None:
    try:
        path = lib.reports_dir() / "escalations.jsonl"
    except Exception as exc:
        path = pathlib.Path("escalations.jsonl")
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[path],
                    reason=f"cannot resolve reports dir: {type(exc).__name__}: {exc}"[:200])
        return

    try:
        result = analyze(path)
    except Exception as exc:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[path],
                    reason=f"instrument raised {type(exc).__name__}: {exc}"[:200])
        return

    if result.get("vacuous"):
        lib.vacuous(ident=IDENT, slug=SLUG, reason=str(result["vacuous"])[:200], inputs=[path])
        return

    checked = result["checked"]
    findings = result["findings"]  # BLOCKING set (at/after the cutoff)
    window_d = result["window_d"]
    n_pre = len(result.get("pre_cutoff_advisory", []))
    pre_note = f" · {n_pre} pre-cutoff advisory (pre-{result['block_since']}, non-blocking)" if n_pre else ""
    # RETRACTED fix claims are counted and named on the verdict line, apart from the ones a later
    # backed close superseded, and placed before any clipped list so the cap cannot drop them.
    for x in result.get("superseded") or []:
        print(f"    SUPERSEDED {x['closes'][:70]!r}: fix claim of {x['claim_ts']} discharged by a "
              f"later backed close of {x['superseded_at']}")
    ret = result.get("retracted") or []
    for x in ret:
        via = x.get("retracted_by_closes") or ""
        named = f" naming {via[:50]!r}" if via and via != x["closes"] else ""
        print(f"    RETRACTED {x['closes'][:70]!r}: fix claim of {x['claim_ts']} withdrawn by a "
              f"{x['state']} close of {x['retracted_by']}{named}")
    ret_ids = ", ".join(x["closes"][:40] for x in ret[:3]) + (f" +{len(ret) - 3} more" if len(ret) > 3 else "")
    ret_note = f"; {len(ret)} retracted by a later honoured decision close: {ret_ids}" if ret else ""
    if findings:
        names = ", ".join(f"{f['closes'][:40]} [{f['kind']}]" for f in findings[:3])
        if len(findings) > 3:
            names += f" +{len(findings) - 3} more"
        detail = (f"{len(findings)} of {result['n_fixclaim']} fix-claiming closes (of {checked} "
                  f"close rows, last {window_d}d{ret_note}) cite nothing that backs THIS fix "
                  f"[BLOCKING]: {names}{pre_note}")
    else:
        n_sup = result.get("n_superseded", 0)
        sup_note = f", {n_sup} superseded by a later backed close" if n_sup else ""
        # Counts first, then the retracted names: the detail is clipped at 260 chars and a long
        # list of names must not push the counts off the line.
        detail = (f"0 BLOCKING fix-claim-no-artifact closes of {checked} close rows (last {window_d}d) "
                  f"({result['n_exempt']} exempt, {result['n_backed']} backed{sup_note}"
                  f"{pre_note}{ret_note})")

    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:260], inputs=[path])


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous own the exit code
    except Exception as exc:  # last resort: never raise out of this script
        print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: "
              f"instrument failed to report: {type(exc).__name__}: {exc}")
        sys.exit(2)
