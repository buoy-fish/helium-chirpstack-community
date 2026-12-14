#!/usr/bin/env python3
"""Decide whether an upstream bump may merge itself.

Reads the upstream files a bump changes (NUL-separated on stdin, as from
`git diff -z --name-only --no-renames OLD NEW`; one per line also works) and prints, as Markdown for the PR
body, each one a person must read before it lands on packaging, with why, then
notes that don't block. Exit 0 = clean (bump.yml merges it once Patch checks
pass), 1 = needs review.

Why merging is gated even though it deploys nothing: the next deploy, maybe for
an unrelated fix, carries whatever packaging holds. The deploy's rollback swaps
the image only (ADR-0024 in buoy-services), so a schema or box-config change
must have had a person read it first.

Ceiling: it judges by path, not content. A risky change in a file outside
these globs (say, a new delete path in a service class) passes here; the Patch
checks' upstream guards (ci/test_upstream_guards.py) and unit tests are what
catch that class. Upgrade path: add the glob here, with a test.

Globs use fnmatch, where `*` spans `/`, as the repo-sync monitor's
settings_watch does. Exclusions win.

Usage: git -C build/src diff -z --name-only --no-renames OLD NEW | ci/bump_risk.py
(-z: without it git quotes a non-ASCII name, and no glob matches the quote.)
Stdlib only.
"""
import fnmatch
import sys

# Upstream's sample ChirpStack stack. deploy.sh changes only the console's
# image line and /helium/front; the box keeps its own /helium/configuration, so
# these never land. Worth a look (port by hand if wanted), not a block.
NOTES = [
    (["chirpstack/configuration/*"],
     "upstream's sample ChirpStack config: not deployed, the box keeps its own /helium/configuration"),
]

EXCLUDE = [
    "*.md", "docs/*", "*/docs/*",
    "test/*", "*/test/*", "tests/*", "*/tests/*", "*/testdata/*",
    "gradle/wrapper/*",
]

SETTINGS = "settings file: config the box mounts or the image is built from (the INCIDENT-2026-06-30 class)"

RULES = [
    (["src/main/java/db/migration/*", "src/main/resources/db/migration/*", "*.sql"],
     "database migration or SQL: runs against prod data"),
    (["src/main/java/eu/heliumiot/console/jpa/*"],
     "JPA entity or repository: ddl-auto=update changes the schema on boot"),
    (["build.gradle*", "settings.gradle*", "*/build.gradle*"],
     "dependency versions: a Spring Boot, Hibernate or Flyway bump can change what runs on boot"),
    (["chirpstack/*compose*"],
     "ChirpStack versions upstream runs with: the console may now expect a newer ChirpStack (which migrates its schema on a version change)"),
    (["*Dockerfile*", "*compose*.yml", "*compose*.yaml", "*entrypoint*",
      "*.conf", "*.toml", "*.env", ".env*", "*/.env*", "config/*", "*/config/*",
      "*.service", "*.properties", "src/main/resources/*.yml", "src/main/resources/*.yaml"],
     SETTINGS),
]


def _match(path, globs):
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


def _first(paths, rules):
    out = []
    for path in paths:
        for globs, reason in rules:
            if _match(path, globs):
                out.append((path, reason))
                break
    return out


def notes(paths):
    """[(path, reason)] for each path worth a look that doesn't block."""
    return _first(paths, NOTES)


def classify(paths):
    """[(path, reason)] for each path that needs a person, in input order."""
    noted = {p for p, _ in notes(paths)}
    return _first([p for p in paths if p not in noted and not _match(p, EXCLUDE)], RULES)


def _shown(path):
    """Upstream names the files: no backtick may end the code span, and no
    control character (a newline under -z) may end the list item."""
    out = "".join(f"\\x{ord(c):02x}" if ord(c) < 0x20 or ord(c) == 0x7f else c for c in path)
    return out.replace("`", "'")


def main():
    data = sys.stdin.read()
    paths = [p.strip() for p in data.split("\0" if "\0" in data else "\n") if p.strip()]
    risky, noted = classify(paths), notes(paths)
    for title, items in (("Needs review", risky), ("Notes (don't block)", noted)):
        if items:
            print(f"**{title}**\n")
            for path, reason in items:
                print(f"- `{_shown(path)}`: {reason}")
            print()
    return 1 if risky else 0


if __name__ == "__main__":
    sys.exit(main())
