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

## How an upgrade flows

1. On the 1st of each month, **Upstream bump** (`.github/workflows/bump.yml`)
   moves `UPSTREAM` to disk91's HEAD. It re-cuts `patches/` against the new
   base and opens a PR. The PR body lists upstream's commits and anything that
   touches prod data (migrations, JPA entities, image versions).
2. **Patch checks** run on that PR. Red means stop.
3. A human merges these bump PRs until the pipeline has proven itself.
4. Deploy: push the image, rehearse on the box against last night's dump, cut
   over, then `post-deploy-check`. **(Not built yet.)**

Run a bump by hand with `ci/bump.sh [sha]`, or dispatch the workflow with a `ref`.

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
