#!/usr/bin/env python3
"""Selftest for bin/ssm-secrets.py — drives the REAL tool against a FAKE `aws` binary.

Never touches AWS: SSM_SECRETS_AWS points the tool at a generated fake that keeps parameters
in a JSON file and behaves like SSM where it matters (ParameterAlreadyExists, the
Overwrite+Tags rejection, a size-limit error that ECHOES the value, SecureString values
returned as ciphertext without --with-decryption). The fake also fails hard (exit 99) if a
secret ever appears in its argv, and checks each put request file is 0600 in a 0700 dir.

Proves: byte-exact round trips (CRLF, no trailing newline, JSON); no value on argv or in any
output (except `get --out -`); request files removed; redaction of AWS error text; read-back
mismatch detection; pull's gitignore refusal, --force backup, 0600 writes; unchanged files
are not re-put; delete's --yes gate; status --check drift exit code; harden.
Run: python3 bin/ssm-secrets-selftest.py   (0 = pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
TOOL = HERE / "ssm-secrets.py"

FAKE_AWS = r'''#!__PY__
import json, os, sys, stat, time
argv = sys.argv[1:]
forbid = [l for l in open(os.environ["FAKE_AWS_FORBID"]).read().split("\n") if l]
for a in argv:
    for f in forbid:
        if f in a:
            sys.stderr.write("ARGV LEAK\n"); sys.exit(99)
g = []
while argv and argv[0] in ("--profile", "--region"):
    g += argv[:2]; argv = argv[2:]
with open(os.environ["FAKE_AWS_LOG"], "a") as fh:
    fh.write(json.dumps({"global": g, "argv": argv}) + "\n")
SP = os.environ["FAKE_AWS_STATE"]
st = json.load(open(SP)) if os.path.exists(SP) else {"params": {}}
P = st["params"]
def save(): json.dump(st, open(SP, "w"))
def opt(n):
    return argv[argv.index(n) + 1] if n in argv else None
def fail(code, msg):
    sys.stderr.write("An error occurred (%s) when calling the op: %s\n" % (code, msg)); sys.exit(254)
def out(o): print(json.dumps(o))
def view(p, dec):
    v = dict(p); v.pop("Tags", None); v.pop("Hist", None); v.pop("KeyId", None); v.pop("Description", None)
    if not dec: v["Value"] = "AQICAHfakeCIPHERTEXT=="
    return v
svc, op = argv[0], argv[1]
dec = "--with-decryption" in argv
if (svc, op) == ("configure", "get"): print("fake-region-1"); sys.exit(0)
if (svc, op) == ("sts", "get-caller-identity"): out({"Account": "000000000000"}); sys.exit(0)
if op == "get-parameters-by-path":
    pre = opt("--path") + "/"
    out({"Parameters": [view(p, dec) for n, p in sorted(P.items()) if n.startswith(pre) and "/" not in n[len(pre):]]})
elif op == "get-parameter":
    n = opt("--name")
    if n not in P: fail("ParameterNotFound", "")
    out({"Parameter": view(P[n], dec)})
elif op == "put-parameter":
    path = opt("--cli-input-json")[len("file://"):]
    with open(os.environ["FAKE_AWS_LOG"], "a") as fh:
        fh.write(json.dumps({"request_file": path}) + "\n")
    if stat.S_IMODE(os.stat(path).st_mode) != 0o600: fail("Test", "request file not 0600")
    if stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) != 0o700: fail("Test", "request dir not 0700")
    r = json.load(open(path))
    n, val = r["Name"], r["Value"]
    if os.environ.get("FAKE_AWS_FAIL_ECHO"):
        fail("ValidationException", "Value '%s' at 'value' failed to satisfy constraint" % val)
    if r.get("Overwrite") and r.get("Tags"):
        fail("ValidationException", "Invalid request: tags and overwrite can't be used together.")
    if n in P and not r.get("Overwrite"): fail("ParameterAlreadyExists", "")
    if r.get("Type") != "SecureString": fail("Test", "not SecureString")
    if len(val.encode()) > {"Standard": 4096, "Advanced": 8192}[r.get("Tier", "Standard")]:
        fail("ValidationException", "Value '%s' at 'value' failed to satisfy constraint" % val)
    if os.environ.get("FAKE_AWS_MANGLE"): val = val.rstrip()
    old = P.get(n)
    ver = old["Version"] + 1 if old else 1
    rec = {"Name": n, "Type": "SecureString", "Value": val, "Version": ver, "Tier": r.get("Tier"),
           "DataType": r.get("DataType"), "LastModifiedDate": "2026-09-24T00:00:00",
           "Description": r.get("Description"), "KeyId": r.get("KeyId"),
           "Tags": r.get("Tags") if not old else old.get("Tags"),
           "Hist": (old.get("Hist", []) if old else []) + [ver]}
    P[n] = rec; save(); out({"Version": ver, "Tier": r.get("Tier")})
elif op == "get-parameter-history":
    n = opt("--name")
    if n not in P: fail("ParameterNotFound", "")
    out({"Parameters": [{"Name": n, "Version": v, "LastModifiedDate": "2026-09-24T00:00:00",
                         "LastModifiedUser": "fake", "Value": "AQICAHfakeCIPHERTEXT=="} for v in P[n]["Hist"]]})
elif op == "delete-parameters":
    i = argv.index("--names") + 1; names = []
    while i < len(argv) and not argv[i].startswith("--"): names.append(argv[i]); i += 1
    d = [n for n in names if n in P]
    for n in d: del P[n]
    save(); out({"DeletedParameters": d, "InvalidParameters": [n for n in names if n not in d]})
else:
    fail("Test", "unsupported op %s %s" % (svc, op))
'''

SECRETS = {
    "ssh-box.txt": "root\nS3cretPassw0rd-AAA\n",
    "nonl.txt": "token-without-newline-BBB",
    "crlf.txt": "line1-CCC-secret\r\nline2-CCC-secret\r\n",
    "sa.json": '{"private_key": "-----BEGIN KEY-----\\nDDDsecretkeymaterial\\n-----END KEY-----\\n"}\n',
}
FORBID = ["S3cretPassw0rd-AAA", "token-without-newline-BBB", "line1-CCC-secret", "line2-CCC-secret",
          "DDDsecretkeymaterial", "BIGSECRET-FFF", "ROTATED-GGG", "REMOTE-EDIT-HHH"]

failures = []


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        failures.append(what)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ssm-secrets-selftest-"))
    try:
        return run(tmp)
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def run(tmp: pathlib.Path) -> int:
    fake = tmp / "fake-aws"
    fake.write_text(FAKE_AWS.replace("__PY__", sys.executable))
    fake.chmod(0o755)
    forbid_file = tmp / "forbid"
    forbid_file.write_text("\n".join(FORBID) + "\n")
    state, log = tmp / "state.json", tmp / "aws.log"

    repo = tmp / "demo-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("/NOTTRACKED/\n")
    sd = repo / "NOTTRACKED"
    sd.mkdir()
    for n, v in SECRETS.items():
        (sd / n).write_bytes(v.encode())
        (sd / n).chmod(0o644)
    (sd / ".hidden-file").write_text("hidden\n")
    (sd / "ssh-box.txt.bak-20260101T000000Z").write_text("old backup\n")
    (sd / "bad name.txt").write_text("x\n")
    (sd / "renders").mkdir()

    base_env = dict(os.environ, SSM_SECRETS_AWS=str(fake), FAKE_AWS_STATE=str(state),
                    FAKE_AWS_LOG=str(log), FAKE_AWS_FORBID=str(forbid_file))
    for k in ("SSM_SECRETS_DIR", "SSM_SECRETS_PREFIX", "SSM_SECRETS_KMS_KEY"):
        base_env.pop(k, None)

    def tool(*args, env_extra=None, allow_secret_stdout=False):
        env = dict(base_env, **(env_extra or {}))
        r = subprocess.run([sys.executable, str(TOOL)] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=env)
        o, e = r.stdout.decode(), r.stderr.decode()
        text = e + ("" if allow_secret_stdout else o)
        leaked = [f for f in FORBID if f in text]
        check(not leaked, "no secret in output of: %s" % " ".join(args))
        check("ARGV LEAK" not in e, "no secret on the aws argv for: %s" % " ".join(args))
        return r.returncode, o, e

    def params():
        return json.loads(state.read_text())["params"] if state.exists() else {}

    def puts():
        return sum(1 for l in log.read_text().splitlines() if '"put-parameter"' in l) if log.exists() else 0

    D = ["--dir", str(sd)]
    pre = "/nottracked/demo-repo"

    print("status before any push")
    rc, o, e = tool("status", *D)
    check(rc == 0, "status exits 0")
    check(o.count("local-only") == 4, "4 files reported local-only")
    check("prefix %s" % pre in o, "default prefix derived from the repo dir name")
    check("bad name.txt" in o and "renders" in o, "invalid name + subdirectory reported as skipped")
    check(".hidden-file" not in o and ".bak-" not in o, "hidden files and .bak backups silently ignored")
    check("readable by group/other" in o, "world-readable files flagged")
    rc, o, e = tool("status", "--check", *D)
    check(rc == 3, "status --check exits 3 on drift")

    print("push --dry-run")
    rc, o, e = tool("push", "--dry-run", *D)
    check(rc == 0 and not params(), "dry-run writes nothing")
    check(o.count("would create") == 4, "dry-run plans 4 creates")

    print("push (create) with pass-through flags")
    rc, o, e = tool("push", *D, "--profile", "p1", "--region", "r1", "--kms-key", "alias/custom")
    check(rc == 0, "push exits 0 (%s)" % e.strip()[:200])
    P = params()
    check(sorted(P) == sorted("%s/%s" % (pre, n) for n in SECRETS), "one parameter per file")
    check(all(P["%s/%s" % (pre, n)]["Value"] == v for n, v in SECRETS.items()),
          "values byte-exact (CRLF, no trailing newline, JSON)")
    check(all(p["Type"] == "SecureString" and p["KeyId"] == "alias/custom" for p in P.values()),
          "SecureString with the requested KMS key")
    check(all({"Key": "managed-by", "Value": "ssm-secrets"} in p["Tags"] for p in P.values()), "tags set on create")
    check(o.count("byte-identical") == 4, "every put read back and verified")
    entries = [json.loads(l) for l in log.read_text().splitlines()]
    check(any(x.get("global") == ["--profile", "p1", "--region", "r1"] for x in entries),
          "--profile/--region passed through")
    reqs = [x["request_file"] for x in entries if "request_file" in x]
    check(len(reqs) == 4 and all(not os.path.exists(p) for p in reqs), "request files removed after each put")
    check(all(pathlib.Path(p).parent.parent == sd.resolve() for p in reqs), "request files live inside the secrets dir")
    check(not [p for p in sd.iterdir() if p.name.startswith(".ssm-secrets-")], "no temp leftovers")

    print("status after push")
    rc, o, e = tool("status", "--check", *D)
    check(rc == 0 and o.count("in-sync") == 4, "all 4 in-sync, --check exits 0")

    print("push again (unchanged)")
    n_before = puts()
    rc, o, e = tool("push", *D)
    check(rc == 0 and puts() == n_before and o.count("unchanged") == 4, "unchanged files are not re-put")

    print("local edit -> update")
    (sd / "ssh-box.txt").write_text("root\nROTATED-GGG\n")
    rc, o, e = tool("status", *D)
    check("DIFFERS" in o, "status shows DIFFERS")
    rc, o, e = tool("push", "ssh-box.txt", *D)
    p = params()["%s/ssh-box.txt" % pre]
    check(rc == 0 and p["Version"] == 2 and p["Value"] == "root\nROTATED-GGG\n", "overwrite -> v2 (no Tags sent)")
    check({"Key": "managed-by", "Value": "ssm-secrets"} in p["Tags"], "tags survive the overwrite")

    print("oversize + non-UTF-8 + unknown name")
    (sd / "big.txt").write_text("BIGSECRET-FFF" + "x" * 5000)
    rc, o, e = tool("push", "big.txt", *D)
    check(rc == 1 and "Standard-tier limit" in e, "oversize refused locally with a tier hint")
    check("%s/big.txt" % pre not in params(), "oversize never uploaded")
    rc, o, e = tool("push", "big.txt", "--tier", "Advanced", *D)
    check(rc == 0 and params().get("%s/big.txt" % pre, {}).get("Tier") == "Advanced",
          "the same file uploads with --tier Advanced")
    tool("delete", "big.txt", "--yes", *D)
    (sd / "big.txt").unlink()
    (sd / "bin.dat").write_bytes(b"\xff\xfe\x00")
    rc, o, e = tool("push", "bin.dat", *D)
    check(rc == 1 and "not UTF-8" in e, "binary file refused")
    (sd / "bin.dat").unlink()
    rc, o, e = tool("push", "nope.txt", *D)
    check(rc == 2 and "not found locally" in e, "unknown name refused")

    print("AWS error text is redacted")
    (sd / "nonl.txt").write_text("token-without-newline-BBB-v2")
    rc, o, e = tool("push", "nonl.txt", *D, env_extra={"FAKE_AWS_FAIL_ECHO": "1"})
    check(rc == 1 and "<REDACTED>" in e, "value in the AWS error replaced by <REDACTED>")
    print("read-back mismatch is caught")
    (sd / "nonl.txt").write_text("token-without-newline-BBB-v2   ")
    rc, o, e = tool("push", "nonl.txt", *D, env_extra={"FAKE_AWS_MANGLE": "1"})
    check(rc == 1 and "does NOT match" in e, "mangled round trip fails loudly")
    (sd / "nonl.txt").write_bytes(SECRETS["nonl.txt"].encode())
    tool("push", "nonl.txt", *D)

    print("pull")
    (sd / "crlf.txt").unlink()
    rc, o, e = tool("pull", "--dry-run", *D)
    check(rc == 0 and not (sd / "crlf.txt").exists(), "pull --dry-run writes nothing")
    rc, o, e = tool("pull", *D)
    c = sd / "crlf.txt"
    check(rc == 0 and c.read_bytes() == SECRETS["crlf.txt"].encode(), "deleted file restored byte-exact")
    check(stat.S_IMODE(c.stat().st_mode) == 0o600, "restored file is 0600")
    st = json.loads(state.read_text())
    st["params"]["%s/sa.json" % pre]["Value"] = "REMOTE-EDIT-HHH\n"
    state.write_text(json.dumps(st))
    rc, o, e = tool("pull", *D)
    check(rc == 2 and "differs" in e and (sd / "sa.json").read_bytes() == SECRETS["sa.json"].encode(),
          "differing local file NOT overwritten without --force")
    rc, o, e = tool("pull", "sa.json", "--force", *D)
    baks = [p for p in sd.iterdir() if p.name.startswith("sa.json.bak-")]
    check(rc == 0 and (sd / "sa.json").read_text() == "REMOTE-EDIT-HHH\n", "--force replaces it")
    check(len(baks) == 1 and baks[0].read_bytes() == SECRETS["sa.json"].encode()
          and stat.S_IMODE(baks[0].stat().st_mode) == 0o600, "old copy kept as a 0600 .bak")
    exposed = repo / "exposed"
    rc, o, e = tool("pull", "--dir", str(exposed), "--prefix", pre)
    check(rc == 2 and "NOT gitignored" in e and not exposed.exists(), "refuses to pull into a non-ignored dir")
    outside = tmp / "outside-git"
    rc, o, e = tool("pull", "--dir", str(outside), "--prefix", pre)
    check(rc == 0 and (outside / "ssh-box.txt").read_text() == "root\nROTATED-GGG\n",
          "pull outside any git repo is allowed")
    check(stat.S_IMODE(outside.stat().st_mode) == 0o700, "a created secrets dir is 0700")

    print("get")
    rc, o, e = tool("get", "ssh-box.txt", "--line", "2", "--out", "-", *D, allow_secret_stdout=True)
    check(rc == 0 and o == "ROTATED-GGG\n", "get --line 2 --out - prints just that line")
    tgt = tmp / "got.txt"
    rc, o, e = tool("get", "nonl.txt", "--out", str(tgt), *D)
    check(rc == 0 and tgt.read_bytes() == SECRETS["nonl.txt"].encode()
          and stat.S_IMODE(tgt.stat().st_mode) == 0o600, "get --out FILE writes exact bytes, 0600")
    rc, o, e = tool("get", "nonl.txt", "--out", str(tgt), *D)
    check(rc == 2, "get refuses to overwrite without --force")
    rc, o, e = tool("get", "ssh-box.txt", "--line", "9", "--out", "-", *D)
    check(rc == 2, "get --line out of range refused")
    rc, o, e = tool("get", "missing.txt", "--out", "-", *D)
    check(rc == 1, "get of a missing parameter errors")

    print("history")
    rc, o, e = tool("history", "ssh-box.txt", *D)
    check(rc == 0 and "v1" in o and "v2" in o and "AQICAH" not in o, "history lists versions, no values")

    print("status: leftover temp + harden")
    (sd / ".ssm-secrets-leftover").mkdir()
    rc, o, e = tool("status", *D)
    check("leftover temp" in o, "an interrupted run's temp dir is reported")
    (sd / ".ssm-secrets-leftover").rmdir()
    rc, o, e = tool("harden", *D)
    check(rc == 0 and stat.S_IMODE(sd.stat().st_mode) == 0o700
          and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in sd.iterdir() if p.is_file()),
          "harden -> dir 0700, files 0600")

    print("delete")
    rc, o, e = tool("delete", "crlf.txt", *D)
    check(rc == 2 and "%s/crlf.txt" % pre in params(), "delete without --yes does nothing")
    rc, o, e = tool("delete", "crlf.txt", "--yes", *D)
    check(rc == 0 and "%s/crlf.txt" % pre not in params(), "delete --yes removes it")
    rc, o, e = tool("delete", "crlf.txt", "--yes", *D)
    check(rc == 1, "deleting a missing parameter errors")
    rc, o, e = tool("status", "--prefix", "bad prefix", *D)
    check(rc == 2, "invalid prefix refused")

    print("\n%s: %d failure(s)" % ("PASS" if not failures else "FAIL", len(failures)))
    for f in failures:
        print("  - " + f)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
