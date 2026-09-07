#!/usr/bin/env python3
"""I22 `flagbridge-autodeploy-live` — the OP-1 auto-deploy is ALIVE and serving current.

WHAT IT DETECTS
  A silently-dead flagbridge auto-deploy. The timer (nostromo-flagbridge-autodeploy.timer)
  rebuilds+installs+serves the console whenever a flagbridge/ commit lands on origin/main.
  If it stops firing — the unit is disabled, stopped, wedged, or its ExecStart script
  vanished — merges silently stop being served and the console goes stale again, which is
  the exact failure OP-1 removed. Nothing else notices a dead TIMER, so this makes it a
  check that reds within a tick instead of a surprise the operator finds by eye.

WHY A DEAD DEPLOYER IS INVISIBLE WITHOUT THIS
  The deployer's own log only records real deploys and skips, never a no-op poll, and
  `systemctl` cheerfully reports a *stopped* timer without complaint. A stopped timer looks
  identical to a healthy idle one from any single artifact. So liveness is asserted from
  FOUR independent signals, and the failure of any one is a finding:

    (1) the timer unit is installed, ENABLED and ACTIVE (stopping it fails here at once);
    (2) it FIRED recently — the script touches a heartbeat file on every invocation
        (even a skipped one), so a stale heartbeat means the timer stopped firing;
    (3) check-deploy-current is GREEN — the served CONSOLE actually contains origin/main's
        newest flagbridge/viewer bytes; and
    (4) the DRIVER (nostromo-flagxo) is up AND current — the service is active and the
        auto-deploy has served origin/main's newest flagxo-source (state-file drift with the
        same grace window as (3)). A stale driver leaves /api/flagxo/events dark at count:0
        with no other tell, since the console that reads it can be perfectly current.

  `checked` is always 4 (the four signals are always examined), so this can never pass
  vacuously — a missing input is a FINDING, not a silent 0.

NON-FLAP NOTE
  Signal (3) can be momentarily red in the ~2-3 min between a merge and the timer serving
  it. That window rarely aligns with a fleet tick, and the next tick clears it; a genuinely
  dead deployer stays red on (1)/(2) regardless, which is the case this exists to catch.
"""

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import time

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I22"
SLUG = "flagbridge-autodeploy-live"

UNIT = os.environ.get("AD_UNIT_LIVE", "nostromo-flagbridge-autodeploy.timer")
HEARTBEAT = pathlib.Path(
    os.environ.get("AD_HEARTBEAT", os.path.expanduser("~/.observer-term-review/flagbridge-autodeploy.heartbeat"))
)
# Generous: the timer fires every ~2 min, so 15 min is 7+ missed fires — unambiguously
# dead, with margin for a slow build holding the next fire.
RECENCY_MAX_S = int(os.environ.get("AD_LIVE_RECENCY_S", "900"))
CHECK = pathlib.Path(__file__).resolve().with_name("check-deploy-current.sh")
WORKTREE = pathlib.Path(os.environ.get("AD_WORKTREE", os.path.expanduser("~/.nostromo-flagbridge-deploy")))
STATE = pathlib.Path(os.environ.get("AD_STATE", os.path.expanduser("~/.observer-term-review/flagbridge-autodeploy.state")))
# A red gate is the NORMAL state for the ~2-3 min between a merge and the timer serving it.
# Only treat it as a fault if the deployer has not SUCCESSFULLY deployed within this window
# (the state file advances on every confirmed serve) — i.e. it is stuck, not just one merge
# behind. Prevents cry-wolf during active merging while still catching a stuck deployer.
DEPLOY_GRACE_S = int(os.environ.get("AD_LIVE_DEPLOY_GRACE_S", "600"))

# ---- Flag XO DRIVER currency (signal 4, added 2026-09-07) --------------------------
# The auto-deploy also keeps the nostromo-flagxo DRIVER current (the headless session that
# emits the beat + the raw event stream the console re-exposes at /api/flagxo/events). A stale
# driver leaves that endpoint dark at count:0 with no other tell — the console that reads it can
# be perfectly current. So the driver gets its own liveness signal, mirroring the console's
# state-file-drift-with-grace logic exactly.
FX_UNIT = os.environ.get("AD_UNIT_FLAGXO", "nostromo-flagxo.service")
FX_STATE = pathlib.Path(
    os.environ.get("AD_STATE_FLAGXO", os.path.expanduser("~/.observer-term-review/flagbridge-autodeploy.flagxo.state"))
)
# The driver's trigger paths. KEEP IN SYNC with FLAGXO_TRIGGER in
# bin/nostromo-flagbridge-autodeploy.sh — this list decides "did flagxo-source change since the
# driver was last served?", which must match what the deployer rebuilds on.
FX_TRIGGER = [
    "nostromo-headless/",
    "flagbridge/src/flagxo/",
    "flagbridge/flagxo-home/",
    "flagbridge/src/model.rs",
    "flagbridge/Cargo.toml",
    "flagbridge/Cargo.lock",
]


def _sysctl(*args) -> str:
    try:
        return subprocess.run(
            ["systemctl", *args], capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        return ""


def _git(*args, timeout=20) -> tuple:
    """Run git -C WORKTREE; return (returncode, stdout.strip()). rc=-1 on failure to spawn."""
    try:
        r = subprocess.run(
            ["git", "-C", str(WORKTREE), *args], capture_output=True, text=True, timeout=timeout
        )
        return r.returncode, r.stdout.strip()
    except Exception:
        return -1, ""


def analyze() -> dict:
    if shutil.which("systemctl") is None:
        return {"vacuous": "systemctl not available — cannot assess the auto-deploy timer"}

    findings: list = []

    # (1) installed + enabled + active. `is-active`/`is-enabled` print a word and exit
    # non-zero when not; we read the word so a missing unit ("inactive"/"disabled" vs an
    # unknown state) is legible.
    active = _sysctl("is-active", UNIT)
    enabled = _sysctl("is-enabled", UNIT)
    load = _sysctl("show", UNIT, "-p", "LoadState", "--value")
    if load != "loaded":
        findings.append({"check": "installed", "detail": f"timer unit {UNIT} is not loaded (LoadState={load or 'unknown'}) — auto-deploy is not installed"})
    if active != "active":
        findings.append({"check": "active", "detail": f"timer {UNIT} is {active or 'unknown'} (not active) — it has stopped firing"})
    if enabled != "enabled":
        findings.append({"check": "enabled", "detail": f"timer {UNIT} is {enabled or 'unknown'} (not enabled) — it will not survive a reboot"})

    # (2) recency — the script touches the heartbeat on every invocation.
    if not HEARTBEAT.exists():
        findings.append({"check": "recency", "detail": f"no heartbeat at {HEARTBEAT} — the timer has never invoked the deployer since this file was expected"})
    else:
        age = time.time() - HEARTBEAT.stat().st_mtime
        if age > RECENCY_MAX_S:
            findings.append({"check": "recency", "detail": f"heartbeat is {int(age)}s old (> {RECENCY_MAX_S}s) — the timer stopped firing"})

    # (3) check-deploy-current — the served console is current.
    cdc_note = "not run"
    if CHECK.exists():
        env = dict(os.environ)
        if WORKTREE.exists():
            env["FLAGBRIDGE_REPO"] = str(WORKTREE)
        try:
            r = subprocess.run(["bash", str(CHECK)], capture_output=True, text=True, timeout=90, env=env)
            rc, out = r.returncode, (r.stdout + r.stderr)
        except Exception as e:
            rc, out = 2, f"check-deploy-current failed to run: {e}"
        if rc == 0:
            cdc_note = "green"
        else:
            # How long since the deployer last SUCCESSFULLY served? (state mtime)
            state_age = (time.time() - STATE.stat().st_mtime) if STATE.exists() else float("inf")
            mechanism_alive = active == "active" and HEARTBEAT.exists() and (time.time() - HEARTBEAT.stat().st_mtime) <= RECENCY_MAX_S
            if mechanism_alive and state_age <= DEPLOY_GRACE_S:
                # Red, but a serve happened within the grace window — this is the normal
                # catch-up after a fresh merge, not a stuck deployer. Not a finding.
                cdc_note = f"exit {rc} (catching up; last serve {int(state_age)}s ago)"
            else:
                cdc_note = f"exit {rc}"
                # Down timer OR no successful serve within grace: the deployer is not
                # keeping up. Only add this finding when the timer itself is alive, so a
                # dead-timer root cause (findings above) is not double-counted as noise.
                if mechanism_alive:
                    why = next((ln for ln in reversed(out.strip().splitlines()) if ln.startswith(("FAIL", "CHECK_BROKEN"))), "console not current")
                    findings.append({"check": "served-current", "detail": f"stale {int(state_age)}s with no serve: {why[:100]}"})
    else:
        cdc_note = f"missing at {CHECK}"
        findings.append({"check": "served-current", "detail": f"check-deploy-current.sh not found at {CHECK}"})

    # (4) DRIVER currency — the nostromo-flagxo driver is up and serving origin/main's newest
    # flagxo-source. Two ways it fails: the driver service is down (no beats → dark endpoint),
    # or the auto-deploy has not rebuilt+served the newest flagxo-source commit. The second uses
    # the SAME state-file-drift-with-grace logic as signal (3): only a fault if the driver has
    # not been served within the grace window (its state file advances on every confirmed serve),
    # so the normal ~2-3 min catch-up after a flagxo merge is not cry-wolf.
    fx_active = _sysctl("is-active", FX_UNIT)
    fx_served = FX_STATE.read_text().strip() if FX_STATE.exists() else ""
    fx_note = "ok"
    if fx_active != "active":
        fx_note = f"driver {fx_active or 'unknown'}"
        findings.append({"check": "driver-up", "detail": f"{FX_UNIT} is {fx_active or 'unknown'} (not active) — the driver is down; the beat and /api/flagxo/events go dark"})
    elif not fx_served:
        fx_note = "no state"
        findings.append({"check": "driver-current", "detail": f"no flagxo state at {FX_STATE} — the auto-deploy has never confirmed a driver serve; currency unknown"})
    else:
        # Is origin/main ahead of the served flagxo sha under the flagxo trigger paths?
        _git("fetch", "origin", "main", "--quiet", timeout=25)  # best-effort; cached ref if it fails
        rc_tip, tip = _git("rev-parse", "origin/main")
        if rc_tip != 0 or not tip:
            fx_note = "origin/main unresolved"
        elif tip == fx_served:
            fx_note = f"served {fx_served[:12]} (current)"
        else:
            rc_d, dirty = _git("diff", "--name-only", fx_served, tip, "--", *FX_TRIGGER)
            if rc_d != 0:
                fx_note = "diff failed"
            elif not dirty.strip():
                fx_note = f"served {fx_served[:12]} (origin ahead, no flagxo change)"
            else:
                fx_state_age = (time.time() - FX_STATE.stat().st_mtime) if FX_STATE.exists() else float("inf")
                n = len([ln for ln in dirty.splitlines() if ln.strip()])
                if fx_state_age <= DEPLOY_GRACE_S:
                    fx_note = f"catching up ({n} flagxo file(s); last serve {int(fx_state_age)}s ago)"
                else:
                    fx_note = f"BEHIND {n} flagxo file(s) for {int(fx_state_age)}s"
                    findings.append({"check": "driver-current", "detail": f"flagxo-source changed in {fx_served[:12]}..{tip[:12]} ({n} file(s)) but the driver was last served {int(fx_state_age)}s ago (> {DEPLOY_GRACE_S}s) — the running driver is stale"})

    return {
        "checked": 4,  # the four liveness signals are always examined
        "findings": findings,
        "state": {"active": active, "enabled": enabled, "load": load, "cdc": cdc_note, "flagxo": fx_note},
    }


def main() -> None:
    try:
        result = analyze()
    except Exception as exc:  # never let the instrument itself pass-by-crashing
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[HEARTBEAT],
                    reason=f"instrument raised {type(exc).__name__}: {exc}"[:200])
        return

    if result.get("vacuous"):
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[HEARTBEAT], reason=str(result["vacuous"])[:200])
        return

    checked = result["checked"]
    findings = result["findings"]
    st = result["state"]
    if findings:
        names = ", ".join(f["check"] for f in findings)
        detail = f"OP-1 auto-deploy UNHEALTHY: {len(findings)}/{checked} signals bad ({names}) — timer {st['active']}/{st['enabled']}, console {st['cdc']}, driver {st['flagxo']}"
    else:
        detail = f"OP-1 auto-deploy live: timer active+enabled, heartbeat fresh, console {st['cdc']}, driver {st['flagxo']}"

    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:140], inputs=[HEARTBEAT])


if __name__ == "__main__":
    main()
