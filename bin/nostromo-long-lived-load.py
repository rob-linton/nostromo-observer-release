#!/usr/bin/env python3
"""nostromo-long-lived-load — file each account's long-lived Claude token in the broker's vault.

Operator order, 23 Dec 2026: the fleet runs on the long-lived (one-year, inference-only) tokens
minted with `claude setup-token`, one per account, so it keeps running when the browser sign-ins
expire (Fri 25 Dec 19:28 AEDT). Renewal later is a new SSM version of the same parameter and one
more run of this tool, done while that account is a RESERVE (see the account-usage guide).

For each label in the ship's map (label -> e-mail; no secrets in it) it reads
SSM <ssm_prefix>/claude-oauth-<label>.txt through bin/ssm-secrets.py (imported, never run as a
command), works out the mint day, and POSTs {account, access_token, minted_ms} to the broker's
POST /usage/import-long-lived. The broker files it only against an e-mail already in its vault.

SECRETS. A token is held only in this process: never on argv, in an environment variable, a log,
stdout or stderr, and every error text goes through ssm-secrets' redactor. The broker answers with
a 12-hex sha256 prefix, which is checked against the token read from SSM.

MINT DAY (never LastModifiedDate, which a re-push moves): a date written in the parameter's
DESCRIPTION (2026-12-13, 13 Dec 2026, ...), else the EARLIER of the parameter's first version and
the map's recorded mint day (2026-12-13; 2026-12-17 for reviewuserb-ExampleCompany). The broker sets the expiry
to mint + 365 d - 7 d.

THE MAP is this operator's data, so it is never committed: it lives at
reports/orchestrator/long-lived-map.json (gitignored), or $NOSTROMO_LONG_LIVED_MAP, or --map. The
tracked bin/nostromo-long-lived-map.example.json shows the shape with placeholders. A missing map is
refused before anything else runs.

USAGE
    bin/nostromo-long-lived-load.py                 load every mapped label
    bin/nostromo-long-lived-load.py --only mac,gmail
    bin/nostromo-long-lived-load.py --dry-run       metadata only: no token is read, nothing posted
    bin/nostromo-long-lived-load.py selftest        fakes only (no AWS, no real broker)
INPUTS  broker $OBSERVER_TERM_BROKER_URL (default http://127.0.0.1:8910), bearer
        $NOSTROMO_REVIEW_OBSERVER_TERM_DIR/token (default ~/.observer-term-review/token); AWS through the aws CLI.
EXIT    0 every selected label imported (or would be, --dry-run); 1 anything refused or failed;
        2 no readable map (nothing run).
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
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
MAP_PATH = pathlib.Path(os.environ.get("NOSTROMO_LONG_LIVED_MAP")
                        or HERE.parent / "reports" / "orchestrator" / "long-lived-map.json")
EXAMPLE_PATH = HERE / "nostromo-long-lived-map.example.json"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ISO_DATE_RE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
DMY_RE = re.compile(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(20\d\d)\b", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                           "oct", "nov", "dec"])}
TOKEN_LINE_RE = re.compile(r"^sk-ant-[A-Za-z0-9_-]+$")


def load_ssm_module():
    spec = importlib.util.spec_from_file_location("ssm_secrets", HERE / "ssm-secrets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def day_ms(y: int, m: int, d: int) -> int:
    """Midnight UTC of that day, epoch ms (the earliest instant the token can have been minted)."""
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def date_in_text(text: str):
    """The first date written in `text` (ISO or '13 Dec 2026'), as epoch ms, else None."""
    text = text or ""
    m = ISO_DATE_RE.search(text)
    if m:
        try:
            return day_ms(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = DMY_RE.search(text)
    if m:
        try:
            return day_ms(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
        except (ValueError, KeyError):
            pass
    return None


def parse_iso_day(s: str) -> int:
    y, m, d = (int(x) for x in s.split("-"))
    return day_ms(y, m, d)


def to_ms(v):
    """An AWS CLI timestamp (epoch seconds as a number, or an ISO string) -> epoch ms."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(float(v) * 1000) if float(v) < 1e11 else int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def mint_day(description: str, history: list, recorded_ms: int):
    """(minted_ms, source). Description date first; else the earlier of the first version and the
    operator's recorded mint day. Never LastModifiedDate of the CURRENT version."""
    d = date_in_text(description)
    if d is not None:
        return d, "description"
    versions = [p for p in history if p.get("Version") is not None]
    if versions:
        first = min(versions, key=lambda p: int(p.get("Version")))
        v1 = to_ms(first.get("LastModifiedDate"))
        if v1 is not None:
            # Midnight UTC of that day: a push is never before the mint, so this is no later than it.
            t = datetime.fromtimestamp(v1 / 1000, tz=timezone.utc)
            v1_day = day_ms(t.year, t.month, t.day)
            if v1_day < recorded_ms:
                return v1_day, "first SSM version"
            return recorded_ms, "recorded mint day (earlier than the first SSM version)"
    return recorded_ms, "recorded mint day"


def token_from_value(value: str):
    """The token in a parameter value: the whole value if it is one line, else the one
    `sk-ant-...` line. None if that is ambiguous or absent."""
    lines = [ln.strip() for ln in (value or "").splitlines() if ln.strip()]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    cands = [ln for ln in lines if TOKEN_LINE_RE.match(ln)]
    return cands[0] if len(cands) == 1 else None


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12]


class Broker:
    def __init__(self, url: str, bearer: str):
        self.url = url.rstrip("/")
        self.bearer = bearer

    def post_import(self, account: str, token: str, minted_ms: int):
        body = json.dumps({"account": account, "access_token": token, "minted_ms": minted_ms}).encode()
        req = urllib.request.Request(self.url + "/usage/import-long-lived", data=body, method="POST",
                                     headers={"Authorization": "Bearer " + self.bearer,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 — loopback broker
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode("utf-8") or "{}")
            except Exception:  # noqa: BLE001
                return e.code, {}


def default_broker() -> Broker:
    url = os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910"
    base = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
    return Broker(url, pathlib.Path(base, "token").read_text().strip())


def run(ctx, mod, cmap: dict, broker, only=None, dry_run=False, out=print) -> int:
    """Load the mapped tokens. `ctx` is an ssm-secrets Ctx (or a fake with the same methods)."""
    prefix = cmap["ssm_prefix"].rstrip("/")
    pattern = cmap.get("name_pattern", "claude-oauth-{label}.txt")
    labels = cmap["labels"]
    recorded_default = parse_iso_day(cmap.get("mint_fallback", "2026-12-13"))
    pre, post = pattern.split("{label}")
    failed = 0

    # Every claude-oauth-* parameter in SSM (metadata only): an unmapped one is refused by name.
    present = {}
    for full, p in ctx.meta(prefix, False).items():
        name = full[len(prefix) + 1:]
        if name.startswith(pre) and name.endswith(post) and len(name) > len(pre) + len(post):
            present[name[len(pre):len(name) - len(post)]] = p
    for label in sorted(set(present) - set(labels)):
        out(f"REFUSED {label}: not in the map; no token read, nothing posted")
        failed += 1
    want = [x for x in (only or sorted(labels))]
    for label in want:
        if label not in labels:
            out(f"REFUSED {label}: not in the map")
            failed += 1
            continue
        if label not in present:
            out(f"MISSING {label}: no {pattern.format(label=label)} under {prefix}")
            failed += 1
            continue
        spec = labels[label]
        desc = present[label].get("Description") or ""
        if spec.get("email_from_description"):
            emails = sorted(set(EMAIL_RE.findall(desc)))
            if len(emails) != 1:
                out(f"REFUSED {label}: its SSM description must name exactly one e-mail (found {len(emails)})")
                failed += 1
                continue
            email = emails[0]
        else:
            email = spec["email"]
        full = f"{prefix}/{pattern.format(label=label)}"
        try:
            history = ctx.aws(["ssm", "get-parameter-history", "--name", full]).get("Parameters", [])
        except Exception as e:  # noqa: BLE001
            history = []
            out(f"note {label}: no version history ({mod.redact(str(e))[:120]})")
        recorded = parse_iso_day(spec["mint_fallback"]) if spec.get("mint_fallback") else recorded_default
        minted_ms, source = mint_day(desc, history, recorded)
        minted_txt = datetime.fromtimestamp(minted_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        if dry_run:
            out(f"DRY {label} -> {email}: minted {minted_txt} ({source}); would import")
            continue
        try:
            value = ctx.get_one(full)["Value"]
        except Exception as e:  # noqa: BLE001
            out(f"FAILED {label}: SSM read: {mod.redact(str(e))[:200]}")
            failed += 1
            continue
        token = token_from_value(value)
        value = None
        if not token:
            out(f"REFUSED {label}: the parameter value is not one token line")
            failed += 1
            continue
        mod.remember(token)
        try:
            code, resp = broker.post_import(email, token, minted_ms)
        except Exception as e:  # noqa: BLE001
            out(f"FAILED {label} -> {email}: broker: {mod.redact(type(e).__name__ + ': ' + str(e))[:200]}")
            failed += 1
            continue
        if code != 200 or not resp.get("ok"):
            err = mod.redact(str(resp.get("error") or resp))[:240]
            out(f"FAILED {label} -> {email}: broker http {code}: {err}")
            failed += 1
            continue
        got = (resp.get("imported") or {})
        if got.get("token_sha256_prefix") != fingerprint(token):
            out(f"FAILED {label} -> {email}: the broker's sha256 prefix does not match the SSM copy")
            failed += 1
            continue
        exp = got.get("expires_ms")
        exp_txt = datetime.fromtimestamp(exp / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if exp else "?"
        out(f"OK {label} -> {email} ({got.get('account_key', '?')[:8]}): minted {minted_txt} ({source}), "
            f"expires {exp_txt}, {'stored' if got.get('changed') else 'unchanged'}, sha256 {fingerprint(token)}")
        token = None
    out(f"{'ALL OK' if not failed else str(failed) + ' refused or failed'}")
    return 0 if not failed else 1


# ----------------------------------------------------------------------------- selftest
def selftest() -> int:
    import http.server
    import io
    import tempfile
    import threading
    from contextlib import redirect_stderr, redirect_stdout

    fails = []

    def check(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)

    mod = load_ssm_module()
    prefix = "/nottracked/test-repo"
    fake_tokens = {
        "dev1": "fixture-172f5" + "a" * 40,
        "reviewuserb": "fixture-f7916" + "b" * 40,
        "rogue": "fixture-0a323" + "c" * 40,
        "nobody": "fixture-28a77" + "d" * 40,
        "dated": "fixture-b066c" + "e" * 40,
    }
    descs = {
        "dev1": "Long-lived Claude token for developer one, inference only.",
        "reviewuserb": "Long-lived Claude token for demo.test@example.org (reviewuserb), inference only.",
        "rogue": "an unmapped token",
        "nobody": "Long-lived token for an account the broker never saw.",
        "dated": "Long-lived token, minted 11 Dec 2026 with claude setup-token.",
    }
    hist = {"dev1": [{"Version": 2, "LastModifiedDate": "2026-12-20T01:00:00+00:00"},
                     {"Version": 1, "LastModifiedDate": "2026-12-12T23:00:00+00:00"}],
            "reviewuserb": [{"Version": 1, "LastModifiedDate": "2026-12-19T05:00:00+00:00"}],
            "nobody": [], "dated": [{"Version": 1, "LastModifiedDate": "2026-12-20T05:00:00+00:00"}]}
    reads = []

    class FakeCtx:
        def meta(self, path, recursive):
            return {f"{prefix}/claude-oauth-{k}.txt": {"Description": descs[k]} for k in fake_tokens}

        def aws(self, args, request=None):
            name = args[args.index("--name") + 1]
            k = name.rsplit("claude-oauth-", 1)[1][:-4]
            return {"Parameters": hist.get(k, [])}

        def get_one(self, name):
            k = name.rsplit("claude-oauth-", 1)[1][:-4]
            reads.append(k)
            mod.remember(fake_tokens[k])
            return {"Value": fake_tokens[k] + "\n"}

    vault_emails = {"dev1@example.org", "demo.test@example.org", "dated@example.org"}
    received = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n))
            received.append(b)
            if self.headers.get("Authorization") != "Bearer test-bearer":
                code, resp = 401, {"ok": False, "error": "unauthorized"}
            elif b["account"] not in vault_emails:
                code, resp = 404, {"ok": False, "error": f"unknown account {b['account']!r}"}
            else:
                tok = b["access_token"]
                if b["account"] == "dated@example.org":
                    tok = tok + "x"  # a broker that stored other bytes: the loader must notice
                code, resp = 200, {"ok": True, "imported": {
                    "account_key": "key-" + b["account"], "email": b["account"],
                    "minted_ms": b["minted_ms"], "expires_ms": b["minted_ms"] + 358 * 86400000,
                    "changed": True, "token_sha256_prefix": fingerprint(tok)}}
            data = json.dumps(resp).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    broker = Broker(f"http://127.0.0.1:{srv.server_address[1]}", "test-bearer")
    cmap = {"ssm_prefix": prefix, "name_pattern": "claude-oauth-{label}.txt", "mint_fallback": "2026-12-13",
            "labels": {"dev1": {"email": "dev1@example.org"},
                       "reviewuserb": {"email_from_description": True, "mint_fallback": "2026-12-17"},
                       "nobody": {"email": "nobody@example.org"},
                       "dated": {"email": "dated@example.org"}}}

    lines = []
    so, se = io.StringIO(), io.StringIO()
    with redirect_stdout(so), redirect_stderr(se):
        rc = run(FakeCtx(), mod, cmap, broker, out=lines.append)
    text = "\n".join(lines) + so.getvalue() + se.getvalue()
    check("exit 1 when anything is refused", rc == 1)
    check("an unmapped label is refused by name", any(ln.startswith("REFUSED rogue") for ln in lines))
    check("an unmapped label's token is never read", "rogue" not in reads)
    check("an unmapped label is never posted", all("rogue" not in b["access_token"] for b in received))
    check("a mapped label is imported", any(ln.startswith("OK dev1 -> dev1@example.org") for ln in lines))
    by = {b["account"]: b for b in received}
    check("mint = the earlier of v1 day and the recorded day (v1 12 Dec < 13 Dec)",
          by["dev1@example.org"]["minted_ms"] == day_ms(2026, 12, 12))
    check("reviewuserb's e-mail comes from the description", "demo.test@example.org" in by)
    check("reviewuserb's mint is his recorded day (17 Dec) when v1 is later",
          by["demo.test@example.org"]["minted_ms"] == day_ms(2026, 12, 17))
    check("a date in the description wins", by["dated@example.org"]["minted_ms"] == day_ms(2026, 12, 11))
    check("an e-mail the broker does not know is reported", any(ln.startswith("FAILED nobody") and "404" in ln
                                                               for ln in lines))
    check("a sha256 mismatch is caught", any(ln.startswith("FAILED dated") and "sha256" in ln for ln in lines))
    check("the token goes in the body", by["dev1@example.org"]["access_token"] == fake_tokens["dev1"])
    check("no token value appears in any output line", not any(t in text for t in fake_tokens.values()))
    check("no token tail appears either", not any(t[-40:] in text for t in fake_tokens.values()))

    lines = []
    reads.clear()
    received.clear()
    rc = run(FakeCtx(), mod, cmap, broker, dry_run=True, only=["dev1"], out=lines.append)
    check("dry run reads no token and posts nothing", not reads and not received)
    check("--only an unmapped label is refused", run(FakeCtx(), mod, cmap, broker, only=["zzz"],
                                                     out=lambda s: None) == 1)
    check("token_from_value: one line", token_from_value("synthetic-inert-value\n") == "synthetic-inert-value")
    check("token_from_value: ambiguous is refused", token_from_value("sk-ant-a\nsk-ant-b") is None)
    check("date_in_text: ISO", date_in_text("minted 2026-12-13") == day_ms(2026, 12, 13))
    check("mint_day never uses the CURRENT version's date",
          mint_day("", [{"Version": 3, "LastModifiedDate": "2026-12-01T00:00:00+00:00"},
                        {"Version": 1, "LastModifiedDate": "2026-12-14T00:00:00+00:00"}],
                   day_ms(2026, 12, 13))[0] == day_ms(2026, 12, 13))
    ex_text = EXAMPLE_PATH.read_text()
    ex = json.loads(ex_text)
    check("the tracked example has the map's shape", isinstance(ex.get("labels"), dict)
          and bool(ex["labels"]) and "ssm_prefix" in ex)
    check("the tracked example holds no token", "sk-ant" not in ex_text)
    check("the tracked example holds placeholder e-mails only",
          all(e.endswith("@example.com") for e in EMAIL_RE.findall(ex_text)))
    missing = pathlib.Path(tempfile.mkdtemp()) / "absent.json"
    so2 = io.StringIO()
    with redirect_stdout(so2):
        rc2 = main(["--dry-run", "--map", str(missing)])
    check("a missing map is refused cleanly (rc 2, names the example)",
          rc2 == 2 and EXAMPLE_PATH.name in so2.getvalue() and "Traceback" not in so2.getvalue())
    srv.shutdown()
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL'}")
    return 1 if fails else 0


def main(argv) -> int:
    if argv[:1] == ["selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", help="comma-separated labels (default: every mapped label)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--map", default=str(MAP_PATH))
    ap.add_argument("--profile")
    ap.add_argument("--region")
    a = ap.parse_args(argv)
    mp = pathlib.Path(a.map)
    if not mp.is_file():
        print(f"nostromo-long-lived-load: REFUSED: no account map at {mp}. It is this ship's own data "
              f"and never committed: copy {EXAMPLE_PATH.relative_to(HERE.parent)} there (or pass --map / "
              f"set NOSTROMO_LONG_LIVED_MAP) and fill in the labels and e-mails. Nothing read, nothing posted.")
        return 2
    try:
        cmap = json.loads(mp.read_text())
    except (OSError, ValueError) as e:
        print(f"nostromo-long-lived-load: REFUSED: the account map at {mp} does not read as JSON "
              f"({type(e).__name__}). Nothing read, nothing posted.")
        return 2
    mod = load_ssm_module()
    ns = argparse.Namespace(dir=None, prefix=cmap["ssm_prefix"], root=None, kms_key=None,
                            profile=a.profile, region=a.region)
    try:
        ctx = mod.Ctx(ns)
        broker = None if a.dry_run else default_broker()
        only = [x.strip() for x in a.only.split(",") if x.strip()] if a.only else None
        return run(ctx, mod, cmap, broker, only=only, dry_run=a.dry_run)
    except Exception as e:  # noqa: BLE001 — one redacted line, never a traceback
        print("nostromo-long-lived-load: ERROR " + mod.redact(f"{type(e).__name__}: {e}"))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
