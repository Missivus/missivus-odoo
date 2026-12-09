# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Where a Graph failure stops: one safe log line under a reference, a generic text for people.

Same contract as Missivus for Matomo 0.1.7 and WordPress 0.1.3:
- the person sees "The email could not be sent. An administrator can find the details in the
  Odoo server log (reference: 1a2b3c4d).";
- the log gets exactly one line under that reference, with the HTTP status, the OAuth or Graph
  error code and the AADSTS code, and nothing Microsoft wrote in prose, no ID, no mailbox;
- only the administrator's own connection test shows the redacted detail.
"""

import logging
import secrets

from odoo import release

from .graph_client import GraphError

SERIES = release.version_info[0]
_logger = logging.getLogger("odoo.addons.missivus_mail_graph")


def new_reference():
    return secrets.token_hex(4)


def log_failure(action, exc, reference=None):
    """Write the one log line for a failure and return its reference.

    `action` is fixed text ("sending", "fetching", ...). Anything that is not a GraphError is
    named by its class only: its text could hold anything.
    """
    reference = reference or new_reference()
    if isinstance(exc, GraphError):
        codes, step = exc.codes(), exc.step
    else:
        codes, step = "", f"unexpected error ({exc.__class__.__name__})"
    _logger.error(
        "Missivus: %s over Microsoft Graph failed (reference: %s%s): %s",
        action,
        reference,
        f"; {codes}" if codes else "",
        step,
    )
    return reference


def send_failure_text(env, reference):
    return env._(
        "The email could not be sent. An administrator can find the details in the Odoo server "
        "log (reference: %s).",
        reference,
    )


def fetch_failure_text(env, reference):
    return env._(
        "Fetching email failed. An administrator can find the details in the Odoo server log "
        "(reference: %s).",
        reference,
    )


def notification(message, kind="success", title=None, close=False):
    """A client action the form shows as a toast. Returned, never raised: Odoo logs every raised
    UserError, and the detail in it must stay out of the log."""
    params = {"message": message, "type": kind, "sticky": kind != "success"}
    if title:
        params["title"] = title
    if close:
        params["next"] = {"type": "ir.actions.act_window_close"}
    return {"type": "ir.actions.client", "tag": "display_notification", "params": params}


def commit_progress(env, processed=1):
    """ir.cron._commit_progress on 19 and later (commits and returns the time left); a plain
    commit on 18."""
    cron = env["ir.cron"]
    if hasattr(cron, "_commit_progress"):
        return cron._commit_progress(processed)
    env.cr.commit()
    return float("inf")
