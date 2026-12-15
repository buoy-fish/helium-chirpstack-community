#!/usr/bin/env bash
# Deploys one packaging commit's console image and front to the console box
# (ADR-0024). The SSM document runs it as root:  deploy.sh SHA RUN_DIR
#
# It changes only the helium service's image line in /helium/docker-compose.yml
# and /helium/front; every other box file is kept. Everything before the swap
# only reads (the rehearsal runs on a copy, see rehearse.sh), so a failure
# there leaves the box as it was. A failure after the
# swap runs rollback.sh before exiting. Once the console is up it execs
# watch.sh (the 15-minute window). The uplink path (bridges, mosquitto,
# ChirpStack) isn't restarted. It keeps the last 3 runs' dirs (dumps included).
set -euo pipefail
. "$(dirname "$0")/common.sh"
sha=${1:?usage: deploy.sh SHA RUN_DIR}
run=${2:?usage: deploy.sh SHA RUN_DIR}
[ ! -e "$run" ] || die "$run exists: one run dir per workflow run"
# Disk: keep the 2 newest earlier runs (each holds a full dump) and only this
# commit's checkout. The box also hosts production Postgres.
base=$(dirname "$(dirname "$run")")
find "$base/runs" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\n' 2>/dev/null \
  | sort -rn | tail -n +3 | cut -d' ' -f2- | xargs -r rm -rf
find "$base/src" -mindepth 1 -maxdepth 1 -type d ! -name "$(basename "$SRC")" -exec rm -rf {} +
mkdir -p "$run"; chmod 700 "$run"
exec > >(tee -a "$run/deploy.log") 2>&1
echo "$sha" > "$run/sha"

T prepare
image=ghcr.io/buoy-fish/hcc-console:$sha
docker pull -q "$image" >/dev/null || die "can't pull $image (only packaging commits are published)"
digest=$(docker image inspect --format '{{index .RepoDigests 0}}' "$image")
echo "image $digest"
"$SRC/ci/apply.sh" >/dev/null
# The front bakes in the box's own values (map key included), read from the
# front running now; they never leave the box.
python3 "$SRC/ci/box_config_diff.py" --box /helium --src "$SRC/build/src" \
  --write-front-env "$run/front.env" > "$run/box-config.txt"
"$SRC/ci/build-front.sh" "$run/front.env" "$run/front.tgz" >/dev/null
rm -rf "$SRC/build"  # upstream clone + node_modules; the packed front is in $run
echo "front $run/front.tgz"

T precheck
[ -d "$TEXTFILE_DIR" ] || die "no $TEXTFILE_DIR (node_exporter textfile collector)"
old=$(python3 "$BOX" current-image docker-compose.yml helium)
[ "$old" != "$digest" ] || die "the box already runs $digest"
echo "$old" > "$run/image.pre"
check_http || die "the console fails its checks before the deploy; fix that first"
counts > "$run/counts-before.txt"; cat "$run/counts-before.txt"
# Baseline: devices heard from in the 15 minutes before; the window compares
# against it.
n=$(seen_since $(( $(date +%s) - 900 ))) || die "can't read device.last_seen_at"
rate 0 "$n" 900 > "$run/baseline-rate"
echo "baseline: $n devices heard from in the last 15 min"
[ -f "$TEXTFILE" ] && cp -a "$TEXTFILE" "$run/textfile.pre"

T dump
# Online and consistent (pg_dump reads one snapshot). Restoring it is a
# person's call, never automatic: see rollback.sh.
dc exec -T postgres pg_dump -U postgres -Fc chirpstack > "$run/chirpstack.dump"
chmod 600 "$run/chirpstack.dump"
[ -s "$run/chirpstack.dump" ] || die "empty dump"

T rehearse
# The new console on a copy of that dump, cut off from everything, with the
# box's own Postgres, Redis and Mosquitto images (rehearse.sh).
pg_image=$(python3 "$BOX" current-image docker-compose.yml postgres)
redis_image=$(python3 "$BOX" current-image docker-compose.yml redis)
mqtt_image=$(python3 "$BOX" current-image docker-compose.yml mosquitto)
PG_IMAGE=$pg_image REDIS_IMAGE=$redis_image MQTT_IMAGE=$mqtt_image \
  "$SRC/deploy/rehearse.sh" "$image" "$run/chirpstack.dump" "$run/rehearsal" \
  || die "the rehearsal on a copy of the database failed; nothing on the box changed (details: $run/rehearsal)"

T swap
cp -a docker-compose.yml "$run/docker-compose.yml.pre"
cp -a /helium/front "$run/front.pre"
swapped=yes
on_exit(){
  local rc=$?
  if [ "$rc" != 0 ] && [ "$swapped" = yes ]; then
    echo "!! deploy failed after the swap: rolling back"
    "$SRC/deploy/rollback.sh" "$sha" "$run" || true
  fi
}
trap on_exit EXIT
python3 "$BOX" swap-image docker-compose.yml helium "$digest"
changed=$(diff "$run/docker-compose.yml.pre" docker-compose.yml | grep -c '^>' || true)
[ "$changed" = 1 ] || die "expected 1 changed line in docker-compose.yml, got $changed"
clear_dir /helium/front
tar -xzf "$run/front.tgz" -C /helium/front
[ -s /helium/front/index.html ] && [ -d /helium/front/_nuxt ] || die "front did not unpack as expected"

T up
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
echo "$since" > "$run/since"
dc up -d helium >/dev/null
wait_started "$since" || die "console not started after 10 min"
check_http || die "the new console fails its checks"
container_state > "$run/container"  # watch.sh fails on any restart after this
write_textfile "$sha"
swapped=finished
T finished
echo "deployed $sha ($digest)"
# Straight into the window, in this same command: a deploy that lands is always
# watched, even if the runner that started it has gone.
exec "$SRC/deploy/watch.sh" "$sha" "$run"
