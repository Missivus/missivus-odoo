# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import requests

from odoo.tests import BaseCase, tagged

from .. import graph_client
from ..graph_client import (
    MessageTooLargeError,
    NotFoundError,
    PermanentDeliveryError,
    TransientDeliveryError,
)
from .common import (
    CREDS,
    MAILBOX,
    GraphMock,
    folder_list,
    graph_error,
    graph_json,
    message_list,
    mime_response,
    response,
    token_ok,
)

BASE = "https://graph.microsoft.com/v1.0/users/inbox%40example.com"


def unread(page_size=50):
    return list(graph_client.iter_unread_inbox_ids(MAILBOX, page_size, **CREDS))


@tagged("post_install", "-at_install")
class TestListUnread(BaseCase):
    def test_lists_the_inbox_only_with_filter_select_top_and_no_orderby(self):
        with GraphMock(token_ok(), message_list("m1", "m2")) as mock:
            self.assertEqual(unread(25), ["m1", "m2"])
        method, url, kwargs = mock.mailbox_calls[0]
        self.assertEqual((method, url), ("GET", f"{BASE}/mailFolders/inbox/messages"))
        self.assertEqual(
            kwargs["params"], {"$filter": "isRead eq false", "$select": "id", "$top": 25}
        )
        self.assertNotIn("$orderby", kwargs["params"])

    def test_follows_next_link_as_given(self):
        link = f"{BASE}/mailFolders/inbox/messages?$skiptoken=abc"
        with GraphMock(token_ok(), message_list("m1", next_link=link), message_list("m2")) as mock:
            self.assertEqual(unread(), ["m1", "m2"])
        self.assertEqual(mock.mailbox_calls[1][1], link)
        self.assertIsNone(mock.mailbox_calls[1][2]["params"])

    def test_refuses_a_next_link_outside_graph(self):
        link = "https://elsewhere.test/steal?x=1"
        with GraphMock(token_ok(), message_list("m1", next_link=link)) as mock:
            with self.assertRaises(PermanentDeliveryError):
                unread()
        self.assertEqual(len(mock.mailbox_calls), 1)

    def test_stops_after_max_pages(self):
        link = f"{BASE}/mailFolders/inbox/messages?$skiptoken=again"
        pages = [message_list(f"m{i}", next_link=link) for i in range(graph_client.MAX_PAGES)]
        with GraphMock(token_ok(), *pages) as mock:
            self.assertEqual(len(unread()), graph_client.MAX_PAGES)
        self.assertEqual(len(mock.mailbox_calls), graph_client.MAX_PAGES)

    def test_401_refreshes_once(self):
        expired = graph_error(401, "InvalidAuthenticationToken", "expired")
        with GraphMock(token_ok(), expired, token_ok(token="tok-2"), message_list("m1")) as mock:
            self.assertEqual(unread(), ["m1"])
        self.assertEqual(len(mock.token_calls), 2)

    def test_status_mapping(self):
        for status, cls in (
            (403, PermanentDeliveryError),
            (503, TransientDeliveryError),
            (429, TransientDeliveryError),
        ):
            with self.subTest(status=status):
                with (
                    GraphMock(token_ok(), graph_error(status, "X", "y")),
                    self.assertRaises(cls) as caught,
                ):
                    unread()
                self.assertTrue(str(caught.exception).startswith("list messages failed (HTTP"))

    def test_network_error_is_transient(self):
        with (
            GraphMock(token_ok(), requests.ConnectionError("down")),
            self.assertRaises(TransientDeliveryError),
        ):
            unread()


@tagged("post_install", "-at_install")
class TestFetchRawMime(BaseCase):
    RAW = b"From: a@example.org\r\nSubject: hi\r\n\r\nbody\r\n"

    def test_returns_exact_bytes_streamed_without_redirects(self):
        with GraphMock(token_ok(), mime_response(self.RAW)) as mock:
            raw = graph_client.fetch_raw_mime(MAILBOX, "m/1", 1000, **CREDS)
        self.assertEqual(raw, self.RAW)
        method, url, kwargs = mock.mailbox_calls[0]
        self.assertEqual(url, f"{BASE}/messages/m%2F1/$value")
        self.assertTrue(kwargs["stream"])

    def test_declared_size_over_the_limit_is_refused(self):
        big = mime_response(self.RAW)
        big.headers["Content-Length"] = "5000"
        with GraphMock(token_ok(), big), self.assertRaises(MessageTooLargeError) as caught:
            graph_client.fetch_raw_mime(MAILBOX, "m1", 1000, **CREDS)
        self.assertEqual(str(caught.exception), "fetch message failed (MessageTooLarge)")

    def test_streamed_size_over_the_limit_is_refused(self):
        with (
            GraphMock(token_ok(), mime_response(b"x" * 2000)),
            self.assertRaises(MessageTooLargeError),
        ):
            graph_client.fetch_raw_mime(MAILBOX, "m1", 1000, **CREDS)

    def test_404_is_not_found_and_error_text_has_no_id(self):
        with (
            GraphMock(token_ok(), graph_error(404, "ErrorItemNotFound", "gone")),
            self.assertRaises(NotFoundError) as caught,
        ):
            graph_client.fetch_raw_mime(MAILBOX, "secret-message-id", 1000, **CREDS)
        self.assertNotIn("secret-message-id", str(caught.exception))


@tagged("post_install", "-at_install")
class TestMarkReadAndMove(BaseCase):
    def test_mark_read_patch_body(self):
        with GraphMock(token_ok(), graph_json({"id": "m1"})) as mock:
            graph_client.mark_read(MAILBOX, "m1", **CREDS)
        method, url, kwargs = mock.mailbox_calls[0]
        self.assertEqual(
            (method, url, kwargs["json"]), ("PATCH", f"{BASE}/messages/m1", {"isRead": True})
        )

    def test_move_post_body(self):
        with GraphMock(token_ok(), graph_json({"id": "m1b"}, 201)) as mock:
            graph_client.move_message(MAILBOX, "m1", "F1", **CREDS)
        method, url, kwargs = mock.mailbox_calls[0]
        self.assertEqual(
            (method, url, kwargs["json"]),
            ("POST", f"{BASE}/messages/m1/move", {"destinationId": "F1"}),
        )

    def test_move_404_is_not_found(self):
        with (
            GraphMock(token_ok(), graph_error(404, "ErrorItemNotFound", "gone")),
            self.assertRaises(NotFoundError),
        ):
            graph_client.move_message(MAILBOX, "m1", "F1", **CREDS)


@tagged("post_install", "-at_install")
class TestFolders(BaseCase):
    def test_well_known_folder_reads_the_folder_only(self):
        with GraphMock(token_ok(), graph_json({"id": "SENT"})) as mock:
            self.assertEqual(
                graph_client.well_known_folder_id(MAILBOX, "sentitems", **CREDS), "SENT"
            )
        method, url, kwargs = mock.mailbox_calls[0]
        self.assertEqual((method, url), ("GET", f"{BASE}/mailFolders/sentitems"))
        self.assertEqual(kwargs["params"], {"$select": "id"})

    def test_ensure_folder_existing_escapes_quotes(self):
        with GraphMock(token_ok(), folder_list(("F1", "O'Brien"))) as mock:
            self.assertEqual(graph_client.ensure_folder(MAILBOX, "O'Brien", **CREDS), "F1")
        self.assertEqual(mock.mailbox_calls[0][2]["params"]["$filter"], "displayName eq 'O''Brien'")

    def test_ensure_folder_creates(self):
        with GraphMock(token_ok(), folder_list(), graph_json({"id": "NEW"}, 201)) as mock:
            self.assertEqual(graph_client.ensure_folder(MAILBOX, "Done", **CREDS), "NEW")
        self.assertEqual(mock.mailbox_calls[1][2]["json"], {"displayName": "Done"})

    def test_ensure_folder_race_re_resolves(self):
        with GraphMock(
            token_ok(),
            folder_list(),
            graph_error(409, "ErrorFolderExists", "x"),
            folder_list(("F9", "Done")),
        ):
            self.assertEqual(graph_client.ensure_folder(MAILBOX, "Done", **CREDS), "F9")

    def test_ensure_folder_race_lost_and_still_missing_raises(self):
        with GraphMock(
            token_ok(), folder_list(), graph_error(409, "ErrorFolderExists", "x"), folder_list()
        ):
            with self.assertRaises(PermanentDeliveryError):
                graph_client.ensure_folder(MAILBOX, "Done", **CREDS)

    def test_folder_answer_without_id_is_an_error(self):
        with (
            GraphMock(token_ok(), response(200, {"value": "odd"})),
            self.assertRaises(PermanentDeliveryError),
        ):
            graph_client.well_known_folder_id(MAILBOX, "inbox", **CREDS)
