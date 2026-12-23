"""Winc level 2. Run from the fork root with python3 -B."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import maintain as m
from maintain import git, require, ancestor

FORK = "https://github.com/nirinarakotobe/Winc.git"
DEV = "refs/heads/dev"
MINE = "refs/heads/mine"
HOME = Path.home() / ".local/state/winc-maintenance"


@contextmanager
def journal():
    common = (m.ROOT / git(m.ROOT, "rev-parse", "--git-common-dir")).resolve()
    directory = HOME / hashlib.sha256(os.fsencode(common)).hexdigest()
    require(m.ROOT not in directory.resolve().parents, "store state outside the repository")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "history.json"
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        events = json.loads(path.read_text()) if path.exists() else []

        def record(**event):
            events.append(dict(time=time.time(), **event))
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
                json.dump(events, out, indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.replace(out.name, path)
        yield events, record


def space(path, gib):
    require(shutil.disk_usage(path).free >= gib * 2**30, f"{gib} GiB of free space required on {path}")


def endpoints():
    for option in ([], ["--push"]):
        require(git(m.ROOT, "remote", "get-url", *option, "--all", "origin") == FORK,
                "unexpected origin URL")
    for url in (FORK, m.UPSTREAM):
        require(git(m.ROOT, "ls-remote", "--get-url", url) == url, "Git rewrote the URL")


def clean():
    require(git(m.ROOT, "symbolic-ref", "HEAD") == MINE
            and not git(m.ROOT, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all"),
            "check out mine with a clean working tree")
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
                 "rebase-apply", "sequencer", "BISECT_START"):
        require(not (m.ROOT / git(m.ROOT, "rev-parse", "--git-path", name)).exists(),
                "Git operation in progress")
    require("branch " + DEV not in git(m.ROOT, "worktree", "list", "--porcelain").splitlines(),
            "dev is checked out in a worktree")


TRACKING = "refs/remotes/origin/dev"


def direct_refs():
    for ref in (DEV, MINE, TRACKING):
        result = subprocess.run(["git", "symbolic-ref", "-q", "--no-recurse", ref], cwd=m.ROOT,
                                stdout=subprocess.DEVNULL)
        require(result.returncode == 1, f"expected a direct ref: {ref}")


def check_local():
    direct_refs()
    clean()
    # A new checkout in another worktree would not share this HEAD lock.
    trees = git(m.ROOT, "worktree", "list", "--porcelain").splitlines()
    require(sum(line.startswith("worktree ") for line in trees) == 1,
            "sync requires a single worktree")


@contextmanager
def guard_index():
    # A checkout writes the index before moving HEAD. Reserve Git's index lock
    # while HEAD is locked, without ever writing or replacing the index.
    path = m.ROOT / git(m.ROOT, "rev-parse", "--git-path", "index.lock")
    with path.open("xb") as lock:
        try:
            yield
        finally:
            if path.exists() and os.path.samestat(path.lstat(), os.fstat(lock.fileno())):
                path.unlink()


def advance_local(base, local, tracking, official):
    # Hold the ref locks while checking for a concurrent checkout or edit.
    commands = ("start\n"
                f"symref-verify HEAD {MINE}\n"
                f"update {DEV} {official} {local}\n"
                f"update {TRACKING} {official} {tracking}\n"
                "prepare\n")
    with subprocess.Popen(["git", "update-ref", "--no-deref", "--stdin"], cwd=m.ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        proc.stdin.write(commands)
        proc.stdin.flush()
        require(proc.stdout.readline() == "start: ok\n" and proc.stdout.readline() == "prepare: ok\n",
                "could not lock refs or verify checkout; inspect status before retrying")
        # Closing stdin without commit aborts a prepared transaction.
        with guard_index():
            require(git(m.ROOT, "rev-parse", MINE) == base, "mine changed before commit")
            check_local()
            output, _ = proc.communicate("commit\n")
            require(proc.returncode == 0 and output == "commit: ok\n", "check local refs before retrying")


def push_dev(tmp, fork, official):
    # Resolve pushInsteadOf and all push URLs in the actual sending repository.
    name = "winc-fork"
    git(tmp, "remote", "add", name, FORK)
    for flags in ([], ["--push"]):
        require(git(tmp, "remote", "get-url", *flags, "--all", name) == FORK,
                "unexpected fork destination in temporary repository")
    git(tmp, "push", "--no-follow-tags", "--force-with-lease=" + DEV + ":" + fork,
        name, official + ":" + DEV)


def remote_tip(url):
    return git(m.ROOT, "ls-remote", "--exit-code", url, DEV).split()[0]


def sync(target, record, events=()):
    if target is None:
        return sync_steps(None, lambda *args, **kwargs: None)
    require(re.fullmatch("[0-9a-f]{40}", target), "expected a full dev SHA")
    pending = {}
    for event in events:
        key = event.get("attempt")
        if key:
            if event["action"] in ("sync-ok", "sync-failed", "sync-interrupted"):
                pending.pop(key, None)
            else:
                pending[key] = event

    attempt = secrets.token_hex(16)
    last = "none"

    def log(action, stage=None, **fields):
        nonlocal last
        if stage:
            last = stage
        record(action=action, attempt=attempt, target=target, last_verified=last, **fields)
        if action == "sync-observed":
            # Current refs describe recovery state, not what the old process did.
            for key, old in pending.items():
                record(action="sync-interrupted", attempt=key, target=old["target"],
                       last_verified=old["last_verified"], reconciled_by=attempt,
                       observed=fields["tips"])

    log("sync-start")
    try:
        sync_steps(target, log)
    except BaseException as error:
        log("sync-failed" if isinstance(error, Exception) else "sync-interrupted")
        raise


def tracking_tip():
    refs = git(m.ROOT, "for-each-ref", "--format=%(refname) %(objectname)", TRACKING)
    return dict(line.split() for line in refs.splitlines()).get(TRACKING, "0" * 40)


def sync_steps(target, log):
    endpoints()
    check_local()
    tracking = tracking_tip()
    base = git(m.ROOT, "rev-parse", MINE)
    with tempfile.TemporaryDirectory() as tmp:
        space(tmp, 2)
        git(tmp, "init", "--bare", "-q")
        tips = []
        for name, url in (("local", m.ROOT), ("fork", FORK), ("upstream", m.UPSTREAM)):
            git(tmp, "fetch", "-q", "--no-tags", url, DEV + ":refs/check/" + name)
            tips.append(git(tmp, "rev-parse", "refs/check/" + name))
        local, fork, official = tips
        print("local", local, "fork", fork, "upstream dev", official)
        print("origin/dev", tracking if tracking != "0" * 40 else "missing")
        log("sync-observed", "snapshot", tips=tips, tracking=tracking)
        if tracking not in ("0" * 40, local, fork, official):
            git(tmp, "fetch", "-q", "--no-tags", m.ROOT, TRACKING + ":refs/check/tracking")
            require(git(tmp, "rev-parse", "refs/check/tracking") == tracking
                    and ancestor(tmp, tracking, official), "origin/dev changed, is ahead or has diverged")
        require(ancestor(tmp, local, fork) and ancestor(tmp, fork, official),
                "dev is ahead or has diverged")
        if target is None:
            print("dry run")
            return
        require(target == official, "dev SHA does not match the approved commit")
        space(m.ROOT, 2)

        def verify(expected):
            endpoints()
            check_local()
            require(git(m.ROOT, "rev-parse", MINE) == base
                    and git(m.ROOT, "rev-parse", DEV) == local
                    and remote_tip(m.UPSTREAM) == official and remote_tip(FORK) == expected
                    and tracking_tip() == tracking,
                    "refs changed, repeat the dry run")

        verify(fork)
        if fork != official:
            push_dev(tmp, fork, official)
        require(remote_tip(FORK) == official, "fork changed after sync")
        log("sync-remote", "remote", already_current=fork == official)
        current = local == tracking == official
        if local != official:
            git(m.ROOT, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                "--refmap=", FORK, DEV)
        if not current:
            verify(official)
            advance_local(base, local, tracking, official)
            local = tracking = official
        require(git(m.ROOT, "rev-parse", DEV) == tracking_tip() == official,
                "local dev or origin/dev changed after sync")
        log("sync-local", "local", already_current=current)
        verify(official)
        log("sync-final", "final")
        log("sync-ok")


def version(value):
    return tuple(map(int, value.split(".")))


NAMESPACE = "winc-maintenance-prepare"


def approval_payload(proposal, reference):
    require(isinstance(reference, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", reference),
            "supply a non-secret decision reference")
    data = {key: proposal[key] for key in ("proposal", "tag", "sha", "base")}
    data.update(action="prepare", decision=reference, fork=FORK, signer="nirina")
    return (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()


def verify_signature(payload, signature):
    require(isinstance(signature, str) and signature.startswith("-----BEGIN SSH SIGNATURE-----")
            and len(signature) <= 16384, "missing or invalid approval signature")
    with tempfile.NamedTemporaryFile() as proof:
        proof.write(signature.encode("ascii"))
        proof.flush()
        result = subprocess.run(["ssh-keygen", "-Y", "verify", "-q", "-f", HOME / "allowed_signers",
                                 "-I", "nirina", "-n", NAMESPACE, "-s", proof.name], input=payload)
        require(result.returncode == 0, "approval signature verification failed")


def authorization(args, previous, info, record):
    boundary = next((e for e in reversed(previous) if e["action"] in
                     ("proposed", "defer", "decline", "integrated", "stale")), None)
    require(boundary and boundary["action"] == "proposed"
            and re.fullmatch("[0-9a-f]{32}", boundary.get("proposal") or "")
            and boundary.get("base") == info["base"], "run resume for a fresh proposal")
    info["proposal"] = boundary["proposal"]
    if args.command in ("request", "approve"):
        require(previous[-1] is boundary, "proposal already used; run resume")
        payload = approval_payload(info, args.reference)
        if args.command == "request":
            sys.stdout.buffer.write(payload)
            return
        signature = args.signature.read_text(encoding="ascii")
        verify_signature(payload, signature)
        record(**info, action="approved", scope="prepare", decision=args.reference, signature=signature)
        return

    approval = next((e for e in reversed(previous) if e["action"] in ("approved", "proposed")), None)
    require(approval and approval["action"] == "approved" and approval.get("scope") == "prepare"
            and all(approval.get(k) == info[k] for k in ("proposal", "tag", "sha", "base")),
            "signed preparation approval required")
    verify_signature(approval_payload(info, approval.get("decision")), approval.get("signature"))


def release(args, events, record):
    endpoints()
    tag, sha, date = m.latest()
    action = args.command
    if action != "watch":
        require((args.tag, args.sha) == (tag, sha), "release changed")
    previous = [e for e in events if e.get("tag") == tag]
    require(all(e["sha"] == sha for e in previous), "tag moved")
    base = git(m.ROOT, "rev-parse", MINE)
    info = dict(tag=tag, sha=sha, date=date, base=base)
    last = previous[-1] if previous else {}
    status = last.get("action")
    if (previous and last.get("base") != base and status not in ("integrated", "stale", "defer", "decline")
            and action not in ("resume", "watch", "defer", "decline")):
        record(**dict(info, base=last["base"]), action="stale")
        raise ValueError("mine changed; run resume and request approval again")
    known = subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"],
                           cwd=m.ROOT, stderr=subprocess.DEVNULL).returncode == 0
    if known and ancestor(m.ROOT, sha, base):
        require(git(m.ROOT, "show", sha + ":VERSION") == tag[1:]
                and version(git(m.ROOT, "show", base + ":VERSION")) >= version(tag[1:]),
                "VERSION mismatch")
        if status != "integrated":
            record(**info, action="integrated")
        return
    require(status != "integrated", "mine no longer contains a previously integrated release")
    require(version(git(m.ROOT, "show", base + ":VERSION")) < version(tag[1:]),
            "same or older version missing from the commit history")
    if action == "watch" and previous:
        if status in ("prepare-start", "validate-start"):
            record(**dict(info, base=last["base"]), action="interrupted", clone=last["clone"])
            print("Interrupted. Inspect the clone before resuming:", last["clone"])
        if last.get("base") != base and status not in ("stale", "decline", "defer"):
            record(**dict(info, base=last["base"]), action="stale")
        return
    if not known:
        with tempfile.TemporaryDirectory() as tmp:
            space(tmp, 2)
            git(tmp, "init", "--bare", "-q")
            git(tmp, "fetch", "-q", "--depth=1", "--no-tags", m.UPSTREAM, "refs/tags/" + tag)
            require(git(tmp, "rev-parse", "FETCH_HEAD^{commit}") == sha, "tag moved")
            require(git(tmp, "show", sha + ":VERSION") == tag[1:], "VERSION mismatch")
    else:
        require(git(m.ROOT, "show", sha + ":VERSION") == tag[1:], "VERSION mismatch")
    require(m.resolve(tag) == sha and git(m.ROOT, "rev-parse", MINE) == base,
            "tag or mine changed")
    if action in ("watch", "resume"):
        record(**info, action="proposed", proposal=secrets.token_hex(16), clone=last.get("clone"))
        print(f"Winc {tag} ({sha}, {date}) is available. Prepare an isolated candidate from {base}?")
        return
    require(previous, "run watch before recording a decision")
    if action in ("defer", "decline"):
        record(**info, action=action, clone=last.get("clone"))
        return
    authorization(args, previous, info, record)
    if action in ("request", "approve"):
        return
    clean()
    require(not args.dest.is_symlink(), "symbolic links are not allowed")
    dest = args.dest.resolve()
    require(dest.parent == m.ROOT.parent and dest != m.ROOT, "a sibling directory is required")
    expected = None
    if action == "validate":
        # Retry only the last reviewed candidate, never fall back past a new proposal.
        ready = next((event for event in reversed(previous)
                      if event["action"] not in ("validate-start", "validate-failed",
                                                 "interrupted", "validated")), None)
        require(ready and ready["action"] == "ready" and ready["base"] == base
                and ready.get("proposal") == info["proposal"] and ready["clone"] == str(dest), "review the committed candidate and rerun prepare")
        expected = (ready["candidate_head"], ready["candidate_tree"])
        require(m.identity(dest) == expected, "candidate changed; review and rerun prepare")
    space(dest.parent, 30 if action == "validate" else 2)
    info["clone"] = str(dest)
    record(**info, action=action + "-start")
    try:
        tested = m.candidate(tag, sha, dest, action == "prepare", expected=expected, approved_base=base)
        head = git(dest, "rev-parse", "HEAD")
        require(tested == head or (action == "prepare" and tested is None), "candidate changed")
        require(m.resolve(tag) == sha and git(m.ROOT, "rev-parse", MINE) == base,
                "tag or mine changed")
        if action == "validate":
            record(**info, action="validated", head=head,
                   tree=git(dest, "rev-parse", head + "^{tree}"))
        elif (dest / ".git/MERGE_HEAD").exists():
            merge_head = git(dest, "rev-parse", "MERGE_HEAD")
            require(head == base and merge_head == sha, "unexpected merge parents")
            record(**info, action="review", merge_head=merge_head,
                   index_tree=git(dest, "write-tree"))
        else:
            require(head != base, "no merge in progress")
            record(**info, action="ready", candidate_head=head,
                   candidate_tree=git(dest, "rev-parse", head + "^{tree}"))
    except Exception:
        record(**info, action=action + "-failed")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("watch", "history", "request", "approve", "resume", "defer", "decline", "prepare", "validate", "sync-dev"):
        sub = commands.add_parser(name, allow_abbrev=False)
        if name == "sync-dev":
            sub.add_argument("--apply", metavar="DEV_SHA")
        elif name not in ("watch", "history"):
            sub.add_argument("tag")
            sub.add_argument("sha")
            if name in ("request", "approve"):
                sub.add_argument("reference")
                if name == "approve":
                    sub.add_argument("signature", type=Path)
            if name in ("prepare", "validate"):
                sub.add_argument("dest", type=Path)
    args = parser.parse_args()
    require(not any(k in os.environ for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                                               "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")),
            "Git environment overrides detected")
    os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    require(Path(git(m.ROOT, "rev-parse", "--show-toplevel")) == m.ROOT, "run from the repository root")
    with journal() as (events, record):
        if args.command == "history":
            print(json.dumps(events, indent=2))
        elif args.command == "sync-dev":
            sync(args.apply, record, events)
        else:
            release(args, events, record)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Stopped: {error}")
