#!/usr/bin/env python3
"""nostromo-remote-follow: put the fleet box's ACTIVE Claude account on every remote-hands server.

In plain English: the remote lanes run on the same Claude account as the XO. When the fleet box
changes account, run this; it hands the new account's long-lived token to each remote server, and
the XO then restarts each remote lane at its next idle moment (Documentation/harness/remote-hands.md,
"Accounts for remote lanes: follow the fleet box"; operator, 16 Dec 2026 and 25 Dec 2026: "Remote
lanes should be using the current account in the XO, when the XO switches it should switch the
remote lanes at the earliest available opportunity").

What it does, all in this process:
  1. asks the broker which account is active (GET /usage; no token in that answer);
  2. finds that account's label in the ship's map (reports/orchestrator/long-lived-map.json, the
     loader's map) and reads its token from SSM through bin/ssm-secrets.py (imported, never run as
     a command);
  3. for each server named in ~/.local/nostromo-remote/remote-map.conf: compares the sha256 of the
     server's token file with the token's; if they differ, pipes the token over SSH stdin into a
     temporary 0600 file beside it, renames it into place and reads the sha256 back;
  4. updates reports/orchestrator/remote-vm-accounts.json (box_active, and per server the account,
     the time and the first 16 hex of the sha256), which the tick prelude reads.

NO TOKEN LEAVES THIS PROCESS except on that SSH stdin: none on a command line, in a file on this
box, on stdout or stderr; every error text goes through ssm-secrets' redactor. It prints names,
"written" / "unchanged" and a 12-hex sha256 prefix only. This is why the vault guard
(bin/nostromo-vault-guard.py) lets a session run it by name while it refuses a session any command
that names a long-lived token.

It does not restart a lane: a lane reads its token once, at start, so after a "written" the XO
restarts each remote lane at its next idle moment with the continue-next marker (remote-hands.md,
step 4).

  python3 bin/nostromo-remote-follow.py            # follow the active account
  python3 bin/nostromo-remote-follow.py --dry-run  # say what would be written; write nothing
  python3 bin/nostromo-remote-follow.py selftest   # offline, fakes only

Exit: 0 every server holds the active account's token, 1 a server failed, 2 refused (no map, the
active account is not in the map, no server mapped).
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
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
MAP_PATH = pathlib.Path(os.environ.get("NOSTROMO_LONG_LIVED_MAP")
                        or HERE.parent / "reports" / "orchestrator" / "long-lived-map.json")
RECORD_PATH = HERE.parent / "reports" / "orchestrator" / "remote-vm-accounts.json"
REMOTE_HOME = pathlib.Path(os.environ.get("NOSTROMO_REMOTE_HOME") or os.path.expanduser("~/.local/nostromo-remote"))
TOKEN_FILE_DEFAULT = "/home/reviewer/.config/nostromo-remote/oauth-token"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN_LINE_RE = re.compile(r"^sk-ant-[A-Za-z0-9_-]+$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def load_ssm_module():
    spec = importlib.util.spec_from_file_location("ssm_secrets", HERE / "ssm-secrets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def token_from_value(value: str):
    """The token in a parameter value: the whole value if it is one line, else the one
    `sk-ant-...` line. None if that is ambiguous or absent."""
    lines = [ln.strip() for ln in (value or "").splitlines() if ln.strip()]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    cands = [ln for ln in lines if TOKEN_LINE_RE.match(ln)]
    return cands[0] if len(cands) == 1 else None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def active_email(url=None, token_dir=None):
    """The e-mail of the fleet box's active account, from the broker. The answer holds no token."""
    url = (url or os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")
    base = token_dir or os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
    bearer = pathlib.Path(base, "token").read_text().strip()
    req = urllib.request.Request(url + "/usage", headers={"Authorization": "Bearer " + bearer, "Host": "127.0.0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 — loopback broker
        rows = (json.loads(r.read().decode("utf-8") or "{}").get("accounts")) or []
    act = [a.get("email") for a in rows if (a.get("is_active") or a.get("active")) and a.get("email")]
    return act[0] if len(act) == 1 else None


def servers(remote_home: pathlib.Path):
    """[(user@host, token file on the server)], one per server in remote-map.conf, in file order."""
    try:
        rows = [ln.split("#", 1)[0].split() for ln in (remote_home / "remote-map.conf").read_text().splitlines()]
    except OSError:
        return []
    hosts = []
    for f in rows:
        if len(f) >= 2 and f[1] not in hosts:
            hosts.append(f[1])
    files = {}
    try:
        for ln in (remote_home / "hosts.conf").read_text().splitlines():
            f = ln.split("#", 1)[0].split()
            if len(f) >= 2 and f[1] != "-":
                files[f[0]] = f[1]
    except OSError:
        pass
    return [(h, files.get(h, TOKEN_FILE_DEFAULT)) for h in hosts]


def ssh_run(host: str, script: str, data: bytes | None):
    """Run `script` on the server; `data` goes on stdin only. Returns (rc, stdout)."""
    p = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, script],
                       input=data if data is not None else b"", capture_output=True, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


def read_script(token_file: str) -> str:
    q = shlex.quote(token_file)
    return f"f={q}; if [ -f \"$f\" ]; then sha256sum < \"$f\" | cut -d' ' -f1; else echo none; fi"


def write_script(token_file: str) -> str:
    q = shlex.quote(token_file)
    return (f"umask 077; f={q}; d=$(dirname \"$f\"); mkdir -p \"$d\" && t=$(mktemp \"$d/.oauth-token.XXXXXX\") "
            "&& cat > \"$t\" && chmod 600 \"$t\" && mv -f \"$t\" \"$f\" && sha256sum < \"$f\" | cut -d' ' -f1")


def label_for(email: str, cmap: dict, ctx, prefix: str, pattern: str):
    """The map's label for `email`, or None. A label whose e-mail is in its SSM description is read
    from the parameter's description (metadata), never from its value."""
    labels = cmap.get("labels") or {}
    for label, spec in labels.items():
        if str(spec.get("email") or "").lower() == email.lower():
            return label
    by_desc = [lb for lb, spec in labels.items() if spec.get("email_from_description")]
    if by_desc:
        meta = ctx.meta(prefix, False)
        for label in by_desc:
            desc = (meta.get(f"{prefix}/{pattern.format(label=label)}") or {}).get("Description") or ""
            found = sorted(set(EMAIL_RE.findall(desc)))
            if len(found) == 1 and found[0].lower() == email.lower():
                return label
    return None


def update_record(path: pathlib.Path, email: str, label: str, done: dict, now: str):
    """done: {user@host: sha256 hex} for every server that now holds the token."""
    try:
        rec = json.loads(path.read_text())
        if not isinstance(rec, dict):
            rec = {}
    except (OSError, ValueError):
        rec = {}
    vms = rec.get("vms") if isinstance(rec.get("vms"), dict) else {}
    for host, digest in done.items():
        ip = host.rsplit("@", 1)[-1]
        key = next((k for k in vms if ip in k.split()), host)
        row = vms.get(key) if isinstance(vms.get(key), dict) else {}
        if row.get("file_account") != f"claude-oauth-{label}" or not str(row.get("sha16") or "").startswith(digest[:16]):
            row["written"] = now
        row["file_account"] = f"claude-oauth-{label}"
        row["sha16"] = digest[:16]
        vms[key] = row
    rec["box_active"] = email
    rec["updated"] = now
    rec["vms"] = vms
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".remote-vm-accounts.")
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def run(ctx, mod, cmap: dict, email, hosts, ssh, record: pathlib.Path, dry_run=False, out=print, now=None) -> int:
    """`ctx` is an ssm-secrets Ctx (or a fake with meta and get_one); `ssh(host, script, data)` returns (rc, stdout)."""
    now = now or time.strftime("%H:%M %d %b %Z")
    if not email:
        out("REFUSED: the broker names no single active account; nothing read, nothing written")
        return 2
    if not hosts:
        out("REFUSED: no remote server in remote-map.conf; nothing read, nothing written")
        return 2
    prefix = cmap["ssm_prefix"].rstrip("/")
    pattern = cmap.get("name_pattern", "claude-oauth-{label}.txt")
    label = label_for(email, cmap, ctx, prefix, pattern)
    if not label:
        out(f"REFUSED: the active account {email} is not in the map; no token read, nothing written")
        return 2
    out(f"ACTIVE {email} -> {label}")
    try:
        value = ctx.get_one(f"{prefix}/{pattern.format(label=label)}")["Value"]
    except Exception as e:  # noqa: BLE001
        out(f"FAILED {label}: SSM read: {mod.redact(str(e))[:200]}")
        return 1
    token = token_from_value(value)
    value = None
    if not token:
        out(f"REFUSED {label}: the parameter value is not one token line")
        return 2
    mod.remember(token)
    data = (token + "\n").encode()
    want, same = sha(data), {sha(data), sha(token.encode())}
    token = None
    failed, done = 0, {}
    for host, token_file in hosts:
        try:
            rc, got = ssh(host, read_script(token_file), None)
            if rc != 0 or not (got == "none" or HEX64.match(got)):
                out(f"FAILED {host}: could not read the token file's sha256 (ssh rc {rc})")
                failed += 1
                continue
            if got in same:
                out(f"OK {host}: unchanged, sha256 {got[:12]}")
                done[host] = got
                continue
            if dry_run:
                out(f"DRY {host}: holds {'no token file' if got == 'none' else 'another token'}; would write {label}")
                continue
            rc, got = ssh(host, write_script(token_file), data)
            if rc != 0 or got != want:
                out(f"FAILED {host}: written, but the sha256 read back does not match (ssh rc {rc})")
                failed += 1
                continue
            out(f"OK {host}: written, sha256 {want[:12]}")
            done[host] = want
        except Exception as e:  # noqa: BLE001 — one redacted line per server, never a traceback
            out(f"FAILED {host}: {mod.redact(type(e).__name__ + ': ' + str(e))[:200]}")
            failed += 1
    data = None
    if not dry_run and done:
        update_record(record, email, label, done, now)
        out(f"record: {record.name} box_active {email}, {len(done)} of {len(hosts)} servers")
        out("next: restart each remote lane at its next idle moment with the continue-next marker "
            "(Documentation/harness/remote-hands.md, step 4)")
    return 1 if failed else 0


def selftest() -> int:
    fails = []

    def check(name, ok):
        print(("PASS  " if ok else "FAIL  ") + name)
        if not ok:
            fails.append(name)

    mod = load_ssm_module()
    tok_a, tok_b = "synthetic-inert-value" + "A" * 40, "synthetic-inert-value" + "B" * 40
    prefix = "/nottracked/selftest"
    cmap = {"ssm_prefix": prefix, "name_pattern": "claude-oauth-{label}.txt",
            "labels": {"one": {"email": "one@example.com"}, "two": {"email_from_description": True}}}

    class FakeCtx:
        def __init__(self):
            self.read = []

        def meta(self, path, recursive):
            return {f"{prefix}/claude-oauth-one.txt": {"Description": "one"},
                    f"{prefix}/claude-oauth-two.txt": {"Description": "account two@example.com, minted 2026-12-13"}}

        def get_one(self, name):
            self.read.append(name)
            return {"Value": {f"{prefix}/claude-oauth-one.txt": tok_a + "\n",
                              f"{prefix}/claude-oauth-two.txt": "note\n" + tok_b + "\n"}[name]}

    class FakeSsh:
        def __init__(self, corrupt=()):
            self.files, self.argv, self.writes, self.corrupt = {}, [], 0, set(corrupt)

        def __call__(self, host, script, data):
            self.argv.append((host, script))
            if data is None:
                return 0, (sha(self.files[host]) if host in self.files else "none")
            self.writes += 1
            self.files[host] = data if host not in self.corrupt else data + b"x"
            return 0, sha(self.files[host])

    hosts = [("developer@192.0.2.228", TOKEN_FILE_DEFAULT), ("developer@192.0.2.204", "/srv/tok file")]
    with tempfile.TemporaryDirectory() as td:
        rec = pathlib.Path(td) / "remote-vm-accounts.json"
        rec.write_text(json.dumps({"box_active": "old@example.com", "vms": {
            "vm-a 192.0.2.228": {"file_account": "claude-oauth-old", "lanes": {"remote-l1": "kept"}}}}))
        lines, ctx, ssh = [], FakeCtx(), FakeSsh()
        rc = run(ctx, mod, cmap, "one@example.com", hosts, ssh, rec, out=lines.append, now="T1")
        text = "\n".join(lines)
        check("a first run writes every server and exits 0", rc == 0 and ssh.writes == 2)
        check("each server holds the token and a newline", all(v == (tok_a + "\n").encode() for v in ssh.files.values()))
        check("no token in the output", tok_a not in text and "sk-ant" not in text)
        check("no token in any ssh command line", all(tok_a not in s for _, s in ssh.argv))
        check("the token file's path is quoted", any("'/srv/tok file'" in s for _, s in ssh.argv))
        r = json.loads(rec.read_text())
        check("the record names the active account", r["box_active"] == "one@example.com" and r["updated"] == "T1")
        check("the record keeps a server's lanes and finds it by address",
              r["vms"]["vm-a 192.0.2.228"]["lanes"] == {"remote-l1": "kept"}
              and r["vms"]["vm-a 192.0.2.228"]["file_account"] == "claude-oauth-one"
              and r["vms"]["vm-a 192.0.2.228"]["sha16"] == sha((tok_a + "\n").encode())[:16]
              and "developer@192.0.2.204" in r["vms"])
        lines2 = []
        rc = run(ctx, mod, cmap, "one@example.com", hosts, ssh, rec, out=lines2.append, now="T2")
        check("a second run writes nothing and says unchanged",
              rc == 0 and ssh.writes == 2 and sum("unchanged" in ln for ln in lines2) == 2)
        check("an unchanged server keeps its written time", json.loads(rec.read_text())["vms"]["vm-a 192.0.2.228"]["written"] == "T1")
        ssh.files["developer@192.0.2.228"] = tok_a.encode()
        lines2b = []
        run(ctx, mod, cmap, "one@example.com", hosts, ssh, rec, out=lines2b.append, now="T2")
        check("a file without the newline is the same token", ssh.writes == 2)
        lines3 = []
        rc = run(ctx, mod, cmap, "two@example.com", hosts, ssh, rec, out=lines3.append, now="T3")
        check("an account named in its SSM description is followed",
              rc == 0 and ssh.writes == 4 and all(v == (tok_b + "\n").encode() for v in ssh.files.values()))
        check("no token in that output either", tok_b not in "\n".join(lines3))
        lines4, ctx4, ssh4 = [], FakeCtx(), FakeSsh()
        rc = run(ctx4, mod, cmap, "nobody@example.com", hosts, ssh4, rec, out=lines4.append)
        check("an account outside the map is refused and nothing is read", rc == 2 and not ctx4.read and not ssh4.argv)
        check("no active account is refused", run(FakeCtx(), mod, cmap, None, hosts, FakeSsh(), rec, out=lambda s: None) == 2)
        check("no server is refused", run(FakeCtx(), mod, cmap, "one@example.com", [], FakeSsh(), rec, out=lambda s: None) == 2)
        lines5, ssh5 = [], FakeSsh(corrupt={"developer@192.0.2.204"})
        rec5 = pathlib.Path(td) / "r5.json"
        rc = run(FakeCtx(), mod, cmap, "one@example.com", hosts, ssh5, rec5, out=lines5.append, now="T5")
        check("a read-back that differs fails that server and the run",
              rc == 1 and any(ln.startswith("FAILED developer@192.0.2.204") for ln in lines5)
              and "developer@192.0.2.204" not in json.loads(rec5.read_text())["vms"])
        lines6, ssh6 = [], FakeSsh()
        rec6 = pathlib.Path(td) / "r6.json"
        rc = run(FakeCtx(), mod, cmap, "one@example.com", hosts, ssh6, rec6, dry_run=True, out=lines6.append)
        check("a dry run writes nothing, on the servers or in the record",
              rc == 0 and ssh6.writes == 0 and not rec6.exists() and sum(ln.startswith("DRY") for ln in lines6) == 2)

        def boom(host, script, data):
            raise RuntimeError("ssh said " + tok_a)

        lines7 = []
        mod.remember(tok_a)
        rc = run(FakeCtx(), mod, cmap, "one@example.com", hosts, boom, pathlib.Path(td) / "r7.json", out=lines7.append)
        check("an error text is redacted", rc == 1 and tok_a not in "\n".join(lines7))
        rh = pathlib.Path(td) / "remote"
        rh.mkdir()
        (rh / "remote-map.conf").write_text("# c\n/a developer@192.0.2.228\n/b developer@192.0.2.228 /x\n/c developer@192.0.2.204\n")
        (rh / "hosts.conf").write_text("developer@192.0.2.204 /srv/tok\n")
        check("servers come from remote-map.conf, once each, with hosts.conf's file",
              servers(rh) == [("developer@192.0.2.228", TOKEN_FILE_DEFAULT), ("developer@192.0.2.204", "/srv/tok")])
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED'}")
    return 1 if fails else 0


def main(argv) -> int:
    if argv and argv[0] == "selftest":
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--map", default=str(MAP_PATH))
    ap.add_argument("--profile")
    ap.add_argument("--region")
    a = ap.parse_args(argv)
    mp = pathlib.Path(a.map)
    try:
        cmap = json.loads(mp.read_text())
    except (OSError, ValueError) as e:
        print(f"nostromo-remote-follow: REFUSED: the account map at {mp} does not read as JSON "
              f"({type(e).__name__}). Nothing read, nothing written.")
        return 2
    mod = load_ssm_module()
    ns = argparse.Namespace(dir=None, prefix=cmap["ssm_prefix"], root=None, kms_key=None,
                            profile=a.profile, region=a.region)
    try:
        return run(mod.Ctx(ns), mod, cmap, active_email(), servers(REMOTE_HOME), ssh_run, RECORD_PATH,
                   dry_run=a.dry_run)
    except Exception as e:  # noqa: BLE001 — one redacted line, never a traceback
        print("nostromo-remote-follow: ERROR " + mod.redact(f"{type(e).__name__}: {e}"))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
