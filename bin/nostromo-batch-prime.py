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
EXIT  0 every account ok; 1 any account failed; 2 bad map, labels or binary (nothing run);
      3 ABORTED: a live sign-in file changed.
The broker's reading (GET /usage, before and after) is printed for comparison; the broker polls on
its own cycle, so its "after" may lag the turn's own reading.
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
import urllib.request
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
MAP_PATH = pathlib.Path(os.environ.get("NOSTROMO_LONG_LIVED_MAP")
                        or HERE.parent / "reports" / "orchestrator" / "long-lived-map.json")
EXAMPLE = "bin/nostromo-long-lived-map.example.json"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN_LINE_RE = re.compile(r"^sk-ant-[A-Za-z0-9_-]+$")
SK_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{4,}")
DAY_MS = 86_400_000
SEVEN_DAYS_LO, SEVEN_DAYS_HI = 6.5 * DAY_MS, 7 * DAY_MS + 3_600_000
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
EXIT_OK, EXIT_FAIL, EXIT_REFUSED, EXIT_ABORT = 0, 1, 2, 3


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


def observer_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or pathlib.Path.home() / ".observer-term-review")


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

    def row(self, email: str):
        req = urllib.request.Request(self.url + "/usage", headers={"Authorization": "Bearer " + self.bearer})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read().decode())
        for a in d.get("accounts") or []:
            if (a.get("email") or "").lower() == email.lower():
                return a
        return None


def default_broker():
    url = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910")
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


# ---------------------------------------------------------------- the batch
def run(ctx, mod, cmap, labels, claude, files, broker, dry_run=False, first_only=False,
        model="haiku", timeout=180, out=print, now=lambda: int(time.time() * 1000)) -> int:
    prefix = cmap["ssm_prefix"].rstrip("/")
    pattern = cmap.get("name_pattern", "claude-oauth-{label}.txt")
    base = hashes(files)
    out(f"live sign-in file(s) at start: {short(base)}")
    meta = ctx.meta(prefix, False)
    failed = 0
    for label in labels:
        spec = cmap["labels"][label]
        full = f"{prefix}/{pattern.format(label=label)}"
        email = spec.get("email")
        if spec.get("email_from_description"):
            found = sorted(set(EMAIL_RE.findall((meta.get(full) or {}).get("Description") or "")))
            email = found[0] if len(found) == 1 else None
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
            line = f"{label:16} {'ok  ' if ok else 'FAIL'}  {rl}"
            if not ok:
                failed += 1
                line += f" | {note}: {scrub(mod, err).strip()[-200:]}"
            out(line)
            out(f"{'':16}       before: {before}")
            out(f"{'':16}       after:  {broker_reading(broker, email)} (the broker polls on its own cycle)")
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
    return EXIT_FAIL if failed else EXIT_OK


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
    a = ap.parse_args(argv)
    mp = pathlib.Path(a.map)
    try:
        cmap = json.loads(mp.read_text())
        assert isinstance(cmap.get("labels"), dict) and cmap.get("ssm_prefix")
    except (OSError, ValueError, AssertionError):
        print(f"nostromo-batch-prime: REFUSED: no readable account map at {mp} (this ship's own data, "
              f"never committed; shape in {EXAMPLE}). Nothing run.")
        return EXIT_REFUSED
    labels = sorted(cmap["labels"])
    if a.labels:
        want = [x.strip() for x in a.labels.split(",") if x.strip()]
        bad = [x for x in want if x not in cmap["labels"]]
        if bad:
            print(f"nostromo-batch-prime: REFUSED: not in the map: {', '.join(bad)}. Nothing run.")
            return EXIT_REFUSED
        labels = want
    claude = resolve_claude(a.claude)
    if claude is None:
        print("nostromo-batch-prime: REFUSED: no real claude binary (the remote-hands wrapper is never "
              "used: it could run the turn on a VM). Pass --claude. Nothing run.")
        return EXIT_REFUSED
    mod = load_ssm_module()
    ns = argparse.Namespace(dir=None, prefix=cmap["ssm_prefix"], root=None, kms_key=None,
                            profile=a.profile, region=a.region)
    try:
        ctx = mod.Ctx(ns)
        return run(ctx, mod, cmap, labels, claude, live_files(), None if a.no_broker else default_broker(),
                   dry_run=a.dry_run, first_only=a.first_only, model=a.model, timeout=a.timeout)
    except Exception as e:  # noqa: BLE001 — one redacted line, never a traceback
        print("nostromo-batch-prime: ERROR " + scrub(mod, f"{type(e).__name__}: {e}"))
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
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL'} ({len(fails)} failed)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
