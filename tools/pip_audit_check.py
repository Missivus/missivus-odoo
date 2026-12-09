# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Judge a pip-audit JSON report against tools/pip-audit-reviewed.json (see tools/pip-audit.sh)."""

import json
import sys

CHAIN = {"requests", "urllib3", "idna", "certifi", "charset-normalizer", "chardet"}


def main(report_path, dpkg_path, reviewed_path):
    report = json.load(open(report_path))
    reviewed = json.load(open(reviewed_path))
    installed = dict(line.rstrip("\n").split("\t", 1) for line in open(dpkg_path) if "\t" in line)
    problems = []

    for package, version in reviewed["reviewed_packages"].items():
        if installed.get(package) != version:
            problems.append(
                f"{package} is {installed.get(package)!r} in this image, reviewed for {version!r}"
            )

    chain, other, seen = [], [], set()
    for dep in report.get("dependencies", []):
        name = dep["name"].lower()
        for vuln in dep.get("vulns", []):
            ids = {vuln["id"], *vuln.get("aliases", [])}
            row = (dep["name"], dep["version"], vuln["id"], tuple(sorted(ids - {vuln["id"]})))
            if row in seen:
                continue
            seen.add(row)
            (chain if name in CHAIN else other).append((row, ids))

    print("HTTP stack used by Missivus:")
    for (name, version, vid, aliases), ids in sorted(chain):
        entry = next((reviewed["advisories"][i] for i in ids if i in reviewed["advisories"]), None)
        verdict = entry["verdict"] if entry else "NOT REVIEWED"
        print(f"  {name} {version} {vid} {' '.join(aliases)}: {verdict}")
        if entry is None:
            problems.append(f"{name} {version}: {vid} ({', '.join(aliases)}) is not reviewed")
        elif entry["package"] != name.lower():
            problems.append(f"{vid}: reviewed for {entry['package']}, reported for {name}")
    print(f"Rest of the image, for information ({len(other)} advisories):")
    for (name, version, vid, aliases), _ids in sorted(other):
        print(f"  {name} {version} {vid} {' '.join(aliases)}")

    if problems:
        print("pip-audit FAILED:", *problems, sep="\n  ")
        return 1
    print("pip-audit passed: every advisory in the HTTP stack is reviewed")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
