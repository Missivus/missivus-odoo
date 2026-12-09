# Security

Report vulnerabilities to **security@missivus.com**. Please do not open a public issue until a fix
is out.

## Supported versions

| Version | Odoo | Supported |
| --- | --- | --- |
| 0.3.x | 18, 19, 20 | Yes |
| 0.2.x and earlier | 19 | No: upgrade to 0.3.0 |

0.2.1 and earlier showed Microsoft's error text to users who could see a failed email, and could
raise unfiltered network errors that carried the tenant ID or the mailbox address. 0.3.0 fixes
both and removes the stored texts when it is installed over them. See
[docs/release-notes/0.3.0.md](docs/release-notes/0.3.0.md).

## What Missivus promises

- **People** who see a failed email or a failed fetch read a generic message with a reference.
  Never Microsoft's answer, an ID, a mailbox address or a secret.
- **The server log** gets one line per failure under that reference: the HTTP status, the OAuth
  or Graph error code and the AADSTS code. Never Microsoft's answer, the tenant or client ID, a
  mailbox address, a token or the secret. Quarantined inbound mail is logged with a reference and
  a reason only.
- **Administrators** running a connection test see Microsoft's answer with the secret, tokens and
  other credentials removed. The test methods check the *Settings* group themselves.
- **The client secret** is write-only for every user, over the interface and over RPC.
- **Requests** go only to `login.microsoftonline.com` and `graph.microsoft.com`, with certificate
  verification, and never follow a redirect.

Every release is checked by the leak gate in `tests/gate/`, on Odoo 18, 19 and 20. It passes only
if canary values Microsoft's mock answers with appear nowhere a person, the log or the database
could show them, with exactly three exceptions:

1. The configured secret is in its two database columns.
2. Odoo's own "successfully sent" log line names the sender mailbox.
3. Odoo's own mail gateway line names the mailbox when mail is sent straight to it: logger
   `odoo.addons.mail.models.mail_thread`, level INFO, message starting "Routing mail from". Odoo
   logs it the same way with IMAP.

Any other log line naming the mailbox fails the gate.

## What Missivus cannot promise

- At `--log-level=debug` Odoo itself logs the arguments of every RPC call, including secrets typed
  into forms. Never run production at debug level.
- At the default INFO level Odoo's own lines name the mailbox: the "successfully sent" line, and
  the mail gateway's "Routing mail from ... to ..." line for mail sent straight to the mailbox.
  The server log is for administrators.
- The client secret is stored in plain text in the database, like Odoo's SMTP password. Protect
  database backups accordingly.
- Missivus uses the `requests` and `urllib3` your Odoo installation provides. The advisories that
  apply to the official Odoo images, and why each is fixed or does not apply, are in
  `tools/pip-audit-reviewed.json`; CI fails on any new one.
