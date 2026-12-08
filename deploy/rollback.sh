#!/usr/bin/env bash
# Puts back the console image line and front that deploy.sh replaced
# (ADR-0024 §3). Run by deploy.sh itself on a failure after the swap, or by the
# workflow when the window fails:  rollback.sh SHA RUN_DIR
#
# It does NOT restore the database. ddl-auto=update only adds tables and
# columns, so the previous image runs on the newer schema and nothing written
# since the deploy is lost. If the previous image can't start on it, restoring
# RUN_DIR/chirpstack.dump is a person's decision (it drops everything since).
set -euo pipefail
. "$(dirname "$0")/common.sh"
sha=${1:?usage: rollback.sh SHA RUN_DIR}
run=${2:?usage: rollback.sh SHA RUN_DIR}
exec > >(tee -a "$run/rollback.log") 2>&1
[ "$(cat "$run/sha" 2>/dev/null)" = "$sha" ] || die "$run doesn't belong to $sha"
for f in docker-compose.yml.pre image.pre; do [ -s "$run/$f" ] || die "$run/$f missing"; done
[ -d "$run/front.pre" ] || die "$run/front.pre missing"

T restore
cp -a docker-compose.yml "$run/docker-compose.yml.failed"
cp -a "$run/docker-compose.yml.pre" docker-compose.yml
[ "$(python3 "$BOX" current-image docker-compose.yml helium)" = "$(cat "$run/image.pre")" ] \
  || die "restored compose doesn't pin $(cat "$run/image.pre")"
clear_dir /helium/front
cp -a "$run/front.pre/." /helium/front/

# deploy.sh can fail after the swap but before the console restarted: then
# the old console is still running and restoring the files was enough.
if [ "$(running_image)" = "$(cat "$run/image.pre")" ]; then
  echo "the console never switched images; files restored"
else
  T up
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  dc up -d helium >/dev/null
  wait_started "$since" || die "the previous console didn't start on the current schema. A person decides: logs (docker compose logs helium), then maybe restore $run/chirpstack.dump"
fi
check_http || die "the previous console fails its checks too"
if [ -f "$run/textfile.pre" ]; then cp -a "$run/textfile.pre" "$TEXTFILE"; else rm -f "$TEXTFILE"; fi
T "rolled back to $(cat "$run/image.pre")"
