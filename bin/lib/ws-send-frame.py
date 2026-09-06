#!/usr/bin/env python3
"""Send ONE `set_auto_swap` frame over a real WebSocket to the NOSTROMO broker.

Why this exists rather than a library call: the broker's `/panes/:id/ws` route sits behind the
bearer middleware, node's built-in WebSocket cannot set an `Authorization` header, and the npm
`ws` package is not installed on this box. Rather than test a *different* code path and call it
equivalent, this speaks RFC6455 well enough to deliver one masked text frame — which is exactly
what the term's ACCOUNTS panel does when the operator taps AUTO/MANUAL.

Prints SENT on success, or a diagnostic starting HANDSHAKE_ so a caller can tell "the frame was
refused" from "the frame landed and the broker ignored it" — two very different findings.

Usage: ws-send-frame.py <pane_id> <true|false> <port> <bearer-token>
"""

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import base64
import json
import os
import socket
import sys


def main():
    if len(sys.argv) != 5:
        print("USAGE_ERROR")
        return 2
    pane, enabled, port, token = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]

    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(
        (
            f"GET /panes/{pane}/ws HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Authorization: Bearer {token}\r\n"
            "\r\n"
        ).encode()
    )

    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            print("HANDSHAKE_FAILED_EOF")
            return 1
        buf += chunk
    status = buf.split(b"\r\n", 1)[0].decode(errors="replace")
    if "101" not in status:
        print("HANDSHAKE_REJECTED:" + status)
        return 1

    payload = json.dumps({"type": "set_auto_swap", "enabled": enabled == "true"}).encode()
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    if n < 126:
        header = bytes([0x81, 0x80 | n])
    else:
        header = bytes([0x81, 0x80 | 126]) + n.to_bytes(2, "big")
    sock.sendall(header + mask + masked)

    # Give the broker a moment to process before hanging up; a close mid-handling would make a
    # missing effect ambiguous between "ignored" and "never read".
    sock.settimeout(2.0)
    try:
        sock.recv(4096)
    except (socket.timeout, OSError):
        pass
    sock.close()
    print("SENT")
    return 0


if __name__ == "__main__":
    sys.exit(main())
