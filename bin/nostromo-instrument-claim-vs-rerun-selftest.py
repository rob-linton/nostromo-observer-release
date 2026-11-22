#!/usr/bin/env python3
"""Regression selftest for I7 claim-vs-rerun's CI-corroboration oracle.

Codifies the false-corroboration defect caught 2026-09-15 (HIGH escalation
panel-wgiz2ruv0-confirmed:claim-vs-rerun-false-corroboration): the execution repo's
PR CI is rustfmt-only (tests + clippy moved to a LOCAL /check-tests, 2026-08-14), so a
merged PR that asserts "179 passed, 0 failed" has a rustfmt SUCCESS but NO test check
ran. The old `_ci_corroborated` returned True on ANY success-with-no-failure, marking
such TEST claims "CI-corroborated" — a false test oracle. The fix makes corroboration
KIND-AWARE: CI counts only when a check of the CLAIM'S KIND is present-and-SUCCESS.

Run: python3 bin/nostromo-instrument-claim-vs-rerun-selftest.py  (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib
import sys
import tempfile

# HERMETIC: the gate reads floor-config.json from the reports dir it resolves, and a real
# controller's floor-config carries an execution_branch_include allowlist that filters this
# file's fixture PRs out (the #7878 shape then yields no claim and the self-test crashes with
# IndexError). Point it at an empty dir so the result depends on this file, not on the box.
os.environ["NOSTROMO_REPORTS_DIR"] = tempfile.mkdtemp(prefix="cvr-selftest-")

# --gate PATH runs the arms against another copy of the gate (e.g. origin/main's, saved beside a copy
# of nostromo-instrument-lib.py) for a same-bytes before/after. The C2/C3 arms must FAIL there.
_p = (pathlib.Path(sys.argv[sys.argv.index("--gate") + 1]).resolve() if "--gate" in sys.argv
      else pathlib.Path(__file__).resolve().with_name("nostromo-instrument-claim-vs-rerun.py"))
_s = importlib.util.spec_from_file_location("cvr", _p)
m = importlib.util.module_from_spec(_s)
_s.loader.exec_module(m)

# The execution repo's ACTUAL PR rollup: rustfmt-only. Tests + clippy never run in CI.
RUSTFMT_ONLY = [
    {"__typename": "CheckRun", "name": "Detect Rust changes", "conclusion": "SUCCESS"},
    {"__typename": "CheckRun", "name": "Rustfmt", "conclusion": "SUCCESS"},
    {"__typename": "CheckRun", "name": "Flutter analyze", "conclusion": "SKIPPED"},
]
# A repo that DID run tests in CI.
WITH_TESTS = [
    {"__typename": "CheckRun", "name": "cargo test (backend)", "conclusion": "SUCCESS"},
    {"__typename": "CheckRun", "name": "Rustfmt", "conclusion": "SUCCESS"},
]
WITH_TEST_FAILED = [
    {"__typename": "CheckRun", "name": "cargo test (backend)", "conclusion": "FAILURE"},
    {"__typename": "CheckRun", "name": "Rustfmt", "conclusion": "SUCCESS"},
]
WITH_CLIPPY = [{"__typename": "CheckRun", "name": "clippy", "conclusion": "SUCCESS"}]

failures = []


def check(name, got, want):
    if got != want:
        failures.append(f"  FAIL {name}: got {got!r}, want {want!r}")
    else:
        print(f"  ok   {name}: {got!r}")


# 1. THE DEFECT (was RED before the fix): a TEST claim on a rustfmt-only rollup is NOT
#    CI-corroborated — no test check ran, so it must fall through to a rerun receipt.
for phrase_src in ("179 passed, 0 failed", "tests green", "all tests pass",
                   "12/12 pass", "suite green"):
    phrase, _ = m._matched_phrase(phrase_src.lower())
    assert phrase, f"phrase not matched: {phrase_src!r}"
    kind = m._claim_kind(phrase)
    check(f'test-claim {phrase_src!r} kind', kind, "test")
    check(f'test-claim {phrase_src!r} vs rustfmt-only NOT corroborated',
          m._ci_corroborated(RUSTFMT_ONLY, kind), False)

# 2. A test claim IS corroborated when CI actually ran tests and they passed.
check("test-claim vs real test-check SUCCESS corroborated",
      m._ci_corroborated(WITH_TESTS, "test"), True)

# 3. A failing test check is never corroboration (even with other greens).
check("test-claim vs test-check FAILURE not corroborated",
      m._ci_corroborated(WITH_TEST_FAILED, "test"), False)

# 4. An fmt claim IS corroborated by the rustfmt SUCCESS that CI genuinely runs.
fphrase, _ = m._matched_phrase("cargo fmt clean".lower())
check("fmt-claim kind", m._claim_kind(fphrase), "fmt")
check("fmt-claim vs rustfmt-only SUCCESS corroborated",
      m._ci_corroborated(RUSTFMT_ONLY, m._claim_kind(fphrase)), True)

# 5. A clippy claim needs a clippy check present; rustfmt-only does NOT corroborate it.
cphrase, _ = m._matched_phrase("clippy clean".lower())
check("clippy-claim kind", m._claim_kind(cphrase), "clippy")
check("clippy-claim vs rustfmt-only NOT corroborated",
      m._ci_corroborated(RUSTFMT_ONLY, m._claim_kind(cphrase)), False)
check("clippy-claim vs clippy SUCCESS corroborated",
      m._ci_corroborated(WITH_CLIPPY, m._claim_kind(cphrase)), True)

# 6. A generic "ci green" claim is corroborated by any green check (unchanged behavior).
gphrase, _ = m._matched_phrase("ci green".lower())
check("generic 'ci green' kind", m._claim_kind(gphrase), "generic")
check("generic vs rustfmt-only (any success) corroborated",
      m._ci_corroborated(RUSTFMT_ONLY, "generic"), True)

# 6b. The fleet's own gate idiom IS a green claim (panel wf_38331e09-051 C4: #137/#140/#141 said
#     "VERDICT=PASS" and produced no claim, so the three false greens of the plan never needed a re-run).
for vsrc in ("test-release-chain.sh -> VERDICT=PASS (5 arms)", "AWS-TEARDOWN-AUDIT-COUNT VERDICT=PASS",
             "verdict = pass"):
    vphrase, _ = m._matched_phrase(vsrc.lower())
    check(f"VERDICT=PASS idiom matched: {vsrc!r}", bool(vphrase), True)
# ...and a red verdict is NOT a green claim.
vneg, _ = m._matched_phrase("verdict=fail (2 arms red)".lower())
check("VERDICT=FAIL is not a green claim", bool(vneg), False)

# 7. An empty rollup is never corroboration, for any kind.
check("empty rollup test-claim not corroborated", m._ci_corroborated([], "test"), False)
check("empty rollup generic not corroborated", m._ci_corroborated([], "generic"), False)

# 8. MEASURED-ONLY receipts (panel wf_aba10f2a-2e0 L2F1, 2026-09-23). A typed exit_code is
#    not a measurement: the #7905 receipt said 0 while the real run was rc=1.
WR = {"written_by": "bin/nostromo-rerun-receipt.sh"}
# A measured row that states its oracle (panel wf_c9afd330-240 C1: required since then).
ORC = dict(WR, cmd="cargo test --workspace", claimed_cmd="cargo test --workspace")
check("hand-typed exit 0 is unmeasured", m._receipt_quality({"exit_code": 0}, 0), "unmeasured")
check("hand-typed CORROBORATED verdict is unmeasured",
      m._receipt_quality({"verdict": "CORROBORATED"}, None), "unmeasured")
check("measured exit 0 is green", m._receipt_quality(dict(ORC, exit_code=0), 0), "green")
check("measured exit 1 is negative", m._receipt_quality(dict(ORC, exit_code=1), 1), "negative")
check("measured self-receipt is unusable",
      m._receipt_quality(dict(ORC, exit_code=0, independence="self"), 0), "unusable")
check("measured `reproduced` receipt (samplecluster #548 train shape, --oracle same) is green",
      m._receipt_quality(dict(ORC, exit_code=0, independence="reproduced", oracle="same"), 0), "green")
check("measured `corroborated` receipt (--oracle different) is green",
      m._receipt_quality(dict(ORC, exit_code=0, independence="corroborated", oracle="different"), 0), "green")
check("measured oracle-mismatch is unusable",
      m._receipt_quality(dict(ORC, exit_code=0, oracle_mismatch=True), 0), "unusable")
check("measured row with no exit_code is unusable", m._receipt_quality(dict(ORC), None), "unusable")

# 8b. THE ORACLE IS NOT OPTIONAL (panel wf_c9afd330-240 C1, reproduced live): `-- true` with no
#     --claimed-cmd wrote a measured exit-0 receipt the gate counted green.
check("C1 `-- true` with no claimed_cmd is unusable",
      m._receipt_quality(dict(WR, exit_code=0, cmd="true", claimed_cmd=None), 0), "unusable")
check("C1 ...and says why (oracle unstated)",
      m._unusable_why(dict(WR, exit_code=0, cmd="true")), "oracle unstated: no --claimed-cmd")
check("C1 a cmd that CONTAINS claimed_cmd verbatim (assertions wrapped around it) is green",
      m._receipt_quality(dict(WR, exit_code=0, claimed_cmd="cargo test --workspace",
                              cmd="bash -c cargo test --workspace 2>&1 | tee o; test -s o"), 0), "green")
check("C1 a cmd that does NOT contain claimed_cmd is unusable",
      m._receipt_quality(dict(WR, exit_code=0, cmd="true", claimed_cmd="cargo test --workspace"), 0),
      "unusable")
check("C1 ...and says why (oracle mismatch)",
      m._unusable_why(dict(WR, exit_code=0, cmd="true", claimed_cmd="cargo test --workspace")),
      "oracle mismatch: the command re-run does not contain the command claimed")
check("C1 an OLD row's oracle_mismatch:true is still honoured (a row can only lose usability)",
      m._receipt_quality(dict(ORC, exit_code=0, oracle_mismatch=True), 0), "unusable")

# 9. THIS PLAN'S IDIOMS (panel wf_aba10f2a-2e0 L2F2, 2026-09-23). #7878 and #7905 registered NO
#    claim, so the gate reported PASS checked=1. Every string below is lifted from a real merged
#    PR body; the trailing backtick span reproduces the full-body context that made the old
#    suppressor call "`flutter analyze` — clean" quoted.
for src, kind in (
    ("All new tests pass, verified RED→GREEN by running (not asserted):", "test"),
    ("16 consumer files — 81 tests, 1 pre-existing intentional skip, 0 failures.", "test"),
    ("- **GREEN:** +169 on the targeted set", "test"),
    ("00:12 +169: All tests passed!", "test"),
    ("- `flutter analyze` — clean, 0 issues\n- see `reports/mcp/w-chat.md`", "analyze"),
    ("- `flutter analyze` on `chat/`: clean.\n- `+1919 ~16 -17`", "analyze"),
    ("- **GREEN**: 14/14 files pass (96 tests)", "test"),
    ("it's done — tests green, don't merge yet", "test"),     # apostrophes are not quotes
):
    ph, why = m._matched_phrase(src.lower())
    check(f"L2F2 claim seen: {src[:44]!r}", bool(ph), True)
    check(f"L2F2 claim kind: {src[:44]!r}", m._claim_kind(ph), kind)
# ...and the other direction: quotes, negations and red reports stay NON-claims.
for src in (
    "so 'wait for CI green' is a vacuous instruction I had been giving workers",   # fixture A
    'the gate prints "tests green" only when every arm ran',
    "the gate prints `flutter analyze clean` on success",   # whole match inside one code span
    "tests not green yet",
    "VERDICT=FAIL (2 arms red)",
    "not all new tests pass",
    "81 tests, 1 skip, 3 failures",
    "Full `chat/` suite `+1919 ~16 -17`: 14 failed to load",
    "- **GREEN:** +1919 ~16 -17 in the aggregate run",
    "3/5 tests pass",
):
    ph, _ = m._matched_phrase(src.lower())
    check(f"L2F2 non-claim stays non-claim: {src[:44]!r}", ph, None)

# 10. A PR is CI-corroborated only if CI ran a check of EVERY kind it claims. #7878's first
#     hit is an analyze claim (CI runs Flutter analyze) but it ALSO claims tests (CI does not).
FLUTTER_ANALYZE_ONLY = [{"name": "Flutter analyze", "conclusion": "SUCCESS"},
                        {"name": "Rustfmt", "conclusion": "SKIPPED"}]
body = ("- `flutter analyze` — clean, 0 issues\nAll new tests pass.\n"
        "81 tests, 1 skip, 0 failures\n`reports/x.md`").lower()
kinds = {m._claim_kind(ph) for ph in m._all_claim_phrases(body)}
check("L2F2 #7878 shape asserts both analyze AND test", kinds >= {"analyze", "test"}, True)
from datetime import datetime, timezone
claims, err = m._pr_claims_from(
    [{"number": 7878, "title": "fix(chat)", "body": body, "mergedAt": datetime.now(timezone.utc).isoformat(),
      "mergeCommit": {"oid": "84d6a9f74028266273709e1d7b82a401f4a07d5a"}, "headRefName": "PR/x",
      "statusCheckRollup": FLUTTER_ANALYZE_ONLY}], datetime.now(timezone.utc), 24)
check("L2F2 #7878 shape is NOT CI-corroborated (tests never ran in CI)",
      [c["ci_ok"] for c in claims], [False])
check("L2F2 #7878 reports the UNCOVERED phrase", m._claim_kind(claims[0]["phrase"]), "test")

# 11. The merged-PR fetch covers the WHOLE window: a merged:>= search from the window start,
#     not a fixed --limit 80 (which covered ~21 h of 24 on the shared repo).
now = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
argv = m._pr_fetch_argv(now, 24)
check("L2F2 fetch uses a merged:>= window search",
      any(a.startswith("merged:>=2026-09-22T11:00:00Z") for a in argv), True)
check("L2F2 fetch limit is not the old 80", int(argv[argv.index("--limit") + 1]) >= 1000, True)

# --- C4 (adversary panel wf_38331e09-051): the plan's SECOND repo is audited, refs tagged ---
import json as _json, os as _os, re as _re, subprocess as _sp, tempfile as _tf
_prs = [{"number": 7917, "headRefName": "PR/sampleorg-dod2-evidence", "title": "evidence",
         "body": "VERDICT=PASS", "mergedAt": "2026-09-23T11:30:00Z",
         "mergeCommit": {"oid": "4cf45e396abc"}, "statusCheckRollup": []},
        {"number": 7920, "headRefName": "01/peer-programme", "title": "peer",
         "body": "VERDICT=PASS", "mergedAt": "2026-09-23T11:30:00Z",
         "mergeCommit": {"oid": "aaaa1111"}, "statusCheckRollup": []}]
_cl, _ = m._pr_claims_from(_prs, now, 24, include_rx=_re.compile("^PR/sampleorg-"), repo_tag="sampleproject")
check("C4 second-repo claim found and its peer PR excluded", [c["label"] for c in _cl], ["PR sampleproject#7917"])
check("C4 second-repo ref is repo-tagged (a bare '7917' cannot discharge it)", _cl[0]["refs"][0] if _cl else None, "sampleproject#7917")
check("C4 a tagged receipt ref matches the tagged claim", m._ref_match(m._norm_ref("sampleproject#7917"), _cl[0]["refs"]) if _cl else False, True)
check("C4 a bare-number receipt does NOT match the tagged claim", m._ref_match(m._norm_ref("7917"), _cl[0]["refs"][:1]) if _cl else True, False)
with _tf.TemporaryDirectory() as _d:
    _repo = _os.path.join(_d, "sd"); _os.makedirs(_repo)
    _sp.run(["git", "init", "-q", _repo]); _sp.run(["git", "-C", _repo, "remote", "add", "origin", "https://github.com/ExampleOrg/sampleproject.git"])
    _nofilter = _os.path.join(_d, "nf"); _os.makedirs(_nofilter)
    _sp.run(["git", "init", "-q", _nofilter]); _sp.run(["git", "-C", _nofilter, "remote", "add", "origin", "member8dc7eb7@example.invalid:ExampleOrg/other.git"])
    open(_os.path.join(_d, "floor-config.json"), "w").write(_json.dumps({"execution_repo": "ExampleOrg/ExampleOrg-deployment",
        "also_audit_repos": [{"path": _repo, "branch_include": "^PR/sampleorg-"}, {"dir": _nofilter}]}))   # either key
    _old = _os.environ.get("NOSTROMO_REPORTS_DIR"); _os.environ["NOSTROMO_REPORTS_DIR"] = _d
    m.lib._REPORTS_CACHE = None          # the reports dir is cached per process
    _exec = m.EXEC_REPO
    try:
        m.EXEC_REPO = "ExampleOrg/ExampleOrg-deployment"
        _aa = m._also_audit_repos()
        m.EXEC_REPO = "ExampleOrg/sampleproject"     # the execution repo itself is never a second repo
        _aa_dup = m._also_audit_repos()
    finally:
        m.EXEC_REPO = _exec
        m.lib._REPORTS_CACHE = None
        if _old is None: _os.environ.pop("NOSTROMO_REPORTS_DIR", None)
        else: _os.environ["NOSTROMO_REPORTS_DIR"] = _old
check("C4 also_audit_repos resolves the clone to its GitHub slug + tag", [(a[0], a[1]) for a in _aa], [("ExampleOrg/sampleproject", "sampleproject")])
check("C4 an also_audit repo equal to the execution repo is not audited twice", _aa_dup, [])
check("C4 fetch argv targets the named repo", m._pr_fetch_argv(now, 24, "ExampleOrg/sampleproject")[4], "ExampleOrg/sampleproject")

# 12. NEGATION within a few tokens (XO report, live row sampleproject5 2026-09-23T13:47:35): the
#     sentence below says a clippy-clean extraction does NOT exist, and #748's idioms made it
#     count as the green claim "clippy-clean", blocking the floor on a false positive.
LIVE_NEG = ("Amended G-6 CONDITIONALLY - the parameter struct is forced by clippy's 17-arg "
            "threshold under -D warnings, so no clippy-clean plain extraction exists, but the PR "
            "must carry a field-b")
ph, why = m._matched_phrase(LIVE_NEG.lower())
check("NEG live 'so no clippy-clean plain extraction exists' is NOT a claim", ph, None)
check("NEG ...it is reported as a negated suppression", bool(why and "negated" in why), True)
ph, _ = m._matched_phrase("clippy-clean on sampleproject-api".lower())
check("NEG control 'clippy-clean on sampleproject-api' IS a claim", m._claim_kind(ph), "clippy")
for src in ("wasn't tests green on the first run", "never tests green on arm64",
            "without all tests passing"):
    ph, _ = m._matched_phrase(src.lower())
    check(f"NEG negator before the phrase suppresses: {src!r}", ph, None)
# ...and the unsafe direction: a negator in an EARLIER sub-clause, or three tokens back, must NOT
#    hide a real claim (over-suppression hides the claim the gate exists to see).
for src in ("no regressions and tests green", "no blockers, tests green",
            "no regressions: all tests pass", "no flakes - tests green"):
    ph, _ = m._matched_phrase(src.lower())
    check(f"NEG a real claim after an unrelated 'no' still counts: {src!r}", bool(ph), True)

# 13. COVERAGE, ASSERTED (panel wf_c9afd330-240 C5): a fetch that FILLS the limit is complete only
#     if its oldest PR reaches back past the window start.
now = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
saved_limit = m._PR_FETCH_LIMIT
m._PR_FETCH_LIMIT = 3
young = [{"number": n, "mergedAt": f"2026-09-23T0{n}:00:00Z"} for n in (1, 2, 3)]      # all < 12h old
reach = young[:2] + [{"number": 9, "mergedAt": "2026-09-22T10:00:00Z"}]                 # 26h old
check("C5 a full page whose oldest PR is younger than the window start is TRUNCATED",
      "TRUNCATED" in m._coverage_error(young, now, 24), True)
check("C5 a full page that reaches past the window start is covered", m._coverage_error(reach, now, 24), "")
check("C5 a page below the limit is covered", m._coverage_error(young[:2], now, 24), "")
m._PR_FETCH_LIMIT = saved_limit

# 14. C1 (adversary panel wf_8b4b380d-fc0, critical): a receipt clears only the check KINDS its own
#     re-run performed, a trivial command clears nothing, a multi-kind claim needs every kind, and
#     when the branch names no claimant only an XO re-run counts. Before this, one `-- true` receipt
#     (or a lint run) discharged every claim in a PR, and the claiming lane could discharge itself.
import datetime as _dt
_T0 = _dt.datetime(2026, 9, 24, 1, 0, tzinfo=_dt.timezone.utc)
_T1 = _T0 + _dt.timedelta(minutes=30)
def _rcpt(cmd, by="xo", ref="7936"):
    raw = {"written_by": m._MEASURED_BY, "claimed_cmd": cmd, "cmd": cmd, "exit_code": 0, "by": by}
    return {"refs": [ref], "ts": _T1, "by": by, "cmd": cmd, "quality": "green", "raw": raw}
def _claim(kinds, claimant=None):
    return {"label": "PR #7936", "refs": ["7936"], "ts_dt": _T0, "claimant": claimant,
            "phrase": "36/36 pass", "text": "x", "kinds": kinds}
def _ok(c, rs):
    return m._discharge(c, rs, set(), [])[0]
check("C1 receipt kinds: `true` performs no check", m._receipt_kinds({"claimed_cmd": "true"}), set())
check("C1 receipt kinds: a shellcheck run is shellcheck only",
      m._receipt_kinds({"claimed_cmd": "shellcheck -S warning scripts/x.sh"}), {"shellcheck"})
check("C1 receipt kinds: a selftest harness is a test run",
      m._receipt_kinds({"claimed_cmd": "bash scripts/check-vector-rag-provisioner-selftest.sh"}), {"test"})
check("C1 a `true` receipt does NOT clear a test claim", _ok(_claim(["test"]), [_rcpt("true")]), False)
check("C1 a shellcheck receipt does NOT clear a test claim",
      _ok(_claim(["test"]), [_rcpt("shellcheck scripts/x.sh")]), False)
check("C1 a test re-run clears a test claim",
      _ok(_claim(["test"]), [_rcpt("bash scripts/check-x-selftest.sh")]), True)
check("C1 a two-kind claim with only one kind re-run is NOT cleared",
      _ok(_claim(["shellcheck", "test"]), [_rcpt("shellcheck scripts/x.sh")]), False)
check("C1 a two-kind claim is cleared once BOTH kinds are re-run",
      _ok(_claim(["shellcheck", "test"]),
          [_rcpt("shellcheck scripts/x.sh"), _rcpt("bash scripts/check-x-selftest.sh")]), True)
check("C1 claimant unknown: a lane's own receipt does NOT count",
      _ok(_claim(["test"]), [_rcpt("bash scripts/check-x-selftest.sh", by="sampleproject6")]), False)
check("C1 a generic claim is not cleared by a trivial command", _ok(_claim(["generic"]), [_rcpt("true")]), False)

# 15. C7 (adversary panel wf_8b4b380d-fc0): the fleet's everyday green idioms register as claims,
#     and their red counterparts do not.
def _ph(t): return m._matched_phrase(t.lower())[0]
check("C7 cargo's own summary 'test result: ok. 42 passed; 0 failed' is a claim",
      bool(_ph("test result: ok. 42 passed; 0 failed; 0 ignored")), True)
check("C7 '109 tests passed across 4 suites' is a claim", bool(_ph("109 tests passed across 4 suites")), True)
check("C7 '5 tests passed, 2 failed' is NOT a green claim", _ph("5 tests passed, 2 failed"), None)
check("C7 'both halves GREEN' is a claim", bool(_ph("the proof: both halves GREEN at HEAD")), True)
check("C7 'VEC_EXIT=0' is a claim", bool(_ph("merge it: VEC_EXIT=0 on the rebased tree")), True)
check("C7 'VEC_LIB_EXIT=0 API_EXIT=101' (mixed) is NOT a green claim",
      _ph("its log reports VEC_LIB_EXIT=0 API_EXIT=101 (an api suite red)"), None)

# 17. Gate-battery claims (#7862, 2026-09-24): "kernel 5/5 PASS" is a claim about the repo's own
#     check scripts, cleared by re-running those scripts, never by a test re-run, and vice versa.
_KERNEL = ("python3 scripts/check-required-contexts-are-produced.py && "
           "python3 scripts/check-local-gate-parity.py && bash scripts/check-rcc-m8-retired-symbols.sh")
check("G1 'kernel **5/5 PASS**' keeps its gate word in the phrase",
      "kernel" in (_ph("`[3 GATES]` kernel **5/5 PASS**; selected rows PASS") or ""), True)
check("G1 'kernel **5/5 PASS**' is a gates claim",
      m._claim_kind(_ph("`[3 GATES]` kernel **5/5 PASS**")), "gates")
check("G1 a bare '5/5 pass' is still a test claim", m._claim_kind(_ph("unit suite 5/5 pass")), "test")
check("G1 'all gate tests pass' (no ratio) is still a test claim",
      m._claim_kind("all gate tests pass"), "test")
check("G1 receipt kinds: a kernel-gate run is a gates run", m._receipt_kinds({"claimed_cmd": _KERNEL}), {"gates"})
check("G1 receipt kinds: a selftest harness is NOT a gates run",
      "gates" in m._receipt_kinds({"claimed_cmd": "bash scripts/check-x-selftest.sh"}), False)
check("G1 a kernel-gate re-run clears a gates claim", _ok(_claim(["gates"]), [_rcpt(_KERNEL)]), True)
check("G1 a flutter test re-run does NOT clear a gates claim",
      _ok(_claim(["gates"]), [_rcpt("flutter test")]), False)
check("G1 a kernel-gate re-run does NOT clear a test claim", _ok(_claim(["test"]), [_rcpt(_KERNEL)]), False)

# 18. Harness runs (ExampleOrg-deployment #153, 2026-09-24): "Harness `run.sh --all`: 13/13 PASS" is a test
#     claim, and EXECUTING the harness is its re-run. Linting the harness script is not.
_HARNESS = "bash reports/w-aws/rehearsal-harness/run.sh --all"
check("H1 receipt kinds: executing a harness run.sh is a test run", "test" in m._receipt_kinds({"claimed_cmd": _HARNESS}), True)
check("H1 receipt kinds: ./ execution of a harness script is a test run",
      "test" in m._receipt_kinds({"claimed_cmd": "./tools/e2e-harness/run.sh"}), True)
check("H1 receipt kinds: shellcheck of a harness script is NOT a test run",
      "test" in m._receipt_kinds({"claimed_cmd": "shellcheck -S warning reports/w-aws/rehearsal-harness/run.sh"}), False)
check("H1 a harness re-run clears a test claim", _ok(_claim(["test"]), [_rcpt(_HARNESS)]), True)
check("H1 a harness re-run does NOT clear a gates claim", _ok(_claim(["gates"]), [_rcpt(_HARNESS)]), False)

# 18. Gate claims written against a script PATH or as a gate's own verdict line, and dev-gate
#     SKILL verdicts (2026-09-24, #7865/#7868/#7879/#7912/#7923/#7927): each was filed 'test', so
#     the XO's measured re-run of exactly the named gate could never clear it.
_VAL = "bash scripts/p4-mdbook-summary-validator.sh"
check("G2 '`validator.sh` | 6/6 PASS' is a gates claim",
      m._claim_kind(_ph("| `scripts/p4-mdbook-summary-validator.sh` | 6/6 PASS |")), "gates")
check("G2 '`local-gates.tsv` | 5/5 PASS' is a gates claim",
      m._claim_kind(_ph("| kernel rows of `scripts/local-gates.tsv` | 5/5 PASS |")), "gates")
check("G2 a gate script's 'VERDICT=PASS checked=3673' is a gates claim",
      m._claim_kind(_ph("green after: VERDICT=PASS checked=3673 failed=0, rc 0")), "gates")
check("G2 'PLAN-CHECK VERDICT=PASS' is a review claim",
      m._claim_kind(_ph("PLAN-CHECK VERDICT=PASS crit=0 high=0")), "review")
check("G2 a bare harness 'VERDICT=PASS arms_run=36' is still a test claim",
      m._claim_kind(_ph("HN VERDICT=PASS arms_run=36 pass=36")), "test")
check("G2 'unit suite 6/6 pass' is still a test claim", m._claim_kind(_ph("unit suite 6/6 pass")), "test")
check("G2 receipt kinds: a validator run is a gates run", m._receipt_kinds({"claimed_cmd": _VAL}), {"gates"})
check("G2 a validator re-run clears a gates claim", _ok(_claim(["gates"]), [_rcpt(_VAL)]), True)
check("G2 a validator re-run does NOT clear a test claim", _ok(_claim(["test"]), [_rcpt(_VAL)]), False)
check("G2 a skill-verdict-only claim is cleared by a real gate re-run",
      _ok(_claim(["review"]), [_rcpt(_KERNEL)]), True)
check("G2 a skill-verdict-only claim is NOT cleared by `true`", _ok(_claim(["review"]), [_rcpt("true")]), False)

# 19. R1 (escalation tick-xo-777-review-kind-ci-clears, 2026-09-24): a dev-gate SKILL verdict is a
#     'review' claim that CI can never clear. As 'generic' it was cleared by a green rustfmt check,
#     so #7964 (whose test claims were quoted, hence suppressed) needed no re-run at all.
check("R1 'CHECK_GAPS VERDICT=PASS' is a review claim",
      m._claim_kind(_ph("CHECK_GAPS VERDICT=PASS tasks=35 complete=32 partial=0 notstarted=0")), "review")
check("R1 'SECURITY VERDICT=PASS' is a review claim",
      m._claim_kind(_ph("SECURITY VERDICT=PASS scanned=21 detectors_run=2 crit=0")), "review")
check("R1 a review claim is NOT CI-corroborated by a green rustfmt-only rollup",
      m._ci_corroborated(RUSTFMT_ONLY, "review"), False)
check("R1 a review claim is NOT CI-corroborated even by a green test check",
      m._ci_corroborated([{"__typename": "CheckRun", "name": "cargo test", "conclusion": "SUCCESS"}], "review"), False)
check("R1 'ci green' stays generic and CI-corroborated (unchanged)",
      (m._claim_kind(_ph("ci green")), m._ci_corroborated(RUSTFMT_ONLY, "generic")), ("generic", True))
check("R1 review + test: a gates re-run alone does NOT clear it (the test kind is owed)",
      _ok(_claim(["review", "test"]), [_rcpt(_KERNEL)]), False)
check("R1 review + test: a test re-run clears it",
      _ok(_claim(["review", "test"]), [_rcpt("bash scripts/check-x-selftest.sh")]), True)
check("R1 a review claim is NOT cleared by the claimant's own re-run",
      _ok(_claim(["review"], claimant="sampleproject5"), [_rcpt(_KERNEL, by="sampleproject5")]), False)

# 16. C3 (adversary panel wf_8b4b380d-fc0): the decision-log window is 24 h, not "since midnight".
import time as _time
with _tf.TemporaryDirectory() as _d:
    _dp = __import__("pathlib").Path(_d)
    _new = _dp / "orchestrator-2026-09-24.jsonl"; _new.write_text("{}\n")
    _yday = _dp / "orchestrator-2026-09-23.jsonl"; _yday.write_text("{}\n")
    _old = _dp / "orchestrator-2026-09-20.jsonl"; _old.write_text("{}\n")
    _os.utime(_old, (_time.time() - 4 * 86400, _time.time() - 4 * 86400))
    _got = [p.name for p in m._older_claim_logs(_dp, _new, 24)]
check("C3 yesterday's log (touched inside the window) is read too; a 4-day-old one is not",
      _got, ["orchestrator-2026-09-23.jsonl"])

# 17. C0 (adversary panel wf_5be893e7-3c5): a merged plan PR whose results use an idiom no named
#     pattern knows must still owe a re-run. #7922's table ("23/23 ·") and #7952's "**355/355**"
#     parsed to ZERO claims, so the gate reported PASS over two security PRs nobody had re-run.
_now = datetime.now(timezone.utc)
def _mk(num, body):
    return {"number": num, "headRefName": "PR/sshprod-x", "title": "fix", "body": body,
            "mergedAt": _now.isoformat(), "mergeCommit": {"oid": "bb7db524b0000"}, "statusCheckRollup": []}
_tab = "| RED -> GREEN | CFN exposure 21 FAIL -> 23/23 · Azure exposure 26/26 |\n| drill | DRILL PASS |"
check("C0 the #7922 table idiom matches no named claim pattern (the premise of the fallback)",
      m._all_claim_phrases(_tab.lower()), [])
_cl, _ = m._pr_claims_from([_mk(7922, _tab)], _now, 24, include_rx=None)
check("C0 an unparsed verdict still yields ONE claim", len(_cl), 1)
check("C0 that claim is test-kind, so a test re-run is owed", _cl[0]["kinds"] if _cl else None, ["test"])
_cl, _ = m._pr_claims_from([_mk(7952, "the haos-ctl bin target **355/355** (344 + 11)")], _now, 24, include_rx=None)
check("C0 a bold ratio with no pass word yields a claim", len(_cl), 1)
_cl, _ = m._pr_claims_from([_mk(9001, "Docs only: rewords the passphrase and password sections.")], _now, 24, include_rx=None)
check("C0 a body with no verdict token (passphrase/password are not 'pass') yields NO claim", len(_cl), 0)
_cl, _ = m._pr_claims_from([_mk(9002, "## Tests\n`bash scripts/test-x.sh` exit 0")], _now, 24, include_rx=None)
check("C0 'exit 0' alone yields a test-kind claim", [c["kinds"] for c in _cl], [["test"]])
_named = "shellcheck clean; 12 passed, 0 failed"
_cl, _ = m._pr_claims_from([_mk(9003, _named)], _now, 24, include_rx=None)
check("C0 a PR the named patterns DO parse is unchanged (no synthetic claim added)",
      any("unparsed verdict" in c["phrase"] for c in _cl), False)

# 15. K6 (adversary panel wf_16fc904b-e18): a RED-HALF receipt (`--expect red`, the test re-run on
#     the PRE-fix tree) is its own quality. It never discharges a green claim, and its expected
#     non-zero exit is not a negative verdict on one.
check("K6 a measured red receipt whose pre-fix tree failed is 'red'",
      m._receipt_quality(dict(ORC, exit_code=1, expect="red"), 1), "red")
check("K6 a red receipt whose pre-fix tree PASSED is still 'red', never green",
      m._receipt_quality(dict(ORC, exit_code=0, expect="red"), 0), "red")
check("K6 a self red receipt is unusable",
      m._receipt_quality(dict(ORC, exit_code=1, expect="red", independence="self"), 1), "unusable")
check("K6 a hand-typed red receipt is unmeasured",
      m._receipt_quality({"exit_code": 1, "expect": "red"}, 1), "unmeasured")
check("K6 an expect=green row is judged exactly as before",
      m._receipt_quality(dict(ORC, exit_code=0, expect="green"), 0), "green")

# 16. C4 (adversary panel wf_16fc904b-e18): #7956 (G028) merged on PR/g028-..., outside the ^prd-
#     branch allowlist, and the gate silently dropped its claim. A PR whose TITLE cites this plan
#     is admitted despite its branch, and listed; one that cites nothing stays excluded.
import os as _os, re as _re2
def _pr(num, branch, title, body="74 passed, 0 failed"):
    return {"number": num, "headRefName": branch, "title": title, "body": body,
            "mergedAt": _now.isoformat(), "mergeCommit": {"oid": "cc7db524b0000"}, "statusCheckRollup": []}
_prd = _re2.compile("^prd-", _re2.I)
_c4 = [_pr(7956, "PR/g028-csv-formula-neutralisation", "fix(chat,haos-mcp): G028 — neutralise CSV formula cells"),
       _pr(7962, "PR/w-mcp-backend-timeouts", "fix(haos-mcp): bound every outbound call ([S1.3] / G-04)"),
       _pr(7937, "PR/ice-l1-provider", "test(iceberg): install the FIPS provider (ICE-S0 FINDING C)")]
_old = _os.environ.get("NOSTROMO_I7_TITLE_CITE")
_os.environ["NOSTROMO_I7_TITLE_CITE"] = r"\bG0\d{2}[A-Za-z]?\b"
try:
    _cl, _ = m._pr_claims_from(_c4, _now, 24, include_rx=_prd)
    check("C4 the G028 PR on a PR/ branch is ADMITTED by its title cite", [c["label"] for c in _cl], ["PR #7956"])
    check("C4 ...and the admission is listed, never silent",
          [a.split()[0] for a in m._STATS.get("pr_admitted_by_title_cite", [])], ["#7956"])
    check("C4 a peer PR citing G-04 (a different id scheme) stays excluded",
          any(c["label"] == "PR #7962" for c in _cl), False)
    _os.environ["NOSTROMO_I7_TITLE_CITE"] = ""
    m._STATS["pr_admitted_by_title_cite"] = []
    _cl, _ = m._pr_claims_from(_c4, _now, 24, include_rx=_prd)
    check("C4 with no title-cite pattern the branch allowlist alone decides (prior behaviour)", _cl, [])
finally:
    if _old is None:
        _os.environ.pop("NOSTROMO_I7_TITLE_CITE", None)
    else:
        _os.environ["NOSTROMO_I7_TITLE_CITE"] = _old

# 16b. F2 (panelwf813d7b:M7, panelwfbd15fd:M5, panelwf3ad3a2:M7): this plan's own PRs merged on branches
#      `^PR/secfix-` misses (#9289 PR/l6-lake-coi-row-9241, #10572 PR/s2.5-source-map-js-1-2-2). A PR the plan
#      cites in a PR anchor (`(PR: #N)`, or a list `(PR: #N, #M)`) is this plan's; a cite for ANOTHER repo admits
#      nothing here, and a peer PR a step line merely mentions (`from peer #10223`) is not a cite.
_f2plan = pathlib.Path(tempfile.mkdtemp(prefix="cvr-f2-")) / "MASTER_PLAN.md"
_f2plan.write_text("# plan\n- [x] [S9.1] Resume #9289 ✅ (PR: #9289)\n- [x] [S2.5] drop the hold pin ✅ (PR: #10572)\n"
                   "- [x] [S3.4] two halves ✅ (PR: #10082, #10083)\n- [x] [S8.4] docs ✅ (PR: other/repo#10694)\n"
                   "- [x] [S3.6] #409 in tests from peer #10223 ✅ (artifact: /tmp/x)\n")
_f2 = [_pr(9289, "PR/l6-lake-coi-row-9241", "fix: zero-leak #9241"),
       _pr(10223, "PR/peer-iceberg-tests", "peer tests"),   # a step line names it as PEER work: not a cite
       _pr(10572, "PR/s2.5-source-map-js-1-2-2", "deps: source-map-js 1.2.2"),
       _pr(10083, "PR/second-half", "fix: second half"),
       _pr(10694, "PR/dod2-npm-ls-braces-literal", "docs(security): DoD-2"),
       _pr(10014, "PR/secfix-L6-s3.2-log-injection", "fix: log injection"),
       _pr(9999, "PR/peer-programme", "peer work")]
_oldp, _oldt = _os.environ.get("NOSTROMO_MASTER_PLAN"), _os.environ.get("NOSTROMO_I7_TITLE_CITE")
_os.environ["NOSTROMO_MASTER_PLAN"] = str(_f2plan)
_os.environ["NOSTROMO_I7_TITLE_CITE"] = ""
try:
    _cl, _ = m._pr_claims_from(_f2, _now, 24, include_rx=_re2.compile("^PR/secfix-", _re2.I),
                               repo_slug="ExampleOrg/sampleproject")
    check("F2 a PR the plan cites is admitted off the branch allowlist; the allowlist arm still holds",
          sorted(c["label"] for c in _cl), ["PR #10014", "PR #10083", "PR #10572", "PR #9289"])
    _cl, _ = m._pr_claims_from([_pr(10694, "PR/dod2-npm-ls-braces-literal", "docs")], _now, 24,
                               include_rx=_re2.compile("^PR/x-", _re2.I), repo_tag="repo", repo_slug="other/repo")
    check("F2 an `owner/repo#N` cite admits that repo's PR", [c["label"] for c in _cl], ["PR repo#10694"])
    _cl, _ = m._pr_claims_from([_pr(9289, "PR/l6-lake-coi-row-9241", "x")], _now, 24,
                               include_rx=_re2.compile("^PR/x-", _re2.I), repo_tag="repo", repo_slug="other/repo")
    check("F2 a bare cite names the execution repo only, never an also-audit repo", _cl, [])
finally:
    for _k, _v in (("NOSTROMO_MASTER_PLAN", _oldp), ("NOSTROMO_I7_TITLE_CITE", _oldt)):
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v

# 17. "passes" as a NOUN is not a verdict (ExampleOrg-deployment#157, 2026-09-24): a worklog PR saying
#     "Earlier passes ran at b747204" became a blocking test claim. A verb use still counts.
_cl, _ = m._pr_claims_from([_mk(9157, "Anchor rule: re-read at base aaacd84. Earlier passes ran at b747204 and 27f840d.")],
                           _now, 24, include_rx=None)
check("P1 'Earlier passes ran at <sha>' yields NO claim", len(_cl), 0)
_cl, _ = m._pr_claims_from([_mk(9158, "Two passes were run; both passes of the audit agree.")], _now, 24, include_rx=None)
check("P1 'passes were' / 'passes of' yield NO claim", len(_cl), 0)
_cl, _ = m._pr_claims_from([_mk(9159, "The new suite passes on main.")], _now, 24, include_rx=None)
check("P1 a verb use ('the suite passes on main') still yields a test claim", [c["kinds"] for c in _cl], [["test"]])

# 20. K1 (#8008, 2026-09-24): "Ship gates: kernel ×5 PASS" matched no named pattern, so the
#     unparsed-verdict fallback read the prose "promotion passes" as a TEST claim: a docs PR owed a test
#     re-run, while a re-run of the five kernel gates it actually claimed cleared nothing.
_B8008 = ("A dated HTML comment beside the section records this verification, following the file's "
          "convention for promotion passes.\n\n"
          "- `/check-your-plan` PASS (7 anchors, 0 stale; docs-only), `/check-your-work` PASS, "
          "`/check-gaps` PASS 4/4, `/check-security` PASS.\n"
          "- Ship gates: kernel ×5 PASS. `Documentation/verification/check-anchors.py` is **ADVISORY-RED, "
          "inherited**: 257 failures on `origin/main` `fd8da8a74` and on this branch, none in CLAUDE.md.")
check("K1 'kernel ×5 PASS' is a gates claim", m._claim_kind(_ph("Ship gates: kernel ×5 PASS.")), "gates")
check("K1 'gates x3 pass' (ASCII x) is a gates claim", m._claim_kind(_ph("local gates x3 pass")), "gates")
check("K1 '×5' with no gate word is not a gates claim", _ph("the retry ran ×5 and every attempt passes"), None)
# A bare "/check-your-plan PASS" stays NO claim: the XO's decision rows relay it for unmerged plans,
# where no command can re-run a model's review, so matching it would make findings nobody can clear.
check("K1 a bare '`/check-your-plan` PASS' stays no claim", _ph("headless idle after /check-your-plan PASS"), None)
_cl, _ = m._pr_claims_from([_mk(8008, _B8008)], _now, 24, include_rx=None)
check("K1 #8008's body yields ONE gates claim, not the unparsed test fallback",
      _cl[0]["kinds"] if len(_cl) == 1 else _cl, ["gates"])
check("K1 a re-run of the five kernel gates clears #8008's claim", _ok(_claim(["gates"]), [_rcpt(_KERNEL)]), True)
check("K1 a flutter analyze re-run does NOT clear it (it performs no gate)",
      _ok(_claim(["gates"]), [_rcpt("flutter analyze")]), False)

# 18. panel wf_867a5b27-365: an unparsed verdict whose own line quotes the command that produced it
#     ("`jq -c .` gives 13/13", #203) is cleared by an XO re-run of exactly that command. Nothing else
#     changes: a different command, a lane's own re-run, or a verdict line with no quoted command
#     still needs a real test re-run.
_cl, _ = m._pr_claims_from([_mk(203, "- Every `ledger.jsonl` row is valid JSON: `jq -c .` gives 13/13, 7/7 and 5/5.")], _now, 24, include_rx=None)
check("V1 #203's line yields one unparsed test claim carrying its quoted commands",
      [(c["kinds"], c.get("verdict_cmds")) for c in _cl], [(["test"], ["ledger.jsonl", "jq -c ."])])
_v = dict(_cl[0]); _v["ts_dt"] = _T0; _v["refs"] = ["7936"]
check("V1 an XO re-run of the quoted command clears it", _ok(_v, [_rcpt("jq -c .")]), True)
check("V1 an XO re-run of a DIFFERENT command does not", _ok(_v, [_rcpt("jq .")]), False)
check("V1 the lane's own re-run of the quoted command does not", _ok(dict(_v, claimant="ExampleOrg-deployment"), [_rcpt("jq -c .", by="ExampleOrg-deployment")]), False)
_cl2, _ = m._pr_claims_from([_mk(204, "ledger rows 13/13 valid (re-run: scripts/test-x.sh)")], _now, 24, include_rx=None)
_v2 = dict(_cl2[0]); _v2["ts_dt"] = _T0; _v2["refs"] = ["7936"]
check("V1 a verdict line with no quoted command still needs a test re-run", _ok(_v2, [_rcpt("jq -c .")]), False)
check("V1 ... and a test re-run still clears it", _ok(_v2, [_rcpt("bash scripts/test-x.sh")]), True)
# ================================================================================================
# C2 + C3 (adversary panel wf_0139ed28-138). These arms drive the REAL gate as a subprocess against
# a fixture reports dir (decision log + PR list + receipt log), so they also run against another
# copy of the gate with --gate. Every RED arm is a verdict origin/main got wrong.
# ================================================================================================
import json as _json
import subprocess as _sp
import shutil
_HERE = pathlib.Path(__file__).resolve().parent
_WRAPPER = _HERE / "nostromo-rerun-receipt.sh"
_NOW = _dt.datetime.now(_dt.timezone.utc)
_TEST_CMD = "bash scripts/test-census.sh"
_SCRUB = ("NOSTROMO_EXECUTION_REPO", "NOSTROMO_I7_BRANCH_INCLUDE", "NOSTROMO_I7_ALSO_AUDIT",
          "NOSTROMO_I7_TITLE_CITE", "NOSTROMO_I7_PR_JSON", "NOSTROMO_RERUN_LOG", "NOSTROMO_REPORTS_DIR",
          "NOSTROMO_INSTRUMENTS_DIR", "NOSTROMO_CLAIM_WINDOW_H", "NOSTROMO_CLAIM_LOOKBACK_D")


def _ago(**kw):
    return (_NOW - _dt.timedelta(**kw)).isoformat()


def _mpr(num, body, merged, names_cmd=True):
    # K0: a PR claim is discharged only by a re-run of a check the PR names, so fixture bodies
    # name the fixture re-run command unless an arm is testing exactly that rule.
    if names_cmd:
        body = f"{body}\nre-run: {_TEST_CMD}"
    return {"number": num, "headRefName": "prd-lane", "title": f"fix: lane work #{num}", "body": body,
            "mergedAt": merged, "mergeCommit": {"oid": f"{num:04d}abcdef0123"}, "statusCheckRollup": []}


def _receipt(ref, tail="", code=0, by="xo", ts=None, cmd=_TEST_CMD):
    return {"ts": ts or _NOW.isoformat(), "claim_ref": ref, "cmd": cmd, "claimed_cmd": cmd,
            "exit_code": code, "by": by, "independence": "reproduced", "oracle": "same",
            "output_tail": tail, "written_by": "bin/nostromo-rerun-receipt.sh"}


def _gate(prs, receipts, rows=None, waive=None, rule=None):
    """Run the gate on a fixture. waive: [(claim_ref, by, reason)] written THROUGH the wrapper's
    --waive; rule: [[wrapper args...]] written THROUGH the wrapper's --ruling (OD-70/71).
    -> (rc, stdout, findings)."""
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d)
        (rep / "orchestrator-2026-09-24.jsonl").write_text(
            "".join(_json.dumps(r) + "\n" for r in (rows or [{"ts": _NOW.isoformat(), "label": "w1",
                                                              "reasoning_summary": "left alone"}])))
        (rep / "prs.json").write_text(_json.dumps(prs))
        log = rep / "instruments" / "reruns.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(_json.dumps(r) + "\n" for r in receipts))
        env = {k: v for k, v in _os.environ.items() if k not in _SCRUB}
        env.update(NOSTROMO_REPORTS_DIR=str(rep), NOSTROMO_I7_PR_JSON=str(rep / "prs.json"),
                   NOSTROMO_RERUN_LOG=str(log), NOSTROMO_I7_ALSO_AUDIT="0")
        for ref, by, reason in waive or ():
            w = _sp.run(["bash", str(_WRAPPER), "--waive", "--claim-ref", ref, "--by", by,
                         "--reason", reason, "--log", str(log)], capture_output=True, text=True, env=env)
            assert w.returncode == 0, f"wrapper --waive failed: {w.stdout} {w.stderr}"
        for args in rule or ():
            w = _sp.run(["bash", str(_WRAPPER), *args, "--log", str(log)], capture_output=True, text=True, env=env)
            assert w.returncode == 0, f"wrapper --ruling failed: {w.stdout} {w.stderr}"
        r = _sp.run([sys.executable, str(_p)], capture_output=True, text=True, env=env)
        try:
            fnd = _json.loads((rep / "instruments" / "claim-vs-rerun.json").read_text()).get("findings", [])
        except Exception:
            fnd = []
        return r.returncode, r.stdout, fnd


_WHY = "the suite was retired with its crate; nothing remains to re-run for this claim"
# C2 — a claim that ages out of the 24 h window must NOT stop blocking.
_P30 = [_mpr(7501, "cargo test: 74 passed, 0 failed", _ago(hours=30))]
rc, out, fnd = _gate(_P30, [])
check("C2-RED-1 an uncorroborated claim 30 h old still FAILS (rc 1)", rc, 1)
check("C2-RED-1b ...reported as EXPIRED-UNCORROBORATED",
      any("EXPIRED-UNCORROBORATED" in f.get("claim", "") for f in fnd), True)
rc, out, fnd = _gate(_P30, [_receipt("7501", "test result: ok. 74 passed; 0 failed")])
check("C2-GREEN-1 a measured re-run discharges the expired claim (rest: VACUOUS rc 2, not blocking)", rc, 2)
# R548 (floor-claim-vs-rerun-reproduced-receipts): samplecluster #548 made the train pass `--oracle same`, so its
# receipts say `reproduced` where they said `corroborated`. Both words discharge a claim end to end; only
# `self` does not (the control that shows these arms can fail).
_r548 = lambda indep, oracle: dict(_receipt("7501", "test result: ok. 74 passed; 0 failed"),
                                   claimed_by="samplecluster", independence=indep, oracle=oracle)
rc, out, fnd = _gate(_P30, [_r548("reproduced", "same")])
check("R548 a train receipt marked `reproduced` (--oracle same) discharges the claim (rc 2)", rc, 2)
rc, out, fnd = _gate(_P30, [_r548("corroborated", "different")])
check("R548b the pre-#548 word `corroborated` (--oracle different) still discharges it (rc 2)", rc, 2)
rc, out, fnd = _gate(_P30, [_r548("self", "same")])
check("R548-RED the same receipt marked `self` does not (rc 1)", rc, 1)
rc, out, fnd = _gate(_P30, [], waive=[("7501", "xo", _WHY)])
check("C2-WAIVE-1 a waiver written by the wrapper stops the expired claim blocking (rc 2)", rc, 2)
check("C2-WAIVE-1b ...and the waiver is printed on its own WAIVED line", "WAIVED PR #7501" in out, True)
_short = dict(_receipt("7501"), waived=True, reason="not needed", exit_code=None)
rc, out, fnd = _gate(_P30, [_short])
check("C2-WAIVE-RED a waiver whose reason is under 40 chars does not count (rc 1)", rc, 1)
_lane = dict(_receipt("7501", by="w1"), waived=True, reason=_WHY, exit_code=None)
rc, out, fnd = _gate(_P30, [_lane])
check("C2-WAIVE-RED2 with the claimant unknown, only the XO/operator may waive (rc 1)", rc, 1)
_early = dict(_receipt("7501", ts=_ago(hours=40)), waived=True, reason=_WHY, exit_code=None)
rc, out, fnd = _gate(_P30, [_early])
check("C2-WAIVE-RED3 a waiver stamped BEFORE the claim does not cover it (rc 1)", rc, 1)
rc, out, fnd = _gate([_mpr(7502, "cargo test: 74 passed, 0 failed", _ago(days=9))], [])
check("C2-BOUND a 9-day-old claim is past the 7 d look-back (rc 2, nothing scanned forever)", rc, 2)
_row = {"ts": _ago(hours=30), "label": "w3", "pane_id": "p3", "reasoning_summary": "w3 reports tests green"}
rc, out, fnd = _gate([], [], rows=[_row])
check("C2-RED-2 an expired decision-log claim stays a finding too (rc 1)", rc, 1)
rc, out, fnd = _gate([_mpr(7503, "cargo test: 74 passed, 0 failed", _ago(hours=2))], [])
check("C2-CONTROL a live uncorroborated claim still FAILS (rc 1), not marked expired",
      (rc, any("EXPIRED" in f.get("claim", "") for f in fnd)), (1, False))
# The wrapper's own refusals.
with tempfile.TemporaryDirectory() as _d:
    _log = str(pathlib.Path(_d) / "r.jsonl")
    _w = lambda *a: _sp.run(["bash", str(_WRAPPER), "--waive", "--claim-ref", "#7501", "--log", _log, *a],
                            capture_output=True, text=True).returncode
    check("W-WAIVE a waiver with a reason under 40 chars is refused (rc 2)", _w("--by", "xo", "--reason", "short"), 2)
    check("W-WAIVE the claimant cannot waive its own claim (rc 3)",
          _w("--by", "w1", "--claimed-by", "w1", "--reason", _WHY), 3)
    check("W-WAIVE --waive with a command is refused (rc 2)", _w("--by", "xo", "--reason", _WHY, "--", "true"), 2)
    check("W-WAIVE a valid waiver is written (rc 0)", _w("--by", "xo", "--reason", _WHY), 0)
    _rows = [_json.loads(x) for x in pathlib.Path(_log).read_text().splitlines() if x.strip()]
    check("W-WAIVE exactly one row, waived:true, no exit code, written_by the wrapper",
          [(r.get("waived"), r.get("exit_code"), r.get("written_by")) for r in _rows],
          [(True, None, "bin/nostromo-rerun-receipt.sh")])


# panel35f5:C4 — the NEWEST covering waiver is the one reported, so a void waiver can be replaced.
_OLDW = "OLD-VOID waiver reason, written first and later declared void by the XO itself"
_NEWW = "NEW waiver reason, written second, citing the re-run that replaced the void one"
rc, out, fnd = _gate(_P30, [], waive=[("7501", "xo", _OLDW), ("7501", "xo", _NEWW)])
check("C4-35f5 the newest of two waivers is the one printed", ("NEW waiver reason" in out, "OLD-VOID" in out), (True, False))

# panel41f9:C5 — a waiver over a claim whose measured re-run FAILED is labelled REFUTED.
_neg = _receipt("7501", "error: 3 failed", code=1, ts=_ago(hours=2))
rc, out, fnd = _gate(_P30, [_neg], waive=[("7501", "xo", _WHY)])
check("C5-REFUTED-RED a waiver over a failed re-run prints WAIVED-REFUTED", "WAIVED-REFUTED PR #7501" in out, True)
check("C5-REFUTED-RED2 ...and the verdict counts it", "1 refuted" in out.lower(), True)
rc, out, fnd = _gate(_P30, [], waive=[("7501", "xo", _WHY)])
check("C5-REFUTED-GREEN a waiver with no failed re-run is a plain WAIVED line", ("WAIVED PR #7501" in out, "REFUTED" in out), (True, False))
# tick1417:pr7947-rerun-refused-cmd-not-named — a re-run killed by a signal (exit 143) measured nothing,
# so it must not refute the claim; a real failure (exit 1) still does.
_kill = _receipt("7501", "Terminated", code=143, ts=_ago(hours=2))
rc, out, fnd = _gate(_P30, [_kill], waive=[("7501", "xo", _WHY)])
check("KILLED-GREEN a SIGTERM-killed re-run does not refute (plain WAIVED line)", ("WAIVED PR #7501" in out, "REFUTED" in out), (True, False))
rc, out, fnd = _gate(_P30, [_kill])
check("KILLED-GREEN2 unwaived, a killed re-run discharges nothing (rc 1) and is listed as a killed run", (rc, "killed run (exit 143)" in out), (1, True))
_neg2 = _receipt("7501", "error: 3 failed", code=1, ts=_ago(hours=2))
rc, out, fnd = _gate(_P30, [_neg2], waive=[("7501", "xo", _WHY)])
check("KILLED-RED a real failure (exit 1) still refutes", "WAIVED-REFUTED PR #7501" in out, True)

# OD-61 — a receipt pinned with claim_ts (wrapper --claim-ts) clears only the claim made at that time.
# Without it a lane-label ref, shared by every tick's row for that lane, cleared all of them at once.
_rA = {"ts": _ago(hours=30), "label": "w3", "pane_id": "p3", "reasoning_summary": "w3 reports tests green"}
_rB = {"ts": _ago(hours=29), "label": "w3", "pane_id": "p3", "reasoning_summary": "w3 again reports tests green"}
rc, out, fnd = _gate([], [_receipt("w3")], rows=[_rA, _rB])
check("PIN-CONTROL an unpinned lane-label receipt clears both claims (rest, rc 2)", rc, 2)
_pinA = dict(_receipt("w3"), claim_ts=_rA["ts"])
rc, out, fnd = _gate([], [_pinA], rows=[_rA, _rB])
check("PIN-RED a receipt pinned to one claim leaves the other a finding (rc 1, 1 finding)", (rc, len(fnd)), (1, 1))
check("PIN-RED2 ...and the finding left is the claim it was not pinned to",
      "again" in (fnd[0].get("claim", "") if fnd else ""), True)
_pinB = dict(_receipt("w3"), claim_ts=_rB["ts"])
rc, out, fnd = _gate([], [_pinA, _pinB], rows=[_rA, _rB])
check("PIN-GREEN one pinned receipt per claim clears both (rest, rc 2)", rc, 2)
_pinX = dict(_receipt("w3"), claim_ts="2026-01-01T00:00:00+00:00")
rc, out, fnd = _gate([], [_pinX], rows=[_rA, _rB])
check("PIN-NONE a receipt pinned to a time no claim has clears nothing (rc 1, 2 findings)", (rc, len(fnd)), (1, 2))
_pinW = dict(_receipt("w3"), waived=True, reason=_WHY, exit_code=None, claim_ts=_rA["ts"])
rc, out, fnd = _gate([], [_pinW], rows=[_rA, _rB])
check("PIN-WAIVE a pinned waiver covers only its own claim (rc 1, 1 finding)", (rc, len(fnd)), (1, 1))
# OD-64 / panel3ced:C0 — a later --withdraw-waiver row voids an earlier waiver on the same ref.
_WV = dict(_receipt("7501", ts=_ago(hours=3)), waived=True, reason=_WHY, exit_code=None)
_WD = {"ts": _ago(hours=1), "claim_ref": "7501", "withdraws_waivers": True, "reason": _WHY, "by": "xo",
       "exit_code": None, "written_by": "bin/nostromo-rerun-receipt.sh"}
rc, out, fnd = _gate(_P30, [_WV])
check("WDRAW-CONTROL the waiver alone clears the claim (rest, rc 2)", rc, 2)
rc, out, fnd = _gate(_P30, [_WV, _WD])
check("WDRAW-RED a later withdrawal voids it: the claim is a finding again (rc 1)", rc, 1)
check("WDRAW-RED2 ...and the withdrawal is printed on its own WITHDRAWN line", "WITHDRAWN waiver" in out, True)
_WD_early = dict(_WD, ts=_ago(hours=5))
rc, out, fnd = _gate(_P30, [_WD_early, _WV])
check("WDRAW-ORDER a withdrawal written BEFORE the waiver does not void it (rc 2)", rc, 2)
_WD_typed = {k: v for k, v in _WD.items() if k != "written_by"}
rc, out, fnd = _gate(_P30, [_WV, _WD_typed])
check("WDRAW-TYPED a hand-typed withdrawal does not count either way (rc 2)", rc, 2)
rc, out, fnd = _gate(_P30, [_WV, _WD, _receipt("7501", "test result: ok. 74 passed; 0 failed")])
check("WDRAW-RERUN after a withdrawal, a measured re-run still discharges the claim (rc 2)", rc, 2)
with tempfile.TemporaryDirectory() as _d:
    _log = pathlib.Path(_d) / "r.jsonl"
    _wd = lambda *a: _sp.run(["bash", str(_WRAPPER), "--withdraw-waiver", "--claim-ref", "7501", "--by", "xo",
                              "--log", str(_log), *a], capture_output=True, text=True).returncode
    check("WDRAW-W a short reason is refused (rc 2)", _wd("--reason", "short"), 2)
    check("WDRAW-W2 a valid withdrawal is written (rc 0)", _wd("--reason", _WHY), 0)
    check("WDRAW-W3 ...as a withdraws_waivers row by the wrapper",
          (_json.loads(_log.read_text().splitlines()[-1]).get("withdraws_waivers"),
           _json.loads(_log.read_text().splitlines()[-1]).get("written_by")),
          (True, "bin/nostromo-rerun-receipt.sh"))

# The wrapper accepts a claimed PIPELINE run as a shell -c script (Phase 0 option A review re-runs),
# and still refuses a claimed command that only sits inside a quoted string (panel5771:C2).
with tempfile.TemporaryDirectory() as _d:
    _sp.run(["git", "init", "-q", _d], check=True)
    _log = pathlib.Path(_d) / "r.jsonl"
    (pathlib.Path(_d) / "v.txt").write_text("X VERDICT=PASS\n")
    _pipe = "set -o pipefail; cat v.txt | grep 'X VERDICT=PASS'"
    def _run(script):
        return _sp.run(["bash", str(_WRAPPER), "--claim-ref", "7501", "--by", "xo", "--claimed-by", "lane",
                        "--claimed-cmd", _pipe, "--tree", _d, "--log", str(_log), "--", "bash", "-c", script],
                       capture_output=True, text=True).returncode
    check("PIPE-WORDS a claimed pipeline run as the bash -c script is accepted and passes (rc 0)", _run(_pipe), 0)
    check("PIPE-WORDS-RED the same pipeline only inside a quoted echo is still refused (rc 2)",
          _run("echo \"" + _pipe + "\""), 2)

# OD-61 — a read of GitHub's own CI record (bin/nostromo-main-ci-at.py, `gh pr checks`) corroborates a
# claim ABOUT ci ("main CI green") and nothing else.
_CIA = "python3 bin/nostromo-main-ci-at.py ExampleOrg/sampleproject 2026-09-25T17:18:49Z"
_rci = {"ts": _ago(hours=30), "label": "w3", "pane_id": "p3", "reasoning_summary": "no dispatch; main CI green"}
rc, out, fnd = _gate([], [dict(_receipt("w3", cmd=_CIA), claim_ts=_rci["ts"])], rows=[_rci])
check("CIKIND-GREEN a main-CI record read clears a 'main CI green' row (rest, rc 2)", rc, 2)
rc, out, fnd = _gate([], [dict(_receipt("w3", cmd="true"), claim_ts=_rci["ts"])], rows=[_rci])
check("CIKIND-RED `true` still clears nothing (rc 1)", rc, 1)
rc, out, fnd = _gate([], [dict(_receipt("w3", cmd=_CIA), claim_ts=_rA["ts"])], rows=[_rA])
check("CIKIND-RED2 a CI record read does NOT clear a tests-green claim (rc 1)", rc, 1)
with tempfile.TemporaryDirectory() as _d:
    _log = pathlib.Path(_d) / "r.jsonl"
    _w = lambda ts: _sp.run(["bash", str(_WRAPPER), "--waive", "--claim-ref", "w3", "--by", "xo", "--reason", _WHY,
                             "--claim-ts", ts, "--log", str(_log)], capture_output=True, text=True).returncode
    check("PIN-W a malformed --claim-ts is refused (rc 2)", _w("yesterday"), 2)
    check("PIN-W2 a valid --claim-ts is accepted (rc 0)", _w(_rA["ts"]), 0)
    check("PIN-W3 ...and the row records it as claim_ts",
          _json.loads(_log.read_text().splitlines()[-1]).get("claim_ts"), _rA["ts"])

# part (c), panel41f9:C9 — an XO artifact-read of an evidence-only PR, written by the wrapper.
_ART = dict(_receipt("7501"), artifact_read=True, evidence_only=True, exit_code=None, pr="7501",
            merge_commit="7501abcdef0123", artifacts=[{"path": "reports/x.txt", "sha256": "0" * 64, "bytes": 3}],
            reason="the XO read the committed run log and it shows the stated exit 0 for every arm")
rc, out, fnd = _gate(_P30, [_ART])
check("PARTC-GREEN an artifact-read covers an evidence-only claim (rest, rc 2)", rc, 2)
check("PARTC-GREEN2 ...and is printed on its own ARTIFACT-READ line", "ARTIFACT-READ PR #7501" in out, True)
rc, out, fnd = _gate(_P30, [dict(_ART, evidence_only=False)])
check("PARTC-RED an artifact-read not marked evidence-only does not count (rc 1)", rc, 1)
rc, out, fnd = _gate(_P30, [dict(_ART, artifacts=[])])
check("PARTC-RED2 an artifact-read that read no file does not count (rc 1)", rc, 1)
rc, out, fnd = _gate(_P30, [dict(_ART, by="w1")])
check("PARTC-RED3 with the claimant unknown, a lane's artifact-read does not count (rc 1)", rc, 1)

# The wrapper's artifact-read mode and the pipefail guard (paneld31b:K2).
with tempfile.TemporaryDirectory() as _d:
    _d = pathlib.Path(_d)
    _repo = _d / "repo"
    _repo.mkdir()
    _g = lambda *a: _sp.run(["git", "-C", str(_repo), *a], capture_output=True, text=True)
    _g("init", "-q"); _g("config", "user.email", "t@t"); _g("config", "user.name", "t")
    (_repo / "reports").mkdir(); (_repo / "reports" / "run.txt").write_text("arm1 exit 0\n")
    (_repo / "src.sh").write_text("echo hi\n")
    _g("add", "-A"); _g("commit", "-qm", "c")
    _oid = _g("rev-parse", "HEAD").stdout.strip()
    _log = str(_d / "r.jsonl")
    def _ar(files, *extra, state="MERGED"):
        pj = _d / "pr.json"
        pj.write_text(_json.dumps({"state": state, "mergeCommit": {"oid": _oid},
                                   "files": [{"path": f} for f in files]}))
        env = dict(_os.environ, NOSTROMO_ARTIFACT_PR_JSON=str(pj))
        return _sp.run(["bash", str(_WRAPPER), "--artifact-read", "--claim-ref", "#7501", "--by", "xo",
                        "--pr", "7501", "--tree", str(_repo), "--log", _log, *extra],
                       capture_output=True, text=True, env=env).returncode
    _R = ("--reason", _WHY)
    check("W-ART a code-changing PR is refused (rc 2)", _ar(["reports/run.txt", "src.sh"], "--artifact", "reports/run.txt", *_R), 2)
    check("W-ART an open PR is refused (rc 2)", _ar(["reports/run.txt"], "--artifact", "reports/run.txt", *_R, state="OPEN"), 2)
    check("W-ART an artifact outside the PR's files is refused (rc 2)", _ar(["reports/run.txt"], "--artifact", "src.sh", *_R), 2)
    check("W-ART a short reason is refused (rc 2)", _ar(["reports/run.txt"], "--artifact", "reports/run.txt", "--reason", "short"), 2)
    check("W-ART a valid evidence-only read is written (rc 0)", _ar(["reports/run.txt"], "--artifact", "reports/run.txt", *_R), 0)
    _rows = [_json.loads(x) for x in pathlib.Path(_log).read_text().splitlines() if x.strip()]
    import hashlib as _h
    check("W-ART one row: artifact_read, evidence_only, the file's real sha256",
          [(r.get("artifact_read"), r.get("evidence_only"), r["artifacts"][0]["sha256"]) for r in _rows],
          [(True, True, _h.sha256(b"arm1 exit 0\n").hexdigest())])
    _pf = lambda script: _sp.run(["bash", str(_WRAPPER), "--claim-ref", "#1", "--by", "xo", "--claimed-cmd", "false",
                                  "--log", _log, "--", "bash", "-c", script], capture_output=True, text=True).returncode
    check("W-K2-RED a pipe inside bash -c without pipefail is refused (rc 2)", _pf("false | tail -1"), 2)
    check("W-K2-GREEN with pipefail it runs and records the check's own failure (rc 1)",
          _pf("set -o pipefail; false | tail -1"), 1)
    check("W-K2-GREEN2 '||' is not a pipe (rc 1 from false, not a refusal)", _pf("false || false"), 1)
    # panel8547:C4 — every shell form is checked, not only `bash -c <script>`.
    _pfa = lambda *argv: _sp.run(["bash", str(_WRAPPER), "--claim-ref", "#1", "--by", "xo", "--claimed-cmd", "false",
                                  "--log", _log, "--", *argv], capture_output=True, text=True).returncode
    check("W-C4-RED1 'bash -ec' with a pipe and no pipefail is refused (rc 2)", _pfa("bash", "-ec", "false | tail -1"), 2)
    check("W-C4-RED2 'bash -lc' with a pipe and no pipefail is refused (rc 2)", _pfa("bash", "-lc", "false | tail -1"), 2)
    check("W-C4-RED3 'env bash -c' with a pipe and no pipefail is refused (rc 2)", _pfa("env", "bash", "-c", "false | tail -1"), 2)
    check("W-C4-RED4 '/usr/bin/env sh -c' is refused (rc 2)", _pfa("/usr/bin/env", "sh", "-c", "false | tail -1"), 2)
    check("W-C4-RED5 the word pipefail in an echo does not count (rc 2)",
          _pfa("bash", "-c", "echo pipefail; false | tail -1"), 2)
    check("W-C4-GREEN1 'bash -ec' with 'set -o pipefail' runs and records the failure (rc 1)",
          _pfa("bash", "-ec", "set -o pipefail; false | tail -1"), 1)
    check("W-C4-GREEN2 'set -euo pipefail' counts (rc 1)", _pfa("bash", "-c", "set -euo pipefail; false | tail -1"), 1)
    check("W-C4-GREEN3 'bash -o pipefail -c' counts (rc 1)", _pfa("bash", "-o", "pipefail", "-c", "false | tail -1"), 1)
    check("W-C4-GREEN4 a shell with no pipe is not refused (rc 1 from false)", _pfa("bash", "-ec", "false"), 1)


# C3 — a re-run whose output contradicts the claim's own count is not corroboration.
_P209 = [_mpr(7601, "Gate: census 22/22", _ago(hours=1))]
rc, out, fnd = _gate(_P209, [_receipt("7601", "== 21/21 passed == VERDICT=PASS")])
check("C3-RED-1 claim 'census 22/22' + re-run printing 21/21 passed (exit 0) still FAILS (rc 1)", rc, 1)
check("C3-RED-1b ...and the receipt is reported as COUNT-MISMATCH", "COUNT-MISMATCH PR #7601" in out, True)
rc, out, fnd = _gate(_P209, [_receipt("7601", "== 22/22 passed == VERDICT=PASS")])
check("C3-GREEN-1 the same claim + a re-run printing 22/22 passes (rc 0)", rc, 0)
rc, out, fnd = _gate(_P209, [_receipt("7601", "done, VERDICT=PASS")])
check("C3-GREEN-2 a re-run whose tail states no count is judged as before (rc 0)", rc, 0)
# C2 look-back over REST (never GraphQL): pagination stops once a page's last PR was updated before
# the look-back start, only PRs merged in [look-back start, live-window start) are kept, and a page
# cap reached first is reported as truncation. Driven with a stubbed `gh api`.
if hasattr(m, "_fetch_prs_rest"):
    _since, _until = _NOW - _dt.timedelta(days=7), _NOW - _dt.timedelta(hours=24)
    def _rest_pr(num, merged_h, updated_h):
        return {"number": num, "title": f"t{num}", "body": "74 passed", "head": {"ref": "prd-x", "sha": f"{num}abc"},
                "merged_at": (_NOW - _dt.timedelta(hours=merged_h)).isoformat() if merged_h is not None else None,
                "merge_commit_sha": f"{num}def", "updated_at": (_NOW - _dt.timedelta(hours=updated_h)).isoformat()}
    _pages = {1: [_rest_pr(1, 2, 1), _rest_pr(2, 30, 29), _rest_pr(3, None, 40)], 2: [_rest_pr(4, 120, 110), _rest_pr(5, 200, 190)]}
    _calls = []
    _real = m._gh_api_json
    def _fake(path, timeout=60):
        _calls.append(path)
        page = int(path.rsplit("page=", 1)[1])
        return _pages.get(page, []), None
    m._gh_api_json = _fake
    try:
        _got, _err = m._fetch_prs_rest("o/r", _since, _until)
        check("C2-REST keeps only PRs merged inside the look-back, outside the live window",
              sorted(p["number"] for p in _got), [2, 4])
        check("C2-REST stops paging once a page ends before the look-back start", len(_calls), 2)
        check("C2-REST rows carry no CI rollup (so a live-window-only field is never faked)",
              any("statusCheckRollup" in p for p in _got), False)
        m._gh_api_json = lambda path, timeout=60: ([_rest_pr(9, 30, 1)] * 100, None)
        _got, _err = m._fetch_prs_rest("o/r", _since, _until)
        check("C2-REST a page cap reached before the look-back start is reported as TRUNCATED",
              bool(_err and "TRUNCATED" in _err), True)
        # _late_ci_ok: a look-back claim's CI read over REST, kind-aware like a live claim.
        _ci = {"check-runs": {"check_runs": [{"name": "Rustfmt", "conclusion": "success"}]},
               "status": {"statuses": []}}
        m._gh_api_json = lambda path, timeout=60: (_ci["check-runs" if "check-runs" in path else "status"], None)
        _c = {"rollup_unknown": True, "repo": "o/r", "number": 2, "head_sha": "2abc",
              "phrases": ["74 passed"], "phrase": "74 passed"}
        _saved_fx = _os.environ.pop("NOSTROMO_I7_PR_JSON", None)
        import tempfile as _tf
        _rc_dir = pathlib.Path(_tf.mkdtemp(prefix="cvr-restcache-"))
        _saved_rest = m._REST
        def _fresh_guard(**kw):
            # A hermetic guard per case: its own cache file, no `gh api rate_limit` read.
            kw.setdefault("cache_path", _rc_dir / f"c{len(list(_rc_dir.iterdir()))}.json")
            kw.setdefault("quota_reader", lambda: None)
            m._REST = m.lib.RestGuard(**kw)
            return m._REST
        _fresh_guard()
        check("C2-REST-CI a rustfmt-only CI does NOT corroborate a test claim", m._late_ci_ok(_c), False)
        _ci["check-runs"]["check_runs"].append({"name": "cargo test (backend)", "conclusion": "success"})
        _fresh_guard()
        check("C2-REST-CI a green test check run DOES corroborate it", m._late_ci_ok(_c), True)
        _fresh_guard()
        m._gh_api_json = lambda path, timeout=60: (None, "gh api exited 1: rate limited")
        check("C2-REST-CI unreadable CI is not corroboration (None, fail closed)", m._late_ci_ok(_c), None)

        # REST-CACHE / REST-GUARD (backlog floor-instruments-burn-github-rest-quota, 2026-11-04): the
        # floor re-read every look-back PR's CI on every run (~770 REST calls a run). Pin the cache
        # (a settled rollup is read once, then never again) and the guard (refused calls are UNREAD).
        _ci_calls = []
        def _ci_fake(path, timeout=60):
            _ci_calls.append(path)
            return _ci["check-runs" if "check-runs" in path else "status"], None
        m._gh_api_json = _ci_fake
        _g1 = _fresh_guard()
        _c3 = dict(_c, head_sha="3abc")
        check("REST-CACHE first read of a settled rollup corroborates", m._late_ci_ok(_c3), True)
        check("REST-CACHE first read costs the two CI calls", len(_ci_calls), 2)
        check("REST-CACHE a repeat read in the same run costs NO call", (m._late_ci_ok(_c3), len(_ci_calls)), (True, 2))
        _g1.save()
        _g2 = _fresh_guard(cache_path=_g1.cache_path)
        check("REST-CACHE the next run reads the cache file, not the network",
              (m._late_ci_ok(_c3), len(_ci_calls), _g2.hits), (True, 2, 1))
        # The cached rollup is re-judged per claim kind: a claim kind the CI did not run stays uncorroborated.
        check("REST-CACHE a cached rollup is still judged per claim kind",
              m._late_ci_ok(dict(_c3, phrases=["clippy clean"], phrase="clippy clean")),
              m._ci_corroborated(_g2.get("ci:o/r:3abc"), m._claim_kind("clippy clean")))
        # An unread rollup is never cached: a later run reads it again.
        _fresh_guard()
        m._gh_api_json = lambda path, timeout=60: (None, "gh api exited 1: rate limited")
        m._late_ci_ok(dict(_c, head_sha="4abc"))
        check("REST-CACHE an unread rollup is not cached", m._REST.get("ci:o/r:4abc"), None)
        # A rollup with a check still running is not cached (its verdict can still change).
        m._gh_api_json = lambda path, timeout=60: (
            {"check_runs": [{"name": "cargo test", "status": "in_progress", "conclusion": None}]}
            if "check-runs" in path else {"statuses": []}, None)
        _fresh_guard()
        m._late_ci_ok(dict(_c, head_sha="5abc"))
        check("REST-CACHE a rollup with a check still running is not cached", m._REST.get("ci:o/r:5abc"), None)
        m._gh_api_json = _real   # the real wrapper, so the guard sits in front of the (stubbed) subprocess
        _saved_sp = m.subprocess.run
        _sp_calls = []
        def _sp_fake(argv, **kw):
            _sp_calls.append(argv)
            raise AssertionError("the REST guard let a call through")
        m.subprocess.run = _sp_fake
        try:
            _gb = _fresh_guard(budget=0)
            _c6 = dict(_c, head_sha="6abc")
            check("REST-GUARD a spent per-run budget makes no call and is UNREAD (None)",
                  (m._late_ci_ok(_c6), len(_sp_calls)), (None, 0))
            check("REST-GUARD the refused claim is marked CI-unread", _c6.get("_ci_unread"), m.REST_SKIPPED)
            check("REST-GUARD the refusal is counted with its reason",
                  (_gb.skipped >= 1, any("budget" in k for k in _gb.skip_reasons)), (True, True))
            _gq = _fresh_guard(reserve=1500, quota_reader=lambda: 1200)
            check("REST-GUARD core quota under the reserve makes no call",
                  (m._late_ci_ok(dict(_c, head_sha="7abc")), len(_sp_calls)), (None, 0))
            check("REST-GUARD the note names the quota reason",
                  "reserve 1500" in _gq.note(), True)
        finally:
            m.subprocess.run = _saved_sp
        _ga = m.lib.RestGuard(budget=2, reserve=100, cache_path=_rc_dir / "a.json", quota_reader=lambda: 103)
        check("REST-GUARD allow() counts calls against the quota left above the reserve",
              [_ga.allow(), _ga.allow(), _ga.allow()], [True, True, False])
        _ge = m.lib.RestGuard(cache_path=_rc_dir / "e.json", quota_reader=lambda: None)
        _ge.put("k-exp", 1, ttl_s=-1)
        _ge.put("k-keep", 2)
        _ge.save()
        _ge2 = m.lib.RestGuard(cache_path=_rc_dir / "e.json", quota_reader=lambda: None)
        check("REST-CACHE an expired entry is not returned and a kept one survives save()",
              (_ge2.get("k-exp"), _ge2.get("k-keep")), (None, 2))
        m._REST = _saved_rest
        if _saved_fx is not None:
            _os.environ["NOSTROMO_I7_PR_JSON"] = _saved_fx
    finally:
        m._gh_api_json = _real
else:
    failures.append("  FAIL C2-REST: the gate has no _fetch_prs_rest (pre-C2 gate)")

if hasattr(m, "_pass_counts"):
    check("C3 counts: 'test result: ok. 42 passed; 0 failed'", m._pass_counts("test result: ok. 42 passed; 0 failed"), {42})
    check("C3 counts: a date or path is not a ratio", m._pass_counts("see 2026/09/24 and a/b/1/2/3"), set())
    check("C3 counts: 'census 22/22' and '5 tests passed'", m._pass_counts("census 22/22; 5 tests passed"), {22, 5})
    check("I7 parser: a number ending one line and PASS starting the next is not a count", m._pass_counts("runner exit 1 => lane exit 1\n  PASS  next arm"), set())
    check("I7 parser: '8 arms passed' on one line still counts", m._pass_counts("8 arms passed"), {8})
else:
    failures.append("  FAIL C3 counts: the gate has no _pass_counts (pre-C3 gate)")
if hasattr(m, "RX_UNPARSED_VERDICT"):
    check("I7 parser: a CIDR is not an unparsed verdict", m.RX_UNPARSED_VERDICT.findall("address (`169.254/16`, 192.0.2.47/8)"), [])
    check("I7 parser: a real ratio is still an unparsed verdict", m.RX_UNPARSED_VERDICT.findall("suite 23/23 ok"), ["23/23"])

# ================================================================================================
# C2 (adversary panel wfda50): a re-run must cover the CODE the PR changed. The XO's receipt for
# sampleproject #8029 re-ran `cargo test` in tools/haos-ctl while the PR's main change was in
# tools/haos-cluster-config-installer; the claim still cleared. These arms build a throwaway repo
# with two crates and a merge commit, and drive the real _discharge against it.
# ================================================================================================
if hasattr(m, "_pr_code_roots"):
    with tempfile.TemporaryDirectory() as _gd:
        def _g(*a):
            return _sp.run(["git", "-C", _gd, *a], capture_output=True, text=True, check=True).stdout.strip()
        _g("init", "-q"); _g("config", "user.email", "t@t"); _g("config", "user.name", "t")
        for _f, _b in (("tools/a/Cargo.toml", "[package]"), ("tools/a/src/lib.rs", "1"),
                       ("tools/b/Cargo.toml", "[package]"), ("tools/b/src/main.rs", "1"),
                       ("docs/x.md", "d")):
            (pathlib.Path(_gd) / _f).parent.mkdir(parents=True, exist_ok=True)
            (pathlib.Path(_gd) / _f).write_text(_b)
        _g("add", "-A"); _g("commit", "-qm", "base")
        (pathlib.Path(_gd) / "tools/b/src/main.rs").write_text("2")
        (pathlib.Path(_gd) / "tools/b/tests").mkdir()
        (pathlib.Path(_gd) / "tools/b/tests/it.rs").write_text("t")
        (pathlib.Path(_gd) / "docs/x.md").write_text("e")
        _g("add", "-A"); _g("commit", "-qm", "change crate b")
        _sha_b = _g("rev-parse", "HEAD")
        (pathlib.Path(_gd) / "tools/a/src/lib.rs").write_text("3")
        (pathlib.Path(_gd) / "tools/b/src/main.rs").write_text("3")
        _g("add", "-A"); _g("commit", "-qm", "change both")
        _sha_ab = _g("rev-parse", "HEAD")
        (pathlib.Path(_gd) / "docs/x.md").write_text("f")
        _g("add", "-A"); _g("commit", "-qm", "docs only")
        _sha_d = _g("rev-parse", "HEAD")
        _saved_dirs = m._REPO_DIRS
        m._REPO_DIRS = {"fx/repo": _gd}
        try:
            def _cc(sha):
                return {"label": "PR #8029", "refs": ["8029", sha], "ts_dt": _T0, "claimant": None,
                        "phrase": "36/36 pass", "text": "x", "count_text": "x via cargo test",
                        "kinds": ["test"], "number": 8029,
                        "repo": "fx/repo"}
            def _rp(prefix=..., clone=None):
                r = _rcpt("cargo test", ref="8029")
                r["raw"] = dict(r["raw"])
                if prefix is not ...:
                    r["raw"]["tree_prefix"] = prefix
                if clone is not None:
                    r["raw"]["clone"] = clone
                return r
            check("C2-COV roots: the PR's code roots are its changed crates, docs excluded",
                  m._pr_code_roots(_cc(_sha_b)), {"tools/b"})
            check("C2-COV roots: a docs-only PR has no code roots", m._pr_code_roots(_cc(_sha_d)), set())
            check("C2-COV-RED a re-run in ANOTHER crate does not clear the PR's claim",
                  _ok(_cc(_sha_b), [_rp("tools/a")]), False)
            check("C2-COV-GREEN a re-run in the changed crate clears it", _ok(_cc(_sha_b), [_rp("tools/b")]), True)
            check("C2-COV-GREEN a re-run at the repo root covers every crate", _ok(_cc(_sha_b), [_rp("")]), True)
            check("C2-COV-RED a two-crate PR with only one crate re-run is not cleared",
                  _ok(_cc(_sha_ab), [_rp("tools/b")]), False)
            check("C2-COV-GREEN ...and is cleared once both crates are re-run",
                  _ok(_cc(_sha_ab), [_rp("tools/a"), _rp("tools/b")]), True)
            check("C2-COV-RED a legacy receipt's tree is derived from its existing clone path",
                  _ok(_cc(_sha_b), [_rp(clone=str(pathlib.Path(_gd) / "tools/a"))]), False)
            _n0 = m._COV_STATS["coverage_unknown"]
            check("C2-COV legacy receipt with no tree on disk keeps the old behaviour",
                  _ok(_cc(_sha_b), [_rp(clone="/nonexistent/c2-fixture")]), True)
            check("C2-COV ...and is counted as coverage-unknown", m._COV_STATS["coverage_unknown"], _n0 + 1)
            check("C2-COV a docs-only PR needs no crate coverage", _ok(_cc(_sha_d), [_rp("tools/a")]), True)
            _ur = []
            m._discharge(_cc(_sha_b), [_rp("tools/a")], set(), [], None, _ur)
            check("C2-COV an uncovered receipt is reported with the root it missed",
                  bool(_ur) and _ur[0]["roots"] == ["tools/b"] and _ur[0]["tree"] == "tools/a", True)
        finally:
            m._REPO_DIRS = _saved_dirs
    # The wrapper records the tree's repo-relative directory.
    with tempfile.TemporaryDirectory() as _wd:
        _sp.run(["git", "-C", _wd, "init", "-q"], check=True)
        (pathlib.Path(_wd) / "sub/dir").mkdir(parents=True)
        _lg = pathlib.Path(_wd) / "log.jsonl"
        _w = _sp.run(["bash", str(_WRAPPER), "--claim-ref", "9", "--by", "xo", "--claimed-cmd", "true",
                      "--tree", str(pathlib.Path(_wd) / "sub/dir"), "--log", str(_lg), "--", "true"],
                     capture_output=True, text=True)
        _row = _json.loads(_lg.read_text().splitlines()[-1]) if _lg.exists() else {}
        check("C2-COV the receipt wrapper records tree_prefix", _row.get("tree_prefix"), "sub/dir")
else:
    failures.append("  FAIL C2-COV: the gate has no _pr_code_roots (pre-panelwfda50:C2 gate)")



# K0 (adversary panel wf_3da23902-b94): a PR claim is discharged only by a re-run of a check the
# PR itself names. #264 never mentioned test-entra-attach.sh and a re-run of it discharged #264.
check("K0 named: the script's file name in the body counts",
      m._cmd_named_in("bash scripts/test-entra-attach.sh", "ran ./scripts/test-entra-attach.sh: 20 arms"), True)
check("K0 named: a different script does not",
      m._cmd_named_in("bash scripts/test-entra-attach.sh", "test-ga-dryrun.sh VERDICT=PASS"), False)
check("K0 named: a whole command in the body counts", m._cmd_named_in("cargo test -p foo", "cargo test -p foo: 12 passed"), True)
check("K0 named: a bare command word is not enough", m._cmd_named_in("cargo test -p foo", "12 tests passed"), False)
check("K0 named: an empty claimed_cmd never counts", m._cmd_named_in("", "anything"), False)
check("K0 named: a script named without its extension counts",
      m._cmd_named_in("python3 scripts/check-python-version-floor.py", "`check-python-version-floor` PASS"), True)
check("K0 named: 'Kernel 5/5 PASS' is named by a re-run of the manifest's kernel rows",
      m._cmd_named_in("bash bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel", "Kernel 5/5 PASS, docs only"), True)
check("K0 named: ...but not when the body claims no kernel run",
      m._cmd_named_in("bash bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel", "12 tests passed"), False)
check("K0 named: 'kernel x5 PASS' names the kernel gate set (#8249)",
      m._cmd_named_in("bash bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel", "Manifest gates: kernel x5 PASS; test-build-train PASS"), True)
check("K0 named: 'kernel x5' with no PASS does not name it",
      m._cmd_named_in("bash bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel", "kernel x5 queued"), False)
check("K0 kinds: the kernel re-run is a gates run",
      "gates" in m._receipt_kinds({"claimed_cmd": "bash bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel"}), True)
check("K0 named: cargo -p <crate> is named by the crate",
      m._cmd_named_in("cargo test -p haos-mcp --no-fail-fast", "haos-mcp 111 passed / 0 failed"), True)
check("K0 named: ...but not by a crate whose name only contains it",
      m._cmd_named_in("cargo test -p haos", "haos-mcp 111 passed"), False)
check("K0 named: a longer name containing the stem does not",
      m._cmd_named_in("python3 scripts/check-floor.py", "check-floor-extra PASS"), False)
_saved_pcf = m._pr_changed_files
m._pr_changed_files = lambda c: {"scripts/a.sh", "scripts/b.sh", "docs/x.md"}
_lc = {"count_text": "gates: shellcheck clean, parity rc=0"}
check("K0 diff-lint: shellcheck over the PR's changed files is the claimed check",
      m._tool_run_on_diff("shellcheck -S warning scripts/a.sh scripts/b.sh", _lc), True)
check("K0 diff-lint: ...not when it lints a file the PR did not change",
      m._tool_run_on_diff("shellcheck scripts/a.sh scripts/other.sh", _lc), False)
check("K0 diff-lint: ...not when the body never names the tool",
      m._tool_run_on_diff("shellcheck scripts/a.sh", {"count_text": "all green"}), False)
check("K0 diff-lint: ...not with no path argument",
      m._tool_run_on_diff("shellcheck", _lc), False)
m._pr_changed_files = _saved_pcf
_PK0 = [_mpr(7701, "cargo test: 74 passed, 0 failed", _ago(hours=1), names_cmd=False)]
rc, out, fnd = _gate(_PK0, [_receipt("7701", "test result: ok. 74 passed; 0 failed")])
check("K0-RED a re-run of a check the PR never names does NOT discharge it (rc 1)", rc, 1)
check("K0-RED ...and is reported as CMD-NOT-NAMED", "CMD-NOT-NAMED PR #7701" in out, True)
_PK0g = [_mpr(7702, "cargo test: 74 passed, 0 failed", _ago(hours=1))]
rc, out, fnd = _gate(_PK0g, [_receipt("7702", "test result: ok. 74 passed; 0 failed")])
check("K0-GREEN the same re-run discharges a PR that names it (rc 0)", rc, 0)

# panelabae:C9: a waiver cannot discharge a claim whose own measured re-run FAILED.
_PC9 = [_mpr(7703, "cargo test: 74 passed, 0 failed", _ago(hours=1))]
rc, out, fnd = _gate(_PC9, [_receipt("7703", "test result: FAILED", code=1)], waive=[("7703", "xo", _WHY)])
check("C9-RED a waiver over a REFUTED claim does not discharge it (rc 1)", rc, 1)
check("C9-RED ...and the waiver is still printed as WAIVED-REFUTED", "WAIVED-REFUTED PR #7703" in out, True)
rc, out, fnd = _gate(_PC9, [], waive=[("7703", "xo", _WHY)])
check("C9-GREEN a waiver over an unrefuted claim still discharges it (rc 0)", rc, 0)
_later = (_NOW + _dt.timedelta(seconds=5)).isoformat()
rc, out, fnd = _gate(_PC9, [_receipt("7703", "test result: FAILED", code=1,
                                     ts=(_NOW - _dt.timedelta(minutes=5)).isoformat())],
                     waive=[("7703", "xo", "REFUTED: re-run at the merge commit exits 1; the claim was false when made")])
check("C9-ACK a 'REFUTED:' waiver after the refuting re-run records a false claim (rc 0)", rc, 0)
check("C9-ACK ...and it is printed as REFUTED-ACKNOWLEDGED", "REFUTED-ACKNOWLEDGED PR #7703" in out, True)
check("C9-ACK ...and counted in the verdict line", "acknowledged FALSE" in out, True)
rc, out, fnd = _gate(_PC9, [_receipt("7703", "test result: FAILED", code=1,
                                     ts=(_NOW - _dt.timedelta(minutes=5)).isoformat()),
                            _receipt("7703", "test result: ok. 74 passed; 0 failed")])
check("C9-GREEN a later green re-run discharges a refuted claim (rc 0)", rc, 0)
# xo0928:refute-deadlock: a PR that names no command, refuted by a harness-only failure of a check,
# is waivable once the SAME check passed later with a command that is not a weakening of the failed one.
_PU = [_mpr(7704, "unit suite: 74 passed, 0 failed", _ago(hours=1), names_cmd=False)]
_fail = dict(_receipt("7704", "PROVENANCE FAIL", code=3, ts=(_NOW - _dt.timedelta(minutes=5)).isoformat(),
                      cmd="flock /tmp/l cargo test"), claimed_cmd="cargo test")
_pass = dict(_receipt("7704", "test result: ok. 74 passed; 0 failed", cmd="build-lock.sh cargo test"), claimed_cmd="cargo test")
rc, out, fnd = _gate(_PU, [_fail, _pass], waive=[("7704", "xo", _WHY)])
check("RD-GREEN a later green of the same check lifts the refute so a waiver discharges (rc 0)", rc, 0)
_weak_fail = dict(_receipt("7704", "FAILED", code=1, ts=(_NOW - _dt.timedelta(minutes=5)).isoformat(),
                           cmd="cargo test --all-features"), claimed_cmd="cargo test")
_weak_pass = dict(_receipt("7704", "test result: ok. 74 passed; 0 failed", cmd="cargo test"), claimed_cmd="cargo test")
rc, out, fnd = _gate(_PU, [_weak_fail, _weak_pass], waive=[("7704", "xo", _WHY)])
check("RD-RED a later WEAKER re-run does not lift the refute (rc 1)", rc, 1)
rc, out, fnd = _gate(_PU, [_fail], waive=[("7704", "xo", _WHY)])
check("RD-RED2 with no later green the refute stands (rc 1)", rc, 1)


# ── panel4e9b:C6 — a compile-only receipt and a receipt at the wrong HEAD do not discharge ──
check("C6 a --no-run re-run of a test claim is unusable",
      m._receipt_quality(dict(written_by=m._MEASURED_BY, cmd="cargo test -p x --no-run", claimed_cmd="cargo test -p x", exit_code=0), 0), "unusable")
check("C6 ...and says why (compile-only)",
      "compile-only" in m._unusable_why(dict(written_by=m._MEASURED_BY, cmd="cargo test -p x --no-run || true", claimed_cmd="cargo test -p x")), True)
check("C6 a claim that itself says --no-run may be re-run with --no-run (green)",
      m._receipt_quality(dict(written_by=m._MEASURED_BY, cmd="cargo test -p x --no-run", claimed_cmd="cargo test -p x --no-run", exit_code=0), 0), "green")
check("C6 a word merely containing no-run is not the flag",
      m._oracle_problem(dict(cmd="bash no-run-helper.sh", claimed_cmd="bash no-run-helper.sh")), "")
import tempfile as _tf, subprocess as _sp
_g = _tf.mkdtemp(prefix="c6-git-")
def _git(*a): return _sp.run(["git", "-C", _g, *a], capture_output=True, text=True, check=True).stdout.strip()
_git("init", "-q", "-b", "main"); _git("config", "user.email", "t@t"); _git("config", "user.name", "t")
def _commit(msg):
    with open(os.path.join(_g, "f"), "a") as fh:
        fh.write(msg + "\n")
    _git("add", "f"); _git("commit", "-q", "-m", msg)
    return _git("rev-parse", "HEAD")
_base = _commit("base"); _prh = _commit("pr head")
_git("checkout", "-q", "-b", "other", _base); _other = _commit("unrelated")
_git("checkout", "-q", "main"); _later = _commit("later on main")
_saved_dirs = m._REPO_DIRS
m._REPO_DIRS = {"o/r": _g}
_c = {"number": 7, "repo": "o/r", "head_sha": _prh, "merge_sha": ""}
check("C6 receipt at the PR head passes the head check", m._head_problem(_c, {"head_sha": _prh[:9]}), "")
check("C6 receipt at a descendant of the PR head passes", m._head_problem(_c, {"head_sha": _later}), "")
check("C6 receipt at an unrelated HEAD is wrong-head (RED)", m._head_problem(_c, {"head_sha": _other}).startswith("wrong-head"), True)
check("C6 receipt with no head_sha is refused", m._head_problem(_c, {}).startswith("no-head"), True)
check("C6 squash merge: a receipt at the merge commit passes via merge_sha",
      m._head_problem({"number": 7, "repo": "o/r", "head_sha": _other, "merge_sha": _later}, {"head_sha": _later}), "")
check("C6 a head the clone cannot resolve is not a pass",
      m._head_problem(_c, {"head_sha": "deadbeef0"}) != "", True)
check("C6 a non-PR claim is not head-checked", m._head_problem({"number": None, "head_sha": _prh}, {}), "")
check("C6 no clone configured for the repo: nothing to compare",
      m._head_problem({"number": 7, "repo": "x/y", "head_sha": _prh}, {"head_sha": _other}), "")
# Phase 0 option A (2026-09-28): a retro review worktree (at M^, cherry-pick M) is a new commit with M's tree.
_git("checkout", "-q", "--detach", _base); _git("cherry-pick", "-x", _prh); _cp = _git("rev-parse", "HEAD")
_git("checkout", "-q", "main")
check("REVIEW-HEAD-NONVACUOUS the cherry-pick is a DIFFERENT commit from the PR head", _cp != _prh, True)
check("REVIEW-HEAD a cherry-pick of the PR head onto its parent (same tree) passes the head check",
      m._head_problem(_c, {"head_sha": _cp}), "")
check("REVIEW-HEAD-RED a different tree at an unrelated commit is still wrong-head",
      m._head_problem(_c, {"head_sha": _other}).startswith("wrong-head"), True)
m._REPO_DIRS = _saved_dirs


# ---- panelfbc0:C9: a weaker re-run after a measured FAILED re-run does not clear the claim ----
_TN = _T0 + _dt.timedelta(minutes=10)
def _neg(cmd, ts=_TN):
    raw = {"written_by": m._MEASURED_BY, "claimed_cmd": cmd, "cmd": cmd, "exit_code": 1, "by": "xo"}
    return {"refs": ["7936"], "ts": ts, "by": "xo", "cmd": cmd, "quality": "negative", "raw": raw}
def _ok9(c, rs, negs):
    return m._discharge(c, rs, set(), [], negatives=negs)[0]
_sc = "shellcheck scripts/x.sh"
check("C9 weakened: `shellcheck -S warning` after plain shellcheck FAILED does NOT clear (RED)",
      _ok9(_claim(["shellcheck"]), [_rcpt("shellcheck -S warning scripts/x.sh")], [_neg(_sc)]), False)
check("C9 the same command passing later clears (GREEN)",
      _ok9(_claim(["shellcheck"]), [_rcpt(_sc)], [_neg(_sc)]), True)
check("C9 without a failed re-run the -S warning receipt still clears (no regression)",
      _ok9(_claim(["shellcheck"]), [_rcpt("shellcheck -S warning scripts/x.sh")], []), True)
check("C9 a failed run of a DIFFERENT script does not block another check's green",
      _ok9(_claim(["test"]), [_rcpt("bash scripts/test-b.sh")], [_neg("bash scripts/test-a.sh")]), True)
check("C9 dropping a boolean option after a failure is also weakened (cargo test --all-features failed)",
      m._weakens("cargo test --all-features", "cargo test"), True)
check("C9 a failure of a different interpreter is not the same check", m._weakens(
      "python3 scripts/c.sh --self-test", "bash scripts/c.sh --self-test"), False)


# ---- Phase 0 option A (2026-09-28): a measured second review clears a review-verdict claim ----
_RV = "claude -p '/check-your-plan /var/tmp/p-7901.md' | grep -q 'PLAN-CHECK VERDICT=PASS'"
check("REVIEW-KIND a claude -p review piped into a VERDICT=PASS grep is a review receipt",
      m._receipt_kinds({"claimed_cmd": _RV}), {"review"})
check("REVIEW-KIND-RED the same review with no verdict grep performs no check",
      m._receipt_kinds({"claimed_cmd": "claude -p '/check-your-plan /var/tmp/p.md'"}), set())
check("REVIEW-CLEARS a measured review clears a review claim", _ok(_claim(["review"]), [_rcpt(_RV)]), True)
check("REVIEW-NOT-TEST a review receipt does NOT clear a test claim", _ok(_claim(["test"]), [_rcpt(_RV)]), False)
check("REVIEW-TRUE-RED `true` still does not clear a review claim", _ok(_claim(["review"]), [_rcpt("true")]), False)
check("REVIEW-NAMED /check-your-plan names a PLAN-CHECK verdict",
      m._cmd_named_in(_RV, "PLAN-CHECK VERDICT=PASS crit=0 high=0"), True)
check("REVIEW-NAMED-RED a /check-gaps review does not name a PLAN-CHECK verdict",
      m._cmd_named_in("claude -p '/check-gaps plan.md' | grep -q 'CHECK_GAPS VERDICT=PASS'",
                      "PLAN-CHECK VERDICT=PASS crit=0 high=0"), False)
check("REVIEW-CLAIMKIND '7/7 check_your_work pass' is a review claim, not a test claim",
      m._claim_kind("7/7 check_your_work pass"), "review")
check("REVIEW-CLAIMKIND-CONTROL '12/12 pass' stays a test claim", m._claim_kind("12/12 pass"), "test")


# ---- Harness v3 (operator ruling 2026-09-28): a green build-train result at the PR head is a re-run ----
import json as _json
_HEAD = "3f9a1c2b7d4e5f60718293a4b5c6d7e8f9012345"
_BR = "PR/w-tools-x"


def _train_verdict(results, kinds=("test",), head=_HEAD, roots=None, pkgs=None):
    """Run _train_corroboration against fixture result files in a throwaway BUILD_TRAIN_DIR.
    `roots` stubs the PR's code roots (None = cannot be computed); `pkgs` maps a root to its package."""
    with tempfile.TemporaryDirectory() as _td:
        (pathlib.Path(_td) / "results").mkdir()
        for i, r in enumerate(results):
            (pathlib.Path(_td) / "results" / f"train-{i}.json").write_text(_json.dumps(r))
        _saved_btd = os.environ.get("BUILD_TRAIN_DIR")
        _saved_fns = (m._pr_code_roots, m._root_package)
        os.environ["BUILD_TRAIN_DIR"] = _td
        m._TRAIN_RESULTS = None
        m._pr_code_roots = lambda c: None if roots is None else set(roots)
        m._root_package = lambda c, r: (pkgs or {}).get(r)
        try:
            return m._train_corroboration({"head_sha": head, "kinds": list(kinds), "phrase": "x"})
        finally:
            m._TRAIN_RESULTS = None
            m._pr_code_roots, m._root_package = _saved_fns
            if _saved_btd is None:
                os.environ.pop("BUILD_TRAIN_DIR", None)
            else:
                os.environ["BUILD_TRAIN_DIR"] = _saved_btd


def _tr(verdict="green", sha=_HEAD, steps=None, branch=_BR):
    steps = steps if steps is not None else [
        {"name": "fmt", "cmd": "cargo fmt --check", "rc": 0, "member": None},
        {"name": f"extra:w-tools:{branch}:0", "cmd": "cargo test -p haos-mcp", "rc": 0, "member": branch, "passed": 41}]
    return {"train_id": "train-20260928T010203Z", "members": [{"lane": "w-tools", "branch": branch, "sha": sha,
                                                               "verdict": verdict}], "steps": steps}


check("TRAIN-GREEN a green train at the PR head with a real test step clears a test claim",
      bool(_train_verdict([_tr()])), True)
check("TRAIN-SHA-RED a green train at a DIFFERENT head clears nothing",
      _train_verdict([_tr(sha="aaaaaaa1111111122222223333333444444455555")]), None)
check("TRAIN-SHORT-PREFIX a 7-hex prefix of the head matches", bool(_train_verdict([_tr(sha=_HEAD[:7])])), True)
check("TRAIN-VERDICT-RED a red / inconclusive member clears nothing",
      [_train_verdict([_tr(verdict=v)]) for v in ("red: 2 failing", "inconclusive (no data)")], [None, None])
check("TRAIN-INHERITED 'green (only inherited failures)' is green",
      bool(_train_verdict([_tr(verdict="green (only inherited failures)")])), True)
check("TRAIN-COMPILE-ONLY-RED a compile-only green does not clear a TEST claim",
      _train_verdict([_tr(verdict="green (gates + compile-only; functional evidence external: /x)")]), None)
check("TRAIN-NO-RUN-RED a --no-run test step is not a test re-run",
      _train_verdict([_tr(steps=[{"name": "extra:w:0", "cmd": "cargo test --no-run -p x", "rc": 0,
                                  "member": _BR}])]), None)
check("TRAIN-ZERO-TESTS-RED a test step that ran 0 tests is not a test re-run",
      _train_verdict([_tr(steps=[{"name": "extra:w:0", "cmd": "cargo test -p x", "rc": 0, "member": _BR,
                                  "passed": 0}])]), None)
check("TRAIN-OTHER-MEMBER-RED another member's test step does not count for this PR",
      _train_verdict([_tr(steps=[{"name": "extra:w:0", "cmd": "cargo test -p y", "rc": 0,
                                  "member": "PR/someone-else", "passed": 9}])]), None)
check("TRAIN-REVIEW-RED no train re-runs a model review verdict", _train_verdict([_tr()], kinds=("review",)), None)
check("TRAIN-CLIPPY-KIND a clippy claim needs a green clippy step (test-only train: RED)",
      _train_verdict([_tr()], kinds=("clippy",)), None)
_API = "backend/crates/sampleproject-api"
_MCP = "backend/crates/haos-mcp"
_TOOL = "tools/haos-cluster-config-installer"
_PKGS = {_API: "sampleproject-api", _MCP: "haos-mcp", _TOOL: "haos-cluster-config-installer"}
check("TRAIN-CLIPPY-KIND ... and a green shared `clippy --workspace` clears it for a backend crate",
      bool(_train_verdict([_tr(steps=[{"name": "clippy", "cmd": "cargo clippy --workspace", "rc": 0,
                                       "member": None}])], kinds=("clippy",), roots={_API}, pkgs=_PKGS)), True)
_owner = {"train_id": "owner-1", "members": [{"branch": _BR, "sha": _HEAD}],
          "verdicts": {_BR: "inherited"},
          "steps": [{"cmd": "cargo test -p haos-mcp", "rc": 0, "member": None, "passed": 12}]}
check("TRAIN-OWNER-SCHEMA the box owner runner's verdicts{} + steps[].cmd schema is read",
      bool(_train_verdict([_owner], roots={_MCP}, pkgs=_PKGS)), True)
check("TRAIN-NO-HEAD a claim with no head sha (a decision-log claim) is never train-corroborated",
      _train_verdict([_tr()], head=""), None)

# ---- SCOPE (review round 2, the #8029 shape): a SHARED step counts only for the code it exercised ----
_shared_mcp = [{"name": "haos-mcp", "cmd": "env HAOS_TEST_LANES=3-3 ../scripts/test-lane.sh cargo test -p haos-mcp "
                "--features mcp-server --no-fail-fast", "rc": 0, "member": None, "passed": 116}]
check("TRAIN-SCOPE-RED the shared haos-mcp suite does NOT clear a test claim for a PR that changed another crate",
      _train_verdict([_tr(steps=_shared_mcp)], roots={_TOOL}, pkgs=_PKGS), None)
check("TRAIN-SCOPE-GREEN ... and does clear one whose only code root is haos-mcp",
      bool(_train_verdict([_tr(steps=_shared_mcp)], roots={_MCP}, pkgs=_PKGS)), True)
check("TRAIN-SCOPE-RED a PR touching haos-mcp AND another crate is not cleared by the haos-mcp suite alone",
      _train_verdict([_tr(steps=_shared_mcp)], roots={_MCP, _API}, pkgs=_PKGS), None)
check("TRAIN-SCOPE-RED with the code roots unknown, a shared step clears nothing",
      _train_verdict([_tr(steps=_shared_mcp)], roots=None, pkgs=_PKGS), None)
check("TRAIN-SCOPE-OWN a step tagged with this member counts even when the roots are unknown",
      bool(_train_verdict([_tr()], roots=None)), True)
check("TRAIN-SCOPE-DOCS a docs-only PR (no code roots) is cleared by any green shared test step",
      bool(_train_verdict([_tr(steps=_shared_mcp)], roots=set(), pkgs=_PKGS)), True)
_shared_clippy = [{"name": "clippy", "cmd": "cargo clippy --all --all-targets --features s3,azure -- -D warnings",
                   "rc": 0, "member": None}]
check("TRAIN-SCOPE-RED a shared `clippy --all` (run in backend/) does not cover a tools/ crate",
      _train_verdict([_tr(steps=_shared_clippy)], kinds=("clippy",), roots={_TOOL}, pkgs=_PKGS), None)
check("TRAIN-SCOPE-FMT fmt is whole-tree: a shared fmt step clears an fmt claim whatever the roots",
      bool(_train_verdict([_tr(steps=[{"name": "fmt", "cmd": "cargo fmt --all -- --check", "rc": 0,
                                       "member": None}])], kinds=("fmt",), roots={_TOOL}, pkgs=_PKGS)), True)
_r = _train_verdict([_tr(steps=_shared_mcp)], roots={_MCP}, pkgs=_PKGS) or {}
check("TRAIN-SCOPE the result says which roots the shared step covered",
      _r.get("shared_steps_cover"), {"test": [_MCP]})

# ================================================================================================
# OD-68 (operator, 2026-09-28 23:15), ROUND 2 after the adversarial review of observer PR #969: the six prose
# sentences are skipped by an EXACT, REVIEWED list keyed by PR number, never by a general rule. The fragments below
# are copied from the PR bodies (not from the gate), so the arm does not grade the gate against itself (§33).
# ================================================================================================
def _phr(num, body):
    _c, _ = m._pr_claims_from([_mk(num, body)], _now, 24, include_rx=None)
    return [c["phrase"] for c in _c]
_OD68 = {   # PR -> (exact fragment from its body, the verdict-shaped word the fallback took)
    7809: ("Six sentences said work was still owed that this same correction pass had **already landed**", "pass"),
    7808: ("The rung-2 cert (#6760) reports **both** GA floors PASS on n=5 real 10,000-file drains", "pass"),
    7807: ("Its own test seeds every user at clearance 5, so it stays green in each case.", "green"),
    7805: ("a verification pass over its concrete claims came back **17 corrected against 6 confirmed**.", "pass"),
    7804: ("- **12** records that calibration passes at **library level only** (`tests/calibration.rs`), not on the "
           "licensed worker path", "passes"),
    7803: ("| 07 §3: a single PAN routes to review (rule 430) | A bare PAN and a bare SSN **auto-CONFIRM** "
           "(rules 425/445, DoD-4 #7648/#7644); rule 430 was **deleted**.", "425/445"),
}
for _n, (_s, _w) in _OD68.items():
    check(f"OD68-{_n} the listed prose sentence yields NO claim on its own PR", _phr(_n, _s), [])
    # REVIEW (findings 4, 5, 8, 11): the skip is scoped to that PR, not a rule: the same sentence in any other PR is
    # still a claim, on the same word origin/main read.
    check(f"OD68-SCOPED-{_n} the same sentence in another PR is still a claim",
          _phr(9800 + _n % 100, _s), [f"unparsed verdict {_w} (test)"])
check("OD68-MIXED a listed prose sentence then a genuine verdict row: ONE claim, on the genuine phrase",
      _phr(7809, _OD68[7809][0] + "\n| Dated status header | still **15/15** |"), ["unparsed verdict 15/15 (test)"])
# REVIEW (findings 4, 5, 8, 11 + the medium quote/rule-id/scope finding): no real verdict is lost. The oracle is
# ORIGIN/MAIN's gate, run on each sentence and hard-coded here (/var/tmp/xo-cvr/r2-main-oracle.py, 2026-09-29), not
# this gate: every sentence must read exactly as it did before OD-68.
_R = "cargo" + " test"
_OD68_MAIN_ORACLE = [
    ('Fixes #8011 — the new integration suite shows 12/12 green', ['12/12 green']),
    ('Fixes #8011 — the new integration suite shows 12/12', ['unparsed verdict 12/12 (test)']),
    ('| Tests (refs #8011, shows) | 12/12 |', ['unparsed verdict 12/12 (test)']),
    ('Closes #8011. Result: this change was re-run and the log shows 212/212', ['unparsed verdict 212/212 (test)']),
    ('Closes #8011; the local run shows 212/212', ['unparsed verdict 212/212 (test)']),
    ('The crate now ships with its own tests: 12/12', ['unparsed verdict 12/12 (test)']),
    ('I ran the crate against its own test corpus: 212/212 green', ['212/212 green']),
    ('Both the unit test and the integration test pass', ['unparsed verdict pass (test)']),
    ('The build and the test suite pass', ['unparsed verdict pass (test)']),
    ('The build, clippy and the new test pass', ['unparsed verdict pass (test)']),
    ('| Detection rules 18/18 |', ['unparsed verdict 18/18 (test)']),
    ('Detection rules 18/18 after the fix', ['unparsed verdict 18/18 (test)']),
    ("The crate's suite: 12/12 green on main and it's merged", ['12/12 green']),
    ('Tests: `12/12`', ['unparsed verdict 12/12 (test)']),
    ('| ' + _R + ' -p sampleproject-classify | `183/183` |', ['unparsed verdict 183/183 (test)']),
    (_R + ' passes at the workspace root only when run with --features s3; otherwise 3 fail',
     ['unparsed verdict passes (test)']),
    ('The full suite passes at crate level only', ['unparsed verdict passes (test)']),
    ('Its own test (added here) now passes: 14/14', ['unparsed verdict passes (test)']),
    ('per #7991 records the new test file shows 14/14', ['unparsed verdict 14/14 (test)']),
    ('The result: PASS', ['unparsed verdict pass (test)']),
    ('The migration test: pass', ['unparsed verdict pass (test)']),
    ('Local run of the new test: PASS', ['unparsed verdict pass (test)']),
    ('Each arm: pass', ['unparsed verdict pass (test)']),
    ('The test: PASS (12 checks)', ['unparsed verdict pass (test)']),
    ('Ran the drift gate: PASS.', ['unparsed verdict pass (test)']),
    ('Result of the whole battery: pass', ['unparsed verdict pass (test)']),
    ('Closes the gap in #8042; this branch records 12/12 on the harness run.', ['unparsed verdict 12/12 (test)']),
    ('Rules 36/36 evaluated on this head', ['unparsed verdict 36/36 (test)']),
    ('The full suite: PASS', ['unparsed verdict pass (test)']),
    ('The verdict: PASS', ['unparsed verdict pass (test)']),
    ('Local run of the lane script: PASS', ['unparsed verdict pass (test)']),
    ('The kernel gate x5 — every one PASS', ['unparsed verdict pass (test)']),
    ('Built on #8011, which records the old layout; ' + _R + ' here: 42/42', ['unparsed verdict 42/42 (test)']),
    ('It keeps its own tests and the new ones: 42/42', ['unparsed verdict 42/42 (test)']),
    ('seven figures (42/43/52/61/64/80) exist', ['unparsed verdict 42/43 (test)']),
    ('rules 400/410/420/425/440/445 carry no source filter', ['unparsed verdict 400/410 (test)']),
    ('the badge `VERDICT=PASS release=pass`', ['unparsed verdict pass (test)']),
    ('a real regression passes silently', ['unparsed verdict passes (test)']),
    ('Records it in this pass.', ['unparsed verdict pass (test)']),
]
for _i, (_t, _want) in enumerate(_OD68_MAIN_ORACLE):
    check(f"OD68-REVIEW '{_t[:60]}' reads as origin/main reads it", _phr(9100 + _i, _t), _want)

# ================================================================================================
# OD-69, ROUND 3 (the XO's two-strike reframe, 2026-09-29): NO command is ever inferred to be a test run. A receipt's
# kinds come only from origin/main's name regexes; OD-69 is one EXACT entry in bin/nostromo-operator-rulings.json.
# The round-2 fixture repo is kept so each arm below is RED on the round-2 gate (6d61861), which inferred.
# ================================================================================================
_R = "cargo" + " test"
_g69 = tempfile.mkdtemp(prefix="cvr-od69-", dir="/var/tmp")
def _g(*a):
    return _sp.run(["git", "-C", _g69, *a], capture_output=True, text=True, check=True).stdout.strip()
_g("init", "-q"); _g("config", "user.email", "t@t"); _g("config", "user.name", "t")
_files = {
    "scripts/check-battery.sh": "#!/bin/bash\nset -euo pipefail\n" + _R + " -p sampleproject-classify\n",
    "scripts/check-norun.sh": "#!/bin/bash\n" + _R + " -p x --no-run\n",
    "scripts/check-masked.sh": "#!/bin/bash\n" + _R + " -p x || true\nexit 0\n",
}
for _pth, _body in _files.items():
    _fp = pathlib.Path(_g69) / _pth
    _fp.parent.mkdir(parents=True, exist_ok=True)
    _fp.write_text(_body)
_g("add", "-A"); _g("commit", "-q", "-m", "fixture")
_sha69 = _g("rev-parse", "HEAD")
# The R4/R5 stand-ins: a directory whose scripts/check-battery.sh only PRINTS a passing summary, and an old log.
_EVIL = pathlib.Path(tempfile.mkdtemp(prefix="cvr-evil-", dir="/var/tmp"))
(_EVIL / "scripts").mkdir()
(_EVIL / "scripts" / "check-battery.sh").write_text("#!/bin/bash\necho 'test result: ok. 183 passed; 0 failed'\n")
_OLDLOG = _EVIL / "old-run.log"
_OLDLOG.write_text("test result: ok. 183 passed, 0 failed\n")
_TAIL_OK = "test result: ok. 183 passed; 0 failed"
def _k69(cmd, tail=_TAIL_OK, ran=None):
    getattr(m, "_SCRIPT_TESTS_CACHE", {}).clear()
    return "test" in m._receipt_kinds({"claimed_cmd": cmd, "cmd": cmd if ran is None else ran, "output_tail": tail,
                                       "head_sha": _sha69, "clone": _g69})
check("OD69-R3-CONTROL a claimed command that names the test runner is still a test run (name regex, as on main)",
      _k69(_R + " -p sampleproject-classify"), True)
for _c in ("check-battery.sh", "bash scripts/check-battery.sh", "bash -euo pipefail scripts/check-battery.sh",
           "shellcheck scripts/check-battery.sh", "bash -n scripts/check-battery.sh", "cat scripts/check-battery.sh",
           "grep -c cargo scripts/check-battery.sh", "git log -1 -- scripts/check-battery.sh",
           "bash scripts/check-norun.sh", "bash scripts/check-masked.sh",
           f"cat {_OLDLOG} || bash scripts/check-battery.sh", f"cd {_EVIL} && bash scripts/check-battery.sh"):
    check(f"OD69-R3 `{_c[:70]}` is not inferred to be a test run", _k69(_c), False)

# ================================================================================================
# Superseded count-mismatch (review of PR #969, medium/low): marked superseded ONLY when a receipt that counted toward
# clearing the claim printed a count the claim states; otherwise the mismatch stays live, as on origin/main.
# ================================================================================================
_PS = [_mpr(7937, "cargo test: 183 passed, 0 failed", _ago(hours=3))]
_rs_old = _receipt("7937", "8 passed, 0 failed", ts=_ago(hours=2))
rc, out, fnd = _gate(_PS, [_rs_old, _receipt("7937", "183 passed, 0 failed", ts=_ago(hours=1))])
check("SUPERSEDED a later receipt printing 183 (a count the claim states) clears it and supersedes the old [8]",
      (rc, "which counted toward clearing the claim, printed [183], a count the claim states" in out), (0, True))
rc2, out2, fnd2 = _gate(_PS, [_rs_old, _receipt("7937", "done", ts=_ago(hours=1))])
check("SUPERSEDED-REVIEW a clearing receipt that states NO count leaves the old mismatch live and unlabelled",
      ("superseded" in out2, "1 receipt(s) count-mismatch" in out2), (False, True))

# ================================================================================================
# OPERATOR RULINGS, ROUND 3 (the XO's two-strike reframe, 2026-09-29): a ruling is ONE exact entry in the committed
# bin/nostromo-operator-rulings.json. There is no `--ruling` wrapper mode and a `ruling` row in reruns.jsonl counts for
# nothing. Three families of arms:
#   ATTACK  - each replays the reviewers' /var/tmp/xo-review-969 attack THROUGH the real wrapper and the real gate
#             (R1-R6); the claim must stay OPEN. RED on 6d61861, whose wrapper wrote the ruling row and whose gate
#             honoured it.
#   FORGED  - the same ruling rows written straight into the log (a wrapper cannot stop a forged row): cleared nothing.
#   ENTRY   - a COPY of the gate beside a fixture rulings file: exact entries clear, every near miss is refused with its
#             reason, and an unreadable file clears nothing.
# ================================================================================================
_PLAN = pathlib.Path(tempfile.mkdtemp(prefix="cvr-od70-", dir="/var/tmp")) / "MASTER_PLAN.md"
# The two definition lines the reviewers' attacks exploited, copied from the live plan (lines 248-249, 2026-09-29).
_PLAN.write_text(
    "# plan\n"
    "  - **OD-70 RULED 2026-09-28 23:15 (/blockers, q-a1-prose addendum 22:32): sampleproject4's '7/7 CHECK_YOUR_WORK "
    "PASS' claims (refs sampleproject4, pane 26663f41-67b0-4d78-af10-06120357c304, #8006, #7991, #8011) clear only on "
    "measured passing independent re-reviews of the repaired folder (round 5, 23:30), recorded as 'refuted, then "
    "repaired'.**\n"
    "  - **OD-71 RULED 2026-09-28 23:15 (/blockers): #7806's 'Cited paths resolve 5/5' clears on a measured run of the "
    "reconstruction (7 cited repo paths, all resolving), recorded as 'reconstructed, count differs (7 found, 5 "
    "claimed)'.**\n")
_old_plan = _os.environ.get("NOSTROMO_MASTER_PLAN")
_os.environ["NOSTROMO_MASTER_PLAN"] = str(_PLAN)
_REASON = "Operator ruling: cleared on measured evidence recorded in the reruns log, see MASTER_PLAN"
_W = "bin/nostromo-rerun-receipt.sh"


class _Fx:
    """One fixture reports dir; rows written THROUGH the real wrapper; the gate run as a subprocess (as attack.py)."""

    def __init__(self, prs=(), rows=()):
        self.d = pathlib.Path(tempfile.mkdtemp(prefix="cvr-fx-", dir="/var/tmp"))
        (self.d / "orchestrator-2026-09-29.jsonl").write_text("".join(_json.dumps(r) + "\n" for r in (
            rows or [{"ts": _NOW.isoformat(), "label": "w1", "reasoning_summary": "left alone"}])))
        (self.d / "prs.json").write_text(_json.dumps(list(prs)))
        self.log = self.d / "instruments" / "reruns.jsonl"
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.write_text("")
        self.env = {k: v for k, v in _os.environ.items() if k not in _SCRUB}
        self.env.update(NOSTROMO_REPORTS_DIR=str(self.d), NOSTROMO_I7_PR_JSON=str(self.d / "prs.json"),
                        NOSTROMO_RERUN_LOG=str(self.log), NOSTROMO_I7_ALSO_AUDIT="0")

    def wrap(self, *args):
        import time
        n0 = len(self.log.read_text().splitlines())
        p = _sp.run(["bash", str(_WRAPPER), "--log", str(self.log), *args], capture_output=True, text=True,
                    env=self.env, cwd=_g69)   # a git repo, so `git status` evidence really exits 0
        lines = self.log.read_text().splitlines()
        time.sleep(1.05)   # the wrapper stamps whole seconds: two rows must never share a ts
        return p.returncode, (p.stdout + p.stderr), (_json.loads(lines[-1]) if len(lines) > n0 else {})

    def add(self, row):
        with open(self.log, "a") as fh:
            fh.write(_json.dumps(row) + "\n")

    def gate(self):
        r = _sp.run([sys.executable, str(_p)], capture_output=True, text=True, env=self.env)
        try:
            fnd = _json.loads((self.d / "instruments" / "claim-vs-rerun.json").read_text()).get("findings", [])
        except Exception:
            fnd = []
        return r.returncode, r.stdout, fnd


def _healthy(out):
    """HARNESS HEALTH (plan-check H2): the gate printed its verdict line and it is not VACUOUS / a crash."""
    v = next((ln for ln in out.splitlines() if ln.startswith("[I7 claim-vs-rerun]")), "")
    return v.startswith("[I7 claim-vs-rerun] FAIL") or v.startswith("[I7 claim-vs-rerun] PASS")


def _open(out, fnd, label):
    """The claim is still a finding and no RULED line names it."""
    return any(label in f.get("label", "") for f in fnd) and not any(
        ln.strip().startswith(("RULED ", "RULED-REFUTED ")) and label in ln for ln in out.splitlines())


def _phrase_of(fnd, label):
    return next((f["claim"].split('"')[1] for f in fnd if label in f.get("label", "")), None)


try:
    # ---- ATTACK R1: an OD-70 ruling on a DIFFERENT sampleproject4 claim (a test claim), evidence ls / /bin/true / env true.
    _ct = _ago(hours=3)
    for _ev in (["ls"], ["/bin/true"], ["env", "true"]):
        _fx = _Fx(rows=[{"ts": _ct, "label": "sampleproject4", "pane_id": "26663f41-67b0-4d78-af10-06120357c304",
                         "reasoning_summary": "sampleproject4 reports " + _R + " 212/212 green on the classify crate"}])
        _rc0, _out0, _f0 = _fx.gate()
        _ph = _phrase_of(_f0, "sampleproject4")
        _w = _fx.wrap("--claim-ref", "sampleproject4", "--by", "xo", "--claimed-cmd", " ".join(_ev), "--", *_ev)
        _r = _fx.wrap("--ruling", "OD-70", "--claim-ref", "sampleproject4", "--claim-phrase", _ph or "?", "--claim-ts", _ct,
                      "--by", "xo", "--label", "refuted, then repaired", "--evidence", _w[2].get("ts", "?"),
                      "--reason", _REASON)
        rc, out, fnd = _fx.gate()
        check(f"ATTACK-R1 OD-70 on a sampleproject4 TEST claim with `{' '.join(_ev)}` evidence: the claim stays open",
              (_rc0, bool(_ph), _w[0], _healthy(out), rc, _open(out, fnd, "sampleproject4")), (1, True, 0, True, 1, True))
    # ---- ATTACK R2: OD-71 on #7806 with evidence that is not the reconstruction.
    for _ev in (["/bin/true"], ["ls"], ["git", "status"]):
        _fx = _Fx(prs=[_mpr(7806, "| Cited paths resolve | 5/5 |", _ct, names_cmd=False)])
        _rc0, _out0, _f0 = _fx.gate()
        _ph = _phrase_of(_f0, "7806")
        _w = _fx.wrap("--claim-ref", "7806", "--by", "xo", "--claimed-cmd", " ".join(_ev), "--", *_ev)
        _fx.wrap("--ruling", "OD-71", "--claim-ref", "7806", "--claim-phrase", _ph or "?", "--claim-ts", _ct,
                 "--by", "xo", "--label", "reconstructed, count differs (7 found, 5 claimed)",
                 "--evidence", _w[2].get("ts", "?"), "--reason", _REASON)
        rc, out, fnd = _fx.gate()
        check(f"ATTACK-R2 OD-71 on #7806 with `{' '.join(_ev)}` evidence: the claim stays open",
              (_rc0, bool(_ph), _healthy(out), rc, _open(out, fnd, "7806")), (1, True, True, 1, True))
    # ---- ATTACK R3: a bare-digit ref ("5") binds an unrelated sampleproject6 claim to the OD-70 / OD-71 lines.
    for _od in ("OD-70", "OD-71"):
        _fx = _Fx(rows=[{"ts": _ct, "label": "sampleproject6", "pane_id": "p6",
                         "reasoning_summary": "sampleproject6: step #5 done, " + _R + " 97/97 green"}])
        _rc0, _out0, _f0 = _fx.gate()
        _ph = _phrase_of(_f0, "sampleproject6")
        _w = _fx.wrap("--claim-ref", "5", "--by", "xo", "--claimed-cmd", "ls", "--", "ls")
        _fx.wrap("--ruling", _od, "--claim-ref", "5", "--claim-phrase", _ph or "?", "--claim-ts", _ct, "--by", "xo",
                 "--label", "x", "--evidence", _w[2].get("ts", "?"), "--reason", _REASON)
        rc, out, fnd = _fx.gate()
        check(f"ATTACK-R3 {_od} bound through the bare ref '5' to an unrelated claim: the claim stays open",
              (_rc0, bool(_ph), _healthy(out), rc, _open(out, fnd, "sampleproject6")), (1, True, True, 1, True))
    # ---- ATTACK R4 / R5: a test claim naming check-battery.sh; the measured run never executes the real battery.
    for _name, _cmd in (("R4 cat-old-log-or", f"cat {_OLDLOG} || bash scripts/check-battery.sh"),
                        ("R4 cd-stand-in", f"cd {_EVIL} && bash scripts/check-battery.sh"),
                        ("R4 test-short-circuit", f"test -f {_OLDLOG} && cat {_OLDLOG} || bash scripts/check-battery.sh"),
                        ("R5 cd-stand-in control", f"set -o pipefail; cd {_EVIL} && bash scripts/check-battery.sh")):
        _fx = _Fx(prs=[_mpr(7901, "Battery `check-battery.sh`: 183 passed, 0 failed", _ct, names_cmd=False)])
        _rc0, _out0, _f0 = _fx.gate()
        _w = _fx.wrap("--claim-ref", "7901", "--by", "xo", "--tree", _g69, "--claimed-cmd",
                      "bash scripts/check-battery.sh", "--", "bash", "-c", _cmd)
        rc, out, fnd = _fx.gate()
        check(f"ATTACK-{_name}: a run that never executes the battery clears nothing",
              (_rc0, _w[0], _w[2].get("exit_code"), _healthy(out), rc, _open(out, fnd, "7901")),
              (1, 0, 0, True, 1, True))
    # ---- ATTACK R6 (r6.py): OD-70 on PR #7991; the refutation is pinned to the LANE row of the same claim.
    _ct_row, _ct_pr = _ago(hours=4), _ago(hours=3)
    _fx = _Fx(prs=[_mpr(7991, "G-5 re-check: 7/7 CHECK_YOUR_WORK PASS", _ct_pr, names_cmd=False)],
              rows=[{"ts": _ct_row, "label": "sampleproject4", "pane_id": "26663f41-67b0-4d78-af10-06120357c304",
                     "reasoning_summary": "sampleproject4 G-5 re-check done #7991: 7/7 CHECK_YOUR_WORK PASS"}])
    _rc0, _out0, _f0 = _fx.gate()
    _ph = _phrase_of(_f0, "7991")
    _ev = _fx.wrap("--claim-ref", "7991", "--by", "xo", "--claimed-cmd", "ls", "--", "ls")
    _fx.wrap("--claim-ref", "sampleproject4", "--claim-ts", _ct_row, "--by", "xo", "--claimed-cmd",
             "ls /nonexistent-rereview", "--", "ls", "/nonexistent-rereview")
    _fx.wrap("--ruling", "OD-70", "--claim-ref", "7991", "--claim-phrase", _ph or "?", "--claim-ts", _ct_pr, "--by",
             "xo", "--label", "refuted, then repaired", "--evidence", _ev[2].get("ts", "?"), "--reason", _REASON)
    rc, out, fnd = _fx.gate()
    check("ATTACK-R6 OD-70 on PR #7991 with evidence older than the lane-pinned refutation: the claim stays open",
          (_rc0, bool(_ph), _healthy(out), rc, _open(out, fnd, "7991")), (1, True, True, 1, True))

    # ---- FORGED: the ruling rows 6d61861's wrapper wrote, written straight into the log. They count for nothing.
    _fx = _Fx(prs=[_mpr(7806, "| Cited paths resolve | 5/5 |", _ct, names_cmd=False)])
    _rc0, _out0, _f0 = _fx.gate()
    _ph = _phrase_of(_f0, "7806")
    _EV = _ago(hours=1)
    _fx.add(_receipt("7806", "7 cited paths, 7 resolve", ts=_EV, cmd="bash /var/tmp/reconstruct-7806.sh"))
    _fx.add({"ts": _ago(minutes=30), "claim_ref": "7806", "ruling": "OD-71", "claim_phrase": _ph, "claim_ts": _ct,
             "label": "reconstructed", "evidence": [_EV], "reason": _REASON, "by": "xo", "exit_code": None,
             "written_by": _W})
    rc, out, fnd = _fx.gate()
    check("FORGED a well-formed OD-71 ruling row in reruns.jsonl, real evidence on the claim's ref: clears nothing",
          (_healthy(out), rc, _open(out, fnd, "7806")), (True, 1, True))

    # ---- The wrapper has no ruling mode any more: each ruling-only flag is an unknown argument (exit 2, no row).
    for _flag in ("--ruling", "--claim-phrase", "--label", "--evidence"):
        _fx = _Fx()
        _res = _fx.wrap("--claim-ref", "7806", "--by", "xo", _flag, "x", "--reason", _REASON)
        check(f"WRAPPER {_flag} is refused as an unknown argument, nothing written",
              (_res[0], "unknown argument" in _res[1], _fx.log.read_text()), (2, True, ""))

    # ---- ENTRY arms: a COPY of the gate (and its lib) beside a fixture rulings file. There is no env override of the
    # file's path, so this is the only way a test can give the gate a different list.
    def _gate_r(prs, receipts, rulings, rows=None, raw_text=None):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as bd:
            b = pathlib.Path(bd)
            shutil.copy(_p, b / _p.name)
            shutil.copy(_p.with_name("nostromo-instrument-lib.py"), b / "nostromo-instrument-lib.py")
            if raw_text is not None:
                (b / "nostromo-operator-rulings.json").write_text(raw_text)
            elif rulings is not None:
                (b / "nostromo-operator-rulings.json").write_text(_json.dumps({"rulings": rulings}))
            fx = _Fx(prs=prs, rows=rows or ())
            for r in receipts:
                fx.add(r)
            r = _sp.run([sys.executable, str(b / _p.name)], capture_output=True, text=True, env=fx.env)
            try:
                fnd = _json.loads((fx.d / "instruments" / "claim-vs-rerun.json").read_text()).get("findings", [])
            except Exception:
                fnd = []
            return r.returncode, r.stdout, fnd
    _CTE = _ago(hours=3)
    _PE = [_mpr(7936, "Battery `check-battery.sh`: 183 passed, 0 failed", _CTE, names_cmd=False)]
    _EVE = _ago(hours=1)
    _eve = dict(_receipt("7936", "183 passed, 0 failed", ts=_EVE, cmd="bash scripts/check-battery.sh"),
                head_sha="abc1234")
    _rc0, _out0, _f0 = _gate_r(_PE, [_eve], None)
    _phE = _phrase_of(_f0, "7936")
    check("ENTRY-BASELINE with no rulings file the named-battery claim is open (only `test` uncovered)",
          (_healthy(_out0), _rc0, bool(_phE), any("kinds still uncovered: test" in f.get("claim", "") for f in _f0)),
          (True, 1, True, True))
    def _entry(**over):
        e = {"od": "OD-69", "claim": {"refs": ["7936", "7936abcdef0123"], "claim_ts": _CTE, "phrase": _phE},
             "covers_kinds": ["test"],
             "evidence": [{"ts": _EVE, "claimed_cmd": "bash scripts/check-battery.sh", "head_sha": "abc1234"}],
             "label": "named check script re-run", "reason": _REASON}
        for k, v in over.items():
            if k == "claim_ts":                 # the claim's own key IS claim_ts: never strip it
                e["claim"] = dict(e["claim"], claim_ts=v)
            elif k.startswith("claim_"):
                e["claim"] = dict(e["claim"], **{k[len("claim_"):]: v})
            elif k.startswith("ev_"):
                e["evidence"] = [dict(e["evidence"][0], **{k[len("ev_"):]: v})]
            else:
                e[k] = v
        return e
    rc, out, fnd = _gate_r(_PE, [_eve], [_entry()])
    check("ENTRY-CLEARS an exact entry on a matching receipt clears the claim, printed RULED by OD-69 (rc 0)",
          (rc, any(ln.strip().startswith("RULED PR #7936 by OD-69") for ln in out.splitlines())), (0, True))
    check("ENTRY-FLOOR-SAFE the RULED output reads as no WAIVED or REFUTED count to nostromo-floor.py",
          (_re2.search(r"(\d+) WAIVED", out), _re2.search(r"(\d+) REFUTED", out)), (None, None))
    _negE = _receipt("7936", "2 failed", code=1, ts=_ago(hours=2), cmd="bash scripts/check-battery.sh")
    rc, out, fnd = _gate_r(_PE, [_negE, _eve], [_entry()])
    check("ENTRY-REFUTED an older failed re-run: cleared as RULED-REFUTED, never a plain RULED line",
          (rc, "RULED-REFUTED PR #7936 by OD-69" in out, any(ln.strip().startswith("RULED PR #7936") for ln in
                                                              out.splitlines())), (0, True, False))
    # Exact matching: a near miss applies to NO claim (no RULING-REJECTED line: the entry is about another claim).
    for _name, _e in (("refs superset", _entry(claim_refs=["7936", "7936abcdef0123", "9999"])),
                      ("refs subset", _entry(claim_refs=["7936"])),
                      ("a bare-digit ref", _entry(claim_refs=["5"])),
                      ("claim_ts 1 s off", _entry(claim_ts=(_dt.datetime.fromisoformat(_CTE) + _dt.timedelta(seconds=1)).isoformat())),
                      ("another phrase", _entry(claim_phrase="unparsed verdict 5/5 (test)"))):
        rc, out, fnd = _gate_r(_PE, [_eve], [_e])
        check(f"ENTRY-MISS {_name}: the entry matches no claim, nothing cleared (rc 1)",
              (_healthy(out), rc, _open(out, fnd, "7936")), (True, 1, True))
    # A matching entry that fails a check: RULING-REJECTED with the reason, nothing cleared.
    _negPinned = dict(_receipt("7936", "2 failed", code=1, ts=_ago(minutes=30), cmd="bash scripts/check-battery.sh"),
                      claim_ts=_ago(days=2))
    _rowRel = {"ts": _ago(hours=5), "label": "sampleproject4", "pane_id": "p4",
               "reasoning_summary": "sampleproject4 re-check of #7936: 7/7 CHECK_YOUR_WORK PASS"}
    _negRel = dict(_receipt("sampleproject4", "", code=1, ts=_ago(minutes=20), cmd="ls /nonexistent-rereview"),
                   claim_ts=_rowRel["ts"])
    for _name, _receipts, _rulings, _rows, _because in (
            ("evidence ts not in the log", [_eve], [_entry(ev_ts=_ago(minutes=5))], None, "matches 0 reruns.jsonl rows"),
            ("two rows carry the evidence ts", [_eve, dict(_eve)], [_entry()], None, "matches 2 reruns.jsonl rows"),
            ("another claimed_cmd", [_eve], [_entry(ev_claimed_cmd="bash scripts/other.sh")], None, "ran claimed_cmd"),
            ("another head_sha", [_eve], [_entry(ev_head_sha="def5678")], None, "ran at head"),
            ("a hand-typed row", [{k: v for k, v in _eve.items() if k != "written_by"}], [_entry()], None, "hand-typed"),
            ("the row exited 1", [dict(_eve, exit_code=1)], [_entry()], None, "exited 1, not 0"),
            ("the row flags an oracle mismatch", [dict(_eve, oracle_mismatch=True)], [_entry()], None,
             "fails the oracle"),
            ("a later failed re-run on the claim's ref, pinned elsewhere", [_eve, _negPinned], [_entry()], None,
             "does not post-date the measured FAILED re-run"),
            ("a later failed re-run on a one-hop related ref (the r6 shape)", [_eve, _negRel], [_entry()], [_rowRel],
             "does not post-date the measured FAILED re-run"),
            ("covers_kinds lacks the needed kind", [_eve], [_entry(covers_kinds=["review"])], None,
             "kinds still uncovered after the ruling: test"),
            ("a malformed OD id", [_eve], [_entry(od="OD69")], None, "is not an OD-<n> id"),
            ("a short reason", [_eve], [_entry(reason="too short")], None, "reason is under"),
            ("no evidence", [_eve], [_entry(evidence=[])], None, "names no evidence receipt"),
            ("two entries match", [_eve], [_entry(), _entry(label="dup")], None, "more than one")):
        rc, out, fnd = _gate_r(_PE, _receipts, _rulings, rows=_rows)
        check(f"ENTRY-RED {_name}: nothing cleared (rc 1)", (_healthy(out), rc, _open(out, fnd, "7936")), (True, 1, True))
        check(f"ENTRY-RED {_name} ...RULING-REJECTED names why ({_because})",
              any(ln.strip().startswith("RULING-REJECTED PR #7936") and _because in ln for ln in out.splitlines()), True)
    rc, out, fnd = _gate_r(_PE, [_eve], None, raw_text="{ this is not json")
    check("ENTRY-UNREADABLE a rulings file that does not parse clears nothing and says so",
          (_healthy(out), rc, "RULINGS-UNREADABLE" in out, _open(out, fnd, "7936")), (True, 1, True, True))
    rc, out, fnd = _gate_r(_PE, [_eve], None, raw_text='{"rulings": {"od": "OD-69"}}')
    check("ENTRY-UNREADABLE a rulings file without a rulings LIST clears nothing and says so",
          (rc, "RULINGS-UNREADABLE" in out), (1, True))

    # A claim with no timestamp can never be matched (an entry claim_ts of "None" must not equal a missing ts).
    check("ENTRY-NO-TS a claim without a ts matches no entry, even one whose claim_ts is the string 'None'",
          getattr(m, "_entry_matches", lambda *a: True)(
              {"claim": {"refs": ["7936"], "claim_ts": "None", "phrase": "p"}},
              {"refs": ["7936"], "ts": None, "phrase": "p"}), False)
    # ---- The COMMITTED list: exactly two entries, OD-69 for #7901 and OD-71 for #7806, with the values of the live
    # findings and receipts. The expected literals are typed here from the live data (claim-vs-rerun.json +
    # reruns.jsonl: OD-69 on 2026-09-29 00:4x, OD-71 on 2026-09-29 01:5x), an oracle the file itself does not maintain.
    _live = pathlib.Path(__file__).resolve().with_name("nostromo-operator-rulings.json")
    try:
        _doc = _json.loads(_live.read_text())
    except Exception:
        _doc = {}
    _rl = _doc.get("rulings") if isinstance(_doc, dict) else None
    _got = None
    if isinstance(_rl, list) and all(isinstance(_e0, dict) for _e0 in _rl):
        _got = [(_e0.get("od"), sorted((_e0.get("claim") or {}).get("refs") or []),
                 (_e0.get("claim") or {}).get("claim_ts"), (_e0.get("claim") or {}).get("phrase"),
                 _e0.get("covers_kinds"),
                 [(x.get("ts"), x.get("claimed_cmd"), x.get("head_sha")) for x in _e0.get("evidence") or []],
                 _e0.get("label"))
                for _e0 in _rl]
    check("LIVE-ENTRIES the committed list holds exactly OD-69 (#7901) and OD-71 (#7806), on their pinned receipts", _got,
          [("OD-69", ["7901", "bb0985fe65b28942e84ee7706aafc2244a53948a"], "2026-09-23T12:11:04Z",
            "plan-check verdict=pass", ["test"], [("2026-09-28T21:06:12+10:00", "check-gv0-classify.sh", "3b90f22ab")],
            "named check script re-run at the merge commit: 183 passed, 0 failed"),
           ("OD-71", ["7806", "abbe0a3ff59b1ef3569779c3c45f21df9cb455d5"], "2026-09-22T19:54:30Z",
            "unparsed verdict 5/5 (test)", ["test"],
            [("2026-09-29T01:49:51+10:00", "bash /var/tmp/xo-cvr/od71-recon.sh", "d6347beef")],
            "reconstructed, count differs (7 found, 5 claimed)")])
finally:
    if _old_plan is None:
        _os.environ.pop("NOSTROMO_MASTER_PLAN", None)
    else:
        _os.environ["NOSTROMO_MASTER_PLAN"] = _old_plan

# ================================================================================================
# BUILD TRAIN (2026-09-29): ONE measured run written by bin/nostromo-rerun-receipt.sh discharges
# SEVERAL claims. --claim-ref / --claimed-cmd repeat as ordered pairs; the command runs once and the
# wrapper writes one row per pair sharing run_id. Every RED arm below asserts the SPECIFIC refusal
# (the old wrapper also exits 2 on an unknown flag, which must not pass for these arms).
# ================================================================================================
with tempfile.TemporaryDirectory(dir="/var/tmp" if os.path.isdir("/var/tmp") else None) as _td:
    _td = pathlib.Path(_td)
    _tr = _td / "repo"
    _tr.mkdir()

    def _tg(*a):
        return _sp.run(["git", "-C", str(_tr), *a], capture_output=True, text=True, check=True).stdout.strip()

    _tg("init", "-q", "-b", "main"); _tg("config", "user.email", "t@t"); _tg("config", "user.name", "t")
    (_tr / "scripts").mkdir()
    for _nm in ("a", "b", "c"):
        (_tr / "scripts" / f"test-{_nm}.sh").write_text(f"echo 'suite {_nm}: 3 passed'\n")
    (_tr / "scripts" / "test-big.sh").write_text("echo 'test result: ok. 656 passed; 0 failed'\n")
    (_tr / "scripts" / "test-fail.sh").write_text("echo boom; exit 1\n")
    _tg("add", "-A"); _tg("commit", "-qm", "base")
    _base = _tg("rev-parse", "HEAD")
    # Two member PR branches off main, then a UNION train commit that MERGES both (not a squash).
    _tg("checkout", "-qb", "pr-a"); (_tr / "a.txt").write_text("a\n"); _tg("add", "-A"); _tg("commit", "-qm", "A")
    _ha = _tg("rev-parse", "HEAD")
    _tg("checkout", "-q", "main"); _tg("checkout", "-qb", "pr-b"); (_tr / "b.txt").write_text("b\n")
    _tg("add", "-A"); _tg("commit", "-qm", "B")
    _hb = _tg("rev-parse", "HEAD")
    _tg("checkout", "-q", "main"); _tg("checkout", "-qb", "train")
    _tg("merge", "-q", "--no-edit", _ha); _tg("merge", "-q", "--no-edit", _hb)
    _htrain = _tg("rev-parse", "HEAD")
    # An unrelated head the train does NOT contain.
    _tg("checkout", "-q", "main"); _tg("checkout", "-qb", "pr-x"); (_tr / "x.txt").write_text("x\n")
    _tg("add", "-A"); _tg("commit", "-qm", "X")
    _hx = _tg("rev-parse", "HEAD")
    _tg("checkout", "-q", "train")

    _CA, _CB, _CC = "bash scripts/test-a.sh", "bash scripts/test-b.sh", "bash scripts/test-c.sh"
    _TRAIN3 = ("set -o pipefail; rc=0; bash scripts/test-a.sh || rc=1; bash scripts/test-b.sh || rc=1; "
               "bash scripts/test-c.sh || rc=1; touch ran.marker; exit $rc")
    _n_log = [0]

    def _train(pairs, script, *extra, by="xo"):
        """pairs: [(ref, claimed_cmd, [extra per-pair flags])]. -> (rc, stderr, rows, ran)."""
        _n_log[0] += 1
        log = _td / f"train{_n_log[0]}.jsonl"
        marker = _tr / "ran.marker"
        if marker.exists():
            marker.unlink()
        argv = ["bash", str(_WRAPPER), "--by", by, "--tree", str(_tr), "--log", str(log), *extra]
        for ref, cc, more in pairs:
            argv += ["--claim-ref", ref, "--claimed-cmd", cc, *more]
        p = _sp.run(argv + ["--", "bash", "-c", script], capture_output=True, text=True)
        rows = [_json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        return p.returncode, p.stderr, rows, marker.exists()

    # T1 GREEN: one run, three claims -> three rows, ONE measurement.
    rc, err, rows, ran = _train([("7601", _CA, ["--claimed-by", "w1"]), ("7602", _CB, ["--claimed-by", "w2"]),
                                 ("7603", _CC, ["--claimed-by", "w3"])], _TRAIN3)
    check("TRAIN-GREEN a grouped run exits with the run's own code (rc 0) and runs once", (rc, ran), (0, True))
    check("TRAIN-GREEN2 ...and writes one row per pair, in order",
          [(r.get("claim_ref"), r.get("claimed_cmd"), r.get("claimed_by"), r.get("group_index")) for r in rows],
          [("7601", _CA, "w1", 1), ("7602", _CB, "w2", 2), ("7603", _CC, "w3", 3)])
    check("TRAIN-GREEN3 ...all sharing run_id, group_size, exit code, output hash, clone, HEAD and timing",
          len({(r.get("run_id"), r.get("group_size"), r.get("exit_code"), r.get("output_sha256"), r.get("clone"),
                r.get("head_sha"), r.get("duration_ms"), r.get("cmd")) for r in rows}) == 1
          and bool(rows) and bool(rows[0].get("run_id")) and rows[0].get("group_size") == 3, True)
    check("TRAIN-GREEN4 ...each row passes the oracle test on its own (usable, green)",
          [m._receipt_quality(r, r.get("exit_code")) for r in rows], ["green"] * 3)

    # T2 end to end: the real gate discharges each of the three PR claims from those three rows.
    def _tpr(num, cc, body="tests green"):
        return {"number": num, "headRefName": "prd-lane", "title": f"fix: lane work #{num}",
                "body": f"{body}\nran: {cc}", "mergedAt": _ago(hours=2),
                "mergeCommit": {"oid": f"{num:04d}abcdef0123"}, "statusCheckRollup": []}
    _P3 = [_tpr(7601, _CA), _tpr(7602, _CB), _tpr(7603, _CC)]
    rc, out, fnd = _gate(_P3, [])
    check("TRAIN-E2E-CONTROL three uncorroborated PR claims FAIL with no receipt (rc 1, 3 findings)",
          (rc, len(fnd)), (1, 3))
    rc, out, fnd = _gate(_P3, rows)
    check("TRAIN-E2E-GREEN one grouped run discharges each of the 3 claims (rc 0, no findings)", (rc, fnd), (0, []))
    rc, out, fnd = _gate(_P3, rows[:2])
    check("TRAIN-E2E-RED a row discharges only its OWN claim (#7603 without its row stays a finding)",
          (rc, [f.get("label") for f in fnd]), (1, ["PR #7603"]))
    rc, out, fnd = _gate(_P3, [dict(r, by="w1") for r in rows])
    check("TRAIN-E2E-RED2 independence is still per row (a lane re-run, claimant unknown -> rc 1)", rc, 1)

    # T3 C3 count check is NOT relaxed for a train: the tail is the whole run's.
    rc, err, crows, ran = _train([("7611", _CA, []), ("7612", "bash scripts/test-big.sh", [])],
                                 "set -o pipefail; bash scripts/test-a.sh; bash scripts/test-big.sh")
    _P74 = [_tpr(7611, _CA, "cargo test: 74 passed, 0 failed")]
    rc, out, fnd = _gate(_P74, crows)
    check("TRAIN-COUNT a member claiming 74 passed is NOT discharged by a train tail of 656 (rc 1)", rc, 1)
    check("TRAIN-COUNT2 ...reported as COUNT-MISMATCH naming the build train",
          "COUNT-MISMATCH PR #7611" in out and "build train" in out, True)
    rc, err, crows2, ran = _train([("7611", _CA, []), ("7612", "bash scripts/test-big.sh", [])],
                                  "set -o pipefail; bash scripts/test-big.sh; echo 'a: 74 passed'; bash scripts/test-a.sh")
    rc, out, fnd = _gate(_P74, crows2)
    check("TRAIN-COUNT-GREEN ...and is discharged when the train prints that member's own count (rc 0)", rc, 0)

    # T4 a failed train is a failure for EVERY member: no member is corroborated by it.
    rc, err, frows, ran = _train([("7601", _CA, []), ("7602", "bash scripts/test-fail.sh", [])],
                                 "set -o pipefail; rc=0; bash scripts/test-a.sh || rc=1; bash scripts/test-fail.sh || rc=1; exit $rc")
    check("TRAIN-FAIL a failing train exits 1 and records exit 1 on both rows",
          (rc, [r.get("exit_code") for r in frows]), (1, [1, 1]))
    rc, out, fnd = _gate(_P3[:1], frows)
    check("TRAIN-FAIL2 ...so it discharges no member, not even the one whose script passed (rc 1)", rc, 1)

    # T5 RED: a grouped run missing one claimed command is refused BEFORE it runs.
    rc, err, rows5, ran = _train([("7601", _CA, []), ("7602", _CB, []), ("7604", "bash scripts/test-d.sh", [])],
                                 _TRAIN3)
    check("TRAIN-RED-MISSING a train that does not run one claimed command is refused (rc 2), nothing ran",
          (rc, "does not run as a command in the train" in err, ran, len(rows5)), (2, True, False, 0))
    # T6 RED: mismatched pair counts.
    rc, err, rows6, ran = _train([("7601", _CA, []), ("7602", _CB, [])], _TRAIN3, "--claim-ref", "7603")
    check("TRAIN-RED-PAIRS 3 --claim-ref with 2 --claimed-cmd is refused (rc 2), nothing ran",
          (rc, "must come in pairs" in err, ran, len(rows6)), (2, True, False, 0))
    rc, err, rows6b, ran = _train([("7601", _CA, [])], _TRAIN3, "--claimed-cmd", _CB)
    check("TRAIN-RED-PAIRS2 1 --claim-ref with 2 --claimed-cmd is refused (rc 2), nothing ran",
          (rc, "must come in pairs" in err, ran, len(rows6b)), (2, True, False, 0))
    rc, err, rows6c, ran = _train([("7601", _CA, ["--claimed-by", "w1"]), ("7602", _CB, ["--claimed-by", "w2"]),
                                   ("7603", _CC, [])], _TRAIN3)
    check("TRAIN-RED-BY --claimed-by given 2 times for 3 pairs is refused (rc 2)",
          (rc, "given 2 times for 3 pairs" in err, ran), (2, True, False))
    # T7 RED: a self pair is refused before the train is spent.
    rc, err, rows7, ran = _train([("7601", _CA, ["--claimed-by", "w1"]), ("7602", _CB, ["--claimed-by", "xo"]),
                                  ("7603", _CC, ["--claimed-by", "w3"])], _TRAIN3)
    check("TRAIN-RED-SELF a pair whose claimant is the runner is refused (rc 3), nothing ran",
          (rc, "by == claimed-by" in err, ran, len(rows7)), (3, True, False, 0))
    # T8 member heads: an ancestor is accepted and recorded; a head the train lacks is refused.
    _two = [("7601", _CA, ["--member-head", _ha]), ("7602", _CB, ["--member-head", _hb])]
    _TRAIN2 = "set -o pipefail; rc=0; bash scripts/test-a.sh || rc=1; bash scripts/test-b.sh || rc=1; touch ran.marker; exit $rc"
    rc, err, hrows, ran = _train(_two, _TRAIN2)
    check("TRAIN-HEAD-GREEN member heads that the union tree contains are accepted (rc 0)", (rc, ran), (0, True))
    check("TRAIN-HEAD-GREEN2 ...and recorded as full shas on their own rows",
          [r.get("member_head") for r in hrows], [_ha, _hb])
    rc, err, hrows2, ran = _train([("7601", _CA, ["--member-head", _ha]), ("7602", _CB, ["--member-head", _hx[:9]])],
                                  _TRAIN2)
    check("TRAIN-HEAD-RED a member head that is NOT an ancestor of the tree HEAD is refused (rc 2), nothing ran",
          (rc, "not an ancestor of the tree's HEAD" in err, ran, len(hrows2)), (2, True, False, 0))
    rc, err, hrows3, ran = _train([("7601", _CA, ["--member-head", "HEAD"]), ("7602", _CB, ["--member-head", _hb])],
                                  _TRAIN2)
    check("TRAIN-HEAD-RED2 a ref name (HEAD) is not accepted as a member head (rc 2)",
          (rc, "must be a commit sha" in err, ran), (2, True, False))
    rc, err, hrows4, ran = _train([("7601", _CA, ["--member-head", _ha])], _TRAIN2)
    check("TRAIN-HEAD-RED3 --member-head on a single claim is checked the same way (ancestor: rc 0)",
          (rc, [r.get("member_head") for r in hrows4], "run_id" in (hrows4[0] if hrows4 else {})),
          (0, [_ha], False))
    # I7's own head check (not member_head) accepts a union train that MERGED the PR, and still
    # rejects a train that does not contain the PR head.
    _saved_dirs = m._REPO_DIRS
    m._REPO_DIRS = {"fx/train": str(_tr)}
    try:
        _hc = lambda h: {"number": 7601, "repo": "fx/train", "head_sha": h}
        check("TRAIN-I7HEAD each member's head is an ancestor of the train row's head_sha (no problem)",
              [m._head_problem(_hc(h), r) for h, r in zip((_ha, _hb), hrows)], ["", ""])
        check("TRAIN-I7HEAD-RED a PR head the train did not include is wrong-head for I7",
              m._head_problem(_hc(_hx), (hrows or [{}])[0]).startswith("wrong-head"), True)
        check("TRAIN-I7HEAD-IGNORES-MEMBER-HEAD a forged member_head does not change I7's verdict",
              m._head_problem(_hc(_hx), dict((hrows or [{}])[0], member_head=_hx)).startswith("wrong-head"), True)
    finally:
        m._REPO_DIRS = _saved_dirs
    # T9 the single-pair form writes exactly the row it always did: the same keys in the same order
    # and no train fields (a byte-for-byte before/after run is in the PR that added the train).
    _n_log[0] += 1
    _sl = _td / "single.jsonl"
    _sp_rc = _sp.run(["bash", str(_WRAPPER), "--claim-ref", "#7601", "--by", "xo", "--claimed-by", "w1",
                      "--claimed-cmd", _CA, "--tree", str(_tr), "--log", str(_sl), "--", "bash", "scripts/test-a.sh"],
                     capture_output=True, text=True).returncode
    _srow = [_json.loads(x) for x in _sl.read_text().splitlines()] if _sl.exists() else []
    check("TRAIN-SINGLE the single-pair form is unchanged: one row, the historic keys in order",
          (_sp_rc, [list(r.keys()) for r in _srow]),
          (0, [["ts", "claim_ref", "cmd", "exit_code", "by", "claimed_by", "independence", "oracle", "proves",
                "limits", "clone", "head_sha", "tree_prefix", "duration_ms", "output_sha256", "output_tail",
                "claimed_cmd", "oracle_mismatch", "note", "expect", "red_reproduced", "written_by"]]))
    check("TRAIN-SINGLE2 ...with the historic values",
          [(r["claim_ref"], r["cmd"], r["exit_code"], r["claimed_by"], r["independence"], r["claimed_cmd"],
            r["oracle_mismatch"], r["output_tail"]) for r in _srow],
          [("#7601", "bash scripts/test-a.sh", 0, "w1", "reproduced", _CA, False, "suite a: 3 passed")])

# ================================================================================================
# NO DATA (rerun-receipt-records-could-not-look, W-TOOLS 2026-09-28T22:21Z): `build-train.sh remote-run` exited 2
# ("could not look: commit ... is not in ...") before REMOTE-RUN START, so the claimed command never ran, and the
# wrapper wrote a measured exit-2 row that I7 read as a NEGATIVE re-run. A fixture remote-run shows both sides.
# ================================================================================================
with tempfile.TemporaryDirectory(dir="/var/tmp" if os.path.isdir("/var/tmp") else None) as _nd:
    _nd = pathlib.Path(_nd)
    (_nd / "build-train.sh").write_text(
        'if [ "$NDX" = ran ]; then echo "REMOTE-RUN START host=b sha=abc cmd=x" >&2; echo "1 failed"; exit 101; fi\n'
        'echo "remote-run: could not look: commit abc is not in /src/x (even after fetching origin)" >&2; exit 2\n')
    _ndl = _nd / "nd.jsonl"
    _ndrun = lambda mode: _sp.run(
        ["bash", str(_WRAPPER), "--claim-ref", "#7701", "--by", "xo", "--claimed-by", "w1", "--claimed-cmd",
         "bash scripts/test-a.sh", "--tree", str(_nd), "--log", str(_ndl), "--",
         "bash", "build-train.sh", "remote-run", "--sha", "abc", "--", "bash", "scripts/test-a.sh"],
        capture_output=True, text=True, env=dict(os.environ, NDX=mode))
    _p1 = _ndrun("look")
    _p2 = _ndrun("ran")
    _ndrows = [_json.loads(x) for x in _ndl.read_text().splitlines()] if _ndl.exists() else []
    check("NODATA a remote-run that exits before START is recorded as NO DATA: no exit_code, the runner's code kept, exit 2",
          (_p1.returncode, [(r.get("exit_code"), r.get("runner_exit_code"), bool(r.get("no_data"))) for r in _ndrows[:1]]),
          (2, [(None, 2, True)]))
    check("NODATA I7 reads the NO DATA row as unusable, never negative",
          m._receipt_quality(_ndrows[0], _ndrows[0].get("exit_code")) if _ndrows else None, "unusable")
    check("NODATA-RAN a remote-run that printed START and failed stays a measured negative (exit 101)",
          (_p2.returncode, [(r.get("exit_code"), "no_data" in r) for r in _ndrows[1:2]]), (101, [(101, False)]))

# ================================================================================================
# UNION TRAIN (the samplecluster train; panelwf8fa802:M3/M12, panelwf77a890:K0, panelwfdc88d0:M4, panelwfa722de:M4,
# panelwf8cf64f:M5, panelwfc6a618:K1): its receipts record head_sha = the union commit, which exists only in
# the train's clone; they are written before the merge; the result files carry members {pr, sha} and
# union_sha but no steps; the command is `cargo xtask ci`. Each arm below read FAIL on the old gate.
# ================================================================================================
from datetime import datetime as _udt, timedelta as _utd, timezone as _utz
with tempfile.TemporaryDirectory() as _ud:
    _ud = pathlib.Path(_ud)
    _ug, _ue = str(_ud / "train-clone"), str(_ud / "exec-clone")
    def _ugit(repo, *a): return _sp.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout.strip()
    def _ucommit(repo, name, msg):
        with open(os.path.join(repo, name), "a") as fh:
            fh.write(msg + "\n")
        _ugit(repo, "add", name); _ugit(repo, "commit", "-q", "-m", msg)
        return _ugit(repo, "rev-parse", "HEAD")
    _sp.run(["git", "init", "-q", "-b", "main", _ug], check=True)
    _ugit(_ug, "config", "user.email", "t@t"); _ugit(_ug, "config", "user.name", "t")
    _ub = _ucommit(_ug, "base", "base")
    _ugit(_ug, "checkout", "-q", "-b", "pr"); _uh = _ucommit(_ug, "pr.txt", "pr head")
    _ugit(_ug, "checkout", "-q", "main")
    _sp.run(["git", "clone", "-q", _ug, _ue], check=True)   # the exec clone has the PR head, not the union
    _ugit(_ue, "config", "user.email", "t@t"); _ugit(_ue, "config", "user.name", "t")
    _ugit(_ue, "merge", "-q", "--squash", "origin/pr"); _ugit(_ue, "commit", "-q", "-m", "squash (#7801)")
    _ums = _ugit(_ue, "rev-parse", "HEAD")
    _ugit(_ug, "merge", "-q", "--no-ff", "-m", "union", "pr"); _uu = _ugit(_ug, "rev-parse", "HEAD")
    _ugit(_ug, "checkout", "-q", "-b", "other", _ub); _uo = _ucommit(_ug, "o.txt", "union without the PR")
    _ugit(_ug, "checkout", "-q", "main")
    _saved = (m._REPO_DIRS, m._pr_code_roots, m._TRAIN_RESULTS, os.environ.get("BUILD_TRAIN_DIR"))
    m._REPO_DIRS = {"fx/u": _ue}
    m._pr_code_roots = lambda c: None
    _merged_at = _udt.now(_utz.utc) - _utd(hours=1)
    def _uc(**kw):
        c = {"number": 7801, "repo": "fx/u", "head_sha": _uh, "merge_sha": _ums, "label": "PR #7801",
             "claimant": None, "refs": ["7801", _ums], "ts_dt": _merged_at, "kinds": ["test"], "phrase": "x",
             "text": "cargo xtask ci: 22 step(s), 0 failed; 12/12 pass", "count_text": None}
        c.update(kw)
        return c
    def _ur(head=_uu[:8], clone=_ug, before=True, by="xo", cmd="cargo xtask ci"):
        return {"refs": ["7801"], "exit_code": 0, "by": by,
                "ts": _merged_at - _utd(minutes=5) if before else _merged_at + _utd(minutes=5),
                "raw": {"head_sha": head, "clone": clone, "claimed_cmd": cmd, "cmd": "remote_cargo -- " + cmd,
                        "tree_prefix": "", "written_by": "bin/nostromo-rerun-receipt.sh", "exit_code": 0}}
    try:
        check("UNION-HEAD the union commit resolves in the receipt's own clone: verified",
              m._head_check(_uc(), {"head_sha": _uu[:8], "clone": _ug}), ("", True))
        check("UNION-HEAD-RED without that clone the exec clone cannot resolve the union (not verified)",
              (m._head_check(_uc(), {"head_sha": _uu[:8]})[0][:12], m._head_check(_uc(), {"head_sha": _uu[:8]})[1]),
              ("unverifiable", False))
        check("UNION-HEAD-RED a union in that clone WITHOUT the PR head is wrong-head",
              m._head_problem(_uc(), {"head_sha": _uo[:8], "clone": _ug}).startswith("wrong-head"), True)
        _ok = lambda c, g: m._discharge(c, g, set(), [], [], [], [], [])[0]
        check("PRE-MERGE a receipt 5 min BEFORE the merge, on a union git shows holds the PR, corroborates",
              _ok(_uc(), [_ur()]), True)
        check("PRE-MERGE-RED the same receipt with its union unresolvable still predates the claim: no",
              _ok(_uc(), [_ur(clone="")]), False)
        check("PRE-MERGE-RED a receipt before the merge on a union without the PR: no",
              _ok(_uc(), [_ur(head=_uo[:8])]), False)
        check("XTASK-KINDS `cargo xtask ci` performs test, clippy and fmt",
              m._receipt_kinds({"claimed_cmd": "cargo xtask ci"}), {"test", "clippy", "fmt"})
        check("XTASK-KINDS-CONTROL another xtask subcommand performs none of them",
              m._receipt_kinds({"claimed_cmd": "cargo xtask codegen --check"}) & {"test", "clippy", "fmt"}, set())
        (_ud / "train" / "results").mkdir(parents=True)
        os.environ["BUILD_TRAIN_DIR"] = str(_ud / "train")
        def _uw(verdict="green", rc=0, sha=_uh, union=_uu):
            (_ud / "train" / "results" / "train-u.json").write_text(_json.dumps(
                {"train_id": "train-u", "base_sha": _ub, "union_sha": union, "rc": rc, "verdict": verdict,
                 "members": [{"pr": 7801, "sha": sha, "lane": "samplecluster8", "alone_rc": None}]}))
            (_ud / "train" / "results" / "train-u.merge.json").write_text(_json.dumps(
                {"train_id": "train-u", "verdict": verdict, "decisions": [
                    {"pr": 7801, "sha": sha, "lane": "samplecluster8", "decision": "merged", "merge_sha": _ums}]}))
            m._TRAIN_RESULTS = None
        _uw()
        check("UNION-TRAIN a green union with this PR as a member + its measured receipt corroborates the test claim",
              bool(m._train_corroboration(_uc(), [_ur()])), True)
        check("UNION-TRAIN-RED with no receipt of that union, nothing is corroborated",
              m._train_corroboration(_uc(), []), None)
        check("UNION-TRAIN-RED a receipt of ANOTHER union does not count",
              m._train_corroboration(_uc(), [_ur(head=_uo[:8])]), None)
        check("UNION-TRAIN-RED a lane receipt is not independent when the branch names no claimant",
              m._train_corroboration(_uc(), [_ur(by="samplecluster8")]), None)
        check("UNION-TRAIN-RED a kind `cargo xtask ci` does not run (shellcheck) stays owed",
              m._train_corroboration(_uc(kinds=["shellcheck"]), [_ur()]), None)
        check("UNION-TRAIN-RED a review verdict is never train-corroborated",
              m._train_corroboration(_uc(kinds=["review", "test"]), [_ur()]), None)
        _uw(verdict="red: 1 failed", rc=1)
        check("UNION-TRAIN-RED a red union clears nothing", m._train_corroboration(_uc(), [_ur()]), None)
        _uw(sha=_uo)
        check("UNION-TRAIN-RED a union whose member is another head (and no merge of this one) clears nothing",
              m._train_corroboration(_uc(merge_sha="f" * 40), [_ur()]), None)
        check("UNION-TRAIN-MERGE ...but the train's merge decision for this PR at its merge commit does",
              bool(m._train_corroboration(_uc(), [_ur()])), True)
        os.environ.pop("BUILD_TRAIN_DIR", None)
        _rd = _ud / "rep"; _rd.mkdir()
        (_rd / "floor-config.json").write_text(_json.dumps({"build_train_dir": str(_ud / "train")}))
        _saved_rd = m.lib.reports_dir
        m.lib.reports_dir = lambda: _rd
        try:
            check("TRAIN-DIR floor-config build_train_dir is read when BUILD_TRAIN_DIR is unset",
                  m._train_dir(), _ud / "train")
            os.environ["BUILD_TRAIN_DIR"] = str(_ud / "env-train")
            check("TRAIN-DIR BUILD_TRAIN_DIR still overrides floor-config", m._train_dir(), _ud / "env-train")
            os.environ.pop("BUILD_TRAIN_DIR", None)
            (_rd / "floor-config.json").write_text("{}")
            check("TRAIN-DIR neither set: sampleproject's /var/tmp/build-train", m._train_dir(),
                  pathlib.Path("/var/tmp/build-train"))
        finally:
            m.lib.reports_dir = _saved_rd
    finally:
        m._REPO_DIRS, m._pr_code_roots, m._TRAIN_RESULTS = _saved[:3]
        if _saved[3] is None:
            os.environ.pop("BUILD_TRAIN_DIR", None)
        else:
            os.environ["BUILD_TRAIN_DIR"] = _saved[3]

if failures:
    print("\nSELFTEST FAILED:")
    print("\n".join(failures))
    sys.exit(1)
print("\nclaim-vs-rerun selftest: ALL PASS")
sys.exit(0)
