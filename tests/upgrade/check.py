# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
# Runs in `odoo shell` after the upgrade to the new version.
BODY, TENANT, SECRET = (
    "UPGRADEBODYCANARY",
    "0f0e0d0c-0b0a-4909-8807-060504030201",
    "UPGRADE-SECRET-VALUE-1234567890",
)
problems = []
cr = env.cr
for table, column in (
    ("mail_mail", "failure_reason"),
    ("mail_notification", "failure_reason"),
    ("fetchmail_server", "error_message"),
):
    cr.execute(
        f'SELECT count(*) FROM "{table}" WHERE "{column}" LIKE %s OR "{column}" LIKE %s',
        [f"%{BODY}%", f"%{TENANT}%"],
    )
    left = cr.fetchone()[0]
    if left:
        problems.append(f"{table}.{column}: {left} rows still hold Microsoft's text")
cr.execute(
    "SELECT count(*) FROM mail_mail WHERE failure_reason LIKE 'The email could not be sent.%'"
)
if cr.fetchone()[0] != 4:
    problems.append("expected 4 mails with the generic text")
smtp_mail = env["mail.mail"].search([("subject", "=", "smtp")])
if smtp_mail.failure_reason != "SMTP said no: 550 mailbox unavailable":
    problems.append("the SMTP failure was changed")
cr.execute("SELECT count(*) FROM ir_mail_server WHERE missivus_client_secret = %s", [SECRET])
if cr.fetchone()[0] != 1:
    problems.append("the outgoing server lost its secret")
server = env["fetchmail.server"].search([("server_type", "=", "missivus_graph")])
if server.sudo().missivus_client_secret != SECRET or not server.missivus_spoof_check:
    problems.append("the incoming server lost its secret or did not get the spoof check")
cr.execute("SELECT to_regclass('missivus_inbound_message')")
if not cr.fetchone()[0]:
    problems.append("missivus_inbound_message was not created")
print("UPGRADE FAILED:\n  " + "\n  ".join(problems) if problems else "UPGRADE PASSED")
