---
name: winc-maintenance
description: Detect a stable DEEIX-AI/Winc release, check dev, and prepare or validate an isolated merge with the customizations on mine in the Winc fork.
---

# Maintaining the Winc fork

Read the README and the [appearance checklist](references/appearance.md). From the fork root, check the remotes, branches, and local changes. The scripts use committed changes on `mine`. Report any local work excluded from the candidate. Make sure `GIT_DIR` and `GIT_WORK_TREE` do not redirect Git to another repository or worktree.

## Phase 3A, level 2

Use this entry point to coordinate maintenance. The standalone maintain.py CLI only supports the detect and dev diagnostics. They bypass the lock and journal. Never run them concurrently with this workflow.

```sh
phase=.agents/skills/winc-maintenance/scripts/phase.py
python3 -B "$phase" watch
python3 -B "$phase" history
python3 -B "$phase" sync-dev
```

1. Run only `watch` for monitoring. Exit code zero with no output means there is no new proposal to relay. Report errors and retry after resolving them. If output was interrupted after the script recorded a proposal, recover it with `history`. Ask Nirina for approval to prepare that specific stable release. Detection alone does not authorize further action.
2. To defer or decline a release, run `defer` or `decline` with `"$tag" "$sha"`. The decision persists for that release. Use `resume` with the same arguments to reopen the proposal. Only the latest stable release is eligible. If a previously observed tag points to a different commit, stop and inspect upstream history. Keep the journal intact.
3. Present the `sync-dev` dry run separately. Run `python3 -B "$phase" sync-dev --apply "$dev_sha"` only after explicit approval of that exact `dev` SHA. The script advances the HTTPS fork at `nirinarakotobe/Winc` first, then updates the local ref without switching branches. The conditional push requires verified ancestry and an exact match with the observed remote SHA. After an interruption, check `history` and repeat the dry run. If the fork has already advanced, only the local update remains. Obtain fresh approval if the target changes. Never use the tip of `dev` as the release to merge into `mine`.
4. Once candidate preparation is approved, follow the steps below using `python3 -B "$phase" prepare "$tag" "$sha" "$clone"` and then `python3 -B "$phase" validate "$tag" "$sha" "$clone"`. The free space thresholds of 2 GiB for fetches and 30 GiB for validation are conservative estimates. Also check the volumes used by Cargo and the temporary directory. Save the validation log using `pipefail` and `tee`.
5. After an interruption, inspect `history` and check `HEAD`, `MERGE_HEAD`, unmerged files, and working tree status in the recorded clone. Resume the review or rerun validation in full. A start event without a result never counts as a pass. Each command holds a `flock` lock until the process exits. The script atomically replaces the JSON journal under `~/.local/state/winc-maintenance`, with one journal per common Git directory. After manual adoption, `watch` checks ancestry on `mine` and verifies `VERSION`.
6. Compare the stable release and the candidate on the same Mac with equivalent fresh profiles. Test opening, editing, and saving files, search, Git, and the terminal with default settings first and custom settings second. Classify each difference as present upstream, specific to the candidate, or pending confirmation. Include reproduction steps and results in the report below. Suspend adoption while any regression remains unexplained. Obtain separate approvals to adopt the candidate and to push `mine`. Installation is manual.

### Signed preparation approval

`watch` and `resume` create proposals only. For this workflow, use `phase.py` throughout. Never use standalone commands to bypass a denied or missing approval.

Nirina must provision a trusted OpenSSH allowed signers file at `~/.local/state/winc-maintenance/allowed_signers` outside the checkout. Pin the independently verified public key for the exact principal `nirina`, for example `nirina namespaces="winc-maintenance-prepare" ssh-ed25519 PUBLIC_KEY_BASE64`. Keep the private key under the owner's exclusive control. The automation must never sign, select its own trusted key, or edit the trust file. No Codeg account is required.

Choose a non-secret decision reference of 1 to 128 characters starting with an ASCII letter or digit and containing only letters, digits, dots, colons, underscores or hyphens. Export the proposed decision to a new file outside the repository. Use the exact tag and SHA reported by the proposal.

```sh
request_dir=$(mktemp -d)
request="$request_dir/prepare.json"
python3 -B "$phase" request "$tag" "$sha" "$reference" > "$request"
```

Nirina should inspect the complete JSON on a trusted device, including the fork, action, decision reference, random proposal ID, tag, stable commit and original `mine` commit. Only if approved, Nirina signs those exact bytes on that device using OpenSSH.

```sh
ssh-keygen -Y sign -f "$owner_key" -n winc-maintenance-prepare "$request"
```

Return the detached signature to the operator. Record it before preparing the candidate.

```sh
python3 -B "$phase" approve "$tag" "$sha" "$reference" "$request.sig"
```

The journal stores the reference and public signature. The script verifies the signature again before preparation and validation. The reference identifies the decision for audit purposes. It cannot authenticate a chat message. Verification establishes control of the trusted signing key and depends on the integrity of the local scripts, signer file and journal. It cannot detect a malicious rollback of the entire local state. This approval covers preparation and retries for this proposal only. It grants no authority to sync dev, adopt or publish mine, or install an app.

After deferral, refusal, an observed base change or a legacy proposal without signed approval, run `resume` and obtain a new signature. Each new proposal invalidates earlier signatures. Validation still requires a reviewed candidate.

### Sync and recovery safeguards

Each explicit `sync-dev --apply` attempt has its own ID and target SHA. The journal records the initial snapshot (local, fork, upstream), verified remote and local steps with `already_current`, final verification, and success, failure or interruption. The failure record contains the last verified stage without raw exception details. A missing terminal event means the outcome is unknown. On the next authorized attempt with a fresh snapshot, the script marks unfinished attempts interrupted and links the observed refs to the new attempt. It never infers that the earlier process succeeded. If the fork already matches upstream, only the outstanding local work runs. Dry runs do not advance refs or write sync events.

The temporary repository must resolve exactly one push URL matching the fork. Sync rejects symbolic branch and tracking refs and requires a single worktree. Local updates require Git support for `symref-verify` in `update-ref --stdin`. Git checks that HEAD still points to `mine` and updates `dev` and `origin/dev` together using their expected old values. A missing or lagging `origin/dev` is repaired locally even when all three branches agree. A divergent or ahead tracking ref blocks the update. All four refs must match for success. Do not switch branches, add worktrees, change Git configuration, or edit files during sync. Ref locks cannot freeze external file changes or make the remote push and local transaction atomic.

If a check fails after the push, inspect `git status`, `git worktree list`, and the local and remote refs. Preserve external changes. The transaction also reserves Git's index lock. After a hard kill, inspect any remaining locks and confirm no process owns them before manual recovery. Never reset or force a checkout to recover. Resolve the conflict, return to a clean `mine`, and repeat the dry run. An interrupted proposal keeps its original base. If `mine` changed, use `resume` and obtain fresh approval before preparing another candidate.

### Candidate review

Review and validation reject files marked `assume-unchanged` or `skip-worktree`, including flags found after a build. Inspect hidden changes before clearing any flags.

After reviewing and committing the merge in the clone, run `prepare` again on that clone to record the reviewed commit and tree. Validation requires that exact pair and clone. After changing the candidate, moving to a fresh clone, or reopening a proposal, review the candidate and rerun `prepare` before validation. A failed build may be retried directly only for the unchanged reviewed candidate.

In the journal, `review` marks a pending merge. `base` is the pre-merge HEAD of `mine`, `merge_head` records MERGE_HEAD, and `index_tree` captures the staged tree at preparation time. Later edits may change that tree. After the merge commit, rerunning preparation records `ready` with `candidate_head` and `candidate_tree`. Only `validated` links `head` and `tree` to a successful automated validation. Manual checks and approval for adoption are still required.

Run the offline tests from `scripts` with `python3 -B -m unittest -v test_maintenance test_phase`. This workflow does not schedule any runs.

## Release detection and diagnostics

```sh
tool=.agents/skills/winc-maintenance/scripts/maintain.py
python3 "$tool" detect
python3 "$tool" dev
```

Use Python 3.9+, Git, and an authenticated GitHub CLI (`gh`). Record the tag, resolved SHA, and publication date. If `releases/latest` does not return a stable vX.Y.Z release, stop. Never substitute a nightly build or the tip of `dev`. Compare the release with the last adopted SHA and `VERSION`. The stable release may lag behind `dev`.

The diagnostic fetches the history of each `dev` branch into a temporary repository without syncing the fork. Confirm that `origin` points to the fork. If the branches have diverged or the local branch is ahead, inspect the commits that would be excluded and suspend the sync. When asked to sync, handle the fork and the local branch separately. Recheck the SHAs, fast-forward only to the approved upstream `dev` commit, and verify all four refs including `origin/dev`. Never merge `mine` into `dev`.

## Prepare an isolated candidate

Use the exact `tag` and `sha` from the signed proposal. Record approval through `phase.py approve` before preparation. Check free disk space before building.

```sh
clone="../Winc-update-$tag"
python3 -B "$phase" prepare "$tag" "$sha" "$clone"
git -C "$clone" status
git -C "$clone" diff --cached "$sha"
```

A new sibling repository receives `mine` and the upstream tag without a push remote. Review the pending merge even if Git reports no conflicts. Stop if the SHA is already integrated. If the directory exists, `prepare` inspects it without resetting it. Use `git status` and `git ls-files -u` there to resume conflict resolution. If the fetch failed before the merge, keep the directory and choose another name.

Use `git grep` at the upstream SHA to compare each feature. Inspect files changed on both sides since the merge base. Prefer equivalent upstream features. Remove only confirmed duplicates and preserve existing settings and new upstream behavior. Review changes to build scripts before running them. After resolving conflicts, stage the affected files, run `git diff --cached --check`, and commit the merge locally in the clone. Verify that the first parent is the original tip of `mine` and the second is the upstream release SHA.

## Validation and reporting

```sh
set -o pipefail
python3 -B "$phase" validate "$tag" "$sha" "$clone" 2>&1 | tee "$(mktemp -t winc-validation)"
```

On macOS, check the diff, run tests for the four target crates and the full suite, then verify the native app bundle and its local signature. If a check fails, save the logs and try to reproduce the failure on an isolated checkout of the upstream SHA with the same toolchain before attributing a regression to the fork. Review the corrected commit, rerun `phase.py prepare` and then run `phase.py validate`. If a bundle already exists, preserve the clone and rebuild from a fresh clone of the candidate on the same branch. Run the visual checks in the appearance checklist.

Report the tag, upstream SHA, all four `dev` refs including `origin/dev`, original `mine` SHA, candidate commit and tree, bundle path, observed results, outstanding manual checks, differences, and recommendation. Stop before adoption unless explicitly asked to proceed. Before adopting, verify that `mine` is checked out and clean, the base and validated candidate are unchanged, and the upstream SHA is an ancestor of the candidate. Import the candidate branch from the clone with `git fetch --no-tags`, compare `FETCH_HEAD` with the tested SHA, then run `git merge --ff-only` with that SHA. Verify the tree, `VERSION`, working tree status, and `dev`. Do not publish, install, schedule runs, or remove clones unless requested.

Run the offline tests with `python3 -B .agents/skills/winc-maintenance/scripts/test_maintenance.py`. The tests simulate Cargo and macOS tools.
