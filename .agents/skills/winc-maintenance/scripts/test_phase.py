import argparse
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import phase as p
import test_maintenance as legacy
from maintain import git


class Phase(legacy.Maintenance):
    # Reuse conflict and build scenarios through the level 2 entry point.

    # latest() is stubbed here. The legacy suite tests gh formatting directly.
    test_detect_with_forced_color_and_tty = None

    def setUp(self):
        super().setUp()
        self.remote = self.root / "origin"
        git(self.root, "clone", "--bare", "-q", self.repo, self.remote)
        git(self.repo, "remote", "set-url", "origin", self.remote)
        for ctx in (patch.object(p, "HOME", self.root / "state"),
                    patch.object(p, "FORK", str(self.remote)),
                    patch.object(p.m, "latest", return_value=(self.tag, self.sha, "2026")),
                    patch.object(p.shutil, "disk_usage", return_value=argparse.Namespace(free=100*2**30))):
            ctx.start()
            self.addCleanup(ctx.stop)

    def step(self, command):
        with p.journal() as (events, record):
            args = argparse.Namespace(command=command, tag=self.tag, sha=self.sha, dest=self.dest)
            p.release(args, events, record)
            return events[-1]["action"]

    def sign(self, reference="decision-42", key="owner"):
        private = self.root / key
        if not private.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", private], check=True)
        if key == "owner":
            (p.HOME / "allowed_signers").write_text("nirina " + private.with_suffix(".pub").read_text())
        with p.journal() as (events, _):
            proposal = events[-1]
        signature = self.root / "approval.sig"
        proof = subprocess.check_output(["ssh-keygen", "-Y", "sign", "-q", "-f", private,
                                         "-n", p.NAMESPACE], input=p.approval_payload(proposal, reference))
        signature.write_bytes(proof)
        return signature

    def approve(self, proof=None, reference="decision-42"):
        argv = ["phase.py", "approve", self.tag, self.sha, reference, str(proof or self.sign())]
        with patch.object(sys, "argv", argv), patch.dict(os.environ):
            p.main()

    def run_step(self, prepare=True):
        if self.step("watch") == "proposed":
            self.approve()
        return self.step("prepare" if prepare else "validate")

    def test_pending_merge_index(self):
        base = git(self.repo, "rev-parse", "mine")
        self.assertEqual(self.run_step(), "review")
        with p.journal() as (events, _):
            review = events[-1]
        self.assertEqual(review["base"], base)
        self.assertEqual(git(self.dest, "rev-parse", "HEAD"), base)
        self.assertEqual(review["merge_head"], self.sha)
        self.assertEqual(review["merge_head"], git(self.dest, "rev-parse", "MERGE_HEAD"))
        self.assertEqual(review["index_tree"], git(self.dest, "write-tree"))
        for parent in (base, self.sha):
            self.assertNotEqual(review["index_tree"], git(self.dest, "rev-parse", parent + "^{tree}"))
        self.assertTrue({"head", "tree"}.isdisjoint(review))
        with self.assertRaises(ValueError):
            self.step("validate")
        git(self.dest, "commit", "-qm", "merge")
        self.assertEqual(self.step("prepare"), "ready")
        with p.journal() as (events, _):
            ready = events[-1]
            self.assertFalse(any(e["action"] == "validated" for e in events))
        self.assertTrue({"head", "tree"}.isdisjoint(ready))
        self.assertEqual(ready["candidate_head"], git(self.dest, "rev-parse", "HEAD"))
        self.assertEqual(ready["candidate_tree"], review["index_tree"])

    def test_cli_build_failure_then_validation(self):
        self.run_step()
        git(self.dest, "commit", "-qm", "merge")
        self.assertEqual(self.step("prepare"), "ready")
        argv = ["phase.py", "validate", self.tag, self.sha, str(self.dest)]
        cargo = """if [ "$2" = app ]; then
  if [ "$FAIL_APP" = yes ]; then exit 23; fi
  dir=target/$4/release/bundle/winc.app/Contents/MacOS
  mkdir -p "$dir" && touch "$dir/winc" && chmod +x "$dir/winc"
fi"""
        for name, body in dict(uname="echo Darwin", rustc="echo 'host: aarch64-apple-darwin'",
                               cargo=cargo, codesign="exit 0").items():
            tool = self.root / name
            tool.write_text("#!/bin/sh\n" + body + "\n")
            tool.chmod(0o755)
        with patch.object(sys, "argv", argv), patch.dict(
                os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"], FAIL_APP="yes"):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                p.main()
            self.assertEqual(error.exception.returncode, 23)
            with p.journal() as (events, _):
                self.assertEqual(events[-1]["action"], "validate-failed")
                self.assertTrue({"head", "tree"}.isdisjoint(events[-1]))
                self.assertFalse(any(e["action"] == "validated" for e in events))
            os.environ["FAIL_APP"] = "no"
            p.main()
        with p.journal() as (events, _):
            self.assertEqual([e["action"] for e in events[-4:]],
                             ["validate-start", "validate-failed", "validate-start", "validated"])
            self.assertEqual(events[-1]["head"], git(self.dest, "rev-parse", "HEAD"))
            self.assertEqual(events[-1]["tree"], git(self.dest, "rev-parse", "HEAD^{tree}"))

    def test_interruption(self):
        self.step("watch")
        self.approve()
        with patch.object(p.m, "candidate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.step("prepare")
        with patch("builtins.print") as output:
            self.assertEqual(self.step("watch"), "interrupted")
            self.step("watch")
            output.assert_called_once()
        self.assertEqual(self.step("prepare"), "review")

    def test_decisions(self):
        with patch("builtins.print") as output:
            self.step("watch")
            self.step("watch")
            for action in ("defer", "decline"):
                self.step(action)
                self.assertEqual(self.step("watch"), action)
                with self.assertRaises(ValueError):
                    self.step("prepare")
                self.step("resume")
            self.assertEqual(output.call_count, 3)

    def test_dev(self):
        target = self.commit(self.up, "ahead", "unreleased")
        local = git(self.repo, "rev-parse", "dev")
        base = git(self.repo, "rev-parse", "mine")
        with p.journal() as (events, record):
            p.sync(None, record)
            self.assertEqual(p.remote_tip(self.remote), local)
            with self.assertRaises(ValueError):
                p.sync(self.sha, record)

            with patch.object(p, "advance_local", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                p.sync(target, record)
            self.assertEqual(events[-1]["action"], "sync-interrupted")
            self.assertEqual(events[-1]["last_verified"], "remote")
            self.assertEqual(p.remote_tip(self.remote), target)
            self.assertEqual(git(self.repo, "rev-parse", "dev"), local)
            p.sync(target, record)
        self.assertEqual(git(self.repo, "rev-parse", "dev"), target)
        self.assertEqual(git(self.repo, "rev-parse", "mine"), base)
        self.assertEqual(self.step("watch"), "proposed")

    def test_destination(self):
        git(self.repo, "remote", "set-url", "--push", "origin", self.up)
        with self.assertRaises(ValueError):
            p.sync(None, None)

    def test_dirty(self):
        (self.repo / "cards").write_text("dirty")
        with self.assertRaises(ValueError):
            p.sync(None, None)
        with self.assertRaises(ValueError):
            self.run_step()
        self.assertFalse(self.dest.exists())

    def test_diverged(self):
        git(self.repo, "update-ref", p.DEV, "mine")
        with self.assertRaises(ValueError):
            p.sync(None, None)

    def test_tag_moved(self):
        self.step("watch")
        git(self.up, "tag", "-f", self.tag, "HEAD~")
        with patch.object(p.m, "latest", return_value=(self.tag, git(self.up,"rev-parse","HEAD~"), "2026")):
            with self.assertRaises(ValueError):
                self.step("watch")

    def test_network(self):
        with patch.object(p.m, "latest", side_effect=OSError), self.assertRaises(OSError):
            self.step("watch")
        self.assertEqual(self.step("watch"), "proposed")

    def test_disk(self):
        self.step("watch")
        self.approve()
        with patch.object(p.shutil, "disk_usage", return_value=argparse.Namespace(free=0)):
            with self.assertRaises(ValueError):
                self.step("prepare")
        self.assertFalse(self.dest.exists())

    def test_lock(self):
        with p.journal():
            code = "import phase as p; from pathlib import Path; p.HOME=Path(%r)\n" % str(p.HOME)
            code += "try:\n with p.journal(): exit(2)\nexcept BlockingIOError: exit(0)"
            subprocess.run([sys.executable, "-B", "-c", code], cwd=self.repo, check=True,
                           env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.abspath(__file__))))

    def test_integrated(self):
        self.step("watch")
        git(self.repo, "fetch", "-q", self.up, "dev")
        git(self.repo, "merge", "-q", "--no-edit", "FETCH_HEAD")
        with patch("builtins.print") as output:
            self.assertEqual(self.step("watch"), "integrated")
            output.assert_not_called()

    def test_push_rewrite(self):
        other = self.root / "other"
        git(self.root, "clone", "--bare", "-q", self.remote, other)
        old = p.remote_tip(other)
        config = self.root / "gitconfig"
        git(self.root, "config", "--file", config, f"url.{other}.pushInsteadOf", self.remote)
        # An explicit push URL protects origin, but not a raw URL in the bare repo.
        git(self.repo, "remote", "set-url", "--push", "origin", self.remote)
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config)):
            with self.assertRaises(ValueError):
                p.sync(self.sha, lambda **kw: None)
        self.assertEqual(p.remote_tip(other), old)
        self.assertEqual(p.remote_tip(self.remote), old)

    def test_symbolic_dev(self):
        old = git(self.repo, "rev-parse", "dev")
        git(self.repo, "branch", "backup", old)
        git(self.repo, "symbolic-ref", p.DEV, "refs/heads/backup")
        with self.assertRaises(ValueError):
            p.sync(self.sha, lambda **kw: None)
        self.assertEqual(git(self.repo, "rev-parse", "backup"), old)
        self.assertEqual(p.remote_tip(self.remote), old)

    def test_checkout_race(self):
        old = git(self.repo, "rev-parse", "dev")
        popen = subprocess.Popen
        switched = []

        def race(cmd, *args, **kwargs):
            if "update-ref" in cmd and not switched:
                switched.append(True)
                git(self.repo, "switch", "-q", "dev")
            return popen(cmd, *args, **kwargs)

        with patch.object(subprocess, "Popen", race), self.assertRaises(
                (ValueError, subprocess.CalledProcessError)):
            p.sync(self.sha, lambda **kw: None)
        self.assertTrue(switched)
        self.assertEqual(git(self.repo, "rev-parse", "dev"), old)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_interrupted_base(self):
        old = git(self.repo, "rev-parse", "mine")
        self.step("watch")
        self.approve()
        with patch.object(p.m, "candidate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.step("prepare")
        self.commit(self.repo, "local", "new base")
        self.assertEqual(self.step("watch"), "stale")
        with p.journal() as (events, _):
            self.assertEqual(events[-2]["action"], "interrupted")
            self.assertEqual(events[-2]["base"], old)
            self.assertEqual(events[-1]["base"], old)
        for action in ("prepare", "validate"):
            with self.assertRaises(ValueError):
                self.step(action)
        self.assertEqual(self.step("resume"), "proposed")
        self.approve()
        self.assertEqual(self.step("prepare"), "review")

    def test_changed_candidate(self):
        self.run_step()
        git(self.dest, "commit", "-qm", "merge")
        self.assertEqual(self.step("prepare"), "ready")
        git(self.dest, "commit", "--allow-empty", "-qm", "same tree")
        with patch.object(p.m, "candidate", side_effect=AssertionError("validation reached")):
            for action in ("validate", "validate", "resume", "validate"):
                if action == "resume":
                    self.step(action)
                else:
                    with self.assertRaises(ValueError):
                        self.step(action)
        self.approve()
        self.assertEqual(self.step("prepare"), "ready")

    def test_multiple_push_urls(self):
        config = self.root / "gitconfig"
        for dest in (self.remote, self.root / "unexpected"):
            git(self.root, "config", "--file", config, "--add", "remote.winc-fork.pushurl", dest)
        old = p.remote_tip(self.remote)
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config)):
            with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                p.sync(self.sha, lambda **kw: None)
        self.assertEqual(p.remote_tip(self.remote), old)

    def test_external_edit_during_transaction(self):
        old = git(self.repo, "rev-parse", "dev")
        check = p.check_local

        def edit():
            if (self.repo / ".git/HEAD.lock").exists():
                self.assertTrue((self.repo / ".git/index.lock").exists())
                (self.repo / "cards").write_text("external")
            check()

        with patch.object(p, "check_local", edit), self.assertRaises(ValueError):
            p.sync(self.sha, lambda **kw: None)
        self.assertFalse((self.repo / ".git/index.lock").exists())
        self.assertEqual((self.repo / "cards").read_text(), "external")
        self.assertEqual(git(self.repo, "rev-parse", "dev"), old)
        self.assertEqual(git(self.repo, "rev-parse", "origin/dev"), old)

    def test_dev_in_worktree(self):
        other = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", other, "dev")
        old = git(other, "rev-parse", "HEAD")
        with self.assertRaises(ValueError):
            p.sync(self.sha, lambda **kw: None)
        self.assertEqual(git(other, "rev-parse", "HEAD"), old)
        self.assertEqual(git(other, "status", "--porcelain"), "")

    def test_candidate_tree_and_direct_validation(self):
        self.run_step()
        git(self.dest, "commit", "-qm", "merge")
        with self.assertRaises(ValueError):
            self.step("validate")
        self.step("prepare")
        with p.journal() as (events, record):
            ready = events[-1].copy()
            ready["candidate_tree"] = git(self.dest, "rev-parse", "HEAD^1^{tree}")
            ready.pop("time")
            record(**ready)
        with self.assertRaises(ValueError):
            self.step("validate")

    def test_watch_is_not_consent(self):
        self.step("watch")
        with self.assertRaises(ValueError):
            self.step("prepare")
        self.assertFalse(self.dest.exists())

    def test_sync_failure_log(self):
        with p.journal() as (events, record):
            with patch.object(p, "advance_local", side_effect=ValueError("secret")), self.assertRaises(ValueError):
                p.sync(self.sha, record)
            self.assertEqual(events[-1]["action"], "sync-failed")
            self.assertEqual(events[-1]["last_verified"], "remote")
            self.assertNotIn("secret", str(events))

    def test_signed_request(self):
        self.step("watch")
        request = self.root / "request"
        with patch.object(sys, "argv", ["phase.py", "request", self.tag, self.sha, "decision-42"]),                 patch.dict(os.environ), request.open("w") as output, patch.object(sys, "stdout", output):
            p.main()
        with p.journal() as (events, _):
            self.assertEqual(request.read_bytes(), p.approval_payload(events[-1], "decision-42"))
        proof = self.sign()
        with self.assertRaises(ValueError):
            self.approve(proof, "different")
        with self.assertRaises(ValueError):
            self.approve(self.sign(key="other"))
        self.approve()
        with self.assertRaises(ValueError):
            self.approve(proof)
        self.assertEqual(self.step("prepare"), "review")

    def test_revoked_proof(self):
        self.step("watch")
        for action in ("defer", "decline", "resume"):
            proof = self.sign()
            self.approve(proof)
            self.step(action)
            with self.assertRaises(ValueError):
                self.step("prepare")
            if action != "resume":
                self.step("resume")
            with self.assertRaises(ValueError):
                self.approve(proof)
        self.assertFalse(self.dest.exists())

    def test_legacy_and_incomplete(self):
        with p.journal() as (_, record):
            info = dict(base=git(self.repo, "rev-parse", "mine"), tag=self.tag, sha=self.sha)
            record(**info, action="proposed")
            record(**info, action="approved")
        with self.assertRaises(ValueError):
            self.step("prepare")
        self.step("resume")
        with p.journal() as (events, record):
            record(**info, action="approved", scope="prepare", proposal=events[-1]["proposal"],
                   decision="unsigned")
        with self.assertRaises(ValueError):
            self.step("prepare")
        self.assertFalse(self.dest.exists())

    def test_sync_stages(self):
        with p.journal() as (events, record):
            before = git(self.repo, "show-ref")
            p.sync(None, record, events)
            self.assertEqual(events, [])
            self.assertEqual(git(self.repo, "show-ref"), before)
            for current in (False, True):
                p.sync(self.sha, record, events)
                attempt = events[-6:]
                self.assertEqual(len({e["attempt"] for e in attempt}), 1)
                self.assertEqual([e["action"] for e in attempt], [
                    "sync-start", "sync-observed", "sync-remote", "sync-local", "sync-final", "sync-ok"])
                self.assertEqual([e["already_current"] for e in attempt[2:4]], [current, current])
            self.assertNotEqual(events[0]["attempt"], events[-1]["attempt"])

    def test_sync_hard_exit(self):
        code = """
import os, sys, phase as p
from pathlib import Path
p.HOME = Path(sys.argv[1])
p.FORK, p.m.UPSTREAM, target = sys.argv[2:]
push = p.push_dev
def stop(*args):
    push(*args)
    os._exit(72)
p.push_dev = stop
with p.journal() as (events, record):
    p.sync(target, record, events)
"""
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent), TMPDIR=str(self.root))
        child = subprocess.run([sys.executable, "-B", "-c", code, p.HOME, self.remote, self.up, self.sha],
                               cwd=self.repo, env=env)
        self.assertEqual(child.returncode, 72)
        with p.journal() as (events, record):
            self.assertEqual(events[-1]["action"], "sync-observed")
            lost = events[-1]["attempt"]
            with patch.object(p, "push_dev", side_effect=AssertionError("duplicate push")):
                p.sync(self.sha, record, events)
            closed = [e for e in events if e["attempt"] == lost][-1]
            self.assertEqual(closed["action"], "sync-interrupted")
            self.assertEqual(closed["last_verified"], "snapshot")
            self.assertEqual(closed["observed"][1], self.sha)
            self.assertEqual(closed["reconciled_by"], events[-1]["attempt"])
            self.assertEqual(events[-1]["action"], "sync-ok")
            self.assertEqual(git(self.repo, "rev-parse", "dev"), self.sha)

    def test_approval_base_race(self):
        self.step("watch")
        proof = self.sign()
        self.approve(proof)
        original = p.m.candidate

        def race(*args, **kwargs):
            self.commit(self.repo, "change", "new base")
            return original(*args, **kwargs)

        with patch.object(p.m, "candidate", race), self.assertRaisesRegex(ValueError, "mine changed"):
            self.step("prepare")
        self.assertFalse(self.dest.exists())
        self.step("resume")
        with self.assertRaises(ValueError):
            self.approve(proof)
        with self.assertRaises(ValueError):
            self.step("prepare")

    def test_diagnostics_only(self):
        self.step("watch")
        self.step("decline")
        for command in ("prepare", "validate"):
            argv = ["maintain.py", command, self.tag, self.sha, str(self.dest)]
            with self.subTest(command=command), patch.object(sys, "argv", argv), patch.object(p.m, "candidate") as candidate:
                with self.assertRaises(SystemExit) as exit_code:
                    p.m.main()
                self.assertEqual(exit_code.exception.code, 2)
                candidate.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_hidden_index_flags(self):
        run = subprocess.run

        def simulate(cmd, *args, **kwargs):
            if cmd[0] == "bash":
                return subprocess.CompletedProcess(cmd, 0)
            return run(cmd, *args, **kwargs)

        self.run_step()
        git(self.dest, "commit", "-qm", "merge")
        for flag in ("assume-unchanged", "skip-worktree"):
            self.step("prepare")
            git(self.dest, "update-index", "--" + flag, "cards")
            (self.dest / "cards").write_text("hidden change")
            self.assertEqual(git(self.dest, "status", "--porcelain"), "")
            for action in ("validate", "prepare"):
                with self.subTest(flag=flag, action=action), patch.object(subprocess, "run", simulate), self.assertRaisesRegex(ValueError, "index flags"):
                    self.step(action)
            (self.dest / "cards").write_text("mine\n")
            git(self.dest, "update-index", "--no-" + flag, "cards")

    def test_hidden_after_build(self):
        self.run_step()
        git(self.dest, "commit", "-qm", "merge")
        self.step("prepare")
        run = subprocess.run

        def build(cmd, *args, **kwargs):
            if cmd[0] == "bash":
                git(self.dest, "update-index", "--assume-unchanged", "cards")
                (self.dest / "cards").write_text("hidden during build")
                return subprocess.CompletedProcess(cmd, 0)
            return run(cmd, *args, **kwargs)

        with patch.object(subprocess, "run", build), self.assertRaisesRegex(ValueError, "index flags"):
            self.step("validate")
        with p.journal() as (events, _):
            self.assertEqual(events[-1]["action"], "validate-failed")

    def test_tracking_only(self):
        old = git(self.repo, "rev-parse", "dev")
        with p.journal() as (events, record):
            p.sync(self.sha, record, events)
            with patch.object(p, "push_dev", side_effect=AssertionError("unnecessary push")):
                for value in (old, None):
                    if value:
                        git(self.repo, "update-ref", p.TRACKING, value)
                    else:
                        git(self.repo, "update-ref", "-d", p.TRACKING)
                    before = git(self.repo, "show-ref")
                    p.sync(None, record, events)
                    self.assertEqual(git(self.repo, "show-ref"), before)
                    p.sync(self.sha, record, events)
                    self.assertEqual(git(self.repo, "rev-parse", p.TRACKING), self.sha)
                    self.assertFalse(events[-3]["already_current"])
                    self.assertEqual(events[-1]["action"], "sync-ok")

    def test_tracking_diverged(self):
        mine = git(self.repo, "rev-parse", "mine")
        git(self.repo, "update-ref", p.TRACKING, mine)
        with p.journal() as (events, record), patch.object(p, "push_dev") as push:
            with self.assertRaises(ValueError):
                p.sync(self.sha, record, events)
            push.assert_not_called()
            self.assertEqual(events[-1]["action"], "sync-failed")
        self.assertEqual(git(self.repo, "rev-parse", p.TRACKING), mine)

    def test_tracking_final_check(self):
        old = git(self.repo, "rev-parse", "dev")
        with p.journal() as (events, record):
            def race(**event):
                record(**event)
                if event["action"] == "sync-local":
                    git(self.repo, "update-ref", p.TRACKING, old)

            with self.assertRaises(ValueError):
                p.sync(self.sha, race, events)
            self.assertEqual(events[-1]["action"], "sync-failed")
            self.assertFalse(any(e["action"] == "sync-ok" for e in events))
