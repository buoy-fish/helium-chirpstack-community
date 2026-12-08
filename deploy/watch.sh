#!/usr/bin/env bash
# The 15-minute window after deploy.sh (ADR-0024 §3). The SSM document runs it
# as root:  watch.sh SHA RUN_DIR
# Exit 0: the console stayed healthy for the whole window. On a failed check it
# runs rollback.sh itself, here on the box, then exits 1: a cancelled or
# timed-out workflow can't skip the rollback. After the window, failures are a
# person's call (alerts), never an automatic rollback.
set -euo pipefail
. "$(dirname "$0")/common.sh"
sha=${1:?usage: watch.sh SHA RUN_DIR}
run=${2:?usage: watch.sh SHA RUN_DIR}
WINDOW=${WINDOW:-900}
exec > >(tee -a "$run/watch.log") 2>&1
[ "$(cat "$run/sha")" = "$sha" ] || die "$run belongs to $(cat "$run/sha"), not $sha"
since=$(cat "$run/since")
baseline=$(cat "$run/baseline-rate")
expected=$(cat "$run/container")  # written by deploy.sh once the console was up
fail(){
  echo "!! WINDOW FAILED: $*" >&2
  "$SRC/deploy/rollback.sh" "$sha" "$run" || echo "!! ROLLBACK FAILED: a person must act now" >&2
  exit 1
}
[ "$(container_state)" = "$expected" ] || fail "the console restarted between deploy and watch"

T "window ${WINDOW}s"
end=$(( $(date +%s) + WINDOW ))
m0=$(broker_received); m0_at=$(date +%s)
while [ "$(date +%s)" -lt "$end" ]; do
  sleep 60
  # The same container, still running: a crash loop restarts it.
  [ "$(container_state)" = "$expected" ] || fail "the console container stopped or restarted"
  check_http || fail "the console stopped answering"
  counts > "$run/counts-now.txt"
  python3 "$BOX" counts-dropped "$run/counts-before.txt" "$run/counts-now.txt" || fail "a table shrank (purge?)"
  n=$(purge_lines "$since"); [ "$n" = 0 ] || fail "$n purge lines in the console log"
  now=$(date +%s)
  if [ $(( now - m0_at )) -ge 300 ]; then
    m1=$(broker_received) || fail "mosquitto exporter stopped answering"
    if python3 -c "import sys; sys.exit(float(sys.argv[1]) < float(sys.argv[2]))" "$m1" "$m0"; then
      python3 "$BOX" rate-ok "$baseline" "$(rate "$m0" "$m1" $(( now - m0_at )))" || fail "uplinks dropped"
    fi  # else the broker restarted: start a new 5-minute block
    m0=$m1; m0_at=$now
  fi
  echo "ok +$(( now - end + WINDOW ))s"
done
T "window passed"
