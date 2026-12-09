# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import logging
from datetime import timedelta

from odoo import fields, models

from .ir_mail_server import GRAPH_SIZE_CONTEXT, pending_transient
from .missivus_graph_mixin import MISSIVUS_GRAPH

_logger = logging.getLogger(__name__)

MAX_RETRIES = 5
BACKOFF_MINUTES = (2, 4, 8, 16, 32)


class MailMail(models.Model):
    _inherit = "mail.mail"

    missivus_retry_count = fields.Integer(
        "Missivus retry count",
        default=0,
        copy=False,
        readonly=True,
        help="Transient Microsoft Graph failures re-queued so far for this mail.",
    )

    def _prepare_outgoing_list(self, mail_server=False, *args, **kwargs):
        """Mail that goes out through Graph gets Graph's attachment-to-link threshold.

        The signature differs per Odoo version after mail_server; everything else is passed on.
        """
        server = mail_server or self.mail_server_id
        if not server:
            try:
                server, _from = self.env["ir.mail_server"].sudo()._find_mail_server(self.email_from)
            except Exception:  # noqa: BLE001 - the size limit must never block a send
                server = None
        mail = self
        if server and server.smtp_authentication == MISSIVUS_GRAPH:
            mail = self.with_context(**{GRAPH_SIZE_CONTEXT: True})
        return super(MailMail, mail)._prepare_outgoing_list(mail_server, *args, **kwargs)

    def _postprocess_sent_message(self, success_pids, *args, **kwargs):
        res = super()._postprocess_sent_message(success_pids, *args, **kwargs)
        pending = getattr(pending_transient, "error", None)
        if pending is None:
            return res
        pending_transient.error = None
        # Odoo 19 and later pass success_emails after success_pids; 18 has no such argument.
        success_emails = kwargs.get("success_emails")
        if success_emails is None and args and isinstance(args[0], list):
            success_emails = args[0]
        if success_pids or success_emails:
            # Part of this mail already went out: replaying it would deliver duplicates.
            # Leave it in exception for a human, exactly like SMTP does.
            return res
        message_id, retry_after = pending
        transient = self.filtered(lambda m: m.state == "exception" and m.message_id == message_id)
        for mail in transient:
            if mail.missivus_retry_count >= MAX_RETRIES:
                _logger.warning(
                    "Missivus: mail.mail %s: giving up after %s transient Graph failures",
                    mail.id,
                    mail.missivus_retry_count,
                )
                continue
            attempt = mail.missivus_retry_count + 1
            # graph_client clamps Retry-After to an hour.
            delay = retry_after or BACKOFF_MINUTES[attempt - 1] * 60
            scheduled = fields.Datetime.now() + timedelta(seconds=delay)
            mail.write(
                {
                    "state": "outgoing",
                    "scheduled_date": scheduled,
                    "missivus_retry_count": attempt,
                }
            )
            # Core just flagged the notifications as failed; the mail is only delayed.
            self.env["mail.notification"].sudo().search(
                [("mail_mail_id", "=", mail.id), ("notification_status", "=", "exception")]
            ).write(
                {"notification_status": "ready", "failure_type": False, "failure_reason": False}
            )
            # The mail cron runs hourly by default: wake it when the retry is due (as core does
            # for its own delayed batches).
            self.env.ref("mail.ir_cron_mail_scheduler_action")._trigger(
                scheduled + timedelta(seconds=59)
            )
            _logger.info(
                "Missivus: mail.mail %s: transient Graph failure, retry %s/%s in %ss",
                mail.id,
                attempt,
                MAX_RETRIES,
                delay,
            )
        return res

    def mark_outgoing(self):
        res = super().mark_outgoing()
        self.write({"missivus_retry_count": 0})
        return res
