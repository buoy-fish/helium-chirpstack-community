# What we change in upstream disk91/helium-chirpstack-community

We build the console from **stock disk91** at the commit in `UPSTREAM`, plus the
patches below, applied in order by `ci/apply.sh`. Each row names the check that
turns a bump PR red if upstream breaks it.

| Patch | What | Check | Why |
|---|---|---|---|
| `0001` console box config | The ChirpStack broker refuses anonymous clients (`password_file`, ACL). Every internal client (ChirpStack, all region backends, gateway bridges, the console's `MqttLoRaListener`, the exporter) logs in as `chirpstack_internal` / `@MQTT_INTERNAL_PASSWORD@`. `makeiteasy.sh` substitutes the placeholder in `*.toml`, `*.properties` and the compose file, using `openssl rand`. `password_file` and `acl.conf` are bind-mounted. Also includes Redis stream tuning and grafana/prometheus data-dir ownership. | `ci/test_box_config.py` (10 checks) | The broker is published on `0.0.0.0:1883`, so it needs auth. A client without credentials stops all LoRa traffic (2026-06-12 outage: pwfile lost on recreate; 2026-06-30: `main`'s blank region backends would have repeated it). |
| `0002` npm front build | `Makefile` and lint scripts use npm, not yarn. Lockfile reconciled. | the Nuxt build in `ci/run.sh` | Upstream ships `package-lock.json` but still calls yarn. |
| `0003` Access shim | `GET /console/1.0/sign/access` verifies `Cf-Access-Jwt-Assertion` against the team JWKS and, match-only, mints the console bearer, plus a ChirpStack bearer when `chirpstack.api.secret` is set (without it, ChirpStack views ask for a login). Login page tries it first. | the gradle unit tests (`AccessJwtVerifierTest`, `AccessShimServiceTest`, `AccessShimUsersTest`, `*BearerMinterTest`) | Walk-in sign-in behind Cloudflare Access (buoy-services ADR-0002). |
| `0004` default tenant | Login seeds `localStorage.tenantId` from build-time `DEFAULT_TENANT_ID` when no tenant is selected. | **none** (front only) | ChirpStack opens the first tenant by name, which isn't ours. |
| `0005` no automatic purge | Upstream's `cleanUsers()` job (Nov 2026): its banned-user tenant deletion needs a new flag, `helium.user.purge.banned.enable` (default false), separate from the inactive-user purge (`helium.user.purge.enable`, default false). | `UserPurgeDisabledTest` (2 cases); `test_box_config` `PurgeTest`; `ci/test_upstream_guards.py` | Upstream runs it every 10 min from boot, unconditionally. It deletes the ChirpStack tenant (cascade: apps, devices, gateways) of every disabled tenant admin, even when the tenant has other owners. One such user is enough to lose a whole tenant. **Don't turn either flag on:** upstream's check also looks inverted (it re-deletes on every run, and the user delete almost never fires). |

**Every bump:** `ci/test_upstream_guards.py` lists, in the patched tree:
- every `@Scheduled` job and startup hook;
- every method that deletes in ChirpStack (`*/Delete*`) or removes from our
  Helium route (`action_v1.remove`);
- the direct callers of those methods;

each with call counts. A bump that changes any of these goes red until a human
reads it and runs `--update` (or adds a patch). It doesn't see edits *inside*
an existing method; read those in the bump diff.

## Known gaps

- **No deploy yet.** CI builds the image but doesn't push it, and nothing deploys
  it. The box still builds from its own checkout (`buoy/mqtt-auth-and-expose`
  @ `02e9865`, clean tree; verified 2026-12-04, same as 2026-06-30). Prod isn't tied to this pin until the deploy slice
  lands. That slice means: push to private ghcr, rehearse on the box against
  last night's dump, cut over, then `post-deploy-check`.
- **This pin is a big engine jump.** Prod runs ChirpStack **4.11.0**, rest-api
  4.14.1 and gateway-bridge 4.0.11 (verified 2026-12-04; containers up about
  7 months, the console 5). This upstream pins **4.18.0** throughout, with
  gateway-bridge 4.1.1. The console's JPA `ddl-auto=update` and new purge jobs run on boot.
  None of that is exercised here. The rehearsal must cover it.
- **Box config is checked statically, not booted.** Nothing starts ChirpStack
  or mosquitto with this config yet.
- **Upstream's `as923-1c` bridge has no config dir.** It's allow-listed in
  `test_every_compose_bridge_has_a_config_dir`. We don't operate AS923-1C.
- **Fresh install only:** `mosquitto_passwd -c /dev/stdout` is refused by
  mosquitto ≥ 2.1.2 (found in buoy-lns), so a fresh `makeiteasy.sh` would fail at
  the broker step. Prod is already provisioned and never re-runs that step.

## Open decisions

- **Should the broker stay public?** ADR-0006 measured **0 external clients** on
  the ChirpStack broker (2026-06-30). Upstream binds it to `127.0.0.1` with
  anonymous access. Dropping most of `0001` would delete the whole
  credential-trap class. Check `nodered` and any external client on the box
  first.
- The exporter shares `chirpstack_internal` (`readwrite #`). A read-only `$SYS/#`
  user would be tighter.

## Retired

- **polyfill.io removal** (`32e4ee6`): upstream removed it too.
- **eclipse-temurin base** (`68607ad`): upstream moved to `eclipse-temurin:25-jre`.

## Not carried over from the fork's `main`

`docs/` (reconciliation plans, drift matrix, handoffs), `scripts/`
(join-capture, downlink diagnosis) and `TODO.md` aren't part of the console.
They stay on `main`, which is kept as the archive.
