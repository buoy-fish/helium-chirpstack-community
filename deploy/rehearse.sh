#!/usr/bin/env bash
# Boots the new console on a throwaway copy of the database before deploy.sh
# swaps anything:  rehearse.sh IMAGE DUMP OUT_DIR
#
# Postgres (restored from DUMP, the dump deploy.sh just took), Redis, Mosquitto
# and the console run on an --internal docker network: nothing on it reaches
# the internet, the host or the box's own containers. So the console's
# schema changes (JPA ddl-auto=update) and boot jobs run on real data, and
# its Helium route, ChirpStack, mail and Stripe calls go nowhere. It gets no
# Helium keypair and runs with helium.grpc.enable=false (upstream's switch for
# testing migrations: without it the console exits when the key is missing),
# so the route client isn't exercised. Everything is removed on exit.
#
# Fails if the console doesn't start, doesn't answer, restarts, logs a purge,
# or a table on the copy shrinks (box.py counts-dropped, as in the window).
# Leaves in OUT_DIR: console.log, schema.diff (what the boot changed), counts.
# Prints only schema DDL (public code) and verdicts, never data: see below.
#
# Doesn't catch: anything that needs ChirpStack or Helium answering (the
# console against a different ChirpStack version), or a job that runs later
# than SOAK seconds after the start.
#
# Env (the box's defaults): CONFIG, PG_IMAGE, REDIS_IMAGE, MQTT_IMAGE, SOAK.
set -euo pipefail
image=${1:?usage: rehearse.sh IMAGE DUMP OUT_DIR}
dump=${2:?usage: rehearse.sh IMAGE DUMP OUT_DIR}
out=${3:?usage: rehearse.sh IMAGE DUMP OUT_DIR}
here=$(cd "$(dirname "$0")" && pwd)
config=${CONFIG:-/helium/configuration/helium/configuration.properties}
pg_image=${PG_IMAGE:-postgres:14-alpine}
redis_image=${REDIS_IMAGE:-redis:7-alpine}
mqtt_image=${MQTT_IMAGE:-eclipse-mosquitto:2}
soak=${SOAK:-60}

say(){ echo "   rehearsal: $*"; }
fail(){ echo "!! REHEARSAL FAILED: $*" >&2; exit 1; }
[ -s "$dump" ] || fail "no dump at $dump"
[ -r "$config" ] || fail "can't read $config"
mkdir -p "$out"

id=hcc-rehearse-$$
pw=$(head -c 18 /dev/urandom | base64 | tr -d '/+=')
cleanup(){
  docker logs "$id-console" > "$out/console.log" 2>&1 || true
  # -v: the Redis and Mosquitto images declare volumes; don't leave them.
  docker rm -fv "$id-console" "$id-pg" "$id-redis" "$id-mqtt" >/dev/null 2>&1 || true
  docker network rm "$id" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create --internal "$id" >/dev/null
# The config names the database host helium-postgres-1 and the others by their
# compose names: the aliases make those resolve to the copies, and only them.
# The copy lives in tmpfs, which counts against --memory. Ceiling: the copy must
# fit in 1g (30 MB on 2026-12-15); past that the rehearsal fails (closed),
# so raise both.
docker run -d --name "$id-pg" --network "$id" --network-alias helium-postgres-1 --network-alias postgres \
  --memory 2g --tmpfs /var/lib/postgresql/data:size=1g -e POSTGRES_PASSWORD="$pw" "$pg_image" >/dev/null
docker run -d --name "$id-redis" --network "$id" --network-alias redis --memory 256m "$redis_image" >/dev/null
docker run -d --name "$id-mqtt" --network "$id" --network-alias mosquitto --memory 128m \
  "$mqtt_image" mosquitto -c /mosquitto-no-auth.conf >/dev/null

psql(){ docker exec -i "$id-pg" psql -U postgres -At -v ON_ERROR_STOP=1 "$@"; }
# Over TCP: the entrypoint's first-boot server answers on the socket only,
# then restarts; the final server is the one that listens on 127.0.0.1.
ready(){ docker exec "$id-pg" pg_isready -q -h 127.0.0.1 -U postgres; }
for _ in $(seq 60); do ready && break; sleep 1; done
ready || fail "the copy's Postgres didn't start"
# Same owner as prod, so a schema change prod's role can't make fails here
# too. --no-acl: grants name roles only prod has (claude_ro); owners stay.
psql -c "create role chirpstack login password '$pw'" >/dev/null
# Errors to a file: a failed COPY quotes the row.
docker exec -i "$id-pg" pg_restore -U postgres --create -d postgres --no-acl --exit-on-error \
  < "$dump" 2> "$out/restore.log" || fail "the dump didn't restore (on the box: $out/restore.log)"
# -s, less the random \restrict tokens newer pg_dump writes on every run.
schema(){ docker exec "$id-pg" pg_dump -U postgres -s chirpstack | grep -Ev '^\\(un)?restrict '; }
schema > "$out/schema.before.sql"
psql -d chirpstack < "$here/counts.sql" > "$out/counts.before"
say "database copy restored ($(grep -c . "$out/counts.before") tables counted)"

since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
# Env beats the config file in Spring. Only these change: the copy's
# credentials (its Redis has no password; its Mosquitto takes any login) and
# the Helium route client, off.
docker run -d --name "$id-console" --network "$id" --memory 2g \
  -v "$config:/configuration.properties:ro" \
  -e SPRING_DATASOURCE_PASSWORD="$pw" -e SPRING_DATA_REDIS_PASSWORD= -e HELIUM_GRPC_ENABLE=false \
  "$image" >/dev/null
started=
for _ in $(seq 120); do
  grep -q "Started ConsoleApplication" < <(docker logs --since "$since" "$id-console" 2>&1) && { started=1; break; }
  [ "$(docker inspect -f '{{.State.Running}}' "$id-console")" = true ] || break
  sleep 5
done
# Never print the console's log: this output ends up in the repo's public
# Actions log, and the log holds user and device data. It stays in $out.
[ -n "$started" ] || fail "the console didn't start on the copy (exit $(docker inspect -f '{{.State.ExitCode}}' "$id-console"); log on the box: $out/console.log)"
say "console started on the copy; watching ${soak}s"
sleep "$soak"

state=$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$id-console")
[ "$state" = "true 0" ] || fail "the console stopped or restarted on the copy ($state)"
code=$(docker exec "$id-pg" wget -q -S -O /dev/null "http://$id-console:8081/console/1.0/misc/status" 2>&1 \
  | awk '/HTTP\//{print $2}' | tail -1 || true)
[ "$code" = 200 ] || fail "the console's status page answered ${code:-nothing} on the copy (want 200)"
purges=$(docker logs --since "$since" "$id-console" 2>&1 | grep -i purge | grep -cv 'we keep it' || true)
[ "$purges" = 0 ] || fail "the console logged $purges purge line(s) on the copy"

schema > "$out/schema.after.sql"
diff "$out/schema.before.sql" "$out/schema.after.sql" > "$out/schema.diff" || true
psql -d chirpstack < "$here/counts.sql" > "$out/counts.after"
python3 "$here/box.py" counts-dropped "$out/counts.before" "$out/counts.after" \
  || fail "a table shrank on the copy"
if [ -s "$out/schema.diff" ]; then
  say "the boot changed the schema ($(grep -c '^>' "$out/schema.diff") lines added, $(grep -c '^<' "$out/schema.diff") removed):"
  grep -E '^[<>] *(CREATE|ALTER|DROP)' "$out/schema.diff" | head -30 || true
else
  say "the boot changed no schema"
fi
say "passed"
