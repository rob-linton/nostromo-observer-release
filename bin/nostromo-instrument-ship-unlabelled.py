#!/usr/bin/env python3
"""I13 `ship-unlabelled` — a docked ship with NO LABEL.

WHAT IT DETECTS
  A ship that is docked and answering, but has no name on the wall. The console
  derives a card's `label` as `callsign -> nickname -> None` (`server.rs::ship_label`,
  empty strings counting as absent), so a null label means BOTH identity sources are
  missing at once: the ship's broker has no `NOSTROMO_CALLSIGN` in its process env,
  AND the dock supplied no nickname.

WHY IT NEEDS ITS OWN INSTRUMENT (it is not covered by I6)
  I6 `fleet-inbox-live` finds ships with PENDING QUESTIONS and ships reading
  `online` over stale/unidentified data. It is structurally blind to this one, and
  the reason is worth stating exactly, because it is the whole argument for I11:

      A ship with no callsign CANNOT ASK. `broker/src/mcp.rs` reads the callsign
      from the process env and passes it to `questions.rs::ask`, which refuses an
      empty one outright (`Err("callsign-required")`). Confirmed end-to-end on two
      brokers built from ONE binary, differing only in their env:
          no NOSTROMO_CALLSIGN -> {"ok":false,"error":"callsign-required"}
          NOSTROMO_CALLSIGN set -> {"ok":true,"id":"RIGSHIP-q1"}

  So the nameless ship never raises a question, and an instrument that looks for
  pending questions will report a clean zero forever. The quietest ship in the
  fleet is the one nothing is watching. That is what this measures.

  It is also distinct from a GHOST record (I6): a ghost has no `instance_id` — the
  dock never bound. This ship's dock bound fine. It simply has no name.

THE NON-VACUITY REQUIREMENT (the point, not a nicety)
  The roll-up treats VACUOUS as a FAILURE, so every "cannot read the fleet" path
  must exit 2 rather than pass on an empty list:
    * no fleet source on the ladder                   -> VACUOUS (WIRING)
    * source set but missing / not executable          -> VACUOUS (WIRING)
    * source exits non-zero, or prints "UNKNOWN"       -> VACUOUS
    * output unparseable, or not a JSON object         -> VACUOUS
    * payload carries no `ships` key at all            -> VACUOUS (shape unrecognised:
      that is not-seeing the fleet, not seeing an empty one)
    * `ships` is present but EMPTY                     -> VACUOUS (DRIED-UP). An empty
      fleet is never a pass: on a console that is supposed to have ships docked, zero
      ships means the read is lying, and `lib.emit` forces this anyway via checked==0.
    * no ship card carries a `label` key               -> VACUOUS (an older console that
      does not emit the field cannot be measured; "absent field" is UNKNOWN, not "no label")
  `checked` is the real number of ship cards examined.

  Two cross-checks catch a card that CONTRADICTS itself rather than merely lacking
  a name — these fail even when every ship is labelled, so the instrument still has
  teeth on a healthy fleet:
    * `label` non-empty while BOTH `callsign` and `nickname` are absent — impossible
      under `ship_label`, so the payload is not what we think it is;
    * `identified: true` with no label — `identified` requires a label by construction.

FLEET SOURCE LADDER (first hit wins; each rung is printed in the verdict)
  NOSTROMO_FLEET_JSON   path to a file holding an `/api/fleet` response. Set-but-missing
                        is VACUOUS, never silently skipped.
  NOSTROMO_FLEET_CMD    a command whose stdout is that JSON.
  <reports>/fleet-fetch.sh          if executable.
  bin/nostromo-instrument-fleet-source.sh   the shipped read-only dumper. Skipped when
                        NOSTROMO_REPORTS_DIR is set, so pointing the instrument at an
                        empty runtime dir reads VACUOUS instead of quietly measuring
                        the live fleet (same scoping rule as I6).

ENV KNOBS
  NOSTROMO_FLEET_TIMEOUT   seconds allowed to the source (default 30).
  NOSTROMO_INSTRUMENTS_DIR where the verdict JSON is written (lib).
  NOSTROMO_REPORTS_DIR / NOSTROMO_REPO_ROOT   resolution (lib).
  FLAGBRIDGE_GATE_URL / FLAGBRIDGE_PASS are consumed by the source, never read here.

Exit: 0 pass · 1 findings · 2 VACUOUS (cannot see — treat as a FAILURE).
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import shlex
import sys

IDENT = "I13"
SLUG = "ship-unlabelled"

# ---- load the shared contract library by path (filenames are hyphenated) ----
try:
    _p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s)
    _s.loader.exec_module(lib)
except Exception as _e:  # pragma: no cover - the library is the last resort
    print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: cannot load "
          f"nostromo-instrument-lib.py ({_e}) — instrument is not measuring.")
    sys.exit(2)

SHIPPED_SOURCE = pathlib.Path(__file__).resolve().with_name(
    "nostromo-instrument-fleet-source.sh"
)


def _blank(v) -> bool:
    """True when a card field carries no usable value.

    Mirrors `ship_label`'s own rule: an empty or whitespace-only string counts as
    ABSENT, so a console that ever emitted `""` cannot look like a named ship.
    """
    return v is None or (isinstance(v, str) and not v.strip())


def load_fleet() -> tuple:
    """-> (fleet_obj, source_label, inputs, vacuous_reason).

    `fleet_obj` is None when the fleet could not be read; `vacuous_reason` then
    says why. Never raises, never fabricates an empty fleet.
    """
    inputs: list = []

    env_json = os.environ.get("NOSTROMO_FLEET_JSON")
    if env_json:
        inputs.append(env_json)
        p = pathlib.Path(env_json)
        if not p.is_file():
            return None, env_json, inputs, (
                f"NOSTROMO_FLEET_JSON is set but no such file: {env_json} — the fleet "
                f"is UNKNOWN, not empty"
            )
        obj = lib.read_json(p)
        if obj is None:
            return None, env_json, inputs, (
                f"fleet JSON at {env_json} is unreadable/unparseable — UNKNOWN, not empty"
            )
        return obj, f"NOSTROMO_FLEET_JSON={env_json}", inputs, ""

    cmd = os.environ.get("NOSTROMO_FLEET_CMD")
    if cmd:
        inputs.append(f"$NOSTROMO_FLEET_CMD: {cmd}")
        argv = shlex.split(cmd)
    else:
        cands = []
        try:
            cands.append(lib.reports_dir() / "fleet-fetch.sh")
        except Exception:
            pass
        if not os.environ.get("NOSTROMO_REPORTS_DIR"):
            cands.append(SHIPPED_SOURCE)
        chosen = None
        for c in cands:
            inputs.append(str(c))
            try:
                if c.is_file() and os.access(str(c), os.X_OK):
                    chosen = c
                    break
            except Exception:
                continue
        if chosen is None:
            return None, "", inputs or ["<no fleet source candidate>"], (
                "no executable fleet source found — cannot read the fleet at all "
                f"(looked at: {', '.join(str(c) for c in inputs) or 'nothing'})"
            )
        argv = [str(chosen)]

    rc, out, err = lib.run(argv, timeout=lib.env_int("NOSTROMO_FLEET_TIMEOUT", 30))
    blob = f"{out}\n{err}"
    label = " ".join(argv)

    if rc != 0 or "UNKNOWN" in blob:
        first = ""
        for line in blob.splitlines():
            if "UNKNOWN" in line:
                first = line.strip()[:120]
                break
        return None, label, inputs, (
            f"fleet source could not read the fleet [rc={rc}] "
            f"{first or (err or out).strip()[:110]} — UNKNOWN, not empty"
        )

    try:
        obj = json.loads(out)
    except Exception as e:
        return None, label, inputs, (
            f"fleet source exited 0 but its output is unparseable ({e}) — the fleet "
            f"state is UNKNOWN, not empty"
        )
    return obj, label, inputs, ""


def main() -> None:
    fleet, source, inputs, reason = load_fleet()

    if fleet is None:
        lib.vacuous(ident=IDENT, slug=SLUG, reason=reason, inputs=inputs)
        return

    if not isinstance(fleet, dict):
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason=f"fleet payload is a {type(fleet).__name__}, not an object — shape "
                   f"unrecognised, so the fleet is UNKNOWN, not empty",
            inputs=inputs,
        )
        return

    if "ships" not in fleet:
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason="fleet payload carries no `ships` key — that is NOT SEEING the "
                   "fleet, not seeing an empty one; UNKNOWN, not zero",
            inputs=inputs,
        )
        return

    ships = fleet.get("ships")
    if not isinstance(ships, list):
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason=f"`ships` is a {type(ships).__name__}, not a list — shape "
                   f"unrecognised; UNKNOWN, not zero",
            inputs=inputs,
        )
        return

    cards = [s for s in ships if isinstance(s, dict)]

    if not cards:
        # checked==0 would force this anyway; saying it explicitly makes the
        # reason readable instead of a bare "nothing to examine".
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason=f"the console returned {len(ships)} ship record(s) and 0 usable "
                   f"cards — an empty fleet is NOT a pass: on a console that is "
                   f"supposed to have ships docked, zero ships means the read is lying",
            inputs=inputs,
        )
        return

    if not any("label" in c for c in cards):
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason=f"none of the {len(cards)} ship card(s) carries a `label` field — an "
                   f"older console that does not emit it cannot be measured; an absent "
                   f"field is UNKNOWN, not 'no label'",
            inputs=inputs,
        )
        return

    findings: list = []
    unlabelled = 0
    for c in cards:
        iid = c.get("instance_id")
        who = {
            "instance_id": (iid[:12] if isinstance(iid, str) else None) or "GHOST",
            "endpoint": c.get("endpoint"),
            "health": c.get("health"),
            "dock_age_ms": c.get("dock_age_ms"),
        }

        if "label" not in c:
            findings.append({
                "kind": "label_field_absent",
                **who,
                "why": "this card carries no `label` field while its siblings do — the "
                       "ship's name is UNKNOWN, which is not the same as absent",
            })
            continue

        label = c.get("label")
        callsign, nickname = c.get("callsign"), c.get("nickname")

        if _blank(label):
            unlabelled += 1
            # A GHOST (no instance_id: the dock never bound) is also a nameless row,
            # but it is a DIFFERENT defect with a DIFFERENT remedy — it is pruned,
            # not named. I6 owns it. Reporting it as "re-dock with a nickname" would
            # hand the operator advice that cannot work, so it is kept separate.
            if _blank(iid):
                findings.append({
                    "kind": "unlabelled_ghost_record",
                    **who,
                    "why": "a nameless row whose dock NEVER BOUND (no instance_id). This "
                           "is a GHOST, not a ship needing a name: the remedy is to PRUNE "
                           "it (I6 fleet-inbox-live owns that), not to re-dock it",
                })
                continue

            missing = []
            if _blank(callsign):
                missing.append("callsign (ship-side: NOSTROMO_CALLSIGN absent from the "
                               "broker's process env — needs a restart with it set)")
            if _blank(nickname):
                missing.append("nickname (console-side: the dock supplied none — "
                               "re-dock with a nickname, no deploy needed)")
            findings.append({
                "kind": "unlabelled_ship",
                **who,
                "identified": c.get("identified"),
                "missing_label_sources": missing,
                # Whether the console can even say HOW LONG it has been anonymous.
                # A console predating the dock-clock does not emit the field at all,
                # so "no name AND no clock" is the worst case: nothing about this
                # ship changes on the wall no matter how long it stays silent.
                "dock_clock_available": "dock_age_ms" in c,
                "why": "a docked ship with NO NAME on the wall. It also cannot ask: with "
                       "no callsign `ask_operator` refuses `callsign-required`, so it "
                       "will never raise a question and the inbox will read a clean "
                       "zero for it forever",
            })
            continue

        # ---- contradictions: these keep the instrument sharp on a healthy fleet ----
        if _blank(callsign) and _blank(nickname):
            findings.append({
                "kind": "label_without_source",
                **who,
                "label": label,
                "why": "card shows a label while BOTH callsign and nickname are empty — "
                       "impossible under server.rs::ship_label, so this payload is not "
                       "the shape the instrument thinks it is",
            })

    for c in cards:
        if c.get("identified") is True and _blank(c.get("label")):
            iid = c.get("instance_id")
            findings.append({
                "kind": "identified_without_label",
                "instance_id": (iid[:12] if isinstance(iid, str) else None) or "GHOST",
                "endpoint": c.get("endpoint"),
                "why": "identified:true requires a label by construction — the two "
                       "fields disagree, so one of them is wrong",
            })

    detail = (
        f"{len(cards)} ship card(s) from {source or 'fleet source'}: "
        f"{unlabelled} with NO label; {len(findings)} finding(s)."
    )
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=len(cards),
        findings=findings,
        detail=detail[:140],
        inputs=inputs,
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # absolutely never raise out of an instrument
        try:
            lib.vacuous(
                ident=IDENT, slug=SLUG,
                reason=f"instrument crashed before it could measure: {type(e).__name__}: {e}",
                inputs=["<crash>"],
            )
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: crashed ({e})")
            sys.exit(2)
