"""Run diagnostics from the fork root. Use phase.py for approved candidate operations."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

UPSTREAM = "https://github.com/DEEIX-AI/Winc.git"
ROOT = Path.cwd()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ancestor(repo, a, b):
    result = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", a, b])
    require(result.returncode in (0, 1), "cannot read Git history")
    return result.returncode == 0


def stable(release):
    tag = release["tag_name"]
    require(release["draft"] is False and release["prerelease"] is False
            and release["published_at"] and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag),
            "expected a stable vX.Y.Z release")
    return tag


def resolve(tag):
    ref = "refs/tags/" + tag
    rows = git(ROOT, "ls-remote", "--exit-code", UPSTREAM, ref, ref + "^{}")
    refs = {name: sha for sha, name in map(str.split, rows.splitlines())}
    return refs.get(ref + "^{}", refs[ref])


def latest():
    # Keep authentication and config, but never format the API response for a terminal.
    gh_env = dict(os.environ, NO_COLOR="1", GH_FORCE_TTY="", CLICOLOR_FORCE="0")
    data = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "repos/DEEIX-AI/Winc/releases/latest"],
        env=gh_env,
    )
    release = json.loads(data)
    tag = stable(release)
    return tag, resolve(tag), release["published_at"]


def detect():
    print(*latest())


def check_dev():
    fork = git(ROOT, "remote", "get-url", "origin")
    with tempfile.TemporaryDirectory() as tmp:
        git(ROOT, "init", "--bare", "-q", tmp)
        tips = []
        for name, source in (("local", ROOT), ("fork", fork), ("upstream", UPSTREAM)):
            git(tmp, "fetch", "-q", "--no-tags", source, "refs/heads/dev")
            sha = git(tmp, "rev-parse", "FETCH_HEAD")
            git(tmp, "update-ref", "refs/check/" + name, sha)
            tips.append(sha)
            print(name, sha, flush=True)
        for name, sha in zip(("local", "fork"), tips[:2]):
            require(ancestor(tmp, sha, tips[2]), name + " is ahead of upstream or has diverged")
            print(name, "up to date" if sha == tips[2] else "can fast-forward")


def identity(dest):
    head = git(dest, "rev-parse", "HEAD")
    return head, git(dest, "rev-parse", head + "^{tree}")


def check_index_flags(dest):
    # -v lowercases assume-unchanged entries. S and s mark skip-worktree.
    entries = subprocess.check_output(["git", "-C", dest, "ls-files", "-v", "-z"])
    require(not any(row[:1].islower() or row.startswith(b"S ") for row in entries.split(b"\0")),
            "unsafe index flags: assume-unchanged or skip-worktree")


def candidate(tag, sha, dest, prepare, *, expected=None, approved_base=None):
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)
            and re.fullmatch("[a-f0-9]{40}", sha), "invalid tag or SHA")
    base = git(ROOT, "rev-parse", "refs/heads/mine")
    require(approved_base is None or base == approved_base, "mine changed after approval")
    branch = "update/" + tag
    require(dest.parent == ROOT.parent and dest != ROOT, "choose a sibling directory")
    print("mine", base, "release", tag, sha, "clone", dest, flush=True)
    if not dest.exists():
        require(prepare, "clone not found")
        known = subprocess.run(["git", "-C", ROOT, "cat-file", "-e", sha + "^{commit}"],
                               stderr=subprocess.DEVNULL)
        if known.returncode == 0 and ancestor(ROOT, sha, base):
            require(git(ROOT, "show", sha + ":VERSION") == tag[1:], "VERSION mismatch")
            print("already integrated")
            return
        require(resolve(tag) == sha, "tag moved")
        dest.mkdir()
        git(dest, "init", "-q")
        git(dest, "fetch", "-q", "--no-tags", ROOT, "refs/heads/mine")
        require(git(dest, "rev-parse", "FETCH_HEAD") == base, "mine changed")
        git(dest, "switch", "-q", "-c", branch, base)
        git(dest, "fetch", "--no-tags", UPSTREAM, "refs/tags/" + tag)
        require(git(dest, "rev-parse", "FETCH_HEAD^{commit}") == sha, "tag moved")
        require(git(dest, "show", sha + ":VERSION") == tag[1:], "VERSION mismatch")
        if ancestor(dest, sha, base):
            print("already integrated")
            return
        old = git(dest, "show", base + ":VERSION")
        require(tuple(map(int, old.split("."))) < tuple(map(int, tag[1:].split("."))),
                "same or older version with a different history")
        git(dest, "merge", "--no-ff", "--no-commit", sha)
        check_index_flags(dest)
        print("review and commit the merge in the clone")
        return

    require(dest.joinpath(".git").is_dir() and git(dest, "branch", "--show-current") == branch,
            "unexpected clone or branch")
    check_index_flags(dest)
    print(git(dest, "status", "-sb"), flush=True)
    require(not (dest / ".git/MERGE_HEAD").exists() and not git(dest, "status", "--porcelain"),
            "resume the review in the clone")
    head, tree = identity(dest)
    require(expected is None or (head, tree) == expected, "candidate changed after review")
    require(ancestor(dest, base, head) and ancestor(dest, sha, head)
            and git(dest, "show", sha + ":VERSION") == tag[1:]
            and git(dest, "show", "HEAD:VERSION") == tag[1:], "incompatible history or VERSION")
    print("candidate", head, git(dest, "rev-parse", "HEAD^{tree}"), flush=True)
    if prepare:
        print("already integrated" if ancestor(dest, sha, base) else "ready for validation")
        return head
    subprocess.run(["git", "diff", "--check", sha, head], cwd=dest, check=True)
    subprocess.run(["git", "diff", "--stat", sha, head], cwd=dest, check=True)
    require(identity(dest) == (head, tree) and not git(dest, "status", "--porcelain"),
            "candidate changed before validation")
    check_index_flags(dest)
    subprocess.run(["bash", Path(__file__).resolve().with_name("validate.sh")], cwd=dest, check=True)
    check_index_flags(dest)
    require(git(dest, "rev-parse", "HEAD") == head and not git(dest, "status", "--porcelain")
            and git(ROOT, "rev-parse", "refs/heads/mine") == base, "repository state changed during testing")
    print("automated validation passed", head)
    return head


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("detect", "dev"))
    args = parser.parse_args()
    require(Path(git(ROOT, "rev-parse", "--show-toplevel")) == ROOT, "run from the repository root")
    if args.command == "detect":
        detect()
    else:
        check_dev()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Stopped: {error}")
