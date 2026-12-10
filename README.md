<p align="center">
  <a href="https://missivus.com"><img src=".github/mark.svg" alt="Missivus" width="40" height="41"></a>
</p>

# Missivus for Odoo

**Send and receive Odoo mail through Microsoft Graph with application permissions and shared
mailboxes. No SMTP, no IMAP, no user login, no pip dependencies. Free, LGPLv3.**

## The problem

Microsoft retired Basic authentication for SMTP on Microsoft 365. The classic Odoo Outgoing Mail
Server — SMTP host, username, password — no longer works against Exchange Online, and the
"SMTP AUTH per mailbox" workarounds are on borrowed time.

Odoo Community's only Microsoft path is the built-in `microsoft_outlook` module, and it is
**delegated** OAuth: a person clicks *Connect your Outlook account*, the token belongs to that
person, mail goes out as them, and it stops when they leave, rotate their password or hit an MFA
re-consent. That is the wrong model for a server.

Missivus does the opposite. An app registration authenticates with a client secret, and Exchange
Online's RBAC for Applications gives it `Mail.Send` on **one shared mailbox** only (no licence
needed). Nothing to click, nothing that expires with a
person. This is the fifth member of the Missivus family — after
[Matomo](https://github.com/Solvetus/missivus-matomo),
[WordPress](https://github.com/Missivus/missivus-wordpress),
[Nextcloud](https://github.com/Missivus/missivus-nextcloud) and
[Ghost](https://github.com/Missivus/missivus-ghost) — and the first written in Python.

| | Delegated OAuth (`microsoft_outlook`) | Missivus |
| --- | --- | --- |
| Who authenticates | A person, in a browser | The application, with a client secret |
| Mail is sent as | That person's mailbox | One shared mailbox, no licence |
| Breaks when | They leave, change password, MFA re-consent | The secret expires (calendar it) |
| Blast radius of the credential | The person's whole mailbox | One mailbox, enforced by Exchange |
| Human interaction | Every (re)connect | None |
| Cost | Free | Free |

## What it does

- Adds **Missivus — Microsoft Graph** as an authentication type on Outgoing Mail Servers.
- Serializes the exact RFC 2822 message Odoo builds — attachments, inline images, headers,
  `Message-Id`, `References` — and posts it as raw MIME to Graph `sendMail`. Nothing is
  re-rendered, so threading and tracking keep working.
- Pins the server's *FROM Filtering* to the shared mailbox, so Odoo's standard routing sends
  matching mail through it and rewrites the From address otherwise. No custom routing code.
- Retries transient failures (429, 5xx, network errors, timeouts) on Odoo's own mail cron: the
  `Retry-After` value when Graph sends one (at most an hour), otherwise 2, 4, 8, 16 and 32
  minutes. Five retries, then the mail shows *Delivery Failed*. Permanent failures (400, 403, 404)
  fail at once.
- **Shows people a generic message, never Microsoft's.** Whoever sees a failed email — the author
  in the chatter, a portal user, an administrator in *Technical → Emails* — reads "The email could
  not be sent. An administrator can find the details in the Odoo server log (reference:
  1a2b3c4d)." The server log has exactly one line under that reference, with the HTTP status and
  Microsoft's error codes. See [Errors and where the details are](#errors-and-where-the-details-are).
- Three administrator tests on the server forms — **Test Connection**, **Send test email** and
  **Test & Confirm** — show Microsoft's full answer, with secrets and tokens removed.
- Adds **Missivus — Microsoft Graph** as a server type on Incoming Mail Servers: fetches unread
  mail from a shared mailbox's **Inbox** and hands it to Odoo's native mail gateway — aliases,
  catchall, threading and bounces work as with IMAP, without IMAP. Messages Odoo must not import
  (too large, malformed, a forged colleague) go to a quarantine folder. See
  [Inbound mail](#inbound-mail).

## What you need

- Odoo 18, 19 or 20 Community (Enterprise not tested), addon path access. Use the package built
  for your Odoo version, for example `missivus_mail_graph-19.0-0.3.3.zip` for Odoo 19.
- A Microsoft 365 tenant where you can create an app registration and run Exchange Online
  PowerShell as a member of the *Organization Management* role group.
- A shared mailbox to send from (`noreply@example.com` throughout this guide).

## Microsoft side (Azure / Entra)

### Part 1 — Create the app registration

This is the identity Odoo will use. It is not a user and has no password anyone types.

1. Go to <https://entra.microsoft.com> and sign in.
2. In the left-hand menu choose **Applications → App registrations**.
3. Click **+ New registration**.
4. Fill in the form:
   - **Name**: `missivus-odoo-<your Odoo hostname>` — for example `missivus-odoo-erp.example.com`.
     Only administrators see this, and naming it after the tool and the host keeps it straight
     once your tenant holds several registrations.
   - **Supported account types**: **Accounts in this organizational directory only (Single tenant)**
   - **Redirect URI**: leave completely empty. Missivus never redirects a browser anywhere, and an
     empty value here is part of why this setup cannot be hijacked.
5. Click **Register**.
6. On the Overview page copy the **Application (client) ID** and the **Directory (tenant) ID**.
   You will paste both into Odoo.

### Part 2 — Do not add mail permissions in Entra

Leave **API permissions** without `Mail.Send` or `Mail.ReadWrite`. A permission granted there
covers *every* mailbox in the tenant. The permissions are given in Exchange instead (Part 5),
limited to the shared mailbox. Microsoft adds the two together: an unscoped grant left in Entra
cancels the limit you set in Exchange.

Azure adds **User.Read** (delegated) to new registrations. Missivus does not use it and you can
remove it.

> **Upgrading an older set-up?** Earlier versions of this guide granted `Mail.Send` in Entra and
> limited it with an *Application Access Policy*. That still works, but Microsoft's RBAC for
> Applications replaces those policies. To move: follow Part 5, then remove the Entra consent,
> then the old policy. The app keeps working throughout.

### Part 3 — Create a client secret

1. In your app registration choose **Certificates & secrets**.
2. On the **Client secrets** tab click **+ New client secret**.
3. Description `missivus-odoo-<your Odoo hostname>`, pick an expiry, click **Add**.
4. Copy the **Value** column immediately. **It is shown once and never again.** The *Secret ID*
   column is not the secret and is not what you need — this trips almost everyone up the first
   time.
5. Put the expiry date in a calendar. Mail stops on that day if the secret is not replaced.

### Part 4 — Create the shared mailbox

1. Go to <https://admin.exchange.microsoft.com> → **Recipients → Mailboxes → + Add a shared
   mailbox**.
2. Name `No Reply`, address `noreply@example.com` (your own domain). No licence is required.
3. Wait a few minutes: a brand-new mailbox can answer *"mailbox is either inactive, soft-deleted
   or hosted on-premise"* to Graph until provisioning finishes.

### Part 5 — Give the app the shared mailbox, and nothing else

This is where the app gets its permissions: in Exchange Online, scoped to the shared mailbox.
Run these in PowerShell; your account needs the *Organization Management* role group.

```powershell
Install-Module -Name ExchangeOnlineManagement -Scope CurrentUser
Connect-ExchangeOnline -UserPrincipalName admin@yourcompany.onmicrosoft.com
```

**1. Point Exchange at the app.** Take both IDs from **Entra → Enterprise applications** → your
app → Overview: *Application ID* and *Object ID*. Not from *App registrations*: the Object ID
shown there is a different value.

```powershell
New-ServicePrincipal -AppId "APPLICATION-ID" -ObjectId "ENTERPRISE-APP-OBJECT-ID" -DisplayName "Missivus Odoo"
```

**2. Describe the mailbox.** A management scope that matches the shared mailbox only:

```powershell
New-ManagementScope -Name "Missivus Odoo mailboxes" -RecipientRestrictionFilter "EmailAddresses -eq 'noreply@example.com'"
```

To fetch mail from a second mailbox as well, list both:
`"EmailAddresses -eq 'noreply@example.com' -or EmailAddresses -eq 'inbox@example.com'"`.

**3. Grant the permissions on that scope.** `Mail.Send` to send. `Mail.ReadWrite` only if you
fetch mail: Missivus marks messages read, moves them and creates the quarantine folder.

```powershell
New-ManagementRoleAssignment -App "APPLICATION-ID" -Role "Application Mail.Send" -CustomResourceScope "Missivus Odoo mailboxes"
New-ManagementRoleAssignment -App "APPLICATION-ID" -Role "Application Mail.ReadWrite" -CustomResourceScope "Missivus Odoo mailboxes"
```

**4. Test.**

```powershell
Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "noreply@example.com" | Format-Table
Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "you@example.com" | Format-Table
```

The first must show `InScope` **True** for each role, the second **False**. The test ignores
anything granted in Entra, which is why Part 2 matters. Exchange applies new assignments after
30 minutes to 2 hours (the test itself is immediate), so a send before then can still fail with
`ErrorAccessDenied`. Finish with `Disconnect-ExchangeOnline`.

## Odoo side

1. **Install.** Unzip the package for your Odoo version into a folder on your `addons_path`,
   restart Odoo, activate developer mode, **Apps → Update Apps List**, search *Missivus*,
   **Activate**.
2. **Create the server.** Settings → Technical → Email → **Outgoing Mail Servers** → New:
   - *Name*: `Microsoft Graph`
   - *Authenticate with*: **Missivus — Microsoft Graph**
   - *Directory (tenant) ID*, *Application (client) ID*: from Part 1
   - *Client secret*: the Value from Part 3. **Write-only**: once saved it is never shown again,
     to anyone. Leave the field empty to keep it; type a new value to replace it.
   - *Shared mailbox*: `noreply@example.com`
   - *FROM Filtering* fills itself with the shared mailbox on save and stays locked to it.
3. **Test Connection** acquires a token with the saved credentials. It proves the tenant, the
   client ID and the secret, and never sends mail. `AADSTS7000215` means the Secret *ID* was
   pasted instead of the *Value*, `AADSTS900023` a wrong tenant ID, `AADSTS700016` a wrong client
   ID.
4. **Send test email** sends one real email from the shared mailbox to *your own* user's email
   address, straight through Graph. It proves the mailbox and the Exchange permissions. Like Test
   Connection, it shows Microsoft's full answer when it fails.
5. **Make the shared mailbox Odoo's notification address.** Odoo only routes mail through this
   server when the From address matches the shared mailbox; everything else is rewritten to the
   *default from* of your alias domain first. So set that to the mailbox:
   Settings → General Settings → Discuss → **Alias Domain** (or Technical → Email → **Alias
   Domains**): *Domain* `example.com`, and — with developer mode on — *Default From Alias*
   `noreply` (or the full address `noreply@example.com`). Save. Odoo now sends every notification
   as `"Sender Name via Company" <noreply@example.com>`, which Graph accepts because that is the
   mailbox the app is allowed to use. Mail whose From does not match would otherwise be rejected
   by Graph with `ErrorSendAsDenied`.
   On the same alias domain, set *Catchall Alias* to an address that reaches a real mailbox,
   such as an extra address on the shared mailbox (`catchall@example.com`), or customer replies
   will bounce: Odoo puts it in the Reply-To of notifications about records without their own
   alias.
6. **Send a real notification.** Post a chatter message that notifies a follower, then check
   Technical → Email → **Emails**: the record should be *Sent*.

Graph accepts `sendMail` requests up to 4 MB, so for mail it sends Missivus always has Odoo turn
attachments into download links above 2.5 MB (Odoo measures before the base64 pass Graph needs,
hence the headroom). On Odoo 18 and 19, **Detect Max Limit** also writes that value into the
server's own setting.

## Errors and where the details are

| Who | Sees |
| --- | --- |
| Anyone who sees a failed email: the author, a portal user, an administrator in Technical → Emails | "The email could not be sent. An administrator can find the details in the Odoo server log (reference: 1a2b3c4d)." |
| The server log, logger `odoo.addons.missivus_mail_graph` | One line per failure: `Missivus: sending over Microsoft Graph failed (reference: 1a2b3c4d; HTTP 401; invalid_client; AADSTS7000215): token request` |
| An administrator running Test Connection, Send test email or Test & Confirm | Microsoft's full answer, with the client secret, tokens and other credentials removed, and the reference |

Search the log for the reference to find the line. It holds the HTTP status, the OAuth or Graph
error code and the AADSTS code. It never holds Microsoft's own wording, the tenant or client ID,
or a mailbox address, because Microsoft's answer can quote any of them. For the wording, run the
administrator's test.

Where Odoo shows its own message instead (for example "Unable to connect to SMTP Server" when
inviting a user), the reference is only in the log.

## Languages

English, Portuguese (Portugal), French, Spanish, Italian and German. People see the generic
message, field labels and buttons in their own Odoo language; the reference code stays the same in
every language. The server log and the administrator's test detail (Microsoft's own answer) stay in
English, so a log search for the reference always works.

The German translation has not been reviewed by a native speaker. Corrections are welcome at
**support@missivus.com**.

## Inbound mail

Odoo's mail gateway turns incoming mail into records and chatter replies: `sales@` creates leads,
`support@` creates tickets, replies land on the right thread, bounces are recognised. Odoo
normally fetches that mail over IMAP. Missivus fetches it over Graph instead, with the same app
registration as the outbound side, and hands each message to the very same Odoo code path.

**Inbox only.** Missivus lists unread messages in the shared mailbox's **Inbox** and nowhere
else. It never reads Sent Items, Drafts or any other folder. The only other folders it touches
are destinations: the quarantine folder and, with *Move to folder*, the folder you name.

**Per cron run (every 5 minutes by default):** list up to *Messages per run* unread messages in
the Inbox. For each: download the raw MIME, screen it (size, structure, sender), give it to
Odoo's `message_process` exactly as the IMAP fetcher would, and — only once Odoo has committed the
import — mark it as read or move it. Unread messages left at the end of a run wait for the next.

### Set-up

1. Give the app `Mail.ReadWrite` on the mailbox (Part 5) and check it with
   `Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "inbox@example.com"`.
2. Settings → Technical → Email → **Incoming Mail Servers** → New:
   - *Server Type*: **Missivus — Microsoft Graph**
   - *Directory (tenant) ID*, *Application (client) ID*, *Client secret* (write-only): as for the
     outgoing server
   - *Shared mailbox*: the mailbox to fetch from, e.g. `inbox@example.com`
   - *After processing*: **Mark as read** (default) or **Move to folder** with a folder name
     (created at the top of the mailbox if missing; not the Inbox, Sent Items, Drafts or Outbox)
   - *Messages per run*: 50 by default. *Largest message (MB)*: 40 by default
   - *Quarantine spoofed colleagues*: on by default; see [Spoof check](#spoof-check)
   - *Create a New Record*: optional, like any incoming server
3. **Test & Confirm** acquires a token and opens the mailbox's Inbox, then confirms the server.
   When it fails it shows Microsoft's answer, secrets removed.
4. **Fetch Now**, then check the target model's chatter or Technical → Email → *Messages*.

### After processing

| Mode | After Odoo imported a message | Use when |
| --- | --- | --- |
| Mark as read | The message stays in the Inbox, read | You want the mailbox to keep everything |
| Move to folder | The message goes to the named folder | You want the Inbox to hold only what Odoo has not seen |

Nothing is touched until Odoo has committed the import. Missivus records each message it starts
in a small table, in the same transaction as the import, so a run that dies between the import
and "mark as read" never imports the same message twice, even one without a `Message-Id`.

### Quarantine

These messages are moved, unread, to the **Missivus Quarantine** folder in the same mailbox
(created on first use), whatever the *After processing* mode:

- larger than *Largest message (MB)* (Exchange Online accepts 36 MB by default);
- more than 500 MIME parts, or nested more than 50 levels deep;
- an archive whose `mimetype` member would decompress to more than 1 KB (Odoo reads it whole);
- unreadable MIME;
- a spoofed colleague (below);
- Odoo's import raised an error;
- a message that was started three times and never finished, for example because it made the
  worker run out of memory or time.

Each quarantined message writes one WARNING line to the log,
`Missivus: message quarantined (reference: 1a2b3c4d; reason: too large)`, with no address, no
subject and no content, and adds one to the **Quarantined** count on the server form
(administrators only). If the move itself fails, the message is skipped and retried on every
24th run, so it never blocks the others.

### Spoof check

Odoo posts a message as whichever user its From address belongs to, and anyone can put your CEO's
address in From. With *Quarantine spoofed colleagues* on (the default), a message whose From is an
internal Odoo user goes to quarantine when an `Authentication-Results` header says the sender
failed authentication: `compauth=fail`, or `dmarc=fail` without a composite `pass` or `softpass`.
Any failing header counts, so a sender cannot hide Exchange Online's verdict by adding a header of
its own that says "pass".

Turn it off per incoming server if mail sent as your colleagues legitimately fails
authentication (for example a scanner or an old system): untick *Quarantine spoofed colleagues*.
Nothing is deleted either way: quarantined mail stays in the mailbox.

### Failures and the batch cap

Transient Graph or network errors (429, 5xx, timeouts) end the run cleanly: whatever was not
processed stays unread for the next run. The server's *Last Error* (Odoo 19 and 20) shows the
generic message and a reference; the details are in the log line. After five days of failure
Odoo sets the server back to *Not Confirmed*, as it does for IMAP.

*Messages per run* bounds one cron run. A backlog of 10,000 messages drains at 50 every five
minutes with the defaults; raise the cap or the cron frequency for a one-off migration.

## When it does not work

Run the administrator's test that matches the problem: it shows Microsoft's answer.

| You see | Usually means |
| --- | --- |
| `AADSTS7000215` | Wrong client secret — the Secret *ID* was copied instead of the *Value* |
| `AADSTS900023` / `AADSTS90002` | Wrong or mistyped Directory (tenant) ID |
| `AADSTS700016` | Wrong Application (client) ID |
| `ErrorAccessDenied` | No Exchange role assignment covers this mailbox, or Exchange has not applied it yet (up to 2 hours) — Troubleshooting 3 |
| `ErrorSendAsDenied` | The From address is not the shared mailbox — Troubleshooting 2 |
| `MailboxNotEnabledForRESTAPI` | The address is not a real Exchange Online mailbox |
| "mailbox is either inactive, soft-deleted…" | The mailbox has not finished provisioning — wait and retry |
| `MessageTooLarge` | Over Graph's 4 MB `sendMail` limit; send fewer or lighter attachments |
| `ProtectedFolder` on an incoming server | *Move to* names the Inbox, Sent Items, Drafts or Outbox |
| Mail stays *Outgoing* with a future *Scheduled Send Date* | A transient failure is being retried |

## Troubleshooting

### 1. Mail is sent from the wrong address — `mail.default.from` is ignored

**Symptom.** Outgoing mail fails with `ErrorSendAsDenied`, or goes out `From:` a user's address
instead of the shared mailbox, even though you set the system parameter `mail.default.from`.

**Why.** Since Odoo 17 the notification/default From address comes from the **Alias Domain**
record, not from the legacy `mail.default.from` system parameter — that parameter is read by
nothing any more. Without an alias domain whose default-from is the shared mailbox, Odoo keeps the
author's address as From, the Graph server's FROM Filtering does not match, and Graph refuses to
send as an address the app is not allowed to use.

**Fix.**
1. Settings → General Settings → Discuss → **Alias Domain** (developer mode on; or Technical →
   Email → Alias Domains). Create or open the domain, e.g. `example.com`.
2. Set **Default From Alias** to `noreply` (or the full `noreply@example.com`) — the shared
   mailbox from Part 4. Save.
3. On the Outgoing Mail Server, confirm *FROM Filtering* reads `noreply@example.com`.
4. Send a real test (Odoo side, step 5). The message now goes out as
   `"Author via Company" <noreply@example.com>`.

### 2. `ErrorSendAsDenied`

Graph refused to send because the message's From is not the mailbox the app may send as.

| Cause | Fix |
| --- | --- |
| No alias domain / default From not the shared mailbox (Odoo 17+) | Troubleshooting 1 above |
| *FROM Filtering* on the server was edited to a bare domain or another address | Set *Shared mailbox* again; FROM Filtering follows it on save |
| A second outgoing server with a broader FROM Filtering catches the mail first | Give the Graph server the lowest *Priority* number, or narrow the other server's filter |
| No Exchange role assignment covers the shared mailbox | Part 5; check with `Test-ServicePrincipalAuthorization` (3 below) |
| A custom module sets `email_from` and a forced `mail_server_id` | Either use the shared mailbox as From, or let Odoo rewrite it by not forcing the server |

### 3. Verifying the Exchange permissions

Run in Exchange Online PowerShell (`Connect-ExchangeOnline` first):

```powershell
Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "noreply@example.com" | Format-Table
Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "inbox@example.com" | Format-Table
Test-ServicePrincipalAuthorization -Identity "APPLICATION-ID" -Resource "someone@example.com" | Format-Table
```

Expected: `InScope` **True** for every mailbox the app sends as or fetches from, **False** for
everyone else. If the app can still reach a mailbox that shows False, an unscoped permission is
still granted in Entra (Part 2): remove it. If the test is right but Graph still answers
`ErrorAccessDenied`, wait: Exchange applies new assignments after 30 minutes to 2 hours.

## Limitations

- **Inbound reads unread mail in the Inbox only.** A message already read is never imported; to
  re-import, mark it unread. Use an Exchange rule to move mail into the Inbox if it lands
  elsewhere.
- **`Mail.ReadWrite` is required for inbound** (quarantine and mark-as-read are writes).
- **About 4 MB per outgoing message** (Graph's `sendMail` request limit, base64 included). Upload
  sessions for larger attachments are future work.
- **Client secret only.** Certificate credentials are future work.
- One shared mailbox per server record. Add another record for another mailbox.
- Microsoft's global cloud only (`login.microsoftonline.com`, `graph.microsoft.com`).

## Upgrading from 0.2

- Install the package for your Odoo version and upgrade the module (Apps → Missivus → Upgrade,
  or `-u missivus_mail_graph`). Servers and secrets are kept.
- The upgrade replaces the Microsoft error texts that 0.1 and 0.2 stored in failed emails, their
  notifications and the incoming servers' *Last Error* with a generic line, and logs how many it
  replaced.
- The client secret is now write-only. Scripts that wrote `missivus_client_secret` over RPC must
  write `missivus_client_secret_input` instead, and the secret can no longer be read back. A
  duplicated server needs its secret typed again.
- Incoming servers read the Inbox only; the *Folder* setting is gone. An incoming server that
  fetched another folder is named in the upgrade log: move that mail into the Inbox with an
  Exchange rule.
- The spoof check is on for existing incoming servers too.

## Development

Everything runs in Docker with the images pinned by digest in `tools/images.env`; nothing is
installed on the host. CI runs the same scripts on every push.

```sh
tools/docker-test.sh 19          # unit tests on Odoo 18, 19 or 20
tests/gate/run.sh 19             # the leak gate (below)
tests/upgrade/run.sh 19 v0.2.1   # upgrade a 0.2.1 database and check the migration
tools/pip-audit.sh 19            # known vulnerabilities in the HTTP stack, against a reviewed list
tools/i18n-check.sh 19           # translations: exported .pot, 0 untranslated, every .po loads
tools/lint.sh                    # ruff check and ruff format --check
tools/store-check.sh             # the Odoo Apps store's rules: manifest, icon, cover, index.html
tools/build-release.sh 0.3.3     # the three packages, as the release builds them
```

**The leak gate** starts Odoo next to a mock of Microsoft's two hosts, on a Docker network without
internet. The mock answers with errors that quote canary values (the secret, the IDs, the mailbox,
a body text). The gate drives every surface as an administrator, an internal user, a portal user
and a visitor, then searches every answer, the whole database, the filestore and the debug-level
log for the canaries. It passes only if they appear nowhere except the configured secret's own
columns, Odoo's own "successfully sent" log line, and Odoo's own "Routing mail from" line
(`odoo.addons.mail.models.mail_thread`, INFO) for mail sent straight to the mailbox; see
[SECURITY.md](SECURITY.md). `MISSIVUS_TREE=<git ref>` runs it against another version;
`GATE_LANG=fr_FR` runs it with the users in French (or `pt_PT`, `es_ES`, `it_IT`, `de_DE`).

**The Odoo Apps store** reads the branches `18.0`, `19.0` and `20.0`. They are release-only: after
the GitHub Release of a tag, `tools/store-branches.sh v<version>` builds each from the tag (the
same tree as that series' package) and pushes them forward, never forced. Never edit them by hand.
The store page is `missivus_mail_graph/static/description/index.html`; `tools/store-assets/run.sh`
renders its icon, cover and screenshots (example values only). The page must be pure ASCII, with
HTML entities for anything else (`&mdash;`, `&rarr;`): the store reads it as Windows-1252, so
UTF-8 shows garbled there, and `tools/store-check.sh` fails on any byte above 0x7F.

`docker-compose.dev.yml` is a throwaway local Odoo 19 with the repo mounted as an addons path.
Never point it at production.

## Security

- The client secret is stored in the server record, in plain text in the database like Odoo's
  SMTP password. It is write-only in the interface and over RPC: no user, administrators
  included, can read or export it. Missivus reads it internally to request a token.
- Bearer tokens live in process memory only, keyed by tenant, client and a hash of the secret.
  Neither the secret nor a token nor a message body is ever logged.
- Every request goes to `login.microsoftonline.com` or `graph.microsoft.com` with certificate
  verification on, and never follows a redirect.
- What people see and what the log holds is described in
  [Errors and where the details are](#errors-and-where-the-details-are). The administrator's
  tests show Microsoft's answer with secrets removed, and check the *Settings* group themselves.
- **Never run production Odoo at `--log-level=debug`.** At that level Odoo itself logs the
  arguments of every RPC call (logger `odoo.service.model` on Odoo 19 and 20, `odoo.api` on 18),
  including any password or client secret an administrator types into a form. No addon can
  prevent it.
- If Odoo reaches the internet through an **HTTPS proxy** (an `https://` `HTTPS_PROXY`): Ubuntu
  has not patched urllib3's CVE-2026-97687 in the Python packages of the official Odoo images,
  and it concerns exactly that set-up. See `tools/pip-audit-reviewed.json`. Without such a proxy
  it does not apply.
- Report vulnerabilities to **security@missivus.com** (see [SECURITY.md](SECURITY.md)).

## Licence

LGPL-3.0-or-later, the Odoo addon convention. Copyright Solvetus.

The Missivus mark and the images in `missivus_mail_graph/static/description/` are not covered by
the LGPL-3.0. They are used under their own licence and may not be reused outside this module. See
[missivus_mail_graph/NOTICE](missivus_mail_graph/NOTICE).

## Support

Questions and enquiries: **info@missivus.com**. Bugs: GitHub issues. "It doesn't work":
**support@missivus.com**. Solvetus offers paid installation and support — <https://solvetus.com>.
