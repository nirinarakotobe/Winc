"""Exercise Git on disposable repositories, without GitHub or Cargo."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import maintain as m


class Maintenance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.up, self.repo, self.dest = [self.root / p for p in ("up", "fork", "candidate")]
        env = dict(GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                   GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for context in (patch.dict(os.environ, env), patch.object(m, "ROOT", self.repo),
                        patch.object(m, "UPSTREAM", str(self.up))):
            context.start()
            self.addCleanup(context.stop)
        m.git(self.root, "init", "-q", "-b", "dev", self.up)
        self.commit(self.up, "VERSION", "1.0.0")
        self.commit(self.up, ".gitignore", "/target/")
        m.git(self.root, "clone", "-q", self.up, self.repo)
        m.git(self.repo, "switch", "-qc", "mine")
        self.commit(self.repo, "cards", "mine")
        self.sha = self.commit(self.up, "VERSION", "1.1.0")
        self.tag = "v1.1.0"
        m.git(self.up, "tag", "-a", self.tag, "-m", "release")

    def commit(self, repo, name, value):
        (repo / name).write_text(value + "\n")
        m.git(repo, "add", name)
        m.git(repo, "commit", "-qm", name)
        return m.git(repo, "rev-parse", "HEAD")

    def run_step(self, prepare=True):
        m.candidate(self.tag, self.sha, self.dest, prepare)

    def test_detect_with_forced_color_and_tty(self):
        gh = self.root / "gh"
        gh.write_text(r"""#!/bin/sh
test "$GH_TOKEN" = test-token || exit 1
if [ "$NO_COLOR" != 1 ] || [ -n "$GH_FORCE_TTY" ] || [ "$CLICOLOR_FORCE" != 0 ]; then
    printf '\033[32m'
fi
echo '{"tag_name":"v1.1.0","draft":false,"prerelease":false,"published_at":"2026"}'
""")
        gh.chmod(0o755)
        forced = dict(PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                      GH_TOKEN="test-token", NO_COLOR="", GH_FORCE_TTY="100%", CLICOLOR_FORCE="1")
        with patch.dict(os.environ, forced), patch("builtins.print") as output:
            m.detect()
            output.assert_called_once_with(self.tag, self.sha, "2026")
            for key, value in forced.items():
                self.assertEqual(os.environ[key], value)

    def test_release(self):
        data = dict(tag_name=self.tag, published_at="2026", draft=False, prerelease=False)
        self.assertEqual(m.resolve(m.stable(data)), self.sha)
        for change in (dict(draft=True), dict(prerelease=True), dict(tag_name="nightly"),
                       dict(published_at=None)):
            with self.assertRaises(ValueError):
                m.stable({**data, **change})
        with self.assertRaises(ValueError):
            m.candidate(self.tag, "a"*40, self.dest, True)
        self.assertFalse(self.dest.exists())

    def test_dev(self):
        before = m.git(self.repo, "rev-parse", "dev")
        m.check_dev()
        self.assertEqual(before, m.git(self.repo, "rev-parse", "dev"))
        m.git(self.repo, "switch", "-q", "dev")
        self.commit(self.repo, "local", "change")
        with self.assertRaises(ValueError):
            m.check_dev()

    def test_conflict(self):
        self.commit(self.repo, "VERSION", "1.0.1")
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_step()
        with self.assertRaises(ValueError):
            self.run_step()
        self.assertIn("UU VERSION", m.git(self.dest, "status", "--short"))
        self.commit(self.dest, "VERSION", "1.1.0")
        self.run_step()

    def test_resume(self):
        self.run_step()
        m.git(self.dest, "commit", "-qm", "merge")
        self.run_step()
        self.assertEqual((self.dest / "cards").read_text(), "mine\n")
        # Stub only platform tools. Execute the actual validation shell script.
        for name, body in dict(uname="echo Darwin", rustc="echo 'host: aarch64-apple-darwin'",
                               cargo="exit 7", codesign="exit 0").items():
            path = self.root / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        with patch.dict(os.environ, PATH=str(self.root)+":"+os.environ["PATH"]):
            with self.assertRaises(subprocess.CalledProcessError) as result:
                self.run_step(False)
            self.assertEqual(result.exception.returncode, 7)
            (self.root / "cargo").write_text("""#!/bin/sh
if [ "$2" = app ]; then
  dir=target/$4/release/bundle/winc.app/Contents/MacOS
  mkdir -p "$dir" && touch "$dir/winc" && chmod +x "$dir/winc"
fi
""")
            self.run_step(False)
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_step(False)
        m.git(self.repo, "fetch", "-q", self.dest, "HEAD")
        m.git(self.repo, "merge", "--ff-only", "FETCH_HEAD")
        self.dest = self.root / "duplicate"
        self.run_step()
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
