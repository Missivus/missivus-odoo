# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Run by tools/store-assets/run.sh inside "odoo shell", which provides `env`: one outgoing and one
incoming Graph server with example values only, for the store screenshots."""

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "66666666-7777-8888-9999-000000000000"
common = {
    "missivus_tenant_id": TENANT,
    "missivus_client_id": CLIENT,
    "missivus_client_secret_input": "example-secret-value",
}
out = env["ir.mail_server"].create(  # noqa: F821 - provided by odoo shell
    {
        "name": "Microsoft Graph",
        "smtp_authentication": "missivus_graph",
        "missivus_sender": "noreply@example.com",
        "max_email_size": 2.5,  # what Detect Max Limit sets for a Graph server
        **common,
    }
)
inc = env["fetchmail.server"].create(  # noqa: F821
    {
        "name": "Microsoft Graph",
        "server_type": "missivus_graph",
        "missivus_sender": "inbox@example.com",
        **common,
    }
)
# Nothing unread in the top bar: no OdooBot onboarding, no welcome posts, no notifications.
admin = env.ref("base.user_admin")  # noqa: F821
admin.odoobot_state = "disabled"
env["discuss.channel.member"].search([("partner_id", "=", admin.partner_id.id)]).unlink()  # noqa: F821
env["mail.notification"].search([("res_partner_id", "=", admin.partner_id.id)]).unlink()  # noqa: F821
env.cr.commit()  # noqa: F821
print(f"SEEDED {out.id} {inc.id}")
