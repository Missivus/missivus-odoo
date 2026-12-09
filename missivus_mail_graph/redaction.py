# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The last thing between a credential and a screen or a log file.

One function for the whole addon, Odoo-free, ported from the Missivus redactor that Matomo 0.1.7,
WordPress 0.1.3 and Ghost share (tests/redaction_vectors.json holds their common vectors). Two
layers, because either alone would miss something:

1. Known literals: the secret and the token we hold, replaced wherever they appear, also
   URL-encoded. Catches a server that echoes a submitted value straight back.
2. Shapes: bearer and other Authorization values, secret-looking parameters, JSON token members,
   JWTs, private keys and credentials inside a URL. Catches values we were never given.

AADSTS codes are left readable: they are the first thing an administrator needs.
"""

import re
from urllib.parse import quote, quote_plus

MASK = "***redacted***"
MAX_DETAIL = 2000

SECRET_PARAMS = (
    "access_token|refresh_token|id_token|client_secret|client_assertion"
    "|assertion|api_key|apikey|password|passwd|pwd|secret|signature|token|code|sig|sas"
)
_PATTERNS = (
    # "access_token":"eyJ0..." and friends, in JSON. uploadUrl is pre-authenticated.
    (
        re.compile(
            r'("(?:access_token|refresh_token|id_token|client_secret|client_assertion|uploadUrl)'
            r'"\s*:\s*")[^"]*(")',
            re.I,
        ),
        rf"\g<1>{MASK}\g<2>",
    ),
    # https://user:password@host, anchored on "://" so an email address is left alone.
    (re.compile(r"([a-z][a-z0-9+.-]*://)[^/?#\s@]+@", re.I), rf"\g<1>{MASK}@"),
    # A secret-looking parameter. The one exemption is Microsoft's own error link,
    # .../error?code=90002: digits only, directly after "/error?".
    (
        re.compile(
            rf"\b(?!(?<=/error\?)code=\d{{4,10}}(?![^&\s\"'>]))((?:{SECRET_PARAMS})=)[^&\s\"'>]+",
            re.I,
        ),
        rf"\g<1>{MASK}",
    ),
    # A URL fragment: nothing Missivus talks to uses one.
    (re.compile(r"(https?://[^\s#]*)#\S+", re.I), rf"\g<1>#{MASK}"),
    # Authorization: Bearer <token>
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.I), rf"\g<1>{MASK}"),
    # The other Authorization schemes, as a header line or a JSON member.
    (
        re.compile(
            r"(Authorization[\"']?\s*[:=]\s*[\"']?(?:Basic|Digest|Negotiate)\s+)[^\r\n\"']+", re.I
        ),
        rf"\g<1>{MASK}",
    ),
    # A private key, also one whose END line is missing.
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
        ),
        MASK,
    ),
    # A bare JWT anywhere at all.
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"), MASK),
)


def _variants(literals):
    """Each literal of 8+ characters, as given and URL-encoded both ways, longest first."""
    out = set()
    for literal in literals:
        if isinstance(literal, str) and len(literal) >= 8:
            out.update({literal, quote(literal, safe=""), quote_plus(literal)})
    return sorted(out, key=len, reverse=True)


def redact(text, literals=()):
    """`text` with every known literal and every credential-shaped value masked.

    Fails closed: if anything goes wrong, the whole text is masked.
    """
    if not text:
        return text or ""
    try:
        out = str(text)
        for literal in _variants(literals):
            out = out.replace(literal, MASK)
        for pattern, replacement in _PATTERNS:
            out = pattern.sub(replacement, out)
        return out
    except Exception:  # noqa: BLE001 - a readable line matters less than failing closed
        return MASK


def redact_body(text, literals=(), max_length=MAX_DETAIL):
    """Redact, then cut. In that order: cutting first can split a secret in two, and the half
    that is left matches neither the literal nor the pattern that would have caught the whole."""
    out = redact(text, literals)
    return out[:max_length] + "… (truncated)" if len(out) > max_length else out
