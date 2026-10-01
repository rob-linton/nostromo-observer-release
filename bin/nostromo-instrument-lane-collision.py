#!/usr/bin/env python3
"""I4 `lane-collision` — two panes assigned overlapping files/lanes (OP-16, §1b.16).

WHAT IT DETECTS
    Two DIFFERENT lanes laying claim to the same code. Two independent sources,
    either of which alone can raise a finding:

      A. DECLARED  — MASTER_PLAN ownership lines. Backtick-quoted path globs on a
         line that both names a lane token (`w3`, `cso-w5`) and carries an
         ownership/assignment marker (`owns`/`OWNED`/`Owner`/`cwd`/`assigned`/
         possessive `w3's`/the `⚠ IN FLIGHT`+`DISPATCHED` badge idiom). Each glob
         is attributed to the NEAREST PRECEDING lane token on its own line, so
         "cso-w5 owns `bin/nostromo-instrument-*` … distinct from w3's
         `bin/flagbridge-gate*`" attributes each glob to the right lane.

      B. LIVE      — the newest `orchestrator-*.jsonl` decision log. Two different
         pane labels reporting the same `currently_editing` path inside the window.

THE REAL FAILURE IT COMES FROM
    w6 was found rebuilding w4's `peers.rs`: the plan handed w4 `flagbridge/` and
    later handed w6 `flagbridge/src/`, so w6 duplicated work w4 already owned.
    Nobody noticed, because nothing ever compared the two ownership claims. This
    instrument reads that exact overlap straight out of the plan text.

MECHANICAL DEFINITIONS (chosen here, so the verdict is reproducible)
    * OVERLAP(g1, g2) is true when any of:
        - identical  : the two globs are equal after trailing-`/` normalisation;
        - prefix     : one glob's LITERAL PREFIX (the part before the first
                       `*`/`?`/`[`) is a directory prefix of the other's, at a
                       PATH BOUNDARY — so `flagbridge/` overlaps
                       `flagbridge/src/` but `bin/foo-*` does NOT overlap
                       `bin/bar-*`;
        - fnmatch    : one glob, as an fnmatch pattern, matches the other's
                       literal prefix (cross-match, both directions).
      A trailing `/` means "this directory and everything under it".
    * WINDOW is a single TRAILING window ending at the newest timestamp in the
      log (the log's own "now", not wall-clock — so an archived log is still
      analysable). A row is in-window when `newest_ts - row_ts <= window`.
    * A live pair is suppressed only when BOTH panes report a parseable-and-
      DIFFERENT git remote (normalised scheme/user/`.git`-suffix away) — the
      shared-remote rule from tick.md Step 6. Unknown/junk remotes stay permissive,
      so a missing field can never hide a collision.
    * LANE canonicalisation: `cso-w6`, `w6`, `w6-dead` all fold to `w6`.

NON-VACUITY GUARD (the deliverable)
    checked = (distinct lanes registered from A) + (distinct panes seen in B).
    VACUOUS when neither source can possibly detect a collision — that is, when
    A registered < 2 lanes AND B saw < 2 panes (which subsumes the mandated
    `checked < 2` rule). A collision check that knows about fewer than two lanes
    must fail loudly, never report a green. Per-source health is always spelled
    out in `inputs` so a half that quietly dried up is visible in the verdict.

ENV KNOBS
    NOSTROMO_REPORTS_DIR           runtime dir holding `orchestrator-*.jsonl`
    NOSTROMO_MASTER_PLAN           path to MASTER_PLAN.md
    NOSTROMO_REPO_ROOT             repo root (only used to default the two above)
    NOSTROMO_INSTRUMENTS_DIR       where the verdict JSON is written
    NOSTROMO_COLLISION_WINDOW_MIN  live-collision trailing window, minutes (120)
    NOSTROMO_COLLISION_MAX_FINDINGS  cap on reported findings (50)

Exit: 0 pass · 1 collisions found · 2 VACUOUS (stopped measuring — a FAILURE).
Read-only: parses files and never touches git or any state.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import fnmatch
import importlib.util
import itertools
import pathlib
import re
import sys

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I4"
SLUG = "lane-collision"

# ---------------------------------------------------------------- source A ---

# A lane token: `w3`, `cso-w5`. Canonical form drops the `cso-` prefix.
_LANE = re.compile(r"\b(?:cso-)?w[0-9]\b")
# The line must read as an ownership/assignment, not a passing mention of a path.
_OWN_MARK = re.compile(
    r"\bown(?:s|ed|er|ers|ership)?\b"
    r"|\bcwd\b"
    r"|\bassign(?:ed|s|ment)?\b"
    r"|\blanes?\b"
    r"|\b(?:cso-)?w[0-9]'s\b"
    r"|⚠"
    r"|\bIN FLIGHT\b"
    r"|\bDISPATCHED\b",
    re.IGNORECASE,
)
_BACKTICK = re.compile(r"`([^`\n]+)`")
_PATH_CHARS = re.compile(r"^[A-Za-z0-9_.*/@~+-]+$")
_NOT_A_PATH = re.compile(r"^(?:origin|refs|upstream|HEAD)\b")

# Extensions that make a slash-less token (`CLAUDE.md`) read as a real file
# rather than prose (`chat.update`, `plan.name`, a CSS class `.eyebrow`).
_FILE_EXTS = {
    "md", "rs", "dart", "py", "sh", "bash", "mjs", "cjs", "js", "ts", "tsx",
    "jsx", "json", "jsonl", "toml", "yaml", "yml", "html", "htm", "css", "txt",
    "lock", "cfg", "ini", "xml", "swift", "cc", "cpp", "c", "h", "hpp", "sql",
    "env", "example", "service", "conf", "tmpl", "gitignore", "png", "aiff",
    "plist", "xcconfig", "gradle", "kt", "go", "rb", "pl", "csv", "db",
}


def _ext(token: str) -> str:
    base = token.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def _looks_like_path(tok: str) -> bool:
    """True for backtick contents that plausibly name a file/dir/glob."""
    try:
        if not tok or len(tok) > 160 or any(c.isspace() for c in tok):
            return False
        if not _PATH_CHARS.match(tok) or ".." in tok or "://" in tok:
            return False
        if _NOT_A_PATH.match(tok):
            return False
        if re.search(r"/\d+$", tok):          # `nostromo.identity/1` — a version
            return False
        if tok.startswith("/") and tok.count("/") < 2:   # `/healthz` — an endpoint
            return False
        has_ext, star, slash = _ext(tok) in _FILE_EXTS, "*" in tok, "/" in tok
        if not slash:
            # `CLAUDE.md` yes; `.eyebrow`, `pins.*`, `chat.update` no.
            return has_ext and not star
        # A BARE TOP-LEVEL DIRECTORY (`bin/`, `broker/`, `flagbridge/`) is prose,
        # not an ownership claim. Treating one as a claim makes every specific
        # path under it "collide" with that directory's mentioner and buries the
        # real signal — measured on live data: 12 of 13 findings were this
        # artefact, and the one true positive (two panes editing
        # flagbridge/src/server.rs) was lost in the noise. An over-broad rule is
        # easy to disprove and then gets ignored wholesale, so require a
        # wildcard, a file extension, or depth >= 2 before we call it ownership.
        if tok.endswith("/") and tok.strip("/").count("/") == 0:
            return False
        # With a slash: a directory, an extension, a glob, or a deep path.
        return tok.endswith("/") or has_ext or star or tok.count("/") >= 2
    except Exception:
        return False


def _canon_lane(label) -> str:
    """`cso-w6` / `w6-dead` / `w6` -> `w6`. Anything else is passed through."""
    if not isinstance(label, str):
        return ""
    s = label.strip()
    m = re.search(r"(?:cso-)?(w[0-9]+)", s)
    return m.group(1) if m else s


def collect_declared(plan_path):
    """-> (claims, lanes, status). claims = [(lane, glob, line_no)]."""
    try:
        text = plan_path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return [], set(), "MISSING (%s)" % type(exc).__name__
    claims, lanes, seen = [], set(), set()
    for lineno, line in enumerate(text.splitlines(), 1):
        try:
            owners = [(m.start(), _canon_lane(m.group(0)))
                      for m in _LANE.finditer(line)]
            if not owners or not _OWN_MARK.search(line):
                continue
            lanes.update(o for _, o in owners if o)
            for m in _BACKTICK.finditer(line):
                glob = m.group(1).strip().rstrip(",;")
                if not _looks_like_path(glob):
                    continue
                before = [o for o in owners if o[0] < m.start()]
                lane = (before[-1][1] if before else owners[0][1])
                if not lane or (lane, glob) in seen:
                    continue
                seen.add((lane, glob))
                claims.append((lane, glob, lineno))
        except Exception:
            continue
    return claims, lanes, "ok (%d lanes, %d globs)" % (len(lanes), len(claims))


def _literal_prefix(glob: str) -> str:
    out = []
    for ch in glob:
        if ch in "*?[":
            break
        out.append(ch)
    return "".join(out).rstrip("/")


def _dir_prefix_of(a: str, b: str) -> bool:
    """True when `a` is `b` or a directory prefix of `b` at a path boundary."""
    return bool(a) and (b == a or b.startswith(a + "/"))


def overlap_kind(g1: str, g2: str):
    """The mechanical OVERLAP relation documented in the module docstring."""
    try:
        a, b = g1.rstrip("/"), g2.rstrip("/")
        if not a or not b:
            return None
        if a == b:
            return "identical"
        pa, pb = _literal_prefix(a), _literal_prefix(b)
        if _dir_prefix_of(pa, pb) or _dir_prefix_of(pb, pa):
            return "prefix"
        if pb and fnmatch.fnmatchcase(pb, a):
            return "fnmatch"
        if pa and fnmatch.fnmatchcase(pa, b):
            return "fnmatch"
        return None
    except Exception:
        return None


# ---------------------------------------------------------------- source B ---

def newest_decision_log(reports):
    try:
        cands = [p for p in reports.glob("orchestrator-*.jsonl") if p.is_file()]
        if not cands:
            return None
        return sorted(cands, key=lambda p: (p.stat().st_mtime, p.name))[-1]
    except Exception:
        return None


def _norm_remote(value) -> str:
    """`member8dc7eb7@example.invalid:o/r.git` and `https://github.com/o/r.git` -> `github.com/o/r`.

    Returns "" for anything that does not look like a real remote, so a junk or
    missing value is treated as UNKNOWN (permissive) rather than as a mismatch.
    """
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if not s:
        return ""
    s = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", s)
    s = re.sub(r"^[^/@\s]+@", "", s)
    s = s.replace(":", "/", 1) if ("/" not in s.split(":", 1)[0] and ":" in s) else s
    s = re.sub(r"\.git/?$", "", s).rstrip("/")
    return s.lower() if ("/" in s) else ""


def _norm_path(value) -> str:
    """Trim a clone-root prefix so an absolute and a relative claim compare equal."""
    if not isinstance(value, str):
        return ""
    s = value.strip().rstrip("/")
    if not s:
        return ""
    m = re.match(r"^/.*?/src/[^/]+/(.+)$", s)
    if m:
        s = m.group(1)
    # Strip leading "./" and "/" prefixes only. `.lstrip("./")` removed every leading '.'
    # too, turning `.github/...` into `github/...` so dot-dir paths never compared equal.
    while s.startswith("./") or s.startswith("/"):
        s = s[2:] if s.startswith("./") else s[1:]
    return s


def collect_live(log_path, window_min):
    """-> (edits, panes, status). edits = [(lane, path, ts, remote)] in-window."""
    rows = lib.read_jsonl(log_path) if log_path else None
    if rows is None:
        return [], set(), "MISSING (no readable orchestrator-*.jsonl)"
    edits, panes, all_ts = [], set(), []
    for row in rows:
        try:
            if not isinstance(row, dict):
                continue
            ts = lib.parse_ts(row.get("ts"))
            if ts is not None:
                all_ts.append(ts)
            lane = _canon_lane(row.get("label") or row.get("pane") or "")
            if not lane:
                continue
            panes.add(lane)
            editing = row.get("currently_editing")
            if isinstance(editing, str):
                editing = [editing]
            if not isinstance(editing, list):
                continue
            remote = _norm_remote(row.get("git_remote_url"))
            for raw in editing:
                path = _norm_path(raw)
                if path:
                    edits.append((lane, path, ts, remote))
        except Exception:
            continue
    if not edits:
        return [], panes, "ok (%d panes, no currently_editing rows)" % len(panes)
    stamped = [t for t in all_ts if t is not None]
    ref = max(stamped) if stamped else None
    if ref is None:
        in_window = edits          # no usable clock: treat the whole log as one window
    else:
        in_window = []
        for lane, path, ts, remote in edits:
            if ts is None:
                continue
            try:
                if (ref - ts).total_seconds() / 60.0 <= window_min:
                    in_window.append((lane, path, ts, remote))
            except Exception:
                continue
    status = "ok (%d panes, %d/%d edit-claims in the trailing %dm window)" % (
        len(panes), len(in_window), len(edits), window_min)
    return in_window, panes, status


def find_live_collisions(edits):
    by_path = {}
    for lane, path, ts, remote in edits:
        by_path.setdefault(path, []).append((lane, ts, remote))
    findings = []
    for path in sorted(by_path):
        claims = by_path[path]
        lanes = sorted({c[0] for c in claims})
        if len(lanes) < 2:
            continue
        # Shared-remote rule: only suppress when BOTH remotes are known and differ.
        per_lane = {}
        for lane, _ts, remote in claims:
            if remote:
                per_lane.setdefault(lane, set()).add(remote)
        known = [per_lane.get(l, set()) for l in lanes]
        if all(k for k in known) and not set.intersection(*known):
            continue  # genuinely different repositories — not a collision
        stamps = sorted(str(c[1]) for c in claims if c[1] is not None)
        findings.append({
            "kind": "live",
            "owners": lanes,
            "path": path,
            "claims": len(claims),
            "first_ts": stamps[0] if stamps else None,
            "last_ts": stamps[-1] if stamps else None,
        })
    return findings


def find_declared_collisions(claims):
    findings, seen = [], set()
    for (l1, g1, n1), (l2, g2, n2) in itertools.combinations(claims, 2):
        if l1 == l2:
            continue
        kind = overlap_kind(g1, g2)
        if not kind:
            continue
        key = tuple(sorted([(l1, g1), (l2, g2)]))
        if key in seen:
            continue
        seen.add(key)
        (a_lane, a_glob), (b_lane, b_glob) = key
        findings.append({
            "kind": "declared",
            "overlap": kind,
            "owners": [a_lane, b_lane],
            "glob": a_glob,
            "other_glob": b_glob,
            "plan_lines": sorted({n1, n2}),
        })
    findings.sort(key=lambda f: (f["owners"], f["glob"], f["other_glob"]))
    return findings


# -------------------------------------------------------------------- main ---

def main() -> None:
    window_min = lib.env_int("NOSTROMO_COLLISION_WINDOW_MIN", 120)
    max_findings = lib.env_int("NOSTROMO_COLLISION_MAX_FINDINGS", 50)

    plan_path = lib.master_plan_path()
    reports = lib.reports_dir()
    log_path = newest_decision_log(reports)

    claims, lanes, a_status = collect_declared(plan_path)
    edits, panes, b_status = collect_live(log_path, window_min)

    inputs = [
        "declared=%s [%s]" % (plan_path, a_status),
        "live=%s [%s]" % (log_path or ("%s/orchestrator-*.jsonl" % reports), b_status),
    ]

    # NON-VACUITY GUARD: neither half can possibly see a collision.
    if len(lanes) < 2 and len(panes) < 2:
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=("fewer than 2 lanes registered on BOTH sources "
                    "(MASTER_PLAN lanes=%d, decision-log panes=%d) — a collision "
                    "check that knows about <2 lanes cannot detect a collision"
                    % (len(lanes), len(panes))),
        )

    findings = find_declared_collisions(claims) + find_live_collisions(edits)
    total = len(findings)
    if total > max_findings:
        findings = findings[:max_findings]

    checked = len(lanes) + len(panes)
    n_declared = sum(1 for f in findings if f["kind"] == "declared")
    n_live = total - n_declared

    if total:
        detail = ("%d lane collisions: %d declared in MASTER_PLAN, %d live in the "
                  "last %dm across %d lanes / %d panes"
                  % (total, n_declared, n_live, window_min, len(lanes), len(panes)))
    else:
        detail = ("no overlapping claims across %d plan lanes (%d globs) and %d "
                  "panes (%d edit-claims in the last %dm)"
                  % (len(lanes), len(claims), len(panes), len(edits), window_min))

    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:140], inputs=inputs)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:   # never raise: an unexpected fault is VACUOUS
        try:
            lib.vacuous(
                ident=IDENT, slug=SLUG,
                reason="instrument fault: %s: %s" % (type(exc).__name__, exc),
                inputs=["<internal error before inputs were resolved>"],
            )
        except SystemExit:
            raise
        except BaseException:
            sys.exit(2)
