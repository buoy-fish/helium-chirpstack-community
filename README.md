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

1. On the 1st of each month, **Upstream bump** (`.github/workflows/bump.yml`)
   moves `UPSTREAM` to disk91's HEAD. It re-cuts `patches/` against the new
   base and opens a PR. The PR body lists upstream's commits and anything that
   touches prod data (migrations, JPA entities, image versions).
2. **Patch checks** run on that PR. Red means stop.
3. A human merges these bump PRs until the pipeline has proven itself.
4. A merge to `packaging` runs the same checks, then pushes the tested image
   (see Deploying). Rolling it out to the box is a human step with a rehearsal
   first; nothing deploys automatically.

Run a bump by hand with `ci/bump.sh [sha]`, or dispatch the workflow with a `ref`.

## Deploying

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
side any word the public tree never uses, with a per-run HMAC, so equal values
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
