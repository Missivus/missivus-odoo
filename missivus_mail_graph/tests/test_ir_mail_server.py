# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import base64
import email.policy
import logging
import re
import traceback
from email.parser import BytesParser
from unittest.mock import patch

from odoo.addons.base.models.ir_mail_server import MailDeliveryException
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from ..models.ir_mail_server import GRAPH_MAX_EMAIL_MB, MissivusGraphSession, pending_transient
from .common import (
    ACCEPTED,
    BODY_CANARY,
    CREDS,
    LOGGER,
    SENDER,
    SERIES,
    GraphMock,
    build_email,
    create_graph_server,
    disable_send_patch,
    graph_error,
    token_error,
    token_ok,
)

PDF = b"%PDF-1.4 fake"
PNG = b"\x89PNG\r\n\x1a\n fake"
PUBLIC = re.compile(
    r"^The email could not be sent\. An administrator can find the details in the Odoo server "
    r"log \(reference: ([0-9a-f]{8})\)\.$"
)
PRIVATE = (CREDS["client_secret"], CREDS["tenant_id"], CREDS["client_id"], SENDER, BODY_CANARY)


def log_line(reference, output):
    return [line for line in output if f"(reference: {reference}" in line]


@tagged("post_install", "-at_install")
class TestMailServerConfig(TransactionCase):
    def test_selection_value_exists(self):
        selection = dict(self.env["ir.mail_server"]._fields["smtp_authentication"].selection)
        self.assertEqual(selection["missivus_graph"], "Missivus — Microsoft Graph")

    def test_from_filter_set_on_create_and_follows_sender(self):
        server = create_graph_server(self.env)
        self.assertEqual(server.from_filter, SENDER)
        server.missivus_sender = "other@example.com"
        self.assertEqual(server.from_filter, "other@example.com")
        server.from_filter = "x@example.com"
        self.assertEqual(server.from_filter, "other@example.com")

    def test_smtp_server_untouched(self):
        server = self.env["ir.mail_server"].create(
            {"name": "smtp", "smtp_host": "localhost", "from_filter": "a@example.com"}
        )
        self.assertEqual(server.from_filter, "a@example.com")

    def test_required_fields_and_shapes(self):
        for field, value in (
            ("missivus_sender", "noreply"),
            ("missivus_tenant_id", False),
            ("missivus_tenant_id", "../evil"),
            ("missivus_client_id", "not-a-guid"),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                create_graph_server(self.env, **{field: value})

    def test_domain_tenant_is_accepted(self):
        server = create_graph_server(self.env, missivus_tenant_id="contoso.onmicrosoft.com")
        self.assertTrue(server.id)


@tagged("post_install", "-at_install")
class TestWriteOnlySecret(TransactionCase):
    def setUp(self):
        super().setUp()
        self.server = create_graph_server(self.env)
        self.admin = new_test_user(self.env, "msv_admin", groups="base.group_system")

    def test_stored_through_the_input_field(self):
        self.assertEqual(self.server.sudo().missivus_client_secret, CREDS["client_secret"])
        self.assertTrue(self.server.missivus_client_secret_set)
        self.assertFalse(self.server.missivus_client_secret_input)

    def test_empty_input_keeps_the_secret(self):
        self.server.write({"missivus_client_secret_input": False, "name": "renamed"})
        self.assertEqual(self.server.sudo().missivus_client_secret, CREDS["client_secret"])
        self.server.write({"missivus_client_secret_input": "  new-secret-value  "})
        self.assertEqual(self.server.sudo().missivus_client_secret, "new-secret-value")

    def test_saving_the_form_never_echoes_the_secret(self):
        """The form's save answer (web_save) reads the record back: the typed value must not
        come back in it, on create or on edit."""
        spec = {"missivus_client_secret_input": {}, "missivus_client_secret_set": {}, "name": {}}
        Server = self.env["ir.mail_server"].with_user(self.admin)
        values = {
            "name": "form",
            "smtp_authentication": "missivus_graph",
            "missivus_tenant_id": CREDS["tenant_id"],
            "missivus_client_id": CREDS["client_id"],
            "missivus_sender": "other@example.com",
            "missivus_client_secret_input": "typed-on-create-secret",
        }
        created = Server.web_save(values, spec)
        edited = self.server.with_user(self.admin).web_save(
            {"missivus_client_secret_input": "typed-on-edit-secret"}, spec
        )
        for answer, typed in (
            (created, "typed-on-create-secret"),
            (edited, "typed-on-edit-secret"),
        ):
            self.assertNotIn(typed, repr(answer))
            self.assertFalse(answer[0]["missivus_client_secret_input"])
            self.assertTrue(answer[0]["missivus_client_secret_set"])
        self.assertEqual(self.server.sudo().missivus_client_secret, "typed-on-edit-secret")

    def test_an_admin_cannot_read_or_export_it(self):
        server = self.server.with_user(self.admin)
        self.assertNotIn("missivus_client_secret", server.fields_get())
        self.assertIn("missivus_client_secret_input", server.fields_get())
        with self.assertRaises(AccessError):
            server.read(["missivus_client_secret"])
        with self.assertRaises(AccessError):
            server.export_data(["missivus_client_secret"])
        data = server.read()[0]
        self.assertNotIn(CREDS["client_secret"], repr(data))

    def test_an_admin_cannot_write_it_directly(self):
        with self.assertRaises(AccessError):
            self.server.with_user(self.admin).write({"missivus_client_secret": "x" * 10})

    def test_copy_drops_the_secret(self):
        self.assertFalse(self.server.copy().sudo().missivus_client_secret)

    def test_internal_user_sees_no_graph_field(self):
        user = new_test_user(self.env, "msv_user", groups="base.group_user")
        fields = self.server.with_user(user).fields_get()
        for name in ("missivus_tenant_id", "missivus_client_id", "missivus_client_secret_input"):
            self.assertNotIn(name, fields)


@tagged("post_install", "-at_install")
class TestGraphSend(TransactionCase):
    def setUp(self):
        super().setUp()
        self.server = create_graph_server(self.env)
        self.IrMailServer = self.env["ir.mail_server"]
        patcher = disable_send_patch(self.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _message(self, **kwargs):
        return build_email(
            self.env,
            email_from=kwargs.pop("email_from", '"Odoo" <noreply@example.com>'),
            email_to=kwargs.pop("email_to", ["Alice <alice@example.org>"]),
            subject=kwargs.pop("subject", "Invoice INV/2026/001"),
            body=kwargs.pop("body", '<p>Hello <img src="cid:logo123"/></p>'),
            subtype="html",
            attachments=kwargs.pop("attachments", [("report.pdf", PDF, "application/pdf")]),
            **kwargs,
        )

    def _connect(self, **kwargs):
        method = self.IrMailServer._connect__ if SERIES >= 19 else self.IrMailServer.connect
        return method(**kwargs)

    def test_connect_returns_graph_session(self):
        session = self._connect(mail_server_id=self.server.id, smtp_from=SENDER)
        self.assertIsInstance(session, MissivusGraphSession)
        self.assertEqual(
            (session.from_filter, session.smtp_from, session.server), (SENDER, SENDER, self.server)
        )
        session.quit()

    def test_connect_resolves_default_graph_server(self):
        self.assertIsInstance(self._connect(smtp_from=SENDER), MissivusGraphSession)

    def test_send_email_posts_raw_mime_with_attachment_and_bcc(self):
        msg = self._message(email_bcc=["hidden@example.org"])
        with GraphMock(token_ok(), ACCEPTED) as mock:
            self.IrMailServer.send_email(msg, mail_server_id=self.server.id)
        sent = BytesParser(policy=email.policy.default).parsebytes(
            base64.b64decode(mock.send_calls[0][2]["data"])
        )
        self.assertEqual(sent["Subject"], "Invoice INV/2026/001")
        self.assertIn("hidden@example.org", sent["Bcc"])
        names = [part.get_filename() for part in sent.iter_attachments()]
        self.assertIn("report.pdf", names)

    def test_send_email_rewrites_from_to_sender_via_odoo_routing(self):
        # No mail_server_id: Odoo's own _find_mail_server picks the Graph server through
        # from_filter == sender and, because the notification address is the shared mailbox,
        # encapsulates the foreign From ("Someone via ..." <noreply@example.com>). No custom code.
        msg = self._message(email_from='"Someone" <someone@other.example>')
        with GraphMock(token_ok(), ACCEPTED) as mock:
            self.IrMailServer.with_context(domain_notifications_email=SENDER).send_email(msg)
        sent = BytesParser(policy=email.policy.default).parsebytes(
            base64.b64decode(mock.send_calls[0][2]["data"])
        )
        self.assertIn(SENDER, sent["From"])
        self.assertNotIn("someone@other.example", sent["From"])

    def _fail(self, *script):
        with GraphMock(token_ok(), *script) if script else GraphMock(token_error(secret_echo=True)):
            with self.assertLogs(LOGGER, level=logging.INFO) as logs:
                with self.assertRaises(MailDeliveryException) as caught:
                    self.IrMailServer.send_email(self._message(), mail_server_id=self.server.id)
        return caught.exception, logs.output

    def _assert_boundary(self, exc, output, codes):
        text = str(exc)
        match = PUBLIC.match(text)
        self.assertTrue(match, text)
        self.assertEqual(exc.args, (text,))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        rendered = "".join(traceback.format_exception(exc))
        lines = log_line(match.group(1), output)
        self.assertEqual(len(lines), 1, output)
        self.assertIn(
            f"Missivus: sending over Microsoft Graph failed (reference: {match.group(1)}{codes}",
            lines[0],
        )
        for private in PRIVATE:
            self.assertNotIn(private, rendered)
            self.assertNotIn(private, "\n".join(output))

    def test_token_failure_is_generic_with_one_log_line(self):
        exc, output = self._fail()
        self._assert_boundary(
            exc, output, "; HTTP 401; invalid_client; AADSTS7000215): token request"
        )
        self.assertIsNone(getattr(pending_transient, "error", None))

    def test_graph_403_is_generic(self):
        exc, output = self._fail(graph_error(403, "ErrorAccessDenied", f"{BODY_CANARY} {SENDER}"))
        self._assert_boundary(exc, output, "; HTTP 403; ErrorAccessDenied): sendMail")

    def test_transient_is_a_mail_delivery_exception_and_parked(self):
        exc, output = self._fail(
            graph_error(503, "ServiceUnavailable", BODY_CANARY, {"Retry-After": "30"})
        )
        self._assert_boundary(exc, output, "; HTTP 503; ServiceUnavailable): sendMail")
        message_id, retry_after = pending_transient.error
        self.assertTrue(message_id)
        self.assertEqual(retry_after, 30)
        pending_transient.error = None

    def test_network_error_with_url_is_generic(self):
        import requests

        error = requests.ConnectionError(
            f"Max retries exceeded with url: /v1.0/users/{SENDER}/sendMail"
        )
        exc, output = self._fail(error)
        self._assert_boundary(exc, output, "): sendMail")
        pending_transient.error = None

    def test_unexpected_exception_is_generic(self):
        with patch(
            "odoo.addons.missivus_mail_graph.graph_client.send_raw_mime",
            side_effect=ValueError(BODY_CANARY),
        ):
            with (
                self.assertLogs(LOGGER, level=logging.INFO) as logs,
                self.assertRaises(MailDeliveryException) as caught,
            ):
                self.IrMailServer.send_email(self._message(), mail_server_id=self.server.id)
        self._assert_boundary(caught.exception, logs.output, "): unexpected error (ValueError)")

    def test_archived_graph_server_refuses_to_send(self):
        self.server.active = False
        with self.assertRaises(Exception):  # noqa: B017 - UserError on every series
            self.IrMailServer.send_email(self._message(), mail_server_id=self.server.id)

    def test_smtp_server_path_untouched(self):
        smtp = self.IrMailServer.create(
            {"name": "smtp", "smtp_host": "localhost", "smtp_port": 2525}
        )
        self.assertIsNone(self.IrMailServer._missivus_graph_session(smtp.id, SENDER))


@tagged("post_install", "-at_install")
class TestAdminTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.server = create_graph_server(self.env)
        self.admin = new_test_user(
            self.env, "msv_admin", groups="base.group_system", email="admin@example.org"
        )
        self.user = new_test_user(
            self.env, "msv_user", groups="base.group_user,base.group_erp_manager"
        )

    def test_success_acquires_a_token_and_never_sends(self):
        with GraphMock(token_ok()) as mock:
            action = self.server.with_user(self.admin).test_smtp_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(len(mock.calls), 1)
        self.assertEqual(mock.send_calls, [])

    def test_failure_shows_redacted_detail_and_one_reference(self):
        with (
            GraphMock(token_error(secret_echo=True)),
            self.assertLogs(LOGGER, level=logging.INFO) as logs,
        ):
            action = self.server.with_user(self.admin).test_smtp_connection()
        params = action["params"]
        self.assertEqual(params["type"], "danger")
        self.assertTrue(params["sticky"])
        message = params["message"]
        self.assertIn("AADSTS7000215", message)
        self.assertIn(BODY_CANARY, message)
        self.assertIn("***redacted***", message)
        self.assertNotIn(CREDS["client_secret"], message)
        reference = re.search(r"reference: ([0-9a-f]{8})", message).group(1)
        self.assertEqual(len(log_line(reference, logs.output)), 1)
        self.assertNotIn(BODY_CANARY, "\n".join(logs.output))

    def test_bypasses_the_cache(self):
        with GraphMock(token_ok(), token_ok(token="tok-2")) as mock:
            self.server.with_user(self.admin).test_smtp_connection()
            self.server.with_user(self.admin).test_smtp_connection()
        self.assertEqual(len(mock.token_calls), 2)

    def test_group_check_is_in_the_method(self):
        for method in ("test_smtp_connection", "action_missivus_send_test_email"):
            with self.subTest(method=method), GraphMock() as mock, self.assertRaises(AccessError):
                getattr(self.server.with_user(self.user).sudo(False), method)()
            self.assertEqual(mock.calls, [])
        # sudo() does not change who the user is
        with GraphMock(), self.assertRaises(AccessError):
            self.server.with_user(self.user).sudo().test_smtp_connection()

    def test_send_test_email_goes_to_the_admins_own_address(self):
        with GraphMock(token_ok(), ACCEPTED) as mock:
            action = self.server.with_user(self.admin).action_missivus_send_test_email()
        self.assertEqual(action["params"]["type"], "success")
        sent = BytesParser(policy=email.policy.default).parsebytes(
            base64.b64decode(mock.send_calls[0][2]["data"])
        )
        self.assertEqual(sent["To"], "admin@example.org")
        self.assertEqual(sent["From"], SENDER)
        self.assertIn("admin@example.org", action["params"]["message"])

    def test_send_test_email_failure_shows_graph_detail(self):
        denied = graph_error(403, "ErrorAccessDenied", f"Access is denied for {SENDER}")
        with GraphMock(token_ok(), denied), mute_logger(LOGGER):
            action = self.server.with_user(self.admin).action_missivus_send_test_email()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertIn("ErrorAccessDenied", action["params"]["message"])
        self.assertIn(SENDER, action["params"]["message"])

    def test_send_test_email_without_address(self):
        self.admin.email = False
        with GraphMock() as mock:
            action = self.server.with_user(self.admin).action_missivus_send_test_email()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertEqual(mock.calls, [])

    def test_retrieve_max_size_sets_graph_limit_where_the_field_exists(self):
        if "max_email_size" not in self.server._fields:
            self.skipTest("Odoo 20 has no per-server size")
        with GraphMock(token_ok()):
            self.server.with_user(self.admin).test_smtp_connection(autodetect_max_email_size=True)
        self.assertEqual(self.server.max_email_size, GRAPH_MAX_EMAIL_MB)

    def test_size_clamp_through_the_context(self):
        servers = self.env["ir.mail_server"].with_context(missivus_graph_max_email_size=True)
        self.assertEqual(servers._get_max_email_size(), GRAPH_MAX_EMAIL_MB)
        self.assertGreater(self.env["ir.mail_server"]._get_max_email_size(), GRAPH_MAX_EMAIL_MB)

    def test_smtp_test_connection_still_reaches_core(self):
        smtp = self.env["ir.mail_server"].create(
            {"name": "smtp", "smtp_host": "localhost", "smtp_port": 1}
        )
        with self.assertRaises(Exception):  # noqa: B017 - core's UserError, connection refused
            smtp.with_user(self.admin).test_smtp_connection()
