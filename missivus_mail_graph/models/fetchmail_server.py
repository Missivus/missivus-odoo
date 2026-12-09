# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Inbound mail from a shared mailbox's Inbox, through Odoo's own message_process.

Only the Inbox is listed. A message is read, marked read or moved only after it was listed there;
Sent Items and every other folder are never read. The only other folders addressed are the
quarantine folder and the optional "Move to" folder, as destinations, and the latter may not be
the Inbox, Sent Items, Drafts or Outbox.

Every message listed gets a row in missivus_inbound_message before it is downloaded, committed on
its own. The row counts attempts, so a message that kills the worker (memory or time limit) is
quarantined after MAX_ATTEMPTS runs instead of crash-looping, and it records "processed" in the
same transaction as the import, so a run that dies between import and "mark read" never imports
twice. The row is deleted once the message has left the unread Inbox.
"""

import datetime
import email
import email.policy
import functools
import io
import logging
import re
import zipfile

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import email_normalize

from .. import graph_client
from ..boundary import (
    SERIES,
    commit_progress,
    fetch_failure_text,
    log_failure,
    new_reference,
)
from ..graph_client import (
    PROTECTED_FOLDERS,
    QUARANTINE_FOLDER,
    GraphError,
    MessageTooLargeError,
    NotFoundError,
    PermanentDeliveryError,
    TransientDeliveryError,
)
from .missivus_graph_mixin import MISSIVUS_GRAPH, REQUIRED_GRAPH_FIELDS

_logger = logging.getLogger(__name__)

POST_PROCESS_MARK_READ = "mark_read"
POST_PROCESS_MOVE = "move"
DEACTIVATE_AFTER = datetime.timedelta(days=5)  # as core: general failures for this long
MAX_ATTEMPTS = 3  # runs that may try a message before it is quarantined unread
BACKOFF_RUNS = 24  # a message that cannot even be quarantined is retried every 24th run
FORGET_AFTER_DAYS = 30
# Exchange Online's documented limits: 250 MIME parts and an embedded depth of 30 (education
# service description). Ours are looser, so Odoo never refuses what Exchange delivered.
MAX_PARTS = 500
MAX_DEPTH = 50
MAX_CONTAINER_MIMETYPE = 1024  # bytes: Odoo reads an archive's "mimetype" member whole
DONE, SKIPPED = "done", "skipped"
CONTENT_TYPE_LINE = re.compile(rb"(?im)^content-type[ \t]*:")


def _auth_failed(header):
    """True if one Authentication-Results header says the sender failed authentication.

    Any failing header counts: a sender can add its own header claiming a pass, but cannot remove
    the one Exchange Online adds."""
    text = " ".join(str(header).split()).lower()
    if re.search(r"\bcompauth=fail\b", text):
        return True
    return bool(
        re.search(r"\bdmarc=fail\b", text)
        and not re.search(r"\bcompauth=(?:pass|softpass)\b", text)
    )


class FetchmailServer(models.Model):
    _name = "fetchmail.server"
    _inherit = ["fetchmail.server", "missivus.graph.mixin"]

    server_type = fields.Selection(
        selection_add=[(MISSIVUS_GRAPH, "Missivus — Microsoft Graph")],
        ondelete={MISSIVUS_GRAPH: "set default"},
    )
    missivus_sender = fields.Char(
        "Shared mailbox",
        help="Address of the shared mailbox whose Inbox is fetched, e.g. inbox@example.com. The "
        "app needs Mail.ReadWrite on it.",
    )
    missivus_post_process = fields.Selection(
        [(POST_PROCESS_MARK_READ, "Mark as read"), (POST_PROCESS_MOVE, "Move to folder")],
        "After processing",
        default=POST_PROCESS_MARK_READ,
        help="Applied only after Odoo imported the message. Messages that cannot be imported are "
        "moved to the 'Missivus Quarantine' folder whatever this says.",
    )
    missivus_move_folder = fields.Char(
        "Move to",
        help="Display name of a folder at the top of the mailbox; created if it does not exist. "
        "Not the Inbox, Sent Items, Drafts or Outbox.",
    )
    missivus_batch_cap = fields.Integer(
        "Messages per run",
        default=50,
        help="Maximum unread messages handled in one cron run. The rest wait for the next run.",
    )
    missivus_spoof_check = fields.Boolean(
        "Quarantine spoofed colleagues",
        default=True,
        help="Mail whose From is an internal Odoo user but which failed Microsoft's sender "
        "authentication (compauth=fail, or dmarc=fail without a composite pass) goes to "
        "quarantine instead of being posted as that user.",
    )
    missivus_max_message_mb = fields.Integer(
        "Largest message (MB)",
        default=40,
        help="Larger messages are not downloaded further and go to quarantine. Exchange Online "
        "accepts 36 MB by default.",
    )
    missivus_quarantine_count = fields.Integer(
        "Quarantined",
        default=0,
        copy=False,
        readonly=True,
        groups="base.group_system",
        help="Messages moved to the 'Missivus Quarantine' folder. Each one has a line in the "
        "server log with its reference and reason.",
    )

    def init(self):
        self.env.cr.execute(
            """
            CREATE TABLE IF NOT EXISTS missivus_inbound_message (
                server_id integer NOT NULL REFERENCES fetchmail_server(id) ON DELETE CASCADE,
                graph_id varchar NOT NULL,
                attempts integer NOT NULL DEFAULT 0,
                processed boolean NOT NULL DEFAULT false,
                create_date timestamp NOT NULL DEFAULT (now() at time zone 'UTC'),
                PRIMARY KEY (server_id, graph_id)
            )
            """
        )

    @api.depends("server_type")
    def _compute_server_type_info(self):
        graph = self.filtered(lambda s: s.server_type == MISSIVUS_GRAPH)
        graph.server_type_info = self.env._(
            "Fetch unread mail from a shared mailbox's Inbox through Microsoft Graph with "
            "application permissions. No IMAP host, no user login: the app registration "
            "authenticates with its client secret."
        )
        super(FetchmailServer, self - graph)._compute_server_type_info()

    @api.onchange("server_type")
    def onchange_server_type(self):
        if self.server_type == MISSIVUS_GRAPH:
            self.port = 0
            self.server = False
            self.is_ssl = False
        else:
            super().onchange_server_type()

    @api.constrains(
        "server_type",
        "missivus_post_process",
        "missivus_move_folder",
        "missivus_batch_cap",
        "missivus_max_message_mb",
        *(name for name, _label in REQUIRED_GRAPH_FIELDS),
    )
    def _check_missivus_graph(self):
        graph = self.filtered(lambda s: s.server_type == MISSIVUS_GRAPH)
        graph._missivus_check_config()
        for server in graph:
            if server.missivus_batch_cap <= 0:
                raise ValidationError(self.env._("Messages per run must be greater than zero."))
            if not 1 <= server.missivus_max_message_mb <= 150:
                raise ValidationError(
                    self.env._("The largest message must be between 1 and 150 MB.")
                )
            if (
                server.missivus_post_process == POST_PROCESS_MOVE
                and not (server.missivus_move_folder or "").strip()
            ):
                raise ValidationError(self.env._("'Move to folder' needs a target folder name."))

    def button_confirm_login(self):
        graph = self.filtered(lambda s: s.server_type == MISSIVUS_GRAPH)
        if self - graph:
            super(FetchmailServer, self - graph).button_confirm_login()
        result = True
        for server in graph:
            result = server._missivus_admin_test(
                "testing the incoming server", server._missivus_probe
            )
            if result["params"]["type"] != "success":
                return result
            server.write({"state": "done"})
        return result

    def _missivus_probe(self):
        """A fresh token, then the Inbox itself: proves the mailbox and the read permission."""
        self._missivus_token_test()
        graph_client.well_known_folder_id(
            self.sudo().missivus_sender.strip(), graph_client.INBOX, *self._missivus_creds()
        )
        return self.env._(
            "Token acquired and the shared mailbox's Inbox opened. The server is confirmed."
        )

    # ------------------------------------------------------------------
    # Entry points: 19 and later call _fetch_mail; 18 has only fetch_mail
    # ------------------------------------------------------------------
    def _fetch_mail(self, batch_limit=50):
        graph = self.filtered(lambda s: s.server_type == MISSIVUS_GRAPH)
        result_exception = None
        if self - graph:
            result_exception = super(FetchmailServer, self - graph)._fetch_mail(batch_limit)
        for server in graph.with_context(fetchmail_cron_running=True):
            exc = server._missivus_fetch_server(batch_limit)
            result_exception = result_exception or exc
        return result_exception

    if SERIES < 19:

        def fetch_mail(self, raise_exception=True):
            graph = self.filtered(lambda s: s.server_type == MISSIVUS_GRAPH)
            if self - graph:
                super(FetchmailServer, self - graph).fetch_mail(raise_exception=raise_exception)
            failure = None
            for server in graph.with_context(fetchmail_cron_running=True):
                failure = server._missivus_fetch_server(50) or failure
            if failure is not None and raise_exception:
                raise failure
            return True

    # ------------------------------------------------------------------
    # One server's run
    # ------------------------------------------------------------------
    def _missivus_lock(self):
        """Lock this server's row for the run, or say it is busy. Referencing rows stay
        possible (NO KEY), so the import may still point mail at the server."""
        self.env.cr.execute(
            "SELECT id FROM fetchmail_server WHERE id = %s AND state = 'done' AND server_type = %s "
            "FOR NO KEY UPDATE SKIP LOCKED",
            [self.id, MISSIVUS_GRAPH],
        )
        return bool(self.env.cr.fetchone())

    def _missivus_fetch_server(self, batch_limit):
        """Fetch one server. Returns None, or a UserError holding only the generic text."""
        self.ensure_one()
        if not self._missivus_lock():
            _logger.info("Missivus: skip incoming server id %d (unavailable)", self.id)
            return None
        mailbox = self.sudo().missivus_sender.strip()
        creds = self._missivus_creds()
        cap = max(1, min(self.missivus_batch_cap, batch_limit))
        counts = {"fetched": 0, "imported": 0, "quarantined": 0, "failed": 0}
        error = None
        message_cr = None
        try:
            message_cr = self.env.registry.cursor()
            menv = self.env(cr=message_cr)
            process = functools.partial(
                menv["mail.thread"]
                .with_context(default_fetchmail_server_id=self.id)
                .message_process,
                self.object_id.model,
                save_original=self.original,
                strip_attachments=not self.attach,
            )
            target_id = self._missivus_move_target(mailbox, creds)
            run = {"quarantine": None, "target": target_id, "counts": counts}
            self._missivus_forget_old(menv)
            handled = 0
            for graph_id in graph_client.iter_unread_inbox_ids(mailbox, min(cap, 100), *creds):
                outcome = self._missivus_handle(menv, process, mailbox, graph_id, creds, run)
                if outcome == SKIPPED:
                    continue
                handled += 1
                if handled >= cap or not commit_progress(menv, 0):
                    break
            if "error_message" in self._fields:
                self.error_date = False
                self.error_message = False
        except Exception as exc:  # noqa: BLE001 - every failure gets the same treatment
            error = exc
        finally:
            if message_cr is not None:
                message_cr.close()
        failure = None
        if error is not None:
            reference = log_failure("fetching", error)
            text = fetch_failure_text(self.env, reference)
            failure = UserError(text)
            if "error_message" in self._fields:
                if not self.error_date:
                    self.error_date = fields.Datetime.now()
                    self.error_message = text
                elif self.error_date < fields.Datetime.now() - DEACTIVATE_AFTER:
                    self.set_draft()
                    self.env["ir.cron"]._notify_admin(
                        f"Deactivating Missivus incoming server id {self.id} (too many failures)"
                    )
        _logger.info(
            "Missivus: incoming server id %d: %d fetched, %d imported, %d quarantined, %d failed",
            self.id,
            counts["fetched"],
            counts["imported"],
            counts["quarantined"],
            counts["failed"],
        )
        self.write({"date": fields.Datetime.now()})
        self.env.cr.commit()
        commit_progress(self.env, 1)
        return failure

    def _missivus_move_target(self, mailbox, creds):
        if self.missivus_post_process != POST_PROCESS_MOVE:
            return None
        target_id = graph_client.ensure_folder(mailbox, self.missivus_move_folder.strip(), *creds)
        for name in PROTECTED_FOLDERS:
            if graph_client.well_known_folder_id(mailbox, name, *creds) == target_id:
                raise PermanentDeliveryError(
                    "check the Move to folder",
                    code="ProtectedFolder",
                    detail="The 'Move to' folder is the Inbox, Sent Items, Drafts or Outbox.",
                )
        return target_id

    # ------------------------------------------------------------------
    # One message
    # ------------------------------------------------------------------
    def _missivus_claim(self, cr, graph_id):
        """Count one more attempt, committed before anything is downloaded."""
        cr.execute(
            """
            INSERT INTO missivus_inbound_message (server_id, graph_id, attempts)
            VALUES (%s, %s, 1)
            ON CONFLICT (server_id, graph_id)
            DO UPDATE SET attempts = missivus_inbound_message.attempts + 1
            RETURNING attempts, processed
            """,
            [self.id, graph_id],
        )
        attempts, processed = cr.fetchone()
        cr.commit()
        return attempts, processed

    def _missivus_forget(self, cr, graph_id):
        cr.execute(
            "DELETE FROM missivus_inbound_message WHERE server_id = %s AND graph_id = %s",
            [self.id, graph_id],
        )
        cr.commit()

    def _missivus_forget_old(self, menv):
        menv.cr.execute(
            "DELETE FROM missivus_inbound_message WHERE server_id = %s "
            "AND create_date < (now() at time zone 'UTC') - make_interval(days => %s)",
            [self.id, FORGET_AFTER_DAYS],
        )
        menv.cr.commit()

    def _missivus_handle(self, menv, process, mailbox, graph_id, creds, run):
        counts = run["counts"]
        attempts, processed = self._missivus_claim(menv.cr, graph_id)
        if attempts > MAX_ATTEMPTS + 3 and attempts % BACKOFF_RUNS:
            return SKIPPED  # quarantine keeps failing: try again every BACKOFF_RUNS-th run
        if processed:
            self._missivus_post_process(menv, mailbox, graph_id, creds, run)
            return DONE
        if attempts > MAX_ATTEMPTS:
            self._missivus_quarantine(menv, mailbox, graph_id, creds, run, "failed every attempt")
            return DONE
        try:
            raw = graph_client.fetch_raw_mime(
                mailbox, graph_id, self.missivus_max_message_mb * 1024 * 1024, *creds
            )
        except NotFoundError:
            self._missivus_forget(menv.cr, graph_id)  # moved or deleted since it was listed
            return SKIPPED
        except MessageTooLargeError:
            self._missivus_quarantine(menv, mailbox, graph_id, creds, run, "too large")
            return DONE
        counts["fetched"] += 1
        reason = self._missivus_screen(raw)
        if reason:
            self._missivus_quarantine(menv, mailbox, graph_id, creds, run, reason)
            return DONE
        try:
            process(message=raw)
            menv.cr.execute(
                "UPDATE missivus_inbound_message SET processed = true "
                "WHERE server_id = %s AND graph_id = %s",
                [self.id, graph_id],
            )
            commit_progress(menv, 1)
        except Exception as exc:  # noqa: BLE001 - same breadth as the native loop
            menv.cr.rollback()
            counts["failed"] += 1
            self._missivus_quarantine(
                menv, mailbox, graph_id, creds, run, f"import failed ({exc.__class__.__name__})"
            )
            return DONE
        counts["imported"] += 1
        self._missivus_post_process(menv, mailbox, graph_id, creds, run)
        return DONE

    def _missivus_screen(self, raw):
        """Why a message must not reach message_process, or None. Never raises."""
        if len(CONTENT_TYPE_LINE.findall(raw)) > MAX_PARTS:
            return "too many MIME parts"
        try:
            message = email.message_from_bytes(raw, policy=email.policy.compat32)
            stack, parts = [(message, 1)], 0
            while stack:
                part, depth = stack.pop()
                parts += 1
                if depth > MAX_DEPTH:
                    return "MIME nested too deep"
                if parts > MAX_PARTS:
                    return "too many MIME parts"
                payload = part.get_payload()
                if isinstance(payload, list):
                    stack.extend((child, depth + 1) for child in payload)
                    continue
                data = part.get_payload(decode=True) or b""
                if data[:4] == b"PK\x03\x04" and not self._missivus_archive_ok(data):
                    return "archive with an oversized mimetype member"
            if self.missivus_spoof_check and self._missivus_spoofed(message):
                return "internal sender failed authentication"
        except Exception as exc:  # noqa: BLE001 - unreadable is a reason, not a crash
            return f"unreadable MIME ({exc.__class__.__name__})"
        return None

    @staticmethod
    def _missivus_archive_ok(data):
        """Odoo's mimetype sniffing reads an archive's "mimetype" member whole: refuse one that
        would decompress to more than a few bytes."""
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                info = next((i for i in archive.infolist() if i.filename == "mimetype"), None)
                return info is None or info.file_size <= MAX_CONTAINER_MIMETYPE
        except (zipfile.BadZipFile, ValueError, OSError):
            return True  # not an archive Odoo can open either

    def _missivus_spoofed(self, message):
        sender = email_normalize(str(message.get("From") or ""))
        if not sender:
            return False
        internal = (
            self.env["res.users"]
            .sudo()
            .search_count([("email_normalized", "=", sender), ("share", "=", False)], limit=1)
        )
        if not internal:
            return False
        return any(_auth_failed(h) for h in message.get_all("Authentication-Results") or [])

    def _missivus_post_process(self, menv, mailbox, graph_id, creds, run):
        """Only reached once the import is committed. A transient error aborts the run (the row
        says processed, so the next run only retries this step); a permanent one is logged."""
        try:
            if run["target"]:
                graph_client.move_message(mailbox, graph_id, run["target"], *creds)
            else:
                graph_client.mark_read(mailbox, graph_id, *creds)
        except TransientDeliveryError:
            raise
        except NotFoundError:
            pass
        except GraphError as exc:
            log_failure("marking a fetched message", exc)
            return
        self._missivus_forget(menv.cr, graph_id)

    def _missivus_quarantine(self, menv, mailbox, graph_id, creds, run, reason):
        """Move a message to the quarantine folder unread. Never raises; one log line either way,
        with a reference and the reason, and no address."""
        reference = new_reference()
        try:
            if not run["quarantine"]:
                run["quarantine"] = graph_client.ensure_folder(mailbox, QUARANTINE_FOLDER, *creds)
            graph_client.move_message(mailbox, graph_id, run["quarantine"], *creds)
        except GraphError as exc:
            log_failure(f"quarantining a message ({reason})", exc, reference)
            return False
        _logger.warning(
            "Missivus: message quarantined (reference: %s; reason: %s)", reference, reason
        )
        self._missivus_forget(menv.cr, graph_id)
        run["counts"]["quarantined"] += 1
        self.missivus_quarantine_count += 1
        return True
