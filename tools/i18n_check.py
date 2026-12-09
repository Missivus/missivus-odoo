# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Run by tools/i18n-check.sh inside "odoo shell", which provides `env`.

The committed .pot is Odoo 20's export: Odoo merges each .po with it when loading, and drops any
entry the .pot lacks. Against this series' own export (/tmp/export.pot):
  - on 20, the committed .pot holds exactly the export's msgids;
  - every .po holds exactly the .pot's msgids, each translated: not empty, not fuzzy, the same
    %s / %(name)s placeholders;
  - every .po loads into Odoo without a warning, and Odoo then serves each translation: the code
    strings, the field labels and help, the selection values, the view texts, the model names and
    the module's name. A msgid this series exports beyond the .pot (18 and 19 name mail.mail
    "Outgoing Mails", 20 "Outgoing Mail": one record, one translation) must come back translated.
Prints "I18N PASSED" or "I18N FAILED" and exits 0 or 1.
"""

import logging
import os
import re
import sys

from babel.messages.pofile import read_po

from odoo.tools.translate import code_translations

MODULE = "missivus_mail_graph"
I18N = f"/mnt/repo/{MODULE}/i18n"
LANGS = {"pt": "pt_PT", "fr": "fr_FR", "es": "es_ES", "it": "it_IT", "de": "de_DE"}
PLACEHOLDER = re.compile(r"%(?:\([a-z_]+\))?[sd]")
SERIES = int(os.environ["SERIES"])
problems = []


def catalog(path):
    with open(path, "rb") as handle:
        return {m.id: m for m in read_po(handle) if m.id}


def references(path):
    """msgid -> its "#:" references. Read from the text: babel drops the "model:" ones."""
    refs = {}
    for block in open(path, encoding="utf-8").read().split("\n\n"):
        found = re.search(r'^msgid ((?:".*"\n)+)', block + "\n", re.M)
        msgid = "".join(re.findall(r'^"(.*)"$', found.group(1), re.M)) if found else ""
        msgid = msgid.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        if msgid:
            refs[msgid] = re.findall(r"^#: (.*)$", block, re.M)
            refs[msgid] = [ref for line in refs[msgid] for ref in line.split()]
    return refs


export = catalog("/tmp/export.pot")
committed = catalog(f"{I18N}/{MODULE}.pot")
if SERIES == 20 and set(export) != set(committed):
    missing, extra = sorted(set(export) - set(committed)), sorted(set(committed) - set(export))
    problems.append(f"the committed .pot is not Odoo 20's export: missing {missing}, extra {extra}")

pos = {code: catalog(f"{I18N}/{code}.po") for code in LANGS}
for code, po in pos.items():
    for msgid in sorted(set(po) - set(committed)):
        problems.append(f"{code}.po: not in the .pot, so never loaded: {msgid!r}")
    for msgid in sorted(committed):
        entry = po.get(msgid)
        if entry is None or not entry.string:
            problems.append(f"{code}.po: untranslated: {msgid!r}")
        elif entry.fuzzy:
            problems.append(f"{code}.po: fuzzy: {msgid!r}")
        elif sorted(PLACEHOLDER.findall(msgid)) != sorted(PLACEHOLDER.findall(entry.string)):
            problems.append(f"{code}.po: placeholders differ: {msgid!r} -> {entry.string!r}")


class Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


collect = Collect()
logging.getLogger().addHandler(collect)
for lang in LANGS.values():
    env["res.lang"]._activate_lang(lang)  # noqa: F821 - provided by odoo shell
module = env["ir.module.module"].search([("name", "=", MODULE)])  # noqa: F821
module._update_translations(list(LANGS.values()))
env.flush_all()  # noqa: F821
logging.getLogger().removeHandler(collect)
for record in collect.records:
    problems.append(f"warning while loading: {record.name}: {record.getMessage()[:300]}")


def served(env, ref):
    """What Odoo shows for one "model:<model>,<field>:<xmlid>" reference, in env's language, or
    None for a kind of reference this check does not read."""
    kind, _, xmlid = ref.partition(":")[2].partition(":")
    record = env.ref(xmlid)
    if kind in ("ir.model.fields,field_description", "ir.model.fields,help"):
        key = "string" if kind.endswith("field_description") else "help"
        return env[record.model].fields_get([record.name], [key])[record.name].get(key)
    attribute = {
        "ir.model.fields.selection,name": "name",
        "ir.model,name": "name",
        "ir.module.module,shortdesc": "shortdesc",
        "ir.module.module,summary": "summary",
        "ir.ui.view,arch_db": "arch_db",
    }.get(kind)
    if not attribute:
        problems.append(f"a kind of reference this check cannot read: {ref}")
    return record[attribute] if attribute else None


checked = 0
export_refs = references("/tmp/export.pot")
for code, lang in LANGS.items():
    lenv = env(context=dict(env.context, lang=lang))  # noqa: F821
    python = code_translations.get_python_translations(MODULE, lang)
    for msgid in export:
        entry = pos[code].get(msgid)
        want = entry.string if entry else None
        for ref in export_refs[msgid]:
            if ref.startswith("code:"):
                got = python.get(msgid)
            elif ref.startswith("model_terms:"):
                got = served(lenv, ref.replace("model_terms:", "model:", 1))
            else:
                got = served(lenv, ref)
            if want is None:
                ok = bool(got) and got != msgid
            elif ref.startswith("model_terms:"):
                ok = got is not None and want in got
            else:
                ok = got == want
            checked += 1
            if not ok:
                problems.append(f"{code}: {ref} shows {got!r}, not {want or 'a translation'!r}")

print(f"{len(export)} msgids exported on Odoo {SERIES}; {len(committed)} in the committed .pot")
print(f"{checked} translations read back from Odoo in {len(LANGS)} languages")
for problem in problems:
    print("  FAIL ", problem)
print("I18N FAILED" if problems else "I18N PASSED")
sys.exit(1 if problems else 0)
