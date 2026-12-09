# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The shared redaction vectors (Matomo 0.1.7, WordPress 0.1.3, Ghost), plus Odoo's own."""

import json
import os
from unittest.mock import patch

from odoo.tests import BaseCase, tagged

from ..redaction import MASK, redact, redact_body

VECTORS = os.path.join(os.path.dirname(__file__), "redaction_vectors.json")


def _text(value):
    if isinstance(value, str):
        return value
    return "".join(p if isinstance(p, str) else p["repeat"] * p["times"] for p in value)


@tagged("post_install", "-at_install")
class TestRedactionVectors(BaseCase):
    def test_every_shared_vector(self):
        data = json.load(open(VECTORS))
        vectors = data["vectors"] + data["ghostOnly"]
        self.assertGreater(len(vectors), 50)
        for vector in vectors:
            with self.subTest(vector["name"]):
                text = _text(vector["input"])
                if vector["method"] == "redactBody":
                    out = redact_body(text, vector["literals"])
                else:
                    out = redact(text, vector["literals"])
                if "equals" in vector:
                    self.assertEqual(out, _text(vector["equals"]))
                for needle in vector.get("contains", []):
                    self.assertIn(needle, out)
                for needle in vector.get("absent", []):
                    self.assertNotIn(needle, out)


@tagged("post_install", "-at_install")
class TestRedaction(BaseCase):
    def test_url_encoded_literal_is_blanked(self):
        secret = "ab~cd/ef+gh=ij&kl"
        encoded = "ab~cd%2Fef%2Bgh%3Dij%26kl"
        out = redact(f"client_x={encoded}", [secret])
        self.assertNotIn(encoded, out)
        self.assertIn(MASK, out)

    def test_short_literals_are_ignored(self):
        self.assertEqual(redact("abc and abcdefg", ["abc", "abcdefg"]), "abc and abcdefg")

    def test_aadsts_code_survives(self):
        out = redact("AADSTS7000215: Invalid client secret provided", ["Invalid client secret"])
        self.assertIn("AADSTS7000215", out)

    def test_redacts_before_truncating(self):
        secret = "SECRET-HALF-A~SECRET-HALF-B"
        text = "x" * 1990 + secret + "y" * 100
        out = redact_body(text, [secret])
        self.assertNotIn("SECRET-HALF-A", out)
        self.assertNotIn("SECRET-HALF-B", out)
        self.assertTrue(out.endswith("… (truncated)"))

    def test_bearer_and_jwt_in_one_line(self):
        out = redact("Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln and more")
        self.assertNotIn("eyJ", out)

    def test_fails_closed(self):
        with patch("odoo.addons.missivus_mail_graph.redaction._variants", side_effect=RuntimeError):
            self.assertEqual(redact("anything", ["secret-literal"]), MASK)

    def test_empty(self):
        self.assertEqual(redact(""), "")
        self.assertEqual(redact(None), "")
