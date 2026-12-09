# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import logging
import threading
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from odoo import api, fields, models, modules
from odoo.addons.base.models.ir_mail_server import (
    MailDeliveryException,
    extract_rfc2822_addresses,
)
from odoo.exceptions import UserError

from .. import graph_client
from ..boundary import SERIES, log_failure, notification, send_failure_text
from ..graph_client import TransientDeliveryError
from .missivus_graph_mixin import MISSIVUS_GRAPH, REQUIRED_GRAPH_FIELDS

_logger = logging.getLogger(__name__)
_test_logger = logging.getLogger("odoo.tests")

# Odoo's attachment-to-link threshold for mail sent through Graph. Odoo estimates the size before
# encoding; the raw MIME is base64-encoded once more for Graph's 4 MB request cap, so leave ~25 %
# headroom. Applied through the context on every Odoo version (20 has no per-server size).
GRAPH_MAX_EMAIL_MB = 2.5
GRAPH_SIZE_CONTEXT = "missivus_graph_max_email_size"

# (Message-Id, retry_after) of the last transient Graph failure on this thread. mail.mail's
# _postprocess_sent_message reads and clears it to re-queue the mail (see models/mail_mail.py).
pending_transient = threading.local()


class MissivusGraphSession:
    """Stand-in for the smtplib session Odoo threads through mail.mail.send() and send_email().

    Carries the two attributes the message preparation reads (from_filter, smtp_from) and the
    no-op teardown methods mail.mail calls.
    """

    def __init__(self, server, smtp_from):
        self.server = server
        self.from_filter = server.from_filter
        self.smtp_from = smtp_from

    def quit(self):
        pass

    def close(self):
        pass


class IrMailServer(models.Model):
    _name = "ir.mail_server"
    _inherit = ["ir.mail_server", "missivus.graph.mixin"]

    smtp_authentication = fields.Selection(
        selection_add=[(MISSIVUS_GRAPH, "Missivus — Microsoft Graph")],
        ondelete={MISSIVUS_GRAPH: "set default"},
    )
    missivus_sender = fields.Char(
        "Shared mailbox",
        help="Address of the shared mailbox the app is allowed to send as, e.g. "
        "noreply@example.com. Saved as the FROM Filtering value so Odoo routes matching mail "
        "through this server.",
    )

    @api.depends("smtp_authentication")
    def _compute_smtp_authentication_info(self):
        graph = self.filtered(lambda s: s.smtp_authentication == MISSIVUS_GRAPH)
        if self - graph:
            super(IrMailServer, self - graph)._compute_smtp_authentication_info()
        for server in graph:
            server.smtp_authentication_info = self.env._(
                "Send through Microsoft Graph with application permissions and a shared mailbox. "
                "No SMTP host, no user login: the app registration authenticates with its client "
                "secret and sends as the shared mailbox."
            )

    @api.constrains("smtp_authentication", *(name for name, _label in REQUIRED_GRAPH_FIELDS))
    def _check_missivus_graph(self):
        self.filtered(lambda s: s.smtp_authentication == MISSIVUS_GRAPH)._missivus_check_config()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("smtp_authentication") == MISSIVUS_GRAPH and vals.get("missivus_sender"):
                vals["from_filter"] = vals["missivus_sender"].strip()
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if {"smtp_authentication", "missivus_sender", "from_filter"} & vals.keys():
            for server in self.filtered(lambda s: s.smtp_authentication == MISSIVUS_GRAPH):
                sender = (server.missivus_sender or "").strip()
                if sender and server.from_filter != sender:
                    super(IrMailServer, server).write({"from_filter": sender})
        return res

    # ------------------------------------------------------------------
    # Session + send path
    # ------------------------------------------------------------------
    def _missivus_graph_session(self, mail_server_id, smtp_from, allow_archived=False):
        """Return a MissivusGraphSession when the server handling `smtp_from` is a Graph server.

        A forced server (mail_server_id) goes through the same checks core applies when
        connecting, so an archived Graph server refuses to send.
        """
        if mail_server_id:
            server = self.sudo().browse(mail_server_id)
        else:
            server, smtp_from = self.sudo()._find_mail_server(smtp_from)
        if not server or server.smtp_authentication != MISSIVUS_GRAPH:
            return None
        if mail_server_id:
            if hasattr(self, "_check_forced_mail_server"):
                self._check_forced_mail_server(server, allow_archived, smtp_from)
            elif not allow_archived and not server.active:
                raise UserError(
                    self.env._(
                        'The server "%s" cannot be used because it is archived.',
                        server.display_name,
                    )
                )
        return MissivusGraphSession(server, smtp_from)

    def _missivus_connect(self, args, kwargs):
        names = (
            "host",
            "port",
            "user",
            "password",
            "encryption",
            "smtp_from",
            "ssl_certificate",
            "ssl_private_key",
            "smtp_debug",
            "mail_server_id",
            "allow_archived",
        )
        given = dict(zip(names, args, strict=False), **kwargs)
        # Same precedence as core: an explicit mail_server_id wins over the host arguments.
        if given.get("mail_server_id") or not given.get("host"):
            return self._missivus_graph_session(
                given.get("mail_server_id"), given.get("smtp_from"), given.get("allow_archived")
            )
        return None

    if SERIES >= 19:

        def _connect__(self, *args, **kwargs):
            session = self._missivus_connect(args, kwargs)
            return session or super()._connect__(*args, **kwargs)

        def _missivus_prepare(self, message, session):
            return self._prepare_email_message__(message, session)

        def _missivus_disable_send(self):
            return self._disable_send()

    else:

        def connect(self, *args, **kwargs):
            session = self._missivus_connect(args, kwargs)
            return session or super().connect(*args, **kwargs)

        def _missivus_prepare(self, message, session):
            return self._prepare_email_message(message, session)

        def _missivus_disable_send(self):
            return bool(modules.module.current_test)

    @api.model
    def send_email(
        self,
        message,
        mail_server_id=None,
        smtp_server=None,
        smtp_port=None,
        smtp_user=None,
        smtp_password=None,
        smtp_encryption=None,
        smtp_ssl_certificate=None,
        smtp_ssl_private_key=None,
        smtp_debug=False,
        smtp_session=None,
    ):
        session = smtp_session
        if session is None and (mail_server_id or not smtp_server):
            session = self._missivus_graph_session(mail_server_id, message["From"])
        if isinstance(session, MissivusGraphSession):
            return self._missivus_send_email(message, session)
        return super().send_email(
            message,
            mail_server_id=mail_server_id,
            smtp_server=smtp_server,
            smtp_port=smtp_port,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            smtp_encryption=smtp_encryption,
            smtp_ssl_certificate=smtp_ssl_certificate,
            smtp_ssl_private_key=smtp_ssl_private_key,
            smtp_debug=smtp_debug,
            smtp_session=smtp_session,
        )

    def _missivus_send_email(self, message, session):
        """The outbound boundary. Whatever goes wrong in Graph, the caller gets one
        MailDeliveryException whose only text is the generic message and a reference, with no
        chained exception behind it; the log gets one line under that reference."""
        server = session.server
        pending_transient.error = None
        # Same preparation Odoo applies before SMTP: From rewrite per from_filter, To/Cc/Bcc
        # extraction, Bcc header removal, header cleanup.
        _smtp_from, smtp_to_list, message = self._missivus_prepare(message, session)

        if self._missivus_disable_send():
            _test_logger.debug("skip sending email in test mode")
            return message["Message-Id"]

        # Graph raw MIME takes recipients from the headers, so put back the envelope-only ones.
        header_recipients = {
            address
            for header in ("To", "Cc")
            for address in extract_rfc2822_addresses(message[header])
        }
        hidden = [address for address in smtp_to_list if address not in header_recipients]
        if hidden:
            message["Bcc"] = ", ".join(hidden)

        error = None
        try:
            graph_client.send_raw_mime(
                server.missivus_sender.strip(), message.as_bytes(), *server._missivus_creds()
            )
        except Exception as exc:  # noqa: BLE001 - nothing unfiltered may leave this method
            error = exc
        if error is None:
            return message["Message-Id"]
        reference = log_failure("sending", error)
        if isinstance(error, TransientDeliveryError):
            pending_transient.error = (message["Message-Id"], error.retry_after)
        # Raised outside the except block: no __context__, so no traceback shows Microsoft's text.
        raise MailDeliveryException(send_failure_text(self.env, reference)) from None

    @api.model
    def _get_max_email_size(self):
        size = super()._get_max_email_size()
        if self.env.context.get(GRAPH_SIZE_CONTEXT):
            return min(size, GRAPH_MAX_EMAIL_MB) if size else GRAPH_MAX_EMAIL_MB
        return size

    # ------------------------------------------------------------------
    # The administrator's tests
    # ------------------------------------------------------------------
    def test_smtp_connection(self, *args, **kwargs):
        graph = self.filtered(lambda s: s.smtp_authentication == MISSIVUS_GRAPH)
        others = self - graph
        result = None
        if others:
            result = super(IrMailServer, others).test_smtp_connection(*args, **kwargs)
        if not graph:
            return result
        autodetect = bool(args[0] if args else kwargs.get("autodetect_max_email_size"))
        for server in graph:
            result = server._missivus_admin_test(
                "testing the connection", server._missivus_token_test
            )
            if result["params"]["type"] != "success":
                return result
            if autodetect and "max_email_size" in server._fields:
                server.sudo().max_email_size = GRAPH_MAX_EMAIL_MB
                result["params"]["message"] = self.env._(
                    "Email maximum size set to %(size)s MB: Microsoft Graph accepts sendMail "
                    "requests up to 4 MB, so larger attachments are sent as links.",
                    size=GRAPH_MAX_EMAIL_MB,
                )
        return result

    def action_missivus_send_test_email(self):
        """Send a real email to the administrator's own address, straight through Graph."""
        self.ensure_one()
        self._missivus_require_admin()
        recipient = self.env.user.email_normalized
        if not recipient:
            return notification(
                self.env._("Your user has no email address to send the test to."), "warning"
            )

        def run():
            sender = self.sudo().missivus_sender.strip()
            message = EmailMessage()
            message["From"] = sender
            message["To"] = recipient
            message["Subject"] = self.env._("Missivus test email")
            message["Date"] = formatdate(localtime=True)
            message["Message-Id"] = make_msgid(domain=sender.rpartition("@")[2])
            message.set_content(
                self.env._(
                    "This test email was sent by Odoo through Microsoft Graph, from the shared "
                    "mailbox %(sender)s.",
                    sender=sender,
                )
            )
            graph_client.send_raw_mime(sender, message.as_bytes(), *self._missivus_creds())
            return self.env._("Test email sent to %s. Check that it arrived.", recipient)

        return self._missivus_admin_test("sending a test email", run)
