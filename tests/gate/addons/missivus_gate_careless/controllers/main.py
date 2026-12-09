# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
import traceback

from odoo import http, release
from odoo.http import request

JSON = "jsonrpc" if release.version_info[0] >= 19 else "json"


def _send():
    mail = (
        request.env["mail.mail"]
        .sudo()
        .create(
            {
                "email_from": request.env.company.email or "owner@gate.test",
                "email_to": "someone@gate.test",
                "subject": "Careless gate send",
                "body_html": "<p>careless</p>",
            }
        )
    )
    mail.send(raise_exception=True)


class Careless(http.Controller):
    @http.route(
        "/gate/public-send", type="http", auth="public", csrf=False, methods=["GET", "POST"]
    )
    def public_send(self):
        # Everything a careless integration could put on screen: str(), args, the traceback.
        try:
            _send()
        except Exception as exc:  # noqa: BLE001
            return "\n".join([str(exc), repr(exc.args), "".join(traceback.format_exception(exc))])
        return "sent"

    @http.route("/gate/user-send", type=JSON, auth="user")
    def user_send(self):
        # Lets the exception reach Odoo's JSON-RPC error handler, debug traceback included.
        _send()
        return "sent"


class GateControls(http.Controller):
    """What a cron would do, on demand, so the gate's logs and requests stay in one server."""

    def _system(self):
        if not request.env.user._is_system():
            raise http.request.not_found()

    @http.route("/gate/reset", type="http", auth="public", csrf=False)
    def reset(self):
        from odoo.addons.missivus_mail_graph import graph_client

        graph_client.clear_token_cache()
        return "reset"

    @http.route("/gate/admin/mail-queue", type=JSON, auth="user")
    def mail_queue(self):
        self._system()
        request.env["mail.mail"].sudo().process_email_queue()
        return "done"

    @http.route("/gate/admin/fetch", type=JSON, auth="user")
    def fetch(self):
        self._system()
        servers = (
            request.env["fetchmail.server"].sudo().search([("server_type", "=", "missivus_graph")])
        )
        if release.version_info[0] >= 19:
            servers._fetch_mail()
        else:
            servers.fetch_mail(raise_exception=False)
        return "done"
