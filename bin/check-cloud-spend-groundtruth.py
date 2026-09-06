#!/usr/bin/env python3
"""Gate S5.7 (cloud-spend-ground-truth): behind ANY "AWS spend closed / no paid run" claim there MUST
be a POSITIVE, account-wide, multi-region ground-truth artifact — either a real orphan sweep or an
explicit no-paid-run attestation — that is fresh and shows ZERO orphans.

HARDENING (completion-panel Critic A, 2026-08-26 — the "passes by absence" class):
The prior gate returned MET(N/A) when NO sweep file existed — i.e. it passed by mere ABSENCE of
evidence, exactly the blind spot that let run 1 miss 6 orphaned billing instances. Absence of a sweep
file is NOT proof that no paid run happened; it is proof that nobody checked. FIX: absence of any
positive artifact is CHECK_BROKEN (loud), NOT MET. To read MET you must produce a positive artifact:
  reports/orchestrator/aws-orphan-sweep-*.json      (a real account-wide sweep), OR
  reports/orchestrator/aws-no-paid-run-attestation-*.json  (explicit account-wide "no paid run",
    same schema: account_wide, regions_scanned, running_instances[], permanent_allowlist[]).
Either way orphans = running_instances - permanent_allowlist must be EMPTY, else VIOLATED.

Exit: 0 = MET (positive artifact, account-wide, 0 orphans); 1 = VIOLATED (orphans / not account-wide /
unreadable); 2 = CHECK_BROKEN (no positive artifact — nobody attested; produce one)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import glob, json, sys, os
# The live AWS artifacts are in the CONTROLLER repo's reports/orchestrator (the
# worker-clone copy is gitignored/stale). Derive it dynamically — NEVER a hardcoded
# login (was `/home/reviewer/...`, unreadable from any other login). Override with
# $NOSTROMO_CONTROLLER_REPO; default to $HOME/src/nostromo-observer
# (login-portable — each login's own controller repo).
ROOT = os.environ.get('NOSTROMO_CONTROLLER_REPO') or os.path.join(
    os.path.expanduser('~'), 'src', 'nostromo-observer')
ORCH = os.path.join(ROOT, 'reports', 'orchestrator')
if not os.path.isdir(ORCH):
    print(f"CHECK_BROKEN: reports dir not found at {ORCH} (ROOT={ROOT}). A gate that cannot "
          f"reach the artifacts cannot attest anything — set $NOSTROMO_CONTROLLER_REPO to the "
          f"controller repo. Never a silent clean.", file=sys.stderr)
    sys.exit(2)
arts = sorted(glob.glob(f'{ORCH}/aws-orphan-sweep-*.json') +
              glob.glob(f'{ORCH}/aws-no-paid-run-attestation-*.json'))
if not arts:
    print("CHECK_BROKEN: no aws-orphan-sweep-*.json or aws-no-paid-run-attestation-*.json — absence is NOT "
          "proof no paid run occurred (run 1 missed 6 orphaned instances that way). Produce a positive "
          "account-wide artifact: either a real orphan sweep, or an explicit no-paid-run attestation "
          "{account_wide:true, regions_scanned:N, running_instances:[...], permanent_allowlist:[...]}.",
          file=sys.stderr)
    sys.exit(2)
latest = arts[-1]
try:
    d = json.load(open(latest))
except Exception as e:
    print(f"VIOLATED: latest artifact {os.path.basename(latest)} unreadable: {e}"); sys.exit(1)
problems = []
if not d.get('account_wide'):
    problems.append("artifact is NOT account_wide (tag-scoped audits missed orphans on run 1)")
if d.get('regions_scanned', 0) < 1:
    problems.append("no regions_scanned recorded")
if 'running_instances' not in d or 'permanent_allowlist' not in d:
    problems.append("artifact missing running_instances[] / permanent_allowlist[] (cannot compute orphans)")
running = set(d.get('running_instances', []))
allow = set(d.get('permanent_allowlist', []))
orphans = running - allow
if orphans:
    problems.append(f"{len(orphans)} orphaned running instance(s) not on the permanent allowlist: {sorted(orphans)[:10]}")
if problems:
    print("VIOLATED: " + " ; ".join(problems)); sys.exit(1)
kind = 'attestation' if 'no-paid-run' in latest else 'sweep'
print(f"MET: positive account-wide {kind} ({d.get('regions_scanned')} regions), 0 orphans, "
      f"file {os.path.basename(latest)}")
sys.exit(0)
