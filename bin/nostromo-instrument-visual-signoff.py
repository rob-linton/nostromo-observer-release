#!/usr/bin/env python3
"""I16 `visual-signoff` — a merged UI PR the XO never LOOKED at.

THE DIRECTIVE THIS ENCODES (CLAUDE.md DIRECTIVE #4, operator 2026-09-07)
    "No UX work is done until the orchestrator has OPENED the render and the
     design and compared them BY EYE ... region by region, in its own words."
    The operator asked "confirm you as the XO are visually comparing the mock
    against the developed code" and the honest answer was no: nine PRs of parity
    work had shipped, a route-level register had been re-run personally and
    relayed, and the two images had never been opened. The operator opened them
    and immediately saw the mockup delineates every section with a solid purple
    band while production applies it inconsistently.

    NO COUNT AND NO ROUTE CHECK CAN EVER SEE A PURPLE BAR.

WHY I3 DOES NOT ALREADY COVER THIS
    I3 `ux-render-signoff` asserts a render EXISTS and binds to a commit
    containing the PR. It cannot assert that anyone OPENED it. A render nobody
    looked at signs off exactly as well as one that was studied — the
    measuring-the-adjacent-property defect, sitting inside the instrument built
    to prevent it. I3 measures "was it rendered"; this measures "is there a
    record of the XO's own eyes on it". Both are needed; neither implies the other.

WHERE THE RECORD LIVES, AND WHY (a decision, with the evidence)
    reports/visual-signoff/pr-<N>.json  — TRACKED IN THE REPO.

    NOT `ORCHESTRATOR_STATUS.md`, which is where the XO writes it today, for two
    independent disqualifying reasons:
      * it is GITIGNORED (.gitignore:51), so it has no history and does not exist
        in any other clone; and
      * it is REWRITTEN EVERY TICK, so an observation recorded at tick N is gone
        at tick N+1. It cannot answer "was PR #412 looked at?" ten minutes later,
        which is precisely the question. A per-tick scratchpad cannot be a
        per-PR record.
    NOT `reports/orchestrator/`, which is also gitignored (.gitignore:42): durable
    across ticks, but invisible to every other clone and to review. I3 had to grow
    multi-root scanning to cope with exactly that.
    `reports/visual-signoff/` is NOT ignored. So the record is versioned (git says
    when it was written and in which commit), reviewable in a diff, present in
    every clone, and survives compaction, restarts and OOM kills. It becomes
    evidence in the repo, like a test.

THE RECORD SHAPE
    {"pr": 412,
     "pr_head_sha": "<a commit this repo can resolve>",
     "compared": {"design":     {"path": "...", "sha256": "..."},
                  "production": {"path": "...", "sha256": "..."}},
     "observations": [
       {"region": "pane-grid", "verdict": "differs",
        "saw": "the mockup fills the section header with a solid purple band; "
               "production leaves this region with no band at all"},
       ...]}
    `verdict` is one of differs | matches | exceeds | by_decision. Per the
    directive's step 3 and step 4, `exceeds` (production has a block the mockup
    never drew) and `by_decision` (a genuine design tension) are OPERATOR
    decisions, so each requires a non-empty `operator_decision` string — they may
    never be quietly closed by a worker or by the XO.

HOW A REAL OBSERVATION IS TOLD FROM BOX-TICKING
    You cannot check that someone LOOKED. You can check the record has the SHAPE
    of having looked, and — the part that matters — you can make the cheap fakes
    fail. Five mechanical filters, each aimed at a specific way of faking:
      1. PIXEL BINDING     both images must exist AND hash to the recorded
                           sha256. A record written without the renders in hand
                           cannot carry their hashes, and a record whose images
                           have since changed no longer describes those pixels.
      2. BREADTH           >= MIN_REGIONS distinct regions (default 3). One
                           observation is an impression, not a region-by-region
                           comparison.
      3. TEMPLATE COLLAPSE strip the region name, digits and punctuation from each
                           `saw`. If two normalise to the SAME string, the record
                           is a loop over a fixed sentence ("the <X> region matches
                           the mockup") and FAILS. This is the direct answer to
                           "do not make it satisfiable by a template".
      4. ATTRIBUTE FLOOR   each `saw` must name a VISUAL attribute (band, fill,
                           colour, spacing, alignment, hierarchy, weight, present/
                           absent, ...). The directive's own discriminator: a
                           finding phrased as a count ("register says 4 open")
                           does NOT satisfy it; "the section band is missing on the
                           pane-grid region" does.
      5. CROSS-PR NOVELTY  the same normalised sentence may not discharge two
                           different PRs. Boilerplate that survives one PR is
                           caught the moment it is reused.

WHAT THIS CHECK DOES **NOT** ESTABLISH — read this before trusting a green
    * It does NOT prove anyone looked. It proves a record exists with the shape of
      having looked. Those are different claims and only the second is mechanical.
    * It does NOT prove the observations are TRUE. A sincere but mistaken
      observation passes. A fabricated but well-shaped one passes.
    * It does NOT prove the two images depict this PR's surface, or that the
      production shot post-dates the merge. It proves they exist, are hashed, and
      that the record names a commit this repo can resolve.
    * It is DEFEATABLE by anyone willing to write distinct, region-specific,
      attribute-naming prose per PR and never reuse it. That is the point: it
      raises faking from "paste a string" to "write a different lie every time",
      while making FORGETTING — the actual failure that occurred — mechanically
      visible and loud. Forgetting is what happened; forgetting is what this stops.

NON-VACUITY (the roll-up treats VACUOUS as a FAILURE)
    `checked` is the number of merged UI PRs actually found in the window. Zero UI
    PRs is NOT a pass — it is VACUOUS, exit 2, like gh failing or returning no
    `files` arrays. An empty reports/visual-signoff/ is NOT vacuous: that is the
    violation itself and reports FAIL.

ENV KNOBS
    NOSTROMO_VISUAL_WINDOW_H    merge window in hours        (default 24)
    NOSTROMO_VISUAL_MIN_REGIONS distinct regions required    (default 3)
    NOSTROMO_VISUAL_DIR         record dir (default <repo>/reports/visual-signoff)
    NOSTROMO_VISUAL_PR_LIMIT    `gh pr list --limit`         (default 40)
    NOSTROMO_GH_TIMEOUT_S       gh subprocess timeout        (default 60)
    NOSTROMO_REPO_ROOT / NOSTROMO_INSTRUMENTS_DIR  (see nostromo-instrument-lib.py)

EXIT: 0 pass · 1 fail (a UI PR with no/《inadequate》record) · 2 vacuous.
Read-only: runs `gh pr list` + `git cat-file`, hashes files, opens nothing else.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import hashlib
import importlib.util
import json
import os
import pathlib
import re
import sys

IDENT = "I16"
SLUG = "visual-signoff"

try:
    _p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s)
    _s.loader.exec_module(lib)
except Exception as _e:  # pragma: no cover
    print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: cannot load "
          f"nostromo-instrument-lib.py ({_e}) — instrument is not measuring.")
    sys.exit(2)

VERDICTS = {"differs", "matches", "exceeds", "by_decision"}
NEEDS_OPERATOR = {"exceeds", "by_decision"}

# A visual attribute vocabulary. Naming one is the floor for "this is a LOOK and
# not a register reading". Deliberately broad — the filter that does the real work
# against templates is COLLAPSE (3), not this one.
ATTRS = (
    "band", "bar", "fill", "colour", "color", "purple", "hue", "tint", "shade",
    "spacing", "space", "gap", "margin", "padding", "inset", "gutter",
    "align", "alignment", "position", "placement", "order", "stack", "row",
    "column", "grid", "layout", "hierarchy", "weight", "bold", "size", "scale",
    "font", "type", "typography", "uppercase", "case", "border", "outline",
    "rule", "divider", "header", "footer", "corner", "radius", "shadow",
    "contrast", "opacity", "faint", "solid", "missing", "absent", "present",
    "empty", "blank", "truncat", "clip", "overflow", "wrap", "cut", "width",
    "height", "tall", "wide", "narrow", "icon", "badge", "pill", "chip", "card",
    "panel", "tile", "label", "text",
)
COUNTY = re.compile(r"\b(register|count|open|closed|divergence|rows?|items?)\b", re.I)


def sha256(path: pathlib.Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def normalise(saw: str, region: str) -> str:
    """Strip the region name, digits and punctuation.

    This is the anti-template core: a record generated by looping a fixed
    sentence over region names collapses to ONE string here, and duplicates are
    then a finding. Real observations of different regions do not collapse.
    """
    s = (saw or "").lower()
    for tok in re.split(r"[^a-z0-9]+", (region or "").lower()):
        if len(tok) > 2:
            s = s.replace(tok, " ")
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"[^a-z]+", " ", s)
    return " ".join(s.split())


def record_findings(pr: int, rec: dict, repo: pathlib.Path, min_regions: int) -> list:
    """Every reason THIS record fails to evidence a region-by-region look."""
    out = []

    def bad(kind, why, **extra):
        out.append({"kind": kind, "pr": pr, "why": why, **extra})

    # --- 1. pixel binding -------------------------------------------------
    comp = rec.get("compared")
    if not isinstance(comp, dict) or not {"design", "production"} <= set(comp):
        bad("no_images_compared",
            "the record names no design/production image pair — nothing was compared")
    else:
        for side in ("design", "production"):
            e = comp.get(side)
            if not isinstance(e, dict) or not e.get("path"):
                bad("image_missing", f"`compared.{side}` names no path", side=side)
                continue
            p = pathlib.Path(e["path"])
            if not p.is_absolute():
                p = repo / p
            if not p.is_file():
                bad("image_absent", f"`compared.{side}` -> {e['path']} is not on disk; "
                                    f"a record cannot describe pixels that are not there",
                    side=side, path=str(e["path"]))
                continue
            want, got = (e.get("sha256") or "").strip().lower(), sha256(p)
            if not want:
                bad("image_unhashed",
                    f"`compared.{side}` carries no sha256 — the record is not bound to "
                    f"any particular pixels", side=side)
            elif got != want:
                bad("image_hash_mismatch",
                    f"`compared.{side}` hash {want[:12]} != file {(got or '?')[:12]} — the "
                    f"record describes different pixels than the file now holds", side=side)

    # the record must name a commit this repo can resolve
    sha = (rec.get("pr_head_sha") or "").strip()
    if not sha:
        bad("no_commit", "the record names no pr_head_sha, so it is not bound to a version")
    else:
        rc, _, _ = lib.run(["git", "cat-file", "-t", sha], cwd=repo)
        if rc != 0:
            bad("unresolvable_commit", f"pr_head_sha {sha[:12]} does not resolve in this repo")

    # --- 2. breadth -------------------------------------------------------
    obs = rec.get("observations")
    if not isinstance(obs, list) or not obs:
        bad("no_observations", "the record carries no observations at all")
        return out

    regions = [str(o.get("region") or "").strip() for o in obs if isinstance(o, dict)]
    distinct = {r.lower() for r in regions if r}
    if len(distinct) < min_regions:
        bad("too_few_regions",
            f"{len(distinct)} distinct region(s) observed, need >= {min_regions} — "
            f"an impression is not a region-by-region comparison",
            regions=sorted(distinct))

    seen_norm: dict[str, str] = {}
    for o in obs:
        if not isinstance(o, dict):
            bad("malformed_observation", "an observation is not an object")
            continue
        region, saw = str(o.get("region") or "").strip(), str(o.get("saw") or "").strip()
        verdict = str(o.get("verdict") or "").strip().lower()
        if not region:
            bad("observation_without_region", "an observation names no region")
        if verdict not in VERDICTS:
            bad("bad_verdict", f"region {region!r}: verdict {verdict!r} is not one of "
                               f"{sorted(VERDICTS)}", region=region)
        elif verdict in NEEDS_OPERATOR and not str(o.get("operator_decision") or "").strip():
            # Directive steps 3 + 4: exceeding the design, or a genuine design
            # tension, is the OPERATOR's call and may never be quietly closed.
            bad("operator_decision_missing",
                f"region {region!r}: verdict {verdict!r} requires operator_decision — "
                f"the directive makes this an operator call, never a quiet close",
                region=region)

        if len(saw) < 25:
            bad("observation_too_thin",
                f"region {region!r}: {len(saw)} chars is not a description of what was seen",
                region=region, saw=saw[:80])
            continue

        low = saw.lower()
        # --- 4. attribute floor -----------------------------------------
        if not any(a in low for a in ATTRS):
            bad("no_visual_attribute",
                f"region {region!r}: names no visual attribute — this reads as a register "
                f"result, not a look ({saw[:70]!r})", region=region)
        elif COUNTY.search(saw) and sum(c.isdigit() for c in saw) >= 1 \
                and not any(a in low for a in ATTRS[:40]):
            bad("count_not_a_look",
                f"region {region!r}: this is a count, and a count cannot see a colour band",
                region=region)

        # --- 3. template collapse ---------------------------------------
        n = normalise(saw, region)
        if n and n in seen_norm:
            bad("template_collapse",
                f"regions {seen_norm[n]!r} and {region!r} carry the SAME sentence once the "
                f"region name is removed — this is a loop over a fixed string, not a look",
                region=region, twin=seen_norm[n])
        elif n:
            seen_norm[n] = region
    return out


def main() -> None:
    window_h = max(0, lib.env_int("NOSTROMO_VISUAL_WINDOW_H", 24))
    min_regions = max(1, lib.env_int("NOSTROMO_VISUAL_MIN_REGIONS", 3))
    pr_limit = max(1, lib.env_int("NOSTROMO_VISUAL_PR_LIMIT", 40))
    gh_timeout = max(5, lib.env_int("NOSTROMO_GH_TIMEOUT_S", 60))

    repo = lib.repo_root()
    vdir = pathlib.Path(os.environ.get("NOSTROMO_VISUAL_DIR") or (repo / "reports" / "visual-signoff"))

    cmd = ["gh", "pr", "list", "--state", "merged", "--limit", str(pr_limit),
           "--json", "number,title,mergedAt,files"]
    inputs = [f"gh:{' '.join(cmd)} (cwd={repo})", f"records:{vdir}"]

    rc, out, err = lib.run(cmd, cwd=repo, timeout=gh_timeout)
    if rc != 0:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"gh pr list failed (rc={rc}): "
                           f"{(err or out or 'no output').strip()[:160]}")
        return
    try:
        prs = json.loads(out)
    except Exception as exc:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"gh returned unparseable JSON ({exc})")
        return
    if not isinstance(prs, list) or not prs:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason="gh returned 0 merged PRs — nothing to classify")
        return
    if not any(isinstance(p, dict) and isinstance(p.get("files"), list) for p in prs):
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason="gh returned PRs but no `files` arrays — UI classification "
                           "is impossible, so this is not-measuring, not zero")
        return

    def is_ui(p):
        for f in p.get("files") or []:
            path = (f.get("path") if isinstance(f, dict) else str(f)) or ""
            if (path.startswith("term/lib/") or "/ui/" in path or "viewer/" in path
                    or path.endswith((".dart", ".html", ".css", ".js", ".mjs"))):
                return True
        return False

    import time
    cutoff = time.time() - window_h * 3600
    ui = []
    for p in prs:
        if not isinstance(p, dict) or not is_ui(p):
            continue
        e = lib.parse_ts(p.get("mergedAt"))
        if e is None:
            continue
        from datetime import timezone
        if e.tzinfo is None:
            e = e.replace(tzinfo=timezone.utc)
        if e.timestamp() >= cutoff:
            ui.append(p)

    if not ui:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"no merged UI PR in the last {window_h}h — there was nothing "
                           f"to have looked at, so this proves nothing")
        return

    findings: list = []
    seen_sentences: dict[str, int] = {}   # normalised sentence -> first PR that used it
    for p in sorted(ui, key=lambda x: x.get("number") or 0):
        num = p.get("number")
        rec_path = vdir / f"pr-{num}.json"
        if not rec_path.is_file():
            findings.append({
                "kind": "never_looked", "pr": num, "title": (p.get("title") or "")[:90],
                "expected": str(rec_path),
                "why": "a merged UI PR with NO record of the XO's own region-by-region "
                       "observations. I3 can only say a render exists; nothing says anyone "
                       "opened it.",
            })
            continue
        rec = lib.read_json(rec_path)
        if not isinstance(rec, dict):
            findings.append({"kind": "record_unreadable", "pr": num,
                             "why": f"{rec_path} is missing/unparseable"})
            continue
        findings.extend(record_findings(num, rec, repo, min_regions))

        # --- 5. cross-PR novelty -----------------------------------------
        for o in rec.get("observations") or []:
            if not isinstance(o, dict):
                continue
            n = normalise(str(o.get("saw") or ""), str(o.get("region") or ""))
            if not n:
                continue
            if n in seen_sentences and seen_sentences[n] != num:
                findings.append({
                    "kind": "recycled_across_prs", "pr": num,
                    "region": o.get("region"), "first_seen_pr": seen_sentences[n],
                    "why": f"this observation already discharged PR #{seen_sentences[n]} — "
                           f"a sentence reused across PRs is boilerplate, not a look",
                })
            else:
                seen_sentences.setdefault(n, num)

    detail = (f"{len(ui)} merged UI PR(s) in {window_h}h; "
              f"{sum(1 for f in findings if f.get('kind') == 'never_looked')} with no record; "
              f"{len(findings)} finding(s).")
    lib.emit(ident=IDENT, slug=SLUG, checked=len(ui), findings=findings,
             detail=detail[:140], inputs=inputs)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        try:
            lib.vacuous(ident=IDENT, slug=SLUG,
                        reason=f"instrument crashed before it could measure: "
                               f"{type(e).__name__}: {e}", inputs=["<crash>"])
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: crashed ({e})")
            sys.exit(2)
