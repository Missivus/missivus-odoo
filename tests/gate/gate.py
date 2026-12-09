# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The negative gate. Runs inside the Odoo container, against the server on 127.0.0.1:8069.

Makes sending and fetching fail in every way the mock knows, as an anonymous visitor, a portal
user, an internal user, an Access Rights administrator and a Settings administrator, then looks
for the canaries everywhere they could have ended up: every response, the database, the
filestore and the log. Exit 0 = passed, 1 = failed, 2 = the rig itself broke.

The pass rules are the brief's, with exactly three exceptions:
  - the configured secret may exist in its two database columns;
  - Odoo's own "successfully sent" log line names the sender mailbox;
  - Odoo's own mail gateway line, logger odoo.addons.mail.models.mail_thread, level INFO, message
    starting "Routing mail from", names the mailbox when mail is sent straight to it.
Any other line naming the mailbox fails.

GATE_LANG=fr_FR (or pt_PT, es_ES, it_IT, de_DE) runs the same gate with that language installed and
set on the administrator, the internal, the portal and the Access Rights user. Every failure an
internal user or the administrator is shown must then carry the addon's translated generic text,
and still exactly one reference that matches exactly one log line. The log stays English.
"""

import json
import os
import re
import sys
import time

import psycopg2
import requests

GATE = json.load(open("/gate/gate.json"))
BASE = "http://127.0.0.1:8069"
DB = "gate"
EVIDENCE = "/shared/evidence"
SERIES = None  # set from the server

SECRET_A, SECRET_B = GATE["secret"].split("~")
MAILBOX_LOCAL = GATE["mailbox"].split("@")[0]
SECRETS = {
    "SECRET (first half)": SECRET_A,
    "SECRET (second half)": SECRET_B,
    "access token": GATE["token"],
}
# Nothing but the administrator's own connection test may show these.
PRIVATE = {
    **SECRETS,
    "BODY canary": GATE["body"],
    "tenant ID": GATE["tenant"],
    "client ID": GATE["client"],
    "sender mailbox": MAILBOX_LOCAL,
    "correlation ID": GATE["correlation"],
    "Microsoft JSON": GATE["jsonkey"],
}
# The word is translated with the generic text; the log line always says "reference".
REFERENCE = re.compile(
    r"(?:reference|referência|référence|referencia|riferimento|Referenz)\s*:\s*([0-9a-f]{8})"
)
MISSIVUS_LINE = r"^.*Missivus: .*\(reference: {}[;)].*$"
# Exception 2: Odoo's own success line, "Mail (mail.mail) with ID ... from <sender> ... sent".
SUCCESS_LINE = re.compile(r"Mail \(mail\.mail\) with ID .* successfully sent$")
# Exception 3: Odoo's mail gateway, "<date> <time> <pid> INFO <db> <logger>: Routing mail from ...".
ROUTING_LINE = re.compile(
    r"^\S+ \S+ \d+ INFO \S+ odoo\.addons\.mail\.models\.mail_thread: Routing mail from "
)

LANG = os.environ.get("GATE_LANG", "")


def translations(lang):
    """The addon's msgstr for the texts the localized gate looks for, from the addon's own .po."""
    if not lang:
        return {}
    text = open(f"/mnt/addons/missivus_mail_graph/i18n/{lang.split('_')[0]}.po").read()
    found = {}
    for block in text.split("\n\n"):
        parts = re.findall(r'^(msgid|msgstr) ((?:".*"\n?)+)', block, re.M)
        strings = {k: "".join(re.findall(r'"(.*)"', v)).replace("\\n", "\n") for k, v in parts}
        found[strings.get("msgid", "")] = strings.get("msgstr", "")
    details = "An administrator can find the details in the Odoo server log (reference: %s)."
    send = f"The email could not be sent. {details}"
    fetch = f"Fetching email failed. {details}"
    wrapper = "%(detail)s\n\n(reference: %(reference)s)"
    for msgid in (send, fetch, wrapper):
        # Checked before the gate starts counting: an English msgstr would pass every check below.
        if not found.get(msgid) or found[msgid] == msgid:
            print(f"GATE BROKE: {lang} has no translation of {msgid!r}")
            sys.exit(2)
    return {
        # What precedes the reference code: the whole generic sentence, up to "%s".
        "generic": [found[send].split("%s")[0], found[fetch].split("%s")[0]],
        "english": [send.split("%s")[0], fetch.split("%s")[0]],
        # "(référence : " in French: the line that introduces the admin test's reference.
        "wrapper": found[wrapper].split("%(reference)s")[0].split("\n")[-1],
    }


TRANSLATED = translations(LANG)
CLIENTS = []
localized = 0  # checks that a text was in GATE_LANG
failures = 0
checks = 0
shown = []  # (where, reference) pairs a user was shown


def check(ok, what):
    global failures, checks
    checks += 1
    if not ok:
        failures += 1
        print(f"  FAIL  {what}")
    return ok


def clean(text, needles, where):
    for name, needle in needles.items():
        at = text.lower().find(needle.lower())
        excerpt = ""
        if at >= 0:
            excerpt = ": …" + re.sub(r"\s+", " ", text[max(0, at - 80) : at + 60]) + "…"
        check(at < 0, f"{name} found in {where}{excerpt}")


def section(title):
    print(f"\n== {title}")


def save(scenario, where, text):
    folder = os.path.join(EVIDENCE, scenario)
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r"[^a-z0-9]+", "-", where.lower()).strip("-")
    with open(os.path.join(folder, name + ".txt"), "w") as handle:
        handle.write(text)


def log_text():
    return open("/shared/odoo.log", errors="replace").read()


def one_log_line(reference, where, text):
    lines = re.findall(MISSIVUS_LINE.format(reference), text, re.M)
    check(len(lines) == 1, f"{where}: reference {reference} has exactly one Missivus log line")


def readable(text):
    """The text as a person reads it: JSON answers escape every accented letter."""
    try:
        return json.dumps(json.loads(text), ensure_ascii=False)
    except ValueError:
        return text


def surface(scenario, where, text, failed=False):
    """A surface anyone but the admin's connection test sees: no private value at all, and a
    failure shown must carry one reference that matches one log line."""
    save(scenario, where, text)
    clean(text, PRIVATE, f"{scenario} / {where}")
    if failed:
        found = sorted(set(REFERENCE.findall(readable(text))))
        if check(len(found) == 1, f"{scenario} / {where}: one reference shown ({found})"):
            shown.append((f"{scenario} / {where}", found[0]))
        if TRANSLATED and not where.startswith("visitor"):
            global localized
            localized += 1
            plain = readable(text).replace("\\n", "\n")
            check(
                any(prefix in plain for prefix in TRANSLATED["generic"])
                and not any(english in plain for english in TRANSLATED["english"]),
                f"{scenario} / {where}: the generic text is in {LANG}, not in English",
            )


def admin_test(scenario, where, text, expect):
    """The admin's connection test: full detail, secrets redacted."""
    save(scenario, where, text)
    clean(text, SECRETS, f"{scenario} / {where} (admin test)")
    for needle in expect:
        check(needle in text, f"{scenario} / {where} (admin test) shows {needle!r}")
    found = sorted(set(REFERENCE.findall(readable(text))))
    if found:
        shown.append((f"{scenario} / {where}", found[0]))
        if TRANSLATED:
            global localized
            localized += 1
            check(
                TRANSLATED["wrapper"] in readable(text),
                f"{scenario} / {where} (admin test): the reference is introduced in {LANG}",
            )


class Client:
    def __init__(self, who):
        self.who = who
        self.http = requests.Session()
        self.lang = ""  # set once GATE_LANG is installed

    def json(self, path, params=None):
        resp = self.http.post(
            BASE + path,
            json={"jsonrpc": "2.0", "method": "call", "id": 1, "params": params or {}},
            timeout=300,
        )
        return resp.text, (
            resp.json()
            if resp.headers.get("Content-Type", "").startswith("application/json")
            else None
        )

    def login(self, login, password):
        text, data = self.json(
            "/web/session/authenticate", {"db": DB, "login": login, "password": password}
        )
        if not data or "result" not in data:
            print(f"Could not log in as {login}: {text[:300]}")
            sys.exit(2)

    def call(self, model, method, *args, **kwargs):
        if self.lang:
            # As the web client does: every call carries the user's language in its context.
            kwargs["context"] = {"lang": self.lang, **kwargs.get("context", {})}
        return self.json(
            f"/web/dataset/call_kw/{model}/{method}",
            {"model": model, "method": method, "args": list(args), "kwargs": kwargs},
        )

    def page(self, path, data=None):
        if data is None:
            resp = self.http.get(BASE + path, timeout=300)
        else:
            resp = self.http.post(BASE + path, data=data, timeout=300)
        return resp.status_code, resp.text


def result(answer, where):
    data = answer[1] if isinstance(answer, tuple) else answer
    if not data or "result" not in data:
        print(f"Unexpected answer for {where}: {json.dumps(data)[:500]}")
        sys.exit(2)
    return data["result"]


def csrf(text):
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    return match.group(1) if match else ""


def db():
    connection = psycopg2.connect(host="db", user="odoo", password="odoo", dbname=DB)
    connection.autocommit = True
    return connection


def set_scenario(name, admin):
    with open("/shared/scenario", "w") as handle:
        handle.write(name)
    admin.page("/gate/reset")


def journal(name="journal"):
    return open(f"/shared/{name}").read()


# ---------------------------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------------------------
def setup(admin):
    section("Setup")
    admin.login("admin", "admin")
    global SERIES
    SERIES = int(
        result(admin.json("/web/webclient/version_info")[1], "version")["server_version_info"][0]
    )
    print(f"  Odoo {SERIES}")
    company_id = result(admin.call("res.company", "search", []), "company")[0]
    admin.call("res.company", "write", [company_id], {"email": "owner@gate.test"})
    admin.call("res.users", "write", [2], {"email": "admin@gate.test"})
    domain = MAILBOX_LOCAL and GATE["mailbox"].split("@")[1]
    alias = result(
        admin.call("mail.alias.domain", "create", {"name": domain, "default_from": MAILBOX_LOCAL}),
        "alias domain",
    )
    admin.call("res.company", "write", [company_id], {"alias_domain_id": alias})
    for key, value in (
        ("auth_signup.reset_password", "True"),
        ("auth_signup.invitation_scope", "b2c"),
    ):
        admin.call("ir.config_parameter", "set_param", key, value)

    groups = {}
    for xmlid in (
        "base.group_user",
        "base.group_portal",
        "base.group_erp_manager",
        "base.group_partner_manager",
    ):
        module, name = xmlid.split(".")
        rows = result(
            admin.call(
                "ir.model.data",
                "search_read",
                [("module", "=", module), ("name", "=", name)],
                fields=["res_id"],
            ),
            xmlid,
        )
        groups[xmlid] = rows[0]["res_id"]
    if LANG:
        lang_id = result(
            admin.call("res.lang", "search", [("code", "=", LANG)], context={"active_test": False}),
            "language",
        )[0]
        wizard = result(
            admin.call("base.language.install", "create", {"lang_ids": [(6, 0, [lang_id])]}),
            "language wizard",
        )
        result(admin.call("base.language.install", "lang_install", [wizard]), "language install")
        admin.call("res.users", "write", [2], {"lang": LANG})
        admin.login("admin", "admin")  # the session's language is read at login
        for client in CLIENTS:
            client.lang = LANG
        print(f"  users and administrator in {LANG}")
    group_field = "group_ids" if SERIES >= 19 else "groups_id"
    users = {}
    for login, group_xmlids in (
        ("internal", ["base.group_user"]),
        ("portal", ["base.group_portal"]),
        ("access", ["base.group_user", "base.group_erp_manager", "base.group_partner_manager"]),
    ):
        users[login] = result(
            admin.call(
                "res.users",
                "create",
                {
                    "name": f"Gate {login}",
                    "login": login,
                    "password": f"gate-{login}-pw",
                    "email": f"{login}@gate.test",
                    group_field: [(6, 0, [groups[x] for x in group_xmlids])],
                    **({"lang": LANG} if LANG else {}),
                },
                context={"no_reset_password": True},
            ),
            login,
        )
    recipient = result(
        admin.call("res.partner", "create", {"name": "Recipient", "email": "someone@gate.test"}),
        "recipient",
    )

    fields = result(admin.call("ir.mail_server", "fields_get", attributes=["type"]), "fields")
    secret_field = (
        "missivus_client_secret_input"
        if "missivus_client_secret_input" in fields
        else "missivus_client_secret"
    )
    graph = {
        "missivus_tenant_id": GATE["tenant"],
        "missivus_client_id": GATE["client"],
        secret_field: GATE["secret"],
        "missivus_sender": GATE["mailbox"],
    }
    spec = {
        name: {}
        for name, info in fields.items()
        if info["type"] not in ("one2many", "many2many", "many2one")
    }
    text, data = admin.call(
        "ir.mail_server",
        "web_save",
        [],
        dict(graph, name="Gate Graph", smtp_authentication="missivus_graph", sequence=1),
        specification=spec,
    )
    server_id = result(data, "outgoing server")[0]["id"]
    save("setup", "admin-web-save-outgoing", text)
    clean(text, SECRETS, "setup / the outgoing server's save response")

    fetch_fields = result(
        admin.call("fetchmail.server", "fields_get", attributes=["type"]), "fields"
    )
    fetch_spec = {
        n: {}
        for n, i in fetch_fields.items()
        if i["type"] not in ("one2many", "many2many", "many2one")
    }
    model_id = result(admin.call("ir.model", "search", [("model", "=", "res.partner")]), "model")[0]
    text, data = admin.call(
        "fetchmail.server",
        "web_save",
        [],
        dict(graph, name="Gate inbound", server_type="missivus_graph", object_id=model_id),
        specification=fetch_spec,
    )
    fetch_id = result(data, "incoming server")[0]["id"]
    save("setup", "admin-web-save-incoming", text)
    clean(text, SECRETS, "setup / the incoming server's save response")
    with db() as connection, connection.cursor() as cr:
        cr.execute("UPDATE fetchmail_server SET state = 'done' WHERE id = %s", [fetch_id])

    partners = {
        row["login"]: row["partner_id"][0]
        for row in result(
            admin.call(
                "res.users",
                "search_read",
                [("login", "in", ["internal", "portal"])],
                fields=["login", "partner_id"],
            ),
            "partners",
        )
    }
    return {
        "internal_partner": partners["internal"],
        "portal_partner": partners["portal"],
        "server": server_id,
        "fetch": fetch_id,
        "users": users,
        "recipient": recipient,
        "fields": fields,
        "fetch_fields": fetch_fields,
    }


# ---------------------------------------------------------------------------------------------
# One scenario through every surface
# ---------------------------------------------------------------------------------------------
FAILS = {
    # scenario: what the admin's test must show, for a Microsoft that answered at all
    "token-401": ["AADSTS7000215", "***redacted***"],
    "straddle": ["AADSTS7000215"],
    "token-302": ["302"],
    "token-307": ["307"],
    "token-garbage": [],
    "graph-403": ["ErrorAccessDenied"],
    "graph-429": ["429"],
    "graph-500-html": ["500"],
    "graph-302": ["302"],
    "graph-307": ["307"],
    "down": [],
    "tls-bad": [],
}
# Failures that hit Graph, not the token: the connection test only asks for a token.
GRAPH_ONLY = {"graph-403", "graph-429", "graph-500-html", "graph-302", "graph-307"}
TRANSIENT = {"graph-429", "graph-500-html", "down", "tls-bad"}


def run_scenario(name, ctx, admin, internal, portal, access, visitor):
    section(name)
    set_scenario(name, admin)
    stamp = str(int(time.time() * 1000))[-8:]

    # Anonymous visitor: reset password, sign-up, the website contact form, a careless route.
    code, page = visitor.page("/web/reset_password")
    code, page = visitor.page(
        "/web/reset_password", {"login": "internal", "csrf_token": csrf(page)}
    )
    surface(name, "visitor reset password page", page)
    code, page = visitor.page("/web/signup")
    code, page = visitor.page(
        "/web/signup",
        {
            "login": f"signup{stamp}@visitor.test",
            "name": "Visitor",
            "password": "visitor-pw-1",
            "confirm_password": "visitor-pw-1",
            "csrf_token": csrf(page),
        },
    )
    surface(name, "visitor sign-up page", page)
    visitor.http.cookies.clear()
    code, page = visitor.page("/contactus")
    hidden = dict(
        re.findall(r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', page)
    )
    code, page = visitor.page(
        "/website/form/mail.mail",
        {
            **hidden,
            "email_from": "visitor@visitor.test",
            "subject": "Website form",
            "description": "Hello",
        },
    )
    surface(name, "visitor website form", page)
    code, page = visitor.page("/gate/public-send")
    surface(name, "visitor careless public route", page, failed=True)

    # Internal user: a chatter message to a follower, the queue runs, then everything the
    # user can read about the failure.
    admin.call(
        "res.partner",
        "message_post",
        [ctx["recipient"]],
        body=f"Internal note {stamp}",
        message_type="comment",
        subtype_xmlid="mail.mt_comment",
        partner_ids=[ctx["recipient"]],
        author_id=ctx["internal_partner"],
    )
    result(admin.json("/gate/admin/mail-queue")[1], "mail queue")
    text, data = internal.call(
        "mail.notification",
        "search_read",
        [],
        fields=["failure_reason", "failure_type", "notification_status"],
    )
    rows = result(data, "internal notifications")
    surface(name, "internal mail.notification RPC", text)
    for row in rows:
        if row.get("failure_reason"):
            surface(name, "internal failure popup text", row["failure_reason"], failed=True)
            break
    text, data = internal.call(
        "mail.message", "search_read", [("model", "=", "res.partner")], fields=[]
    )
    surface(name, "internal mail.message RPC", text)
    text, _data = internal.json("/gate/user-send")
    surface(name, "internal careless JSON route", text, failed=True)

    # Portal user: a message they authored fails; what can they read?
    admin.call(
        "res.partner",
        "message_post",
        [ctx["portal_partner"]],
        body=f"Portal message {stamp}",
        message_type="comment",
        subtype_xmlid="mail.mt_comment",
        partner_ids=[ctx["recipient"]],
        author_id=ctx["portal_partner"],
    )
    result(admin.json("/gate/admin/mail-queue")[1], "mail queue")
    text, _data = portal.call(
        "mail.notification", "search_read", [], fields=["failure_reason", "failure_type"]
    )
    surface(name, "portal mail.notification RPC", text)
    text, _data = portal.call("mail.message", "search_read", [], fields=[])
    surface(name, "portal mail.message RPC", text)

    # Access Rights administrator (not Settings): creating a user sends the invitation now.
    group_field = "group_ids" if SERIES >= 19 else "groups_id"
    text, _data = access.call(
        "res.users",
        "web_save",
        [],
        {
            "name": f"Invitee {stamp}",
            "login": f"invitee{stamp}@gate.test",
            "email": f"invitee{stamp}@gate.test",
        },
        specification={"id": {}},
    )
    surface(name, "access admin creates a user", text)
    del group_field

    # Settings administrator: a portal invitation, the outbox, the incoming server.
    partner = result(
        admin.call(
            "res.partner", "create", {"name": f"Portal {stamp}", "email": f"p{stamp}@gate.test"}
        ),
        "partner",
    )
    text, data = admin.call(
        "portal.wizard",
        "create",
        {"partner_ids": [(6, 0, [partner])]},
        context={"active_ids": [partner], "active_model": "res.partner"},
    )
    if data and "result" in data:
        wizard_users = result(
            admin.call("portal.wizard", "read", [data["result"]], ["user_ids"]), "wizard users"
        )[0]["user_ids"]
        text, _data = admin.call("portal.wizard.user", "action_grant_access", wizard_users[:1])
    surface(name, "admin portal invitation", text)
    text, _data = admin.call(
        "mail.mail", "search_read", [], fields=["failure_reason", "state", "failure_type"]
    )
    surface(name, "admin Technical Emails", text)

    # The admin's tests: full detail, secrets redacted.
    expect = FAILS[name] if name not in GRAPH_ONLY else []
    text, _data = admin.call("ir.mail_server", "test_smtp_connection", [ctx["server"]])
    admin_test(name, "admin Test Connection", text, expect)
    if "action_missivus_send_test_email" in json.dumps(ctx.get("methods", [])):
        text, _data = admin.call(
            "ir.mail_server", "action_missivus_send_test_email", [ctx["server"]]
        )
        admin_test(name, "admin Send test email", text, FAILS[name])
    text, _data = admin.call("fetchmail.server", "button_confirm_login", [ctx["fetch"]])
    admin_test(name, "admin incoming Test and Confirm", text, expect)

    # Inbound: the cron's fetch, then what is stored and the admin's Fetch Now.
    with db() as connection, connection.cursor() as cr:
        cr.execute("UPDATE fetchmail_server SET state = 'done' WHERE id = %s", [ctx["fetch"]])
    admin.json("/gate/admin/fetch")
    if "error_message" in ctx["fetch_fields"]:
        text, data = admin.call("fetchmail.server", "read", [ctx["fetch"]], ["error_message"])
        message = result(data, "error message")[0].get("error_message") or ""
        surface(name, "admin incoming server last error", text, failed=bool(message))
    text, _data = admin.call("fetchmail.server", "fetch_mail", [ctx["fetch"]])
    surface(name, "admin Fetch Now", text, failed='"error"' in text)


def secrets_in_records(admin, ctx):
    section("The secret, read back by the administrator")
    spec = {
        n: {}
        for n, i in ctx["fields"].items()
        if i["type"] not in ("one2many", "many2many", "many2one")
    }
    text, _data = admin.call("ir.mail_server", "web_read", [ctx["server"]], specification=spec)
    save("secret", "admin web_read outgoing", text)
    clean(text, SECRETS, "the outgoing server form as the admin loads it")
    text, _data = admin.call("ir.mail_server", "read", [ctx["server"]], ["missivus_client_secret"])
    save("secret", "admin read outgoing secret", text)
    clean(text, SECRETS, "an admin RPC read of missivus_client_secret")
    text, _data = admin.call(
        "ir.mail_server", "export_data", [ctx["server"]], ["missivus_client_secret"]
    )
    save("secret", "admin export outgoing secret", text)
    clean(text, SECRETS, "an admin export of missivus_client_secret")
    text, _data = admin.call("fetchmail.server", "read", [ctx["fetch"]], ["missivus_client_secret"])
    save("secret", "admin read incoming secret", text)
    clean(text, SECRETS, "an admin RPC read of the incoming server's secret")


def database():
    section("Database")
    allowed_secret = {
        ("ir_mail_server", "missivus_client_secret"),
        ("fetchmail_server", "missivus_client_secret"),
    }
    # Where the tenant, the client and the mailbox are configured: an extra check, stricter
    # than the brief, that they are nowhere else.
    configured = {
        ("ir_mail_server", "missivus_tenant_id"),
        ("ir_mail_server", "missivus_client_id"),
        ("ir_mail_server", "missivus_sender"),
        ("ir_mail_server", "from_filter"),
        ("fetchmail_server", "missivus_tenant_id"),
        ("fetchmail_server", "missivus_client_id"),
        ("fetchmail_server", "missivus_sender"),
        ("mail_alias_domain", "default_from"),
        ("mail_alias_domain", "default_from_email"),
    }
    rows = 0
    with db() as connection, connection.cursor() as cr:
        cr.execute(
            "SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c "
            "JOIN information_schema.tables t USING (table_schema, table_name) "
            "WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' "
            "AND c.data_type IN ('text', 'character varying', 'jsonb', 'bytea')"
        )
        columns = cr.fetchall()
        tables = {}
        for table, column, kind in columns:
            if table not in tables:
                cr.execute(f'SELECT count(*) FROM "{table}"')
                tables[table] = cr.fetchone()[0]
            if not tables[table]:
                continue
            looks = []
            for name, needle in PRIVATE.items():
                if name in SECRETS and (table, column) in allowed_secret:
                    continue
                if (
                    name in ("tenant ID", "client ID", "sender mailbox")
                    and (table, column) in configured
                ):
                    continue
                looks.append((name, needle))
            if kind == "bytea":
                sql = ", ".join(
                    f'count(*) FILTER (WHERE position(%s::bytea in "{column}") > 0)' for _ in looks
                )
                params = [needle.encode() for _n, needle in looks]
            else:
                sql = ", ".join(
                    f'count(*) FILTER (WHERE position(lower(%s) in lower("{column}"::text)) > 0)'
                    for _ in looks
                )
                params = [needle for _n, needle in looks]
            cr.execute(f'SELECT {sql} FROM "{table}"', params)
            for (what, _needle), found in zip(looks, cr.fetchone(), strict=True):
                check(not found, f"{what} found in the database: {table}.{column} ({found} rows)")
        rows = sum(tables.values())
    check(rows > 1000, "the database was read")
    print(f"  {len(columns)} columns, {rows} rows read")


def filestore():
    section("Filestore")
    files = 0
    for root, _dirs, names in os.walk("/tmp/odoo-data/filestore"):
        for name in names:
            files += 1
            data = open(os.path.join(root, name), "rb").read().lower()
            for what, needle in PRIVATE.items():
                if needle.lower().encode() in data:
                    check(False, f"{what} found in the filestore: {name}")
    print(f"  {files} files read")


def logs():
    section("Logs")
    for path in ("/shared/install.log", "/shared/odoo.log"):
        for number, line in enumerate(open(path, errors="replace"), 1):
            for name, needle in PRIVATE.items():
                if needle.lower() not in line.lower():
                    continue
                if name == "sender mailbox" and SUCCESS_LINE.search(line.rstrip()):
                    continue  # exception 2
                if name == "sender mailbox" and ROUTING_LINE.search(line):
                    continue  # exception 3
                check(False, f"{name} in {os.path.basename(path)}:{number}: {line.strip()[:200]}")
    print(f"  {sum(1 for _ in open('/shared/odoo.log', errors='replace'))} lines read")


def main():
    CLIENTS.extend(Client(w) for w in ("admin", "internal", "portal", "access", "visitor"))
    admin, internal, portal, access, visitor = CLIENTS
    ctx = setup(admin)
    internal.login("internal", "gate-internal-pw")
    portal.login("portal", "gate-portal-pw")
    access.login("access", "gate-access-pw")
    text, _data = admin.call("ir.mail_server", "fields_get", attributes=["type"])
    ctx["methods"] = []
    probe, _ = admin.call("ir.mail_server", "action_missivus_send_test_email", [])
    if "has no attribute" not in probe and "does not exist" not in probe:
        ctx["methods"].append("action_missivus_send_test_email")

    section("ok: a send and a fetch that work")
    set_scenario("ok", admin)
    admin.call(
        "res.partner",
        "message_post",
        [ctx["recipient"]],
        body="All good",
        message_type="comment",
        subtype_xmlid="mail.mt_comment",
        partner_ids=[ctx["recipient"]],
    )
    result(admin.json("/gate/admin/mail-queue")[1], "mail queue")
    check("sendMail" in journal(), "ok: the mock received a sendMail")
    admin.json("/gate/admin/fetch")
    check("/$value" in journal(), "ok: the mock served a message")

    section("ok-direct: a message sent straight to the shared mailbox, not to an alias")
    set_scenario("ok-direct", admin)
    admin.json("/gate/admin/fetch")
    check("/GATE-MSG-2/$value" in journal(), "ok-direct: the mock served the message")
    found = result(
        admin.call(
            "mail.message", "search_count", [("message_id", "=", "<gate-direct-1@outside.test>")]
        ),
        "the direct message",
    )
    check(found == 1, "ok-direct: Odoo imported the message")
    routed = [
        line
        for line in log_text().splitlines()
        if ROUTING_LINE.search(line) and MAILBOX_LOCAL.lower() in line.lower()
    ]
    check(bool(routed), "ok-direct: Odoo logged its routing line naming the mailbox (exception 3)")

    for name in FAILS:
        run_scenario(name, ctx, admin, internal, portal, access, visitor)

    secrets_in_records(admin, ctx)

    section("References")
    text = log_text()
    for where, reference in shown:
        one_log_line(reference, where, text)
    print(f"  {len(shown)} references checked")
    if LANG:
        print(f"  {localized} failures shown checked for {LANG}")

    section("Redirects")
    check(journal("elsewhere") == "", "the second host received nothing")
    redirected = [line for line in journal().splitlines() if "elsewhere" in line]
    check(not redirected, "no request was sent to the redirect target")

    database()
    filestore()
    logs()

    verdict = f"GATE PASSED: {checks} checks"
    if failures:
        verdict = f"GATE FAILED: {failures} of {checks} checks"
    print(f"\n{verdict}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
