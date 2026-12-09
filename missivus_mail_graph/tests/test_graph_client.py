# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import requests

from odoo.tests import BaseCase, tagged

from .. import graph_client
from ..graph_client import (
    PermanentDeliveryError,
    TokenError,
    TransientDeliveryError,
)
from .common import (
    ACCEPTED,
    BODY_CANARY,
    CREDS,
    SENDER,
    GraphMock,
    graph_error,
    response,
    token_error,
    token_ok,
)

SECRET = CREDS["client_secret"]
PRIVATE = (SECRET, CREDS["tenant_id"], CREDS["client_id"], SENDER, BODY_CANARY, "tok-1")


def creds(**overrides):
    return {**CREDS, **overrides}


@tagged("post_install", "-at_install")
class TestToken(BaseCase):
    def test_token_success_is_cached(self):
        with GraphMock(token_ok()) as mock:
            self.assertEqual(graph_client.get_token(**CREDS), "tok-1")
            self.assertEqual(graph_client.get_token(**CREDS), "tok-1")
        self.assertEqual(len(mock.token_calls), 1)
        method, url, kwargs = mock.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(
            url, f"https://login.microsoftonline.com/{CREDS['tenant_id']}/oauth2/v2.0/token"
        )
        self.assertEqual(kwargs["data"]["client_secret"], SECRET)
        self.assertEqual(kwargs["data"]["scope"], "https://graph.microsoft.com/.default")

    def test_token_cache_expiry_margin(self):
        with GraphMock(token_ok(expires_in=100), token_ok(token="tok-2")) as mock:
            graph_client.get_token(**CREDS)
            # 100 s lifetime is inside the 120 s margin: the next call fetches again
            self.assertEqual(graph_client.get_token(**CREDS), "tok-2")
        self.assertEqual(len(mock.token_calls), 2)

    def test_cache_key_includes_the_secret(self):
        """Another database with the same IDs and a wrong secret never gets the cached token."""
        with GraphMock(token_ok(), token_error()) as mock:
            graph_client.get_token(**CREDS)
            with self.assertRaises(TokenError):
                graph_client.get_token(**creds(client_secret="wrong-secret-value"))
        self.assertEqual(len(mock.token_calls), 2)

    def test_force_refresh_bypasses_cache(self):
        with GraphMock(token_ok(), token_ok(token="tok-2")):
            graph_client.get_token(**CREDS)
            self.assertEqual(graph_client.get_token(**CREDS, force_refresh=True), "tok-2")

    def test_token_failure_is_safe_text_with_codes_and_redacted_detail(self):
        with GraphMock(token_error(secret_echo=True)), self.assertRaises(TokenError) as caught:
            graph_client.get_token(**CREDS)
        exc = caught.exception
        self.assertEqual(str(exc), "token request failed (HTTP 401; invalid_client; AADSTS7000215)")
        self.assertEqual(
            (exc.status, exc.code, exc.aadsts), (401, "invalid_client", "AADSTS7000215")
        )
        for private in PRIVATE[1:]:
            self.assertNotIn(private, str(exc))
        self.assertNotIn(SECRET, exc.detail)
        self.assertIn("***redacted***", exc.detail)
        self.assertIn(BODY_CANARY, exc.detail)  # the admin's test shows the detail
        self.assertIn("error?code=7000215", exc.detail)
        self.assertIsNone(exc.__context__)

    def test_codes_are_quoted_only_when_they_look_like_codes(self):
        body = {"error": "invalid client 11111111-1111-1111-1111-111111111111"}
        with GraphMock(response(400, body)), self.assertRaises(TokenError) as caught:
            graph_client.get_token(**CREDS)
        self.assertEqual(str(caught.exception), "token request failed (HTTP 400)")

    def test_malformed_token_is_rejected_and_never_echoed(self):
        bad = response(200, {"access_token": "bad token\r\nX-Injected: 1", "expires_in": 3600})
        with GraphMock(bad), self.assertRaises(TokenError) as caught:
            graph_client.get_token(**CREDS)
        self.assertNotIn("X-Injected", str(caught.exception) + caught.exception.detail)

    def test_garbage_expires_in_is_a_clean_failure(self):
        bad = response(200, {"access_token": "tok-1", "expires_in": f"x{BODY_CANARY}"})
        with GraphMock(bad), self.assertRaises(TokenError) as caught:
            graph_client.get_token(**CREDS)
        self.assertNotIn(BODY_CANARY, str(caught.exception) + caught.exception.detail)

    def test_network_error_is_transient_and_its_text_has_no_url(self):
        url_error = requests.ConnectionError(
            f"HTTPSConnectionPool(host='login.microsoftonline.com', port=443): Max retries "
            f"exceeded with url: /{CREDS['tenant_id']}/oauth2/v2.0/token"
        )
        with GraphMock(url_error), self.assertRaises(TransientDeliveryError) as caught:
            graph_client.get_token(**CREDS)
        self.assertEqual(str(caught.exception), "token request failed")
        self.assertIn("ConnectionError", caught.exception.detail)
        self.assertIsNone(caught.exception.__context__)

    def test_5xx_and_429_are_transient(self):
        for status in (429, 500, 503):
            with self.subTest(status=status):
                with GraphMock(response(status)), self.assertRaises(TransientDeliveryError):
                    graph_client.get_token(**CREDS)

    def test_redirects_are_failures(self):
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                redirect = response(status, headers={"Location": "https://elsewhere.test/token"})
                with GraphMock(redirect) as mock, self.assertRaises(TokenError) as caught:
                    graph_client.get_token(**CREDS)
                self.assertEqual(len(mock.calls), 1)  # nothing was sent to the new place
                self.assertEqual(caught.exception.status, status)
                self.assertIn("Redirect refused", caught.exception.detail)

    def test_ids_are_validated_before_any_request(self):
        for tenant, client in (
            ("../evil", CREDS["client_id"]),
            ("x/y", CREDS["client_id"]),
            (CREDS["tenant_id"], "not-a-guid"),
            ("", CREDS["client_id"]),
        ):
            with self.subTest(tenant=tenant, client=client):
                with GraphMock() as mock, self.assertRaises(TokenError):
                    graph_client.get_token(tenant, client, SECRET)
                self.assertEqual(mock.calls, [])

    def test_domain_tenant_is_accepted(self):
        with GraphMock(token_ok()) as mock:
            graph_client.get_token("contoso.onmicrosoft.com", CREDS["client_id"], SECRET)
        self.assertIn("/contoso.onmicrosoft.com/oauth2/", mock.calls[0][1])

    def test_missing_secret_never_reaches_microsoft(self):
        with GraphMock() as mock, self.assertRaises(TokenError):
            graph_client.get_token(CREDS["tenant_id"], CREDS["client_id"], "")
        self.assertEqual(mock.calls, [])


@tagged("post_install", "-at_install")
class TestSendRawMime(BaseCase):
    RAW = b"From: noreply@example.com\r\nTo: a@example.org\r\nSubject: x\r\n\r\nbody"

    def _send(self):
        graph_client.send_raw_mime(SENDER, self.RAW, **CREDS)

    def test_send_success(self):
        with GraphMock(token_ok(), ACCEPTED) as mock:
            self._send()
        method, url, kwargs = mock.send_calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(
            url, "https://graph.microsoft.com/v1.0/users/noreply%40example.com/sendMail"
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok-1")
        self.assertEqual(kwargs["headers"]["Content-Type"], "text/plain")

    def test_401_refreshes_token_once_then_succeeds(self):
        with GraphMock(
            token_ok(),
            graph_error(401, "InvalidAuthenticationToken", "x"),
            token_ok(token="tok-2"),
            ACCEPTED,
        ) as mock:
            self._send()
        self.assertEqual(len(mock.token_calls), 2)
        self.assertEqual(mock.send_calls[1][2]["headers"]["Authorization"], "Bearer tok-2")

    def test_second_401_is_permanent(self):
        unauthorized = graph_error(401, "InvalidAuthenticationToken", "x")
        with GraphMock(token_ok(), unauthorized, token_ok(), unauthorized):
            with self.assertRaises(PermanentDeliveryError) as caught:
                self._send()
        self.assertEqual(
            str(caught.exception), "sendMail failed (HTTP 401; InvalidAuthenticationToken)"
        )

    def test_permanent_statuses(self):
        for status, code in (
            (400, "ErrorInvalidRecipients"),
            (403, "ErrorAccessDenied"),
            (404, "ErrorInvalidUser"),
        ):
            with self.subTest(status=status):
                with GraphMock(token_ok(), graph_error(status, code, f"{BODY_CANARY} {SENDER}")):
                    with self.assertRaises(PermanentDeliveryError) as caught:
                        self._send()
                text = str(caught.exception)
                self.assertEqual(text, f"sendMail failed (HTTP {status}; {code})")
                self.assertIn(BODY_CANARY, caught.exception.detail)

    def test_429_is_transient_with_clamped_retry_after(self):
        for header, expected in (("120", 120), ("999999999", 3600), ("soon", None)):
            with self.subTest(header=header):
                throttled = graph_error(429, "TooManyRequests", "slow", {"Retry-After": header})
                with (
                    GraphMock(token_ok(), throttled),
                    self.assertRaises(TransientDeliveryError) as caught,
                ):
                    self._send()
                self.assertEqual(caught.exception.retry_after, expected)

    def test_html_5xx_body_stays_in_detail(self):
        page = response(502, raw=f"<html><h1>{BODY_CANARY}</h1></html>".encode())
        with GraphMock(token_ok(), page), self.assertRaises(TransientDeliveryError) as caught:
            self._send()
        self.assertEqual(str(caught.exception), "sendMail failed (HTTP 502)")

    def test_timeout_is_transient(self):
        with (
            GraphMock(token_ok(), requests.Timeout("read timed out")),
            self.assertRaises(TransientDeliveryError),
        ):
            self._send()

    def test_redirect_on_send_is_permanent_and_followed_nowhere(self):
        redirect = response(307, headers={"Location": "https://elsewhere.test/send"})
        with (
            GraphMock(token_ok(), redirect) as mock,
            self.assertRaises(PermanentDeliveryError) as caught,
        ):
            self._send()
        self.assertEqual(len(mock.send_calls), 1)
        self.assertEqual(str(caught.exception), "sendMail failed (HTTP 307)")

    def test_oversized_payload_is_permanent_and_never_posted(self):
        big = b"x" * (graph_client.MAX_PAYLOAD_BYTES)
        with GraphMock() as mock, self.assertRaises(PermanentDeliveryError) as caught:
            graph_client.send_raw_mime(SENDER, big, **CREDS)
        self.assertEqual(mock.calls, [])
        self.assertEqual(str(caught.exception), "sendMail failed (MessageTooLarge)")

    def test_error_detail_never_contains_token(self):
        token = "eyJ0eXAiOiJKV1QiLCJub25jZSI6InRlc3QifQ-plain-token-value"
        echo = graph_error(
            403, "ErrorAccessDenied", f"Authorization: Bearer {token} and {token} again"
        )
        with (
            GraphMock(token_ok(token=token), echo),
            self.assertRaises(PermanentDeliveryError) as caught,
        ):
            self._send()
        self.assertNotIn(token, caught.exception.detail)

    def test_describe(self):
        error = PermanentDeliveryError("sendMail", status=403, code="ErrorAccessDenied", detail="d")
        self.assertEqual(
            graph_client.describe(error), "sendMail failed (HTTP 403; ErrorAccessDenied)\nd"
        )
        self.assertEqual(
            graph_client.describe(ValueError("private")), "Unexpected error (ValueError)"
        )

    def test_cache_key_holds_a_hash_not_the_secret(self):
        key = graph_client._cache_key(CREDS["tenant_id"], CREDS["client_id"], SECRET)
        self.assertNotIn(SECRET, repr(key))
