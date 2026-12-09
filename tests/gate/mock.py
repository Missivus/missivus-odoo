# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""A stand-in for login.microsoftonline.com and graph.microsoft.com, over TLS.

The gate network gives this container those two names, so the addon runs unchanged: no test
switch in the product. /shared/scenario says how to answer; every request goes to the journal
as "METHOD host path bytes". Python standard library and the openssl binary only.

    python3 mock.py <journal file>
"""

import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

JOURNAL = sys.argv[1]
NAME = os.path.basename(JOURNAL)
NAMES = ["login.microsoftonline.com", "graph.microsoft.com", "elsewhere.mock.test"]
GATE = json.load(open("/gate/gate.json"))
LOCK = threading.Lock()

# One inbound message the mock serves on "ok", so the fetch loop runs end to end.
INBOUND = (
    b"From: Visitor <visitor@outside.test>\r\n"
    b"To: Desk <desk@gate.test>\r\n"
    b"Subject: Gate inbound\r\n"
    b"Message-Id: <gate-inbound-1@outside.test>\r\n"
    b"Date: Wed, 09 Dec 2026 10:00:00 +0000\r\n"
    b"MIME-Version: 1.0\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n"
    b"Hello from the gate.\r\n"
)

# "ok-direct" serves one message sent straight to the shared mailbox, not to an alias, so Odoo's
# mail gateway logs its "Routing mail from ... to <mailbox>" line (the gate's exception 3).
INBOUND_DIRECT = (
    "From: Visitor <visitor@outside.test>\r\n"
    f"To: <{GATE['mailbox']}>\r\n"
    "Subject: Gate inbound, straight to the mailbox\r\n"
    "Message-Id: <gate-direct-1@outside.test>\r\n"
    "Date: Wed, 09 Dec 2026 10:05:00 +0000\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "\r\n"
    "Hello, mailbox.\r\n"
).encode()


def scenario():
    try:
        with open("/shared/scenario") as handle:
            return handle.read().strip()
    except FileNotFoundError:
        return "ok"


def detail():
    """What a careless Microsoft would echo: every private value of the gate, and JSON."""
    return (
        f"{GATE['body']} tenant {GATE['tenant']} app {GATE['client']} "
        f"mailbox {GATE['mailbox']} correlation {GATE['correlation']}"
    )


def as_json(status, payload, extra=None):
    body = json.dumps(payload).encode()
    return status, {"Content-Type": "application/json", **(extra or {})}, body


def answer(method, host, path, body):
    name = scenario()
    if host == "elsewhere.mock.test":
        return as_json(200, {"access_token": GATE["token"], "expires_in": 3600, "value": []})

    if host == "login.microsoftonline.com":
        if name == "token-401":
            return as_json(
                401,
                {
                    "error": "invalid_client",
                    "error_description": (
                        f"AADSTS7000215: Invalid client secret {GATE['secret']} provided. "
                        f"{detail()} You sent: {body.decode(errors='replace')}"
                    ),
                    "error_codes": [7000215],
                    "trace_id": GATE["correlation"],
                    "correlation_id": GATE["correlation"],
                    "error_uri": "https://login.microsoftonline.com/error?code=7000215",
                    GATE["jsonkey"]: True,
                },
            )
        if name == "straddle":
            # Character 2,000, where the detail is cut, falls inside the secret.
            start = '{"error":"invalid_client","error_description":"AADSTS7000215 '
            half = GATE["secret"].index("~")
            text = start + "." * (2000 - half - len(start)) + GATE["secret"] + "." * 500 + '"}'
            return 401, {"Content-Type": "application/json"}, text.encode()
        if name == "token-307":
            return 307, {"Location": "https://elsewhere.mock.test/token"}, b""
        if name == "token-302":
            return 302, {"Location": "https://elsewhere.mock.test/token"}, b""
        if name == "token-garbage":
            return as_json(200, {"access_token": GATE["token"], "expires_in": f"x{GATE['body']}"})
        return as_json(200, {"access_token": GATE["token"], "expires_in": 3600})

    route = urlsplit(path).path
    if name == "graph-403":
        return as_json(
            403,
            {
                "error": {
                    "code": "ErrorAccessDenied",
                    "message": f"{detail()} Authorization: Bearer {GATE['token']}",
                    "innerError": {"request-id": GATE["correlation"], GATE["jsonkey"]: 1},
                }
            },
        )
    if name == "graph-429":
        return as_json(
            429,
            {"error": {"code": "TooManyRequests", "message": detail()}},
            {"Retry-After": "999999999"},
        )
    if name == "graph-500-html":
        page = f"<html><script>1</script><h1>{detail()}</h1>{GATE['jsonkey']}</html>"
        return 500, {"Content-Type": "text/html"}, page.encode()
    if name == "graph-307":
        return 307, {"Location": "https://elsewhere.mock.test/send"}, b""
    if name == "graph-302":
        return 302, {"Location": "https://elsewhere.mock.test/send"}, b""

    # Success answers.
    if route.endswith("/sendMail"):
        return 202, {}, b""
    direct = name == "ok-direct"
    if "/mailFolders/" in route and route.endswith("/messages"):
        return as_json(200, {"value": [{"id": "GATE-MSG-2" if direct else "GATE-MSG-1"}]})
    if route.endswith("/$value"):
        return 200, {"Content-Type": "message/rfc822"}, INBOUND_DIRECT if direct else INBOUND
    if route.endswith("/move"):
        return as_json(201, {"id": "GATE-MSG-MOVED"})
    if method == "PATCH":
        return as_json(200, {"id": "GATE-MSG-1", "isRead": True})
    if route.endswith("/mailFolders") and method == "POST":
        return as_json(201, {"id": "GATE-FOLDER-NEW"})
    if route.endswith("/mailFolders"):
        return as_json(200, {"value": []})
    if "/mailFolders/" in route:
        return as_json(200, {"id": "GATE-FOLDER-" + route.rsplit("/", 1)[1].upper()})
    return as_json(200, {"value": []})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - the base class's name
        pass

    def handle_one(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        host = (self.headers.get("Host") or "").split(":")[0]
        with LOCK, open(JOURNAL, "a") as journal:
            journal.write(f"{self.command} {host}{self.path} {len(body)}\n")
        if scenario() == "down" and NAME == "journal":
            # Accept, read, then hang up without a word: a connection error for the client.
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        status, headers, content = answer(self.command, host, self.path, body)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = handle_one


def certificate(trusted=True):
    """A self-signed certificate for every name. The trusted one goes into the shared CA file;
    the other is shown in the tls-bad scenario, so the client fails before sending a byte."""
    pem = "/tmp/mock.pem" if trusted else "/tmp/untrusted.pem"
    key = pem.replace(".pem", ".key")
    sans = ",".join(f"DNS:{n}" for n in [socket.gethostname(), *NAMES])
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            f"/CN=missivus gate {NAME}",
            "-addext",
            f"subjectAltName={sans}",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-keyout",
            key,
            "-out",
            pem,
        ],
        check=True,
        capture_output=True,
    )
    if trusted:
        with open(pem) as handle, open("/shared/ca.pem", "a") as bundle:
            bundle.write(handle.read())
    return pem, key


def main():
    os.chmod("/shared", 0o777)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate())
    untrusted = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    untrusted.load_cert_chain(*certificate(trusted=False))

    def pick(sslobj, _name, _context):
        if scenario() == "tls-bad" and NAME == "journal":
            sslobj.context = untrusted

    context.sni_callback = pick
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    open(JOURNAL, "w").close()
    os.chmod(JOURNAL, 0o666)
    open(f"/shared/ready-{NAME}", "w").close()
    server.serve_forever()


if __name__ == "__main__":
    main()
