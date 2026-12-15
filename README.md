# helium-chirpstack-community: packaging

This branch builds the console we run (console.buoy.fish, the LNS box) from
**stock disk91/helium-chirpstack-community** plus a short list of patches. It
holds no copy of upstream's source.

- `UPSTREAM`: the disk91 commit we build on.
- `patches/`: our changes, one purpose each, applied in order. `PATCHES.md`
  says what each one does, why, and which check guards it.
- `ci/run.sh`: the whole check (Docker needed). Applies the patches into
  `build/src`, checks the box config, runs the backend unit tests, builds the
  Nuxt front and the console image.
- `ci/build-front.sh`: builds the front with a given env file (also used by `run.sh`).
- `ci/box_config_diff.py`: run on the box; compares its config with the
  patched tree, secrets masked.

## How an upgrade flows

1. Every 3 hours, **Upstream bump** (`.github/workflows/bump.yml`) looks at
   disk91's HEAD. Once it has moved and then been quiet for 24 hours (disk91
   pushes in bursts and fixes them minutes later), it moves `UPSTREAM` there,
   re-cuts `patches/` against the new base and opens a PR. The PR body lists
   upstream's commits, anything that touches prod data (migrations, JPA
   entities, image versions) and what `ci/bump_risk.py` says needs a person.
   A newer bump PR closes an older open one, unless a person has pushed to
   it. Closing a bump PR yourself says no to that upstream commit: no new PR
   comes until upstream moves again. To hold the pin back from scheduled bumps
   altogether, set `UPSTREAM_HOLD` in `UPSTREAM` to the reason.
2. **Patch checks** run on that PR. Red means stop. The bot's PR shows them as
   the **Patch checks (bump)** status (a PR the bot opens starts no PR checks
   of its own, so the bump workflow posts the dispatched run's result).
3. A **clean** bump merges itself once Patch checks pass on its commit: every
   patch applies and `ci/bump_risk.py` lists nothing (no migration or SQL,
   JPA, `build.gradle`, ChirpStack version or settings file). Anything else waits for a person.
   Upstream's sample `chirpstack/configuration/` shows as a note only: the
   deploy never touches the box's own `/helium/configuration`.
4. A merge to `packaging` runs the same checks, then pushes the tested image
   (see Deploying). A bot merge starts that run by dispatch, since a
   `GITHUB_TOKEN` merge starts no push workflow.
5. **Deploy console** (`.github/workflows/deploy.yml`, buoy-services ADR-0024)
   rolls it out: started by hand, approved by a person in the `production`
   environment. Before the approval, its `preview` job writes what the deploy
   ships to the run's summary (`deploy/preview.sh`): our commits since the
   deployed one, disk91's commits, and what `ci/bump_risk.py` flags. A clean
   bump merged itself, so **the approver is the first person to read that
   upstream code**. After the 15-minute window passes, `record` moves the
   `deployed-console` tag to the deployed commit (seeded by hand at `6cff186`,
   the 12-08 deploy; a rollback outside `deploy.yml` doesn't move it).

Run a bump by hand with `ci/bump.sh [sha]`, or dispatch the workflow with a `ref`.

## Deploying

**The deploy job** (`deploy/`, ADR-0024). The workflow reaches the box only
through SSM, as a role that may run one document (`deploy/ssm-document.yaml`)
on one instance. The document fetches this repo at a commit on `packaging` and
runs, as root on the box. Before sending it, the job snapshots the box's disk
(`deploy/snapshot.sh`: EBS, off the box, the newest 5 kept; no snapshot, no
deploy).

- `deploy/deploy.sh`: builds the front on the box from the running front's
  values, checks the console, counts the devices heard from in the last 15
  minutes (the uplink baseline), dumps the database, **rehearses** on a copy
  of that dump, then changes only the `helium` image line and `/helium/front`,
  and restarts only the console. A failure after the swap rolls back by itself.
- `deploy/rehearse.sh` (every deploy, before the swap): restores the dump into
  a throwaway Postgres and boots the new console on it, with copies of Redis
  and Mosquitto, on a docker network with no way out (no internet, no box
  services), no Helium keypair and `helium.grpc.enable=false`. Fails, leaving
  the box as it was, if the console doesn't start, doesn't answer, restarts,
  logs a purge or shrinks a table on the copy. The run dir keeps
  `rehearsal/schema.diff`: what the boot did to the schema. It can't see a
  problem that needs ChirpStack or Helium answering.
- `deploy/watch.sh` (deploy.sh hands off to it): 15 minutes of checks. The same container is still up,
  status 200 and the Access shim's 403, no table shrank, no purge lines, and
  devices heard from (`device.last_seen_at`): each 5-minute block counted on
  its own, and two blocks in a row under a quarter of the baseline rate fail
  (no check under 15 devices per 15 minutes). If any check fails or
  can't run, it runs, on the box (so a cancelled job can't skip it):
- `deploy/rollback.sh`: puts back the previous image line and front, not the
  database (`ddl-auto=update` only adds), so nothing written since is lost.
  Restoring the run's `chirpstack.dump` is a person's call.

Run dirs: `/home/ubuntu/hcc-deploy/runs/<GitHub run id>` (logs, the dump, the
pre-deploy files). After a deploy the box reports
`buoy_deployed_info{deploy="hcc-console",sha}` through node_exporter (monitoring alerts with `DeployBehindBranch`). `deploy/box.py` holds
the decisions, tested by `deploy/test_box.py` in `ci/run.sh`. One-time AWS setup
(Tier 2, CloudShell): `deploy/aws-setup.sh`; re-run it after changing the SSM
document or the box's disks. Restoring a snapshot (a new volume from it) is a
person's call.

The manual steps below are what the job automates; use them only when the job
can't run.

**Console image.** Each push to `packaging` pushes
`ghcr.io/buoy-fish/hcc-console:<packaging sha>` and `:packaging`. The run
summary gives the digest: pin that in the box's compose file (service
`helium`), never the moving tag. The image holds only public code; the real
`configuration.properties` is mounted on the box. Its labels name the
packaging commit and the upstream pin.

**Front.** The Nuxt front bakes its config in at build time (hostnames,
default tenant, map key), so it's built on the box, from the same packaging
commit, ahead of any window:

```sh
git clone -b packaging https://github.com/buoy-fish/helium-chirpstack-community hcc
cd hcc && git checkout <packaging sha>   # the commit whose image you pin
ci/apply.sh
sudo python3 ci/box_config_diff.py --write-front-env /root/hcc-front.env > box-config-report.md
sudo ci/build-front.sh /root/hcc-front.env "build/front-$(git rev-parse --short HEAD).tgz"
```

`box_config_diff.py` compares `/helium` (compose files, `configuration/`,
`cli/`) with the patched tree. It masks secret-looking values, and on the box
side anything the public tree never says, with a per-run HMAC, so equal values
still compare equal. It compares credential files but never prints them. It also reads the values the running front was built with
from `/helium/front/index.html` and, with `--write-front-env`, writes them to
a 0600 file for `build-front.sh`, which checks that the new front carries each
of them. Read the report before sharing it: see the script's docstring for
what masking can miss.

## When a patch stops applying

```sh
ci/apply.sh                # stops at the failing patch, build/src mid-am
cd build/src               # resolve the conflict
git add -A && git am --continue   # repeat for any later patch that fails
cd ../.. && ci/refresh.sh  # rewrite patches/ from build/src
ci/run.sh                  # then commit UPSTREAM + patches/
```

To change a patch on purpose, run `ci/apply.sh`, then edit in `build/src`. Use
`git commit --fixup` plus `git rebase -i --autosquash <UPSTREAM_REF>`, then
`ci/refresh.sh`. For a new patch, add one commit there.

## Where this is going

buoy-services ADR-0006 (accepted 2026-09-18) replaces this console with
vanilla ChirpStack plus a small HPR sync service (`buoy-fish/buoy-lns`). This
branch keeps the current console current and checked until then.

The fork's old `main` is the archive.
