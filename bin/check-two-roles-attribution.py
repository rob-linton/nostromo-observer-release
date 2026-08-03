#!/usr/bin/env python3
"""Do ssh records carry a ROLE, and does any driver-role ssh exist?

Operator ruling, 2026-08-01 22:57: "there is TWO roles, a client and a support
instance. The client commands CAN be done over SSH to mimic a client authorising
stuff and bootstrapping stuff, the driver (support instance) cannot, and if they
do it should be lodged as a bug."

So the invariant is NOT `ssh == 0`. It is `driver-role ssh == 0`, which is
unmeasurable until ssh records carry a role at all.

WHY THIS FILE EXISTS -- it replaces a stored sentence. The ledger entry read
    echo 'UNKNOWN: role attribution field does not exist on ssh records yet --
          audit wf_29eb4ec1-7fa is determining the exact field'; exit 2
That is a narration of a workflow that finished long ago, frozen into a gate. It
would have kept printing "the audit is determining the field" for as long as the
ledger existed, including after the field shipped -- so the one event it exists
to detect is the one event it could never report. Second instance of this exact
defect found in the ledger on 2026-08-02; see check-adh-critical-path-steps.py
for the first.

SUBJECT: THE RUN UNDER TEST, NOT THE ARCHIVE. Both corpora are enumerated to FIND
the newest artifact, and then only that artifact is judged -- every *audit*.ndjson
in it, because driver records live in driver-audit.ndjson. `--artifact <dir>` names
one explicitly; `--all-history` scans everything for forensics and says so. See
select() for why the archive must not be the subject.

Exit 0  ssh records carry a role AND zero driver-role ssh
Exit 1  at least one driver-role ssh -- the operator's "lodge it as a bug" case
        OR attribution is PARTIAL (see the contract note below)
Exit 2  CANNOT TELL -- no ssh records at all, or NONE carries a role field

## PART 3 OF REMEDY 1 (2026-08-03): the arms, because nobody had watched this work

This gate has returned 2 on every run it has ever made, and that is the whole
problem: **a gate that has only ever returned CANNOT-TELL is a gate nobody has
seen work.** Measured today: 1032 ssh records across 65 audit files, zero
unparseable, and zero carrying a real role -- 442 stamped `unattributed`, 590
with no role key at all because the scp emitter omits the field. `ADH_SSH_ROLE`
exists at `adh-audit-log.sh:865` and `:868` and at NONE of the thirty-eight
`audit_ssh*` call sites.

sampleproject3 lands parts 1 and 2 (the call sites, and the scp emitter). Part 3 is
proving THIS returns 0 and 1 once data arrives -- against SYNTHETIC fixtures,
never the live corpus, because the live corpus can produce exactly one answer, so
an arm pointed at it would be green or red for reasons unrelated to the arm.

## The one contract change, stated rather than slipped in

PARTIAL ATTRIBUTION NOW RETURNS 1, NOT 2. It previously returned 2 with the
reasoning "it is a claim about 27% of the evidence, not about the invariant" --
true of the DRIVER-SSH invariant, and beside the point once the emitter
demonstrably works. If some records carry a real role, the stamping mechanism is
live, so an unstamped record is a MISSED CALL SITE: a measured defect in the
emitter, not an unreadable corpus. That is a finding, and findings are exit 1.

It is self-ratcheting, which is what makes it safe: with zero records stamped
(today) the "none carries a role" branch fires first and returns 2; during and
after the rollout, partial returns 1 naming the unstamped count; only full
attribution can reach 0 or the driver check.

RESERVATION, recorded because it is the cost: if parts 1 and 2 land incrementally
rather than together, this reds during a correct in-progress migration -- Rule 4
territory, and a gate that reds on correct work gets switched off. Accepted here
because sampleproject3 lands both parts as one change, so partial should never be a
resting state. If it becomes one, raise it rather than loosening the floor.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import glob
import json
import os
import sys
import tempfile

ROOTS = [
    os.path.expanduser("~/src/sampleproject*/adh-clusters/*"),
    os.path.expanduser("~/src/sampleproject*/dist/adh-evidence-*"),
]
# Any of these appearing on a record is an attempt at role attribution.
ROLE_KEYS = ("role", "actor_role", "actor", "performed_by", "origin_role")
DRIVER = {"driver", "support", "support_instance", "ExampleCompany"}

# SENTINELS MEANING "NOT ATTRIBUTED". These are the ABSENCE of a role wearing the
# shape of one, and a bare `if v:` truthiness test counts them as attribution.
# CORRECTED 2026-08-02, hours after this file was written, by an adversarial
# verify pass. Measured over both corpora, the role values on ssh records are
# EXACTLY: {"unattributed": 186, "<absent>": 494} -- so every single "attributed"
# record carried the sentinel and NONE carried a real role, while this script
# printed "186 carry a role". Worse than a cosmetic miscount: had the launcher
# stamped the sentinel on all 680, with_role would have equalled ssh_total and
# the check would have printed MET -- a clean pass on the operator's two-role
# invariant at the exact moment attribution became universally absent. A gate
# that goes green when its subject vanishes is the vacuity defect, and this file
# already carried a warning about it three paragraphs up.
NOT_A_ROLE = {"unattributed", "unknown", "unset", "none", "null", "n/a", "-", "?"}


def artifact_dirs(roots):
    """Every artifact directory carrying at least one audit file, OLDEST FIRST.

    Ordered by the newest audit file each one holds, not by directory mtime: a
    directory's mtime moves when anything is written beside the artifact, and the
    records are the subject.
    """
    dirs = []
    for root in roots:
        for d in sorted(glob.glob(root)):
            files = glob.glob(os.path.join(d, "*audit*.ndjson"))
            if files:
                dirs.append((max(os.path.getmtime(f) for f in files), d))
    return [d for _, d in sorted(dirs)]


def _has_ssh(d):
    """Does this artifact carry anything this gate can attribute?"""
    for path in glob.glob(os.path.join(d, "*audit*.ndjson")):
        for line in open(path, errors="replace"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("stream") == "ssh" or r.get("transport") == "ssh":
                return True
    return False


def select(roots, artifact=None, all_history=False):
    """(dirs, how) — WHAT THIS GATE JUDGES, and it is not the archive.

    THE DEFECT THIS FIXES, and it would have made every arm below pointless.
    Scanning both corpora wholesale meant judging 1032 historical ssh records that
    CAN NEVER GAIN A ROLE — those runs are over. So the gate was structurally
    incapable of returning anything but CANNOT-TELL, no matter how completely
    Remedy 1 parts 1 and 2 worked: run 31 could stamp every record perfectly and
    the archive would still drag the total to partial. All three two-role ledger
    directives would have read UNKNOWN forever.

    A gate that can only ever answer CANNOT-TELL is the same defect it exists to
    catch. So the subject is THE RUN UNDER TEST — the newest artifact — and the
    archive is available only on request, for forensics, clearly labelled as not
    the invariant.
    """
    if artifact:
        return [artifact], f"explicit artifact {os.path.basename(artifact.rstrip('/'))}"
    dirs = artifact_dirs(roots)
    if all_history:
        return dirs, f"ALL HISTORY ({len(dirs)} artifacts) — forensics, NOT the invariant"
    if not dirs:
        return [], "no artifact found"

    # NEWEST-BY-MTIME IS NOT ENOUGH, measured 2026-08-03. The two newest artifacts
    # were 12-record stubs carrying ZERO ssh records (and `run_end`, so completion
    # does not discriminate), while the real latest run — run30, 148 records, 88 ssh
    # — sat behind them. Judging a stub means CANNOT-TELL forever for a reason that
    # has nothing to do with attribution: the same disease one layer over.
    #
    # So the subject is the newest artifact that HAS ssh records to attribute, and
    # anything newer that was passed over is COUNTED AND NAMED. A silent filter is
    # an unauditable subject, and if a future run legitimately contains no ssh at
    # all, the operator must be able to see that it was skipped rather than wonder
    # why the verdict is stale. `--artifact <dir>` is the interface for naming the
    # subject exactly; this default is a convenience that must never mislead.
    with_ssh = [d for d in dirs if _has_ssh(d)]
    if not with_ssh:
        return dirs[-1:], (f"newest artifact {os.path.basename(dirs[-1].rstrip('/'))} "
                           f"— NO artifact in the tree carries an ssh record")
    chosen = with_ssh[-1]
    skipped = len(dirs) - 1 - dirs.index(chosen)
    how = f"the run under test: {os.path.basename(chosen.rstrip('/'))}"
    if skipped:
        names = ", ".join(os.path.basename(d.rstrip("/")) for d in dirs[dirs.index(chosen) + 1:][:3])
        how += (f" ({skipped} newer artifact(s) passed over as carrying NO ssh record: "
                f"{names}{'…' if skipped > 3 else ''} — pass --artifact to judge one)")
    return [chosen], how


def scan(dirs):
    """Walk the given artifact directories and return the counts."""
    ssh_total = 0
    with_role = 0
    driver_rows = []
    key_hits = {}
    unparseable = 0

    for d in dirs:
            for path in sorted(glob.glob(os.path.join(d, "*audit*.ndjson"))):
                for n, line in enumerate(open(path, errors="replace"), 1):
                    if not line.strip():
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        unparseable += 1      # counted, never silently dropped
                        continue
                    if r.get("stream") != "ssh" and r.get("transport") != "ssh":
                        continue
                    ssh_total += 1
                    for k in ROLE_KEYS:
                        v = r.get(k)
                        if v and str(v).strip().lower() not in NOT_A_ROLE:
                            with_role += 1
                            key_hits[k] = key_hits.get(k, 0) + 1
                            if str(v).strip().lower() in DRIVER:
                                driver_rows.append(
                                    f"{os.path.basename(d)}:{os.path.basename(path)}:{n} {k}={v}")
                            break

    return {"ssh_total": ssh_total, "with_role": with_role,
            "driver_rows": driver_rows, "key_hits": key_hits,
            "unparseable": unparseable}


def verdict(s):
    """(exit_code, lines). Split from main() so an arm can drive it with fixtures."""
    out = []
    ssh_total, with_role = s["ssh_total"], s["with_role"]

    if s["unparseable"]:
        out.append(f"note: {s['unparseable']} unparseable line(s) skipped — counted, not hidden.")

    if ssh_total == 0:
        out.append("CANNOT TELL: the artifact judged carries zero ssh records — nothing to attribute.")
        return 2, out

    if with_role == 0:
        out.append(f"CANNOT TELL: {ssh_total} ssh record(s), NONE carries a real role "
                   f"in any of {ROLE_KEYS} (a sentinel such as 'unattributed' is the "
                   f"absence of a role, not a value of one).")
        out.append("  The invariant is `driver-role ssh == 0`, not `ssh == 0`. Until a role is")
        out.append("  stamped at the call site it is unmeasurable — and a DEFAULT would be worse")
        out.append("  than nothing: defaulting to 'client' zeroes the invariant by fiat.")
        return 2, out

    out.append(f"{ssh_total} ssh record(s); {with_role} carry a REAL role {s['key_hits']}; "
               f"{ssh_total - with_role} unattributed (absent key or an explicit "
               f"'unattributed'-class sentinel — both count as NOT attributed)")

    # A MEASURED VIOLATION OUTRANKS AN INCOMPLETE ONE. A driver-role ssh is the
    # operator's "lodge it as a bug" case and is reported as itself, even while
    # other records are still unstamped.
    if s["driver_rows"]:
        out.append(f"VIOLATED: {len(s['driver_rows'])} driver-role ssh record(s) — the operator's "
                   f"'lodge it as a bug' case:")
        for row in s["driver_rows"][:20]:
            out.append(f"    {row}")
        if with_role < ssh_total:
            out.append(f"  (attribution is also PARTIAL: {ssh_total - with_role} unstamped)")
        return 1, out

    if with_role < ssh_total:
        # See the contract note in the header.
        out.append(f"VIOLATED: attribution is PARTIAL — {ssh_total - with_role} of {ssh_total} "
                   f"ssh record(s) carry no role.")
        out.append("  This is NOT a claim that the two-role invariant is broken; it is a claim")
        out.append("  that it cannot be answered, and that the reason is a MISSED CALL SITE — the")
        out.append("  emitter is stamping other records, so the mechanism works and these were")
        out.append("  skipped. An unattributed record is exactly where a driver-role ssh would")
        out.append("  hide, so a clean answer over a subset must never round up to a pass.")
        return 1, out

    out.append(f"MET: all {ssh_total} ssh record(s) carry a role and none is driver.")
    return 0, out


# ─── self-test ────────────────────────────────────────────────────────────────
# SYNTHETIC FIXTURES ONLY. The live corpus has zero stamped records, so it can
# produce exactly one verdict; an arm pointed at it would be green or red for
# reasons that have nothing to do with the arm. That is the trap that made the
# first falsification of check-super-tick-digests-nonempty.py vacuous.

def _mk(root, name, records):
    d = os.path.join(root, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "audit.ndjson"), "w") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
    return [d]


def _ssh(role=None, key="role", stream="ssh"):
    r = {"stream": stream, "transport": "ssh", "verbatim": "ls"}
    if role is not None:
        r[key] = role
    return r


def _selftest():
    res = []

    def arm(label, got, want):
        ok = got == want
        res.append(ok)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if not ok:
            print(f"          got {got!r}  want {want!r}")

    # ARM 1 — MET. THE BASELINE, and the verdict this gate has NEVER returned:
    # prove it can reach 0 at all. Without it, every arm below is satisfied by a
    # checker that simply never passes.
    with tempfile.TemporaryDirectory() as t:
        code, lines = verdict(scan(_mk(t, "run1", [_ssh("client")] * 3)))
        arm("MET: every record stamped, none driver -> 0", code, 0)
        arm("...and it says MET", any(l.startswith("MET:") for l in lines), True)

    # ARM 2 — VIOLATED on the operator's actual case.
    with tempfile.TemporaryDirectory() as t:
        code, lines = verdict(scan(_mk(t, "run1", [_ssh("client"), _ssh("driver"), _ssh("client")])))
        arm("VIOLATED: one driver-role ssh -> 1", code, 1)
        arm("...and it names the lodge-it-as-a-bug case",
            any("lodge it as a bug" in l for l in lines), True)

    # ARM 3 — PARTIAL must not round up. This is the direction that would hide a
    # driver ssh in the unstamped remainder.
    with tempfile.TemporaryDirectory() as t:
        code, lines = verdict(scan(_mk(t, "run1", [_ssh("client"), _ssh("client"), _ssh(None)])))
        arm("VIOLATED: one unattributed among stamped -> 1, never 0", code, 1)
        arm("...and it says PARTIAL", any("PARTIAL" in l for l in lines), True)

    # ARM 4 — nothing to attribute.
    with tempfile.TemporaryDirectory() as t:
        arm("CANNOT-TELL: zero ssh records -> 2",
            verdict(scan(_mk(t, "run1", [{"stream": "note", "reason": "x"}])))[0], 2)

    # ARM 5 — today's real state: records exist, none stamped.
    with tempfile.TemporaryDirectory() as t:
        arm("CANNOT-TELL: records but none stamped -> 2",
            verdict(scan(_mk(t, "run1", [_ssh(None), _ssh(None)])))[0], 2)

    # ARM 6 — the sentinel is the ABSENCE of a role, not a value of one. If this
    # regresses, a launcher stamping 'unattributed' everywhere reads MET.
    with tempfile.TemporaryDirectory() as t:
        arm("CANNOT-TELL: 'unattributed' is not attribution -> 2",
            verdict(scan(_mk(t, "run1", [_ssh("unattributed")] * 2)))[0], 2)
    with tempfile.TemporaryDirectory() as t:
        arm("VIOLATED: a sentinel among real roles is PARTIAL, not a pass -> 1",
            verdict(scan(_mk(t, "run1", [_ssh("client"), _ssh("unattributed")])))[0], 1)

    # ARM 7 — every driver synonym and every role key. A vocabulary that silently
    # narrowed would let a driver ssh through under a name nobody checked.
    for syn in sorted(DRIVER):
        with tempfile.TemporaryDirectory() as t:
            arm(f"VIOLATED: driver synonym '{syn}' is caught -> 1",
                verdict(scan(_mk(t, "run1", [_ssh("client"), _ssh(syn)])))[0], 1)
    for key in ROLE_KEYS:
        with tempfile.TemporaryDirectory() as t:
            arm(f"VIOLATED: driver found under role key '{key}' -> 1",
                verdict(scan(_mk(t, "run1", [_ssh("driver", key=key)])))[0], 1)

    # ARM 8 — an scp record reaches this gate by TRANSPORT, not stream. That is the
    # 590-record half parts 1+2 are fixing; if the filter ever narrows to
    # `stream == ssh` they vanish and the total silently shrinks.
    with tempfile.TemporaryDirectory() as t:
        arm("VIOLATED: a driver-role SCP record is not missed -> 1",
            verdict(scan(_mk(t, "run1",
                             [_ssh("client"), _ssh("driver", stream="scp")])))[0], 1)

    # ARM 9 — a malformed line is counted, not silently dropped.
    with tempfile.TemporaryDirectory() as t:
        d = os.path.join(t, "run1")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "audit.ndjson"), "w") as fh:
            fh.write(json.dumps(_ssh("client")) + "\n")
            fh.write("{not json\n")
        arm("an unparseable line is COUNTED",
            scan([os.path.join(t, "run1")])["unparseable"], 1)

    # ARM 10 — driver records live in driver-audit.ndjson, so a glob matching only
    # audit.ndjson would miss the entire driving half.
    with tempfile.TemporaryDirectory() as t:
        d = os.path.join(t, "run1")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "audit.ndjson"), "w").write(json.dumps(_ssh("client")) + "\n")
        open(os.path.join(d, "driver-audit.ndjson"), "w").write(json.dumps(_ssh("driver")) + "\n")
        arm("VIOLATED: driver-audit.ndjson is scanned too -> 1",
            verdict(scan([os.path.join(t, "run1")]))[0], 1)


    # ── ARMS 11-15: THE SUBJECT ───────────────────────────────────────────────────
    # Added after the scoping fix. Arms 1-10 all judge one directory, so NONE of them
    # could have caught a gate pointed at the wrong corpus — the defect that would
    # have kept all three ledger directives UNKNOWN forever while every arm passed.

    # ARM 11 — THE ONE THAT MATTERS. A perfectly stamped run under test must read MET
    # even with an unstamped archive sitting beside it. Under the old whole-corpus
    # scan this returned 2 (or 1 once partial became a finding) and could never be 0.
    with tempfile.TemporaryDirectory() as t:
        old = os.path.join(t, "run01"); os.makedirs(old)
        open(os.path.join(old, "audit.ndjson"), "w").write(
            "\n".join(json.dumps(_ssh(None)) for _ in range(50)) + "\n")
        os.utime(os.path.join(old, "audit.ndjson"), (1, 1))          # unambiguously older
        new = os.path.join(t, "run02"); os.makedirs(new)
        open(os.path.join(new, "audit.ndjson"), "w").write(
            "\n".join(json.dumps(_ssh("client")) for _ in range(3)) + "\n")
        dirs, how = select([os.path.join(t, "run*")])
        arm("SUBJECT: the newest artifact is chosen, not the archive",
            os.path.basename(dirs[0]), "run02")
        arm("MET: a stamped run under test is NOT poisoned by an unstamped archive",
            verdict(scan(dirs))[0], 0)
        # ...and the archive really would have poisoned it, so the arm above is not vacuous.
        arm("CONTROL: --all-history over the same tree does NOT read MET",
            verdict(scan(select([os.path.join(t, "run*")], all_history=True)[0]))[0], 1)
        arm("...and the subject is named in the output", "run02" in how, True)

    # ARM 12 — an explicitly named artifact overrides the newest.
    with tempfile.TemporaryDirectory() as t:
        a = os.path.join(t, "run01"); os.makedirs(a)
        open(os.path.join(a, "audit.ndjson"), "w").write(json.dumps(_ssh("driver")) + "\n")
        b = os.path.join(t, "run02"); os.makedirs(b)
        open(os.path.join(b, "audit.ndjson"), "w").write(json.dumps(_ssh("client")) + "\n")
        dirs, _ = select([os.path.join(t, "run*")], artifact=a)
        arm("--artifact names the subject explicitly", verdict(scan(dirs))[0], 1)

    # ARM 13 — an empty tree is CANNOT-TELL, never a pass.
    with tempfile.TemporaryDirectory() as t:
        dirs, how = select([os.path.join(t, "run*")])
        arm("no artifact at all -> empty selection", dirs, [])
        arm("...and it says so", "no artifact" in how, True)

    # ARM 14 — a directory with no audit file is not an artifact.
    with tempfile.TemporaryDirectory() as t:
        os.makedirs(os.path.join(t, "run01"))
        open(os.path.join(t, "run01", "notes.txt"), "w").write("x")
        arm("a dir with no audit file is not selected",
            select([os.path.join(t, "run*")])[0], [])


    # ── ARMS 15-17: NEWEST-WITH-SSH, AND THE SKIP IS AUDITABLE ────────────────────
    # Measured 2026-08-03: the two newest artifacts in the real tree were 12-record
    # stubs with ZERO ssh records, so plain newest-by-mtime pointed the gate at
    # something it could never attribute. Arms 11-14 did not catch it because every
    # fixture they build has ssh records in every artifact.
    with tempfile.TemporaryDirectory() as t:
        real = os.path.join(t, "run01"); os.makedirs(real)
        open(os.path.join(real, "audit.ndjson"), "w").write(json.dumps(_ssh("client")) + "\n")
        os.utime(os.path.join(real, "audit.ndjson"), (1, 1))
        stub = os.path.join(t, "run02"); os.makedirs(stub)
        open(os.path.join(stub, "audit.ndjson"), "w").write(
            json.dumps({"stream": "note", "reason": "aborted"}) + "\n")
        dirs, how = select([os.path.join(t, "run*")])
        arm("SUBJECT: a newer artifact with NO ssh record is not the subject",
            os.path.basename(dirs[0]), "run01")
        arm("...and the skip is NAMED, never silent", "passed over" in how and "run02" in how, True)
        arm("...and the real artifact is still judged", verdict(scan(dirs))[0], 0)

    # ARM 17 — if NOTHING in the tree carries an ssh record, do not pretend: fall back
    # to the newest and say plainly that no artifact has one.
    with tempfile.TemporaryDirectory() as t:
        for n in ("run01", "run02"):
            d = os.path.join(t, n); os.makedirs(d)
            open(os.path.join(d, "audit.ndjson"), "w").write(
                json.dumps({"stream": "note", "reason": "x"}) + "\n")
        dirs, how = select([os.path.join(t, "run*")])
        arm("no artifact anywhere has an ssh record -> says so", "NO artifact" in how, True)
        arm("...and the verdict is CANNOT-TELL, not a pass", verdict(scan(dirs))[0], 2)

    # Floor on the harness: an arm list that shrank silently is a self-test that
    # stopped testing. RAISE THIS when you add arms.
    if len(res) < 35:
        print(f"\nCANNOT-TELL: only {len(res)} arms ran; the harness has lost arms")
        return 2
    print(f"\n{sum(res)}/{len(res)} arms passed")
    return 0 if all(res) else 1


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        return _selftest()
    artifact = None
    if "--artifact" in args:
        artifact = args[args.index("--artifact") + 1]
    dirs, how = select(ROOTS, artifact=artifact, all_history="--all-history" in args)
    # ALWAYS say what was judged. A gate that does not name its subject cannot be
    # audited, and this one's subject is the whole point of the fix.
    print(f"subject: {how}")
    if not dirs:
        print("CANNOT TELL: no artifact directory carries an audit file — nothing to judge.")
        return 2
    code, lines = verdict(scan(dirs))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
