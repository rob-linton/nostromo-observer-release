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
      marker (operator-accepted/-ruled/-gated, advisory, superseded, shadowed, non-load-bearing,
      known-accepted-limitation, stand-down/stood-down, retired, archived, transient, expired).
      An operator-gated or superseded close is legitimately closed by DECISION, not by a code
      delta — flagging it would be the false-positive that gets the whole gate ignored.
   3. FIX-CLAIMING if (and only if, once not exempt) the text carries a fix-claim marker
      (real fix/edit, fix/edit landed, "landed", real surface/state change, implemented, wrote,
      fixed, root-cause-fixed, corrected, commit, merged, added). Word-boundary matched on a
      normalised string so `stand_down`/`Stand-Down` etc. all reduce alike and a marker can't
      match a substring of a longer word (`unresolved` != `resolved`).
   4. A fix-claiming row is BACKED iff at least ONE candidate artifact is verifiable:
        * a named file path whose basename EXISTS on disk anywhere under the repo/reports tree, OR
          (never MASTER_PLAN.md / ORCHESTRATOR_STATUS.md: they always exist and the loop edits them
          itself, so naming one proves nothing landed — panel wf_c9afd330-240 C0), OR
        * a referenced PR number `#<2-5 digits>` that gh RESOLVES to a real PR in a FLEET repo
          (this repo's origin + floor-config `also_audit_repos` + `ExampleOrg/{ExampleOrg-deployment,sampleproject}`).
          A fabricated / non-existent number does NOT back (F1 fix, panel whrm62j6s: the old code
          counted ANY `#n` unverified — the laundering hole in the anti-laundering gate). gh-verified
          + cached; a test hook `NOSTROMO_I8_PR_ALLOW` (comma-sep) injects resolvable numbers so the
          selftest stays hermetic; if gh is UNAVAILABLE the arm DEGRADES VISIBLY (counts `#n`,
          stderr WARN) — never a silent fail-open, and strictly no worse than the pre-fix behaviour, OR
        * a commit SHA that `git cat-file -e <sha>^{commit}` resolves in THIS repo.
   5. FINDING (FAIL) — a fix-claiming close that is NOT backed:
        * "no-artifact"      — references nothing checkable at all (or only an unresolvable `#n`), OR
        * "names-absent-file"— names a file path whose basename does not exist on disk, OR
        * "names-only-ledger-file" — cites only MASTER_PLAN.md / ORCHESTRATOR_STATUS.md.

  SCOPE. SHAs resolve offline in THIS repo only (a worker-clone SHA won't resolve — cite the PR#).
  PR numbers now resolve over gh across the FLEET repos, so a legit close citing a worker-repo PR
  (e.g. a ExampleOrg-deployment #NN) is correctly BACKED while a fabricated number is correctly unbacked.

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
  NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D  recent-window size in DAYS (default 7)
  NOSTROMO_REPORTS_DIR                  runtime dir holding escalations.jsonl (via lib)
  NOSTROMO_REPO_ROOT / NOSTROMO_INSTRUMENTS_DIR  (via lib)

EXIT  0 = pass, 1 = unbacked fix-claiming closes, 2 = VACUOUS (a FAILURE).
Read-only: opens one file + walks the tree for basenames + `git cat-file -e`; mutates nothing.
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
    "operator accepted", "operator constrained", "operator ruled", "operator directive",
    "operator gated", "operator gate", "superseded", "supersedes", "shadowed",
    "non load bearing", "known accepted limitation", "retired", "archived", "duplicate",
    "wont fix", "will not act", "by decision",
)
WEAK_EXEMPT = (
    "advisory", "stand down", "stood down", "known gap", "transient", "expired",
)
# Union kept for any external reference / back-compat (e.g. a caller importing EXEMPT_MARKERS).
EXEMPT_MARKERS = STRONG_EXEMPT + WEAK_EXEMPT
# Fix-claim markers: the text asserts a change was actually made.
FIX_MARKERS = (
    "real fix", "real edit", "fix landed", "edit landed", "landed", "real surface change",
    "real state change", "root cause fixed", "implemented", "wrote", "fixed", "corrected",
    "commit", "committed", "merged", "ff merged", "added", "patched", "registered fix",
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
    that is not git-backed'). Backing a fix-claim uses _file_backs, which is stricter (#3)."""
    token = _strip_path_prefix(token)
    if not token:
        return False
    exact, base, _paths = _build_index()
    if token in exact:
        return True
    return os.path.basename(token) in base


_TOUCH_CACHE: dict = {}


def _path_touched_recently(abspath: str) -> bool:
    """Was this file MODIFIED by a commit within the close window? A file merely EXISTING with the
    right basename is not evidence a fix landed there (the coincidental-name match #3 closes); a
    commit touching it within the window is. Only files under the repo tree can be git-checked;
    a file outside it (a runtime artifact) is not git-corroboratable, so it does not back by
    basename (name its exact path to back it)."""
    if abspath in _TOUCH_CACHE:
        return _TOUCH_CACHE[abspath]
    try:
        repo = lib.repo_root()
    except Exception:
        repo = pathlib.Path(".")
    ok = False
    try:
        rel = os.path.relpath(abspath, str(repo))
        if not rel.startswith(".."):  # inside the repo tree
            window_d = lib.env_int("NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D", 7)
            rc, out, _err = lib.run(
                ["git", "-C", str(repo), "log", f"--since={window_d} days ago",
                 "--oneline", "-1", "--", rel], timeout=10)
            ok = (rc == 0 and out.strip() != "")
    except Exception:
        ok = False
    _TOUCH_CACHE[abspath] = ok
    return ok


def _evidence_recent(abspath: str) -> bool:
    """Was this evidence file produced within the close window? (adversary panel wf_38331e09-051 C6)

    Naming a file by its exact path used to back a fix-claim however old the file was, so any
    long-standing file in the tree could "back" a close. A TRACKED file backs only if a commit
    touched it within the window. An UNTRACKED file (gitignored runtime evidence such as
    reports/orchestrator/instruments/reruns.jsonl, which has no git history) backs only if it
    was modified within the window."""
    if _path_touched_recently(abspath):
        return True
    try:
        repo = lib.repo_root()
        rel = os.path.relpath(abspath, str(repo))
        if not rel.startswith(".."):
            rc, _o, _e = lib.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", "--", rel],
                                 timeout=6)
            if rc == 0:
                return False  # tracked, but no commit touched it within the window: stale
    except Exception:
        pass
    window_d = lib.env_int("NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D", 7)
    try:
        return (time.time() - os.path.getmtime(abspath)) <= window_d * 86400
    except Exception:
        return False


# Files that ALWAYS exist and that the loop rewrites itself every tick, so naming one proves
# nothing landed: "Fixed: … corrected, see MASTER_PLAN.md" turned a live critical green through
# the exact-path arm (adversary panel wf_c9afd330-240 C0, reproduced). Both are untracked and
# edited every tick, so the recency rule (#755) cannot tell them from evidence. Matched on the
# basename, so any path ending in one of them is covered.
ALWAYS_PRESENT_BASENAMES = frozenset(("MASTER_PLAN.md", "ORCHESTRATOR_STATUS.md"))


def _is_ledger_file(token: str) -> bool:
    return os.path.basename(_strip_path_prefix(token)) in ALWAYS_PRESENT_BASENAMES


def _file_backs(token: str) -> bool:
    """Does this file token BACK a fix-claim — i.e. is it real evidence a fix landed there?
    (harness hardening #3, operator GO 2026-09-18): a file existing SOMEWHERE with the right
    basename is NOT proof (the old basename-anywhere test let a coincidental same-name file count).
    Backing requires EITHER an exact relative-path match (the close named the actual path), OR a
    basename match whose resolved file was actually MODIFIED in git within the window.
    An always-present ledger file (ALWAYS_PRESENT_BASENAMES) never backs."""
    token = _strip_path_prefix(token)
    if not token or _is_ledger_file(token):
        return False
    exact, base, base_to_paths = _build_index()
    if token in exact:
        # The exact path must also be RECENT evidence, not merely an existing file (C6).
        for root in _search_roots():
            ap = os.path.join(str(root), token)
            if os.path.isfile(ap) and _evidence_recent(ap):
                return True
        return False
    bn = os.path.basename(token)
    if bn not in base:
        return False
    return any(_path_touched_recently(p) for p in base_to_paths.get(bn, ()))


_SHA_CACHE: dict = {}


def _sha_resolves(sha: str) -> bool:
    if sha in _SHA_CACHE:
        return _SHA_CACHE[sha]
    try:
        repo = lib.repo_root()
    except Exception:
        repo = pathlib.Path(".")
    rc, _out, _err = lib.run(["git", "-C", str(repo), "cat-file", "-e", sha + "^{commit}"], timeout=10)
    ok = rc == 0
    _SHA_CACHE[sha] = ok
    return ok


# --- PR-number resolution (F1 fix, panel whrm62j6s) -------------------------------------------
# The old PR-arm counted ANY `#<2-5 digits>` as a backing artifact with NO verification — a live
# laundering path in this anti-laundering gate (a fix-claiming close citing a fabricated #99999
# passed). We now RESOLVE the number over gh across the FLEET repos, mirroring the SHA arm's
# "must actually resolve" philosophy. Cross-repo is the norm here (this plan's closes cite
# ExampleOrg-deployment PRs), so the resolution set is the fleet, not just this repo.
_PR_BACK_CACHE: dict = {}
_FLEET_REPOS = None
_GH_OK = None


def _fleet_repos():
    global _FLEET_REPOS
    if _FLEET_REPOS is not None:
        return _FLEET_REPOS
    paths = []
    try:
        paths.append(str(lib.repo_root()))
    except Exception:
        pass
    try:
        cfg = json.loads((lib.reports_dir() / "floor-config.json").read_text())
        # also_audit_repos entries may be a bare path STRING or a dict
        # {"dir": <path>, "branch_include": <regex>} (unmerged-work scopes a shared
        # upstream that way). Resolve the path from either shape — a bare str(dict)
        # would feed a Python dict-repr to `git -C`, silently dropping the sampleproject
        # path from the fleet-repo set so legit cross-repo PR-citing closes read as
        # unbacked (panel wf_ff477fc7 F5).
        for _p in cfg.get("also_audit_repos", []):
            _pp = _p.get("dir") if isinstance(_p, dict) else _p
            if _pp:
                paths.append(str(_pp))
    except Exception:
        pass
    # Sibling clones of THIS repo, resolved per ship (panel wf_38331e09-051 C6: the old hardcoded
    # /home/reviewer paths do not exist on other ships, so this plan's own repo dropped out of
    # the PR-resolution set and cross-repo "#NNN" backs were checked against the wrong repo).
    _sib = pathlib.Path(__file__).resolve().parents[1].parent
    paths += [str(_sib / "ExampleOrg-deployment"), str(_sib / "sampleproject")]
    repos, seen = [], set()
    for p in paths:
        rc, out, _err = lib.run(["git", "-C", p, "remote", "get-url", "origin"], timeout=6)
        if rc == 0 and out.strip():
            slug = re.sub(r"\.git$", "", re.sub(r".*github\.com[:/]", "", out.strip()))
            if "/" in slug and slug not in seen:
                seen.add(slug)
                repos.append(slug)
    _FLEET_REPOS = repos
    return repos


def _gh_available():
    global _GH_OK
    if _GH_OK is None:
        rc, _o, _e = lib.run(["gh", "auth", "status"], timeout=8)
        _GH_OK = rc == 0
    return _GH_OK


def _pr_merged_recently(view: dict) -> bool:
    """A PR backs a fix only if it MERGED within the close window (adversary panel
    wf_38331e09-051 C6): an open, closed-unmerged or long-ago PR is not evidence that THIS
    fix landed, so an unrelated old PR in a fleet repo no longer launders a close."""
    if not isinstance(view, dict) or str(view.get("state", "")).upper() != "MERGED":
        return False
    try:
        m = datetime.datetime.fromisoformat(str(view.get("mergedAt", "")).replace("Z", "+00:00"))
    except Exception:
        return False
    if m.tzinfo is None:
        m = m.replace(tzinfo=datetime.timezone.utc)
    window_d = lib.env_int("NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D", 7)
    age = datetime.datetime.now(datetime.timezone.utc) - m
    return datetime.timedelta(0) <= age <= datetime.timedelta(days=window_d)


def _pr_backs(n: str) -> bool:
    """A PR number backs a fix-claim ONLY if it resolves to a PR in a FLEET repo that MERGED
    within the close window (C6). Test hook: NOSTROMO_I8_PR_JSON = a JSON file mapping
    "<number>" -> {"state":..., "mergedAt":...}, checked before NOSTROMO_I8_PR_ALLOW.

    Test hook: NOSTROMO_I8_PR_ALLOW (comma-sep numbers) is the offline resolvable set — keeps the
    selftest hermetic. gh UNAVAILABLE → DEGRADE VISIBLY (count it + stderr WARN); never silent."""
    if n in _PR_BACK_CACHE:
        return _PR_BACK_CACHE[n]
    fx = os.environ.get("NOSTROMO_I8_PR_JSON")
    if fx:
        try:
            ok = _pr_merged_recently(json.loads(pathlib.Path(fx).read_text()).get(n))
        except Exception:
            ok = False
        _PR_BACK_CACHE[n] = ok
        return ok
    allow = os.environ.get("NOSTROMO_I8_PR_ALLOW")
    if allow is not None:
        ok = n in {x.strip() for x in allow.split(",") if x.strip()}
        _PR_BACK_CACHE[n] = ok
        return ok
    if not _gh_available():
        sys.stderr.write(f"    WARN: I8 PR-arm degraded (gh unavailable) — #{n} counted UNVERIFIED\n")
        _PR_BACK_CACHE[n] = True
        return True
    ok = False
    for repo in _fleet_repos():
        rc, out, _e = lib.run(["gh", "pr", "view", n, "-R", repo, "--json", "state,mergedAt"],
                              timeout=15)
        if rc != 0:
            continue
        try:
            view = json.loads(out)
        except Exception:
            continue
        if _pr_merged_recently(view):
            ok = True
            break
    _PR_BACK_CACHE[n] = ok
    return ok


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
    return _s_get(row, "close_reason") or _s_get(row, "resolution") or _s_get(row, "reason")


def _ident(row) -> str:
    """Which escalation this close names — for a human and for the finding."""
    return (_s_get(row, "closes") or _s_get(row, "reason") or _s_get(row, "id") or "(unnamed)").strip()


def _close_ts(row) -> str:
    return _s_get(row, "closed_at") or _s_get(row, "ts")


def _parse_close_ts(row):
    """The close row's instant, or None when it has no parseable timestamp."""
    raw = _close_ts(row)
    if not raw:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception:
        return None
    return t.replace(tzinfo=datetime.timezone.utc) if t.tzinfo is None else t


def _artifacts(just: str):
    """The checkable artifacts a close's justification points at.

    Factored out so the supersession index (below) and the per-row verdict apply the SAME bar —
    a second copy of this arithmetic is exactly how a gate starts measuring two different things.
    """
    files = FILE_RE.findall(just)
    prs = list(dict.fromkeys(PR_RE.findall(just)))
    shas = list(dict.fromkeys(SHA_RE.findall(just)))
    backing_files = [f for f in files if _file_backs(f)]
    absent_files = [f for f in files if not _file_present(f)]
    name_only_files = [f for f in files if _file_present(f) and not _file_backs(f)]
    good_sha = next((s for s in shas if _sha_resolves(s)), None)
    good_prs = [p for p in prs if _pr_backs(p)]  # F1 fix: gh-resolve, not a bare match
    has_artifact = bool(backing_files or good_prs or good_sha)
    return backing_files, absent_files, name_only_files, good_sha, good_prs, has_artifact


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

    closes = [r for r in rows if _is_close_row(r)]
    n_close_total = len(closes)

    # Recent window: a close with a parseable ts newer than the window is examined; an out-of-window
    # close is skipped; a close with NO parseable ts is examined (cannot prove it is old, so err
    # toward examining it — a fix-claim with no ts is exactly the shape worth surfacing).
    examined, n_out_of_window = [], 0
    for r in closes:
        age = lib.age_minutes(_close_ts(r))
        if age is not None and age > window_min:
            n_out_of_window += 1
            continue
        examined.append(r)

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
    backed_by_ident: dict = {}
    for r in examined:
        if not _artifacts(_justification(r))[5]:
            continue
        t = _parse_close_ts(r)
        if t is None:
            continue
        k = _ident(r)
        if k not in backed_by_ident or t > backed_by_ident[k]:
            backed_by_ident[k] = t

    findings = []            # BLOCKING: fix-claiming, no artifact, at/after the cutoff
    pre_cutoff_advisory = []  # same shape but BEFORE the cutoff — surfaced, non-blocking
    n_exempt = n_fixclaim = n_backed = n_weak_laundered = 0
    n_superseded = 0
    for r in examined:
        just = _justification(r)
        strong = _has_marker(just, STRONG_EXEMPT)
        weak = _has_marker(just, WEAK_EXEMPT)
        fix = _has_marker(just, FIX_MARKERS)

        # A STRONG decision/supersession/duplicate close ALWAYS wins — legitimately closed without
        # a code delta (an operator ruling, a supersession, a by-decision). Unchanged from before.
        if strong:
            n_exempt += 1
            continue

        # Backing evidence, computed up front: a WEAK-marker close needs it to stay exempt (#1),
        # and a non-exempt fix-claim needs it to be backed. Backing is _file_backs (exact path OR a
        # git-corroborated basename), NOT mere basename-anywhere existence (#3). _file_present is
        # kept only to distinguish 'names an absent file' from 'names a present-but-not-git-backed one'.
        (backing_files, absent_files, name_only_files,
         good_sha, good_prs, has_artifact) = _artifacts(just)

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

        # Discharged by a LATER backed close on the same finding (see the supersession index).
        _t = _parse_close_ts(r)
        _later = backed_by_ident.get(_ident(r))
        if _t is not None and _later is not None and _later > _t:
            n_superseded += 1
            continue

        if weak:
            kind = "laundered-standdown"
            why = ("claims a fix but is exempted ONLY by a weak stand-down marker "
                   "(advisory / stand-down / known-gap / transient) with NO checkable artifact "
                   "— a self-fixable defect stood down on prose")
        elif absent_files:
            kind = "names-absent-file"
            why = (f"claims a fix but the file(s) it names are ABSENT on disk: "
                   f"{', '.join(absent_files[:4])}; no PR# and no resolvable commit SHA")
        elif name_only_files and all(_is_ledger_file(f) for f in name_only_files):
            kind = "names-only-ledger-file"
            why = (f"claims a fix but its only file citation is {', '.join(name_only_files[:4])}, "
                   f"which always exists and is edited by the loop itself, so it proves nothing "
                   f"landed; no merged PR# and no resolvable commit SHA")
        elif name_only_files:
            kind = "name-not-git-backed"
            why = (f"claims a fix and names present file(s) {', '.join(name_only_files[:4])}, but NONE "
                   f"was modified in git within the window (a coincidental same-name match, not a landed "
                   f"fix); no PR# and no resolvable commit SHA")
        else:
            kind = "no-artifact"
            why = "claims a fix but references NO verifiable artifact (no existing file, PR#, or resolvable SHA)"
        cts = _close_ts(r) or ""
        entry = {
            "closes": _ident(r)[:120],
            "ts": cts or "(no ts)",
            "state": _s_get(r, "state") or _s_get(r, "disposition") or "(none)",
            "kind": kind,
            "why": why,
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
    if findings:
        names = ", ".join(f["closes"] for f in findings[:3])
        if len(findings) > 3:
            names += f" +{len(findings) - 3} more"
        detail = (f"{len(findings)} of {result['n_fixclaim']} fix-claiming closes (of {checked} "
                  f"close rows, last {window_d}d) point at NOTHING checkable [BLOCKING]: {names}{pre_note}")
    else:
        n_sup = result.get("n_superseded", 0)
        sup_note = f", {n_sup} superseded by a later backed close" if n_sup else ""
        detail = (f"0 BLOCKING fix-claim-no-artifact closes of {checked} close rows (last {window_d}d) "
                  f"({result['n_exempt']} exempt, {result['n_backed']} backed{sup_note}{pre_note})")

    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:180], inputs=[path])


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous own the exit code
    except Exception as exc:  # last resort: never raise out of this script
        print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: "
              f"instrument failed to report: {type(exc).__name__}: {exc}")
        sys.exit(2)
