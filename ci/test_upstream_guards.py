#!/usr/bin/env python3
"""Make a human look at every new background job and delete path upstream adds.

disk91 added cleanUsers() in Nov 2026: a job that runs every 10 minutes from
boot and deletes ChirpStack tenants, cascading to their devices. One disabled
tenant admin is enough to trigger it (patch 0005 now blocks it). Unit tests
and config checks can't see that kind of change, so this test records what
exists and goes red when the set changes:

- every @Scheduled method (runs by itself, with nobody watching), and
- every method that calls a ChirpStack *Service/Delete endpoint.

Ceiling: it sees which jobs and delete paths exist, not edits inside an
existing one. Those show in the bump PR's diff (upstream commit list) and need
reading there.

When it goes red on a bump PR, read each new or changed entry in the patched
tree (build/src). If it's safe, run `ci/test_upstream_guards.py --update` and
commit ci/upstream-guards.json with the bump. If it's not, add a patch.

Usage: SRC=build/src ci/test_upstream_guards.py [-v] | --update
Stdlib only.
"""
import json
import os
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = pathlib.Path(os.environ.get("SRC", ROOT / "build" / "src"))
SNAPSHOT = ROOT / "ci" / "upstream-guards.json"

METHOD = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:public|protected|private)\s+(?:static\s+)?(?:synchronized\s+)?[\w<>\[\], ]+\s+(\w+)\s*\([^;{]*\)\s*(?:throws [\w., ]+)?\s*\{", re.M)
# Between the annotation and the method: whitespace, comments, other annotations.
SCHEDULED = re.compile(r"@Scheduled\s*\(([^)]*)\)(?:\s|//[^\n]*|/\*.*?\*/|@\w+(?:\([^)]*\))?)*"
                       r"(?:(?:public|protected|private|static|synchronized|final)\s+)*[\w<>\[\]]+\s+(\w+)\s*\(", re.S)
DELETE_CALL = re.compile(r'"/api\.(\w+Service)/Delete\w*"')


def enclosing_method(text, pos):
    name = "<class>"
    for m in METHOD.finditer(text, 0, pos):
        name = m.group(1)
    return name


def inventory():
    java = sorted((SRC / "src" / "main" / "java").rglob("*.java"))
    if not java:
        raise SystemExit(f"no Java sources under {SRC}; run ci/apply.sh first")
    scheduled, deletes = [], []
    for f in java:
        text = f.read_text(errors="ignore")
        cls = f.relative_to(SRC / "src" / "main" / "java").with_suffix("").as_posix().replace("/", ".")
        found = list(SCHEDULED.finditer(text))
        if len(found) != text.count("@Scheduled("):
            raise SystemExit(f"{f}: {text.count('@Scheduled(')} @Scheduled, parsed {len(found)}; fix SCHEDULED")
        for m in found:
            trigger = re.sub(r"\s+", "", m.group(1))
            scheduled.append(f"{cls}.{m.group(2)} @Scheduled({trigger})")
        for m in DELETE_CALL.finditer(text):
            deletes.append(f"{cls}.{enclosing_method(text, m.start())} -> {m.group(1)}/Delete")
    return {"scheduled": sorted(set(scheduled)), "chirpstack_deletes": sorted(set(deletes))}


class UpstreamGuardsTest(unittest.TestCase):
    def test_background_jobs_and_delete_paths_are_reviewed(self):
        want = json.loads(SNAPSHOT.read_text())
        have = inventory()
        problems = []
        for key in ("scheduled", "chirpstack_deletes"):
            new = sorted(set(have[key]) - set(want[key]))
            gone = sorted(set(want[key]) - set(have[key]))
            problems += [f"NEW     {key}: {x}" for x in new]
            problems += [f"REMOVED {key}: {x}" for x in gone]
        if problems:
            self.fail("upstream changed background jobs or delete paths; review each in build/src, "
                      "then `ci/test_upstream_guards.py --update` (or add a patch):\n  " + "\n  ".join(problems))


if __name__ == "__main__":
    if "--update" in sys.argv:
        SNAPSHOT.write_text(json.dumps(inventory(), indent=2) + "\n")
        print(f"wrote {SNAPSHOT.relative_to(ROOT)}")
    else:
        unittest.main()
