# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
{
    "name": "Missivus — Graph mail",
    "summary": (
        "Send and receive mail through Microsoft Graph with application permissions "
        "and shared mailboxes. No SMTP, no IMAP, no user login."
    ),
    "version": "20.0.0.3.2",
    "category": "Productivity/Discuss",
    "author": "Solvetus",
    "website": "https://missivus.com",
    "license": "LGPL-3",
    "support": "support@missivus.com",
    "images": ["static/description/cover.png"],
    "depends": ["base", "mail"],
    "data": ["views/ir_mail_server_views.xml", "views/fetchmail_server_views.xml"],
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "application": False,
}
