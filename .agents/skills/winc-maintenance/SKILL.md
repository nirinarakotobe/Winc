---
name: winc-maintenance
description: Detect a stable DEEIX-AI/Winc release, check dev, and prepare or validate an isolated merge with the customizations on mine in the Winc fork.
---

# Maintaining the Winc fork

Read the README and the [appearance checklist](references/appearance.md). From the fork root, check the remotes, branches, and local changes. The scripts use committed changes on `mine`. Report any local work excluded from the candidate. Make sure `GIT_DIR` and `GIT_WORK_TREE` do not redirect Git to another repository or worktree.

## Release detection and diagnostics

```sh
tool=.agents/skills/winc-maintenance/scripts/maintain.py
python3 "$tool" detect
python3 "$tool" dev
```

Use Python 3.9+, Git, and an authenticated GitHub CLI (`gh`). Record the tag, resolved SHA, and publication date. If `releases/latest` does not return a stable vX.Y.Z release, stop. Never substitute a nightly build or the tip of `dev`. Compare the release with the last adopted SHA and `VERSION`. The stable release may lag behind `dev`.

The diagnostic fetches the history of each `dev` branch into a temporary repository without syncing the fork. Confirm that `origin` points to the fork. If the branches have diverged or the local branch is ahead, inspect the commits that would be excluded and suspend the sync. When asked to sync, handle the fork and the local branch separately. Recheck the SHAs, fast-forward only to the approved upstream `dev` commit, and verify all three refs. Never merge `mine` into `dev`.

## Prepare an isolated candidate

Set `tag` and `sha` from the output of `detect`. Prepare only the requested release. Check free disk space before building.

```sh
clone="../Winc-update-$tag"
python3 "$tool" prepare "$tag" "$sha" "$clone"
git -C "$clone" status
git -C "$clone" diff --cached "$sha"
```

A new sibling repository receives `mine` and the upstream tag without a push remote. Review the pending merge even if Git reports no conflicts. Stop if the SHA is already integrated. If the directory exists, `prepare` inspects it without resetting it. Use `git status` and `git ls-files -u` there to resume conflict resolution. If the fetch failed before the merge, keep the directory and choose another name.

Use `git grep` at the upstream SHA to compare each feature. Inspect files changed on both sides since the merge base. Prefer equivalent upstream features. Remove only confirmed duplicates and preserve existing settings and new upstream behavior. Review changes to build scripts before running them. After resolving conflicts, stage the affected files, run `git diff --cached --check`, and commit the merge locally in the clone. Verify that the first parent is the original tip of `mine` and the second is the upstream release SHA.

## Validation and reporting

```sh
set -o pipefail
python3 "$tool" validate "$tag" "$sha" "$clone" 2>&1 | tee "$(mktemp -t winc-validation)"
```

On macOS, check the diff, run tests for the four target crates and the full suite, then verify the native app bundle and its local signature. If a check fails, save the logs and try to reproduce the failure on an isolated checkout of the upstream SHA with the same toolchain before attributing a regression to the fork. Run `validate` again on the corrected commit. If a bundle already exists, preserve the clone and rebuild from a fresh clone of the candidate on the same branch. Run the visual checks in the appearance checklist.

Report the tag, upstream SHA, all three `dev` refs, original `mine` SHA, candidate commit and tree, bundle path, observed results, outstanding manual checks, differences, and recommendation. Stop before adoption unless explicitly asked to proceed. Before adopting, verify that `mine` is checked out and clean, the base and validated candidate are unchanged, and the upstream SHA is an ancestor of the candidate. Import the candidate branch from the clone with `git fetch --no-tags`, compare `FETCH_HEAD` with the tested SHA, then run `git merge --ff-only` with that SHA. Verify the tree, `VERSION`, working tree status, and `dev`. Do not publish, install, schedule runs, or remove clones unless requested.

Run the offline tests with `python3 -B .agents/skills/winc-maintenance/scripts/test_maintenance.py`. The tests simulate Cargo and macOS tools.
