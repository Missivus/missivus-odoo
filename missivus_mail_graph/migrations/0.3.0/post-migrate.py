# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""0.3.0: remove the Microsoft error texts 0.1 and 0.2 stored where users can read them.

Those versions put Microsoft's answer, unfiltered, into mail.mail and mail.notification
failure_reason and into fetchmail.server error_message. Every such text becomes one generic line;
nothing else is touched. The log gets counts only.

A text is replaced when it carries one of the markers below, or when it belongs to a Graph server:
a mail sent through a Graph outgoing server (and its notifications), or the last error of a Graph
incoming server. The markers catch mail routed to Graph without a forced server; the server rule
catches raw Python texts that carry no marker, such as 0.2.1's
"invalid literal for int() with base 10: '<Microsoft's expires_in>'".

0.3.0 also reads only the Inbox: a server that fetched another folder is named in the log.
"""

import logging

_logger = logging.getLogger(__name__)

# Every text 0.1.0 to 0.2.1 could put there starts with or contains one of these.
MARKERS = (
    "%Missivus — Microsoft Graph%",
    "%Could not reach login.microsoftonline.com%",
    "%Could not reach graph.microsoft.com%",
    "%Microsoft Graph sendMail failed%",
    "%Token request failed (HTTP%",
    "%Microsoft Entra returned a malformed access token%",
    "%message too large for Graph sendMail%",
    "%Microsoft Graph % failed (HTTP%",
    "%Mail folder '%' not found in mailbox%",
)
REPLACEMENT = (
    "The email could not be sent. The details were removed when Missivus was upgraded to 0.3.0."
)
FETCH_REPLACEMENT = (
    "Fetching email failed. The details were removed when Missivus was upgraded to 0.3.0."
)


# mail.mail inherits mail.message (_inherits): its mail_server_id is on the mail_message row.
GRAPH_MAIL = (
    "SELECT m.id FROM mail_mail m "
    "JOIN mail_message msg ON msg.id = m.mail_message_id "
    "JOIN ir_mail_server s ON s.id = msg.mail_server_id "
    "WHERE s.smtp_authentication = 'missivus_graph'"
)


def _scrub(cr, table, column, text, also=None):
    where = " OR ".join(f'"{column}" LIKE %s' for _ in MARKERS)
    if also:
        where = f"({where}) OR ({also})"
    cr.execute(
        f'UPDATE "{table}" SET "{column}" = %s WHERE "{column}" IS NOT NULL AND ({where})',
        [text, *MARKERS],
    )
    return cr.rowcount


def _has_column(cr, table, column):
    cr.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
        [table, column],
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    if not version:
        return
    counts = {
        "mail_notification": _scrub(
            cr,
            "mail_notification",
            "failure_reason",
            REPLACEMENT,
            also=f"mail_mail_id IN ({GRAPH_MAIL})",
        ),
        "mail_mail": _scrub(
            cr, "mail_mail", "failure_reason", REPLACEMENT, also=f"id IN ({GRAPH_MAIL})"
        ),
    }
    if _has_column(cr, "fetchmail_server", "error_message"):
        counts["fetchmail_server"] = _scrub(
            cr,
            "fetchmail_server",
            "error_message",
            FETCH_REPLACEMENT,
            also="server_type = 'missivus_graph'",
        )
    _logger.info("Missivus 0.3.0: stored Microsoft error texts replaced: %s", counts)

    if _has_column(cr, "fetchmail_server", "missivus_folder"):
        cr.execute(
            "SELECT id FROM fetchmail_server WHERE server_type = 'missivus_graph' "
            "AND lower(trim(coalesce(missivus_folder, 'inbox'))) <> 'inbox'"
        )
        for (server_id,) in cr.fetchall():
            _logger.warning(
                "Missivus 0.3.0: incoming server id %s fetched a folder other than the Inbox; "
                "it now fetches the Inbox only",
                server_id,
            )
