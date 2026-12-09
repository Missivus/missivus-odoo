# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Microsoft Graph client for Missivus: client-credentials token, raw-MIME sendMail, and the
Inbox calls used for inbound fetching.

Odoo-free, so it is unit-testable with plain mocks, and the only module that talks to Microsoft.

What an error may carry, by construction:
- str(error) is the step, the HTTP status, the OAuth or Graph error code and the AADSTS code.
  Nothing Microsoft wrote in prose, no URL, no mailbox, no ID. It is safe in a log line.
- error.detail is Microsoft's answer (or the network error), redacted then cut to 2,000
  characters. Only the administrator's own connection test shows it.

Every request: a fixed Microsoft host, a (connect, read) timeout, and no redirects. A 3xx is a
failure like any other.
"""

import base64
import hashlib
import logging
import re
import threading
import time
from urllib.parse import quote

import requests

from .redaction import redact, redact_body

_logger = logging.getLogger(__name__)

LOGIN_HOST = "https://login.microsoftonline.com"
GRAPH_HOST = "https://graph.microsoft.com"
TOKEN_URL = LOGIN_HOST + "/{tenant_id}/oauth2/v2.0/token"
GRAPH_BASE = GRAPH_HOST + "/v1.0/users/{mailbox}"
INBOX = "inbox"
QUARANTINE_FOLDER = "Missivus Quarantine"
# Folders a processed message may never be moved into.
PROTECTED_FOLDERS = ("inbox", "sentitems", "drafts", "outbox")
SCOPE = GRAPH_HOST + "/.default"
TOKEN_EXPIRY_MARGIN = 120  # seconds subtracted from expires_in before a cached token is reused
MAX_PAYLOAD_BYTES = 4 * 1024 * 1024  # Graph caps the sendMail request body (base64 MIME) at 4 MB
TIMEOUT = (10, 60)  # (connect, read) seconds
MAX_RETRY_AFTER = 3600  # seconds; a longer Retry-After is clamped
MAX_PAGES = 20  # unread-list pages read per run at most
# A token that is not header-safe must never reach a request: requests/http.client echo a
# malformed Authorization value verbatim in their exception text.
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~+/=-]+")
GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
TENANT_DOMAIN = re.compile(
    r"(?=.{4,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}"
)
# What may be quoted from Microsoft's answer in a log line.
OAUTH_CODE = re.compile(r"[a-z_]{1,40}")
GRAPH_CODE = re.compile(r"[A-Za-z_]{1,64}")
AADSTS = re.compile(r"\b(AADSTS\d{4,10})\b")
# check_ids' texts. The Odoo models translate them by these values.
BAD_TENANT_ID = "The directory (tenant) ID is not a GUID or domain."
BAD_CLIENT_ID = "The application (client) ID is not a GUID."

# (tenant_id, client_id, sha256(secret)) -> (access_token, expires_at as time.time())
_token_cache: dict[tuple[str, str, str], tuple[str, float]] = {}
_token_lock = threading.Lock()


class GraphError(Exception):
    """A failed step. str() is safe for any log line; `detail` is for the admin's test only."""

    def __init__(self, step, *, status=None, code=None, aadsts=None, detail="", retry_after=None):
        self.step = step
        self.status = status
        self.code = code
        self.aadsts = aadsts
        self.detail = detail
        self.retry_after = retry_after
        super().__init__(self.summary())

    def codes(self):
        """'HTTP 401; invalid_client; AADSTS7000215', or '' when Microsoft never answered."""
        parts = [f"HTTP {self.status}"] if self.status else []
        parts += [value for value in (self.code, self.aadsts) if value]
        return "; ".join(parts)

    def summary(self):
        codes = self.codes()
        return f"{self.step} failed ({codes})" if codes else f"{self.step} failed"


class PermanentDeliveryError(GraphError):
    """Retrying will not help: 400, 403, 404, a redirect, a second 401, payload too large."""


class TokenError(PermanentDeliveryError):
    """Microsoft Entra refused to issue a token (wrong tenant/client/secret, missing consent)."""


class TransientDeliveryError(GraphError):
    """Retry later: 429, 5xx, network errors, timeouts. `retry_after` in seconds when given."""


class NotFoundError(PermanentDeliveryError):
    """Graph returned 404 for a message: it was deleted or moved between list and fetch."""


class FolderNotFoundError(PermanentDeliveryError):
    """A folder the configuration names does not exist in the mailbox."""


class MessageTooLargeError(PermanentDeliveryError):
    """A fetched message is larger than the configured limit; it was not read to the end."""


def clear_token_cache():
    with _token_lock:
        _token_cache.clear()


def check_ids(tenant_id, client_id):
    """Raise PermanentDeliveryError unless the tenant is a GUID or a domain and the client a GUID.

    The hosts are constants, so this is not about SSRF: it stops a stray character from changing
    the path of the token request."""
    if not isinstance(tenant_id, str) or not (
        GUID.fullmatch(tenant_id) or TENANT_DOMAIN.fullmatch(tenant_id)
    ):
        raise TokenError("token request", detail=BAD_TENANT_ID)
    if not isinstance(client_id, str) or not GUID.fullmatch(client_id):
        raise TokenError("token request", detail=BAD_CLIENT_ID)


def _retry_after(resp):
    value = resp.headers.get("Retry-After")
    try:
        seconds = int(value) if value is not None else None
    except ValueError:
        return None
    return None if seconds is None else max(0, min(seconds, MAX_RETRY_AFTER))


def _json(resp):
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _request(step, method, url, literals, **kwargs):
    """The only call that reaches the network. Never follows a redirect."""
    failure = None
    try:
        return requests.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
    except requests.RequestException as exc:
        host = url.split("/")[2]
        failure = redact_body(f"Could not reach {host}: {exc.__class__.__name__}: {exc}", literals)
    # Raised outside the except block, so the requests exception (its text holds the URL) is not
    # chained as __context__ either.
    raise TransientDeliveryError(step, detail=failure)


def _error(cls, step, resp, literals, code=None):
    text = resp.text or ""
    location = resp.headers.get("Location")
    if 300 <= resp.status_code < 400:
        text = f"Redirect refused (Location: {location})" if location else "Redirect refused"
    match = AADSTS.search(text)
    return cls(
        step,
        status=resp.status_code,
        code=code,
        aadsts=match.group(1) if match else None,
        detail=redact_body(
            f"HTTP {resp.status_code} {resp.reason or ''}\n{text}".strip(), literals
        ),
        retry_after=_retry_after(resp),
    )


def _graph_code(resp):
    error = _json(resp).get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and GRAPH_CODE.fullmatch(code) else None


def _cache_key(tenant_id, client_id, client_secret):
    digest = hashlib.sha256((client_secret or "").encode()).hexdigest()
    return (tenant_id, client_id, digest)


def get_token(tenant_id, client_id, client_secret, force_refresh=False):
    """Return a bearer token for Graph, from cache while more than TOKEN_EXPIRY_MARGIN remains.

    The cache is this process's memory, keyed on the secret's hash as well: a wrong secret never
    gets a token another database cached. The lock only guards the dict; the HTTP round trip runs
    outside it.
    """
    check_ids(tenant_id, client_id)
    if not client_secret:
        raise TokenError("token request", detail="No client secret is saved.")
    key = _cache_key(tenant_id, client_id, client_secret)
    if not force_refresh:
        with _token_lock:
            cached = _token_cache.get(key)
        if cached and cached[1] - TOKEN_EXPIRY_MARGIN > time.time():
            return cached[0]
    step = "token request"
    literals = (client_secret,)
    resp = _request(
        step,
        "POST",
        TOKEN_URL.format(tenant_id=quote(tenant_id, safe="")),
        literals,
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": SCOPE,
        },
    )
    body = _json(resp)
    error = body.get("error")
    code = error if isinstance(error, str) and OAUTH_CODE.fullmatch(error) else None
    if resp.status_code == 429 or resp.status_code >= 500:
        raise _error(TransientDeliveryError, step, resp, literals, code)
    token = body.get("access_token")
    if resp.status_code != 200 or not token:
        raise _error(TokenError, step, resp, literals, code)
    try:
        lifetime = int(body.get("expires_in", 3600))
    except (TypeError, ValueError):
        lifetime = None
    if not isinstance(token, str) or not TOKEN_SHAPE.fullmatch(token) or lifetime is None:
        raise TokenError(
            step,
            status=resp.status_code,
            detail="Microsoft Entra answered with a malformed token response.",
        )
    with _token_lock:
        _token_cache[key] = (token, time.time() + lifetime)
    return token


def _graph_call(step, method, url, creds, *, ok=(200, 201, 202, 204), stream=False, **kwargs):
    """One authenticated Graph call with a single token re-acquire on 401.

    `creds` is (tenant_id, client_id, client_secret); `step` names the operation for the log, and
    never carries an ID, an address or a body.
    """
    headers = kwargs.pop("headers", {})
    token = get_token(*creds)
    literals = (creds[2], token)
    resp = _request(
        step,
        method,
        url,
        literals,
        headers={"Authorization": f"Bearer {token}", **headers},
        stream=stream,
        **kwargs,
    )
    if resp.status_code == 401:
        resp.close()
        _logger.info("Missivus: Graph returned 401 for %s; asking for a new token once", step)
        token = get_token(*creds, force_refresh=True)
        literals = (creds[2], token)
        resp = _request(
            step,
            method,
            url,
            literals,
            headers={"Authorization": f"Bearer {token}", **headers},
            stream=stream,
            **kwargs,
        )
    if resp.status_code in ok:
        return resp
    code = _graph_code(resp)
    if resp.status_code == 429 or resp.status_code >= 500:
        raise _error(TransientDeliveryError, step, resp, literals, code)
    if resp.status_code == 404:
        raise _error(NotFoundError, step, resp, literals, code)
    raise _error(PermanentDeliveryError, step, resp, literals, code)


def _base(mailbox):
    return GRAPH_BASE.format(mailbox=quote(mailbox, safe=""))


def send_raw_mime(sender, raw_bytes, tenant_id, client_id, client_secret):
    """POST an RFC 2822 message as base64 raw MIME to /users/{sender}/sendMail. Returns on 202."""
    encoded = base64.b64encode(raw_bytes)
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise PermanentDeliveryError(
            "sendMail",
            code="MessageTooLarge",
            detail=(
                f"The message is {len(encoded)} bytes once encoded; Microsoft Graph accepts "
                f"{MAX_PAYLOAD_BYTES}. Reduce the attachments."
            ),
        )
    _graph_call(
        "sendMail",
        "POST",
        f"{_base(sender)}/sendMail",
        (tenant_id, client_id, client_secret),
        ok=(202,),
        data=encoded,
        headers={"Content-Type": "text/plain"},
    )


# ----------------------------------------------------------------------------------------------
# Inbound. Only the Inbox is ever listed; a message is only ever read, marked read or moved after
# it was listed there. Fetched mail never enters error text or logs.
# ----------------------------------------------------------------------------------------------


def iter_unread_inbox_ids(mailbox, page_size, tenant_id, client_id, client_secret):
    """Yield the ids of unread Inbox messages, page by page, following @odata.nextLink as given.

    No $orderby: Graph rejects $filter + $orderby on messages as InefficientFilter. A nextLink
    that leaves Graph is refused.
    """
    creds = (tenant_id, client_id, client_secret)
    url = f"{_base(mailbox)}/mailFolders/{INBOX}/messages"
    params = {"$filter": "isRead eq false", "$select": "id", "$top": max(1, min(page_size, 1000))}
    for _page in range(MAX_PAGES):
        resp = _graph_call("list messages", "GET", url, creds, params=params)
        body = _json(resp)
        for item in body.get("value", []):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                yield item["id"]
        url = body.get("@odata.nextLink")
        if not url:
            return
        if not isinstance(url, str) or not url.startswith(GRAPH_HOST + "/v1.0/"):
            raise PermanentDeliveryError(
                "list messages", detail="Refused a nextLink outside Graph."
            )
        params = None


def fetch_raw_mime(mailbox, message_id, max_bytes, tenant_id, client_id, client_secret):
    """The RFC 2822 source of one message, as bytes, read no further than `max_bytes`."""
    step = "fetch message"
    resp = _graph_call(
        step,
        "GET",
        f"{_base(mailbox)}/messages/{quote(message_id, safe='')}/$value",
        (tenant_id, client_id, client_secret),
        ok=(200,),
        stream=True,
    )
    with resp:
        too_large = MessageTooLargeError(
            step, code="MessageTooLarge", detail=f"The message is larger than {max_bytes} bytes."
        )
        try:
            declared = int(resp.headers.get("Content-Length") or 0)
        except ValueError:
            declared = 0
        if declared > max_bytes:
            raise too_large
        chunks, size = [], 0
        try:
            for chunk in resp.iter_content(64 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise too_large
                chunks.append(chunk)
        except requests.RequestException as exc:
            raise TransientDeliveryError(
                step, detail=redact(f"{exc.__class__.__name__}: {exc}", (client_secret,))
            ) from None
    return b"".join(chunks)


def mark_read(mailbox, message_id, tenant_id, client_id, client_secret):
    _graph_call(
        "mark read",
        "PATCH",
        f"{_base(mailbox)}/messages/{quote(message_id, safe='')}",
        (tenant_id, client_id, client_secret),
        json={"isRead": True},
    )


def move_message(mailbox, message_id, folder_id, tenant_id, client_id, client_secret):
    _graph_call(
        "move message",
        "POST",
        f"{_base(mailbox)}/messages/{quote(message_id, safe='')}/move",
        (tenant_id, client_id, client_secret),
        json={"destinationId": folder_id},
    )


def well_known_folder_id(mailbox, name, tenant_id, client_id, client_secret):
    """The id of a well-known folder (inbox, sentitems, ...). Reads the folder, not its mail."""
    resp = _graph_call(
        "resolve folder",
        "GET",
        f"{_base(mailbox)}/mailFolders/{quote(name, safe='')}",
        (tenant_id, client_id, client_secret),
        params={"$select": "id"},
    )
    folder_id = _json(resp).get("id")
    if not isinstance(folder_id, str):
        raise FolderNotFoundError("resolve folder", status=resp.status_code)
    return folder_id


def _find_folder_by_name(mailbox, name, creds):
    escaped = name.replace("'", "''")
    resp = _graph_call(
        "find folder",
        "GET",
        f"{_base(mailbox)}/mailFolders",
        creds,
        params={"$filter": f"displayName eq '{escaped}'", "$select": "id,displayName"},
    )
    for item in _json(resp).get("value", []):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            return item["id"]
    return None


def ensure_folder(mailbox, name, tenant_id, client_id, client_secret):
    """Folder id by displayName at the top of the mailbox, created when missing.

    Safe under two concurrent workers: a create that loses the race (409) re-resolves instead of
    failing.
    """
    creds = (tenant_id, client_id, client_secret)
    folder_id = _find_folder_by_name(mailbox, name, creds)
    if folder_id:
        return folder_id
    try:
        resp = _graph_call(
            "create folder",
            "POST",
            f"{_base(mailbox)}/mailFolders",
            creds,
            json={"displayName": name},
        )
    except PermanentDeliveryError as exc:
        if exc.status != 409:
            raise
        folder_id = _find_folder_by_name(mailbox, name, creds)
        if not folder_id:
            raise
        return folder_id
    folder_id = _json(resp).get("id")
    if not isinstance(folder_id, str):
        raise FolderNotFoundError("create folder", status=resp.status_code)
    return folder_id


def describe(exc):
    """The admin's view of any exception from this module: summary, then redacted detail."""
    if isinstance(exc, GraphError):
        return f"{exc.summary()}\n{exc.detail}".strip()
    return f"Unexpected error ({exc.__class__.__name__})"


__all__ = [
    "FolderNotFoundError",
    "GraphError",
    "MessageTooLargeError",
    "NotFoundError",
    "PermanentDeliveryError",
    "TokenError",
    "TransientDeliveryError",
    "check_ids",
    "clear_token_cache",
    "describe",
    "ensure_folder",
    "fetch_raw_mime",
    "get_token",
    "iter_unread_inbox_ids",
    "mark_read",
    "move_message",
    "send_raw_mime",
    "well_known_folder_id",
]
