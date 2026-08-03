#!/usr/bin/env python3
"""Ledger directive: super-tick-digest-is-non-empty

The operator-facing hourly digest is the primary durable narrative surface. On
2026-08-02 FOUR consecutive digests (2032, 2132, 2212, 2232) were written as
zero-byte files and nothing noticed for four hours.

Root cause, verified empirically by the adversary panel:

    open(p,'w').write(open(p).read().replace('@NOW@', now))

CPython evaluates the RECEIVER first. `open(p,'w')` truncates the file to 0
bytes; only then is the argument `open(p).read()` evaluated, which now reads an
empty file and writes an empty string back. The heredoc content written moments
earlier is destroyed. The safe form is two statements:

    s = open(p).read().replace('@NOW@', now)
    open(p,'w').write(s)

The defect was intermittent hand-transcription and SELF-HEALED BY LUCK, not by a
fix — so a mechanical floor is required, not a resolution to be careful.

Exit contract (never collapse cannot-tell into pass or fail):
  0 MET          every digest examined is non-empty, and every premise was readable
  1 VIOLATED     at least one zero-byte digest, or a live truncate-before-read recipe
  2 CANNOT-TELL  a premise could not be examined (no digests, or the source file absent)

A measured VIOLATED outranks CANNOT-TELL: a proven zero-byte digest must not be
hidden behind "and also I could not read the command file".

## AUDIT 2026-08-03 — six defects found and fixed, listed because the reasons outlive them

1. THE SOURCE-HAZARD SCAN COULD VANISH SILENTLY. `if os.path.exists(src)` left
   `danger = 0` when the file was missing or renamed, and the success line then
   printed "no truncate-before-read recipe remains" — an assertion about a file
   that had never been opened. Could-not-look folded into pass, inside the very
   sentence claiming the check. Now CANNOT-TELL.

2. THE REGEX HAS NEVER HAD A SUBJECT, AND IS AIMED AT THE WRONG SURFACE.
   Measured: `.nostromo-review-agent/commands/super-tick.md` contains ZERO `open(...,'w')`
   recipes of any kind, zero pathlib equivalents, and zero regex hits. The
   docstring above says the defect was "intermittent hand-transcription" — a
   one-liner typed at a terminal. No regex over a committed command file can see
   that. The scan is kept because a recipe COULD land in the file and it is cheap,
   but it is now stated for what it is: a narrow net over one surface, not a
   guarantee about how the digest gets written. The success message no longer
   claims more than was checked.

3. MIN_BYTES WAS INERT. Measured over 1223 digests: ZERO fall between 1 and 199
   bytes. Median 3201B, p25 2397B. The stub branch had never fired and could only
   ever catch near-zero files that the `n == 0` branch already catches. The floor
   is retained (a future partial write could land anywhere) but the check now
   REPORTS when the floor is unexercised, so nobody reads an untested net as a
   passing one. Raising it to ~1000B would fire on 22 existing digests — a live
   judgement for the operator, deliberately not made here.

4. THE PATHS WERE RELATIVE, so the answer depended on the caller's cwd. From /tmp
   this returned CANNOT-TELL having examined nothing; every other instrument in
   this rack derives its root from `__file__`. It does now too.

5. A DIGEST VANISHING BETWEEN glob AND getsize CRASHED TO EXIT 1. A race or a
   permission error raised FileNotFoundError/OSError uncaught, and a traceback
   exits 1 — a could-not-look reported as a VIOLATION. Now counted and reported
   as unreadable, which is CANNOT-TELL.

6. THERE WAS NO SELF-TEST, and the first falsification attempt was VACUOUS: it
   returned exit 1 with AND without the synthetic mutation, because 8 real
   zero-byte digests already exist in the corpus, so both arms were red for
   reasons unrelated to the mutation. That is the two-arm trap — a pre/post pair
   cannot distinguish "the change worked" from "both arms were broken". The
   self-test below runs against SYNTHETIC fixture roots, never the live corpus,
   and carries a BASELINE arm (a healthy root must return 0) so a checker that
   fails everything cannot masquerade as a working one.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import glob
import os
import re
import sys
import tempfile

MIN_BYTES = 200  # a digest below this is a stub, not a report. See audit note 3.

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIGEST_GLOB = "reports/orchestrator/super-tick-*-[0-9][0-9][0-9][0-9].md"
SOURCE_REL = ".nostromo-review-agent/commands/super-tick.md"

# The truncate-before-read family. Broadened after measuring the original against
# realistic variants: it matched the documented form but MISSED an `encoding=`
# kwarg, mode `'wt'`, and one wrapping call — each of which destroys the file
# identically. The pathlib equivalent has the same receiver-first semantics.
HAZARD_PATTERNS = (
    # open(p,'w'[,...]).write( [f(] open(
    r"open\s*\([^)]*['\"]w[tb+]?['\"][^)]*\)\s*\.write\s*\(\s*(?:[A-Za-z_][\w.]*\s*\(\s*)?open\s*\(",
    # Path(p).write_text( [f(] Path(
    r"Path\s*\([^)]*\)\s*\.write_text\s*\(\s*(?:[A-Za-z_][\w.]*\s*\(\s*)?Path\s*\(",
)

# The canonical defect, kept verbatim so the self-test can prove the regex still
# matches the thing it was written for. If someone "simplifies" the pattern, the
# arm reds instead of the net going quietly slack.
CANONICAL_HAZARD = "open(p,'w').write(open(p).read().replace('@NOW@', now))"


def find_hazards(text):
    return sum(len(re.findall(p, text)) for p in HAZARD_PATTERNS)


def scan(repo):
    """(exit_code, lines). Split from main() so the self-test can drive fixtures."""
    out = []
    paths = sorted(glob.glob(os.path.join(repo, DIGEST_GLOB)))

    # NON-VACUITY TEETH: a scan that matches nothing must never pass trivially.
    if not paths:
        out.append(f"CANNOT-TELL: no super-tick digests under {repo} — nothing to examine.")
        out.append("  This check reports success only when it has something to check.")
        return 2, out

    empty, stub, unreadable, ok = [], [], [], 0
    for p in paths:
        try:
            n = os.path.getsize(p)
        except OSError as e:
            # A file that disappeared between glob and stat, or one we may not read.
            # Either way it is UNEXAMINED, which is not the same as intact.
            unreadable.append((p, str(e)))
            continue
        if n == 0:
            empty.append((p, n))
        elif n < MIN_BYTES:
            stub.append((p, n))
        else:
            ok += 1

    out.append(f"digests examined: {len(paths)} | non-empty: {ok} | "
               f"stub(<{MIN_BYTES}B): {len(stub)} | ZERO-BYTE: {len(empty)} | "
               f"unreadable: {len(unreadable)}")

    # THE FLOOR REPORTS ITS OWN EXERCISE. An untested net must not read as a
    # passing one — see audit note 3.
    if not stub and not empty:
        out.append(f"  note: the {MIN_BYTES}B floor caught nothing in this run; measured over the "
                   f"live corpus it has never fired (0 of 1223 digests fall in 1..{MIN_BYTES - 1}), "
                   f"so treat it as a near-zero net, not as evidence of content quality")

    # THE SOURCE SCAN IS A PREMISE, SO ITS ABSENCE IS CANNOT-TELL, NOT CLEAN.
    src = os.path.join(repo, SOURCE_REL)
    source_readable, danger = False, 0
    if os.path.exists(src):
        try:
            danger = find_hazards(open(src, errors="ignore").read())
            source_readable = True
        except OSError as e:
            out.append(f"  SOURCE UNREADABLE: {src} ({e})")
    if danger:
        out.append(f"  SOURCE HAZARD: {danger} truncate-before-read recipe(s) in {SOURCE_REL}")

    for p, _ in empty:
        out.append(f"  ZERO BYTES: {p}")
    for p, n in stub:
        out.append(f"  STUB ({n}B): {p}")
    for p, e in unreadable[:10]:
        out.append(f"  UNREADABLE: {p} ({e})")

    # ORDER IS LOAD-BEARING: a measured violation outranks a could-not-look.
    if empty:
        out.append(f"VIOLATED: {len(empty)} operator-facing digest(s) are zero bytes — the narrative")
        out.append("          was destroyed at write time. The structured JSONL rows may still")
        out.append("          survive; what is lost is the operator-facing report.")
        return 1, out
    if danger:
        out.append("VIOLATED: the digests survived, but a truncate-before-read recipe is still in the")
        out.append("          command file and will destroy a future digest. Use two statements.")
        return 1, out
    if stub:
        out.append(f"VIOLATED: {len(stub)} digest(s) under {MIN_BYTES} bytes — written but empty of content.")
        return 1, out
    if unreadable:
        out.append(f"CANNOT-TELL: {len(unreadable)} digest(s) could not be examined. Not a pass.")
        return 2, out
    if not source_readable:
        out.append(f"CANNOT-TELL: every digest carries content, but {SOURCE_REL} could not be read,")
        out.append("             so the truncate-before-read recipe was NOT checked. Saying MET here")
        out.append("             would assert a scan that never ran.")
        return 2, out

    out.append(f"MET: {len(paths)} digests all carry content, and no truncate-before-read recipe")
    out.append(f"     appears in {SOURCE_REL}. NOTE: that file is the only surface scanned — a")
    out.append("     one-liner typed at the terminal is out of this check's reach by construction.")
    return 0, out


# ─── self-test ────────────────────────────────────────────────────────────────
# Synthetic roots ONLY. The live corpus holds 8 real zero-byte digests, so any arm
# run against it is red for reasons unrelated to the mutation — which is exactly
# how the first falsification attempt came out vacuous.

def _mk(root, digests, source=None):
    d = os.path.join(root, "reports", "orchestrator")
    os.makedirs(d, exist_ok=True)
    for i, size in enumerate(digests):
        with open(os.path.join(d, "super-tick-2026-08-03-%04d.md" % (1000 + i)), "w") as fh:
            fh.write("x" * size)
    if source is not None:
        s = os.path.join(root, ".nostromo-review-agent", "commands")
        os.makedirs(s, exist_ok=True)
        open(os.path.join(s, "super-tick.md"), "w").write(source)
    return root


def _selftest():
    res = []

    def arm(label, got, want):
        ok = got == want
        res.append(ok)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if not ok:
            print(f"          got {got!r}  want {want!r}")

    SAFE = "s = open(p).read()\nopen(p,'w').write(s)\n"

    # BASELINE FIRST. Without it, a checker that failed everything would satisfy
    # every negative arm below and look like a working one.
    with tempfile.TemporaryDirectory() as t:
        arm("BASELINE healthy root -> 0", scan(_mk(t, [3000, 3000], SAFE))[0], 0)
    with tempfile.TemporaryDirectory() as t:
        arm("RED a zero-byte digest -> 1", scan(_mk(t, [3000, 0], SAFE))[0], 1)
    with tempfile.TemporaryDirectory() as t:
        arm("RED a stub digest -> 1", scan(_mk(t, [3000, 50], SAFE))[0], 1)
    with tempfile.TemporaryDirectory() as t:
        arm("RED the canonical hazard in source -> 1",
            scan(_mk(t, [3000], CANONICAL_HAZARD))[0], 1)
    with tempfile.TemporaryDirectory() as t:
        # THE DEFECT THIS AUDIT FOUND: source absent used to read as MET.
        c, lines = scan(_mk(t, [3000], None))
        arm("source file ABSENT -> 2, never MET", c, 2)
        arm("...and it says the scan did not run",
            any("NOT checked" in l for l in lines), True)
    with tempfile.TemporaryDirectory() as t:
        arm("no digests at all -> 2", scan(_mk(t, [], SAFE))[0], 2)
    with tempfile.TemporaryDirectory() as t:
        # A measured violation must outrank a could-not-look.
        arm("zero-byte digest AND absent source -> 1 (violation dominates)",
            scan(_mk(t, [0], None))[0], 1)

    # The regex must still match what it was written for, and must not fire on the
    # safe form. A net that stops matching is worse than no net.
    arm("regex matches the canonical hazard", find_hazards(CANONICAL_HAZARD), 1)
    arm("regex ignores the SAFE two-statement form", find_hazards(SAFE), 0)
    for label, snip in (
        ("double quotes", 'open(p, "w").write(open(p).read())'),
        ("encoding kwarg", "open(p,'w',encoding='utf-8').write(open(p).read())"),
        ("mode 'wt'", "open(p,'wt').write(open(p).read())"),
        ("one wrapping call", "open(p,'w').write(str(open(p).read()))"),
        ("pathlib equivalent", "Path(p).write_text(Path(p).read_text())"),
    ):
        arm(f"regex catches variant: {label}", find_hazards(snip) >= 1, True)

    if len(res) < 15:
        print(f"\nCANNOT-TELL: only {len(res)} arms ran; the harness has lost arms")
        return 2
    print(f"\n{sum(res)}/{len(res)} arms passed")
    return 0 if all(res) else 1


def main():
    if "--self-test" in sys.argv[1:]:
        return _selftest()
    code, lines = scan(REPO)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
