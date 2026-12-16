"""Repository selection, migration orchestration, progress, and verification."""

from __future__ import annotations

import json
import re
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .errors import CopierError, RunStopped, ValidationError
from .git import GitRunner
from .github import GitHubClient

REPOSITORY_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
UNBLOCK_SECRET_URL = re.compile(
    r"https://github\.com/[^/\s]+/[^/\s]+/security/secret-scanning/"
    r"unblock-secret/([A-Za-z0-9_-]+)"
)
MAX_BYPASS_ROUNDS = 5

CONFLICT_CHOICES = ("overwrite", "skip", "stop")
ConflictResolver = Callable[[str, str], str]


def parse_repository_list(text: str, source_owner: str) -> list[str]:
    """Parse names, OWNER/NAME forms, and GitHub URLs without duplicates."""
    repositories: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        candidate = raw_line.split("#", 1)[0].strip()
        if not candidate:
            continue
        for prefix in (
            "https://github.com/",
            "http://github.com/",
            "git@github.com:",
        ):
            if candidate.lower().startswith(prefix.lower()):
                candidate = candidate[len(prefix) :]
                break
        if candidate.endswith(".git"):
            candidate = candidate[:-4]
        if "/" in candidate:
            parts = candidate.split("/")
            if len(parts) != 2:
                raise ValidationError(f"invalid repository reference: {candidate}")
            supplied_owner, candidate = parts
            if supplied_owner.casefold() != source_owner.casefold():
                raise ValidationError(
                    f"repository owner '{supplied_owner}' does not match "
                    f"source account '{source_owner}'"
                )
        if not REPOSITORY_NAME.fullmatch(candidate):
            raise ValidationError(f"invalid repository name: {candidate}")
        key = candidate.casefold()
        if key not in seen:
            seen.add(key)
            repositories.append(candidate)
    return repositories


@dataclass(frozen=True)
class CopyRequest:
    source_token: str
    destination_token: str
    repository_text: str
    copy_all: bool = False
    dry_run: bool = False
    keep_local_zip: bool = False
    working_directory: Path | None = None
    keep_working_copies: bool = False
    overwrite_existing: bool = False


class MigrationState:
    """Thread-safe progress interface that never exposes credentials."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "current": "",
            "completed": 0,
            "total": 0,
            "source_owner": "",
            "destination_owner": "",
            "logs": [],
            "error": "",
            "archive_path": "",
            "working_copies_path": "",
            "decision": None,
        }
        self._decided = threading.Condition(self._lock)
        self._answer: str | None = None

    def begin(self, total: int, source_owner: str, destination_owner: str) -> None:
        with self._lock:
            if self._data["running"] and self._data["phase"] != "validating":
                raise CopierError("a copy operation is already running")
            self._data.update(
                running=True,
                phase="preflight",
                current="",
                completed=0,
                total=total,
                source_owner=source_owner,
                destination_owner=destination_owner,
                logs=[],
                error="",
                archive_path="",
                working_copies_path="",
                decision=None,
            )

    def reserve(self) -> None:
        with self._lock:
            if self._data["running"]:
                raise CopierError("a copy operation is already running")
            self._data.update(
                running=True,
                phase="validating",
                current="",
                completed=0,
                total=0,
                source_owner="",
                destination_owner="",
                logs=["Validating tokens and repository selection"],
                error="",
                archive_path="",
                working_copies_path="",
                decision=None,
            )

    def log(self, message: str) -> None:
        with self._lock:
            self._data["logs"] = [*self._data["logs"], message][-500:]

    def progress(self, phase: str, current: str = "") -> None:
        with self._lock:
            self._data.update(phase=phase, current=current)

    def complete_one(self) -> None:
        with self._lock:
            self._data["completed"] += 1

    def finish(self, phase: str = "complete") -> None:
        with self._lock:
            self._data.update(running=False, phase=phase, current="")

    def archive_saved(self, path: Path) -> None:
        with self._lock:
            self._data["archive_path"] = str(path)

    def working_copies_saved(self, path: Path) -> None:
        with self._lock:
            self._data["working_copies_path"] = str(path)

    def ask(self, repository: str, destination: str) -> str:
        """Block the copy thread until the UI answers for one repository."""
        with self._lock:
            previous_phase = self._data["phase"]
            self._answer = None
            self._data.update(
                phase="needs-decision",
                current=repository,
                decision={"repository": repository, "destination": destination},
            )
            self._decided.wait_for(lambda: self._answer is not None)
            choice = self._answer
            self._answer = None
            self._data.update(phase=previous_phase, decision=None)
            return choice  # type: ignore[return-value]

    def answer(self, repository: str, choice: str) -> None:
        if choice not in CONFLICT_CHOICES:
            raise ValidationError(f"unknown choice: {choice}")
        with self._lock:
            pending = self._data["decision"]
            if not pending or pending["repository"] != repository:
                raise ValidationError(f"no question is waiting for {repository}")
            self._answer = choice
            self._decided.notify_all()

    def finish_with_errors(self, message: str) -> None:
        with self._lock:
            self._data.update(
                running=False,
                phase="completed-with-errors",
                current="",
                error=message,
                decision=None,
            )

    def fail(self, message: str) -> None:
        with self._lock:
            self._data.update(
                running=False, phase="failed", error=message, decision=None
            )
            self._data["logs"].append(f"ERROR: {message}")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))


@dataclass(frozen=True)
class _CopyContext:
    source_owner: str
    destination_owner: str
    source_token: str
    destination_token: str
    destination: Any
    temporary_root: Path
    working_copies_root: Path | None


class MigrationService:
    """Deep module for preflight, copy, LFS transfer, and SHA verification."""

    def __init__(
        self,
        state: MigrationState,
        *,
        github_factory: Callable[[str], Any] = GitHubClient,
        git: GitRunner | None = None,
        conflict_resolver: ConflictResolver | None = None,
    ):
        self.state = state
        self.conflict_resolver = conflict_resolver
        self.github_factory = github_factory
        self.git = git or GitRunner(state.log)

    def execute(self, request: CopyRequest) -> None:
        try:
            self._execute(request)
        except Exception as error:
            self.state.fail(str(error))

    def _execute(self, request: CopyRequest) -> None:
        source = self.github_factory(request.source_token)
        destination = self.github_factory(request.destination_token)
        source_owner = source.authenticated_user()
        destination_owner = destination.authenticated_user()
        if source_owner.casefold() == destination_owner.casefold():
            raise ValidationError("both tokens belong to the same GitHub account")

        repositories = (
            source.list_owned_repositories(source_owner)
            if request.copy_all
            else parse_repository_list(request.repository_text, source_owner)
        )
        if not repositories:
            raise ValidationError("the repository list is empty")
        if (
            request.working_directory is None
            and (request.keep_local_zip or request.keep_working_copies)
        ):
            raise ValidationError(
                "choose a working folder when keeping local files"
            )

        self.state.begin(len(repositories), source_owner, destination_owner)
        self.state.log(f"Source account: {source_owner}")
        self.state.log(f"Destination account: {destination_owner}")
        self.state.log(f"Preflighting {len(repositories)} repositories")

        metadata_by_name, repositories_to_copy, skipped, overwrites, failures = (
            self._preflight(
                repositories,
                source,
                destination,
                source_owner,
                destination_owner,
                request.source_token,
                request.destination_token,
                request.overwrite_existing,
                request.dry_run,
            )
        )
        for name in skipped:
            self.state.log(
                f"Already current: {destination_owner}/{name}; skipping"
            )
            self.state.complete_one()
        for name in overwrites:
            self.state.log(
                f"{'Would overwrite' if request.dry_run else 'Will overwrite'} "
                f"{destination_owner}/{name}: its branches or tags differ "
                "from the source"
            )
        if request.dry_run:
            if failures:
                self._finish_with_failures(failures, destination_owner)
                return
            self.state.log("Dry run passed. No repositories were created.")
            self.state.finish("dry-run-complete")
            return
        if not repositories_to_copy:
            if failures:
                self._finish_with_failures(failures, destination_owner)
                return
            self.state.log(
                "Everything is already current or skipped. No changes were made."
            )
            self.state.finish()
            return

        working_directory = self._prepare_working_directory(request)

        archive_path = (
            self._archive_path(working_directory, source_owner, destination_owner)
            if request.keep_local_zip and working_directory
            else None
        )
        partial_archive = (
            archive_path.with_suffix(".zip.partial") if archive_path else None
        )
        working_copies_root = (
            self._working_copies_path(working_directory, source_owner)
            if request.keep_working_copies and working_directory
            else None
        )
        if working_copies_root:
            working_copies_root.mkdir()
        try:
            with tempfile.TemporaryDirectory(
                prefix="reposhuttle-work-",
                dir=working_directory,
            ) as temporary:
                context = _CopyContext(
                    source_owner,
                    destination_owner,
                    request.source_token,
                    request.destination_token,
                    destination,
                    Path(temporary),
                    working_copies_root,
                )
                archive = (
                    zipfile.ZipFile(
                        partial_archive,
                        mode="x",
                        compression=zipfile.ZIP_DEFLATED,
                        allowZip64=True,
                    )
                    if partial_archive
                    else None
                )
                try:
                    for name in repositories_to_copy:
                        try:
                            self._copy_one(
                                name,
                                metadata_by_name[name],
                                context,
                                archive,
                                overwrites.get(name),
                            )
                        except RunStopped:
                            raise
                        except Exception as error:
                            failures[name] = str(error)
                            self.state.log(
                                f"FAILED {destination_owner}/{name}: {error}. "
                                "Skipping it and continuing with the next "
                                "repository"
                            )
                        self.state.complete_one()
                finally:
                    if archive:
                        archive.close()
            if archive_path and partial_archive:
                partial_archive.replace(archive_path)
                self.state.archive_saved(archive_path)
                self.state.log(f"Local archive saved: {archive_path}")
            if working_copies_root:
                self.state.working_copies_saved(working_copies_root)
                self.state.log(f"Working copies saved: {working_copies_root}")
        finally:
            if partial_archive and partial_archive.exists():
                partial_archive.unlink()

        if failures:
            self._finish_with_failures(failures, destination_owner)
            return
        self.state.log("All requested repositories were copied successfully.")
        self.state.finish()

    def _finish_with_failures(
        self, failures: dict[str, str], destination_owner: str
    ) -> None:
        self.state.log(
            f"Finished with {len(failures)} failed "
            f"{'repository' if len(failures) == 1 else 'repositories'}; "
            "everything else was processed:"
        )
        for name, reason in failures.items():
            self.state.log(f"  - {destination_owner}/{name}: {reason}")
        names = ", ".join(failures)
        self.state.finish_with_errors(
            f"{len(failures)} failed and were skipped: {names}. "
            "See the live output for each reason; fix it and run again."
        )

    def _prepare_working_directory(self, request: CopyRequest) -> Path | None:
        if request.working_directory is None:
            if request.keep_local_zip or request.keep_working_copies:
                raise ValidationError(
                    "choose a working folder when keeping local files"
                )
            return None
        directory = request.working_directory.expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            directory = directory.resolve()
        except OSError as error:
            raise ValidationError(
                f"cannot use working folder '{directory}': {error}"
            ) from error
        if not directory.is_dir():
            raise ValidationError(
                f"working folder is not a directory: {directory}"
            )
        return directory

    @staticmethod
    def _archive_path(
        directory: Path,
        source_owner: str,
        destination_owner: str,
    ) -> Path:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        return (
            directory
            / f"reposhuttle-{source_owner}-to-{destination_owner}-{timestamp}.zip"
        )

    @staticmethod
    def _working_copies_path(directory: Path, source_owner: str) -> Path:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        return directory / f"reposhuttle-{source_owner}-working-copies-{timestamp}"

    def _preflight(
        self,
        repositories: list[str],
        source: Any,
        destination: Any,
        source_owner: str,
        destination_owner: str,
        source_token: str,
        destination_token: str,
        overwrite_existing: bool = False,
        dry_run: bool = False,
    ) -> tuple[
        dict[str, dict[str, Any]],
        list[str],
        list[str],
        dict[str, dict[str, Any]],
        dict[str, str],
    ]:
        """Classify each repository as new, already current, or to overwrite.

        A destination whose refs differ is overwritten when requested up
        front, otherwise the conflict resolver is asked about it, one
        repository at a time. Without either, that repository fails. A
        repository that fails preflight is recorded in the returned failures
        and skipped; the others continue. Overwrite targets
        map to the destination's current metadata, which the copy step needs
        (for example, to unarchive before pushing).
        """
        metadata_by_name: dict[str, dict[str, Any]] = {}
        repositories_to_copy: list[str] = []
        skipped: list[str] = []
        overwrites: dict[str, dict[str, Any]] = {}
        skipped_conflicts: list[str] = []
        failures: dict[str, str] = {}
        for name in repositories:
            try:
                try:
                    metadata_by_name[name] = source.repository(source_owner, name)
                except CopierError as error:
                    raise CopierError(
                        f"cannot read {source_owner}/{name}: {error}"
                    ) from error
                destination_exists = destination.repository_exists(
                    destination_owner, name
                )
                source_refs = self.git.run(
                    [
                        "ls-remote",
                        "--refs",
                        f"https://github.com/{source_owner}/{name}.git",
                        "refs/heads/*",
                        "refs/tags/*",
                    ],
                    token=source_token,
                )
                if not destination_exists:
                    destination.validate_repository_creation(
                        metadata_by_name[name].get("visibility", "private")
                    )
                    repositories_to_copy.append(name)
                    continue
                destination_refs = self.git.run(
                    [
                        "ls-remote",
                        "--refs",
                        f"https://github.com/{destination_owner}/{name}.git",
                        "refs/heads/*",
                        "refs/tags/*",
                    ],
                    token=destination_token,
                )
                if self._remote_refs(source_refs.stdout) == self._remote_refs(
                    destination_refs.stdout
                ):
                    skipped.append(name)
                    continue
                full_name = f"{destination_owner}/{name}"
                if overwrite_existing:
                    choice = "overwrite"
                elif self.conflict_resolver and dry_run:
                    self.state.log(
                        f"{full_name} differs from the source; a real run will ask "
                        "whether to overwrite or skip it"
                    )
                    skipped_conflicts.append(name)
                    continue
                elif self.conflict_resolver:
                    self.state.log(
                        f"{full_name} already exists with different branches or "
                        "tags; waiting for your decision"
                    )
                    choice = self.conflict_resolver(name, full_name)
                else:
                    raise CopierError(
                        f"{full_name} already exists with different branch or tag "
                        "refs; refusing to overwrite it. Rerun interactively to be "
                        "asked, or pass --overwrite to replace its branches and tags"
                    )
                if choice == "stop":
                    raise RunStopped(f"stopped at {full_name} by request")
                if choice == "skip":
                    self.state.log(f"Skipping {full_name}; left unchanged")
                    skipped_conflicts.append(name)
                    continue
                if choice != "overwrite":
                    raise CopierError(f"unknown choice for {full_name}: {choice}")
                overwrites[name] = destination.repository(destination_owner, name)
                repositories_to_copy.append(name)
            except RunStopped:
                raise
            except Exception as error:
                metadata_by_name.pop(name, None)
                failures[name] = str(error)
                self.state.log(
                    f"FAILED preflight for {name}: {error}; "
                    "skipping it and continuing"
                )
        for _ in [*skipped_conflicts, *failures]:
            self.state.complete_one()
        return metadata_by_name, repositories_to_copy, skipped, overwrites, failures

    @staticmethod
    def _remote_refs(output: str) -> set[str]:
        return {
            " ".join(line.split(maxsplit=1))
            for line in output.splitlines()
            if line.strip()
        }

    def _copy_one(
        self,
        name: str,
        metadata: dict[str, Any],
        context: _CopyContext,
        archive: zipfile.ZipFile | None = None,
        existing_destination: dict[str, Any] | None = None,
    ) -> None:
        self.state.progress("cloning", name)
        verb = "Overwriting" if existing_destination is not None else "Copying"
        self.state.log(
            f"{verb} {context.source_owner}/{name} -> "
            f"{context.destination_owner}/{name}"
        )
        mirror = context.temporary_root / f"{name}.git"
        source_url = f"https://github.com/{context.source_owner}/{name}.git"
        destination_url = (
            f"https://github.com/{context.destination_owner}/{name}.git"
        )
        self.git.run(
            ["clone", "--bare", source_url, str(mirror)],
            token=context.source_token,
        )
        has_refs = (
            self.git.run(["show-ref", "--quiet"], cwd=mirror, check=False).returncode
            == 0
        )
        if has_refs:
            self.state.progress("fetching-lfs", name)
            self.git.run(
                ["lfs", "fetch", "--all"],
                token=context.source_token,
                cwd=mirror,
            )

        if archive or context.working_copies_root:
            self._checkout_source(name, metadata, source_url, context, archive)

        default_branch = metadata.get("default_branch")
        if existing_destination is not None:
            self._overwrite_refs(
                name,
                mirror,
                destination_url,
                context,
                existing_destination,
                has_refs,
                default_branch,
            )
        else:
            self.state.progress("creating", name)
            context.destination.create_repository(metadata)
            if has_refs:
                self.state.progress("pushing", name)
                self._push(
                    name, ["push", "--mirror", destination_url], mirror, context
                )
                self._push_lfs(name, mirror, destination_url, context)
            else:
                self.state.log(
                    f"{context.source_owner}/{name} is empty; "
                    "created an empty destination"
                )
            if default_branch:
                context.destination.update_repository(
                    context.destination_owner, name, default_branch=default_branch
                )
        self._verify(name, mirror, destination_url, context)
        if metadata.get("archived"):
            context.destination.update_repository(
                context.destination_owner, name, archived=True
            )
        self.state.log(
            f"Verified https://github.com/{context.destination_owner}/{name}"
        )

    # Only branches and tags are replaced. A mirror push would also try to
    # delete GitHub's read-only refs/pull/* refs on an existing repository.
    OVERWRITE_REFSPECS = (
        "refs/heads/*:refs/heads/*",
        "refs/tags/*:refs/tags/*",
    )

    def _push(
        self,
        name: str,
        arguments: list[str],
        mirror: Path,
        context: _CopyContext,
    ) -> None:
        """Push, allowing secrets that GitHub push protection blocks.

        History is copied unchanged, so a secret already committed in the
        source can't be removed. Each blocked secret is allowed through the
        push-protection bypass API as the destination user, then the push is
        retried.
        """
        allowed: set[str] = set()
        for _ in range(MAX_BYPASS_ROUNDS + 1):
            result = self.git.run(
                arguments,
                token=context.destination_token,
                cwd=mirror,
                check=False,
            )
            if result.returncode == 0:
                return
            placeholders = [
                placeholder
                for placeholder in dict.fromkeys(
                    UNBLOCK_SECRET_URL.findall(result.stdout)
                )
                if placeholder not in allowed
            ]
            if not placeholders:
                break
            self.state.log(
                f"GitHub push protection blocked {len(placeholders)} "
                f"secret(s) in the history of {name}; allowing them and "
                "pushing again"
            )
            for placeholder in placeholders:
                try:
                    context.destination.bypass_push_protection(
                        context.destination_owner, name, placeholder
                    )
                except CopierError as error:
                    self.state.log(
                        f"Could not allow secret {placeholder} automatically: "
                        f"{error}"
                    )
                    raise CopierError(GitRunner.failure_message(result)) from error
                allowed.add(placeholder)
        raise CopierError(GitRunner.failure_message(result))

    def _push_lfs(
        self,
        name: str,
        mirror: Path,
        destination_url: str,
        context: _CopyContext,
    ) -> None:
        self.state.progress("pushing-lfs", name)
        self.git.run(
            ["lfs", "push", "--all", destination_url],
            token=context.destination_token,
            cwd=mirror,
        )

    def _overwrite_refs(
        self,
        name: str,
        mirror: Path,
        destination_url: str,
        context: _CopyContext,
        existing_destination: dict[str, Any],
        has_refs: bool,
        default_branch: str | None,
    ) -> None:
        """Make an existing destination's branches and tags equal the source's."""
        if existing_destination.get("archived"):
            self.state.log(
                f"Unarchiving {context.destination_owner}/{name} so it can be "
                "overwritten"
            )
            context.destination.update_repository(
                context.destination_owner, name, archived=False
            )
        self.state.progress("pushing", name)
        if has_refs:
            # Force-push first, then switch the default branch, then prune:
            # GitHub refuses to delete the branch that is currently default.
            self._push(
                name,
                ["push", "--force", destination_url, *self.OVERWRITE_REFSPECS],
                mirror,
                context,
            )
            self._push_lfs(name, mirror, destination_url, context)
            if default_branch:
                context.destination.update_repository(
                    context.destination_owner, name, default_branch=default_branch
                )
        self.state.log(
            f"Removing branches and tags that are not in "
            f"{context.source_owner}/{name}"
        )
        self._push(
            name,
            [
                "push",
                "--force",
                "--prune",
                destination_url,
                *self.OVERWRITE_REFSPECS,
            ],
            mirror,
            context,
        )

    def _checkout_source(
        self,
        name: str,
        metadata: dict[str, Any],
        source_url: str,
        context: _CopyContext,
        archive: zipfile.ZipFile | None,
    ) -> None:
        self.state.progress("checking-out", name)
        checkout_root = (
            context.working_copies_root
            or context.temporary_root / "working-copies"
        )
        checkout_root.mkdir(parents=True, exist_ok=True)
        checkout = checkout_root / name
        default_branch = metadata.get("default_branch")
        clone_arguments = ["clone", "--recurse-submodules", "--single-branch"]
        if default_branch:
            clone_arguments.extend(["--branch", default_branch])
        clone_arguments.extend([source_url, str(checkout)])
        self.git.run(clone_arguments, token=context.source_token)
        if context.working_copies_root:
            self.state.log(
                f"Working copy saved from {default_branch or 'the default branch'}: "
                f"{checkout}"
            )
        if archive:
            self.state.progress("archiving", name)
            self.state.log(f"Adding checked-out source for {name} to the ZIP")
            self._add_working_copy_to_archive(archive, checkout, name)

    @staticmethod
    def _add_working_copy_to_archive(
        archive: zipfile.ZipFile,
        checkout: Path,
        name: str,
    ) -> None:
        archive_root = Path(name)
        for path in sorted(checkout.rglob("*")):
            if path.is_file() and not path.is_symlink():
                relative = path.relative_to(checkout)
                if ".git" in relative.parts:
                    continue
                archive_name = PurePosixPath(
                    str(archive_root),
                    *relative.parts,
                )
                archive.write(path, str(archive_name))

    def _verify(
        self,
        name: str,
        mirror: Path,
        destination_url: str,
        context: _CopyContext,
    ) -> None:
        self.state.progress("verifying", name)
        local = self.git.run(
            [
                "for-each-ref",
                "--format=%(objectname) %(refname)",
                "refs/heads",
                "refs/tags",
            ],
            cwd=mirror,
        )
        remote = self.git.run(
            [
                "ls-remote",
                "--refs",
                destination_url,
                "refs/heads/*",
                "refs/tags/*",
            ],
            token=context.destination_token,
        )
        local_refs = {
            line.strip() for line in local.stdout.splitlines() if line.strip()
        }
        remote_refs = {
            " ".join(line.split(maxsplit=1))
            for line in remote.stdout.splitlines()
            if line.strip()
        }
        if local_refs != remote_refs:
            raise CopierError(
                f"branch/tag verification failed for "
                f"{context.destination_owner}/{name}"
            )
