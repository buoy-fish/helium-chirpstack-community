#!/usr/bin/env python3
"""What must stay true of the console box config after every upstream bump.

Runs against the patched tree (build/src, or the path in $SRC). Stdlib only.

The broker requires a password (patch 0001), so every internal MQTT client
must carry credentials. One without them can't connect, and LoRa traffic
stops. This happened for real (2026-06-12), and main's blank region backends
would have done it again (2026-06-30). Upstream adds regions and bridges over
time with blank credentials, so each bump has to be re-checked.
"""
import os
import pathlib
import re
import sys
import tomllib
import unittest

SRC = pathlib.Path(os.environ.get("SRC", pathlib.Path(__file__).resolve().parent.parent / "build" / "src"))
CONF = SRC / "chirpstack" / "configuration"
COMPOSE = SRC / "chirpstack" / "docker-compose.yml"
PLACEHOLDER = "@MQTT_INTERNAL_PASSWORD@"
INTERNAL_USER = "chirpstack_internal"

# Compose services upstream ships without a config directory in the repo.
# Docker creates an empty dir on the box and the bridge runs on defaults
# (anonymous, wrong broker host), so it never carries traffic. We don't operate
# these regions. If upstream adds the config, this test fails: drop the entry
# and let the credential checks cover it.
UPSTREAM_BRIDGES_WITHOUT_CONFIG = {"chirpstack-gateway-bridge-as923-1c"}


def mqtt_clients(node, path=""):
    """Yield (path, table) for every TOML table that names an MQTT server."""
    if isinstance(node, dict):
        servers = node.get("server", node.get("servers"))
        if isinstance(servers, str):
            servers = [servers]
        if isinstance(servers, list) and any(re.match(r"(tcp|ssl|tls|ws|wss|mqtt|mqtts)://", str(s)) for s in servers):
            yield path, node
        for k, v in node.items():
            yield from mqtt_clients(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from mqtt_clients(v, f"{path}[{i}]")


def compose_text():
    return COMPOSE.read_text()


def compose_service_block(name):
    m = re.search(rf"^  {re.escape(name)}:\n((?:    .*\n|\s*\n)+)", compose_text(), re.M)
    if not m:
        raise AssertionError(f"compose has no service {name}")
    return m.group(1)


class BrokerTest(unittest.TestCase):
    def test_broker_refuses_anonymous_clients(self):
        conf = (CONF / "mosquitto" / "mosquitto.conf").read_text()
        self.assertRegex(conf, r"(?m)^allow_anonymous false$")
        self.assertRegex(conf, r"(?m)^password_file /mosquitto/config/password_file$")
        self.assertRegex(conf, r"(?m)^acl_file /mosquitto/config/acl.conf$")

    def test_internal_user_has_full_access_in_acl(self):
        acl = (CONF / "mosquitto" / "acl.conf").read_text()
        self.assertRegex(acl, rf"(?m)^user {INTERNAL_USER}\ntopic readwrite #$")

    def test_internal_user_can_read_the_broker_stats(self):
        # `#` doesn't match `$SYS/...` in mosquitto, so without this line the
        # exporter (which logs in as the internal user) gets no broker_* series:
        # it served only Go runtime metrics from June to December 2026 (#22).
        acl = (CONF / "mosquitto" / "acl.conf").read_text()
        self.assertRegex(acl, rf"(?m)^user {INTERNAL_USER}\ntopic readwrite #\ntopic read \$SYS/#$")

    def test_password_file_and_acl_survive_a_container_recreate(self):
        # 2026-06-12: both lived only in the container layer; a recreate wiped
        # them and mosquitto crash-looped for 1h47m.
        block = compose_service_block("mosquitto")
        self.assertIn("/mosquitto/config/password_file", block)
        self.assertIn("/mosquitto/config/acl.conf", block)


class InternalClientsTest(unittest.TestCase):
    def assert_has_credentials(self, where, table):
        self.assertEqual(table.get("username"), INTERNAL_USER, f"{where}: username")
        self.assertEqual(table.get("password"), PLACEHOLDER, f"{where}: password")

    def test_chirpstack_and_every_region_backend_authenticate(self):
        files = sorted((CONF / "chirpstack").glob("*.toml"))
        self.assertGreater(len(files), 30, "region files moved?")
        for f in files:
            clients = list(mqtt_clients(tomllib.loads(f.read_text())))
            if f.name.startswith("region_") or f.name == "chirpstack.toml":
                self.assertTrue(clients, f"{f.name}: no MQTT client table found")
            for path, table in clients:
                self.assert_has_credentials(f"{f.name}:{path}", table)

    def test_every_gateway_bridge_config_authenticates(self):
        dirs = sorted(CONF.glob("chirpstack-gateway-bridge-*"))
        self.assertTrue(dirs)
        for d in dirs:
            cfg = tomllib.loads((d / "chirpstack-gateway-bridge.toml").read_text())
            clients = list(mqtt_clients(cfg))
            self.assertTrue(clients, f"{d.name}: no MQTT client table")
            for path, table in clients:
                self.assert_has_credentials(f"{d.name}:{path}", table)

    def test_every_compose_bridge_has_a_config_dir(self):
        mounted = set(re.findall(r"/helium/configuration/(chirpstack-gateway-bridge-[\w-]+):", compose_text()))
        in_repo = {d.name for d in CONF.glob("chirpstack-gateway-bridge-*")}
        self.assertEqual(mounted - in_repo, UPSTREAM_BRIDGES_WITHOUT_CONFIG)

    def test_console_listener_authenticates(self):
        props = (CONF / "helium" / "configuration.properties").read_text(encoding="latin-1")  # Java .properties
        self.assertRegex(props, rf"(?m)^mqtt\.login={INTERNAL_USER}$")
        self.assertRegex(props, rf"(?m)^mqtt\.password={re.escape(PLACEHOLDER)}$")

    def test_exporter_authenticates(self):
        block = compose_service_block("mosquitto_exporter")
        self.assertIn(f"--user {INTERNAL_USER} --pass {PLACEHOLDER}", block)


class PurgeTest(unittest.TestCase):
    def test_no_automatic_tenant_or_user_purge_is_switched_on(self):
        # Patch 0005: either flag on lets cleanUsers() delete ChirpStack tenants,
        # cascading to their devices. Both must stay off (missing = off).
        props = (CONF / "helium" / "configuration.properties").read_text(encoding="latin-1")
        for flag in ("helium.user.purge.enable", "helium.user.purge.banned.enable"):
            self.assertNotRegex(props, rf"(?m)^{re.escape(flag)}\s*=\s*true", flag)
        self.assertRegex(props, r"(?m)^helium\.user\.purge\.banned\.enable=false$")


class SubstitutionTest(unittest.TestCase):
    def test_installer_substitutes_every_file_that_carries_the_placeholder(self):
        # A placeholder the installer misses reaches the broker as a literal
        # password: auth fails, LoRa stops.
        script = (SRC / "makeiteasy.sh").read_text()
        carriers = {p.relative_to(SRC).as_posix() for p in (SRC / "chirpstack").rglob("*")
                    if p.is_file() and PLACEHOLDER in p.read_text(errors="ignore")}
        self.assertTrue(carriers)
        sed = 'sed -i "s/@MQTT_INTERNAL_PASSWORD@/$MQTT_INTERNAL_PASSWORD/g"'
        finds = [ln for ln in script.splitlines()
                 if ln.strip().startswith("find /helium/configuration ") and f"-exec {sed} {{}} +" in ln]
        self.assertTrue(finds, "no find ... -exec sed for the placeholder under /helium/configuration")
        for c in sorted(carriers):
            if c == "chirpstack/docker-compose.yml":
                self.assertIn(f"{sed} /helium/docker-compose.yml", script)
            else:
                # makeiteasy copies chirpstack/configuration/ to /helium/configuration/.
                self.assertTrue(c.startswith("chirpstack/configuration/"), f"{c} is outside the substituted tree")
                ext = pathlib.PurePath(c).suffix
                self.assertTrue(any(f'-name "*{ext}"' in ln for ln in finds),
                                f"{c} carries the placeholder but the substitution never matches *{ext}")

    def test_generated_passwords_come_from_a_csprng(self):
        script = (SRC / "makeiteasy.sh").read_text()
        self.assertTrue(re.search(r"MQTT_INTERNAL_PASSWORD=`openssl rand ", script), "internal MQTT password not from openssl rand")
        self.assertFalse(re.search(r"MQTT_\w+_PASSWORD=`echo \$RANDOM", script), "MQTT password from $RANDOM (~30 bits)")


if __name__ == "__main__":
    if not SRC.is_dir():
        sys.exit(f"no patched tree at {SRC}; run ci/apply.sh first")
    unittest.main()
