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


class Counter(unittest.TestCase):
    METRICS = """# HELP broker_messages_received The total number of messages received
# TYPE broker_messages_received gauge
broker_messages_received 1.2345e+06
broker_messages_received_other 7
"""

    def test_reads_one_value_exactly_by_name(self):
        self.assertEqual(box.counter(self.METRICS, "broker_messages_received"), 1234500.0)

    def test_missing_counter_refuses(self):
        # A check whose input is gone must fail loudly, never pass.
        with self.assertRaises(box.Refused):
            box.counter(self.METRICS, "broker_publish_messages_received")


class UplinkRate(unittest.TestCase):
    def test_a_quarter_of_the_baseline_or_more_passes(self):
        self.assertTrue(box.rate_ok(baseline=2.0, now=0.5))

    def test_less_than_a_quarter_fails(self):
        self.assertFalse(box.rate_ok(baseline=2.0, now=0.4))

    def test_a_quiet_baseline_cant_fail(self):
        # Nothing to compare against at 3 a.m.; the other checks still run.
        self.assertTrue(box.rate_ok(baseline=0.01, now=0.0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
