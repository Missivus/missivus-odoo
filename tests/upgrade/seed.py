# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
# Runs in `odoo shell` on a database with Missivus 0.2.1: stores the texts 0.2.1 really wrote
# (shapes taken from the gate's v0.2.1 run), plus one SMTP failure that must survive the upgrade.
TENANT, CLIENT = "0f0e0d0c-0b0a-4909-8807-060504030201", "11111111-2222-4333-8444-555555555555"
SECRET, BODY = "UPGRADE-SECRET-VALUE-1234567890", "UPGRADEBODYCANARY"
graph = env["ir.mail_server"].create(
    {
        "name": "Graph",
        "smtp_authentication": "missivus_graph",
        "missivus_tenant_id": TENANT,
        "missivus_client_id": CLIENT,
        "missivus_client_secret": SECRET,
        "missivus_sender": "box@upgrade.test",
    }
)
smtp = env["ir.mail_server"].create({"name": "SMTP", "smtp_host": "smtp.upgrade.test"})
texts = {
    "delivery": "Mail Delivery Failed\nMail delivery failed via Missivus — Microsoft Graph server "
    f"'Graph'.\nToken request failed (HTTP 401): invalid_client: AADSTS7000215: {BODY} {TENANT}",
    "throttled": "Microsoft Graph sendMail failed (HTTP 429 TooManyRequests): "
    f"{BODY} box@upgrade.test",
    "network": f"Could not reach login.microsoftonline.com: ConnectionError: /{TENANT}/oauth2",
    "garbage": f"invalid literal for int() with base 10: 'x{BODY}'",
}
partner = env["res.partner"].create({"name": "Ann", "email": "ann@upgrade.test"})
for key, text in texts.items():
    message = partner.message_post(body=key)
    server = graph if key != "network" else env["ir.mail_server"]  # one routed without a server
    mail = env["mail.mail"].create(
        {
            "subject": key,
            "email_to": "a@upgrade.test",
            "mail_server_id": server.id or False,
            "state": "exception",
            "failure_reason": text,
            "mail_message_id": message.id,
        }
    )
    env["mail.notification"].create(
        {
            "mail_mail_id": mail.id,
            "mail_message_id": message.id,
            "res_partner_id": partner.id,
            "notification_type": "email",
            "notification_status": "exception",
            "failure_reason": text,
        }
    )
env["mail.mail"].create(
    {
        "subject": "smtp",
        "email_to": "a@upgrade.test",
        "mail_server_id": smtp.id,
        "state": "exception",
        "failure_reason": "SMTP said no: 550 mailbox unavailable",
    }
)
env["fetchmail.server"].create(
    {
        "name": "Graph in",
        "server_type": "missivus_graph",
        "missivus_tenant_id": TENANT,
        "missivus_client_id": CLIENT,
        "missivus_client_secret": SECRET,
        "missivus_sender": "box@upgrade.test",
        "missivus_folder": "Archive",
        "error_message": f"HTTPSConnectionPool(host='graph.microsoft.com'): {BODY}",
    }
)
env.cr.commit()
print("SEEDED")
