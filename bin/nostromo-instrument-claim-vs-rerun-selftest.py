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
import pathlib
import sys

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-claim-vs-rerun.py")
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
check("hand-typed exit 0 is unmeasured", m._receipt_quality({"exit_code": 0}, 0), "unmeasured")
check("hand-typed CORROBORATED verdict is unmeasured",
      m._receipt_quality({"verdict": "CORROBORATED"}, None), "unmeasured")
check("measured exit 0 is green", m._receipt_quality(dict(WR, exit_code=0), 0), "green")
check("measured exit 1 is negative", m._receipt_quality(dict(WR, exit_code=1), 1), "negative")
check("measured self-receipt is unusable",
      m._receipt_quality(dict(WR, exit_code=0, independence="self"), 0), "unusable")
check("measured oracle-mismatch is unusable",
      m._receipt_quality(dict(WR, exit_code=0, oracle_mismatch=True), 0), "unusable")
check("measured row with no exit_code is unusable", m._receipt_quality(dict(WR), None), "unusable")

if failures:
    print("\nSELFTEST FAILED:")
    print("\n".join(failures))
    sys.exit(1)
print("\nclaim-vs-rerun selftest: ALL PASS")
sys.exit(0)
