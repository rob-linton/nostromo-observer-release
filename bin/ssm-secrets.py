#!/usr/bin/env python3
"""ssm-secrets — keep a repo's gitignored NOTTRACKED/ secret files in AWS SSM Parameter Store.

One file == one SecureString parameter, stored VERBATIM (exact bytes, so `pull` restores a
byte-identical file). Default mapping:

    <repo>/NOTTRACKED/<file>   <->   /nottracked/<repo-basename>/<file>

Subcommands (run `bin/ssm-secrets.py <cmd> -h` for flags):
    search   WORD... [--json]          find a secret by name/description, across EVERY repo's
                                       prefix under /nottracked (metadata only, no decryption)
    list     [--json] [--mine]         every secret under /nottracked with its description
    describe NAME "TEXT"               set/replace a secret's plain-English description
    status   [--check]                 local vs SSM, by content hash — never prints a value
    push     [NAME...] [--description TEXT] [--dry-run]   upload new/changed local files;
                                       a NEW secret must carry a description
    pull     [NAME...] [--dry-run] [--force]   restore files from SSM (0600, atomic)
    get      NAME --out FILE|- [--line N]      one value to a 0600 file, or stdout for piping
    history  NAME                      version metadata (never values)
    delete   NAME... [--yes]           delete parameters (refuses without --yes)
    harden                             chmod 700 the dir, 600 every file (local only)
    readme                             print the human guide (Documentation/ssm-secrets.md)

Secret-handling invariants (the selftest pins every one of them):
  * A value is NEVER placed on a command line — put-parameter reads a 0600 JSON request from
    a hidden 0700 temp dir INSIDE the secrets dir, removed straight after the call. (The AWS
    CLI v2 rejects cli-input-json from stdin, and its `file://` value reader rewrites CRLF.)
  * No subcommand prints a value, except `get --out -`, which exists to be piped.
  * AWS error text is scrubbed of every value this process has seen before it is printed.
  * `pull` refuses to write into a directory git does not ignore, and never overwrites a
    differing local file without --force (which keeps a 0600 .bak-<UTC> copy first).
  * Every put is read back and hash-compared, so a mangled round trip fails loudly.
  * Every secret carries a searchable description (what it is, where it is used, its line
    layout). A description that contains the secret itself is refused.
  * NAME may be a file name (resolved under the prefix) or, for get/describe/history/delete,
    a full parameter name starting with "/" as printed by search/list.

Config: --dir / SSM_SECRETS_DIR (default <repo>/NOTTRACKED) · --prefix / SSM_SECRETS_PREFIX
(default /nottracked/<basename of the dir's parent>) · --root / SSM_SECRETS_ROOT (search/list
scope, default /nottracked) · --kms-key / SSM_SECRETS_KMS_KEY
(default: the AWS-managed alias/aws/ssm) · --profile / --region (else the AWS CLI defaults).
SSM_SECRETS_AWS overrides the `aws` binary (the selftest points it at a fake).
Exit codes: 0 ok · 1 error · 2 refused/usage · 3 drift (status --check) · 4 no match (search).
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import hashlib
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

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
TIER_LIMIT = {"Standard": 4096, "Advanced": 8192}
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
# Never uploaded: hidden files (incl. our own temp dirs), pull backups, editor temp files.
SKIP_RE = re.compile(r"(^\.|\.bak-\d{8}T\d{6}Z$|~$|\.swp$)")
PREFIX_RE = re.compile(r"^(/[A-Za-z0-9_.-]+)+$")
MANAGED_BY = "ssm-secrets"
DEFAULT_ROOT = "/nottracked"
DESC_MIN, DESC_MAX = 20, 1024
# Descriptions written by the first version of this tool only named the source file.
LEGACY_DESC_MARK = "managed by bin/ssm-secrets.py"

EXIT_OK, EXIT_ERR, EXIT_REFUSED, EXIT_DRIFT, EXIT_NOMATCH = 0, 1, 2, 3, 4


class Refused(Exception):
    """An operation the tool declines to perform (exit 2)."""


class AwsError(Exception):
    """An AWS CLI call failed (exit 1). The message is already redacted."""


# ----------------------------------------------------------------------------- redaction
_SEEN: set = set()


def remember(value: str) -> None:
    """Record a secret value (and its longer lines) so it is scrubbed from any error text."""
    if value:
        _SEEN.add(value)
        for line in value.splitlines():
            if len(line.strip()) >= 8:
                _SEEN.add(line.strip())


def redact(text: str) -> str:
    for v in sorted(_SEEN, key=len, reverse=True):
        text = text.replace(v, "<REDACTED>")
    return text


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def needs_description(desc) -> bool:
    return not desc or LEGACY_DESC_MARK in desc


def check_description(text: str) -> str:
    """Validate a human description; it must never contain secret material."""
    text = (text or "").strip()
    if not DESC_MIN <= len(text) <= DESC_MAX:
        raise Refused("description must be %d-%d characters — say what the secret is, where it is "
                      "used, and its line layout" % (DESC_MIN, DESC_MAX))
    if LEGACY_DESC_MARK in text:
        raise Refused("description must describe the secret, not just its source file")
    if redact(text) != text:
        raise Refused("description contains the secret value (or a line of it) — refusing")
    return text


# ----------------------------------------------------------------------------- config
class Ctx:
    def __init__(self, a: argparse.Namespace):
        d = a.dir or os.environ.get("SSM_SECRETS_DIR") or str(REPO_ROOT / "NOTTRACKED")
        self.dir = pathlib.Path(d).expanduser().resolve()
        default_prefix = "/nottracked/" + self.dir.parent.name
        self.prefix = (a.prefix or os.environ.get("SSM_SECRETS_PREFIX") or default_prefix).rstrip("/")
        if not PREFIX_RE.match(self.prefix):
            raise Refused("invalid prefix %r (want /seg[/seg...], chars A-Za-z0-9_.-)" % self.prefix)
        self.root = (getattr(a, "root", None) or os.environ.get("SSM_SECRETS_ROOT") or DEFAULT_ROOT).rstrip("/")
        if not PREFIX_RE.match(self.root):
            raise Refused("invalid root %r" % self.root)
        self.kms_key = a.kms_key or os.environ.get("SSM_SECRETS_KMS_KEY") or None
        self.aws_bin = os.environ.get("SSM_SECRETS_AWS") or "aws"
        self.aws_flags = []
        if a.profile:
            self.aws_flags += ["--profile", a.profile]
        if a.region:
            self.aws_flags += ["--region", a.region]
        self.source_root = "%s/%s" % (self.dir.parent.name, self.dir.name)

    def pname(self, name: str) -> str:
        """A file name -> <prefix>/<name>; a full parameter name ("/...") is used as-is."""
        return name if name.startswith("/") else "%s/%s" % (self.prefix, name)

    # -- AWS -----------------------------------------------------------------
    def aws(self, args, request=None):
        """Run one AWS CLI call and return parsed JSON. `request` (a dict that may hold a
        secret) goes via a 0600 cli-input-json file, never argv."""
        cmd = [self.aws_bin] + self.aws_flags + list(args) + ["--output", "json"]
        tmp = None
        try:
            if request is not None:
                self.dir.mkdir(mode=0o700, exist_ok=True)
                tmp = tempfile.mkdtemp(prefix=".ssm-secrets-", dir=str(self.dir))  # 0700
                req = os.path.join(tmp, "request.json")
                fd = os.open(req, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(request, fh)
                cmd += ["--cli-input-json", "file://" + req]
            try:
                r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except FileNotFoundError:
                raise AwsError("AWS CLI not found (%s) — install it or set SSM_SECRETS_AWS" % self.aws_bin)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        out = r.stdout.decode("utf-8", "replace")
        if r.returncode != 0:
            err = (r.stderr.decode("utf-8", "replace") or out).strip()
            raise AwsError(redact(err) or "aws exited %d" % r.returncode)
        return json.loads(out) if out.strip() else {}

    def remote(self, with_values: bool) -> dict:
        """Direct children of the prefix -> {file name: parameter dict}."""
        args = ["ssm", "get-parameters-by-path", "--path", self.prefix]
        if with_values:
            args.append("--with-decryption")
        found = {}
        for p in self.aws(args).get("Parameters", []):
            name = p["Name"][len(self.prefix) + 1:]
            if "/" in name:
                continue
            if with_values:
                remember(p.get("Value", ""))
            found[name] = p
        return found

    def meta(self, path: str, recursive: bool) -> dict:
        """Metadata (Description, Version, Tier, KeyId, ...) for parameters under `path` —
        describe-parameters never returns values, so this needs no decryption."""
        flt = "Key=Path,Option=%s,Values=%s" % ("Recursive" if recursive else "OneLevel", path)
        return {p["Name"]: p for p in self.aws(["ssm", "describe-parameters", "--parameter-filters", flt])
                .get("Parameters", [])}

    def meta_one(self, full_name: str) -> dict:
        found = self.aws(["ssm", "describe-parameters", "--parameter-filters",
                          "Key=Name,Option=Equals,Values=%s" % full_name]).get("Parameters", [])
        if not found:
            raise AwsError("ParameterNotFound: %s" % full_name)
        return found[0]

    def put(self, full_name: str, value: str, description: str, tier: str, key_id, overwrite: bool,
            source: str) -> dict:
        req = {"Name": full_name, "Value": value, "Type": "SecureString", "Description": description,
               "Tier": tier, "DataType": "text"}
        if key_id:
            req["KeyId"] = key_id
        if overwrite:
            req["Overwrite"] = True  # SSM rejects Tags together with Overwrite
        else:
            req["Tags"] = [{"Key": "managed-by", "Value": MANAGED_BY}, {"Key": "source", "Value": source}]
        return self.aws(["ssm", "put-parameter"], request=req)

    def get_one(self, name: str) -> dict:
        p = self.aws(["ssm", "get-parameter", "--name", self.pname(name), "--with-decryption"])["Parameter"]
        remember(p.get("Value", ""))
        return p

    def whoami(self) -> str:
        try:
            ident = self.aws(["sts", "get-caller-identity"])
            acct = ident.get("Account", "?")
        except AwsError as e:
            raise AwsError("cannot identify AWS caller — are credentials set? (%s)" % e)
        region = next((self.aws_flags[i + 1] for i, f in enumerate(self.aws_flags) if f == "--region"), None)
        region = region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
        if not region:
            r = subprocess.run([self.aws_bin] + self.aws_flags + ["configure", "get", "region"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            region = r.stdout.decode().strip() or "?"
        return "account %s · region %s" % (acct, region)


# ----------------------------------------------------------------------------- local files
def scan_local(d: pathlib.Path):
    """-> ({name: path}, [(name, why skipped)])"""
    files, skipped = {}, []
    if not d.is_dir():
        return files, skipped
    for p in sorted(d.iterdir()):
        name = p.name
        if SKIP_RE.search(name):
            continue
        if p.is_symlink() or not p.is_file():
            skipped.append((name, "not a regular file"))
        elif not NAME_RE.match(name):
            skipped.append((name, "name has characters SSM does not allow"))
        else:
            files[name] = p
    return files, skipped


def read_local(p: pathlib.Path) -> str:
    data = p.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("%s is not UTF-8 text — SSM String values must be text" % p.name)
    remember(text)
    return text


def loose_mode(p: pathlib.Path) -> bool:
    return bool(p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))


def is_git_ignored(d: pathlib.Path) -> bool | None:
    """True/False inside a git work tree; None when the dir is not under git at all."""
    probe = d if d.exists() else d.parent
    top = subprocess.run(["git", "-C", str(probe), "rev-parse", "--show-toplevel"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if top.returncode != 0:
        return None
    r = subprocess.run(["git", "-C", top.stdout.decode().strip(), "check-ignore", "-q",
                        str(d / "ssm-secrets-probe")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0


def atomic_write(path: pathlib.Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".ssm-secrets-", dir=str(path.parent))  # 0600
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def utc_stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def short_date(p: dict) -> str:
    return str(p.get("LastModifiedDate", ""))[:10] or "?"


# ----------------------------------------------------------------------------- commands
def cmd_status(ctx: Ctx, a) -> int:
    local, skipped = scan_local(ctx.dir)
    remote = ctx.remote(with_values=True)
    meta = ctx.meta(ctx.prefix, recursive=False)
    print("dir    %s" % ctx.dir)
    print("prefix %s   (%s)" % (ctx.prefix, ctx.whoami()))
    names = sorted(set(local) | set(remote))
    if not names:
        print("(no secret files and no parameters under the prefix)")
    width = max([len(n) for n in names] + [4])
    print("%-*s  %-12s %-16s %s" % (width, "NAME", "LOCAL", "SSM", "STATE"))
    drift, loose, undescribed = 0, 0, 0
    for n in names:
        lp, rp = local.get(n), remote.get(n)
        lcol = rcol = "-"
        if lp:
            data = lp.read_bytes()
            try:
                remember(data.decode("utf-8"))
            except UnicodeDecodeError:
                pass
            mode = stat.S_IMODE(lp.stat().st_mode)
            flag = " !" if loose_mode(lp) else ""
            loose += 1 if flag else 0
            lcol = "%dB %04o%s" % (len(data), mode, flag)
        if rp:
            rcol = "v%s %s" % (rp.get("Version", "?"), short_date(rp))
        if lp and rp:
            state = "in-sync" if sha(data) == sha(rp["Value"].encode("utf-8")) else "DIFFERS"
        elif lp:
            state = "local-only"
        else:
            state = "ssm-only"
        drift += state != "in-sync"
        if rp and needs_description(meta.get(ctx.pname(n), {}).get("Description")):
            undescribed += 1
            state += " (needs description)"
        print("%-*s  %-12s %-16s %s" % (width, n, lcol, rcol, state))
    for n, why in skipped:
        print("skipped %s — %s" % (n, why))
    if loose:
        print("! %d file(s) readable by group/other — run: bin/ssm-secrets.py harden" % loose)
    if ctx.dir.is_dir():
        stray = [p.name for p in ctx.dir.iterdir() if p.name.startswith(".ssm-secrets-")]
        if stray:
            print("! leftover temp entries from an interrupted run: %s (safe to delete)" % ", ".join(stray))
    print("%d name(s), %d not in sync, %d without a description" % (len(names), drift, undescribed))
    return EXIT_DRIFT if (a.check and (drift or undescribed)) else EXIT_OK


def catalog(ctx: Ctx, a) -> list:
    scope = ctx.prefix if getattr(a, "mine", False) else ctx.root
    rows = []
    for name, p in sorted(ctx.meta(scope, recursive=True).items()):
        desc = p.get("Description") or ""
        rows.append({"name": name, "description": "" if needs_description(desc) else desc,
                     "needs_description": needs_description(desc), "version": p.get("Version"),
                     "last_modified": str(p.get("LastModifiedDate", ""))[:10], "type": p.get("Type")})
    return rows


def print_rows(rows: list, as_json: bool, of_terms: int = 0) -> None:
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    for r in rows:
        score = "   [%d/%d words]" % (r["matched_terms"], of_terms) if of_terms else ""
        print("%s   v%s %s%s" % (r["name"], r["version"], r["last_modified"], score))
        print("    %s" % (r["description"] or "[NEEDS DESCRIPTION — run: describe %s \"...\"]" % r["name"]))


def cmd_list(ctx: Ctx, a) -> int:
    rows = catalog(ctx, a)
    if not a.json:
        print("%d secret(s) under %s   (%s)" % (len(rows), ctx.prefix if a.mine else ctx.root, ctx.whoami()))
    print_rows(rows, a.json)
    undescribed = sum(r["needs_description"] for r in rows)
    if undescribed and not a.json:
        print("! %d secret(s) need a description" % undescribed)
    return EXIT_OK


def cmd_search(ctx: Ctx, a) -> int:
    # Split quoted phrases too: `search "proxmox api"` must mean the two words.
    terms = [w for t in a.terms for w in t.lower().split()]
    if not terms:
        raise Refused("give at least one search word")
    rows = catalog(ctx, a)
    scored = []
    for r in rows:
        hay = (r["name"] + " " + r["description"]).lower()
        hits = sum(1 for t in terms if t in hay)
        if hits:
            scored.append((hits, r))
    scored.sort(key=lambda x: (-x[0], x[1]["name"]))
    best = [dict(r, matched_terms=h) for h, r in scored]
    if a.json:
        print(json.dumps(best, indent=2))
    elif best:
        print("%d of %d secret(s) under %s match %s (best first):" % (len(best), len(rows), ctx.root, " ".join(terms)))
        print_rows(best, False, len(terms))
        print("fetch one with: bin/ssm-secrets.py get <full name> --out <0600 file>|- ")
    else:
        print("no secret under %s matches %s — run `list` to see all %d" % (ctx.root, " ".join(terms), len(rows)))
    return EXIT_OK if best else EXIT_NOMATCH


def cmd_describe(ctx: Ctx, a) -> int:
    full = ctx.pname(a.name)
    md = ctx.meta_one(full)
    value = ctx.get_one(full)["Value"]  # needed to re-put, and so the description can be checked against it
    desc = check_description(a.text)
    if desc == md.get("Description"):
        print("unchanged  %s" % full)
        return EXIT_OK
    put = ctx.put(full, value, desc, md.get("Tier") or "Standard", ctx.kms_key or md.get("KeyId"),
                  overwrite=True, source="")
    if ctx.get_one(full).get("Value") != value:
        raise AwsError("read-back of %s does NOT match after re-describing" % full)
    print("described  %s -> v%s (value unchanged, read back)" % (full, put.get("Version")))
    return EXIT_OK


def cmd_push(ctx: Ctx, a) -> int:
    local, skipped = scan_local(ctx.dir)
    if not local and not a.names:
        raise Refused("no secret files in %s" % ctx.dir)
    unknown = [n for n in a.names if n not in local]
    if unknown:
        raise Refused("not found locally: %s" % ", ".join(unknown))
    names = a.names or sorted(local)
    if a.description is not None and len(names) != 1:
        raise Refused("--description applies to exactly one NAME")
    remote = ctx.remote(with_values=True)
    meta = ctx.meta(ctx.prefix, recursive=False)
    print("push %s -> %s   (%s)%s" % (ctx.dir, ctx.prefix, ctx.whoami(), "   [dry-run]" if a.dry_run else ""))
    failures = 0
    for n in names:
        try:
            text = read_local(local[n])
            rp, md = remote.get(n), meta.get(ctx.pname(n), {})
            # Never downgrade: SSM refuses Advanced -> Standard.
            tier = "Advanced" if md.get("Tier") == "Advanced" else a.tier
            size = len(text.encode("utf-8"))
            if size > TIER_LIMIT[tier]:
                raise Refused("%d bytes exceeds the %s-tier limit of %d (use --tier Advanced, max 8192)"
                              % (size, tier, TIER_LIMIT[tier]))
            if a.description is not None:
                desc = check_description(a.description)
            elif rp and not needs_description(md.get("Description")):
                desc = md["Description"]  # overwrite keeps the existing description
            else:
                raise Refused("no description — push it alone with: push %s --description \"<what it is, "
                              "where it is used, line layout>\"" % n)
            same_value = rp and sha(text.encode("utf-8")) == sha(rp["Value"].encode("utf-8"))
            if same_value and desc == md.get("Description"):
                print("  unchanged  %s (v%s)" % (n, rp.get("Version")))
                continue
            action = ("describe" if same_value else "update") if rp else "create"
            label = "%s v%s->v%s" % (action, rp.get("Version"), int(rp.get("Version", 0)) + 1) if rp else action
            if a.dry_run:
                print("  would %-12s %s (%d bytes)" % (label, n, size))
                continue
            put = ctx.put(ctx.pname(n), text, desc, tier, ctx.kms_key or md.get("KeyId"),
                          overwrite=bool(rp), source="%s/%s" % (ctx.source_root, n))
            back = ctx.get_one(n)
            if back.get("Value") != text:
                raise AwsError("read-back of %s does NOT match the local file (round trip mangled it)" % n)
            print("  %-12s %s -> v%s (read back, byte-identical)" % (action, n, put.get("Version", back.get("Version"))))
        except (Refused, AwsError) as e:
            failures += 1
            print("  FAILED     %s — %s" % (n, redact(str(e))), file=sys.stderr)
    if not a.names:  # with explicit NAMEs the rest of the directory is irrelevant (and may be private)
        for n, why in skipped:
            print("  skipped    %s — %s" % (n, why))
    ssm_only = sorted(set(remote) - set(local))
    if ssm_only and not a.names:
        print("  (in SSM but not local, left alone: %s)" % ", ".join(ssm_only))
    return EXIT_ERR if failures else EXIT_OK


def cmd_pull(ctx: Ctx, a) -> int:
    ignored = is_git_ignored(ctx.dir)
    if ignored is False and not a.allow_unignored:
        raise Refused("%s is inside a git work tree but NOT gitignored — refusing to write secrets "
                      "there (add it to .gitignore, or pass --allow-unignored)" % ctx.dir)
    remote = ctx.remote(with_values=True)
    unknown = [n for n in a.names if n not in remote]
    if unknown:
        raise Refused("not in SSM under %s: %s" % (ctx.prefix, ", ".join(unknown)))
    names = a.names or sorted(remote)
    if not names:
        print("nothing under %s" % ctx.prefix)
        return EXIT_OK
    print("pull %s -> %s   (%s)%s" % (ctx.prefix, ctx.dir, ctx.whoami(), "   [dry-run]" if a.dry_run else ""))
    refused = 0
    if not a.dry_run:
        ctx.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for n in names:
        if not NAME_RE.match(n):
            print("  skipped    %s — not a valid file name" % n)
            continue
        value = remote[n]["Value"]
        path = ctx.dir / n
        if path.exists() and not path.is_file():
            print("  REFUSED    %s — exists and is not a regular file" % n, file=sys.stderr)
            refused += 1
            continue
        if path.is_file():
            if sha(path.read_bytes()) == sha(value.encode("utf-8")):
                print("  unchanged  %s" % n)
                continue
            if not a.force:
                print("  REFUSED    %s — local file differs from SSM v%s (re-run with --force; a .bak copy is kept)"
                      % (n, remote[n].get("Version")), file=sys.stderr)
                refused += 1
                continue
            if a.dry_run:
                print("  would replace %s (backing up the local copy)" % n)
                continue
            backup = ctx.dir / ("%s.bak-%s" % (n, utc_stamp()))
            shutil.copy2(str(path), str(backup))
            os.chmod(str(backup), 0o600)
            atomic_write(path, value)
            print("  replaced   %s <- v%s (old copy: %s)" % (n, remote[n].get("Version"), backup.name))
        else:
            if a.dry_run:
                print("  would write %s" % n)
                continue
            atomic_write(path, value)
            print("  wrote      %s <- v%s" % (n, remote[n].get("Version")))
    return EXIT_REFUSED if refused else EXIT_OK


def cmd_get(ctx: Ctx, a) -> int:
    value = ctx.get_one(a.name)["Value"]
    if a.line is not None:
        lines = value.split("\n")
        if not 1 <= a.line <= len(lines):
            raise Refused("%s has no line %d" % (a.name, a.line))
        value = lines[a.line - 1].rstrip("\r") + "\n"
    if not value.strip():
        # A secret is never blank. An empty value written as a 0-byte file passes every
        # "file exists" check downstream and then fails authentication far from here.
        raise AwsError("%s came back empty from SSM; nothing written" % a.name)
    if a.out == "-":
        sys.stdout.write(value)
        sys.stdout.flush()
        return EXIT_OK
    out = pathlib.Path(a.out).expanduser()
    if out.exists() and not a.force:
        if out.is_file() and out.stat().st_size == 0:
            # A 0-byte file holds no secret (a leftover from a failed write), so replacing it
            # loses nothing; refusing here would keep the empty file in place for good.
            print("replacing empty file %s" % out)
        else:
            raise Refused("%s exists (pass --force to overwrite)" % out)
    atomic_write(out, value)
    print("wrote %s (0600)" % out)
    return EXIT_OK


def cmd_history(ctx: Ctx, a) -> int:
    data = ctx.aws(["ssm", "get-parameter-history", "--name", ctx.pname(a.name)])
    print("%s" % ctx.pname(a.name))
    for p in data.get("Parameters", []):
        print("  v%-4s %s  %s" % (p.get("Version"), str(p.get("LastModifiedDate", ""))[:19],
                                  p.get("LastModifiedUser", "")))
    return EXIT_OK


def cmd_delete(ctx: Ctx, a) -> int:
    full = [ctx.pname(n) for n in a.names]
    if not a.yes:
        print("would delete (re-run with --yes): %s" % ", ".join(full))
        return EXIT_REFUSED
    res = ctx.aws(["ssm", "delete-parameters", "--names"] + full)
    for n in res.get("DeletedParameters", []):
        print("  deleted    %s" % n)
    for n in res.get("InvalidParameters", []):
        print("  not found  %s" % n, file=sys.stderr)
    return EXIT_ERR if res.get("InvalidParameters") else EXIT_OK


README = REPO_ROOT / "Documentation" / "ssm-secrets.md"


def cmd_readme(ctx, a) -> int:
    try:
        sys.stdout.write(README.read_text(encoding="utf-8"))
    except OSError:
        raise Refused("README not found at %s" % README)
    return EXIT_OK


def cmd_harden(ctx: Ctx, a) -> int:
    if not ctx.dir.is_dir():
        raise Refused("%s does not exist" % ctx.dir)
    os.chmod(str(ctx.dir), 0o700)
    n = 0
    for p in ctx.dir.iterdir():
        if p.is_file() and not p.is_symlink():
            os.chmod(str(p), 0o600)
            n += 1
    print("chmod 700 %s; chmod 600 on %d file(s)" % (ctx.dir, n))
    return EXIT_OK


# ----------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", help="secrets directory (default <repo>/NOTTRACKED)")
    common.add_argument("--prefix", help="SSM path prefix (default /nottracked/<dir parent name>)")
    common.add_argument("--kms-key", help="KMS key id/alias for SecureString (default alias/aws/ssm)")
    common.add_argument("--profile", help="AWS CLI profile")
    common.add_argument("--region", help="AWS region")

    common.add_argument("--root", help="search/list scope (default /nottracked — every repo)")

    ap = argparse.ArgumentParser(prog="ssm-secrets.py", description=__doc__.split("\n")[0],
                                 epilog="How to add keys and use them: `ssm-secrets.py readme` (Documentation/ssm-secrets.md).")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("search", parents=[common], help="find secrets by words in name/description")
    s.add_argument("terms", nargs="+")
    s.add_argument("--json", action="store_true")
    s.add_argument("--mine", action="store_true", help="only this repo's prefix")
    s = sub.add_parser("list", parents=[common], help="every secret with its description")
    s.add_argument("--json", action="store_true")
    s.add_argument("--mine", action="store_true", help="only this repo's prefix")
    s = sub.add_parser("describe", parents=[common], help="set a secret's description")
    s.add_argument("name")
    s.add_argument("text")
    s = sub.add_parser("status", parents=[common], help="compare local files with SSM")
    s.add_argument("--check", action="store_true", help="exit 3 if anything is not in sync")
    s = sub.add_parser("push", parents=[common], help="upload new/changed local files")
    s.add_argument("names", nargs="*")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--tier", choices=sorted(TIER_LIMIT), default="Standard")
    s.add_argument("--description", help="plain-English description (required for a NEW secret)")
    s = sub.add_parser("pull", parents=[common], help="restore local files from SSM")
    s.add_argument("names", nargs="*")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true", help="replace differing local files (keeps .bak)")
    s.add_argument("--allow-unignored", action="store_true")
    s = sub.add_parser("get", parents=[common], help="write one value to a file or stdout")
    s.add_argument("name")
    s.add_argument("--out", required=True, help="0600 file path, or - for stdout (pipe it!)")
    s.add_argument("--line", type=int, help="only this 1-based line")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("history", parents=[common], help="version metadata for one parameter")
    s.add_argument("name")
    s = sub.add_parser("delete", parents=[common], help="delete parameters")
    s.add_argument("names", nargs="+")
    s.add_argument("--yes", action="store_true")
    sub.add_parser("harden", parents=[common], help="chmod 700 dir / 600 files")
    sub.add_parser("readme", help="print the human guide: adding keys + everyday use")
    return ap


COMMANDS = {"search": cmd_search, "list": cmd_list, "describe": cmd_describe, "status": cmd_status, "push": cmd_push, "pull": cmd_pull, "get": cmd_get,
            "history": cmd_history, "delete": cmd_delete, "harden": cmd_harden, "readme": cmd_readme}


def main(argv=None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return EXIT_REFUSED
    try:
        return COMMANDS[a.cmd](None if a.cmd == "readme" else Ctx(a), a)
    except Refused as e:
        print("refused: %s" % redact(str(e)), file=sys.stderr)
        return EXIT_REFUSED
    except AwsError as e:
        print("aws error: %s" % redact(str(e)), file=sys.stderr)
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
