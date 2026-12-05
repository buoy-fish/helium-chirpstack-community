#!/usr/bin/env python3
"""Tests for ci/box_config_diff.py: its report must never carry a secret.

Stdlib only. Run: ci/test_box_config_diff.py -v
"""
import io
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import box_config_diff as bcd  # noqa: E402

SECRETS = [
    "hunter2-box-only-value",
    "c0ffee1234567890deadbeef1234567890abcdef0011",
    "s3cretDbPass",
    "AIzaFakeMapKey0123456789abcdefXYZ",
    "mqtt-int-pass-9f8e7d",
    "-----BEGIN PRIVATE KEY-----",
]


def write(root, rel, text):
    p = pathlib.Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text)


class MaskTest(unittest.TestCase):
    def setUp(self):
        self.m = bcd.Masker(b"k" * 16)

    def test_secret_named_values_are_masked_but_keys_stay(self):
        for line, key in [
            ('secret="hunter2-box-only-value"', "secret"),
            ("chirpstack.api.secret=hunter2-box-only-value", "chirpstack.api.secret"),
            ("      - POSTGRES_PASSWORD=hunter2-box-only-value", "POSTGRES_PASSWORD"),
            ('  "password": "hunter2-box-only-value",', "password"),
            ("jwt_secret: hunter2-box-only-value", "jwt_secret"),
        ]:
            out = self.m.line(line)
            self.assertNotIn("hunter2", out, line)
            self.assertIn(key, out, line)

    def test_equal_values_mask_equal_and_different_values_differ(self):
        a = self.m.line('secret="one-value"')
        self.assertEqual(a, self.m.line('secret="one-value"'))
        self.assertNotEqual(a, self.m.line('secret="other-value"'))

    def test_masking_depends_on_the_run_key(self):
        other = bcd.Masker(b"x" * 16)
        self.assertNotEqual(self.m.line('secret="one-value"'), other.line('secret="one-value"'))

    def test_url_password_is_masked_user_and_host_stay(self):
        out = self.m.line('dsn="postgres://chirpstack:s3cretDbPass@postgres/chirpstack?sslmode=disable"')
        self.assertNotIn("s3cretDbPass", out)
        self.assertIn("postgres://chirpstack:", out)
        self.assertIn("@postgres/chirpstack", out)

    def test_cli_password_flags_are_masked(self):
        out = self.m.line("command: mosquitto_sub --user chirpstack_internal --pass mqtt-int-pass-9f8e7d -t x")
        self.assertNotIn("mqtt-int-pass", out)
        self.assertIn("--user chirpstack_internal", out)

    def test_long_random_strings_are_masked_wherever_they_are(self):
        out = self.m.line('servers=["tcp://x"]  # c0ffee1234567890deadbeef1234567890abcdef0011')
        self.assertNotIn("c0ffee", out)

    def test_more_secret_shapes_are_masked(self):
        for line, secret in [
            ("export HELIUM_DB_PASSWORD=Hunter2pw", "Hunter2pw"),
            ("      -e POSTGRES_PASSWORD=Hunter2pw", "Hunter2pw"),
            ('servers=["redis://:Hunter2pw@redis/"]', "Hunter2pw"),
            ("helium.stripe.key.private=sk_live_abc123", "sk_live_abc123"),
            ("passphrase=Hunter2pw", "Hunter2pw"),
        ]:
            self.assertNotIn(secret, self.m.line(line), line)

    def test_a_secret_keyed_value_is_masked_whole_by_the_key_rule_alone(self):
        for line, rest in [("password=abc def", "def"), ("password: two words  # note", "words"),
                           ("password=abc,def", "def"), ("pass=abc;def", "def"), ('secret="abc" def', "def")]:
            out = self.m.line(line)  # no vocab: the key rule must cover it
            self.assertNotIn(rest, out, line)
        self.assertTrue(self.m.line("password: two words  # note").endswith("  # note"))

    def test_secret_keys_inside_a_line_are_masked(self):
        for line in ["spring.datasource.url=jdbc:postgresql://h/db?user=u&password=admin",
                     'db = { password = "admin" }', 'command: ["mosquitto", "--password", "admin"]']:
            self.assertNotIn("admin", self.m.line(line), line)

    def test_masking_keeps_closing_quotes_and_trailing_comments(self):
        self.assertRegex(self.m.line('secret="abc"  # rotated'), r'^secret="<<m:[0-9a-f]{6}>>"  # rotated$')

    def test_ordinary_config_is_left_readable(self):
        for line in ['server="tcp://mosquitto:1883"', "image: chirpstack/chirpstack:4.18.0",
                     'enabled_regions=["us915_1"]', "helium.user.purge.enable=false",
                     "      - /helium/configuration/chirpstack:/etc/chirpstack",
                     "force_gws_private=false", "helium.grpc.private.keyfile.path=/etc/helium/pkey.bin",
                     "helium.grpc.public.key=14abc", "spring.mail.password=", "password = \"\""]:
            self.assertEqual(self.m.line(line), line)


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box = pathlib.Path(self.tmp.name) / "helium"
        self.src = pathlib.Path(self.tmp.name) / "src"
        tree = self.src / "chirpstack"
        write(tree, "docker-compose.yml", "services:\n  chirpstack:\n    image: chirpstack/chirpstack:4.18.0\n")
        write(self.box, "docker-compose.yml", "services:\n  chirpstack:\n    image: chirpstack/chirpstack:4.11.0\n")
        write(tree, "configuration/chirpstack/chirpstack.toml",
              '[api]\nsecret="you-must-replace-this"\n[postgresql]\ndsn="postgres://chirpstack:chirpstack@postgres/chirpstack"\n')
        write(self.box, "configuration/chirpstack/chirpstack.toml",
              '[api]\nsecret="hunter2-box-only-value"\n[postgresql]\ndsn="postgres://chirpstack:chirpstack@postgres/chirpstack"\n')
        write(tree, "configuration/chirpstack/region_us915_1.toml", "[[regions]]\nid=1\n")
        write(self.box, "configuration/chirpstack/region_us915_1.toml", "[[regions]]\nid=1\n")
        write(tree, "configuration/nginx/default.conf.withssl", "server {}\n")
        write(self.box, "configuration/mosquitto/password_file", "chirpstack_internal:$7$101$mqtt-int-pass-9f8e7d\n")
        write(self.box, "configuration/ssl/live/key.pem", "-----BEGIN PRIVATE KEY-----\nAAAA\n")
        write(self.box, "configuration/helium/extra.properties", "map.key=AIzaFakeMapKey0123456789abcdefXYZ\nfoo=bar\n")
        write(self.box, "cli/keypair.bin", b"\x00\x01binary c0ffee1234567890deadbeef1234567890abcdef0011")
        write(self.box, "postgresql/base/1", "s3cretDbPass data page")
        write(self.box, "front/index.html", "<html></html>")
        self.m = bcd.Masker(b"k" * 16)

    def tearDown(self):
        self.tmp.cleanup()

    def results(self):
        return {r.path: r for r in bcd.compare(self.box, self.src / "chirpstack", self.m)}

    def test_each_file_gets_a_status(self):
        r = self.results()
        self.assertEqual(r["docker-compose.yml"].status, "differs")
        self.assertEqual(r["configuration/chirpstack/chirpstack.toml"].status, "differs")
        self.assertEqual(r["configuration/chirpstack/region_us915_1.toml"].status, "same")
        self.assertEqual(r["configuration/nginx/default.conf.withssl"].status, "tree-only")
        self.assertEqual(r["configuration/helium/extra.properties"].status, "box-only")

    def test_credential_files_are_listed_but_never_read(self):
        r = self.results()
        for p in ("configuration/mosquitto/password_file", "configuration/ssl/live/key.pem", "cli/keypair.bin"):
            self.assertEqual(r[p].status, "box-only", p)
            self.assertTrue(r[p].withheld, p)
            self.assertEqual(r[p].lines, [], p)

    def test_data_directories_and_the_front_are_not_walked(self):
        paths = self.results().keys()
        self.assertFalse([p for p in paths if p.startswith(("postgresql/", "front/"))])

    def test_secret_values_still_equal_to_the_template_are_named(self):
        kept = bcd.defaults_kept(self.box, self.src / "chirpstack")
        self.assertIn(("configuration/chirpstack/chirpstack.toml", "dsn"), kept)
        self.assertNotIn(("configuration/chirpstack/chirpstack.toml", "secret"), kept)

    def test_switches_and_paths_are_not_reported_as_shared_secrets(self):
        for root in (self.box, self.src / "chirpstack"):
            write(root, "configuration/chirpstack/region_eu868.toml", "force_gws_private=false\n")
            write(root, "configuration/helium/configuration.properties",
                  "helium.grpc.private.keyfile.path=/etc/helium/pkey.bin\nspring.mail.password=\n"
                  "mqtt.password=@MQTT_INTERNAL_PASSWORD@\n")
        keys = {k for _, k in bcd.defaults_kept(self.box, self.src / "chirpstack")}
        self.assertNotIn("force_gws_private", keys)
        self.assertNotIn("helium.grpc.private.keyfile.path", keys)
        self.assertNotIn("spring.mail.password", keys)  # empty: nothing to share
        self.assertIn("mqtt.password", keys)  # a placeholder left on the box breaks the broker

    def test_report_says_when_the_front_could_not_be_read(self):
        out = io.StringIO()
        with redirect_stdout(out):
            bcd.report(self.box, self.src, self.m, front=None)
        self.assertIn("not read: no", out.getvalue())

    def test_anything_the_public_template_never_says_is_masked_on_the_box_side(self):
        sql = "    create role chirpstack with login password 'Hunter2pw';"
        write(self.src / "chirpstack", "configuration/postgresql/initdb/001-init-chirpstack.sh",
              "    create role chirpstack with login password '@DBPASSWORD@';\n")
        write(self.box, "configuration/postgresql/initdb/001-init-chirpstack.sh", sql + "\n")
        write(self.box, "configuration/helium/notes.yml",
              "mqtt_x: hunter.ab\npw: Abc$12345\n  abcdefPASS:\nZm9vYmFyYmF6=\nport: 8080\n")
        r = self.results()
        diff = "\n".join(r["configuration/postgresql/initdb/001-init-chirpstack.sh"].lines)
        self.assertNotIn("Hunter2pw", diff)
        self.assertIn("create role chirpstack with login password", diff)
        box_only = "\n".join(r["configuration/helium/notes.yml"].lines)
        for hidden in ("hunter.ab", "12345", "abcdefPASS", "Zm9vYmFyYmF6", "8080", "mqtt_x"):
            self.assertNotIn(hidden, box_only)
        self.assertIn("chirpstack/chirpstack:4.11.0", "\n".join(r["docker-compose.yml"].lines))  # image lines stay readable

    def test_a_binary_box_file_is_not_called_a_credential(self):
        write(self.box, "configuration/grafana/cache.db", b"\x00\x01data")
        r = self.results()["configuration/grafana/cache.db"]
        self.assertEqual((r.status, r.withheld, r.binary), ("box-only", False, True))

    def test_the_whole_report_carries_no_secret(self):
        out = io.StringIO()
        with redirect_stdout(out):
            bcd.report(self.box, self.src, self.m, front=None)
        text = out.getvalue()
        for s in SECRETS:
            self.assertNotIn(s, text)
        self.assertIn("chirpstack/chirpstack:4.11.0", text)  # the diff itself still shows
        self.assertNotIn("foo=bar", text)  # box-only: text the template never says is masked, keys too


NUXT = ('<html><script>window.__NUXT__=function(t,e,n){return{config:{apiHost:"https://console.example.invalid",'
        'chirpstackHost:t,defaultTenant:"",consoleName:"Ex\\u0041mple \\"q\\"",maxDevices:500,disablePurchase:e,'
        'community:!0,cdn:null,gone:void 0,mapApiKey:n,_app:{basePath:"/",list:[1,"a"]}}}}'
        '("https://console.example.invalid/",!1,"AIzaFakeMapKey0123456789abcdefXYZ");</script></html>')


class NuxtPayloadTest(unittest.TestCase):
    def test_reads_the_runtime_config_without_running_it(self):
        cfg = bcd.nuxt_config(NUXT)
        self.assertEqual(cfg["chirpstackHost"], "https://console.example.invalid/")  # a parameter
        self.assertEqual(cfg["consoleName"], 'ExAmple "q"')
        self.assertIs(cfg["disablePurchase"], False)
        self.assertIs(cfg["community"], True)
        self.assertEqual(cfg["maxDevices"], 500)
        self.assertIsNone(cfg["gone"])
        self.assertEqual(cfg["_app"]["list"], [1, "a"])
        self.assertEqual(bcd.front_env(cfg)["MAP_KEY"], "AIzaFakeMapKey0123456789abcdefXYZ")

    def test_anything_but_literals_is_refused(self):
        for evil in ['apiHost:require("child_process")', 'apiHost:"a"+"b"', 'apiHost:(1)',
                     'apiHost:t.constructor', 'apiHost:`x`']:
            html = NUXT.replace('apiHost:"https://console.example.invalid"', evil)
            with self.assertRaises(ValueError, msg=evil):
                bcd.nuxt_config(html)

    def test_deep_nesting_is_refused_not_a_crash(self):
        html = NUXT.replace('maxDevices:500', 'maxDevices:' + "[" * 5000 + "]" * 5000)
        with self.assertRaises(ValueError):
            bcd.nuxt_config(html)

    def test_plain_object_and_parenthesised_payloads_are_read(self):
        plain = '<script>window.__NUXT__={config:{apiHost:"https://a.invalid"}};</script>'
        self.assertEqual(bcd.nuxt_config(plain)["apiHost"], "https://a.invalid")
        paren = ('<script>window.__NUXT__=(function(t){return {config:{apiHost:t}}}("https://b.invalid"));'
                 '</script>')
        self.assertEqual(bcd.nuxt_config(paren)["apiHost"], "https://b.invalid")

    def test_a_page_without_the_payload_is_refused(self):
        with self.assertRaises(ValueError):
            bcd.nuxt_config("<html></html>")


class FrontEnvTest(unittest.TestCase):
    CONFIG = {"apiHost": "https://console.example.invalid", "chirpstackHost": "https://console.example.invalid/",
              "defaultTenant": "00000000-0000-0000-0000-000000000001", "consoleName": "Example",
              "termAndUse": "/", "maxDevices": 500, "disablePurchase": "true", "disableNewTenant": "true",
              "disableStatTenant": "false", "disableCaptcha": "true", "community": "true",
              "mapApiKey": "AIzaFakeMapKey0123456789abcdefXYZ", "signupEndpoint": "ignored"}

    def test_maps_runtime_config_back_to_build_variables(self):
        env = bcd.front_env(self.CONFIG)
        self.assertEqual(env["API_HOST"], "https://console.example.invalid")
        self.assertEqual(env["CHIRPSTACK_HOST"], "https://console.example.invalid")  # build appends the /
        self.assertEqual(env["DEFAULT_TENANT_ID"], "00000000-0000-0000-0000-000000000001")
        self.assertEqual(env["MAP_KEY"], "AIzaFakeMapKey0123456789abcdefXYZ")
        self.assertEqual(env["DIS_FULL"], "true")
        self.assertEqual(env["MAX_DEVICES"], "500")
        self.assertNotIn("signupEndpoint", " ".join(env))

    def test_booleans_come_back_as_the_lowercase_strings_the_build_reads(self):
        env = bcd.front_env(dict(self.CONFIG, disablePurchase=False, community=True))
        self.assertEqual((env["DIS_DC_PURCHASE"], env["DIS_FULL"]), ("false", "true"))

    def test_build_variable_missing_from_the_old_front_is_left_out(self):
        cfg = dict(self.CONFIG)
        del cfg["defaultTenant"]
        self.assertNotIn("DEFAULT_TENANT_ID", bcd.front_env(cfg))

    def test_printed_env_masks_the_map_key(self):
        text = bcd.env_text(bcd.front_env(self.CONFIG), bcd.Masker(b"k" * 16))
        self.assertNotIn("AIzaFake", text)
        self.assertIn("API_HOST=https://console.example.invalid", text)

    def test_a_build_that_ignored_an_env_value_is_caught(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "front.env"
            p.write_text("# comment\nAPI_HOST=https://console.example.invalid\nDEFAULT_TENANT_ID=other\n"
                         "MAP_KEY=AIzaOtherKey0123456789abcdefXYZ\n")
            bad = bcd.front_mismatches(self.CONFIG, bcd.read_env(p), bcd.Masker(b"k" * 16))
        self.assertEqual([b.split("=")[0] for b in bad], ["DEFAULT_TENANT_ID", "MAP_KEY"])
        self.assertNotIn("AIza", " ".join(bad))

    def test_a_build_that_matches_its_env_passes(self):
        env = bcd.front_env(self.CONFIG)
        self.assertEqual(bcd.front_mismatches(self.CONFIG, env, bcd.Masker(b"k" * 16)), [])

    def test_an_existing_env_file_is_made_private_before_the_key_lands(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "front.env"
            p.write_text("old\n")
            p.chmod(0o644)
            modes = []
            real = bcd.os.fdopen
            def spy(fd, *a, **k):
                modes.append(bcd.os.fstat(fd).st_mode & 0o777)
                return real(fd, *a, **k)
            bcd.os.fdopen = spy
            try:
                bcd.write_env(p, {"MAP_KEY": "AIzaFakeMapKey0123456789abcdefXYZ"})
            finally:
                bcd.os.fdopen = real
            self.assertEqual(modes, [0o600])

    def test_a_value_that_would_add_an_env_line_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in ("x\nNODE_OPTIONS=--require /app/e.js", "x\ry", "x\0y"):
                with self.assertRaises(ValueError, msg=repr(bad)):
                    bcd.write_env(pathlib.Path(d) / "front.env", {"CONSOLE_NAME": bad})

    def test_written_env_keeps_real_values_and_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "front.env"
            bcd.write_env(p, bcd.front_env(self.CONFIG))
            self.assertIn("MAP_KEY=AIzaFakeMapKey0123456789abcdefXYZ", p.read_text())
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
