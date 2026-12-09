# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
from . import models


def uninstall_hook(env):
    """The inbound bookkeeping table is plain SQL, so Odoo would not drop it."""
    env.cr.execute("DROP TABLE IF EXISTS missivus_inbound_message")
