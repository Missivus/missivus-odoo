# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The texts people see follow their language; the log line and the reference do not."""

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from ..boundary import send_failure_text
from .common import CREDS, SENDER


@tagged("post_install", "-at_install")
class TestTranslations(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(["missivus_mail_graph"], ["fr_FR"])
        cls.fr = cls.env(context=dict(cls.env.context, lang="fr_FR"))

    def graph_server(self, **values):
        return self.fr["ir.mail_server"].create(
            {
                "name": "Graph",
                "smtp_authentication": "missivus_graph",
                "missivus_tenant_id": CREDS["tenant_id"],
                "missivus_client_id": CREDS["client_id"],
                "missivus_sender": SENDER,
                **values,
            }
        )

    def test_generic_text_is_translated_and_keeps_the_reference(self):
        text = send_failure_text(self.fr, "1a2b3c4d")
        self.assertEqual(
            text,
            "L’e-mail n’a pas pu être envoyé. Un administrateur trouvera les détails dans le "
            "journal du serveur Odoo (référence : 1a2b3c4d).",
        )

    def test_missing_fields_are_named_by_their_translated_labels(self):
        with self.assertRaises(ValidationError) as caught:
            self.graph_server(missivus_tenant_id=False, missivus_sender=False)
        self.assertEqual(
            str(caught.exception),
            "Missivus — Microsoft Graph nécessite : ID de l’annuaire (locataire), "
            "Boîte aux lettres partagée",
        )

    def test_id_errors_are_translated(self):
        with self.assertRaises(ValidationError) as caught:
            self.graph_server(missivus_tenant_id="not a tenant")
        self.assertEqual(
            str(caught.exception), "L’ID de l’annuaire (locataire) n’est ni un GUID ni un domaine."
        )
        with self.assertRaises(ValidationError) as caught:
            self.graph_server(missivus_client_id="not-a-guid")
        self.assertEqual(str(caught.exception), "L’ID d’application (client) n’est pas un GUID.")

    def test_english_is_unchanged(self):
        with self.assertRaises(ValidationError) as caught:
            self.env["ir.mail_server"].create(
                {"name": "Graph", "smtp_authentication": "missivus_graph"}
            )
        self.assertEqual(
            str(caught.exception),
            "Missivus — Microsoft Graph needs: Directory (tenant) ID, Application (client) ID, "
            "Shared mailbox",
        )
