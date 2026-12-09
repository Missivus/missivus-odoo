# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Shared Microsoft Graph app-registration config for outgoing and incoming mail servers.

Field names are identical on every model that inherits this mixin, so the columns v0.1.0 created
on ir_mail_server are reused as they are.

The client secret is write-only. The stored field is readable by no group (fields.NO_ACCESS, as
Odoo does for two-factor secrets), so no RPC read, export or form load returns it, not even to an
administrator; forms write it through missivus_client_secret_input, which always reads empty.
Code that needs it reads it with sudo().
"""

import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import email_normalize

from .. import graph_client
from ..boundary import log_failure, notification
from ..graph_client import GraphError

MISSIVUS_GRAPH = "missivus_graph"
EMAIL_SHAPE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
# Checked on save. The secret is checked when it is used: the form writes it after the record.
REQUIRED_GRAPH_FIELDS = ("missivus_tenant_id", "missivus_client_id", "missivus_sender")


class MissivusGraphMixin(models.AbstractModel):
    _name = "missivus.graph.mixin"
    _description = "Missivus — Microsoft Graph configuration"

    missivus_tenant_id = fields.Char("Directory (tenant) ID", groups="base.group_system")
    missivus_client_id = fields.Char("Application (client) ID", groups="base.group_system")
    missivus_client_secret = fields.Char(
        "Client secret (stored)", groups=fields.NO_ACCESS, copy=False
    )
    missivus_client_secret_input = fields.Char(
        "Client secret",
        compute="_compute_missivus_client_secret_input",
        inverse="_inverse_missivus_client_secret_input",
        groups="base.group_system",
        help="Write-only: a saved secret is never shown again. Leave empty to keep it; type a new "
        "value to replace it.",
    )
    missivus_client_secret_set = fields.Boolean(
        "Secret saved",
        compute="_compute_missivus_client_secret_set",
        groups="base.group_system",
    )
    # Send-as vs fetch-from semantics differ per model: each inheriting model overrides the
    # label/help, never the name.
    missivus_sender = fields.Char("Shared mailbox")

    def _compute_missivus_client_secret_input(self):
        for record in self:
            record.missivus_client_secret_input = False

    def _inverse_missivus_client_secret_input(self):
        for record in self:
            value = (record.missivus_client_secret_input or "").strip()
            if value:
                record.sudo().missivus_client_secret = value
        # write() put the typed value in the cache before calling this inverse, and a save reads
        # the record back from that cache: drop it so the answer holds the empty compute.
        self.invalidate_recordset(["missivus_client_secret_input"])

    @api.depends("missivus_client_secret")
    def _compute_missivus_client_secret_set(self):
        for record in self:
            record.missivus_client_secret_set = bool(record.sudo().missivus_client_secret)

    def _missivus_creds(self):
        self.ensure_one()
        record = self.sudo()
        return (
            (record.missivus_tenant_id or "").strip(),
            (record.missivus_client_id or "").strip(),
            record.missivus_client_secret or "",
        )

    def _missivus_check_config(self):
        """Validate the fields on records already known to be Graph-typed."""
        for record in self.sudo():
            missing = [
                record._fields[name]._description_string(self.env)
                for name in REQUIRED_GRAPH_FIELDS
                if not record[name]
            ]
            if missing:
                raise ValidationError(
                    self.env._("Missivus — Microsoft Graph needs: %s", ", ".join(missing))
                )
            try:
                graph_client.check_ids(
                    record.missivus_tenant_id.strip(), record.missivus_client_id.strip()
                )
            except GraphError as exc:
                translated = {
                    graph_client.BAD_TENANT_ID: self.env._(
                        "The directory (tenant) ID is not a GUID or domain."
                    ),
                    graph_client.BAD_CLIENT_ID: self.env._(
                        "The application (client) ID is not a GUID."
                    ),
                }
                raise ValidationError(translated.get(exc.detail, exc.detail)) from None
            mailbox = record.missivus_sender.strip()
            if not EMAIL_SHAPE.fullmatch(mailbox) or not email_normalize(mailbox):
                raise ValidationError(
                    self.env._("'%s' is not a valid email address for the shared mailbox.", mailbox)
                )

    def _missivus_require_admin(self):
        """The detail of a Graph failure is for Settings administrators only. Checked here, in the
        method, not just by hiding a button."""
        if not self.env.user._is_system():
            raise AccessError(
                self.env._("Only a Settings administrator can run the Microsoft Graph tests.")
            )

    def _missivus_admin_test(self, action, run):
        """Run `run()` (Graph calls returning a success text) for the administrator.

        Success: a green toast. Failure: one log line under a reference, and a sticky red toast
        with the redacted detail and that reference. Returned, never raised.
        """
        self._missivus_require_admin()
        error = None
        try:
            message = run()
        except Exception as exc:  # noqa: BLE001 - every failure gets the same treatment
            error = exc
        if error is None:
            return notification(message, "success", close=True)
        reference = log_failure(action, error)
        detail = graph_client.describe(error)
        return notification(
            self.env._(
                "%(detail)s\n\n(reference: %(reference)s)", detail=detail, reference=reference
            ),
            "danger",
            title=self.env._("Microsoft Graph test failed"),
        )

    def _missivus_token_test(self):
        """Prove the saved credentials with a fresh token. Never touches a mailbox."""
        self.ensure_one()
        graph_client.get_token(*self._missivus_creds(), force_refresh=True)
        return self.env._(
            "Token acquired from Microsoft Entra. Whether the shared mailbox and its permissions "
            "are right is only proven by a real send: use Send test email."
        )
