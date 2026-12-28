#!/usr/bin/env python3
"""nostromo-batch-prime — start each account's 7-day clock with one minimal turn on its own token.

Operator, 23 Dec 2026 17:48: "We still need this to start the 7 day clock countdown, so it cant be
avoided, maybe do it in a batch and pause the workers while you do it". A Max weekly window starts
counting at an account's first use after a reset, so after the operator resets the caps every
account is touched once, in one batch, WITHOUT moving the fleet: each turn runs in a private,
throwaway Claude config on that account's long-lived token. The fleet's sign-in file is never
written, and its sha256 is checked before and after every turn.

For each label in the ship's account map (label -> e-mail; the runtime file
reports/orchestrator/long-lived-map.json, never committed; shape in
bin/nostromo-long-lived-map.example.json) it:
  1. checks the live sign-in file(s) the broker uses have the sha256 they had at the start
     (only the hash is read out; the batch aborts on any change);
  2. reads the token from SSM <ssm_prefix>/claude-oauth-<label>.txt through bin/ssm-secrets.py
     (imported, never run as a command);
  3. makes a private directory (mkdtemp, 0700) holding HOME, CLAUDE_CONFIG_DIR and the working
     folder, and runs the REAL claude binary (never the remote-hands wrapper) once:
       claude -p ok --output-format stream-json --verbose --model <cheapest> --max-turns 1
     with the token ONLY in the child's environment (CLAUDE_CODE_OAUTH_TOKEN). The child gets a
     minimal environment: no ANTHROPIC_/CLAUDE_ variables of this session, no MCP, no hooks;
  4. reads the turn's rate_limit_event (rate_limit_info.unifiedWindows.seven_day {utilization,
     resetsAt, status}, utilization a fraction) and prints one line: label, ok/FAIL, weekly %,
     resets_at, and whether resets_at is about 7 days ahead (a freshly started clock);
  5. deletes the private directory and checks the live hashes again.

SECRETS. A token is never on argv, in a log, on stdout or stderr: every error text passes through
ssm-secrets' redactor and a sk-ant-* scrub. The child's own transcript lives in the private
directory and is deleted with it.

USAGE
    bin/nostromo-batch-prime.py [--labels a,b] [--first-only] [--dry-run]
    bin/nostromo-batch-prime.py selftest            fakes only (no AWS, no claude, no broker)
  --dry-run     no turn: checks the map, each token's SSM read, the private directory and the
                live hashes, and prints the broker's current reading per account
  --first-only  one account, then stop (the proof run)
  --map PATH    the account map (default reports/orchestrator/long-lived-map.json, or
                $NOSTROMO_LONG_LIVED_MAP)
  --model M     default haiku (the cheapest)
  --claude PATH the real claude binary (default: $NOSTROMO_REMOTE_REAL_CLAUDE, REAL_CLAUDE in
                ~/.local/nostromo-remote/real-claude.conf, else the newest in
                ~/.local/share/claude/versions)
  --no-broker   do not read GET /usage for the before/after reading
  --due         prime ONLY the accounts whose weekly window needs a start (what the timer runs;
                see DUE below). Keeps reports/orchestrator/batch-prime-state.json and appends its
                output to reports/orchestrator/batch-prime.log
  --install     install + enable the systemd USER timer (ops/systemd/nostromo-batch-prime.timer,
                every 30 min, runs --due) for THIS repo path; --uninstall removes it
EXIT  0 every account ok; 1 any account failed (a turn refused or failed, an SSM read failure or a
      missing SSM parameter, SSM unreachable, an exception); 2 bad map, labels or binary (nothing
      run); 3 ABORTED: a live sign-in file changed; 4 (--due only) the run did its job (primed what
      was due, skipped the rest) but named one or more accounts CANNOT. The service unit accepts 4
      as success (SuccessExitStatus=4), so it turns red only on a real failure; the CANNOT lines are
      still logged and counted. A CANNOT while the broker was unreadable AND the state file was
      empty (nothing to decide from) stays 1.
The broker's reading (GET /usage, before and after) is printed for comparison; the broker polls on
its own cycle, so its "after" may lag the turn's own reading.

DUE (operator, 24 Dec 2026: "make sure you implement the priming"; #1038 turns the broker's own
in-broker priming off). The timer runs `--due` every 30 minutes. Per mapped account, from ONE read of
the broker's GET /usage (bearer ${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-~/.observer-term}/token, URL
$OBSERVER_TERM_BROKER_URL, else that key in <repo>/.env, else http://127.0.0.1:8910) and the state
file (label -> the window the last prime started, `until_ms`):
  not due   the state's `until_ms` is still ahead (primed once this weekly window), or the broker
            shows a running window (weekly > 0% with its reset ahead), or a cap mark is ahead;
  due       no weekly reading (no window open, a long-lived reserve with no stream reading), the
            weekly reset has passed, a 0% reading, no broker row, or the broker is unreadable
            (then the state file alone decides);
  CANNOT    printed by name with the reason, never skipped silently: its long-lived token expired,
            needs_login with no long-lived token in the broker, no e-mail for the label, or a
            broker account with no map entry (exit 4 when nothing else failed). An SSM read failure
            is a FAIL for that account (exit 1).
After a turn the state records the turn's own weekly `resets_at` (else 6 h on, to retry; a failed
turn backs off 2 h). Workers are NOT paused: the turn never writes the fleet's sign-in file and the
script proves that by hash before and after every turn (exit 3 on any change).

READINGS (operator, 28 Dec 2026: usage must stay readable through the token). The broker sees a
turn's weekly reading only from the fleet's own turns, which are the ACTIVE account's, so a reserve
on its long-lived token showed a reading days old, or "stale" with none, while its usage could be
read at any time. So every turn this script runs hands its reading to the broker
(POST /usage/reading: the account's e-mail and numbers, never a token; not with --no-broker or
--dry-run), and a --due run also runs a READING turn for each reserve the broker cannot ask
(`usage_unmeasurable`, not the active one, not cap-marked, token not expired) whose last turn here
is READ_EVERY (55 min; $NOSTROMO_BATCH_PRIME_READ_MIN) old. A refused turn that carries a reading
(a capped account) is a reading, not a failure. A reading turn with no reading is named (READFAIL)
and turns the run red only the second time in a row. A broker without the route (older build)
is named in the line and is no failure.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
REPORTS = pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or REPO / "reports" / "orchestrator")
MAP_PATH = pathlib.Path(os.environ.get("NOSTROMO_LONG_LIVED_MAP")
                        or REPO / "reports" / "orchestrator" / "long-lived-map.json")
STATE_PATH = REPORTS / "batch-prime-state.json"
LOG_PATH = REPORTS / "batch-prime.log"
LOCK_PATH = REPORTS / ".batch-prime.lock"
UNIT_SRC = REPO / "ops" / "systemd"
UNITS = ("nostromo-batch-prime.service", "nostromo-batch-prime.timer")
RETRY_NO_RESET_MS = 6 * 3_600_000   # a turn that gave no weekly resets_at: try again after this
FAIL_BACKOFF_MS = 2 * 3_600_000     # a failed turn with no running window: try again after this
try:                                # a reserve the broker cannot ask is read again after this
    READ_EVERY_MS = int(float(os.environ.get("NOSTROMO_BATCH_PRIME_READ_MIN") or 55) * 60_000)
except ValueError:
    READ_EVERY_MS = 55 * 60_000
EXAMPLE = "bin/nostromo-long-lived-map.example.json"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN_LINE_RE = re.compile(r"^sk-ant-[A-Za-z0-9_-]+$")
SK_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{4,}")
DAY_MS = 86_400_000
SEVEN_DAYS_LO, SEVEN_DAYS_HI = 6.5 * DAY_MS, 7 * DAY_MS + 3_600_000
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
EXIT_OK, EXIT_FAIL, EXIT_REFUSED, EXIT_ABORT, EXIT_CANNOT = 0, 1, 2, 3, 4


# ---------------------------------------------------------------- helpers
def load_ssm_module():
    spec = importlib.util.spec_from_file_location("ssm_secrets", HERE / "ssm-secrets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scrub(mod, text: str) -> str:
    return SK_RE.sub("sk-ant-<REDACTED>", mod.redact(text or ""))


def token_from_value(value: str):
    """The token in a parameter value: the whole value if it is one line, else the one
    `sk-ant-...` line. None if that is ambiguous or absent."""
    lines = [ln.strip() for ln in (value or "").splitlines() if ln.strip()]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    cands = [ln for ln in lines if TOKEN_LINE_RE.match(ln)]
    return cands[0] if len(cands) == 1 else None


def dotenv_value(key: str, path: pathlib.Path | None = None):
    """One key from <repo>/.env (setup.sh's per-clone ports), for the systemd timer, which does
    not load .env. Only the named key is read; the file's other values are never kept."""
    try:
        for line in (path or REPO / ".env").read_text().splitlines():
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


def env_or_dotenv(key: str):
    return os.environ.get(key) or dotenv_value(key)


def observer_dir() -> pathlib.Path:
    d = env_or_dotenv("NOSTROMO_REVIEW_OBSERVER_TERM_DIR")
    return pathlib.Path(os.path.expanduser(d)) if d else pathlib.Path.home() / ".observer-term-review"


def live_files(usage_config: pathlib.Path | None = None) -> list[pathlib.Path]:
    """The sign-in file(s) the broker writes: usage-config.json `credential_path` (else the Claude
    config dir's .review-fixture.json, resolved as the broker does) plus `extra_credential_paths`."""
    cfg = {}
    p = usage_config or observer_dir() / "usage-config.json"
    try:
        cfg = json.loads(p.read_text())
    except (OSError, ValueError):
        cfg = {}
    primary = cfg.get("credential_path")
    if not primary:
        base = (os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
                or str(pathlib.Path.home() / ".nostromo-review-agent"))
        primary = os.path.join(base, ".review-fixture.json")
    out = [pathlib.Path(os.path.expanduser(primary))]
    for x in cfg.get("extra_credential_paths") or []:
        out.append(pathlib.Path(os.path.expanduser(x)))
    return out


def file_hash(p: pathlib.Path) -> str:
    """sha256 of the file's bytes (the content is never returned or printed); 'absent' if none."""
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except FileNotFoundError:
        return "absent"


def hashes(files) -> dict:
    return {str(f): file_hash(f) for f in files}


def short(h: dict) -> str:
    return ", ".join(f"{pathlib.Path(k).name}={v[:12]}" for k, v in h.items())


def resolve_claude(explicit: str | None) -> pathlib.Path | None:
    """The REAL claude binary, never the remote-hands wrapper (which could run the turn on a VM)."""
    cands = []
    if explicit:
        cands.append(explicit)
    if os.environ.get("NOSTROMO_REMOTE_REAL_CLAUDE"):
        cands.append(os.environ["NOSTROMO_REMOTE_REAL_CLAUDE"])
    conf = pathlib.Path.home() / ".local/nostromo-remote/real-claude.conf"
    try:
        for line in conf.read_text().splitlines():
            if line.startswith("REAL_CLAUDE="):
                cands.append(line.split("=", 1)[1].strip())
    except OSError:
        pass
    vdir = pathlib.Path.home() / ".local/share/claude/versions"
    try:
        vers = sorted((v for v in vdir.iterdir() if v.is_file()),
                      key=lambda v: [int(x) if x.isdigit() else 0 for x in v.name.split(".")])
        if vers:
            cands.append(str(vers[-1]))
    except OSError:
        pass
    for c in cands:
        p = pathlib.Path(c)
        real = p.resolve()
        if "nostromo-remote" in str(real) or not real.is_file() or not os.access(real, os.X_OK):
            if explicit and c == explicit:
                return None  # an explicit wrapper or non-executable is refused, not replaced
            continue
        return real
    return None


def parse_rate_limit_event(v: dict):
    """(weekly %, resets_at epoch ms or None, status) from one stream-json line, or None. The
    WEEKLY window's own status only (an event-level status may be another window's)."""
    if not isinstance(v, dict) or v.get("type") != "rate_limit_event":
        return None
    info = v.get("rate_limit_info") or {}
    w = (info.get("unifiedWindows") or {}).get("seven_day")
    if not isinstance(w, dict):
        w = info if info.get("rateLimitType") == "seven_day" else None
    if not w:
        return None
    u = w.get("utilization")
    if not isinstance(u, (int, float)) or u < 0:
        return None
    r = w.get("resetsAt")
    resets = None
    if isinstance(r, (int, float)):
        resets = int(r) if r > 1e11 else int(r * 1000)
    elif isinstance(r, str):
        try:
            resets = int(datetime.fromisoformat(r.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            try:
                x = float(r)
                resets = int(x) if x > 1e11 else int(x * 1000)
            except ValueError:
                resets = None
    return round(u * 100.0, 2), resets, str(w.get("status") or "")


def fmt_ms(ms) -> str:
    if not ms:
        return "?"
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%a %d %b %H:%M %Z")


def seven_days_ahead(resets_ms, now_ms) -> str:
    if not resets_ms:
        return "7d-ahead=?"
    d = resets_ms - now_ms
    tag = "yes" if SEVEN_DAYS_LO <= d <= SEVEN_DAYS_HI else "no"
    return f"7d-ahead={tag} ({d / DAY_MS:.2f}d)"


def private_dir() -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="nostromo-prime-"))  # 0700 by mkdtemp
    for sub in ("home", "config", "work", "tmp"):
        (d / sub).mkdir(mode=0o700)
    return d


def private_ok(d: pathlib.Path) -> bool:
    return all(stat.S_IMODE((d / s).stat().st_mode) == 0o700 for s in ("", "home", "config", "work", "tmp"))


class Broker:
    def __init__(self, url: str, bearer: str):
        self.url, self.bearer = url.rstrip("/"), bearer

    def accounts(self) -> list:
        req = urllib.request.Request(self.url + "/usage", headers={"Authorization": "Bearer " + self.bearer})
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 — loopback broker
            d = json.loads(r.read().decode())
        return [a for a in d.get("accounts") or [] if isinstance(a, dict)]

    def row(self, email: str):
        for a in self.accounts():
            if (a.get("email") or "").lower() == email.lower():
                return a
        return None

    def post_reading(self, email: str, reading) -> dict:
        """Hand one weekly reading to the broker. The body is the account's e-mail and numbers."""
        pct, resets, status = reading
        body = json.dumps({"account": email, "seven_day_pct": pct, "resets_at_ms": resets,
                           "status": status or ""}).encode()
        req = urllib.request.Request(self.url + "/usage/reading", data=body, method="POST",
                                     headers={"Authorization": "Bearer " + self.bearer,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 — loopback broker
            return json.loads(r.read().decode())


def weekly_spent(reading) -> bool:
    return bool(reading) and (reading[2] == "rejected" or reading[0] >= 100.0)


def hand_over(broker, email, reading, turn_ok=True):
    """(handed over?, one line). Never raises: a broker that cannot take it is named, not fatal.
    A refused turn's reading goes over only when the weekly window itself is spent: a turn refused for
    another reason carries a healthy weekly figure, and the broker would rank that account as a target."""
    if broker is None or not email or not reading:
        return False, "not handed to the broker (no broker, no e-mail or no reading)"
    if not turn_ok and not weekly_spent(reading):
        return False, ("not handed to the broker: the turn was refused for another reason than the weekly "
                       "window, so this account is no target yet")
    post = getattr(broker, "post_reading", None)
    if post is None:
        return False, "not handed to the broker (this broker client cannot post)"
    try:
        post(email, reading)
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode(errors="replace")[:400]
        except Exception:  # noqa: BLE001
            body = ""
        if e.code == 404 and "unknown account" in body:
            return False, "not handed to the broker: its vault holds no account of that e-mail (HTTP 404)"
        if e.code in (404, 405):
            return False, (f"not handed to the broker: it has no /usage/reading (HTTP {e.code}); it runs an "
                           f"older build, restart it on the new one")
        if e.code == 400:
            return False, "not handed to the broker: HTTP 400 (it refused the numbers, e.g. a reset already passed)"
        if e.code in (401, 403):
            return False, f"not handed to the broker: HTTP {e.code} (it refused this caller's bearer)"
        return False, f"not handed to the broker: HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, f"not handed to the broker ({type(e).__name__})"
    return True, f"handed to the broker: weekly={reading[0]:.1f}% resets={fmt_ms(reading[1])}"


def default_broker():
    url = env_or_dotenv("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910"
    try:
        return Broker(url, (observer_dir() / "token").read_text().strip())
    except OSError:
        return None


def broker_reading(broker, email) -> str:
    if broker is None or not email:
        return "broker: n/a"
    try:
        a = broker.row(email)
    except Exception as e:  # noqa: BLE001
        return f"broker: unreadable ({type(e).__name__})"
    if not a:
        return "broker: no row"
    sd = a.get("seven_day") or {}
    act = " ACTIVE" if a.get("is_active") else ""
    return (f"broker{act}: weekly={sd.get('utilization', 0):.0f}% resets={fmt_ms(sd.get('resets_at_ms'))} "
            f"state={a.get('state')}")


# ---------------------------------------------------------------- the turn
def run_turn(claude: pathlib.Path, token: str, d: pathlib.Path, model: str, timeout: int):
    """One minimal turn. Returns (ok, reading or None, note). The token is in env only."""
    env = {
        "PATH": CHILD_PATH,
        "HOME": str(d / "home"),
        "CLAUDE_CONFIG_DIR": str(d / "config"),
        "TMPDIR": str(d / "tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": token,
    }
    argv = [str(claude), "-p", "ok", "--output-format", "stream-json", "--verbose",
            "--model", model, "--max-turns", "1"]
    try:
        p = subprocess.run(argv, cwd=str(d / "work"), env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, None, f"timed out after {timeout}s", ""
    reading, result = None, None
    for line in p.stdout.decode(errors="replace").splitlines():
        try:
            v = json.loads(line)
        except ValueError:
            continue
        r = parse_rate_limit_event(v)
        if r:
            reading = r
        if isinstance(v, dict) and v.get("type") == "result":
            result = v
    ok = p.returncode == 0 and result is not None and not result.get("is_error")
    note = "" if ok else f"exit {p.returncode}" + ("" if result else ", no result line")
    return ok, reading, note, p.stderr.decode(errors="replace")[-400:]


# ---------------------------------------------------------------- --due
def load_state(path: pathlib.Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: pathlib.Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def due_plan(labels, emails: dict, accounts, state: dict, now_ms: int):
    """Which labels need a prime now. Returns (due, lines, cannot): `due` the labels to prime in
    order, `lines` one line per label (and per unmapped broker account) saying why, `cannot` how
    many could not be primed. `accounts` is GET /usage's list, or None when the broker was
    unreadable (the state file alone decides then). Pure: no I/O."""
    due, lines, cannot = [], [], 0
    by_email = {}
    if accounts is not None:
        for a in accounts:
            if a.get("email"):
                by_email[a["email"].lower()] = a
    for label in labels:
        email = emails.get(label)
        st = state.get(label) or {}
        until = st.get("until_ms") or 0
        if not email:
            lines.append(f"{label:16} CANNOT no e-mail for this label (map entry or the SSM description)")
            cannot += 1
            continue
        if until > now_ms:
            lines.append(f"{label:16} skip  primed {fmt_ms(st.get('primed_at_ms'))}; its window runs to "
                         f"{fmt_ms(until)}")
            continue
        if accounts is None:
            due.append(label)
            lines.append(f"{label:16} due   broker unreadable; " +
                         ("no prime recorded" if not st else f"last prime's window ended {fmt_ms(until)}"))
            continue
        row = by_email.get(email.lower())
        if row is None:
            due.append(label)
            lines.append(f"{label:16} due   the broker has no row for it")
            continue
        exp = row.get("token_expires_at_ms")
        if isinstance(exp, (int, float)) and exp and exp <= now_ms:
            lines.append(f"{label:16} CANNOT its long-lived token expired {fmt_ms(exp)}: mint a new one "
                         f"(claude setup-token) and load it (bin/nostromo-long-lived-load.py)")
            cannot += 1
            continue
        if row.get("state") == "needs_login" and not exp:
            lines.append(f"{label:16} CANNOT needs_login and the broker holds no long-lived token for it "
                         f"(load one: bin/nostromo-long-lived-load.py)")
            cannot += 1
            continue
        capped = row.get("capped_until_ms") or 0
        if capped > now_ms:
            lines.append(f"{label:16} skip  capped until {fmt_ms(capped)}: its window is running")
            continue
        sd = row.get("seven_day") or {}
        util = sd.get("utilization")
        util = float(util) if isinstance(util, (int, float)) else 0.0
        resets = sd.get("resets_at_ms")
        is_open = sd.get("open", True) is not False
        if is_open and util > 0 and isinstance(resets, (int, float)) and resets > now_ms:
            lines.append(f"{label:16} skip  window running: weekly={util:.0f}% resets={fmt_ms(resets)}")
            continue
        if not is_open or not resets:
            why = "no weekly reading" + (" (long-lived reserve, no reading from its turns)"
                                         if row.get("usage_unmeasurable") else "")
        elif resets <= now_ms:
            why = f"weekly reset passed {fmt_ms(resets)}"
        else:
            why = f"weekly reads 0% (reset {fmt_ms(resets)})"
        due.append(label)
        lines.append(f"{label:16} due   {why}")
    if accounts is not None:
        mapped = {e.lower() for e in emails.values() if e}
        for a in accounts:
            e = (a.get("email") or "").lower()
            if e and e not in mapped:
                lines.append(f"{a.get('label') or e:16} CANNOT no map entry for {e} (add it to the account "
                             f"map; shape in {EXAMPLE})")
                cannot += 1
    return due, lines, cannot


def read_plan(labels, emails: dict, accounts, state: dict, now_ms: int, skip=(), every_ms=None):
    """Which labels get a READING turn now, in order: a reserve the broker cannot ask
    (`usage_unmeasurable`: it runs on its long-lived token), not the active account (its own turns
    are its reading), not cap-marked (nothing moves before its reset), token not expired, not in
    `skip` (primed this run), and no turn here for `every_ms`. Without the broker's list there is
    nobody to hand a reading to: none. Pure: no I/O."""
    every_ms = READ_EVERY_MS if every_ms is None else every_ms
    if accounts is None:
        return []
    by_email = {a["email"].lower(): a for a in accounts if a.get("email")}
    out = []
    for label in labels:
        email = emails.get(label)
        row = by_email.get(email.lower()) if email else None
        if label in skip or row is None or not row.get("usage_unmeasurable") or row.get("is_active"):
            continue
        exp = row.get("token_expires_at_ms")
        if isinstance(exp, (int, float)) and exp and exp <= now_ms:
            continue
        if (row.get("capped_until_ms") or 0) > now_ms:
            continue
        if now_ms - ((state.get(label) or {}).get("read_at_ms") or 0) >= every_ms:
            out.append(label)
    return out


def due_exit(failed: int, cannot: int, decided: bool) -> int:
    """The exit of a run. A failure is red (1). CANNOT alone is EXIT_CANNOT, which the service unit
    accepts as success, but only when the run had something to decide from (`decided`: the broker
    answered or the state file holds an entry); otherwise it stays red."""
    if failed:
        return EXIT_FAIL
    if cannot:
        return EXIT_CANNOT if decided else EXIT_FAIL
    return EXIT_OK


def state_after(reading, ok: bool, t0: int) -> dict:
    """The state entry a turn leaves: the window it started (the turn's own weekly resets_at), else a
    retry time."""
    pct, resets, status = reading if reading else (None, None, "")
    if resets and resets > t0:
        until = resets
    elif ok:
        until = t0 + RETRY_NO_RESET_MS
    else:
        until = t0 + FAIL_BACKOFF_MS
    return {"primed_at_ms": t0, "until_ms": int(until), "resets_at_ms": resets, "weekly_pct": pct,
            "status": status or None, "result": "ok" if ok else "fail"}


# ---------------------------------------------------------------- the batch
def run(ctx, mod, cmap, labels, claude, files, broker, dry_run=False, first_only=False,
        model="haiku", timeout=180, out=print, now=lambda: int(time.time() * 1000),
        due=False, state_path: pathlib.Path | None = None) -> int:
    prefix = cmap["ssm_prefix"].rstrip("/")
    pattern = cmap.get("name_pattern", "claude-oauth-{label}.txt")
    meta = ctx.meta(prefix, False)
    emails = {}
    for label in labels:
        spec = cmap["labels"][label]
        email = spec.get("email")
        if spec.get("email_from_description"):
            full = f"{prefix}/{pattern.format(label=label)}"
            found = sorted(set(EMAIL_RE.findall((meta.get(full) or {}).get("Description") or "")))
            email = found[0] if len(found) == 1 else None
        emails[label] = email
    cannot = 0
    state = {}
    decided = True
    read_only = []
    if due:
        state_path = state_path or STATE_PATH
        state = load_state(state_path)
        accounts = None
        if broker is not None:
            try:
                accounts = broker.accounts()
            except Exception as e:  # noqa: BLE001
                out(f"broker /usage unreadable ({type(e).__name__}); the state file alone decides")
        else:
            out("no broker (no token file): the state file alone decides")
        decided = accounts is not None or bool(state)
        every = labels
        labels, plan_lines, cannot = due_plan(labels, emails, accounts, state, now())
        for ln in plan_lines:
            out(ln)
        read_only = read_plan(every, emails, accounts, state, now(), skip=labels)
        if not labels:
            out(f"--due: nothing to prime{f'; {cannot} could not be primed (above)' if cannot else ''}")
            if not read_only:
                return due_exit(0, cannot, decided)
        if read_only:
            out(f"--due: a reading turn for {len(read_only)} reserve(s) the broker cannot ask: "
                f"{', '.join(read_only)}")
        labels = labels + read_only
    base = hashes(files)
    out(f"live sign-in file(s) at start: {short(base)}")
    failed = 0
    for label in labels:
        full = f"{prefix}/{pattern.format(label=label)}"
        email = emails[label]
        cur = hashes(files)
        if cur != base:
            out(f"ABORT before {label}: a live sign-in file changed ({short(cur)}); nothing more run")
            return EXIT_ABORT
        if full not in meta:
            out(f"{label:16} FAIL  no {pattern.format(label=label)} under {prefix}")
            failed += 1
            continue
        try:
            token = token_from_value(ctx.get_one(full)["Value"])
        except Exception as e:  # noqa: BLE001
            out(f"{label:16} FAIL  SSM read: {scrub(mod, str(e))[:200]}")
            failed += 1
            continue
        if not token:
            out(f"{label:16} FAIL  the SSM value holds no single token")
            failed += 1
            continue
        mod.remember(token)
        d = private_dir()
        try:
            before = broker_reading(broker, email)
            if not private_ok(d):
                out(f"{label:16} FAIL  private directory is not 0700")
                failed += 1
                continue
            if dry_run:
                out(f"{label:16} dry   token read from SSM, private dir 0700, no turn | {before}")
                continue
            t0 = now()
            ok, reading, note, err = run_turn(claude, token, d, model, timeout)
            if reading:
                pct, resets, status = reading
                rl = f"weekly={pct:.1f}% resets={fmt_ms(resets)} {seven_days_ahead(resets, t0)} status={status or '-'}"
            else:
                rl = "no rate_limit_event"
            if label in read_only:
                # A reading turn: a refused turn that carries a reading (a capped account) is a reading.
                st = dict(state.get(label) or {})
                fails = 0 if reading else int(st.get("read_fails") or 0) + 1
                st.update(read_at_ms=t0, read_fails=fails)
                if reading:
                    st.update(weekly_pct=reading[0], status=reading[2] or None)
                    if reading[1] and reading[1] > t0:
                        st.update(resets_at_ms=reading[1], until_ms=max(int(st.get("until_ms") or 0), reading[1]))
                    out(f"{label:16} read  {rl}")
                    out(f"{'':16}       {hand_over(broker, email, reading, ok)[1]}")
                else:
                    out(f"{label:16} READFAIL {rl} | {note}: {scrub(mod, err).strip()[-200:]}"
                        + ("" if fails < 2 else f" | {fails} in a row"))
                    if fails >= 2:
                        failed += 1
                state[label] = st
                save_state(state_path, state)
            else:
                line = f"{label:16} {'ok  ' if ok else 'FAIL'}  {rl}"
                if not ok:
                    failed += 1
                    line += f" | {note}: {scrub(mod, err).strip()[-200:]}"
                out(line)
                out(f"{'':16}       before: {before}")
                if broker is not None and reading:
                    out(f"{'':16}       {hand_over(broker, email, reading, ok)[1]}")
                out(f"{'':16}       after:  {broker_reading(broker, email)} (the broker polls on its own cycle)")
                if due:
                    state[label] = dict(state_after(reading, ok, t0), read_at_ms=t0)
                    save_state(state_path, state)
                    out(f"{'':16}       next prime due after {fmt_ms(state[label]['until_ms'])}")
        finally:
            token = None
            shutil.rmtree(d, ignore_errors=True)
            if d.exists():
                out(f"{label:16} WARN  private directory {d} not removed")
        cur = hashes(files)
        if cur != base:
            out(f"ABORT after {label}: a live sign-in file changed ({short(cur)}); nothing more run")
            return EXIT_ABORT
        if first_only:
            out("--first-only: stopping after one account")
            break
    out(f"live sign-in file(s) at end: {short(hashes(files))} (unchanged)")
    return due_exit(failed, cannot, decided)


# ---------------------------------------------------------------- the timer
def install(dst: pathlib.Path, systemctl=("systemctl", "--user"), src: pathlib.Path = UNIT_SRC,
            repo: pathlib.Path = REPO, out=print) -> int:
    """Render ops/systemd/nostromo-batch-prime.{service,timer} for THIS repo path into the user unit
    folder and enable the timer (the same pattern as nostromo-outside-guard.sh --install)."""
    dst.mkdir(parents=True, exist_ok=True)
    for u in UNITS:
        (dst / u).write_text((src / u).read_text().replace("@REPO@", str(repo)))
    for args in (["daemon-reload"], ["enable", "--now", UNITS[1]]):
        if subprocess.run(list(systemctl) + args).returncode != 0:
            out(f"nostromo-batch-prime: systemctl {' '.join(args)} failed")
            return EXIT_FAIL
    subprocess.run(list(systemctl) + ["list-timers", "--no-pager", UNITS[1]])
    return EXIT_OK


def uninstall(dst: pathlib.Path, systemctl=("systemctl", "--user")) -> int:
    subprocess.run(list(systemctl) + ["disable", "--now", UNITS[1]], stderr=subprocess.DEVNULL)
    for u in UNITS:
        (dst / u).unlink(missing_ok=True)
    subprocess.run(list(systemctl) + ["daemon-reload"])
    return EXIT_OK


def unit_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config") / "systemd" / "user"


def logged(out, path: pathlib.Path):
    """`out` that also appends each line, time-stamped, to the --due log (no line holds a token:
    every error text is scrubbed before it reaches out)."""
    def f(line):
        out(line)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as fh:
                fh.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {line}\n")
        except OSError:
            pass
    return f


def take_lock(path: pathlib.Path):
    """An exclusive, non-blocking lock so the timer and a hand run never prime at once. Returns the
    open file (keep it) or None when another run holds it."""
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def main(argv) -> int:
    if argv[:1] == ["selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--labels", help="comma-separated labels (default: every mapped label)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--first-only", action="store_true")
    ap.add_argument("--map", default=str(MAP_PATH))
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--claude")
    ap.add_argument("--no-broker", action="store_true")
    ap.add_argument("--profile")
    ap.add_argument("--region")
    ap.add_argument("--due", action="store_true")
    ap.add_argument("--state", default=str(STATE_PATH))
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    a = ap.parse_args(argv)
    if a.install:
        return install(unit_dir())
    if a.uninstall:
        return uninstall(unit_dir())
    out = print
    lock = None
    if a.due:
        out = logged(print, LOG_PATH)
        lock = take_lock(LOCK_PATH)
        if lock is None:
            out("nostromo-batch-prime --due: another batch-prime run holds the lock. Nothing run.")
            return EXIT_OK
        out(f"--due run starts{' (dry run)' if a.dry_run else ''}")
    try:
        return _main(a, out)
    finally:
        if lock is not None:
            lock.close()


def _main(a, out) -> int:
    mp = pathlib.Path(a.map)
    try:
        cmap = json.loads(mp.read_text())
        assert isinstance(cmap.get("labels"), dict) and cmap.get("ssm_prefix")
    except (OSError, ValueError, AssertionError):
        out(f"nostromo-batch-prime: REFUSED: no readable account map at {mp} (this ship's own data, "
            f"never committed; shape in {EXAMPLE}). Nothing run.")
        return EXIT_REFUSED
    labels = sorted(cmap["labels"])
    if a.labels:
        want = [x.strip() for x in a.labels.split(",") if x.strip()]
        bad = [x for x in want if x not in cmap["labels"]]
        if bad:
            out(f"nostromo-batch-prime: REFUSED: not in the map: {', '.join(bad)}. Nothing run.")
            return EXIT_REFUSED
        labels = want
    claude = resolve_claude(a.claude)
    if claude is None:
        out("nostromo-batch-prime: REFUSED: no real claude binary (the remote-hands wrapper is never "
            "used: it could run the turn on a VM). Pass --claude. Nothing run.")
        return EXIT_REFUSED
    mod = load_ssm_module()
    ns = argparse.Namespace(dir=None, prefix=cmap["ssm_prefix"], root=None, kms_key=None,
                            profile=a.profile, region=a.region)
    try:
        ctx = mod.Ctx(ns)
        return run(ctx, mod, cmap, labels, claude, live_files(), None if a.no_broker else default_broker(),
                   dry_run=a.dry_run, first_only=a.first_only, model=a.model, timeout=a.timeout,
                   out=out, due=a.due, state_path=pathlib.Path(a.state))
    except Exception as e:  # noqa: BLE001 — one redacted line, never a traceback
        out("nostromo-batch-prime: ERROR " + scrub(mod, f"{type(e).__name__}: {e}"))
        return EXIT_FAIL


# ---------------------------------------------------------------- selftest
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time
ctl = json.load(open(%(ctl)r))
tok = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
rec = {"argv": sys.argv, "has_token": bool(tok), "token_on_argv": any(tok and tok in a for a in sys.argv),
       "home": os.environ.get("HOME"), "config": os.environ.get("CLAUDE_CONFIG_DIR"),
       "cwd": os.getcwd(), "env_keys": sorted(os.environ)}
with open(%(log)r, "a") as f:
    f.write(json.dumps(rec) + "\n")
open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "transcript.jsonl"), "w").write("x")
if ctl.get("touch_live"):
    open(ctl["touch_live"], "a").write("changed")
if ctl.get("fail"):
    sys.stderr.write("boom " + tok + "\n"); sys.exit(1)
now = time.time()
print(json.dumps({"type": "system", "subtype": "init"}))
print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected",
      "unifiedWindows": {"seven_day": {"utilization": ctl.get("util", 0.01), "resetsAt": int(now + 7 * 86400 - 60),
                                       "status": "allowed"}}}}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}))
'''


def selftest() -> int:
    import io
    fails = []

    def check(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)

    mod = load_ssm_module()
    root = pathlib.Path(tempfile.mkdtemp(prefix="batch-prime-selftest-"))
    try:
        ctl_p, log_p = root / "ctl.json", root / "calls.jsonl"
        ctl_p.write_text("{}")
        fake = root / "claude-real"
        fake.write_text(FAKE_CLAUDE % {"ctl": str(ctl_p), "log": str(log_p)})
        fake.chmod(0o755)
        live = root / "live.review-fixture.json"
        live.write_text('{"claudeAiOauth": {"accessToken": "box-login"}}')
        toks = {"a": "fixture-649a1", "b": "fixture-ef6e2"}
        prefix = "/nottracked/test"
        cmap = {"ssm_prefix": prefix, "name_pattern": "claude-oauth-{label}.txt",
                "labels": {"a": {"email": "a@example.com"}, "b": {"email_from_description": True},
                           "gone": {"email": "g@example.com"}}}

        class Ctx:
            reads = []

            def meta(self, path, rec):
                return {f"{prefix}/claude-oauth-a.txt": {"Description": "x"},
                        f"{prefix}/claude-oauth-b.txt": {"Description": "b@example.com minted 2026-12-13"}}

            def get_one(self, name):
                Ctx.reads.append(name)
                k = name.rsplit("-", 1)[1].split(".")[0]
                return {"Value": toks[k] + "\n"}

        def batch(labels, **kw):
            lines = []
            so, se = io.StringIO(), io.StringIO()
            from contextlib import redirect_stderr, redirect_stdout
            with redirect_stdout(so), redirect_stderr(se):
                rc = run(Ctx(), mod, cmap, labels, fake, [live], None, out=lines.append, **kw)
            return rc, lines, so.getvalue() + se.getvalue()

        def calls():
            try:
                return [json.loads(x) for x in log_p.read_text().splitlines()]
            except OSError:
                return []

        def leaked(text):
            return any(t in text for t in toks.values()) or "fixture-ef41f" in text

        # 1. a real batch of two accounts
        rc, lines, std = batch(["a", "b"])
        cs = calls()
        check("two accounts: exit 0, one ok line each", rc == 0 and sum(" ok " in ln for ln in lines) == 2)
        check("the line carries weekly %, resets_at and 7d-ahead=yes",
              any("weekly=1.0%" in ln and "7d-ahead=yes" in ln for ln in lines))
        check("the weekly status is the window's own (allowed), not the event's (rejected)",
              all("status=allowed" in ln for ln in lines if " ok " in ln))
        check("the child got the token in its environment", len(cs) == 2 and all(c["has_token"] for c in cs))
        check("the token is never on the child's argv", not any(c["token_on_argv"] for c in cs))
        check("argv is the minimal stream-json turn",
              cs and cs[0]["argv"][1:] == ["-p", "ok", "--output-format", "stream-json", "--verbose",
                                           "--model", "haiku", "--max-turns", "1"])
        check("the child's env is minimal (no inherited ANTHROPIC_/CLAUDE_ keys but its own)",
              all(set(c["env_keys"]) <= {"PATH", "HOME", "CLAUDE_CONFIG_DIR", "TMPDIR", "LANG",
                                         "DISABLE_AUTOUPDATER", "CLAUDE_CODE_OAUTH_TOKEN", "PWD", "LC_CTYPE"}
                  for c in cs))
        check("HOME and CLAUDE_CONFIG_DIR are private and deleted after",
              all(c["config"] and not os.path.exists(c["config"]) and not os.path.exists(c["home"])
                  and "nostromo-prime-" in c["config"] for c in cs))
        check("no token on the batch's stdout, stderr or lines", not leaked(std + "\n".join(lines)))
        check("the live hash is shown and unchanged", any("unchanged" in ln for ln in lines))

        # 2. dry run: token read, no turn
        log_p.unlink()
        Ctx.reads = []
        rc, lines, std = batch(["a", "b"], dry_run=True)
        check("dry run: no turn", not calls())
        check("dry run: each token read from SSM", len(Ctx.reads) == 2 and rc == 0)
        check("dry run: one dry line per account", sum(" dry " in ln for ln in lines) == 2)

        # 3. first-only
        rc, lines, std = batch(["a", "b"], first_only=True)
        check("--first-only runs one account", len(calls()) == 1 and any("--first-only" in ln for ln in lines))

        # 4. a missing parameter fails that account only
        log_p.unlink()
        rc, lines, std = batch(["gone", "a"])
        check("a missing SSM parameter fails that account, the rest run", rc == 1 and len(calls()) == 1)

        # 5. the live file changes during a turn: abort, nothing more
        log_p.unlink()
        ctl_p.write_text(json.dumps({"touch_live": str(live)}))
        rc, lines, std = batch(["a", "b"])
        check("a live-file change aborts the batch (exit 3) before the next account",
              rc == EXIT_ABORT and len(calls()) == 1 and any(ln.startswith("ABORT after a") for ln in lines))

        # 6. a failing turn: FAIL, its stderr (which echoes the token) is scrubbed
        live.write_text('{"claudeAiOauth": {"accessToken": "box-login"}}')
        ctl_p.write_text(json.dumps({"fail": True}))
        rc, lines, std = batch(["a"])
        check("a failing turn is FAIL, exit 1", rc == 1 and any(" FAIL " in ln for ln in lines))
        check("its stderr is scrubbed of the token", not leaked(std + "\n".join(lines)))
        ctl_p.write_text("{}")

        # 7. pure parts
        ev = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": {
            "utilization": 0.27, "resetsAt": "2027-01-01T00:00:00Z", "status": "allowed_warning"}}}}
        pct, resets, status = parse_rate_limit_event(ev)
        check("parse: fraction to percent, RFC 3339 reset, window status",
              pct == 27.0 and resets == 1798761600000 and status == "allowed_warning")
        check("parse: other lines are None", parse_rate_limit_event({"type": "result"}) is None)
        now = 1_000_000_000_000
        check("7d-ahead: yes at 6.99 d, no at 3 d",
              "yes" in seven_days_ahead(now + int(6.99 * DAY_MS), now)
              and "no" in seven_days_ahead(now + 3 * DAY_MS, now))
        wrap = root / "nostromo-remote" / "bin"
        wrap.mkdir(parents=True)
        (wrap / "claude").write_text("#!/bin/sh\n")
        (wrap / "claude").chmod(0o755)
        check("the remote-hands wrapper is refused as the binary", resolve_claude(str(wrap / "claude")) is None)
        check("an explicit real binary is used", resolve_claude(str(fake)) == fake.resolve())
        uc = root / "usage-config.json"
        uc.write_text(json.dumps({"credential_path": str(live), "extra_credential_paths": [str(root / "x")]}))
        check("live files: credential_path plus extras", live_files(uc) == [live, root / "x"])
        check("a hash of an absent file is 'absent'", file_hash(root / "nope") == "absent")
        so = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(so):
            rc = main(["--map", str(root / "absent.json"), "--dry-run"])
        check("a missing map is refused (exit 2)", rc == EXIT_REFUSED and "REFUSED" in so.getvalue())
        mp = root / "map.json"
        mp.write_text(json.dumps(cmap))
        so = io.StringIO()
        with redirect_stdout(so):
            rc = main(["--map", str(mp), "--labels", "zzz", "--dry-run"])
        check("an unmapped --labels entry is refused (exit 2)", rc == EXIT_REFUSED and "zzz" in so.getvalue())

        # 8. --due: the decision (pure)
        T = 1_800_000_000_000
        H = 3_600_000

        def row(email, **kw):
            r = {"email": email, "label": email.split("@")[0], "state": "fresh",
                 "seven_day": {"utilization": 0.0, "resets_at_ms": None, "open": False}}
            r.update(kw)
            return r

        em = {"run": "member3c35af7@example.invalid", "absent": "memberbaba871@example.invalid", "passed": "memberc7064a6@example.invalid", "zero": "member8623c98@example.invalid",
              "primed": "member1c0b8a6@example.invalid", "capped": "memberfcf0c92@example.invalid", "expired": "membere4cc1af@example.invalid",
              "dead": "memberbec9207@example.invalid", "deadll": "member3659e67@example.invalid", "norow": "member56afcc6@example.invalid", "noemail": None}
        accts = [
            row("member3c35af7@example.invalid", seven_day={"utilization": 12.0, "resets_at_ms": T + 3 * DAY_MS, "open": True}),
            row("memberbaba871@example.invalid", usage_unmeasurable=True),
            row("memberc7064a6@example.invalid", seven_day={"utilization": 40.0, "resets_at_ms": T - H, "open": True}),
            row("member8623c98@example.invalid", seven_day={"utilization": 0.0, "resets_at_ms": T + 6 * DAY_MS, "open": True}),
            row("member1c0b8a6@example.invalid"),
            row("memberfcf0c92@example.invalid", capped_until_ms=T + H),
            row("membere4cc1af@example.invalid", token_expires_at_ms=T - 1),
            row("memberbec9207@example.invalid", state="needs_login"),
            row("member3659e67@example.invalid", state="needs_login", token_expires_at_ms=T + 300 * DAY_MS),
            row("member305852f@example.invalid"),
        ]
        st = {"primed": {"primed_at_ms": T - DAY_MS, "until_ms": T + 6 * DAY_MS}}
        due, plines, cannot = due_plan(list(em), em, accts, st, T)
        pl = {ln.split()[0]: ln for ln in plines}
        check("due: a running window (weekly > 0%, reset ahead) is not primed",
              "run" not in due and "window running" in pl["run"])
        check("due: no weekly reading (a long-lived reserve) is primed",
              "absent" in due and "no weekly reading" in pl["absent"])
        check("due: a passed weekly reset is primed", "passed" in due and "reset passed" in pl["passed"])
        check("due: a 0% reading is primed", "zero" in due and "0%" in pl["zero"])
        check("due: an account primed this window is not primed again (state until ahead)",
              "primed" not in due and "primed" in pl["primed"] and " skip " in pl["primed"])
        check("due: a cap mark ahead is not primed", "capped" not in due and "capped until" in pl["capped"])
        check("due: an expired long-lived token is CANNOT, named, not primed",
              "expired" not in due and "CANNOT" in pl["expired"] and "expired" in pl["expired"])
        check("due: needs_login with no long-lived token is CANNOT, named",
              "dead" not in due and "CANNOT" in pl["dead"] and "needs_login" in pl["dead"])
        check("due: needs_login WITH a long-lived token is still primed (the turn uses that token)",
              "deadll" in due)
        check("due: a label the broker has no row for is primed", "norow" in due and "no row" in pl["norow"])
        check("due: a label with no e-mail is CANNOT, named", "CANNOT" in pl["noemail"] and "noemail" not in due)
        check("due: a broker account with no map entry is CANNOT, named",
              any("member305852f@example.invalid" in ln and "CANNOT" in ln and "no map entry" in ln for ln in plines))
        check("due: CANNOT count is every unprimeable account (expired, dead, noemail, stranger)", cannot == 4)
        check("due: every label gets a line (none skipped silently)",
              all(lab in pl for lab in em))
        due, plines, _ = due_plan(["primed", "norow"], em, None, st, T)
        check("due: broker unreadable -> the state file alone decides",
              due == ["norow"] and any("broker unreadable" in ln for ln in plines))
        check("state_after: the turn's own resets_at is the window",
              state_after((1.0, T + 7 * DAY_MS, "allowed"), True, T)["until_ms"] == T + 7 * DAY_MS)
        check("state_after: ok with no reset retries in 6 h; a failure backs off 2 h",
              state_after(None, True, T)["until_ms"] == T + RETRY_NO_RESET_MS
              and state_after(None, False, T)["until_ms"] == T + FAIL_BACKOFF_MS)

        # 9. --due end to end (fake broker, fake claude, real state file)
        class FakeBroker:
            def __init__(self, rows):
                self.rows = rows

            def accounts(self):
                if self.rows is None:
                    raise OSError("down")
                return self.rows

            def row(self, email):
                return next((r for r in self.accounts() if r.get("email") == email), None)

        live.write_text('{"claudeAiOauth": {"accessToken": "box-login"}}')
        ctl_p.write_text("{}")
        log_p.unlink(missing_ok=True)
        sp = root / "state" / "batch-prime-state.json"
        brows = [row("a@example.com", seven_day={"utilization": 33.0, "resets_at_ms": int(time.time() * 1000)
                                                 + 2 * DAY_MS, "open": True}),
                 row("b@example.com", usage_unmeasurable=True)]
        fb = FakeBroker(brows)

        def due_batch(labels, broker, **kw):
            lines = []
            rc = run(Ctx(), mod, cmap, labels, fake, [live], broker, out=lines.append, due=True,
                     state_path=sp, **kw)
            return rc, lines

        rc, lines = due_batch(["a", "b"], fb, dry_run=True)
        check("due dry run: no turn and no state written", not calls() and not sp.exists())
        rc, lines = due_batch(["a", "b"], fb)
        cs = calls()
        check("due: only the due account (b: no reading) gets a turn; a's running window is left",
              rc == 0 and len(cs) == 1 and any(ln.startswith("b ") and " ok " in ln for ln in lines))
        s = load_state(sp)
        check("due: the state records b's window from the turn's own resets_at (~7 d ahead)",
              "b" in s and "a" not in s and s["b"]["until_ms"] > time.time() * 1000 + 6.5 * DAY_MS)
        check("due: the live hash is unchanged after a due prime", any("unchanged" in ln for ln in lines))
        rc, lines = due_batch(["a", "b"], fb)
        check("due: a second run in the same window primes nothing (once per weekly window)",
              rc == 0 and len(calls()) == 1 and any("nothing to prime" in ln for ln in lines))
        later = int(time.time() * 1000) + 8 * DAY_MS
        rc, lines = due_batch(["a", "b"], FakeBroker(None), now=lambda: later)
        check("due: after b's window passes (broker down) both are primed again from the state file",
              len(calls()) == 3)
        ctl_p.write_text(json.dumps({"fail": True}))
        sp.unlink(missing_ok=True)
        log_p.unlink(missing_ok=True)
        rc, lines = due_batch(["b"], fb)
        s = load_state(sp)
        check("due: a failed turn is FAIL (exit 1), named, and backs off 2 h, not every 30 min",
              rc == 1 and any(ln.startswith("b ") and "FAIL" in ln for ln in lines)
              and s.get("b", {}).get("result") == "fail"
              and abs(s.get("b", {}).get("until_ms", 0) - (time.time() * 1000 + FAIL_BACKOFF_MS)) < 60_000)
        check("due: the failed turn's stderr (which echoes the token) is scrubbed", not leaked("\n".join(lines)))
        rc, lines = due_batch(["b"], fb)
        check("due: within the back-off the failed account is not retried", len(calls()) == 1)
        ctl_p.write_text("{}")
        rc, lines = due_batch(["a", "gone"], FakeBroker([row("g@example.com")] + brows))
        check("due: an SSM read failure (no parameter) is FAIL by name, exit 1",
              rc == 1 and any(ln.startswith("gone") and "FAIL" in ln for ln in lines))

        # 9a. readings: a reserve the broker cannot ask is read through its own token and handed over
        ll_row = dict(usage_unmeasurable=True, seven_day={"utilization": 96.0, "resets_at_ms": T + DAY_MS,
                                                          "open": True})
        em2 = {"ll": "member1b09b7d@example.invalid", "fresh": "member282638d@example.invalid", "act": "member5050675@example.invalid", "cap": "member892d13a@example.invalid",
               "exp": "memberb5f3c84@example.invalid", "read": "member0fa388f@example.invalid", "primednow": "memberc9266bc@example.invalid", "norow": "member56afcc6@example.invalid"}
        ac2 = [row("member1b09b7d@example.invalid", **ll_row), row("member282638d@example.invalid"), row("member5050675@example.invalid", is_active=True, **ll_row),
               row("member892d13a@example.invalid", capped_until_ms=T + H, **ll_row), row("memberb5f3c84@example.invalid", token_expires_at_ms=T - 1, **ll_row),
               row("member0fa388f@example.invalid", **ll_row), row("memberc9266bc@example.invalid", **ll_row)]
        st2 = {"read": {"read_at_ms": T - 10 * 60_000}, "ll": {"read_at_ms": T - 2 * H}}
        rp = read_plan(list(em2), em2, ac2, st2, T, skip=["primednow"], every_ms=55 * 60_000)
        check("read plan: only a token-only reserve, not active, not capped, not expired, not read lately, "
              "not primed this run", rp == ["ll"])
        check("read plan: read again once its last turn is old enough",
              read_plan(["read"], em2, ac2, st2, T + H, every_ms=55 * 60_000) == ["read"])
        check("read plan: without the broker's list there is nobody to hand it to",
              read_plan(list(em2), em2, None, st2, T) == [])

        class PostBroker(FakeBroker):
            def __init__(self, rows, code=None):
                super().__init__(rows)
                self.posts, self.code = [], code

            def post_reading(self, email, reading):
                if self.code:
                    raise urllib.error.HTTPError("http://x/usage/reading", self.code, "no", {}, None)
                self.posts.append((email, reading))
                return {"ok": True}

        now_ms = int(time.time() * 1000)
        running = {"utilization": 96.0, "resets_at_ms": now_ms + 2 * DAY_MS, "open": True}
        prow = [row("a@example.com", seven_day=running),
                row("b@example.com", usage_unmeasurable=True, seven_day=running)]
        ctl_p.write_text(json.dumps({"util": 0.97}))
        sp.unlink(missing_ok=True)
        log_p.unlink(missing_ok=True)
        save_state(sp, {"b": {"primed_at_ms": now_ms - DAY_MS, "until_ms": now_ms + 2 * DAY_MS}})
        pb = PostBroker(prow)
        rc, lines = due_batch(["a", "b"], pb)
        s = load_state(sp)
        check("reading: nothing to prime, yet b (token-only reserve) gets one reading turn; a (askable) none",
              rc == 0 and len(calls()) == 1 and any("nothing to prime" in ln for ln in lines)
              and any(ln.startswith("b ") and " read " in ln and "weekly=97.0%" in ln for ln in lines))
        check("reading: handed to the broker with the e-mail and numbers only",
              len(pb.posts) == 1 and pb.posts[0][0] == "b@example.com" and pb.posts[0][1][0] == 97.0
              and pb.posts[0][1][2] == "allowed" and any("handed to the broker" in ln for ln in lines)
              and not leaked(json.dumps(pb.posts) + "\n".join(lines)))
        check("reading: the prime's window is kept and the read time recorded",
              s["b"]["primed_at_ms"] == now_ms - DAY_MS and s["b"]["until_ms"] >= now_ms + 2 * DAY_MS
              and s["b"]["read_at_ms"] >= now_ms and s["b"]["read_fails"] == 0)
        rc, lines = due_batch(["a", "b"], pb)
        check("reading: not read again within READ_EVERY", len(calls()) == 1 and len(pb.posts) == 1)
        rc, lines = due_batch(["a", "b"], pb, now=lambda: int(time.time() * 1000) + READ_EVERY_MS + 1000)
        check("reading: read again after READ_EVERY", len(calls()) == 2 and len(pb.posts) == 2 and rc == 0)
        old = PostBroker(prow, code=404)
        rc, lines = due_batch(["a", "b"], old, now=lambda: int(time.time() * 1000) + 3 * READ_EVERY_MS)
        check("reading: a broker without the route is named and is no failure",
              rc == 0 and any("no /usage/reading (HTTP 404)" in ln for ln in lines))
        ctl_p.write_text(json.dumps({"fail": True}))
        rc1, l1 = due_batch(["a", "b"], pb, now=lambda: int(time.time() * 1000) + 5 * READ_EVERY_MS)
        rc2, l2 = due_batch(["a", "b"], pb, now=lambda: int(time.time() * 1000) + 7 * READ_EVERY_MS)
        check("reading: a turn with no reading is READFAIL by name; red only the second time in a row",
              rc1 == 0 and rc2 == 1 and any(ln.startswith("b ") and "READFAIL" in ln for ln in l1)
              and any("2 in a row" in ln for ln in l2) and not leaked("\n".join(l1 + l2)))
        check("reading: a failed reading turn hands nothing over", len(pb.posts) == 2)
        ctl_p.write_text(json.dumps({"touch_live": str(live), "util": 0.97}))
        rc, lines = due_batch(["a", "b"], pb, now=lambda: int(time.time() * 1000) + 9 * READ_EVERY_MS)
        check("reading: a live sign-in file that changes during a reading turn aborts the run (exit 3), "
              "never 'unchanged'",
              rc == EXIT_ABORT and any(ln.startswith("ABORT after b") for ln in lines)
              and not any("(unchanged)" in ln for ln in lines))
        live.write_text('{"claudeAiOauth": {"accessToken": "box-login"}}')

        class BodyBroker(FakeBroker):
            def post_reading(self, email, reading):
                import io
                raise urllib.error.HTTPError("http://x/usage/reading", 404, "no", {},
                                             io.BytesIO(b'{"error":"unknown account \\"memberd82296c@example.invalid\\"","ok":false}'))

        check("hand_over: a 404 that names an unknown account is not called an older build",
              "vault holds no account" in hand_over(BodyBroker(prow), "memberd82296c@example.invalid", (1.0, now_ms + H, "allowed"))[1])
        n0 = len(pb.posts)
        refused = hand_over(pb, "b@example.com", (40.0, now_ms + H, "allowed"), False)
        check("hand_over: a refused turn's healthy weekly figure is not handed over",
              refused[0] is False and "refused for another reason" in refused[1] and len(pb.posts) == n0)
        check("hand_over: a refused turn whose weekly window is spent is handed over",
              hand_over(pb, "b@example.com", (100.0, now_ms + H, "rejected"), False)[0] is True
              and len(pb.posts) == n0 + 1)
        ctl_p.write_text("{}")
        log_p.unlink(missing_ok=True)
        pm = PostBroker(prow)
        lines = []
        rc = run(Ctx(), mod, cmap, ["a"], fake, [live], pm, out=lines.append)
        check("a plain run hands each turn's reading over too",
              rc == 0 and len(pm.posts) == 1 and pm.posts[0][0] == "a@example.com")
        check("hand_over: no broker, or no reading, is said and is no error",
              hand_over(None, "membera1561b9@example.invalid", (1.0, 1, "allowed"))[0] is False
              and hand_over(pm, "membera1561b9@example.invalid", None)[0] is False)

        # 9b. --due exit codes: CANNOT alone is EXIT_CANNOT (the unit accepts it); a real failure is 1
        check("exit codes: EXIT_CANNOT is distinct from every other exit",
              EXIT_CANNOT not in (EXIT_OK, EXIT_FAIL, EXIT_REFUSED, EXIT_ABORT))
        ctl_p.write_text("{}")
        sp.unlink(missing_ok=True)
        log_p.unlink(missing_ok=True)
        rc, lines = due_batch(["a", "b"], fb)
        check("due exit: all clean (b primed, a's window running, nobody CANNOT) -> 0",
              rc == EXIT_OK and len(calls()) == 1 and not any("CANNOT" in ln for ln in lines))
        sp.unlink(missing_ok=True)
        log_p.unlink(missing_ok=True)
        rc, lines = due_batch(["b"], fb)   # a@example.com is in the broker but not in this run's map
        check(f"due exit: b primed and a@ CANNOT (no map entry) -> {EXIT_CANNOT}, the CANNOT line logged",
              rc == EXIT_CANNOT and len(calls()) == 1
              and any(ln.startswith("b ") and " ok " in ln for ln in lines)
              and any("a@example.com" in ln and "CANNOT" in ln for ln in lines))
        rc, lines = due_batch(["b"], fb)
        check(f"due exit: nothing due and one CANNOT -> {EXIT_CANNOT}, counted in the summary line",
              rc == EXIT_CANNOT and len(calls()) == 1
              and any("nothing to prime; 1 could not be primed" in ln for ln in lines))
        ctl_p.write_text(json.dumps({"fail": True}))
        sp.unlink(missing_ok=True)
        rc, lines = due_batch(["b"], fb)
        check("due exit: a failed prime alongside a CANNOT is still 1 (red)",
              rc == EXIT_FAIL and any(ln.startswith("b ") and "FAIL" in ln for ln in lines)
              and any("CANNOT" in ln for ln in lines))
        ctl_p.write_text("{}")
        cmap["labels"]["noemail"] = {}
        try:
            sp.unlink(missing_ok=True)
            rc, lines = due_batch(["noemail"], FakeBroker(None))
            check("due exit: broker unreachable AND no state, with a CANNOT -> 1 (nothing to decide from)",
                  rc == EXIT_FAIL and any("CANNOT" in ln for ln in lines))
            save_state(sp, {"b": {"primed_at_ms": 1, "until_ms": int(time.time() * 1000) + DAY_MS}})
            rc, lines = due_batch(["noemail", "b"], FakeBroker(None))
            check(f"due exit: broker unreachable but the state decides, with a CANNOT -> {EXIT_CANNOT}",
                  rc == EXIT_CANNOT and any("CANNOT" in ln for ln in lines))
        finally:
            cmap["labels"].pop("noemail", None)

        class DeadSSM(Ctx):
            def meta(self, path, rec):
                raise OSError("ssm unreachable")

        try:
            run(DeadSSM(), mod, cmap, ["b"], fake, [live], fb, out=lambda _l: None, due=True, state_path=sp)
            ssm_raised = False
        except OSError:
            ssm_raised = True
        check("due exit: SSM unreachable raises out of run() (main turns it into ERROR, exit 1)", ssm_raised)

        # 10. lock, log and the timer units
        lk = root / "lk" / ".lock"
        first = take_lock(lk)
        check("lock: a second run cannot take the lock while one holds it",
              first is not None and take_lock(lk) is None)
        first.close()
        again = take_lock(lk)
        check("lock: free again after the first run ends", again is not None)
        again.close()
        lp = root / "lg" / "batch-prime.log"
        seen = []
        logged(seen.append, lp)("b                due   no weekly reading")
        check("log: a --due line is printed and appended with a time stamp",
              seen and lp.read_text().strip().endswith("due   no weekly reading"))
        svc = (UNIT_SRC / UNITS[0]).read_text()
        tmr = (UNIT_SRC / UNITS[1]).read_text()
        check("units: the service runs this script with --due", "bin/nostromo-batch-prime.py --due" in svc
              and "@REPO@" in svc)
        check(f"units: the service accepts exit {EXIT_CANNOT} (CANNOT only) as success, nothing else",
              [ln for ln in svc.splitlines() if ln.startswith("SuccessExitStatus=")]
              == [f"SuccessExitStatus={EXIT_CANNOT}"])
        check("units: the timer fires every 30 minutes on the wall clock",
              "OnCalendar=*:0/30" in tmr and "WantedBy=timers.target" in tmr)
        sc_log = root / "systemctl.log"
        sc = root / "fake-systemctl"
        sc.write_text(f"#!/bin/sh\necho \"$@\" >> {sc_log}\n")
        sc.chmod(0o755)
        dst = root / "units"
        with redirect_stdout(io.StringIO()):
            rc = install(dst, systemctl=(str(sc),), repo=pathlib.Path("/srv/clone"))
        body = (dst / UNITS[0]).read_text() if (dst / UNITS[0]).exists() else ""
        check("install: units rendered for this repo path (no @REPO@ left)",
              rc == 0 and "/srv/clone/bin/nostromo-batch-prime.py --due" in body and "@REPO@" not in body
              and (dst / UNITS[1]).exists())
        check("install: daemon-reload then enable --now the timer",
              sc_log.read_text().splitlines()[:2] == ["daemon-reload", "enable --now nostromo-batch-prime.timer"])
        uninstall(dst, systemctl=(str(sc),))
        check("uninstall: units removed", not any((dst / u).exists() for u in UNITS))
        de = root / "dotenv"
        de.write_text("# c\nBRIDGE_PASS=hunter2\nOBSERVER_TERM_BROKER_URL=http://127.0.0.1:8912\n")
        check("dotenv: reads only the named key", dotenv_value("OBSERVER_TERM_BROKER_URL", de)
              == "http://127.0.0.1:8912" and dotenv_value("NOPE", de) is None)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL'} ({len(fails)} failed)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
