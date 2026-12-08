# shellcheck shell=bash
# Sourced by deploy/*.sh. Runs as root on the console box, from a checkout of
# this repo at the commit being deployed (the SSM document makes it).
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck disable=SC2034  # used by the scripts that source this file
BOX="$SRC/deploy/box.py"
TEXTFILE_DIR=/var/lib/node_exporter/textfile_collector
TEXTFILE=$TEXTFILE_DIR/hcc_console.prom
cd /helium || exit 1

t0=$(date +%s)
T(){ echo "== $1  $(date -u +%T)Z  +$(( $(date +%s) - t0 ))s"; }
die(){ echo "!! STOPPED: $*" >&2; exit 1; }
dc(){ docker compose "$@" 2> >(grep -v 'attribute `version`' >&2); }
q(){ dc exec -T postgres psql -U postgres -d chirpstack -At -v ON_ERROR_STOP=1; }  # SQL on stdin

# Rows a purge would remove. Read before and during the window: none may drop.
counts(){ q <<'SQL'
select 'tenant', count(*)::text from tenant
union all select 'application', count(*)::text from application
union all select 'device', count(*)::text from device
union all select 'device_profile', count(*)::text from device_profile
union all select 'gateway', count(*)::text from gateway
union all select 'api_key', count(*)::text from api_key
union all select 'user', count(*)::text from "user";
SQL
}

# The console answers: status 200, and the Access shim rejects a missing JWT
# with 403 (a 404 or 500 means the shim is gone or broken).
check_http(){
  local s a
  s=$(curl -s -o /dev/null -w '%{http_code}' -m5 http://127.0.0.1:8081/console/1.0/misc/status || true)
  a=$(curl -s -o /dev/null -w '%{http_code}' -m5 http://127.0.0.1:8081/console/1.0/sign/access || true)
  [ "$s" = 200 ] && [ "$a" = 403 ] && return 0
  echo "console answers status=$s sign/access=$a (want 200 and 403)" >&2
  return 1
}

# Devices ChirpStack heard from since epoch $1: every uplink sets
# device.last_seen_at. (Not the broker exporter: it had no $SYS access and
# reported nothing from June to December 2026, #22; ChirpStack's own record
# doesn't depend on it.)
seen_since(){ q <<<"select count(*) from device where last_seen_at > to_timestamp($1)"; }
rate(){ python3 -c "import sys; print((float(sys.argv[2]) - float(sys.argv[1])) / float(sys.argv[3]))" "$@"; }

wait_started(){  # SINCE: the console logged a clean start after it
  for _ in $(seq 1 120); do
    dc logs --no-log-prefix --since "$1" helium | grep -q "Started ConsoleApplication" && return 0
    sleep 5
  done
  return 1
}
# Any purge line except "... we keep it" (UserService.cleanUsers deciding not
# to delete). Broad on purpose: if upstream rewords its messages, this fails
# closed (a rollback), never open.
purge_lines(){
  dc logs --no-log-prefix --since "$1" helium | grep -i 'purge' | grep -cv 'we keep it' || true
}
running_image(){ docker inspect -f '{{.Config.Image}}' "$(dc ps -q helium)"; }
container_state(){ docker inspect -f '{{.State.Running}} {{.Id}} {{.State.StartedAt}}' "$(dc ps -q helium)"; }
clear_dir(){ find "$1" -mindepth 1 -delete; }  # dotfiles too

# What the box runs, for the monitor (ADR-0024 §5); node_exporter reads it.
write_textfile(){
  local tmp=$TEXTFILE.$$
  printf '# HELP buoy_deployed_info The commit each service on this box runs (ADR-0024).\n# TYPE buoy_deployed_info gauge\nbuoy_deployed_info{deploy="hcc-console",sha="%s"} 1\n' "$1" > "$tmp"
  chmod 644 "$tmp"
  mv "$tmp" "$TEXTFILE"
}
