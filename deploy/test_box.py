#!/usr/bin/env python3
"""Unit tests for deploy/box.py (stdlib unittest, no box needed).

Run: python3 deploy/test_box.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import box  # noqa: E402

COMPOSE = """name: helium
services:
  nginx:
    image: nginx:latest
  helium:
    image: ghcr.io/buoy-fish/hcc-console@sha256:aaa
    restart: unless-stopped
    ports:
      - 127.0.0.1:8081:8081
  chirpstack:
    image: chirpstack/chirpstack:4.18.0
"""
NEW = "ghcr.io/buoy-fish/hcc-console@sha256:bbb"


class SwapImage(unittest.TestCase):
    def test_changes_only_the_services_image_line(self):
        out = box.swap_image(COMPOSE, "helium", NEW)
        self.assertEqual(out, COMPOSE.replace("@sha256:aaa", "@sha256:bbb"))

    def test_reads_the_current_image(self):
        self.assertEqual(box.current_image(COMPOSE, "helium"),
                         "ghcr.io/buoy-fish/hcc-console@sha256:aaa")

    def test_unknown_service_refuses(self):
        with self.assertRaises(box.Refused):
            box.swap_image(COMPOSE, "console", NEW)

    def test_service_without_an_image_line_refuses(self):
        # Never fall through to the next service's image line.
        text = COMPOSE.replace("    image: ghcr.io/buoy-fish/hcc-console@sha256:aaa\n", "")
        with self.assertRaises(box.Refused):
            box.swap_image(text, "helium", NEW)

    def test_same_image_refuses(self):
        with self.assertRaises(box.Refused):
            box.swap_image(COMPOSE, "helium", "ghcr.io/buoy-fish/hcc-console@sha256:aaa")

    def test_a_non_digest_image_refuses(self):
        # The box pins by digest; a tag could move under us.
        with self.assertRaises(box.Refused):
            box.swap_image(COMPOSE, "helium", "ghcr.io/buoy-fish/hcc-console:packaging")


class CountsDropped(unittest.TestCase):
    BEFORE = "tenant|5\napplication|30\ndevice|453\ngateway|19\n"

    def test_growth_is_fine(self):
        self.assertEqual(box.counts_dropped(
            self.BEFORE, "tenant|5\napplication|31\ndevice|455\ngateway|19\n"), [])

    def test_any_tenant_or_application_drop_fails(self):
        # A purge deletes a tenant and cascades; nobody deletes one mid-window.
        self.assertEqual(box.counts_dropped(
            self.BEFORE, "tenant|4\napplication|29\ndevice|453\ngateway|19\n"),
            ["tenant 5 -> 4", "application 30 -> 29"])

    def test_any_user_or_api_key_drop_fails(self):
        # A purge deletes the user too.
        before = "user|40\napi_key|3\ndevice|453\n"
        self.assertEqual(box.counts_dropped(before, "user|39\napi_key|2\ndevice|453\n"),
                         ["user 40 -> 39", "api_key 3 -> 2"])

    def test_a_user_deleting_a_few_devices_is_fine(self):
        self.assertEqual(box.counts_dropped(
            self.BEFORE, "tenant|5\napplication|30\ndevice|450\ngateway|18\n"), [])

    def test_a_large_drop_elsewhere_fails(self):
        self.assertEqual(box.counts_dropped(
            self.BEFORE, "tenant|5\napplication|30\ndevice|440\ngateway|19\n"),
            ["device 453 -> 440"])

    def test_a_missing_table_counts_as_a_drop(self):
        self.assertEqual(box.counts_dropped(self.BEFORE, "tenant|5\napplication|30\ndevice|453\n"),
                         ["gateway 19 -> missing"])


class UplinkBlocks(unittest.TestCase):
    # Rates are devices heard from (device.last_seen_at) per second, one per
    # 5-minute block of the window. Measured 2026-12-08 3 a.m.: 25 devices in
    # 15 minutes, 109 in the hour: ~8 per block, floor ~2.1.
    NIGHT = 25 / 900
    OK, LOW = 3 / 300, 2 / 300

    def test_every_block_at_a_quarter_or_more_passes(self):
        self.assertTrue(box.blocks_ok(self.NIGHT, [self.OK, self.OK, self.OK]))

    def test_one_low_block_is_chance(self):
        self.assertTrue(box.blocks_ok(self.NIGHT, [self.LOW, self.OK, self.LOW]))

    def test_two_low_blocks_in_a_row_fail(self):
        self.assertFalse(box.blocks_ok(self.NIGHT, [self.OK, self.LOW, 0.0]))

    def test_an_outage_after_the_first_block_fails(self):
        # Devices heard early must not hide uplinks that stopped later.
        self.assertFalse(box.blocks_ok(self.NIGHT, [10 / 300, 0.0, 0.0]))

    def test_a_quiet_baseline_cant_fail(self):
        # Under 15 devices in 15 minutes a block expects under 5, so an empty
        # one is chance; the other checks still run.
        self.assertTrue(box.blocks_ok(14 / 900, [0.0, 0.0, 0.0]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
