# Changelog

All notable changes to Missivus for Odoo. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [0.3.4] — 2026-12-10

The Odoo Apps store images and a licence notice. No change in behaviour.

### Changed

- The store icon and cover show the Missivus mark (the M with a dot) instead of a typographic
  "M": the icon is the mark in cream on ultramarine; the cover is the mark and the "missivus"
  wordmark on ultramarine, with a thin rule and "Odoo mail through Microsoft Graph", all in cream.

### Added

- `missivus_mail_graph/NOTICE`, also in the packages and the store branches: the Missivus mark and
  the images in `static/description/` are not covered by the LGPL-3.0, are used under their own
  licence and may not be reused outside this module. The same sentence is in the README under
  Licence. The code's licence (LGPL-3.0-or-later, `LICENSE`) is unchanged.
- `tools/store-assets/run.sh art` renders only the icon and the cover.

## [0.3.3] — 2026-12-10

The Odoo Apps store page, and the German "client secret". No change in behaviour.

### Changed

- German "client secret" now matches the Entra admin center label, "Clientgeheimnis"
  (Zertifikate und Geheimnisse > Clientgeheimnisse > Neues Clientgeheimnis), in the field labels
  and the "saved" texts; 0.3.2 said "Geheimer Clientschlüssel".

### Fixed

- The store page showed "Missivus â€” Graph mail" and "Settings â†’ Technical" wherever
  `static/description/index.html` had a dash or an arrow: the store reads the page as
  Windows-1252, not UTF-8. The page is now pure ASCII, with `&mdash;` and `&rarr;`; its text and
  layout are unchanged. The PowerShell commands on it were already plain ASCII and still copy as
  they are.

### Added

- `tools/store-check.sh` fails on any byte above 0x7F in `index.html` and names its line and
  character.

## [0.3.2] — 2026-12-09

German, and what the Odoo Apps store reads. No change in behaviour.

### Added

- German. Odoo's own terms and its formal register (Sie) are copied from Odoo core's German.
  Microsoft's terms and the Entra and Exchange labels are worded as Microsoft's German
  documentation quotes them ("Verzeichnis-ID (Mandant)", "Anwendungs-ID (Client)", "freigegebenes
  Postfach"). "Client secret" shipped as "Geheimer Clientschlüssel", taken from a machine-translated
  page; 0.3.3 uses the Entra admin center's label, "Clientgeheimnis". The German translation has
  not been reviewed by a native speaker: corrections are welcome at support@missivus.com.
- The Odoo Apps store page, `static/description/index.html`, with an icon, a cover and two
  screenshots of the server forms (example values only). Odoo also shows this page under Apps.
  `tools/store-assets/run.sh` renders the images.
- `tools/store-check.sh`, also in CI: the store's rules for the manifest, the icon, the cover and
  the description page (no JavaScript, no external link other than `mailto:`, no remote resource).
- `tools/store-branches.sh`: after a release, builds the store's release-only branches `18.0`,
  `19.0` and `20.0` from the tag and pushes them forward, never forced.
- The leak gate runs with the users in German too (`GATE_LANG=de_DE`).

### Changed

- The module's name is "Missivus — Graph mail" (the store allows 25 characters), its category
  Productivity/Discuss, and the manifest names support@missivus.com for support.

## [0.3.1] — 2026-12-09

Translations. No change in behaviour.

### Added

- Portuguese (Portugal), French, Spanish and Italian, the four languages of the other Missivus
  plugins: field labels and help, selection values, the form texts and buttons, notifications,
  the administrator's test results, and the generic "The email could not be sent… (reference:
  1a2b3c4d)" message, whose reference code stays the same in every language.
  `i18n/missivus_mail_graph.pot` is Odoo 20's own export; one set of `.po` files serves Odoo 18,
  19 and 20.
- `tools/i18n-check.sh <series>`, also in CI: exports the `.pot` with Odoo's exporter, requires
  0 untranslated and 0 fuzzy strings with identical placeholders, loads every `.po` with no
  warning and reads each translation back from Odoo.
- `GATE_LANG=fr_FR tests/gate/run.sh <series>` runs the leak gate with the users in another
  language: every failure shown must carry the translated message and exactly one reference that
  matches one log line.

### Changed

- The two ID errors and the field names in "Missivus — Microsoft Graph needs: …" are now
  translated. English texts are unchanged.

### Not translated, on purpose

- The server log, so a search for the reference works whatever the user's language.
- Microsoft's own answer in the administrator's test detail, and the incoming server's
  deactivation notice, which Odoo core does not translate either.

## [0.3.0] — 2026-12-09

Security release, and Odoo 18 and 20 support. Upgrade from 0.2.1 and earlier.

### Security

- People never see Microsoft's error text any more. A failed email, in the chatter, the portal or
  Technical → Emails, shows "The email could not be sent. An administrator can find the details in
  the Odoo server log (reference: 1a2b3c4d)." 0.2.1 stored Microsoft's answer there, readable by
  every internal user and by portal users on their own messages.
- Network failures, throttling and Microsoft outages no longer escape as raw Python exceptions
  whose text carried the tenant ID or the mailbox address (for example to an administrator
  inviting a user). Every Graph failure becomes the same generic message.
- The server log gets exactly one line per failure: reference, HTTP status, OAuth or Graph error
  code, AADSTS code. Never Microsoft's answer, IDs, the mailbox or a traceback chained to them.
- One redaction function, shared with Missivus for Matomo, WordPress and Ghost, removes the
  secret, tokens and credentials from the detail shown in the administrator's tests.
- Requests never follow redirects: a 3xx from Microsoft is a failure, so the secret or an email
  can never be replayed to another host.
- The token cache key includes a hash of the client secret: on a server with several databases,
  a database with the right IDs and a wrong secret can no longer use a cached token.
- The tenant ID must be a GUID or a domain and the client ID a GUID; Graph paging links must point
  to `graph.microsoft.com`.
- The administrator's tests check the *Settings* group in the method itself.
- **The client secret is write-only.** No user, administrators included, can read or export it any
  more, over the interface or over RPC. **RPC change:** scripts that wrote
  `missivus_client_secret` must write `missivus_client_secret_input`; the stored field is no
  longer readable or writable over RPC. A duplicated server needs its secret typed again.
- The upgrade replaces the Microsoft error texts stored by 0.1 and 0.2 in failed emails, their
  notifications and the incoming servers' last error with a generic line.

### Added

- Odoo 18 and Odoo 20 support, alongside 19. One code base; the Release carries one package per
  Odoo version (`missivus_mail_graph-18.0-0.3.0.zip`, `-19.0-`, `-20.0-`).
- **Send test email** on the outgoing server: one real email from the shared mailbox to the
  administrator's own address, with Microsoft's full answer (secrets removed) if it fails.
- **Test & Confirm** on the incoming server now also opens the mailbox's Inbox.
- Inbound limits: largest message (40 MB by default), 500 MIME parts, 50 nesting levels, and
  archives whose `mimetype` member would decompress to more than 1 KB. Over a limit means
  quarantine.
- **Spoof check**, on by default for new and existing incoming servers: mail whose From is an
  internal Odoo user but which failed Exchange Online's sender authentication (`compauth=fail`,
  or `dmarc=fail` without a composite pass) goes to quarantine instead of being posted as that
  user. A per-server switch turns it off.
- Every quarantined message writes one log line (reference and reason, no address) and adds one
  to a *Quarantined* count on the server form, visible to administrators.
- A message that kills the worker (memory or time limit) is quarantined after three attempts
  instead of being retried forever; a message that cannot even be quarantined no longer blocks
  the queue.
- A run that dies between the import and "mark as read" never imports the message twice, even
  without a `Message-Id`.

### Changed

- Incoming servers read the **Inbox only**; the *Folder* setting is removed. Sent Items, Drafts
  and other folders are never read. The upgrade log names servers that fetched another folder.
  The *Move to* folder may not be the Inbox, Sent Items, Drafts or Outbox.
- Mail sent through Graph always turns attachments into links above 2.5 MB (Graph's `sendMail`
  limit is 4 MB). Odoo 20 has no per-server size setting, and its 20 MB default would break it.
- `Retry-After` is capped at one hour.
- README: Exchange Online RBAC for Applications replaces the Application Access Policy steps,
  which Microsoft has superseded; `Mail.ReadWrite` only for inbound; never run production at
  debug log level; set the alias domain's catchall to an address that reaches a real mailbox,
  or replies to notifications bounce.
- Manifest version `0.3.0` in git; each package is stamped `<odoo>.0.0.3.0`.

### Development

- Leak gate (`tests/gate/`): Odoo, PostgreSQL and a TLS mock of Microsoft's hosts on a Docker
  network without internet, every role and surface, canaries searched in answers, database,
  filestore and debug log. It fails on 0.2.1 and on planted leaks. Three exceptions, listed in
  SECURITY.md; a scenario mails the shared mailbox directly to exercise the third.
- Unit tests and upgrade test (`tests/upgrade/`) on Odoo 18, 19 and 20, all in Docker with images
  pinned by digest (`tools/images.env`).
- `tools/pip-audit.sh`: CI fails on any advisory in the HTTP stack that is not in the reviewed
  list `tools/pip-audit-reviewed.json`.
- CI matrix over Odoo 18, 19 and 20, also on `release/**` branches; `actions/checkout` pinned by
  commit; ruff runs in Docker.
- `tools/build-release.sh <version>` builds the three packages; `--export <series> <dir>` writes
  one series' tree for a release-only branch.

## [0.2.1] — 2026-12-08

### Changed

- The repository moved to the Missivus GitHub organisation (github.com/Missivus/missivus-odoo); links updated. The old address redirects.
- ci: the CI workflow uses only GitHub-owned actions; no change to the addon.
- The GitHub Release now carries `missivus_mail_graph-0.2.1.zip`, the addon ready to unzip into your
  addons folder, and its SHA-256. GitHub builds it from the tag.
- Manifest version 19.0.0.2.1.

## [0.2.0] — 2026-08-26

Inbound mail. The addon is now the complete mail story for Odoo 19 Community on Microsoft 365:
send and receive through Microsoft Graph with application permissions and shared mailboxes.

### Added

- "Missivus — Microsoft Graph" server type on Incoming Mail Servers: fetches unread mail from a
  shared mailbox folder through Graph and hands the raw MIME to Odoo's native `message_process`
  (aliases, threading, catchall and bounce handling unchanged). Rides Odoo's existing fetchmail
  cron — no new cron, no relay, no extra dependency.
- Post-processing modes: mark as read (default) or move to a named folder (created on demand).
  Batch cap per run (default 50).
- Quarantine: a message Odoo cannot process is moved to the "Missivus Quarantine" folder
  (created on first use) and logged with its Graph message id and the exception class — never
  its content. The run continues with the remaining messages; a failed quarantine move leaves
  the message in place for the next run.
- Transient Graph/network errors abort the run cleanly; unprocessed messages stay unread.
- Graph client: list unread, fetch raw MIME, mark read, move, resolve/ensure folder, sharing
  the token cache, the 401 re-acquire and the error taxonomy of the send path.
- README: inbound walkthrough, `Mail.ReadWrite` application permission, and a troubleshooting
  section (alias domain / default From on Odoo 17+, `ErrorSendAsDenied`,
  `Test-ApplicationAccessPolicy`).

### Changed

- The four app-registration fields, their validation and the token test moved to a shared
  `missivus.graph.mixin` used by both Outgoing and Incoming Mail Servers. Field names and DB
  columns are unchanged — no migration.
- Manifest version 19.0.0.2.0.

## [0.1.0] — 2026-08-25

First release. The fifth Missivus platform, after
[Matomo](https://github.com/Solvetus/missivus-matomo),
[WordPress](https://github.com/Missivus/missivus-wordpress),
[Nextcloud](https://github.com/Missivus/missivus-nextcloud) and
[Ghost](https://github.com/Missivus/missivus-ghost) — and the first Python member of the family.

### Added

- `missivus_mail_graph` addon for Odoo 19 Community: a "Missivus — Microsoft Graph" authentication
  type on Outgoing Mail Servers that sends every outbound message through Microsoft Graph
  `sendMail` (raw MIME) with application permissions and a shared mailbox.
- Client-credentials token cache (per tenant/client, 120 s expiry margin, thread-safe, one
  re-acquire on 401).
- Permanent vs transient error mapping; transient failures (429, 5xx, network) are re-queued on
  Odoo's own mail cron with 2/4/8/16/32-minute backoff or the `Retry-After` value, five retries.
- "Test Connection" acquires a token and reports the Microsoft Entra error description.
- `from_filter` pinned to the sender mailbox on save so Odoo's standard routing picks the server.
- Docker Compose dev environment, ruff + Odoo test suite in GitHub Actions.

[0.3.2]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.3.2
[0.3.1]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.3.1
[0.3.0]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.3.0
[0.2.1]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.2.1
[0.2.0]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.2.0
[0.1.0]: https://github.com/Missivus/missivus-odoo/releases/tag/v0.1.0
