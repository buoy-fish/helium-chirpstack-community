#!/usr/bin/env python3
"""Tests for ci/bump_risk.py: which upstream changes keep a bump from merging itself.

Stdlib only. Run: ci/test_bump_risk.py -v
"""
import io
import pathlib
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bump_risk  # noqa: E402


class Classify(unittest.TestCase):
    def risky(self, *paths):
        return [p for p, _ in bump_risk.classify(paths)]

    def test_code_only_bump_is_clean(self):
        self.assertEqual(self.risky(
            "src/main/java/eu/heliumiot/console/service/NovaService.java",
            "nuxt/console/pages/front/index.vue",
            "README.md",
        ), [])

    def test_prod_data_changes_are_risky(self):
        # JPA runs ddl-auto=update on boot; the image-only rollback can't undo it.
        self.assertEqual(self.risky(
            "src/main/java/db/migration/V12__add_column.java",
            "src/main/java/eu/heliumiot/console/jpa/db/HeliumDevice.java",
        ), [
            "src/main/java/db/migration/V12__add_column.java",
            "src/main/java/eu/heliumiot/console/jpa/db/HeliumDevice.java",
        ])

    def test_sql_migrations_and_framework_versions_are_risky(self):
        # Flyway's default classpath:db/migration loads SQL from resources too;
        # a Spring Boot or Hibernate bump in build.gradle can change ddl-auto.
        paths = [
            "src/main/resources/db/migration/V2_0_23__drop_column.sql",
            "scripts/fix.sql",
            "build.gradle",
            "settings.gradle.kts",
            "src/main/resources/application.yml",
        ]
        self.assertEqual(self.risky(*paths), paths)

    def test_chirpstack_versions_are_risky(self):
        # 2026-12-13: upstream moved chirpstack 4.18.0 -> 4.19.2 in its compose
        # files, a sign the console now expects the newer ChirpStack.
        self.assertEqual(self.risky(
            "chirpstack/docker-compose.yml",
            "chirpstack/docker-compose.withforwarder.yml",
        ), [
            "chirpstack/docker-compose.yml",
            "chirpstack/docker-compose.withforwarder.yml",
        ])

    def test_sample_chirpstack_config_is_a_note_not_a_block(self):
        # deploy.sh changes only the console image and /helium/front; the box
        # keeps its own /helium/configuration, so upstream's sample never lands.
        paths = [
            "chirpstack/configuration/chirpstack/chirpstack.toml",
            "chirpstack/configuration/chirpstack/adr/force_dr0_adr.js",
        ]
        self.assertEqual(self.risky(*paths), [])
        self.assertEqual([p for p, _ in bump_risk.notes(paths)], paths)

    def test_settings_files_are_risky(self):
        # The INCIDENT-2026-06-30 class, as the repo-sync monitor's settings_watch.
        self.assertEqual(self.risky(
            "Dockerfile",
            "configuration.properties",
            "src/main/resources/application.properties",
            "docker-compose.dev.yml",
            "deploy/entrypoint.sh",
            ".env.example",
        ), [
            "Dockerfile",
            "configuration.properties",
            "src/main/resources/application.properties",
            "docker-compose.dev.yml",
            "deploy/entrypoint.sh",
            ".env.example",
        ])

    def test_docs_and_tests_stay_clean_even_if_they_match(self):
        self.assertEqual(self.risky(
            "docs/docker-compose.md",
            "src/test/resources/application.properties",
            "gradle/wrapper/gradle-wrapper.properties",
        ), [])

    def test_every_risky_file_says_why(self):
        for _, reason in bump_risk.classify(["Dockerfile", "src/main/java/db/migration/V1.java"]):
            self.assertTrue(reason)


class Cli(unittest.TestCase):
    def run_cli(self, stdin):
        out = io.StringIO()
        old = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with redirect_stdout(out):
                rc = bump_risk.main()
        finally:
            sys.stdin = old
        return rc, out.getvalue()

    def test_clean_exits_0_and_prints_nothing(self):
        self.assertEqual(self.run_cli("README.md\n\n"), (0, ""))

    def test_notes_alone_exit_0_but_print(self):
        rc, out = self.run_cli("chirpstack/configuration/chirpstack/chirpstack.toml\n")
        self.assertEqual(rc, 0)
        self.assertIn("chirpstack/configuration/chirpstack/chirpstack.toml", out)

    def test_reads_nul_separated_paths_with_any_characters(self):
        # git diff -z: names arrive unquoted, so a non-ASCII migration still
        # matches (without -z, git prints "src/main/...\\303\\251.java").
        rc, out = self.run_cli("README.md\0src/main/java/db/migration/V3__\u00e9.java\0")
        self.assertEqual(rc, 1)
        self.assertIn("V3__\u00e9.java", out)

    def test_a_path_cannot_break_out_of_its_code_span(self):
        # Upstream names the files: a backtick would end the code span and let
        # the rest render as Markdown/HTML in the PR body or the deploy preview.
        rc, out = self.run_cli("src/main/java/db/migration/V9`<details>hide`.java\0")
        self.assertEqual(rc, 1)
        line = [l for l in out.splitlines() if l.startswith("- ")][0]
        self.assertEqual(line.count("`"), 2, line)

    def test_a_path_cannot_start_a_new_line(self):
        # With -z a name can hold a newline, which would end the list item.
        rc, out = self.run_cli("src/main/java/db/migration/V9\n**Nothing flagged**\r.java\0")
        self.assertEqual(rc, 1)
        risky = [l for l in out.splitlines() if "V9" in l]
        self.assertEqual(len(risky), 1)
        self.assertIn("\\x0a**Nothing flagged**\\x0d.java", risky[0])
        self.assertNotIn("Nothing flagged", out.replace(risky[0], ""))

    def test_risky_exits_1_and_lists_each_file(self):
        rc, out = self.run_cli("README.md\nchirpstack/docker-compose.yml\nDockerfile\n")
        self.assertEqual(rc, 1)
        self.assertIn("chirpstack/docker-compose.yml", out)
        self.assertIn("Dockerfile", out)
        self.assertNotIn("README.md", out)


if __name__ == "__main__":
    unittest.main()
