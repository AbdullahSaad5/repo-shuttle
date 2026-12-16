import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("git"), "Git is not installed")
class GitMirrorIntegrationTests(unittest.TestCase):
    def git(self, *arguments, cwd=None):
        return subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=True,
        )

    def refs(self, repository):
        output = self.git(
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            "refs/heads",
            "refs/tags",
            cwd=repository,
        ).stdout
        return {line.strip() for line in output.splitlines() if line.strip()}

    def test_bare_clone_and_mirror_push_preserve_all_branches_tags_and_commits(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            mirror = root / "mirror.git"
            destination = root / "destination.git"
            source.mkdir()

            self.git("init", "-b", "main", cwd=source)
            self.git("config", "user.name", "Integration Test", cwd=source)
            self.git("config", "user.email", "test@example.invalid", cwd=source)
            (source / "README.md").write_text("main\n", encoding="utf-8")
            self.git("add", "README.md", cwd=source)
            self.git("commit", "-m", "initial", cwd=source)
            initial_commit = self.git("rev-parse", "HEAD", cwd=source).stdout.strip()

            self.git("switch", "-c", "feature", cwd=source)
            (source / "feature.txt").write_text("feature\n", encoding="utf-8")
            self.git("add", "feature.txt", cwd=source)
            self.git("commit", "-m", "feature", cwd=source)
            feature_commit = self.git("rev-parse", "HEAD", cwd=source).stdout.strip()
            self.git("tag", "-a", "v1.0.0", "-m", "release", cwd=source)

            self.git("clone", "--bare", str(source), str(mirror))
            self.git("init", "--bare", str(destination))
            self.git("push", "--mirror", str(destination), cwd=mirror)

            self.assertEqual(self.refs(mirror), self.refs(destination))
            destination_commits = self.git(
                "rev-list", "--all", cwd=destination
            ).stdout.splitlines()
            self.assertIn(initial_commit, destination_commits)
            self.assertIn(feature_commit, destination_commits)

    def test_overwrite_push_replaces_changed_and_removes_extra_refs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            other = root / "other"
            mirror = root / "mirror.git"
            destination = root / "destination.git"
            for work in (source, other):
                work.mkdir()
                self.git("init", "-b", "main", cwd=work)
                self.git("config", "user.name", "Integration Test", cwd=work)
                self.git(
                    "config", "user.email", "test@example.invalid", cwd=work
                )
                (work / "README.md").write_text(f"{work.name}\n", encoding="utf-8")
                self.git("add", "README.md", cwd=work)
                self.git("commit", "-m", work.name, cwd=work)
            self.git("tag", "v1", cwd=source)
            self.git("branch", "stale", cwd=other)
            self.git("tag", "old", cwd=other)

            self.git("init", "--bare", str(destination))
            self.git("push", "--mirror", str(destination), cwd=other)
            self.git("clone", "--bare", str(source), str(mirror))

            refspecs = ["refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*"]
            self.git("push", "--force", str(destination), *refspecs, cwd=mirror)
            self.git(
                "push", "--force", "--prune", str(destination), *refspecs,
                cwd=mirror,
            )

            self.assertEqual(self.refs(mirror), self.refs(destination))
