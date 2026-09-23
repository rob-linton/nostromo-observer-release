#!/usr/bin/env python3
"""Selftest for bin/nostromo-instrument-deploy-current.py's served-version subject.

Hermetic: a throwaway self-signed TLS server on 127.0.0.1 serves a JSON /health, and the wrapper
is pointed at it through NOSTROMO_FLOOR_CONFIG (with a `cafile` so verification stays ON).
Proves the gate can FAIL (wrong release served), can PASS (right release served), and never
reads a transport or shape problem as either (exit 2).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, ssl, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
WRAP = os.path.join(HERE, "nostromo-instrument-deploy-current.py")
BODY = {"doc": json.dumps({"status": "ok", "version": "2026.09.22.144625"}).encode()}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            b = BODY["doc"]
            self.send_response(200)
        else:
            b = b"nope"
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def main():
    tmp = tempfile.mkdtemp(prefix="deploy-current-selftest-")
    crt, key = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", crt], capture_output=True, text=True)
    if r.returncode != 0:
        print("SELFTEST BROKEN: openssl could not mint a test cert:", r.stderr[-300:])
        return 2
    srv = HTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def run(dc, body=None):
        if body is not None:
            BODY["doc"] = body
        cfg = os.path.join(tmp, "floor-config.json")
        with open(cfg, "w") as fh:
            json.dump({} if dc is None else {"deploy_current": dc}, fh)
        out = os.path.join(tmp, "out.json")
        env = dict(os.environ, NOSTROMO_FLOOR_CONFIG=cfg)
        p = subprocess.run([sys.executable, WRAP, out], capture_output=True, text=True, env=env, timeout=60)
        rec = json.load(open(out)) if os.path.exists(out) else {}
        return p.returncode, (p.stdout + p.stderr).strip(), rec

    good = {"status": "ok", "version": "2026.09.22.144625"}
    base = {"kind": "served-version", "url": f"https://127.0.0.1:{port}/health",
            "expect": "2026.09.22.144625", "cafile": crt, "timeout_s": 5}
    arms = [
        ("A match -> PASS", base, json.dumps(good).encode(), 0, "pass"),
        ("B other release served -> FAIL", base,
         json.dumps({"status": "ok", "version": "2026.09.22.125335"}).encode(), 1, "fail"),
        ("C 200 without the field -> CHECK_BROKEN", base, json.dumps({"status": "ok"}).encode(), 2, "vacuous"),
        ("D not JSON -> CHECK_BROKEN", base, b"<html>hi</html>", 2, "vacuous"),
        ("E non-200 -> CHECK_BROKEN", dict(base, url=f"https://127.0.0.1:{port}/nope"),
         json.dumps(good).encode(), 2, "vacuous"),
        ("F unreachable -> CHECK_BROKEN", dict(base, url="https://127.0.0.1:1/health"),
         json.dumps(good).encode(), 2, "vacuous"),
        ("G untrusted cert (no cafile) -> CHECK_BROKEN, never PASS", {k: v for k, v in base.items() if k != "cafile"},
         json.dumps(good).encode(), 2, "vacuous"),
        ("H plain http url -> CHECK_BROKEN (wiring)", dict(base, url=f"http://127.0.0.1:{port}/health"),
         json.dumps(good).encode(), 2, "vacuous"),
        ("I empty expect -> CHECK_BROKEN (wiring)", dict(base, expect=""), json.dumps(good).encode(), 2, "vacuous"),
        ("J unknown kind -> CHECK_BROKEN", {"kind": "mystery"}, json.dumps(good).encode(), 2, "vacuous"),
    ]
    fails = 0
    for name, dc, body, want_rc, want_status in arms:
        rc, out, rec = run(dc, body)
        ok = rc == want_rc and rec.get("status") == want_status
        # A verdict line must name the subject it compared (no silent pass).
        if ok and want_rc in (0, 1):
            ok = dc["url"] in out and "2026.09.22.144625" in out
        print(f"{'ok  ' if ok else 'FAIL'} {name}: rc={rc} status={rec.get('status')} :: {out[:160]}")
        fails += 0 if ok else 1
    srv.shutdown()
    print(f"VERDICT={'PASS' if fails == 0 else 'FAIL'} ({len(arms) - fails}/{len(arms)} arms)")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
