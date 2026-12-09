# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import base64
import io
import logging
import re
import zipfile
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from .. import graph_client
from .common import (
    BODY_CANARY,
    CREDS,
    LOGGER,
    MAILBOX,
    QUARANTINE_ID,
    SERIES,
    GraphMock,
    create_graph_fetch_server,
    folder_list,
    graph_error,
    graph_json,
    message_list,
    mime_response,
    test_cursor,
    token_error,
    token_ok,
)

BASE = "https://graph.microsoft.com/v1.0/users/inbox%40example.com"
LIST = f"{BASE}/mailFolders/inbox/messages"
RAW1 = (
    b"From: a@example.org\r\nTo: inbox@example.com\r\nSubject: one\r\nMessage-Id: <1@x>\r\n"
    b"\r\nbody one SECRET-BODY-1\r\n"
)
RAW2 = (
    b"From: b@example.org\r\nTo: inbox@example.com\r\nSubject: two\r\nMessage-Id: <2@x>\r\n"
    b"\r\nbody two SECRET-BODY-2\r\n"
)
QUARANTINE_LINE = re.compile(
    r"Missivus: message quarantined \(reference: [0-9a-f]{8}; reason: (.+)\)$"
)


def ok():
    return graph_json({"id": "x"})


def quarantine_created():
    """Quarantine folder looked up (absent), created, then the message moved into it."""
    return [
        folder_list(),
        graph_json({"id": QUARANTINE_ID}, status=201),
        graph_json({"id": "q"}, 201),
    ]


def mime(headers, body=b"hello\r\n"):
    head = "".join(f"{k}: {v}\r\n" for k, v in headers.items()).encode()
    return head + b"\r\n" + body


@tagged("post_install", "-at_install")
class TestFetchServerConfig(TransactionCase):
    def test_selection_value_exists(self):
        selection = dict(self.env["fetchmail.server"]._fields["server_type"].selection)
        self.assertEqual(selection["missivus_graph"], "Missivus — Microsoft Graph")

    def test_defaults(self):
        server = create_graph_fetch_server(self.env)
        self.assertEqual(server.missivus_post_process, "mark_read")
        self.assertEqual(server.missivus_batch_cap, 50)
        self.assertEqual(server.missivus_max_message_mb, 40)
        self.assertTrue(server.missivus_spoof_check)
        self.assertEqual(server.missivus_quarantine_count, 0)
        self.assertEqual(server.state, "draft")
        self.assertNotIn("missivus_folder", server._fields)  # the Inbox only

    def test_validation(self):
        for vals in (
            {"missivus_sender": "inbox"},
            {"missivus_batch_cap": 0},
            {"missivus_max_message_mb": 0},
            {"missivus_max_message_mb": 151},
            {"missivus_post_process": "move"},
            {"missivus_client_id": "nope"},
        ):
            with self.subTest(vals=vals), self.assertRaises(ValidationError):
                create_graph_fetch_server(self.env, **vals)

    def test_imap_server_untouched_by_constraints(self):
        server = self.env["fetchmail.server"].create(
            {"name": "imap", "server_type": "imap", "missivus_batch_cap": 0}
        )
        self.assertTrue(server.id)


@tagged("post_install", "-at_install")
class TestConfirmButton(TransactionCase):
    def setUp(self):
        super().setUp()
        self.server = create_graph_fetch_server(self.env)
        self.admin = new_test_user(self.env, "msv_admin", groups="base.group_system")

    def test_success_opens_the_inbox_and_confirms(self):
        with GraphMock(token_ok(), graph_json({"id": "INBOX"})) as mock:
            action = self.server.with_user(self.admin).button_confirm_login()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(self.server.state, "done")
        self.assertEqual(mock.mailbox_calls[0][1], f"{BASE}/mailFolders/inbox")

    def test_failure_shows_detail_and_stays_draft(self):
        with GraphMock(token_error(secret_echo=True)), mute_logger(LOGGER):
            action = self.server.with_user(self.admin).button_confirm_login()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertIn("AADSTS7000215", action["params"]["message"])
        self.assertNotIn(CREDS["client_secret"], action["params"]["message"])
        self.assertEqual(self.server.state, "draft")

    def test_missing_secret_is_reported_without_a_request(self):
        server = create_graph_fetch_server(self.env, missivus_client_secret_input=False)
        with GraphMock() as mock, mute_logger(LOGGER):
            action = server.with_user(self.admin).button_confirm_login()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertIn("No client secret", action["params"]["message"])
        self.assertEqual(mock.calls, [])

    def test_non_admin_is_refused_in_the_method(self):
        user = new_test_user(self.env, "msv_user", groups="base.group_user")
        with GraphMock() as mock, self.assertRaises(AccessError):
            self.server.with_user(user).sudo().button_confirm_login()
        self.assertEqual(mock.calls, [])


@tagged("post_install", "-at_install")
class TestFetchLoop(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env["fetchmail.server"].search([]).action_archive()
        self.server = create_graph_fetch_server(self.env, state="done")
        self.processed = []

        def message_process(obj, model, message, **kw):
            self.processed.append((model, message, kw))
            return 1

        patcher = patch.object(
            self.registry["mail.thread"],
            "message_process",
            side_effect=message_process,
            autospec=True,
        )
        self.process = patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, *script, batch_limit=50):
        with test_cursor(self) as cr, GraphMock(*script) as mock:
            server = self.server.with_env(self.server.env(cr=cr))
            if SERIES >= 19:
                exc = server._fetch_mail(batch_limit=batch_limit)
            else:
                exc = server._missivus_fetch_server(batch_limit)
            server.invalidate_recordset()
            state = {
                "error_message": server.error_message
                if "error_message" in server._fields
                else None,
                "quarantined": server.missivus_quarantine_count,
            }
        return exc, mock, state

    def _rows(self):
        self.env.cr.execute(
            "SELECT graph_id, attempts, processed FROM missivus_inbound_message "
            "WHERE server_id = %s ORDER BY graph_id",
            [self.server.id],
        )
        return self.env.cr.fetchall()

    def _seed(self, graph_id, attempts, processed=False):
        self.env.cr.execute(
            "INSERT INTO missivus_inbound_message (server_id, graph_id, attempts, processed) "
            "VALUES (%s, %s, %s, %s)",
            [self.server.id, graph_id, attempts, processed],
        )

    @staticmethod
    def _calls(mock, method, fragment):
        return [c for c in mock.mailbox_calls if c[0] == method and fragment in c[1]]

    def _only_inbox_touched(self, mock, *ids):
        allowed = {LIST} | {f"{BASE}/messages/{i}" for i in ids}
        allowed |= {f"{BASE}/messages/{i}/$value" for i in ids}
        allowed |= {f"{BASE}/messages/{i}/move" for i in ids}
        allowed |= {f"{BASE}/mailFolders"}  # quarantine / target lookup by name
        for method, url, _kwargs in mock.mailbox_calls:
            self.assertIn(url.split("?")[0], allowed, f"{method} {url}")
            self.assertNotIn("sentitems", url.lower())

    def test_happy_fetch_marks_read_with_exact_bytes(self):
        exc, mock, state = self._run(token_ok(), message_list("m1"), mime_response(RAW1), ok())
        self.assertIsNone(exc)
        model, message, kw = self.processed[0]
        self.assertEqual(message, RAW1)
        self.assertFalse(kw["save_original"])
        patches = self._calls(mock, "PATCH", "/messages/m1")
        self.assertEqual(patches[0][2]["json"], {"isRead": True})
        self.assertEqual(mock.mailbox_calls[0][1], LIST)
        self._only_inbox_touched(mock, "m1")
        self.assertFalse(state["error_message"])
        self.assertEqual(self._rows(), [])

    def test_native_context_and_object_id_forwarded(self):
        model = self.env["ir.model"]._get("res.partner")
        self.server.write({"object_id": model.id, "original": True, "attach": False})
        self._run(token_ok(), message_list("m1"), mime_response(RAW1), ok())
        model_name, _message, kw = self.processed[0]
        self.assertEqual(model_name, "res.partner")
        self.assertTrue(kw["save_original"])
        self.assertTrue(kw["strip_attachments"])
        obj = self.process.call_args.args[0]
        self.assertEqual(obj.env.context.get("default_fetchmail_server_id"), self.server.id)

    def test_move_mode_checks_the_target_is_not_a_system_folder(self):
        self.server.write({"missivus_post_process": "move", "missivus_move_folder": "Processed"})
        wk = [graph_json({"id": f"WK-{n}"}) for n in graph_client.PROTECTED_FOLDERS]
        exc, mock, _ = self._run(
            token_ok(),
            folder_list(("p1", "Processed")),
            *wk,
            message_list("m1"),
            mime_response(RAW1),
            graph_json({"id": "m1-moved"}, status=201),
        )
        self.assertIsNone(exc)
        moves = self._calls(mock, "POST", "/messages/m1/move")
        self.assertEqual(moves[0][2]["json"], {"destinationId": "p1"})
        self.assertEqual(self._calls(mock, "PATCH", "/messages"), [])
        reads = [c[1] for c in mock.mailbox_calls if "/mailFolders/" in c[1] and c[0] == "GET"]
        self.assertTrue(all(not url.endswith("/messages") or url == LIST for url in reads))

    @mute_logger(LOGGER)
    def test_move_into_sent_items_is_refused(self):
        self.server.write({"missivus_post_process": "move", "missivus_move_folder": "Sent Items"})
        exc, mock, _ = self._run(
            token_ok(),
            folder_list(("SENT", "Sent Items")),
            graph_json({"id": "INBOX"}),
            graph_json({"id": "SENT"}),
        )
        self.assertIsInstance(exc, UserError)
        self.assertEqual(self.processed, [])
        self.assertEqual(self._calls(mock, "GET", "/messages"), [])

    def test_batch_cap_top_and_stop(self):
        self.server.missivus_batch_cap = 2
        exc, mock, _ = self._run(
            token_ok(),
            message_list("m1", "m2", "m3"),
            mime_response(RAW1),
            ok(),
            mime_response(RAW2),
            ok(),
        )
        self.assertIsNone(exc)
        self.assertEqual(mock.mailbox_calls[0][2]["params"]["$top"], 2)
        self.assertEqual(len(self.processed), 2)

    def test_follows_pages(self):
        link = f"{LIST}?$skiptoken=p2"
        exc, mock, _ = self._run(
            token_ok(),
            message_list("m1", next_link=link),
            mime_response(RAW1),
            ok(),
            message_list("m2"),
            mime_response(RAW2),
            ok(),
        )
        self.assertIsNone(exc)
        self.assertEqual(len(self.processed), 2)

    def test_transient_error_aborts_with_a_generic_error(self):
        with self.assertLogs(LOGGER, level=logging.INFO) as logs:
            exc, mock, state = self._run(
                token_ok(),
                message_list("m1", "m2"),
                mime_response(RAW1),
                ok(),
                graph_error(503, "ServiceUnavailable", BODY_CANARY),
            )
        self.assertIsInstance(exc, UserError)
        text = str(exc.args[0])
        reference = re.search(r"\(reference: ([0-9a-f]{8})\)", text).group(1)
        self.assertTrue(text.startswith("Fetching email failed."))
        if SERIES >= 19:
            self.assertEqual(state["error_message"], text)
        lines = [line for line in logs.output if reference in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("Missivus: fetching over Microsoft Graph failed", lines[0])
        self.assertIn("HTTP 503; ServiceUnavailable): fetch message", lines[0])
        self.assertNotIn(BODY_CANARY, "\n".join(logs.output))
        self.assertIsNone(exc.__context__)

    def test_processing_failure_quarantines_counts_and_continues(self):
        self.process.side_effect = [ValueError("boom SECRET-BODY-1"), 1]
        with self.assertLogs(LOGGER, level=logging.INFO) as logs:
            exc, mock, state = self._run(
                token_ok(),
                message_list("m1", "m2"),
                mime_response(RAW1),
                *quarantine_created(),
                mime_response(RAW2),
                ok(),
            )
        self.assertIsNone(exc)
        moves = self._calls(mock, "POST", "/messages/m1/move")
        self.assertEqual(moves[0][2]["json"], {"destinationId": QUARANTINE_ID})
        self.assertEqual(self._calls(mock, "PATCH", "/messages/m1"), [])
        self.assertEqual(state["quarantined"], 1)
        quarantined = [m for line in logs.output if (m := QUARANTINE_LINE.search(line))]
        self.assertEqual([m.group(1) for m in quarantined], ["import failed (ValueError)"])
        text = "\n".join(logs.output)
        for private in ("SECRET-BODY-1", MAILBOX, "a@example.org", "m1", CREDS["client_secret"]):
            self.assertNotIn(private, text)
        self.assertEqual(self._rows(), [])

    def test_quarantine_failure_is_logged_and_the_run_goes_on(self):
        self.process.side_effect = [ValueError("boom"), 1]
        with self.assertLogs(LOGGER, level=logging.INFO) as logs:
            exc, mock, state = self._run(
                token_ok(),
                message_list("m1", "m2"),
                mime_response(RAW1),
                folder_list(("q1", "Missivus Quarantine")),
                graph_error(403, "ErrorAccessDenied", "denied"),
                mime_response(RAW2),
                ok(),
            )
        self.assertIsNone(exc)
        self.assertEqual(state["quarantined"], 0)
        self.assertEqual(len(self._calls(mock, "PATCH", "/messages/m2")), 1)
        self.assertIn(
            "quarantining a message (import failed (ValueError)) over Microsoft Graph failed",
            "\n".join(logs.output),
        )
        self.assertEqual(self._rows(), [("m1", 1, False)])

    def test_404_between_list_and_fetch_is_skipped(self):
        exc, _mock, _ = self._run(
            token_ok(),
            message_list("m1", "m2"),
            graph_error(404, "ErrorItemNotFound", "gone"),
            mime_response(RAW2),
            ok(),
        )
        self.assertIsNone(exc)
        self.assertEqual([p[1] for p in self.processed], [RAW2])
        self.assertEqual(self._rows(), [])

    @mute_logger(LOGGER)
    def test_a_message_that_killed_the_worker_is_quarantined_unread(self):
        self._seed("m1", 3)  # three runs started it and never finished
        exc, mock, state = self._run(token_ok(), message_list("m1"), *quarantine_created())
        self.assertIsNone(exc)
        self.assertEqual(self.processed, [])
        self.assertEqual(self._calls(mock, "GET", "$value"), [])
        self.assertEqual(state["quarantined"], 1)

    def test_an_imported_message_is_never_imported_again(self):
        self._seed("m1", 1, processed=True)  # imported, then the run died before "mark read"
        exc, mock, _ = self._run(token_ok(), message_list("m1"), ok())
        self.assertIsNone(exc)
        self.assertEqual(self.processed, [])
        self.assertEqual(len(self._calls(mock, "PATCH", "/messages/m1")), 1)
        self.assertEqual(self._rows(), [])

    @mute_logger(LOGGER)
    def test_no_duplicate_without_message_id_when_mark_read_fails(self):
        raw = b"From: a@example.org\r\nSubject: no id\r\n\r\nbody\r\n"
        exc, _mock, _ = self._run(
            token_ok(), message_list("m1"), mime_response(raw), graph_error(503, "Busy", "later")
        )
        self.assertIsInstance(exc, UserError)
        self.assertEqual(self._rows(), [("m1", 1, True)])
        exc, _mock, _ = self._run(token_ok(), message_list("m1"), ok())
        self.assertIsNone(exc)
        self.assertEqual(len(self.processed), 1)

    def test_back_off_skips_a_stuck_message_without_using_the_cap(self):
        self.server.missivus_batch_cap = 1
        self._seed("m1", 10)
        exc, mock, _ = self._run(token_ok(), message_list("m1", "m2"), mime_response(RAW2), ok())
        self.assertIsNone(exc)
        self.assertEqual([p[1] for p in self.processed], [RAW2])
        self.assertEqual(self._calls(mock, "POST", "/move"), [])

    def _quarantined_for(self, raw, *, reason):
        with self.assertLogs(LOGGER, level=logging.INFO) as logs:
            exc, _mock, state = self._run(
                token_ok(), message_list("m1"), mime_response(raw), *quarantine_created()
            )
        self.assertIsNone(exc)
        self.assertEqual(self.processed, [])
        self.assertEqual(state["quarantined"], 1)
        reasons = [m.group(1) for line in logs.output if (m := QUARANTINE_LINE.search(line))]
        self.assertEqual(reasons, [reason])

    def test_too_large_by_declared_size(self):
        self.server.missivus_max_message_mb = 1
        big = mime_response(RAW1)
        big.headers["Content-Length"] = str(2 * 1024 * 1024)
        with self.assertLogs(LOGGER, level=logging.INFO) as logs:
            self._run(token_ok(), message_list("m1"), big, *quarantine_created())
        self.assertEqual(self.processed, [])
        self.assertIn("reason: too large", "\n".join(logs.output))

    def test_attachment_flood(self):
        parts = b"".join(b"--b\r\nContent-Type: text/plain\r\n\r\nx\r\n" for _ in range(600))
        raw = mime(
            {"From": "a@example.org", "Content-Type": 'multipart/mixed; boundary="b"'},
            parts + b"--b--\r\n",
        )
        self._quarantined_for(raw, reason="too many MIME parts")

    def test_deep_nesting(self):
        body = b"x"
        for level in range(60):
            body = (
                f'Content-Type: multipart/mixed; boundary="b{level}"\r\n\r\n--b{level}\r\n'.encode()
                + body
                + f"\r\n--b{level}--\r\n".encode()
            )
        raw = b"From: a@example.org\r\n" + body
        self._quarantined_for(raw, reason="MIME nested too deep")

    def test_archive_whose_mimetype_member_inflates(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", b"a" * 100_000)
        attachment = base64.encodebytes(buffer.getvalue())
        raw = mime(
            {"From": "a@example.org", "Content-Type": 'multipart/mixed; boundary="b"'},
            b"--b\r\nContent-Type: application/octet-stream\r\n"
            b"Content-Transfer-Encoding: base64\r\n"
            b'Content-Disposition: attachment; filename="x.odt"\r\n\r\n'
            + attachment
            + b"--b--\r\n",
        )
        self._quarantined_for(raw, reason="archive with an oversized mimetype member")

    def _spoof(self, sender, *results):
        headers = {"From": sender, "Subject": "Pay this", "Message-Id": "<s@x>"}
        results = b"".join(f"Authentication-Results: {r}\r\n".encode() for r in results)
        return results + mime(headers)

    def test_spoofed_colleague_is_quarantined(self):
        new_test_user(self.env, "colleague", email="ceo@example.com")
        raw = self._spoof(
            "CEO <ceo@example.com>",
            "spf=fail smtp.mailfrom=evil.test; dmarc=fail action=none header.from=example.com;"
            "compauth=fail reason=000",
        )
        self._quarantined_for(raw, reason="internal sender failed authentication")

    def test_a_forged_pass_does_not_hide_exchanges_fail(self):
        new_test_user(self.env, "colleague", email="ceo@example.com")
        raw = self._spoof(
            "ceo@example.com",
            "spf=pass; dmarc=pass; compauth=pass reason=100",  # added by the sender
            "spf=fail; dmarc=fail; compauth=fail reason=601",  # added by Exchange
        )
        self._quarantined_for(raw, reason="internal sender failed authentication")

    def test_dmarc_fail_without_composite_pass(self):
        new_test_user(self.env, "colleague", email="ceo@example.com")
        raw = self._spoof(
            "ceo@example.com", "spf=none; dmarc=fail action=quarantine header.from=example.com"
        )
        self._quarantined_for(raw, reason="internal sender failed authentication")

    def test_not_spoofed(self):
        new_test_user(self.env, "colleague", email="ceo@example.com")
        cases = (
            ("ceo@example.com", "spf=pass; dmarc=fail; compauth=softpass reason=201"),
            ("ceo@example.com", "spf=pass; dmarc=pass; compauth=pass reason=100"),
            ("stranger@outside.test", "dmarc=fail; compauth=fail reason=000"),  # not a colleague
        )
        for sender, result in cases:
            with self.subTest(sender=sender, result=result):
                self.processed.clear()
                self._run(
                    token_ok(), message_list("m1"), mime_response(self._spoof(sender, result)), ok()
                )
                self.assertEqual(len(self.processed), 1)

    def test_spoof_check_can_be_turned_off(self):
        new_test_user(self.env, "colleague", email="ceo@example.com")
        self.server.missivus_spoof_check = False
        raw = self._spoof("ceo@example.com", "dmarc=fail; compauth=fail reason=000")
        self._run(token_ok(), message_list("m1"), mime_response(raw), ok())
        self.assertEqual(len(self.processed), 1)

    def test_imap_server_still_uses_native_loop(self):
        if SERIES < 19:
            self.skipTest("Odoo 18's IMAP loop is fetch_mail, untouched by construction")
        imap = self.env["fetchmail.server"].create(
            {"name": "imap", "server_type": "imap", "state": "done"}
        )
        with (
            patch.object(
                self.registry["fetchmail.server"], "_connect__", side_effect=OSError("no net")
            ),
            mute_logger("odoo.addons.mail.models.fetchmail"),
            test_cursor(self) as cr,
            GraphMock() as mock,
        ):
            exc = imap.with_env(imap.env(cr=cr))._fetch_mail()
        self.assertIsInstance(exc, OSError)
        self.assertEqual(mock.calls, [])

    def test_no_body_secret_token_or_address_in_any_log(self):
        self.process.side_effect = [ValueError("boom SECRET-BODY-1"), 1]
        with self.assertLogs("odoo.addons.missivus_mail_graph", level=logging.DEBUG) as logs:
            _, _mock, state = self._run(
                token_ok(token="tok-1"),
                message_list("m1", "m2", "m3"),
                mime_response(RAW1),
                *quarantine_created()[:2],
                graph_error(403, "ErrorAccessDenied", f"{MAILBOX} {BODY_CANARY}"),
                graph_error(404, "ErrorItemNotFound", "gone"),
                mime_response(RAW2),
                graph_error(400, "ErrorInvalidRequest", BODY_CANARY),
            )
        text = "\n".join(logs.output) + (state["error_message"] or "")
        self.assertIn("ErrorAccessDenied", text)
        for forbidden in (
            "SECRET-BODY-1",
            "SECRET-BODY-2",
            CREDS["client_secret"],
            "tok-1",
            MAILBOX,
            BODY_CANARY,
            "m1",
            "m3",
        ):
            self.assertNotIn(forbidden, text)


@tagged("post_install", "-at_install")
class TestInboundFixtures(TransactionCase):
    """Crafted MIME through the real loop and Odoo's real message_process."""

    def setUp(self):
        super().setUp()
        self.env["fetchmail.server"].search([]).action_archive()
        model = self.env["ir.model"]._get("res.partner")
        self.server = create_graph_fetch_server(self.env, state="done", object_id=model.id)

    def _import(self, raw):
        with (
            test_cursor(self) as cr,
            GraphMock(token_ok(), message_list("m1"), mime_response(raw), ok()),
        ):
            server = self.server.with_env(self.server.env(cr=cr))
            if SERIES >= 19:
                exc = server._fetch_mail()
            else:
                exc = server._missivus_fetch_server(50)
        self.assertIsNone(exc)
        return self.env["mail.message"].search([("message_id", "=", "<fixture@outside.test>")])

    def test_html_and_svg_are_neutralised(self):
        svg = base64.encodebytes(b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(3)"/>')
        page = base64.encodebytes(b"<html><script>alert(4)</script></html>")
        raw = mime(
            {
                "From": "Visitor <visitor@outside.test>",
                "Subject": "Fixture",
                "Message-Id": "<fixture@outside.test>",
                "Content-Type": 'multipart/mixed; boundary="b"',
            },
            b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>Hi<script>alert(1)</script>"
            b'<img src="x" onerror="alert(2)"></p>\r\n'
            b"--b\r\nContent-Type: image/svg+xml\r\nContent-Transfer-Encoding: base64\r\n"
            b'Content-Disposition: attachment; filename="a.svg"\r\n\r\n'
            + svg
            + b"--b\r\nContent-Type: text/html\r\nContent-Transfer-Encoding: base64\r\n"
            b'Content-Disposition: attachment; filename="b.html"\r\n\r\n' + page + b"--b--\r\n",
        )
        message = self._import(raw)
        self.assertEqual(len(message), 1)
        body = str(message.body)
        self.assertNotIn("<script", body)
        self.assertNotIn("onerror", body)
        mimetypes = dict((a.name, a.mimetype) for a in message.attachment_ids)
        self.assertEqual(mimetypes.get("a.svg"), "text/plain")
        self.assertEqual(mimetypes.get("b.html"), "text/plain")

    def test_x_odoo_headers_do_not_steer_routing(self):
        raw = mime(
            {
                "From": "visitor@outside.test",
                "Subject": "Steer me",
                "Message-Id": "<fixture@outside.test>",
                "X-Odoo-Objects": "res.users-2",
                "X-Odoo-Message-Id": "<1@admin>",
            }
        )
        message = self._import(raw)
        self.assertEqual(message.model, "res.partner")
        self.assertNotEqual((message.model, message.res_id), ("res.users", 2))

    def test_malformed_mime_never_crashes_the_run(self):
        """Imported as junk or quarantined: either way the run ends cleanly."""
        script = (
            token_ok(),
            message_list("m1"),
            mime_response(b"\xff\xfe\x00 not mime \x00"),
            ok(),
            graph_json({"id": QUARANTINE_ID}, 201),
            graph_json({"id": "q"}, 201),
        )
        with (
            test_cursor(self) as cr,
            mute_logger(LOGGER, "odoo.addons.mail.models.mail_thread"),
            GraphMock(*script),
        ):
            server = self.server.with_env(self.server.env(cr=cr))
            exc = server._fetch_mail() if SERIES >= 19 else server._missivus_fetch_server(50)
        self.assertIsNone(exc)
