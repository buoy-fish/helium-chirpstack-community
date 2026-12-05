#!/usr/bin/env python3
"""Make a human look at every new background job and delete path upstream adds.

disk91 added cleanUsers() in Nov 2026: a job that runs every 10 minutes from
boot and deletes ChirpStack tenants, cascading to their devices. One disabled
tenant admin is enough to trigger it (patch 0005 now blocks it). Unit tests
and config checks can't see that kind of change, so this test records what
exists and goes red when it changes:

- jobs that run by themselves: @Scheduled methods, and startup hooks
  (@PostConstruct, @EventListener, *Runner, TaskScheduler/Thread starts);
- every method that deletes in ChirpStack (a "/api.*Service/Delete*" endpoint,
  directly or through a constant) or removes EUIs/SKFs from our Helium route
  (action_v1.remove), with how many times it does so;
- every direct caller of those methods, with how many calls.

Ceilings: it sees which jobs and delete paths exist and how often they're
called, not edits to the logic inside them, and only one level of callers.
Those show in the bump PR's diff (upstream commit list) and need reading there.

When it goes red on a bump PR, read each new or changed entry in the patched
tree (build/src). If it's safe, run `ci/test_upstream_guards.py --update` and
commit ci/upstream-guards.json with the bump. If it's not, add a patch.

Usage: SRC=build/src ci/test_upstream_guards.py [-v] | --update
Stdlib only.
"""
import collections
import json
import os
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = pathlib.Path(os.environ.get("SRC", ROOT / "build" / "src"))
SNAPSHOT = ROOT / "ci" / "upstream-guards.json"

KEYWORDS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "else", "do", "try", "throw"}
# A method declaration: optional annotations and modifiers (package-private
# allowed), a return type, a name, params, optional throws, then "{".
METHOD = re.compile(
    r"(?:^|[;}{])\s*(?:@\w+(?:\([^)]*\))?\s*)*"
    r"(?:(?:public|protected|private|static|final|synchronized|abstract|default)\s+)*"
    r"(?:<[^>]+>\s*)?[\w.<>\[\]?, ]+?\s+(\w+)\s*\([^;{)]*\)\s*(?:throws\s+[\w., ]+)?\s*\{")
SCHEDULED = re.compile(r"@Scheduled\s*\(([^)]*)\)\s*(?:@\w+(?:\([^)]*\))?\s*)*"
                       r"(?:(?:public|protected|private|static|synchronized|final)\s+)*[\w<>\[\]]+\s+(\w+)\s*\(")
STARTUP = re.compile(r"@(PostConstruct|EventListener)\b|\bimplements\s+[\w, ]*(CommandLineRunner|ApplicationRunner)"
                     r"|\.(scheduleAtFixedRate|scheduleWithFixedDelay|schedule)\s*\(|\b(new\s+Thread)\s*\(")
DELETE_LITERAL = re.compile(r'"(/api\.\w+Service/Delete\w*)"')
DELETE_CONST = re.compile(r'static\s+final\s+String\s+(\w+)\s*=\s*"(/api\.\w+Service/Delete\w*)"')
HPR_REMOVE = re.compile(r"\baction_v1\.remove\b")


def strip_comments(text):
    """Drop // and /* */ comments, keeping string and char literals intact."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def methods_at(text):
    """(name_start, name) of method declarations, in order, keywords excluded."""
    return [(m.start(1), m.group(1)) for m in METHOD.finditer(text) if m.group(1) not in KEYWORDS]


def following(decls, pos):
    """The method an annotation at pos belongs to: the next declaration."""
    return next((n for start, n in decls if start > pos), "<class>")


def enclosing(decls, pos):
    name = "<class>"
    for start, n in decls:
        if start > pos:
            break
        name = n
    return name


def inventory():
    java = sorted((SRC / "src" / "main" / "java").rglob("*.java"))
    if not java:
        raise SystemExit(f"no Java sources under {SRC}; run ci/apply.sh first")
    files = {}
    for f in java:
        cls = f.relative_to(SRC / "src" / "main" / "java").with_suffix("").as_posix().replace("/", ".")
        if cls.startswith(("com.helium.", "io.chirpstack.")):  # generated gRPC stubs
            continue
        text = strip_comments(f.read_text(errors="ignore"))
        files[cls] = (text, methods_at(text))

    consts = {}
    for text, _ in files.values():
        for m in DELETE_CONST.finditer(text):
            consts[m.group(1)] = m.group(2)

    scheduled, startup, deletes = [], collections.Counter(), collections.Counter()
    wrappers = set()
    for cls, (text, decls) in files.items():
        found = list(SCHEDULED.finditer(text))
        declared = len(re.findall(r"@Scheduled\s*\(", text))
        if len(found) != declared:
            raise SystemExit(f"{cls}: {declared} @Scheduled, parsed {len(found)}; fix SCHEDULED")
        for m in found:
            trigger = re.sub(r"\s+", "", m.group(1))
            scheduled.append(f"{cls}.{m.group(2)} @Scheduled({trigger})")
        for m in STARTUP.finditer(text):
            kind = next(g for g in m.groups() if g)
            where = following(decls, m.start()) if m.group(0).startswith("@") else enclosing(decls, m.start())
            startup[f"{cls}.{where} {re.sub(r'\s+', ' ', kind)}"] += 1

        hits = []
        for m in DELETE_LITERAL.finditer(text):
            if not DELETE_CONST.match(text, text.rfind("static", 0, m.start()) if "static" in text[max(0, m.start() - 80):m.start()] else m.start()):
                hits.append((m.start(), m.group(1)))
        for name, ep in consts.items():
            hits += [(m.start(), ep) for m in re.finditer(rf"\b{name}\b(?!\s*=)", text)]
        hits += [(m.start(), "helium-route action_v1.remove") for m in HPR_REMOVE.finditer(text)]
        for pos, what in hits:
            meth = enclosing(decls, pos)
            deletes[f"{cls}.{meth} -> {what}"] += 1
            if meth != "<class>":
                wrappers.add((cls, meth))

    callers = collections.Counter()
    for wcls, wname in sorted(wrappers):
        call = re.compile(rf"(?<![\w]){wname}\s*\(")
        for cls, (text, decls) in files.items():
            starts = {s for s, _ in decls}
            for m in call.finditer(text):
                if m.start() in starts:
                    continue  # the declaration itself
                meth = enclosing(decls, m.start())
                if (cls, meth) == (wcls, wname):
                    continue  # recursion
                callers[f"{cls}.{meth} -> {wcls.rsplit('.', 1)[-1]}.{wname}"] += 1

    def fmt(c):
        return sorted(f"{k} x{v}" for k, v in c.items())
    return {"scheduled": sorted(set(scheduled)), "startup": fmt(startup),
            "deletes": fmt(deletes), "delete_callers": fmt(callers)}


class UpstreamGuardsTest(unittest.TestCase):
    def test_background_jobs_and_delete_paths_are_reviewed(self):
        want = json.loads(SNAPSHOT.read_text())
        have = inventory()
        problems = []
        for key in have:
            new = sorted(set(have[key]) - set(want.get(key, [])))
            gone = sorted(set(want.get(key, [])) - set(have[key]))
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
