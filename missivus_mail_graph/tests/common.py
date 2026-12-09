# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import json
from contextlib import contextmanager
from unittest.mock import patch

import requests

from odoo import release

from .. import graph_client

SERIES = release.version_info[0]
REQUEST_TARGET = "odoo.addons.missivus_mail_graph.graph_client.requests.request"
LOGGER = "odoo.addons.missivus_mail_graph"

CREDS = {
    "tenant_id": "11111111-1111-1111-1111-111111111111",
    "client_id": "22222222-2222-2222-2222-222222222222",
    "client_secret": "s3cr3t-value-never-logged",
}
SENDER = "noreply@example.com"
MAILBOX = "inbox@example.com"
QUARANTINE_ID = "AAMkAGI2quarantine="
# What must never leave the admin's own test: the secret, and the private parts of an error.
BODY_CANARY = "BODYCANARY-7f3a"


def response(status, body=None, headers=None, raw=None):
    """A real requests.Response, so .json()/.text/.headers/iter_content behave like production."""
    resp = requests.Response()
    resp.status_code = status
    resp.reason = {200: "OK", 202: "Accepted", 401: "Unauthorized", 404: "Not Found"}.get(
        status, ""
    )
    if raw is not None:
        resp._content = raw
    else:
        resp._content = json.dumps(body).encode() if body is not None else b""
    resp._content_consumed = True
    resp.headers.update(headers or {})
    return resp


def token_ok(expires_in=3600, token="tok-1"):
    return response(200, {"access_token": token, "expires_in": expires_in, "token_type": "Bearer"})


def token_error(secret_echo=False):
    description = (
        "AADSTS7000215: Invalid client secret provided. Ensure the secret being sent in the "
        "request is the client secret value, not the client secret ID, for a secret added to "
        f"app '{CREDS['client_id']}'. {BODY_CANARY} Trace ID: 0f0e0d0c-0b0a-4909-8807-060504030201"
    )
    if secret_echo:
        description += f" You sent {CREDS['client_secret']}"
    return response(
        401,
        {
            "error": "invalid_client",
            "error_description": description,
            "error_codes": [7000215],
            "error_uri": "https://login.microsoftonline.com/error?code=7000215",
        },
    )


def graph_error(status, code, message, headers=None):
    return response(status, {"error": {"code": code, "message": message}}, headers)


ACCEPTED = response(202)


def graph_json(body, status=200):
    return response(status, body)


def mime_response(raw, status=200):
    return response(status, raw=raw, headers={"Content-Type": "message/rfc822"})


def folder_list(*items):
    """items: (id, displayName) pairs -> a mailFolders collection response."""
    return graph_json({"value": [{"id": i, "displayName": n} for i, n in items]})


def message_list(*ids, next_link=None):
    body = {"value": [{"id": i} for i in ids]}
    if next_link:
        body["@odata.nextLink"] = next_link
    return graph_json(body)


class GraphMock:
    """Context manager: patches requests.request with a scripted list of responses/exceptions.

    Records every call as (method, url, kwargs) in .calls. Every call must refuse redirects and
    carry a timeout: the mock fails the test otherwise.
    """

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []
        self._patcher = patch(REQUEST_TARGET, side_effect=self._request)

    def _request(self, method, url, **kwargs):
        assert kwargs.get("allow_redirects") is False, f"{method} {url} may follow redirects"
        assert kwargs.get("timeout") == graph_client.TIMEOUT, f"{method} {url} has no timeout"
        self.calls.append((method, url, kwargs))
        if not self.script:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def __enter__(self):
        graph_client.clear_token_cache()
        self._patcher.start()
        return self

    def __exit__(self, *exc):
        self._patcher.stop()
        graph_client.clear_token_cache()
        return False

    @property
    def token_calls(self):
        return [c for c in self.calls if "oauth2/v2.0/token" in c[1]]

    @property
    def send_calls(self):
        return [c for c in self.calls if c[1].endswith("/sendMail")]

    @property
    def mailbox_calls(self):
        return [c for c in self.calls if "graph.microsoft.com" in c[1]]


def create_graph_server(env, **vals):
    values = {
        "name": "Missivus Graph",
        "smtp_authentication": "missivus_graph",
        "missivus_tenant_id": CREDS["tenant_id"],
        "missivus_client_id": CREDS["client_id"],
        "missivus_client_secret_input": CREDS["client_secret"],
        "missivus_sender": SENDER,
    }
    values.update(vals)
    return env["ir.mail_server"].create(values)


def create_graph_fetch_server(env, **vals):
    values = {
        "name": "Missivus Graph inbound",
        "server_type": "missivus_graph",
        "missivus_tenant_id": CREDS["tenant_id"],
        "missivus_client_id": CREDS["client_id"],
        "missivus_client_secret_input": CREDS["client_secret"],
        "missivus_sender": MAILBOX,
    }
    values.update(vals)
    return env["fetchmail.server"].create(values)


def build_email(env, **kwargs):
    """ir.mail_server's message builder: _build_email__ on 19 and later, build_email on 18."""
    server = env["ir.mail_server"]
    builder = server._build_email__ if SERIES >= 19 else server.build_email
    return builder(**kwargs)


def disable_send_patch(env):
    """Odoo skips sending in tests: mail.mail._send asks ir.mail_server._disable_send on 19 and
    later, and our own path asks _missivus_disable_send (which is _disable_send there, and the
    test flag on 18). Patch whichever exists so the Graph path runs against the mock."""
    name = "_disable_send" if SERIES >= 19 else "_missivus_disable_send"
    return patch.object(type(env["ir.mail_server"]), name, lambda *_: False)


@contextmanager
def test_cursor(case):
    """A cursor whose commits stay inside the test (registry test mode): 20 has
    registry_test_mode(), 19 enter_registry_test_mode(), 18 only the registry's own switch."""
    if SERIES >= 20:
        mode = case.registry_test_mode()
    elif SERIES == 19:
        mode = case.enter_registry_test_mode()
    else:
        mode = _registry_test_mode_18(case)
    with mode, case.registry.cursor() as cr:
        yield cr


@contextmanager
def _registry_test_mode_18(case):
    case.registry.enter_test_mode(case.cr)
    try:
        yield
    finally:
        case.registry.leave_test_mode()
