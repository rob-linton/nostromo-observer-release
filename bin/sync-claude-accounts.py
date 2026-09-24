#!/usr/bin/env python3
"""sync-claude-accounts — share chosen Claude accounts between NOSTROMO hosts through AWS SSM.

The tool behind the /sync-claude-accounts command. It sits OUTSIDE NOSTROMO: the broker is not
changed and is never restarted. The tool talks to SSM through the /ssm-secrets service
(bin/ssm-secrets.py), and hands accounts to the running broker with the broker's OWN existing
behaviour:

  * The broker adds whatever login is in the credentials file (~/.nostromo-review-agent/.review-fixture.json) to its
    account list, including when it swaps away from it (`perform_swap` captures the outgoing
    login first). So to add a borrowed account B, the tool puts B in the credentials file and asks
    the broker to swap straight back to the current login (POST /usage/swap). The broker records B
    and writes the current login back. B sits in the file for about a second. The tool then
    restores the original file exactly, keeping any other keys claude keeps in it.
  * The broker learns an account's EMAIL only when it captures the ACTIVE login on its poll (every
    `usage_poll_interval_secs`, default 180 s). The swap capture above records the account without
    one, so the ACCOUNTS panel showed a bare key prefix (e.g. `1fafa6c9`). So when the broker has no
    email for a borrowed account (a new one, or one added by an older version of this tool), the tool
    instead HOLDS it as the login across one broker poll, staged a few seconds before the poll it
    expects from the rows' `updated_at_ms`, waits until `/usage` shows the email, then swaps back as
    above. The hold is typically 10-20 s; any `claude` turn that starts inside it runs on that
    borrowed account. `sync` does at most one such capture per run (it runs every tick); `repair`
    does them all now.
  * While a borrowed account is the active login, the tool writes each newer lent token into the
    credentials file, and the broker picks it up on its next poll.
  * If the active login is borrowed, about to expire, and nobody lends a newer token, the tool asks
    the broker to swap to the account with the most headroom (only when AUTO failover is on).

Every host stays self-contained. An account is OWNED by the host where it was logged in: that
host alone holds its refresh token and refreshes it, exactly as before. For each account the
operator CHOSE on this host (`choose`, from /sync-claude-accounts):

  * owned here  -> its current ACCESS token is LENT (published to SSM);
  * owned elsewhere and lent by that host -> it is BORROWED (added to this host's broker).

A borrowed account is used by `claude` without a refresh token. This was verified live on claude
2.1.281 (2026-09-24): an access-token-only credentials file answers a turn and never attempts a
refresh. So logging an account in ONCE, on any host, makes it usable wherever it is chosen.

Why never the refresh token: a Claude refresh token works exactly once. Every refresh returns a
new one and kills the old, so two hosts holding one would silently kill each other's copy. This
tool refuses to publish anything that contains one.

    SSM  /nottracked/claude-accounts/<account uuid>   SecureString JSON {account_key, email,
                                                     owner, published_ms, claudeAiOauth{
                                                     accessToken, expiresAt, scopes,
                                                     subscriptionType, rateLimitTier}}
                                                     (NO refreshToken)
         /nottracked/claude-accounts-inuse/<host>     {account_key}: which account each host is
                                                     running on (shown by `status`)

Limits of doing this without a broker change:
  * Each time an account is added (or a newer copy of one), the broker records a swap, which
    starts its 15-minute auto-failover cooldown. So the tool only does it while the active
    account is below INTRO_MAX_ACTIVE_UTIL %, and adds all accounts that need it in one go.
  * The running broker marks a borrowed account "needs login" in the last 40 min of its token
    (it tries to refresh it and has no refresh token), until the owner lends the next token and
    the tool adds that copy.

Needed: an authenticated `aws` CLI (the one every term already has), this repo cloned, and the
broker running. Trust boundary: anyone who can read /nottracked/claude-accounts* with those AWS
credentials can use the lent accounts until their tokens expire (~8 h). The same boundary guards
every /nottracked secret.

Subcommands:
  list [--json]            accounts that can be chosen: logged in here, or lent by other hosts
  choose EMAIL... | --all | --none
                           save this host's choice ($NOSTROMO_REVIEW_OBSERVER_TERM_DIR/claude-account-sync.json)
  sync                     lend + borrow per the saved choice (run by /tick; no choice = no-op);
                           records at most one missing email per run
  repair                   the same, recording EVERY missing email now (each holds the login up to
                           one broker poll, usually 10-20 s)
  status                   what is lent, borrowed and in use (never a token)
  selftest                 offline test against a fake AWS and a fake broker

Env: NOSTROMO_REVIEW_OBSERVER_TERM_DIR (default ~/.observer-term-review) · OBSERVER_TERM_BROKER_URL (else BROKER_BIND
from the repo .env, else 127.0.0.1:8910) · NOSTROMO_SYNC_HOST (override this host's name) ·
CLAUDE_SECURESTORAGE_CONFIG_DIR / CLAUDE_CONFIG_DIR (credentials location, same rule as the
broker) · SSM_SECRETS_AWS / NOSTROMO_SYNC_USAGE_URL (test fakes). AWS credentials/region: the aws
CLI defaults, or --profile/--region. Nothing here ever prints a token.
Exit codes: 0 ok · 1 error (AWS or broker) · 2 refused/usage.
"""
from __future__ import annotations

raise SystemExit('Account transfer is disabled in this review.')

import argparse
import getpass
import importlib.util
import json
import os
import pathlib
import shutil
import socket
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
PREFIX = "/nottracked/claude-accounts"
INUSE_PREFIX = "/nottracked/claude-accounts-inuse"
# The only credential fields ever lent: everything claude needs to USE an account, and nothing
# that lets the holder refresh it.
ACCESS_KEYS = ("accessToken", "expiresAt", "scopes", "subscriptionType", "rateLimitTier")
# Don't lend or borrow a token with less than this left.
MIN_LEFT_MS = 20 * 60 * 1000
# Re-add a borrowed account when the broker's copy has less than this left and a newer one is lent.
# (The broker stops using a token it can't refresh 40 min before expiry.)
REINTRO_BELOW_MS = 60 * 60 * 1000
# Adding accounts means one swap back onto the current login. Only do it when that login has this
# much life left (so the broker won't refresh it mid-swap) ...
INTRO_ACTIVE_MIN_LEFT_MS = 60 * 60 * 1000
# ... and is below this utilization %, because the swap starts the broker's auto-failover cooldown.
INTRO_MAX_ACTIVE_UTIL = 80.0
# Re-publish an unchanged token or in-use record at least this often, and ignore an in-use record
# older than INUSE_STALE_MS (its host has stopped syncing).
REPUBLISH_MS = 30 * 60 * 1000
INUSE_STALE_MS = 75 * 60 * 1000
# Claude Code's credential lock (proper-lockfile): an atomic mkdir of `${realpath(configDir)}.lock`,
# stale after 10 s. The broker uses the same (usage.rs ClaudeLock).
LOCK_STALE_S = 10.0
LOCK_TRIES = 8
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
# Email capture (see the docstring): stage the borrowed login this long before the broker's expected
# poll, and give up waiting for its email this long after one full poll interval.
CAPTURE_LEAD_MS = 8 * 1000
CAPTURE_GRACE_S = 30
# `sync` (run every tick) captures at most this many emails per run; `repair` does them all.
CAPTURES_PER_SYNC = 1


def _load_ssm_module():
    spec = importlib.util.spec_from_file_location("ssm_secrets", HERE / "ssm-secrets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ssm = _load_ssm_module()


class BrokerError(Exception):
    pass


class LockBusy(Exception):
    pass


# ----------------------------------------------------------------------------- local state
def term_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or "~/.observer-term-review").expanduser()


def choice_path() -> pathlib.Path:
    return term_dir() / "claude-account-sync.json"


def state_path() -> pathlib.Path:
    return term_dir() / "claude-account-sync-state.json"


def claude_config_dir() -> pathlib.Path:
    """Same rule as the broker (usage.rs claude_config_dir) and claude itself."""
    base = os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
    return pathlib.Path(base).expanduser() if base else pathlib.Path("~/.nostromo-review-agent").expanduser()


def creds_path() -> pathlib.Path:
    return claude_config_dir() / ".review-fixture.json"


def this_host() -> str:
    """Host AND login: several logins on one box each run their own broker and vault."""
    if os.environ.get("NOSTROMO_SYNC_HOST"):
        return os.environ["NOSTROMO_SYNC_HOST"].lower()
    name = "%s-%s" % (socket.gethostname().split(".")[0], getpass.getuser())
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in name.lower())


def read_json(p: pathlib.Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def write_private(p: pathlib.Path, obj) -> None:
    """Atomic 0600 write (tmp in the same dir, then rename)."""
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = p.with_name("." + p.name + ".nostromo-sync.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(obj, fh, indent=1)
    os.replace(tmp, p)


def now_ms() -> int:
    return int(time.time() * 1000)


def load_choice():
    """(all, set of lower-cased emails), or None when this host has never chosen."""
    c = read_json(choice_path(), None)
    if not isinstance(c, dict):
        return None
    return bool(c.get("all")), {str(e).lower() for e in c.get("emails") or []}


def include_full() -> bool:
    """True when the operator chose to add borrowed accounts even at or over the failover threshold
    (`choose --include-full`). The broker still never fails over TO an account over its threshold,
    so this only puts the account in the broker's list, ready for when it gets headroom."""
    c = read_json(choice_path(), None)
    return isinstance(c, dict) and bool(c.get("include_full"))


def chosen(email, choice) -> bool:
    if choice is None or not email:
        return False
    all_, emails = choice
    return all_ or str(email).lower() in emails


def vault_accounts() -> dict:
    """The broker's account list as it last wrote it to disk (it rewrites it every poll)."""
    v = read_json(term_dir() / "usage-accounts.json", {})
    accts = v.get("accounts", {})
    return accts if isinstance(accts, dict) else {}


def oauth_of(entry) -> dict:
    return (entry or {}).get("raw_oauth") or {}


def owned_accounts(vault=None) -> dict:
    """Accounts logged in HERE: the broker holds their refresh token."""
    return {k: e for k, e in (vault if vault is not None else vault_accounts()).items()
            if oauth_of(e).get("refreshToken")}


def key_for_token(vault: dict, token):
    if not token:
        return None
    for key, e in vault.items():
        if oauth_of(e).get("accessToken") == token:
            return key
    return None


def read_live() -> dict:
    """The credentials file as JSON ({} if missing/unreadable)."""
    d = read_json(creds_path(), {})
    return d if isinstance(d, dict) else {}


def live_oauth(d: dict) -> dict:
    o = d.get("claudeAiOauth")
    return o if isinstance(o, dict) else {}


def active_account_key(vault=None):
    """The account in the live credentials file, matched to the broker's list by access token."""
    return key_for_token(vault if vault is not None else vault_accounts(),
                         live_oauth(read_live()).get("accessToken"))


def lendable(raw: dict) -> dict:
    return {k: raw[k] for k in ACCESS_KEYS if k in raw}


def exp_of(o) -> int:
    try:
        return int((o or {}).get("expiresAt") or 0)
    except (TypeError, ValueError):
        return 0


def fmt_left(expires_ms) -> str:
    try:
        m = (int(expires_ms) - now_ms()) // 60000
    except (TypeError, ValueError):
        return "?"
    return "expired" if m <= 0 else ("%dh%02dm" % (m // 60, m % 60) if m >= 60 else "%dm" % m)


# ----------------------------------------------------------------------------- claude credentials
class ClaudeLock:
    """Claude Code's own credential mutex (see LOCK_STALE_S). Held only for a read-then-write."""

    def __init__(self):
        self.path = os.path.realpath(str(claude_config_dir())) + ".lock"

    def __enter__(self):
        for attempt in range(LOCK_TRIES):
            try:
                os.mkdir(self.path)
                return self
            except FileExistsError:
                try:
                    age = time.time() - os.stat(self.path).st_mtime
                except FileNotFoundError:
                    continue
                if age > LOCK_STALE_S:
                    try:
                        os.rmdir(self.path)
                    except OSError:
                        pass
                    continue
                time.sleep(0.3 + 0.2 * attempt)
        raise LockBusy("claude's credentials lock %s stayed busy" % self.path)

    def __exit__(self, *exc):
        try:
            os.rmdir(self.path)
        except OSError:
            pass
        return False


def write_live(d: dict) -> None:
    p = creds_path()
    tmp = p.with_name(p.name + ".nostromo-sync.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(d, fh)
    os.replace(tmp, p)


# ----------------------------------------------------------------------------- broker + usage API
def broker_base() -> str:
    url = os.environ.get("OBSERVER_TERM_BROKER_URL")
    if not url:
        bind = None
        env = REPO_ROOT / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                line = line.strip()
                if line.startswith("BROKER_BIND="):
                    bind = line.split("=", 1)[1].strip().strip("'\"")
        url = "http://" + (bind or "127.0.0.1:8910")
    return url.rstrip("/")


def broker(method: str, path: str, body=None, timeout=90) -> dict:
    try:
        token = (term_dir() / "token").read_text().strip()
    except OSError as e:
        raise BrokerError("no broker token (%s)" % e)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(broker_base() + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise BrokerError("%s %s -> HTTP %s: %s" % (method, path, e.code,
                                                    ssm.redact(e.read()[:300].decode("utf-8", "replace"))))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise BrokerError("broker not reachable at %s (%s)" % (broker_base(), e))


def usage_config() -> tuple:
    """(swap threshold %, windows) from the broker's config file, with the broker's defaults."""
    c = read_json(term_dir() / "usage-config.json", {}) or {}
    thr = c.get("swap_threshold_pct", 90.0)
    win = c.get("swap_windows") or ["five_hour", "seven_day"]
    try:
        thr = float(thr)
    except (TypeError, ValueError):
        thr = 90.0
    return thr, win


def poll_interval_s() -> float:
    """The broker's usage poll interval: its config file, else its env override, else 180 s, with
    the broker's own 10 s floor. NOSTROMO_SYNC_POLL_SECS overrides it (the selftest's fast fake)."""
    v = os.environ.get("NOSTROMO_SYNC_POLL_SECS")
    if v:
        return max(0.2, float(v))
    c = read_json(term_dir() / "usage-config.json", {}) or {}
    v = os.environ.get("NOSTROMO_USAGE_POLL_SECS") or c.get("usage_poll_interval_secs") or 180
    try:
        return max(10.0, float(v))
    except (TypeError, ValueError):
        return 180.0


def broker_row(usage: dict, key: str):
    return next((r for r in usage.get("accounts") or [] if r.get("account_key") == key), None)


def util_of(row: dict, windows) -> float:
    return max([float(((row.get(w) or {}).get("utilization")) or 0.0) for w in windows] or [0.0])


def account_util(access_token: str, windows) -> float:
    """The account's utilization % straight from Anthropic's usage endpoint (the one the broker
    polls), for an account the broker doesn't know yet. The token goes in a header, in-process."""
    req = urllib.request.Request(os.environ.get("NOSTROMO_SYNC_USAGE_URL") or USAGE_URL)
    req.add_header("Authorization", "Bearer " + access_token)
    req.add_header("anthropic-beta", "oauth-2025-04-20")
    req.add_header("User-Agent", "nostromo-sync-claude-accounts")
    with urllib.request.urlopen(req, timeout=20) as r:
        return util_of(json.loads(r.read() or b"{}"), windows)


# ----------------------------------------------------------------------------- SSM access
def _ensure_aws_cli() -> None:
    """Point ssm-secrets at a per-user aws install (e.g. ~/.local/bin/aws) when PATH misses it."""
    if os.environ.get("SSM_SECRETS_AWS") or shutil.which("aws"):
        return
    for cand in ("~/.local/bin/aws", "/usr/local/bin/aws", "/opt/homebrew/bin/aws", "/usr/bin/aws"):
        c = pathlib.Path(cand).expanduser()
        if c.exists() and os.access(str(c), os.X_OK):
            os.environ["SSM_SECRETS_AWS"] = str(c)
            return


def make_ctx(prefix: str, a) -> "ssm.Ctx":
    _ensure_aws_cli()
    ns = argparse.Namespace(dir=str(term_dir() / ".claude-account-sync"), prefix=prefix, root=None,
                            kms_key=None, profile=getattr(a, "profile", None),
                            region=getattr(a, "region", None))
    return ssm.Ctx(ns)


def put_param(ctx, name: str, value_obj: dict, description: str) -> None:
    value = json.dumps(value_obj, separators=(",", ":"), sort_keys=True)
    if "refreshToken" in value:
        raise ssm.Refused("refusing to publish a value containing a refresh token")
    ssm.remember(value)
    full = "%s/%s" % (ctx.prefix, name)
    try:
        ctx.meta_one(full)
        exists = True
    except ssm.AwsError:
        exists = False
    ctx.put(full, value, description, "Standard", ctx.kms_key, overwrite=exists,
            source="sync-claude-accounts")


def list_values(ctx) -> dict:
    """{parameter leaf name: parsed JSON value} for every direct child of the prefix."""
    out = {}
    for name, p in ctx.remote(with_values=True).items():
        try:
            out[name] = json.loads(p.get("Value") or "")
        except ValueError:
            continue
    return out


def offers(a, host: str) -> dict:
    """Accounts OTHER hosts lend: {account_key: {email, owner, published_ms, claudeAiOauth}},
    the latest-expiring copy per account. Refresh tokens, own offers and malformed ones dropped."""
    best = {}
    for name, v in list_values(make_ctx(PREFIX, a)).items():
        acc = v.get("claudeAiOauth") or {}
        owner = str(v.get("owner") or "").lower()
        key = v.get("account_key") or name
        if not owner or owner == host or "refreshToken" in acc or not acc.get("accessToken"):
            continue
        if key not in best or exp_of(acc) > exp_of(best[key]["claudeAiOauth"]):
            best[key] = {"email": v.get("email"), "owner": owner,
                         "published_ms": v.get("published_ms"), "claudeAiOauth": lendable(acc)}
    return best


def in_use_elsewhere(a, host: str) -> dict:
    """{account_key: [hosts]} for every other host's fresh in-use record."""
    out, now = {}, now_ms()
    for name, v in list_values(make_ctx(INUSE_PREFIX, a)).items():
        h = str(v.get("host") or name).lower()
        k = v.get("account_key")
        if k and h != host and now - int(v.get("published_ms") or 0) < INUSE_STALE_MS:
            out.setdefault(k, []).append(h)
    return out


# ----------------------------------------------------------------------------- lending
def lend(a, host: str, choice, state: dict) -> tuple:
    """Publish chosen owned accounts' access tokens; withdraw ones no longer owned/chosen; publish
    which account this host runs on. Returns (lent, skipped, withdrawn)."""
    now = now_ms()
    ctx = make_ctx(PREFIX, a)
    published = state.setdefault("published", {})
    vault = vault_accounts()
    to_lend = {k: e for k, e in owned_accounts(vault).items() if chosen(e.get("email"), choice)}
    lent = 0
    for key, e in to_lend.items():
        acc = lendable(oauth_of(e))
        exp = exp_of(acc)
        if not acc.get("accessToken") or exp - now < MIN_LEFT_MS:
            continue
        last = published.get(key) or {}
        if last.get("expiresAt") == exp and now - int(last.get("at", 0)) < REPUBLISH_MS:
            continue
        put_param(ctx, key, {"v": 1, "account_key": key, "email": e.get("email"), "owner": host,
                             "published_ms": now, "claudeAiOauth": acc},
                  "Claude account %s: a borrowable ACCESS token (no refresh token), lent by NOSTROMO "
                  "host %s to hosts that chose it in /sync-claude-accounts. JSON {account_key, email, "
                  "owner, published_ms, claudeAiOauth{accessToken, expiresAt, scopes, subscriptionType, "
                  "rateLimitTier}}. Written by bin/sync-claude-accounts.py; do not edit by hand."
                  % (e.get("email") or key, host))
        published[key] = {"expiresAt": exp, "at": now, "email": e.get("email")}
        lent += 1
    withdrawn = 0
    for key in [k for k in published if k not in to_lend]:
        try:
            cur = json.loads(ctx.get_one("%s/%s" % (PREFIX, key)).get("Value") or "{}")
        except (ssm.AwsError, ValueError):
            cur = {}
        if str(cur.get("owner") or "").lower() == host:
            ctx.aws(["ssm", "delete-parameters", "--names", "%s/%s" % (PREFIX, key)])
            withdrawn += 1
        published.pop(key, None)
    active = active_account_key(vault)
    if active != state.get("inuse") or now - int(state.get("inuse_at", 0)) >= REPUBLISH_MS:
        put_param(make_ctx(INUSE_PREFIX, a), host,
                  {"v": 1, "host": host, "account_key": active, "published_ms": now},
                  "Which Claude account NOSTROMO host %s is running on (account_key, or null), shown "
                  "by `sync-claude-accounts status`. Not a credential. Written by "
                  "bin/sync-claude-accounts.py." % host)
        state["inuse"], state["inuse_at"] = active, now
    return lent, len(to_lend) - lent, withdrawn


# ----------------------------------------------------------------------------- borrowing
def renew_active(offer_oauth: dict, old_token: str) -> bool:
    """The active login is a borrowed account: write its newer lent token into the credentials
    file (other keys kept). The broker captures it on its next poll."""
    with ClaudeLock():
        d = read_live()
        if live_oauth(d).get("accessToken") != old_token:
            return False  # the login changed meanwhile: leave it
        d["claudeAiOauth"] = dict(offer_oauth)
        write_live(d)
    return True


def introduce(key: str, offer_oauth: dict, active_key: str, notes: list) -> bool:
    """Get the running broker to record a borrowed account: put it in the credentials file, ask the
    broker to swap back to the current login (it captures the outgoing login first), then restore
    the original file exactly. See the module docstring."""
    b_tok = offer_oauth["accessToken"]
    with ClaudeLock():
        orig = read_live()
        a_tok = live_oauth(orig).get("accessToken")
        # The broker will write ITS copy of the current login back, so it must equal the file
        # (same refresh token too), or a newer rotated token would be lost.
        if oauth_of(vault_accounts().get(active_key)) != live_oauth(orig):
            notes.append("the active login changed; adding accounts again next sync")
            return False
        staged = dict(orig)
        staged["claudeAiOauth"] = dict(offer_oauth)
        write_live(staged)
    err = None
    try:
        broker("POST", "/usage/swap", {"target_key": active_key})
    except BrokerError as e:
        err = e
    finally:
        restore_live(orig, a_tok, b_tok, notes)
    if err is not None:
        notes.append("could not add an account: %s" % err)
        return False
    got = oauth_of(vault_accounts().get(key)).get("accessToken") == b_tok
    if not got:
        notes.append("the broker did not record %s after the swap; is it the NOSTROMO broker for this "
                     "login (%s)?" % (key, broker_base()))
    return got


def restore_live(orig: dict, a_tok, b_tok, notes: list) -> None:
    """Put the credentials file back as it was before a staged login (other keys included), unless
    someone else (the broker's own failover, a /login) changed the login meanwhile: keep theirs."""
    with ClaudeLock():
        cur = read_live()
        merged = dict(orig)
        merged.update({k: v for k, v in cur.items() if k != "claudeAiOauth"})
        tok = live_oauth(cur).get("accessToken")
        if tok in (a_tok, b_tok) or not tok:
            merged["claudeAiOauth"] = orig["claudeAiOauth"]
        else:
            merged["claudeAiOauth"] = cur["claudeAiOauth"]
            notes.append("the login changed during the swap; left the new one in place")
        if merged != cur:
            write_live(merged)


def capture(key: str, offer_oauth: dict, active_key: str, email, notes: list) -> bool:
    """Get the running broker to record a borrowed account WITH its email: hold it as the login
    across one broker poll (the only place the broker reads an email), then swap back to the
    current login and restore the credentials file exactly. See the module docstring. Returns True
    when the broker's /usage shows the account's email."""
    name = email or key
    b_tok = offer_oauth["accessToken"]
    interval = poll_interval_s()
    try:
        rows = broker("GET", "/usage").get("accounts") or []
    except BrokerError as e:
        notes.append("could not capture %s: %s" % (name, e))
        return False
    # Stage a few seconds before the poll the broker should run next, so the hold stays short.
    lead = min(CAPTURE_LEAD_MS, int(interval * 500))
    last = max([int(r.get("updated_at_ms") or 0) for r in rows] or [0])
    if last:
        nxt = last + int(interval * 1000)
        while nxt - lead < now_ms():
            nxt += int(interval * 1000)
        time.sleep(max(0.0, (nxt - lead - now_ms()) / 1000.0))
    with ClaudeLock():
        orig = read_live()
        a_tok = live_oauth(orig).get("accessToken")
        # The broker refreshes an inactive account 40 min before expiry; the current login must not
        # reach that while it is set aside, or restoring the file would put back a spent token.
        if exp_of(live_oauth(orig)) - now_ms() < INTRO_ACTIVE_MIN_LEFT_MS:
            notes.append("the current login expires within the hour; capturing %s later" % name)
            return False
        # The swap back writes the broker's copy of the current login, so it must equal the file.
        if oauth_of(vault_accounts().get(active_key)) != live_oauth(orig):
            notes.append("the active login changed; capturing %s next sync" % name)
            return False
        staged = dict(orig)
        staged["claudeAiOauth"] = dict(offer_oauth)
        write_live(staged)
    got, err, t0 = False, None, time.time()
    step = min(2.0, max(0.1, interval / 4.0))
    try:
        while time.time() < t0 + interval + CAPTURE_GRACE_S:
            time.sleep(step)
            if live_oauth(read_live()).get("accessToken") != b_tok:
                notes.append("the login changed while %s was held; stopped holding it" % name)
                break
            row = broker_row(broker("GET", "/usage"), key)
            if row and row.get("email"):
                got = True
                break
        if live_oauth(read_live()).get("accessToken") == b_tok:
            broker("POST", "/usage/swap", {"target_key": active_key})
    except BrokerError as e:
        err = e
    finally:
        restore_live(orig, a_tok, b_tok, notes)
    if err is not None:
        notes.append("could not capture %s: %s" % (name, err))
        return False
    if not got:
        notes.append("the broker did not record the email for %s within %ds; trying again next sync"
                     % (name, int(time.time() - t0)))
    return got


def swap_keeping_extras(target_key: str) -> None:
    """POST /usage/swap, then put back any other keys the credentials file held: the broker's
    swap rewrites the file with only `claudeAiOauth`."""
    with ClaudeLock():
        orig = read_live()
    broker("POST", "/usage/swap", {"target_key": target_key})
    with ClaudeLock():
        cur = read_live()
        extras = {k: v for k, v in orig.items() if k != "claudeAiOauth" and k not in cur}
        if extras and live_oauth(cur):
            cur.update(extras)
            write_live(cur)


def best_target(usage: dict, vault: dict, active_key: str, thr: float, windows):
    """Where to go when the active borrowed login is about to die: a fresh, enabled, non-active
    account below the threshold with a usable token, most headroom first."""
    now = now_ms()
    cands = []
    for r in usage.get("accounts") or []:
        k = r.get("account_key")
        e = vault.get(k)
        if (k == active_key or r.get("is_active") or r.get("state") != "fresh"
                or not r.get("auto_enabled", True) or e is None):
            continue
        o = oauth_of(e)
        if not o.get("refreshToken") and exp_of(o) - now < INTRO_ACTIVE_MIN_LEFT_MS:
            continue
        u = util_of(r, windows)
        if u < thr:
            cands.append((u, k))
    return min(cands)[1] if cands else None


def stuck_reason(usage: dict, thr: float, windows):
    """Why failover can't move off an over-threshold active account (None when it isn't stuck).
    The broker skips this case silently; saying it is the tool's job."""
    rows = usage.get("accounts") or []
    act = next((r for r in rows if r.get("is_active")), None)
    if act is None or util_of(act, windows) < thr:
        return None
    others = [r for r in rows if r is not act]
    login = sum(1 for r in others if r.get("state") == "needs_login")
    off = sum(1 for r in others if r.get("state") != "needs_login" and not r.get("auto_enabled", True))
    full = sum(1 for r in others if r.get("state") != "needs_login" and r.get("auto_enabled", True)
               and util_of(r, windows) >= thr)
    if len(others) - login - off - full > 0:
        return None
    return ("active account %s is at %.0f%% (threshold %.0f%%) and no other account can take over: "
            "%d other(s) — %d need login, %d disabled, %d also at/over the threshold%s"
            % (act.get("label") or act.get("email"), util_of(act, windows), thr, len(others), login, off,
               full, "" if usage.get("autoswap") else " (failover is in MANUAL mode)"))


def borrow(host: str, offered: dict, choice, notes: list, max_captures=CAPTURES_PER_SYNC) -> dict:
    """Add/refresh chosen borrowed accounts in the running broker, with their emails. Returns
    counters. `max_captures` (None = no limit) bounds the email captures, which hold the login."""
    now = now_ms()
    thr, windows = usage_config()
    stats = {"added": 0, "renewed": 0, "moved": 0, "waiting": 0, "emails": 0}
    vault = vault_accounts()
    owned = owned_accounts(vault)
    want = {k: o for k, o in offered.items()
            if k not in owned and chosen(o.get("email"), choice)
            and exp_of(o["claudeAiOauth"]) - now >= MIN_LEFT_MS}
    live = live_oauth(read_live())
    active = key_for_token(vault, live.get("accessToken"))
    active_borrowed = bool(live.get("accessToken")) and not live.get("refreshToken")

    # 1. A borrowed account is active: keep it on the newest lent token.
    if active_borrowed and active in want and exp_of(want[active]["claudeAiOauth"]) > exp_of(live) + 60_000:
        if renew_active(want[active]["claudeAiOauth"], live["accessToken"]):
            stats["renewed"] += 1
            live = live_oauth(read_live())

    try:
        usage = broker("GET", "/usage")
    except BrokerError as e:
        notes.append(str(e))
        return stats

    # 2. The active borrowed login is about to expire and nobody lends a newer one: move off it.
    if active_borrowed and exp_of(live) - now < MIN_LEFT_MS:
        target = best_target(usage, vault, active, thr, windows)
        if not usage.get("autoswap"):
            notes.append("the active login is borrowed and expires in %s with no newer token lent; "
                         "failover is MANUAL, so switch accounts in the XO's ACCOUNTS panel"
                         % fmt_left(exp_of(live)))
        elif target:
            try:
                swap_keeping_extras(target)
                stats["moved"] += 1
                active = target
                live = live_oauth(read_live())
                vault = vault_accounts()
            except (BrokerError, LockBusy) as e:
                notes.append("could not move off the expiring borrowed login: %s" % e)
        else:
            notes.append("the active login is borrowed and expires in %s; no account can take over"
                         % fmt_left(exp_of(live)))

    # 3. Add chosen accounts the broker doesn't have yet, or has only an expiring copy of.
    def needs_adding(k):
        e = vault.get(k)
        if e is None:
            return True
        o = oauth_of(e)
        return (not o.get("refreshToken") and exp_of(want[k]["claudeAiOauth"]) > exp_of(o) + 10 * 60_000
                and exp_of(o) - now < REINTRO_BELOW_MS)
    def no_email(k):
        return not (broker_row(usage, k) or {}).get("email")
    # Accounts the broker has without an email (added by the swap capture) need a capture too.
    todo = sorted(k for k in want if k != active and (needs_adding(k) or no_email(k)))
    if todo:
        row = next((r for r in usage.get("accounts") or [] if r.get("account_key") == active), None)
        ready = active and row is not None and oauth_of(vault.get(active)) == live \
            and exp_of(live) - now >= INTRO_ACTIVE_MIN_LEFT_MS
        if not ready:
            notes.append("%d chosen account(s) wait: the broker hasn't settled on the current login "
                         "yet (next sync)" % len(todo))
            stats["waiting"] = len(todo)
        elif util_of(row, windows) >= INTRO_MAX_ACTIVE_UTIL:
            notes.append("%d chosen account(s) wait: the active account is at %.0f%%, and adding "
                         "accounts would pause auto-failover for its cooldown" % (len(todo), util_of(row, windows)))
            stats["waiting"] = len(todo)
        else:
            for k in todo:
                o = want[k]
                # An account the broker already polls: use the broker's figure. Asking Anthropic
                # again from here adds one more reader of an account that several hosts may be
                # running on, and that endpoint answers 429 under load, which left accounts
                # without their email for good (2026-09-24: both such accounts, valid tokens).
                brow = broker_row(usage, k)
                if brow is not None and any((brow.get(w) or {}).get("utilization") is not None
                                            for w in windows):
                    u = util_of(brow, windows)
                else:
                    try:
                        u = account_util(o["claudeAiOauth"]["accessToken"], windows)
                    except (urllib.error.URLError, OSError, ValueError) as e:
                        notes.append("%s: could not read its usage (%s); not added"
                                     % (o.get("email"), type(e).__name__))
                        continue
                over = u >= thr
                if over and not include_full():
                    notes.append("%s is at %.0f%%; not added until it has headroom" % (o.get("email"), u))
                    continue
                new = k not in vault
                try:
                    budget = max_captures is None or stats["emails"] < max_captures
                    if no_email(k) and not over and budget:
                        # Held as the login across one broker poll, so never an account the
                        # broker's failover would swap straight off.
                        if capture(k, o["claudeAiOauth"], active, o.get("email"), notes):
                            stats["emails"] += 1
                            stats["added"] += int(new)
                    else:
                        if no_email(k):
                            stats["waiting"] += 1  # its email is recorded on a later sync
                            if over:
                                notes.append("%s is at %.0f%%: its email is recorded once it has "
                                             "headroom" % (o.get("email"), u))
                        # Add it now anyway (without its email), so failover can use it at once.
                        if needs_adding(k) and introduce(k, o["claudeAiOauth"], active, notes):
                            stats["added"] += 1
                except LockBusy as e:
                    notes.append(str(e))
                    break
            if stats["waiting"]:
                notes.append("%d account(s) in the broker without an email yet, shown by key; one is "
                             "recorded per sync, `repair` records them all now" % stats["waiting"])

    why = stuck_reason(usage, thr, windows)
    if why:
        notes.append("failover: " + why)
    return stats


# ----------------------------------------------------------------------------- commands
def candidates(host, offered, in_use, choice) -> list:
    """The accounts the operator can choose between (no tokens)."""
    rows, now = {}, now_ms()
    vault = vault_accounts()
    active = active_account_key(vault)
    for key, e in owned_accounts(vault).items():
        rows[key] = {"account_key": key, "email": e.get("email"), "where": "logged in here",
                     "token_left": fmt_left(exp_of(oauth_of(e))), "active_here": key == active}
    for key, o in offered.items():
        if key in rows:
            rows[key]["also_lent_by"] = o["owner"]
            continue
        exp = exp_of(o["claudeAiOauth"])
        rows[key] = {"account_key": key, "email": o.get("email"), "where": "lent by " + o["owner"],
                     "token_left": fmt_left(exp), "usable": exp - now >= MIN_LEFT_MS,
                     "active_here": key == active, "in_broker": key in vault}
    for r in rows.values():
        r["chosen"] = chosen(r["email"], choice)
        r["in_use_by"] = in_use.get(r["account_key"], [])
    return sorted(rows.values(), key=lambda r: str(r["email"]).lower())


def cmd_list(a) -> int:
    host = this_host()
    offered, in_use = offers(a, host), in_use_elsewhere(a, host)
    choice = load_choice()
    rows = candidates(host, offered, in_use, choice)
    if a.json:
        print(json.dumps({"host": host, "choice": None if choice is None else
                          {"all": choice[0], "emails": sorted(choice[1])}, "accounts": rows}, indent=1))
        return 0
    print("host %s — %s" % (host, "no choice saved yet" if choice is None else
                            "syncing ALL accounts" if choice[0] else
                            "syncing %d chosen account(s)" % len(choice[1])))
    for r in rows:
        print("  [%s] %-34s %-28s token %s%s%s" % (
            "x" if r["chosen"] else " ", r["email"] or r["account_key"], r["where"], r["token_left"],
            "  ACTIVE HERE" if r["active_here"] else "",
            ("  in use by " + ", ".join(r["in_use_by"])) if r["in_use_by"] else ""))
    if not rows:
        print("  (none: no account logged in here, and no other host lends one)")
    return 0


def cmd_choose(a) -> int:
    prev = read_json(choice_path(), None)
    prev = prev if isinstance(prev, dict) else None
    full = a.include_full if a.include_full is not None else bool(prev and prev.get("include_full"))
    if a.include_full is not None and not (a.all or a.none or a.emails):
        if prev is None:
            print("choose: choose accounts first (EMAIL... or --all) before --include-full", file=sys.stderr)
            return 2
        prev["include_full"] = full
        write_private(choice_path(), prev)
        print("choose: %s" % ("borrowed accounts are added even when at or over the failover threshold"
                              if full else "borrowed accounts over the failover threshold wait for headroom"))
        return 0
    if a.all and (a.none or a.emails) or a.none and a.emails or not (a.all or a.none or a.emails):
        print("choose: give EMAIL... or --all or --none", file=sys.stderr)
        return 2
    emails = sorted({e.strip().lower() for e in a.emails for e in e.split(",") if e.strip()})
    bad = [e for e in emails if "@" not in e]
    if bad:
        print("choose: not an email: %s" % ", ".join(bad), file=sys.stderr)
        return 2
    write_private(choice_path(), {"v": 1, "all": bool(a.all), "emails": emails, "chosen_ms": now_ms(),
                                  "include_full": full})
    print("choose: %s" % ("ALL accounts, including ones added later" if a.all else
                          "none (this host stops lending at the next sync; borrowed accounts stay "
                          "in the broker until their tokens run out)" if a.none else
                          ", ".join(emails)))
    return 0


def cmd_sync(a) -> int:
    choice = load_choice()
    if choice is None:
        print("sync: no accounts chosen on this host — run /sync-claude-accounts to choose (nothing done)")
        return 0
    host = this_host()
    offered = offers(a, host)
    state = read_json(state_path(), {})
    lent, skipped, withdrawn = lend(a, host, choice, state)
    notes = []
    stats = borrow(host, offered, choice, notes,
                   max_captures=None if getattr(a, "cmd", "") == "repair" else CAPTURES_PER_SYNC)
    # Accounts lent by other hosts that this host didn't choose: mention each one once (a tick runs
    # this every 15 min, and an account left out on purpose must not be nagged about).
    owned = owned_accounts()
    unchosen_now = sorted({str(o.get("email")) for k, o in offered.items()
                           if k not in owned and not chosen(o.get("email"), choice)})
    seen = set(state.get("unchosen_seen") or [])
    unchosen = [e for e in unchosen_now if e not in seen]
    state["unchosen_seen"] = sorted(seen | set(unchosen_now))
    write_private(state_path(), state)
    print("sync: host %s lent %d (%d unchanged or near expiry, %d withdrawn); borrowed: %d added to "
          "the broker, %d renewed, %d email(s) recorded, %d waiting%s" % (
              host, lent, skipped, withdrawn, stats["added"], stats["renewed"], stats["emails"],
              stats["waiting"],
              ", moved off an expiring borrowed login" if stats["moved"] else ""))
    for n in notes:
        print("sync: " + n)
    if unchosen:
        print("sync: new account(s) lent by other hosts, not chosen here: %s — run "
              "/sync-claude-accounts to add them" % ", ".join(unchosen))
    return 0


def cmd_status(a) -> int:
    host = this_host()
    offered, in_use = offers(a, host), in_use_elsewhere(a, host)
    choice = load_choice()
    rows = candidates(host, offered, in_use, choice)
    lent = read_json(state_path(), {}).get("published") or {}
    print("host %s — %s; broker %s" % (
        host, "no choice saved (not syncing)" if choice is None else
        "syncing ALL accounts" if choice[0] else "syncing %d chosen account(s)" % len(choice[1]),
        broker_base()))
    for r in rows:
        k = r["account_key"]
        if r["where"] == "logged in here":
            what = "lent" if r["chosen"] and k in lent else \
                "chosen, not lent yet" if r["chosen"] else "not chosen: stays here"
        else:
            what = "in the broker" if r.get("in_broker") else \
                "chosen, not added yet" if r["chosen"] else "not chosen"
        print("  %-34s %-28s token %-8s %s%s%s" % (
            r["email"] or k, r["where"], r["token_left"], what,
            "  ACTIVE HERE" if r["active_here"] else "",
            ("  in use by " + ", ".join(r["in_use_by"])) if r["in_use_by"] else ""))
    try:
        usage = broker("GET", "/usage")
        blank = sorted(str(r.get("label") or r.get("account_key"))
                       for r in usage.get("accounts") or [] if not r.get("email"))
        if blank:
            print("broker: %d account(s) with no email (shown by key): %s. Run `%s repair` to record "
                  "them." % (len(blank), ", ".join(blank), pathlib.Path(sys.argv[0]).name))
        why = stuck_reason(usage, *usage_config())
        if why:
            print("failover: " + why)
    except BrokerError as e:
        print("broker: %s" % e)
    return 0


def cmd_selftest(a) -> int:
    import subprocess
    return subprocess.run([sys.executable, str(HERE / "sync-claude-accounts-selftest.py")]).returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile")
    ap.add_argument("--region")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").add_argument("--json", action="store_true")
    c = sub.add_parser("choose")
    c.add_argument("emails", nargs="*")
    c.add_argument("--all", action="store_true")
    c.add_argument("--none", action="store_true")
    c.add_argument("--include-full", dest="include_full", action="store_true", default=None,
                   help="add borrowed accounts even when at or over the failover threshold (saved)")
    c.add_argument("--no-include-full", dest="include_full", action="store_false",
                   help="borrowed accounts over the threshold wait for headroom (the default)")
    for name in ("sync", "repair", "status", "selftest"):
        sub.add_parser(name)
    a = ap.parse_args(argv)
    try:
        return {"list": cmd_list, "choose": cmd_choose, "sync": cmd_sync, "repair": cmd_sync,
                "status": cmd_status,
                "selftest": cmd_selftest}[a.cmd](a)
    except ssm.Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    except ssm.AwsError as e:
        print("aws error: %s" % ssm.redact(str(e)), file=sys.stderr)
        return 1
    except (BrokerError, LockBusy) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
