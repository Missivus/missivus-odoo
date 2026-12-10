# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The Odoo Apps store's rules for what it reads from the addon, checked before anything ships.

    python3 store_check.py <dir holding missivus_mail_graph/>

Rules from https://apps.odoo.com/apps/upload and https://www.odoo.com/apps/vendor-guidelines (read
2026-12-09): an error in a manifest unpublishes every module of the repository; the name should
have at most 25 characters; static/description/icon.png and the cover in "images" must really be
images (png, gif or jpeg); index.html gets no JavaScript, no external link other than mailto:, no
remote resource, and only colour, font, margin, padding and border styles. The live store shows
index.html's UTF-8 as Windows-1252 (0.3.2: "Missivus â€” Graph mail"), so it must be pure ASCII.
Prints "STORE CHECK PASSED" or every problem and "STORE CHECK FAILED", and exits 0 or 1.
"""

import ast
import os
import re
import struct
import sys
import unicodedata
from html.parser import HTMLParser

MODULE = "missivus_mail_graph"
root = os.path.join(sys.argv[1], MODULE)
desc = os.path.join(root, "static", "description")
problems = []


def image_size(path):
    """(kind, width, height) read from the file's header, whatever its name; None if no image."""
    with open(path, "rb") as handle:
        head = handle.read(32)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ("png", *struct.unpack(">II", head[16:24]))
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ("gif", *struct.unpack("<HH", head[6:10]))
    if head[:3] == b"\xff\xd8\xff":
        return ("jpeg", 0, 0)
    return None


with open(os.path.join(root, "__manifest__.py"), encoding="utf-8") as handle:
    try:
        manifest = ast.literal_eval(handle.read())
    except (SyntaxError, ValueError) as error:
        sys.exit(f"  FAIL  the manifest does not parse: {error}\nSTORE CHECK FAILED")

if len(manifest.get("name", "")) > 25:
    problems.append(f"name has {len(manifest['name'])} characters, more than 25")
if manifest.get("license") != "LGPL-3":
    problems.append(f"license is {manifest.get('license')!r}, not 'LGPL-3'")
if not set(manifest.get("depends", [])) <= {"base", "mail"}:
    problems.append(f"depends on more than Odoo's base and mail: {manifest['depends']}")
if manifest.get("support") != "support@missivus.com":
    problems.append(f"support is {manifest.get('support')!r}")
if "price" in manifest or "currency" in manifest:
    problems.append("price or currency set: Missivus is free")

images = manifest.get("images") or []
if not images:
    problems.append("no cover image in the manifest's images")
for image in images:
    path = os.path.join(root, image)
    found = image_size(path) if os.path.isfile(path) else None
    if not found:
        problems.append(f"images: {image} is missing or not a png, gif or jpeg")
    elif found[0] == "png" and (found[1] != 2 * found[2] or found[1] < 560):
        problems.append(f"images: {image} is {found[1]}x{found[2]}, not 2:1 and at least 560 wide")

icon = os.path.join(desc, "icon.png")
found = image_size(icon) if os.path.isfile(icon) else None
if not found or found[0] != "png" or found[1] != found[2]:
    problems.append(f"static/description/icon.png is not a square PNG: {found}")

for name in sorted(os.listdir(desc)):
    if name != "index.html" and not image_size(os.path.join(desc, name)):
        problems.append(f"static/description/{name} is neither index.html nor a png, gif or jpeg")

FORBIDDEN = {"script", "iframe", "style", "object", "embed", "form", "input", "link", "meta"}
STYLE = re.compile(
    r"^(color|background-color|font(-[a-z]+)?|margin(-[a-z]+)?|padding(-[a-z]+)?|border(-[a-z]+)*)$"
)


class Check(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag in FORBIDDEN:
            problems.append(f"index.html: <{tag}> is not allowed")
        for key, value in attrs:
            value = value or ""
            if key.startswith("on"):
                problems.append(f"index.html: <{tag} {key}> (JavaScript) is not allowed")
            elif key == "href" and not value.startswith("mailto:"):
                problems.append(f"index.html: link {value!r}: only mailto: links survive")
            elif key == "src":
                if re.match(r"^([a-z]+:|//)", value, re.I):
                    problems.append(f"index.html: remote or inline resource {value!r}")
                elif not os.path.isfile(os.path.join(desc, value)):
                    problems.append(f"index.html: {value!r} is not in static/description")
            elif key == "style":
                for rule in filter(None, (r.strip() for r in value.split(";"))):
                    prop = rule.split(":")[0].strip().lower()
                    if not STYLE.match(prop) or "url(" in rule or "expression" in rule:
                        problems.append(f"index.html: style {rule!r} is not allowed")


with open(os.path.join(desc, "index.html"), "rb") as handle:
    page = handle.read()
# The store reads index.html as Windows-1252, not UTF-8 ("—" shows as "â€”"), and the store's own
# rules forbid <meta>: the page must be ASCII, every other character an HTML entity (&mdash;).
for number, line in enumerate(page.split(b"\n"), 1):
    for char in line.decode("utf-8", "surrogateescape"):
        if 0xDC80 <= ord(char) <= 0xDCFF:  # a byte that is not UTF-8
            shown = f"byte 0x{ord(char) - 0xDC00:02X} (not UTF-8)"
        elif ord(char) > 0x7F:
            shown = f"U+{ord(char):04X} {char} ({unicodedata.name(char, 'unnamed')})"
        else:
            continue
        problems.append(f"index.html line {number}: {shown}, not ASCII: use an HTML entity")
Check().feed(page.decode("utf-8", "replace"))

print(f"{MODULE}: {manifest.get('name')!r} {manifest.get('version')}, {len(images)} cover image(s)")
for problem in problems:
    print("  FAIL ", problem)
print("STORE CHECK FAILED" if problems else "STORE CHECK PASSED")
sys.exit(1 if problems else 0)
