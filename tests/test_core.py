import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from reposhuttle.config import ConfigStore
from reposhuttle.errors import CopierError, ValidationError
from reposhuttle.folders import select_working_directory
from reposhuttle.git import GitRunner
from reposhuttle.github import GitHubClient
from reposhuttle.migration import (
    CopyRequest,
    MigrationService,
    MigrationState,
    parse_repository_list,
)
from reposhuttle.web import (
    HTML_PATH,
    LocalServer,
    require_json_boolean,
)


class WebInterfaceContractTests(unittest.TestCase):
    def test_local_ui_keeps_the_controls_required_by_its_script(self):
        html = HTML_PATH.read_text(encoding="utf-8")

        for element_id in (
            "sourceToken",
            "destinationToken",
            "repositories",
            "copyAll",
            "saveTokens",
            "dryRun",
            "keepLocalZip",
            "keepWorkingCopies",
            "decisionPanel",
            "decisionOverwrite",
            "decisionSkip",
            "decisionStop",
            "workingDirectory",
            "browseDirectoryButton",
            "startButton",
            "saveListButton",
            "phase",
            "bar",
            "current",
            "count",
            "logs",
        ):
            self.assertIn(f'id="{element_id}"', html)

        self.assertNotIn('src="http', html)
        self.assertNotIn('href="http', html)
        self.assertIn("github_pat_", html)
        self.assertIn("ghp_", html)
        self.assertEqual(html.count('<div class="step-number">01</div>'), 1)


class GitHubClientTests(unittest.TestCase):
    @staticmethod
    def _response(body: bytes, **headers: str):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = body
        response.__enter__.return_value.headers = headers
        return response

    def test_uses_token_authentication_for_classic_personal_access_tokens(self):
        response = self._response(b'{"login":"ClassicUser"}')

        with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            login = GitHubClient("ghp_classic-token").authenticated_user()

        request = urlopen.call_args.args[0]
        self.assertEqual(login, "ClassicUser")
        self.assertEqual(
            request.get_header("Authorization"),
            "token ghp_classic-token",
        )

    def test_keeps_bearer_authentication_for_fine_grained_tokens(self):
        response = self._response(b'{"login":"FineUser"}')

        with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            login = GitHubClient("github_pat_fine-token").authenticated_user()

        request = urlopen.call_args.args[0]
        self.assertEqual(login, "FineUser")
        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer github_pat_fine-token",
        )

    def test_rejects_classic_token_without_effective_private_repo_scope(self):
        client = GitHubClient("ghp_abcd1234")
        response = self._response(
            b'{"login":"DestinationUser"}', **{"X-OAuth-Scopes": ""}
        )

        with mock.patch("urllib.request.urlopen", return_value=response):
            client.authenticated_user()

        with self.assertRaisesRegex(
            CopierError,
            r"ghp_…1234.*effective OAuth scopes as none.*requires `repo`",
        ):
            client.validate_repository_creation("private")

    def test_accepts_classic_token_with_effective_private_repo_scope(self):
        client = GitHubClient("ghp_abcd1234")
        response = self._response(
            b'{"login":"DestinationUser"}',
            **{"X-OAuth-Scopes": "gist, repo, workflow"},
        )

        with mock.patch("urllib.request.urlopen", return_value=response):
            client.authenticated_user()

        client.validate_repository_creation("private")

    def test_classic_creation_404_explains_required_token_scopes(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/user/repos",
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"message":"Not Found"}'),
        )

        with (
            mock.patch("urllib.request.urlopen", side_effect=error),
            self.assertRaisesRegex(
                CopierError,
                r"classic destination token.*the `repo` scope.*"
                r"contains `.github/workflows`.*`workflow` scope",
            ),
        ):
            GitHubClient("ghp_<CLASSIC_TOKEN>").create_repository(
                {"name": "private-project", "visibility": "private"}
            )

    def test_fine_grained_creation_404_explains_required_permissions(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/user/repos",
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"message":"Not Found"}'),
        )

        with (
            mock.patch("urllib.request.urlopen", side_effect=error),
            self.assertRaisesRegex(
                CopierError,
                r"fine-grained destination token.*All repositories.*"
                r"Administration.*Contents.*Workflows",
            ),
        ):
            GitHubClient("github_pat_<FINE_GRAINED_TOKEN>").create_repository(
                {"name": "private-project", "visibility": "private"}
            )


class RepositoryListTests(unittest.TestCase):
    def test_accepts_supported_formats_ignores_comments_and_deduplicates(self):
        source = """
        # projects to copy
        alpha
        SourceUser/beta
        https://github.com/SourceUser/gamma.git
        git@github.com:SourceUser/delta.git
        alpha # duplicate
        """

        self.assertEqual(
            parse_repository_list(source, "SourceUser"),
            ["alpha", "beta", "gamma", "delta"],
        )

    def test_rejects_repository_from_another_owner(self):
        with self.assertRaisesRegex(ValidationError, "does not match"):
            parse_repository_list("SomeoneElse/project", "SourceUser")

    def test_rejects_invalid_repository_name(self):
        with self.assertRaisesRegex(ValidationError, "invalid repository"):
            parse_repository_list("not a repository", "SourceUser")


class JSONInputTests(unittest.TestCase):
    def test_rejects_string_that_looks_like_false(self):
        with self.assertRaisesRegex(ValidationError, "JSON boolean"):
            require_json_boolean({"copy_all": "false"}, "copy_all")


class FolderPickerTests(unittest.TestCase):
    def test_macos_picker_returns_a_resolved_selected_path(self):
        completed = mock.Mock(returncode=0, stdout="/tmp/repo backups\n")

        with (
            mock.patch("reposhuttle.folders.platform.system", return_value="Darwin"),
            mock.patch(
                "reposhuttle.folders.subprocess.run",
                return_value=completed,
            ) as run,
        ):
            selected = select_working_directory()

        self.assertEqual(selected, Path("/tmp/repo backups").resolve())
        self.assertEqual(run.call_args.args[0][0], "osascript")
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)


class ConfigStoreTests(unittest.TestCase):
    def test_default_construction_uses_resolved_config_root(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with mock.patch(
                "reposhuttle.config.default_config_root",
                return_value=root,
            ):
                store = ConfigStore()

            self.assertEqual(store.env_path, root / ".env")
            self.assertEqual(store.repository_path, root / "repositories.txt")

    def test_saves_and_loads_tokens_without_exposing_them_in_public_config(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = ConfigStore(root)

            store.save_tokens("source-secret", "destination-secret")

            self.assertEqual(
                store.load_tokens(),
                ("source-secret", "destination-secret"),
            )
            self.assertEqual(
                store.public_config(),
                {
                    "source_token_configured": True,
                    "destination_token_configured": True,
                    "source_token_hint": "sour…cret",
                    "destination_token_hint": "dest…cret",
                },
            )

            if os.name != "nt":
                self.assertEqual(store.env_path.stat().st_mode & 0o777, 0o600)


class CommandRunnerTests(unittest.TestCase):
    def test_token_is_passed_only_through_environment(self):
        completed = mock.Mock(returncode=0, stdout="")
        logs = []
        runner = GitRunner(logs.append)

        with mock.patch("subprocess.run", return_value=completed) as run:
            runner.run(["fetch", "--all"], token="top-secret-token")

        command = run.call_args.args[0]
        environment = run.call_args.kwargs["env"]
        self.assertNotIn("top-secret-token", " ".join(command))
        self.assertNotIn("top-secret-token", "\n".join(logs))
        self.assertEqual(
            environment["REPOSHUTTLE_GITHUB_TOKEN"], "top-secret-token"
        )


class MigrationServiceTests(unittest.TestCase):
    def test_missing_destination_scope_stops_before_git_or_creation(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "private-project",
            "visibility": "private",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False
        destination_api.validate_repository_creation.side_effect = CopierError(
            "effective OAuth scopes as none"
        )
        runner = mock.Mock()
        runner.run.return_value = mock.Mock(returncode=0, stdout="")
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )

        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "private-project",
            )
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "completed-with-errors")
        self.assertIn("private-project", snapshot["error"])
        self.assertTrue(
            any("effective OAuth scopes as none" in line for line in snapshot["logs"])
        )
        runner.run.assert_called_once()
        destination_api.repository_exists.assert_called_once_with(
            "DestinationUser", "private-project"
        )
        destination_api.create_repository.assert_not_called()

    def test_local_zip_contains_checked_out_source_without_git_internals(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
            "archived": False,
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        def git_result(arguments, **kwargs):
            if arguments[0] == "clone":
                clone = Path(arguments[-1])
                if "--bare" in arguments:
                    (clone / "objects" / "pack").mkdir(parents=True)
                    (clone / "objects" / "pack" / "copy.pack").write_bytes(
                        b"history"
                    )
                    (clone / "lfs" / "objects").mkdir(parents=True)
                    (clone / "lfs" / "objects" / "asset").write_bytes(
                        b"large file"
                    )
                else:
                    clone.mkdir(parents=True)
                    (clone / "README.md").write_text("actual source code")
                    (clone / ".git").mkdir()
                    (clone / ".git" / "config").write_text("git internals")
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] == "for-each-ref":
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            if arguments[0] == "ls-remote" and "--refs" in arguments:
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            work_root = Path(temporary_directory)
            service.execute(
                CopyRequest(
                    "source-token",
                    "destination-token",
                    "project",
                    keep_local_zip=True,
                    working_directory=work_root,
                )
            )

            archives = list(work_root.glob("*.zip"))
            self.assertEqual(len(archives), 1)
            with zipfile.ZipFile(archives[0]) as archive:
                self.assertIn("project/README.md", archive.namelist())
                self.assertFalse(
                    any(name.startswith("project/.git/") for name in archive.namelist())
                )
                self.assertFalse(
                    any(name.startswith("project.git/") for name in archive.namelist())
                )
            self.assertFalse(list(work_root.glob("reposhuttle-work-*")))
            self.assertFalse(list(work_root.glob("*.partial")))

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "complete")
        self.assertEqual(snapshot["archive_path"], str(archives[0].resolve()))

    def test_keep_working_copies_clones_each_source_default_branch(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
            "archived": False,
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        def git_result(arguments, **_kwargs):
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] == "for-each-ref":
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            if arguments[0] == "ls-remote" and "--refs" in arguments:
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            service.execute(
                CopyRequest(
                    "source-token",
                    "destination-token",
                    "project",
                    working_directory=Path(temporary_directory),
                    keep_working_copies=True,
                )
            )

            checkout_root = Path(state.snapshot()["working_copies_path"])
            self.assertTrue(checkout_root.is_dir())
            runner.run.assert_any_call(
                [
                    "clone",
                    "--recurse-submodules",
                    "--single-branch",
                    "--branch",
                    "main",
                    "https://github.com/SourceUser/project.git",
                    str(checkout_root / "project"),
                ],
                token="source-token",
            )

        self.assertEqual(state.snapshot()["phase"], "complete")

    def test_working_copies_require_a_working_directory(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=mock.Mock(),
        )

        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "project",
                keep_working_copies=True,
            )
        )

        self.assertEqual(state.snapshot()["phase"], "failed")
        self.assertIn("working folder", state.snapshot()["error"])

    def test_local_zip_requires_a_working_directory(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"

        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=mock.Mock(),
        )
        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "project",
                keep_local_zip=True,
            )
        )

        self.assertEqual(state.snapshot()["phase"], "failed")
        self.assertIn("working folder", state.snapshot()["error"])

    def test_empty_repository_is_created_without_attempting_an_invalid_push(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "empty-project",
            "visibility": "private",
            "default_branch": None,
            "archived": False,
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        runner = mock.Mock()
        runner.run.return_value = mock.Mock(returncode=1, stdout="")
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "empty-project",
            )
        )

        self.assertEqual(state.snapshot()["phase"], "complete")
        destination_api.create_repository.assert_called_once()
        commands = [call.args[0] for call in runner.run.call_args_list]
        self.assertNotIn(
            [
                "push",
                "--mirror",
                "https://github.com/DestinationUser/empty-project.git",
            ],
            commands,
        )

    def test_preflight_failure_skips_only_that_repository(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
            "archived": False,
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        def git_result(arguments, **_kwargs):
            if arguments[0] == "ls-remote" and "project-two" in arguments[2]:
                raise CopierError("source Git access denied")
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=1, stdout="")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "project-one\nproject-two",
            )
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "completed-with-errors")
        self.assertIn("project-two", snapshot["error"])
        self.assertNotIn("project-one", snapshot["error"])
        destination_api.create_repository.assert_called_once()

    def test_nonempty_repository_runs_lfs_and_mirror_steps_in_order(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
            "archived": False,
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        def git_result(arguments, **_kwargs):
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] == "for-each-ref":
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            if arguments[0] == "ls-remote" and "--refs" in arguments:
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        chronology = mock.Mock()
        chronology.attach_mock(runner.run, "git")
        chronology.attach_mock(destination_api.create_repository, "create")

        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        service.execute(CopyRequest("source-token", "destination-token", "project"))

        events = chronology.mock_calls
        fetch_index = next(
            index
            for index, call in enumerate(events)
            if call[0] == "git" and call.args[0][:2] == ["lfs", "fetch"]
        )
        create_index = next(
            index for index, call in enumerate(events) if call[0] == "create"
        )
        mirror_index = next(
            index
            for index, call in enumerate(events)
            if call[0] == "git" and call.args[0][:2] == ["push", "--mirror"]
        )
        lfs_push_index = next(
            index
            for index, call in enumerate(events)
            if call[0] == "git" and call.args[0][:2] == ["lfs", "push"]
        )

        self.assertLess(fetch_index, create_index)
        self.assertLess(create_index, mirror_index)
        self.assertLess(mirror_index, lfs_push_index)
        self.assertEqual(state.snapshot()["phase"], "complete")

    def test_identical_existing_destination_makes_rerun_a_no_op(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = True
        destination_api.validate_repository_creation.side_effect = CopierError(
            "creation is unavailable"
        )

        runner = mock.Mock()
        runner.run.return_value = mock.Mock(
            returncode=0,
            stdout="abc refs/heads/main\ndef refs/tags/v1\n",
        )
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            work_root = Path(temporary_directory) / "should-not-be-created"
            service.execute(
                CopyRequest(
                    "source-token",
                    "destination-token",
                    "project",
                    keep_local_zip=True,
                    working_directory=work_root,
                    keep_working_copies=True,
                )
            )

            self.assertFalse(work_root.exists())
            self.assertFalse(list(work_root.glob("*.zip")))
            self.assertFalse(list(work_root.glob("*working-copies*")))

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "complete")
        self.assertEqual(snapshot["completed"], 1)
        self.assertTrue(
            any("Everything is already current" in line for line in snapshot["logs"])
        )
        self.assertEqual(runner.run.call_count, 2)
        self.assertTrue(
            all(call.args[0][:2] == ["ls-remote", "--refs"] for call in runner.run.call_args_list)
        )
        destination_api.create_repository.assert_not_called()
        destination_api.validate_repository_creation.assert_not_called()

    def test_divergent_existing_destination_still_refuses_to_overwrite(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "private",
            "default_branch": "main",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = True
        runner = mock.Mock()
        runner.run.side_effect = [
            mock.Mock(returncode=0, stdout="source refs/heads/main\n"),
            mock.Mock(returncode=0, stdout="destination refs/heads/main\n"),
        ]
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )

        service.execute(CopyRequest("source-token", "destination-token", "project"))

        self.assertEqual(state.snapshot()["phase"], "completed-with-errors")
        self.assertIn("1 failed and were skipped: project", state.snapshot()["error"])
        self.assertTrue(
            any(
                "different branch or tag refs" in line
                for line in state.snapshot()["logs"]
            )
        )
        destination_api.create_repository.assert_not_called()


    def _drifted_destination_service(self, names, choices, *, dry_run=False):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.side_effect = lambda _owner, name: {
            "name": name,
            "visibility": "private",
            "default_branch": "main",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = True
        destination_api.repository.return_value = {"archived": True}

        def git_result(arguments, **_kwargs):
            if arguments[0] == "ls-remote":
                owner_is_source = "SourceUser" in arguments[2]
                pushed = any(
                    call.args[0][:3] == ["push", "--force", "--prune"]
                    and call.args[0][3] == arguments[2]
                    for call in runner.run.call_args_list
                )
                sha = "aaa" if owner_is_source or pushed else "bbb"
                return mock.Mock(returncode=0, stdout=f"{sha} refs/heads/main\n")
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] == "for-each-ref":
                return mock.Mock(returncode=0, stdout="aaa refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        resolver = mock.Mock(side_effect=choices)
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
            conflict_resolver=resolver,
        )
        service.execute(
            CopyRequest(
                "source-token",
                "destination-token",
                "\n".join(names),
                dry_run=dry_run,
            )
        )
        return state, runner, resolver, destination_api

    def test_each_drifted_destination_is_asked_about_one_at_a_time(self):
        state, runner, resolver, destination_api = (
            self._drifted_destination_service(
                ["first", "second"], ["overwrite", "skip"]
            )
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "complete", snapshot["error"])
        self.assertEqual(snapshot["completed"], 2)
        self.assertEqual(
            [call.args for call in resolver.call_args_list],
            [
                ("first", "DestinationUser/first"),
                ("second", "DestinationUser/second"),
            ],
        )
        pushes = [
            call.args[0]
            for call in runner.run.call_args_list
            if call.args[0][0] == "push"
        ]
        first_url = "https://github.com/DestinationUser/first.git"
        refspecs = ["refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*"]
        self.assertEqual(
            pushes,
            [
                ["push", "--force", first_url, *refspecs],
                ["push", "--force", "--prune", first_url, *refspecs],
            ],
        )
        self.assertFalse(
            any("--mirror" in arguments for arguments in pushes)
        )
        destination_api.create_repository.assert_not_called()
        update_calls = destination_api.update_repository.call_args_list
        self.assertEqual(
            update_calls[0],
            mock.call("DestinationUser", "first", archived=False),
        )
        self.assertIn(
            mock.call("DestinationUser", "first", default_branch="main"),
            update_calls,
        )
        self.assertTrue(
            all(call.args[1] == "first" for call in update_calls)
        )
        self.assertTrue(
            any("Skipping DestinationUser/second" in line for line in snapshot["logs"])
        )

    def test_stop_choice_ends_the_run_before_anything_is_pushed(self):
        state, runner, _resolver, destination_api = (
            self._drifted_destination_service(["first"], ["stop"])
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "failed")
        self.assertIn("stopped at DestinationUser/first", snapshot["error"])
        self.assertFalse(
            any(call.args[0][0] == "push" for call in runner.run.call_args_list)
        )
        destination_api.update_repository.assert_not_called()

    def test_failed_repository_is_skipped_and_the_rest_are_copied(self):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.side_effect = lambda _owner, name: {
            "name": name,
            "visibility": "private",
            "default_branch": "main",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False

        def git_result(arguments, **_kwargs):
            if arguments[:2] == ["push", "--mirror"] and "blocked" in arguments[2]:
                raise CopierError("GitHub push protection blocked the push")
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] in ("for-each-ref", "ls-remote"):
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        service.execute(
            CopyRequest("source-token", "destination-token", "blocked\nfine")
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "completed-with-errors")
        self.assertFalse(snapshot["running"])
        self.assertEqual(snapshot["completed"], 2)
        self.assertIn("blocked", snapshot["error"])
        self.assertNotIn("fine", snapshot["error"])
        self.assertTrue(
            any("Verified https://github.com/DestinationUser/fine" in line
                for line in snapshot["logs"])
        )

    PUSH_PROTECTION_OUTPUT = (
        "remote: error: GH013: Repository rule violations found for refs/heads/main.\n"
        "remote:     - Push cannot contain secrets\n"
        "remote:        https://github.com/DestinationUser/project/security/"
        "secret-scanning/unblock-secret/3NZPnV2hQ20c30vbA1BpUsyyC5f\n"
        "remote:        https://github.com/DestinationUser/project/security/"
        "secret-scanning/unblock-secret/3NZPnQPvSVRtmJBe3fN96iRtIrC\n"
        "remote:        https://github.com/DestinationUser/project/security/"
        "secret-scanning/unblock-secret/3NZPnV2hQ20c30vbA1BpUsyyC5f\n"
        " ! [remote rejected] main -> main (push declined due to repository "
        "rule violations)\n"
    )

    def _push_protected_service(self, bypass_error=None):
        source_api = mock.Mock()
        source_api.authenticated_user.return_value = "SourceUser"
        source_api.repository.return_value = {
            "name": "project",
            "visibility": "public",
            "default_branch": "main",
        }
        destination_api = mock.Mock()
        destination_api.authenticated_user.return_value = "DestinationUser"
        destination_api.repository_exists.return_value = False
        if bypass_error:
            destination_api.bypass_push_protection.side_effect = bypass_error
        pushes = []

        def git_result(arguments, **_kwargs):
            if arguments[0] == "push":
                pushes.append(arguments)
                if len(pushes) == 1:
                    return mock.Mock(
                        returncode=1, stdout=self.PUSH_PROTECTION_OUTPUT
                    )
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] == "show-ref":
                return mock.Mock(returncode=0, stdout="")
            if arguments[0] in ("for-each-ref", "ls-remote"):
                return mock.Mock(returncode=0, stdout="abc refs/heads/main\n")
            return mock.Mock(returncode=0, stdout="")

        runner = mock.Mock()
        runner.run.side_effect = git_result
        state = MigrationState()
        service = MigrationService(
            state,
            github_factory=mock.Mock(side_effect=[source_api, destination_api]),
            git=runner,
        )
        service.execute(CopyRequest("source-token", "destination-token", "project"))
        return state, destination_api, pushes

    def test_push_protection_block_is_bypassed_and_the_push_retried(self):
        state, destination_api, pushes = self._push_protected_service()

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "complete", snapshot["error"])
        self.assertEqual(
            destination_api.bypass_push_protection.call_args_list,
            [
                mock.call("DestinationUser", "project", "3NZPnV2hQ20c30vbA1BpUsyyC5f"),
                mock.call("DestinationUser", "project", "3NZPnQPvSVRtmJBe3fN96iRtIrC"),
            ],
        )
        self.assertEqual(len(pushes), 2)
        self.assertEqual(pushes[0], pushes[1])

    def test_failed_bypass_skips_the_repository_with_the_unblock_hint(self):
        state, _destination_api, pushes = self._push_protected_service(
            bypass_error=CopierError("GitHub API returned 404")
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "completed-with-errors")
        self.assertEqual(len(pushes), 1)
        self.assertTrue(
            any("unblock-secret links" in line for line in snapshot["logs"])
        )

    def test_dry_run_reports_drift_without_asking(self):
        state, _runner, resolver, _destination_api = (
            self._drifted_destination_service(["first"], [], dry_run=True)
        )

        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "dry-run-complete")
        resolver.assert_not_called()
        self.assertTrue(
            any("a real run will ask" in line for line in snapshot["logs"])
        )


class MigrationStateTests(unittest.TestCase):
    def test_public_snapshot_contains_progress_but_never_tokens(self):
        state = MigrationState()
        state.begin(total=3, source_owner="SourceUser", destination_owner="DestUser")
        state.log("Starting")

        snapshot = state.snapshot()

        self.assertTrue(snapshot["running"])
        self.assertEqual(snapshot["total"], 3)
        self.assertEqual(snapshot["source_owner"], "SourceUser")
        self.assertNotIn("source_token", snapshot)
        self.assertNotIn("destination_token", snapshot)

    def test_push_protection_failure_explains_the_fix(self):
        result = subprocess.CompletedProcess(
            ["git"],
            1,
            stdout=(
                "remote: error: GH013: Repository rule violations found\n"
                "remote: - Push cannot contain secrets\n"
                " ! [remote rejected] main -> main\n"
            ),
        )
        message = GitRunner.failure_message(result)
        self.assertIn("push protection", message)
        self.assertIn("unblock-secret", message)

        other = subprocess.CompletedProcess(
            ["git"], 128, stdout="fatal: repository not found\n"
        )
        self.assertEqual(
            GitRunner.failure_message(other),
            "Git command failed with exit code 128: fatal: repository not found",
        )

    def test_question_waits_for_a_matching_answer(self):
        state = MigrationState()
        state.reserve()
        result = []
        worker = threading.Thread(
            target=lambda: result.append(state.ask("project", "Dest/project"))
        )
        worker.start()
        for _ in range(200):
            if state.snapshot()["decision"]:
                break
            threading.Event().wait(0.01)
        snapshot = state.snapshot()
        self.assertEqual(snapshot["phase"], "needs-decision")
        self.assertEqual(
            snapshot["decision"],
            {"repository": "project", "destination": "Dest/project"},
        )
        with self.assertRaises(ValidationError):
            state.answer("other", "skip")
        with self.assertRaises(ValidationError):
            state.answer("project", "delete")
        state.answer("project", "skip")
        worker.join(timeout=2)

        self.assertEqual(result, ["skip"])
        self.assertIsNone(state.snapshot()["decision"])

    def test_reservation_prevents_a_second_job_during_token_validation(self):
        state = MigrationState()
        state.reserve()

        with self.assertRaisesRegex(RuntimeError, "already running"):
            state.reserve()


class LocalHTTPAPITests(unittest.TestCase):
    def test_config_requires_request_key_and_never_returns_saved_tokens(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config = ConfigStore(Path(temporary_directory))
            config.save_tokens("source-secret", "destination-secret")
            try:
                server = LocalServer(
                    ("127.0.0.1", 0), config, MigrationState()
                )
            except PermissionError:
                self.skipTest("the execution sandbox blocks localhost sockets")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{server.server_address[1]}"

            try:
                hostile = urllib.request.Request(
                    f"{base_url}/",
                    headers={"Host": "attacker.example"},
                )
                with self.assertRaises(urllib.error.HTTPError) as host_context:
                    urllib.request.urlopen(hostile)
                self.assertEqual(host_context.exception.code, 403)

                with self.assertRaises(urllib.error.HTTPError) as context:
                    urllib.request.urlopen(f"{base_url}/api/config")
                self.assertEqual(context.exception.code, 403)

                request = urllib.request.Request(
                    f"{base_url}/api/config",
                    headers={"X-Copier-Key": server.request_key},
                )
                with urllib.request.urlopen(request) as response:
                    payload = response.read().decode("utf-8")

                self.assertIn('"source_token_configured": true', payload)
                self.assertNotIn("source-secret", payload)
                self.assertNotIn("destination-secret", payload)

                invalid_request = urllib.request.Request(
                    f"{base_url}/api/start",
                    data=json.dumps(
                        {
                            "repository_text": "project",
                            "copy_all": "false",
                        }
                    ).encode("utf-8"),
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "X-Copier-Key": server.request_key,
                    },
                )
                with self.assertRaises(urllib.error.HTTPError) as invalid_context:
                    urllib.request.urlopen(invalid_request)
                self.assertEqual(invalid_context.exception.code, 400)

                cross_origin = urllib.request.Request(
                    f"{base_url}/api/repositories",
                    data=b'{"repository_text":"project"}',
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "Host": f"127.0.0.1:{server.server_address[1]}",
                        "Origin": "https://attacker.example",
                        "X-Copier-Key": server.request_key,
                    },
                )
                with self.assertRaises(urllib.error.HTTPError) as origin_context:
                    urllib.request.urlopen(cross_origin)
                self.assertEqual(origin_context.exception.code, 403)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
