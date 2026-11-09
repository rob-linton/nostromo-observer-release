#!/usr/bin/env python3
"""Shared contract for the NOSTROMO instruments (OP-16, MASTER_PLAN §1b.16).

Operator directive: *"Add a plan to instrument as much as you can, don't rely in
model intention."* Every recurring fleet failure gets a MECHANICAL check that
exits non-zero when the property breaks — AND fails LOUDLY when its own input
dries up. An instrument that goes green because it stopped measuring is worse
than no instrument: it manufactures confidence.

Every instrument:
  * writes ONE verdict JSON to  <reports>/instruments/<slug>.json
  * reports `checked` — the number of things it ACTUALLY examined
  * exits 0 = pass, 1 = fail (violations), 2 = VACUOUS (checked == 0 or its
    input was missing/unreadable). Vacuous is a FAILURE, never a pass.

Import from a sibling instrument (the filenames are hyphenated, so this is
loaded by path rather than by module name):

    import importlib.util, pathlib
    _p = pathlib.Path(__file__).with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s); _s.loader.exec_module(lib)
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timezone

PASS, FAIL, VACUOUS = "pass", "fail", "vacuous"
EXIT = {PASS: 0, FAIL: 1, VACUOUS: 2}

# The two causes of vacuity are DIFFERENT failures and must read differently:
#   INPUT_MISSING — the file/source is not where we looked. A WIRING bug: the
#                   instrument was pointed at the wrong directory. Fix the wiring.
#   INPUT_EMPTY   — the source is present and readable but held nothing. This is
#                   the REAL signal: the subject stopped producing.
# Collapsing them (as the first cut did) makes a mis-pointed instrument look
# identical to one whose subject dried up — the exact ambiguity OP-16 exists to
# eliminate. It cost five of ten instruments on the first live run.
INPUT_MISSING, INPUT_EMPTY = "input_missing", "input_empty"

_MISSING_HINTS = (
    "missing", "not found", "no such", "absent", "unreadable", "unavailable",
    "cannot read", "cannot see", "does not exist", "no orchestrator-", "no super-tick",
    "fetch failed", "not a git repo", "unparseable",
    # The fleet/inbox source contract marks every cannot-see path with the literal
    # word UNKNOWN ("UNKNOWN, not zero" / "UNKNOWN, not empty"). Without this the
    # phrase matched no hint and a LOGIN FAILURE was classified INPUT_EMPTY, i.e.
    # reported as "the subject genuinely produced nothing to measure" — precisely
    # the false reading the two-cause split exists to prevent. Matched as a phrase,
    # not a bare "unknown", so ordinary prose cannot trip it.
    "unknown, not",
    # A gate that CRASHED did not measure anything, so it could not see its input. Without these
    # phrases a crash reason ("instrument raised KeyError: ...") matched no hint and, with its
    # input files present on disk, was stamped VACUOUS(DRIED-UP), which the floor treats as a
    # quiet non-blocking pass: a crashed blocking gate read as an empty ledger (adversary panel
    # wf_da50f2fe-92b C0). These are the exact prefixes every gate's crash handler writes.
    "instrument raised", "instrument error", "instrument crashed", "cannot resolve",
    "unhandled error",
)


STEP5_HEADING = "## Step 5 — Categorize each pane"
_CATEGORY_RE = re.compile(r"^-\s+\*\*`([a-z_]+)`\*\*\s*—", re.M)


def tick_skill_path() -> pathlib.Path:
    """The tick skill, which DEFINES the pane-category vocabulary."""
    env = os.environ.get("NOSTROMO_TICK_SKILL")
    if env:
        return pathlib.Path(env)
    return repo_root() / ".nostromo-review-agent" / "commands" / "tick.md"


def tick_categories() -> tuple:
    """(frozenset of valid pane categories, error or None) — parsed from tick.md.

    The closed vocabulary is DEFINED in exactly one place, the tick skill's Step 5,
    and is read from there rather than retyped into an instrument. A retyped copy
    can only ever grade itself: it agrees with the doc on the day it is written and
    then drifts silently the moment Step 5 gains or renames a category, at which
    point the checks built on it start reporting confidently about the wrong set.

    A vocabulary we cannot read is an ERROR, never an empty set — an empty set
    would make every category "unknown" (or nothing unknown, depending on the
    caller) from a parse failure alone. Callers must go VACUOUS on the error.
    """
    path = tick_skill_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return frozenset(), f"tick skill unreadable at {path}: {exc}"
    if STEP5_HEADING not in text:
        return frozenset(), f"tick skill has no {STEP5_HEADING!r} section ({path})"
    region = text[text.index(STEP5_HEADING):]
    nxt = re.search(r"^## Step 6", region, re.M)
    if nxt:
        region = region[: nxt.start()]
    cats = frozenset(_CATEGORY_RE.findall(region))
    # Teeth: a partial parse is the dangerous outcome. It yields a plausible-looking
    # short vocabulary, which turns real categories into false "unknown" findings.
    # Eight are defined today; anything under six means the bullet format moved.
    if len(cats) < 6:
        return frozenset(), (
            f"only {len(cats)} categories parsed from Step 5 of {path} "
            "(bullet format drift?) — the vocabulary is unmeasurable"
        )
    return cats, None


ROW_CONTRACT_ANCHOR = '{"ts":"<rfc3339-local>"'
_CONTRACT_VOCAB = re.compile(r'"(\w+)"\s*:\s*"<([a-z0-9_\-|]+)>"')
_CONTRACT_FIELD = re.compile(r'"(\w+)"\s*:')


def tick_row_contract() -> tuple:
    """(vocabularies, field_names, error) from tick.md's decision-row schema block.

    The block declares a closed vocabulary inline wherever one exists, as
    pipe-separated alternatives — `"action":"<send_input|send_control|...>"`. This
    reads EVERY such field rather than naming one, so a vocabulary added to the
    schema is validated the day it is written and none can drift from the skill.
    Today it yields two: `action` and `tick_bias_applied`.

    Why generic: on 2026-09-07 a single bad tick wrote three distinct schema
    violations and only `category` had a check. Hardcoding `action` here would
    have fixed exactly that one field and left the next one equally unguarded —
    the same "one field over" gap, re-created deliberately.

    An unreadable contract is an ERROR, never an empty dict: with no vocabulary
    every value is trivially valid, which is a manufactured pass.
    """
    path = tick_skill_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return {}, [], f"tick skill unreadable at {path}: {exc}"
    if ROW_CONTRACT_ANCHOR not in text:
        return {}, [], f"tick skill has no decision-row schema block ({path})"
    blk = text[text.index(ROW_CONTRACT_ANCHOR):]
    end = blk.find("```")
    if end > 0:
        blk = blk[:end]
    vocabs = {
        f: frozenset(v.split("|"))
        for f, v in _CONTRACT_VOCAB.findall(blk)
        if "|" in v
    }
    fields = list(dict.fromkeys(_CONTRACT_FIELD.findall(blk)))
    # Teeth: a partial parse is the dangerous outcome — it yields a plausible but
    # short contract, so real values become false findings and unparsed fields go
    # unguarded while the check reports confidently. Two vocabularies and 17
    # fields exist today.
    if len(vocabs) < 2 or len(fields) < 10:
        return {}, [], (
            f"decision-row schema parsed to {len(vocabs)} vocabular(y/ies) and "
            f"{len(fields)} field(s) in {path} — the block format has moved and "
            "the contract is unmeasurable"
        )
    return vocabs, fields, None


def repo_root() -> pathlib.Path:
    """The repo the instruments live in (override with NOSTROMO_REPO_ROOT)."""
    env = os.environ.get("NOSTROMO_REPO_ROOT")
    if env:
        return pathlib.Path(env)
    return pathlib.Path(__file__).resolve().parent.parent


# The orchestrator runtime files (pane-state.json, orchestrator-*.jsonl,
# super-tick-*.jsonl, escalations.jsonl, …) only ever exist in the CONTROLLER's
# clone — they are gitignored, so a worker clone never has them and never will.
# Resolution is explicit AND printed, so a gate that reads an empty dir is never
# mistaken for one whose subject dried up.
#
# v3 (2026-09-28): the ladder no longer defaults to a hardcoded
# /home/reviewer/... clone. On a box where several logins each run a controller,
# a readable foreign default made one ship's floor read ANOTHER ship's escalations
# and decision log. The default is now this clone's own reports dir; another dir
# is used only when named explicitly.

_REPORTS_CACHE: tuple | None = None


def _resolve_reports() -> tuple:
    """-> (path, origin). Ladder: env NOSTROMO_REPORTS_DIR → env
    NOSTROMO_CONTROLLER_REPORTS (when it is a readable dir) → this clone."""
    global _REPORTS_CACHE
    if _REPORTS_CACHE is not None:
        return _REPORTS_CACHE

    env = os.environ.get("NOSTROMO_REPORTS_DIR")
    ctl_env = os.environ.get("NOSTROMO_CONTROLLER_REPORTS")
    if env:
        resolved = (pathlib.Path(env), "env NOSTROMO_REPORTS_DIR")
    else:
        ctl_ok = False
        if ctl_env:
            # is_dir() RAISES (not returns False) when the path exists but is unreadable
            # (another unix user's clone); that must fall through, never crash every gate.
            try:
                ctl_ok = pathlib.Path(ctl_env).is_dir()
            except OSError:
                ctl_ok = False
        if ctl_ok:
            resolved = (pathlib.Path(ctl_env), "env NOSTROMO_CONTROLLER_REPORTS")
        else:
            resolved = (repo_root() / "reports" / "orchestrator", "this clone (default)")
    _REPORTS_CACHE = resolved
    return resolved


def reports_dir() -> pathlib.Path:
    """Runtime orchestrator dir, resolved by the ladder in [_resolve_reports]."""
    return _resolve_reports()[0]


def reports_dir_origin() -> str:
    """Which rung of the ladder supplied [reports_dir] — printed so the source of
    an instrument's input is never ambiguous."""
    return _resolve_reports()[1]


def instruments_dir() -> pathlib.Path:
    """Where verdicts are written (override with NOSTROMO_INSTRUMENTS_DIR).

    Separate from [reports_dir] so a self-test can read REAL inputs while
    writing its verdicts to a scratch dir instead of a live runtime dir.
    """
    env = os.environ.get("NOSTROMO_INSTRUMENTS_DIR")
    d = pathlib.Path(env) if env else reports_dir() / "instruments"
    d.mkdir(parents=True, exist_ok=True)
    return d


def master_plan_path() -> pathlib.Path:
    """MASTER_PLAN.md (override with NOSTROMO_MASTER_PLAN). Absolute by default —
    a worker's cwd is its own clone, so a bare relative path resolves to nothing.
    """
    env = os.environ.get("NOSTROMO_MASTER_PLAN")
    if env:
        return pathlib.Path(env)
    # Was hardcoded to a /home/reviewer clone — unreadable from any other unix
    # user, so I1 (idle-vs-open-work) + I19 read a foreign path and went vacuous
    # (checked=0) on every non-operator2 clone. Resolve to THIS controller
    # repo's MASTER_PLAN.md, same as the reports-dir resolver ladder. (adversary
    # panel wychvxj1w 2026-09-09 confirmed the DIRECTIVE-#1 guard was blind here.)
    return repo_root() / "MASTER_PLAN.md"


_OD_RE = re.compile(r"(?<![A-Za-z0-9])OD-\d{1,5}(?![0-9])", re.I)
_PLAN_TEXT: dict = {}


# A definition line is a list item starting OD-<n> (bold or not) OR a table row whose first cell is
# OD-<n>: the plan's decision table (`| OD-22 | ... |`) is where most ODs are recorded, and a list-only
# pattern left every tabled decision unverifiable (operator ruling OD-25, 2026-09-28).
_OD_DEF_RE = r"^[ \t]*(?:[-*]|\|)[ \t]*(?:\*\*)?{od}(?![0-9])"


# paneld5c2:C3 (2026-09-28): the bare substring also matched a NEGATION ("The operator did not say to
# downgrade critical X"), so a line recording that NO downgrade was given stood the critical down. A line
# with a negation within 40 characters before "downgrad" (same clause) now carries no ruling; this fails
# closed on a line that mixes a real downgrade with a negated mention.
CRITICAL_DOWNGRADE_RE = r"^(?!.*(?:\bnot|\bnever|\bno|n't)\b[^.;]{0,40}\bdowngrad).*\bdowngrad"

# OD-25 (operator, 2026-09-28): a critical escalation may close operator_gated on an OD the operator has
# RULED on. The definition line must carry the ruling (a "RULED <date>" or "✅ RULED" marker the XO writes
# when recording the answer), so an OPEN question still cannot gate a critical closed: CLOSE-OR-BLOCK keeps
# forcing an answer (panel5dfb:C5/C9), but an answered one no longer blocks forever.
CRITICAL_RULED_RE = r"(?:\u2705\s*RULED|\bRULED\s+20\d\d-\d\d-\d\d)"


def od_verified(text: str, names=None, require=None) -> tuple:
    """-> (True, "OD-<n>") when `text` cites an operator-decision id that MASTER_PLAN.md DEFINES
    as an open question, else (False, why). The ONE check for operator authority a close may lean
    on (adversary panel wf_8b4b380d-fc0 C5b): "operator ruled" is a sentence anyone can type; an
    OD id on record in the plan is not. close-without-fix and escalation-aging both call this, so
    they cannot disagree about what a verified ruling is. A missing / unreadable plan verifies
    nothing.

    panele159:C4 tightened it. The substring test honoured any OD-<n> appearing ANYWHERE in the
    plan, so a close could cite a closed OD or one that has nothing to do with the escalation. Now
    the OD must have its own definition line (a list item starting `OD-<n>`, bold or not), that line must not be marked
    [CLOSED …], and when `names` (the escalation's id(s)) is given the definition line must name
    one of them: the plan has to say which decision the escalation is waiting on.

    `require` (a regex) additionally demands that the definition line carry a specific ruling.
    CRITICAL_DOWNGRADE_RE uses it: an operator ruling that downgrades named critical escalations
    (OD-17, 2026-09-28) is the one way a critical may be stood down."""
    ods = list(dict.fromkeys(m.upper() for m in _OD_RE.findall(str(text or ""))))
    plan = master_plan_path()
    if not ods:
        return False, f"cites no OD-<n> from {plan}"
    key = str(plan)
    if key not in _PLAN_TEXT:
        try:
            _PLAN_TEXT[key] = pathlib.Path(plan).read_text(encoding="utf-8", errors="replace")
        except Exception:
            _PLAN_TEXT[key] = ""
    body = _PLAN_TEXT[key]
    if not body:
        return False, f"cites {', '.join(ods)}, but {plan} is missing or unreadable"
    want = [str(n).strip().lower() for n in (names or []) if str(n or "").strip()]
    why = []
    for od in ods:
        m = re.search(_OD_DEF_RE.format(od=re.escape(od)) + r".*$", body, re.I | re.M)
        if not m:
            why.append(f"{od} has no definition line in {plan}")
            continue
        line = m.group(0)
        if re.search(r"\[\s*CLOSED", line, re.I):
            why.append(f"{od} is marked CLOSED in {plan}")
            continue
        if want and not any(re.search(r"(?<![A-Za-z0-9_:-])" + re.escape(n) + r"(?![A-Za-z0-9_-])",
                                      line, re.I) for n in want):
            why.append(f"{od}'s line does not name {', '.join(want)}")
            continue
        if require and not re.search(require, line, re.I):
            why.append(f"{od}'s line does not carry the required ruling ({require})")
            continue
        return True, od
    return False, f"cites {', '.join(ods)}, but " + "; ".join(why)


# Which PRs are THIS plan's. Lanes' branch names drift, so a branch regex alone missed the plan's own PRs:
# #9289 on PR/l6-lake-coi-row-9241 under `^PR/secfix-` (panelwfd58218:M0, panelwf813d7b:M7), #10572 on
# PR/s2.5-source-map-js-1-2-2 (panelwfbd15fd:M5), #10694 on PR/dod2-npm-ls-braces-literal (panelwf3ad3a2:M7),
# and loop-stats' product count (panelwf8f17e2:M2). A PR also belongs to the plan when MASTER_PLAN cites its
# number in a PR anchor. The anchors are check-plan-stage-ledger.py's own regexes (PR_RE, FOREIGN_PR_RE),
# loaded from that file, so the ledger check and these gates cannot read the plan's PR anchors differently;
# _PR_LIST_RE adds the rest of a list anchor, `(PR: #10082, #10083)`. A bare `#N` elsewhere on a step line
# is NOT a cite: the live plan's step lines also name alerts, issues and peer PRs ("from peer #10223",
# "#10534 ... outside this plan"), and admitting those let a peer PR back a close.
_PR_LIST_RE = re.compile(r"PR:\s*(#\d+(?:\s*(?:,|&|\band\b)\s*#\d+)+)")
_LEDGER = None
_CITES: dict = {}


def _ledger():
    """check-plan-stage-ledger.py as a module, or None (warned once on stderr) when it cannot load."""
    global _LEDGER
    if _LEDGER is None:
        try:
            import importlib.util
            p = pathlib.Path(__file__).resolve().with_name("check-plan-stage-ledger.py")
            spec = importlib.util.spec_from_file_location("nostromo_stage_ledger", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _LEDGER = mod
        except Exception as exc:  # noqa: BLE001
            _LEDGER = False
            print(f"    WARN: cannot load check-plan-stage-ledger.py ({exc}): plan PR cites not read",
                  file=sys.stderr)
    return _LEDGER or None


def plan_pr_cites() -> tuple:
    """-> (bare, foreign): the PR numbers MASTER_PLAN cites in a PR anchor. `bare` = {N} from `PR: #N` (or
    `(PR: #N`, or each `#N` of a list `PR: #N, #M`) anywhere in the plan; a bare cite names the plan's
    execution repo, as in the ledger check. `foreign` = {(owner/repo lowercased, N)} from `PR: owner/repo#N`.
    A missing plan or parser reads as no cites, so the branch arm alone decides (the prior behaviour)."""
    plan = master_plan_path()
    try:
        st = plan.stat()
        key = (str(plan), st.st_mtime_ns, st.st_size)
    except OSError:
        return frozenset(), frozenset()
    if key not in _CITES:
        led = _ledger()
        try:
            text = plan.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        bare, foreign = set(), set()
        if led is not None and text:
            bare |= {int(n) for n in led.PR_RE.findall(text)}
            bare |= {int(n) for lst in _PR_LIST_RE.findall(text) for n in re.findall(r"#(\d+)", lst)}
            foreign |= {(s.lower(), int(n)) for s, n in led.FOREIGN_PR_RE.findall(text)}
        _CITES[key] = (frozenset(bare), frozenset(foreign))
    return _CITES[key]


def plan_cites_pr(number, repo_slug: str = "", bare: bool = True) -> bool:
    """True when MASTER_PLAN cites PR `number` of `repo_slug`. `bare` says `repo_slug` is the plan's
    execution repo, which a bare `#N` cite names; an `owner/repo#N` cite matches only that repo."""
    try:
        n = int(number)
    except (TypeError, ValueError):
        return False
    b, f = plan_pr_cites()
    return (bare and n in b) or (bool(repo_slug) and (str(repo_slug).lower(), n) in f)


def plan_branch_matches(include_rx, name) -> bool:
    """The ONE branch-allowlist test: `name` matches `include_rx` (a compiled regex, or None = matches nothing)
    as is, or with the `PR/` ship prefix lanes put on a plan branch removed. ExampleOrg-deployment's `^lg-` never
    saw PR/lg-dod11-step0b-repin, pushed with no PR and 2 commits main lacks (9 Nov), while the execution repo's
    `^(PR/)?lg-` and the unpushed scan already accepted that prefix (panelwf7eb:K3)."""
    if include_rx is None:
        return False
    name = str(name or "")
    return bool(include_rx.search(name) or (name.startswith("PR/") and include_rx.search(name[3:])))


def plan_owns_pr(number, head, include_rx, repo_slug: str = "", bare: bool = True) -> bool:
    """The ONE plan-membership test for a PR: its branch matches the plan's allowlist (`include_rx`, a
    compiled regex or None, by [plan_branch_matches]) OR MASTER_PLAN cites it ([plan_cites_pr]). A None
    allowlist matches nothing here; what an unset allowlist means (no scoping, or no attribution) stays the
    caller's rule."""
    if plan_branch_matches(include_rx, head):
        return True
    return plan_cites_pr(number, repo_slug, bare)


def origin_slug(repo) -> str:
    """`owner/name` (lowercased) of a clone's origin, by the ledger check's own parse, or ''."""
    led = _ledger()
    try:
        return (led.origin_slug(str(repo)) or "") if led is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def read_json(path: pathlib.Path):
    """Return parsed JSON, or None if missing/unreadable/unparseable."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return json.load(fh)
    except Exception:
        return None


def read_jsonl(path: pathlib.Path) -> list | None:
    """Return a list of parsed rows, or None if the file is missing/unreadable.

    An unreadable file is None (→ VACUOUS); a readable-but-empty file is []
    (also → VACUOUS via checked==0, but distinguishable in `inputs`).

    Unparseable lines are SKIPPED here. A caller whose verdict depends on seeing
    EVERY row (a blocking gate) must use [read_jsonl_counted] instead and treat a
    dropped line as CANNOT-SEE.
    """
    rows, _dropped = read_jsonl_counted(path)
    return rows


def read_jsonl_counted(path: pathlib.Path, objects_only: bool = False) -> tuple:
    """-> (rows | None, dropped): like [read_jsonl], plus the 1-based line numbers
    of every non-blank line that would not parse (and, with objects_only, every line
    that parsed to something other than a JSON object — not added to rows).

    Silently skipping a bad line let a critical escalation row with one missing
    brace vanish from CLOSE-OR-BLOCK while `checked` still read as a healthy count
    (adversary panel wf_c9afd330-240 C4). A reader that drops data must say so.
    """
    try:
        rows, dropped = [], []
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    dropped.append(lineno)
                    continue
                if objects_only and not isinstance(obj, dict):
                    dropped.append(lineno)
                    continue
                rows.append(obj)
        return rows, dropped
    except Exception:
        return None, []


class RestGuard:
    """Per-run guard for an instrument's GitHub REST calls: a persistent cache plus a call budget.

    Backlog floor-instruments-burn-github-rest-quota (2026-11-04): the /tick floor re-read the CI of
    every merged look-back PR on every 15-minute run (~770 REST calls a run, ~3,000 an hour). That
    emptied the shared 5,000/h core bucket the build train needs, and then the gate still timed
    out at 420 s with no verdict. A merged commit's CI and "is this sha a merged PR's head" do not
    change, so their answers are cached across runs in <reports>/floor-rest-cache.json. New calls
    are capped per run (NOSTROMO_FLOOR_REST_BUDGET, default 150), and none are made while the
    core bucket is below NOSTROMO_FLOOR_REST_RESERVE (default 1500; read from `gh api rate_limit`,
    which GitHub does not count). A call the guard refuses is counted in `skipped`. The caller
    treats it as UNREAD (never as a pass) and prints `note()`, so a throttled run says so.
    """

    CACHE_NAME = "floor-rest-cache.json"
    MAX_ENTRIES = 20000

    def __init__(self, budget=None, reserve=None, cache_path=None, quota_reader=None):
        self.budget = env_int("NOSTROMO_FLOOR_REST_BUDGET", 150) if budget is None else int(budget)
        self.reserve = env_int("NOSTROMO_FLOOR_REST_RESERVE", 1500) if reserve is None else int(reserve)
        env_path = os.environ.get("NOSTROMO_FLOOR_REST_CACHE")
        self.cache_path = pathlib.Path(cache_path or env_path or (reports_dir() / self.CACHE_NAME))
        self._quota_reader = quota_reader or self._read_core_remaining
        self.used = 0
        self.skipped = 0
        self.hits = 0
        self.skip_reasons: dict = {}
        self._remaining: int | None = None
        self._quota_read = False
        self._cache: dict | None = None
        self._new: dict = {}

    @staticmethod
    def _read_core_remaining():
        """Core REST calls left, from `gh api rate_limit` (free); None when it cannot be read."""
        rc, out, _ = run(["gh", "api", "rate_limit"], timeout=20)
        if rc != 0:
            return None
        try:
            return int(json.loads(out)["resources"]["core"]["remaining"])
        except Exception:  # noqa: BLE001
            return None

    def _load(self) -> dict:
        if self._cache is None:
            got = read_json(self.cache_path)
            self._cache = got.get("entries", {}) if isinstance(got, dict) else {}
            if not isinstance(self._cache, dict):
                self._cache = {}
        return self._cache

    def get(self, key: str):
        """A cached value, or None when absent or expired."""
        e = self._load().get(key)
        if not isinstance(e, dict):
            return None
        exp = e.get("exp")
        if isinstance(exp, (int, float)) and exp < datetime.now(timezone.utc).timestamp():
            return None
        self.hits += 1
        return e.get("v")

    def put(self, key: str, value, ttl_s: float | None = None) -> None:
        now = datetime.now(timezone.utc).timestamp()
        e = {"v": value, "t": now}
        if ttl_s is not None:
            e["exp"] = now + float(ttl_s)
        self._load()[key] = e
        self._new[key] = e

    def allow(self) -> bool:
        """True when one more REST call may be made now; counts the call. False is counted in
        `skipped`, with its reason."""
        if self.used >= self.budget:
            return self._skip(f"per-run budget {self.budget} spent")
        if not self._quota_read:
            self._quota_read = True
            self._remaining = self._quota_reader()
        if self._remaining is not None and self._remaining - self.used <= self.reserve:
            return self._skip(f"core quota at {self._remaining - self.used}, reserve {self.reserve}")
        self.used += 1
        return True

    def _skip(self, why: str) -> bool:
        self.skipped += 1
        self.skip_reasons[why] = self.skip_reasons.get(why, 0) + 1
        return False

    def note(self) -> str:
        s = f"REST guard: {self.used} call(s), {self.hits} cache hit(s), {self.skipped} skipped"
        if self.skip_reasons:
            s += " (" + "; ".join(f"{k}: {v}" for k, v in self.skip_reasons.items()) + ")"
        return s

    def save(self) -> None:
        """Merge this run's new entries into the cache file (re-read first, so a concurrent writer
        loses at most its own newest entries), prune expired and oldest, write atomically. Never raises."""
        if not self._new:
            return
        try:
            got = read_json(self.cache_path)
            disk = got.get("entries", {}) if isinstance(got, dict) else {}
            if not isinstance(disk, dict):
                disk = {}
            disk.update(self._new)
            now = datetime.now(timezone.utc).timestamp()
            live = {k: v for k, v in disk.items() if isinstance(v, dict)
                    and not (isinstance(v.get("exp"), (int, float)) and v["exp"] < now)}
            if len(live) > self.MAX_ENTRIES:
                keep = sorted(live.items(), key=lambda kv: kv[1].get("t") or 0)[-self.MAX_ENTRIES:]
                live = dict(keep)
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(self.cache_path.name + f".tmp{os.getpid()}")
            tmp.write_text(json.dumps({"entries": live}), encoding="utf-8")
            os.replace(tmp, self.cache_path)
            self._new = {}
        except Exception:  # noqa: BLE001 — a cache write never fails a gate
            pass


def run(cmd: list[str], cwd: pathlib.Path | None = None, timeout: int = 30):
    """Run a command; return (exit_code, stdout, stderr). Never raises."""
    try:
        p = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as e:  # timeout, missing binary, …
        return 127, "", str(e)


def parse_ts(value) -> datetime | None:
    """Parse an RFC3339-ish timestamp; tolerate 'Z' and offsets. None on failure."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip().replace("Z", "+00:00")
    for cut in (None, 19):  # full, then truncated to seconds
        try:
            return datetime.fromisoformat(s if cut is None else s[:cut])
        except Exception:
            continue
    return None


def age_minutes(value, ref: datetime | None = None) -> float | None:
    ts = parse_ts(value)
    if ts is None:
        return None
    ref = ref or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (ref - ts).total_seconds() / 60.0


# Negation, shared by the gates that read free text (escalation-aging's close markers,
# claim-vs-rerun's green claims). A word boundary alone does not see negation: "still open,
# not resolved yet" matched `resolved` (adversary panel wf_c9afd330-240 C3), and "so no
# clippy-clean plain extraction exists" matched as a clippy-clean claim.
NEGATOR_TOKENS = frozenset((
    "not", "no", "never", "nor", "without", "cannot", "cant", "can't", "isnt", "isn't",
    "wasnt", "wasn't", "arent", "aren't", "werent", "weren't", "hasnt", "hasn't", "havent",
    "haven't", "hadnt", "hadn't", "doesnt", "doesn't", "dont", "don't", "didnt", "didn't",
    "wont", "won't",
))
# Sub-clause boundaries: a negator in an EARLIER sub-clause does not reach the phrase
# ("no blockers, tests green"; "no regressions: tests green"; "done — tests green").
_SUBCLAUSE_SPLIT = re.compile(r"[.;,:!?()\[\]|\n—–]|\s-\s")


def negator_before(prefix: str, window: int = 3) -> str:
    """The negator among the last `window` tokens of `prefix`'s final sub-clause, or ''.

    `prefix` is the text immediately before a matched phrase. "no longer X" and "not yet X"
    are caught because "no"/"not" sit within the window; "yet to be X" is checked as a phrase.
    """
    tail = _SUBCLAUSE_SPLIT.split(prefix)[-1]
    toks = [t.replace("’", "'").strip("'\"`*_~") for t in tail.lower().split()]
    toks = toks[-window:]
    for t in toks:
        if t in NEGATOR_TOKENS:
            return t
    return "yet to be" if " ".join(toks).endswith("yet to be") else ""


def dropped_lines_reason(path, dropped: list) -> str:
    """The CANNOT-SEE reason for a log with unparseable lines (see [read_jsonl_counted]).
    Carries the word "unparseable" so [classify_vacuity] files it as INPUT_MISSING
    (CANNOT-SEE), which the floor treats as a blind BLOCKING gate, never as a pass."""
    shown = ", ".join(str(n) for n in dropped[:10]) + (" …" if len(dropped) > 10 else "")
    return (f"{path} has {len(dropped)} unparseable/non-object line(s) (line {shown}); a "
            f"malformed row would vanish from the verdict, so the log cannot be seen whole. "
            f"Repair the line(s)")


def classify_vacuity(reason: str, inputs: list) -> tuple:
    """-> (kind, missing_paths). Prefers hard evidence (a declared input path
    that does not exist on disk) over the wording of the reason string."""
    missing = []
    for i in inputs or []:
        s = str(i)
        # Only filesystem-looking entries count as evidence; instruments also
        # list logical sources ("gh pr list", "origin/main").
        if s.startswith("/") or s.startswith("./"):
            try:
                if not os.path.exists(s):
                    missing.append(s)
            except Exception:
                pass
    if missing:
        return INPUT_MISSING, missing
    r = (reason or "").lower()
    if any(h in r for h in _MISSING_HINTS):
        return INPUT_MISSING, []
    return INPUT_EMPTY, []


def emit(
    *,
    ident: str,
    slug: str,
    checked: int,
    findings: list,
    detail: str,
    inputs: list,
    vacuous_reason: str = "",
    extra: dict | None = None,
    finding_chars: int = 220,
) -> None:
    """Write the verdict and exit with the contract's code.

    `extra`: further top-level verdict keys an instrument reports beside its findings (e.g.
    escalation-aging's `resolved_by_merge`). It never replaces a key set here.
    `finding_chars`: how much of each finding's JSON the stdout listing prints.

    THE NON-VACUITY GUARD LIVES HERE: `checked == 0` is forced to VACUOUS no
    matter what the caller thought, so an instrument whose input dried up can
    never report a pass. Callers signal an unreadable input by passing
    checked=0 with a vacuous_reason.
    """
    vacuous_kind = ""
    missing_inputs: list = []
    if checked <= 0:
        status = VACUOUS
        vacuous_kind, missing_inputs = classify_vacuity(vacuous_reason, inputs)
        if vacuous_kind == INPUT_MISSING:
            # Two shapes of "could not see", and they must not be worded the same:
            # a concrete path that is absent IS a wiring bug (we looked in the wrong
            # place); a source that answered UNKNOWN (login refused, unparseable body)
            # is NOT — the wiring is fine and the subject is simply unreadable.
            # Both stay INPUT_MISSING so the roll-up keys are unchanged, because the
            # load-bearing distinction is still "cannot see" vs "genuinely empty".
            if missing_inputs:
                detail = (
                    f"VACUOUS (WIRING) — input NOT FOUND at {', '.join(missing_inputs)}. "
                    f"This is a wiring bug, not a signal: the instrument was pointed at the "
                    f"wrong place (reports dir resolved from {reports_dir_origin()}). "
                    f"{vacuous_reason}".strip()
                )
            else:
                detail = (
                    f"VACUOUS (CANNOT SEE) — the input could not be READ, so this is "
                    f"UNKNOWN, not zero. It is NOT evidence that the subject is empty. "
                    f"(reports dir resolved from {reports_dir_origin()}). "
                    f"{vacuous_reason}".strip()
                )
        else:
            detail = (
                f"VACUOUS (DRIED UP) — input is PRESENT but contained 0 items "
                f"({vacuous_reason or 'nothing to examine'}). The subject genuinely "
                f"produced nothing to measure; treat as a FAILURE."
            )
        findings = list(findings)
    elif findings:
        status = FAIL
    else:
        status = PASS

    verdict = {
        "instrument": slug,
        "id": ident,
        "ts": now_iso(),
        "status": status,
        "checked": int(checked),
        "findings": findings,
        "finding_count": len(findings),
        "detail": detail,
        "inputs": [str(i) for i in inputs],
        "reports_dir": str(reports_dir()),
        "reports_dir_origin": reports_dir_origin(),
        "vacuous_reason": vacuous_reason if status == VACUOUS else "",
        "vacuous_kind": vacuous_kind,
        "missing_inputs": missing_inputs,
    }
    for k, val in (extra or {}).items():
        verdict.setdefault(k, val)
    out = instruments_dir() / f"{slug}.json"
    tmp = out.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=1, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, out)  # atomic

    marker = {PASS: "PASS", FAIL: "FAIL", VACUOUS: "VACUOUS"}[status]
    if status == VACUOUS:
        if vacuous_kind == INPUT_MISSING:
            marker += "(WIRING)" if missing_inputs else "(CANNOT-SEE)"
        else:
            marker += "(DRIED-UP)"
    print(
        f"[{ident} {slug}] {marker} checked={checked} findings={len(findings)} "
        f"reports={reports_dir()} <- {reports_dir_origin()} :: {detail}"
    )
    for f in findings[:10]:
        print(f"    - {f if isinstance(f, str) else json.dumps(f, sort_keys=True)[:finding_chars]}")
    sys.exit(EXIT[status])


def vacuous(*, ident: str, slug: str, reason: str, inputs: list) -> None:
    """Shorthand: this instrument could not measure anything. Always exits 2."""
    emit(
        ident=ident,
        slug=slug,
        checked=0,
        findings=[],
        detail="",
        inputs=inputs,
        vacuous_reason=reason,
    )
