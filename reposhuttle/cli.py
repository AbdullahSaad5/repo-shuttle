"""RepoShuttle command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import VERSION
from .config import ConfigStore
from .errors import CopierError
from .git import require_dependencies
from .migration import CopyRequest, MigrationService, MigrationState
from .web import run_ui


def ask_in_terminal(_repository: str, destination: str) -> str:
    """Ask what to do with one destination whose refs differ."""
    print(
        f"\n{destination} already exists with different branches or tags.\n"
        "  [o] overwrite: replace its branches and tags with the source's "
        "(extra ones are deleted)\n"
        "  [s] skip: leave it unchanged and continue\n"
        "  [q] stop the run"
    )
    choices = {"o": "overwrite", "s": "skip", "q": "stop"}
    while True:
        answer = input("Choose o, s, or q: ").strip().lower()[:1]
        if answer in choices:
            return choices[answer]


def run_cli(arguments: argparse.Namespace) -> int:
    require_dependencies()
    config = ConfigStore()
    source_token, destination_token = config.load_tokens()
    if not source_token or not destination_token:
        raise CopierError("add both tokens to .env before using CLI mode")
    repository_text = ""
    if not arguments.all:
        repository_file = Path(arguments.file or config.repository_path)
        repository_text = repository_file.read_text(encoding="utf-8")
    state = MigrationState()
    resolver = ask_in_terminal if sys.stdin.isatty() else None
    MigrationService(state, conflict_resolver=resolver).execute(
        CopyRequest(
            source_token,
            destination_token,
            repository_text,
            copy_all=arguments.all,
            dry_run=arguments.dry_run,
            keep_local_zip=arguments.keep_local_zip,
            working_directory=arguments.working_directory,
            keep_working_copies=arguments.keep_working_copies,
            overwrite_existing=arguments.overwrite,
        )
    )
    snapshot = state.snapshot()
    for line in snapshot["logs"]:
        print(line)
    return 1 if snapshot["error"] else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Copy complete GitHub repositories between accounts without "
            "forks or transfers."
        )
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--ui", action="store_true", help="launch the local web UI")
    parser.add_argument("--cli", action="store_true", help="run without the UI")
    parser.add_argument("--port", type=int, default=0, help="UI port; 0 chooses one")
    parser.add_argument("--no-browser", action="store_true", help="do not open browser")
    parser.add_argument("--file", help="repository-list file for CLI mode")
    parser.add_argument("--all", action="store_true", help="copy all source repositories")
    parser.add_argument("--dry-run", action="store_true", help="preflight without copying")
    parser.add_argument(
        "--working-directory",
        type=Path,
        help="folder used for temporary clones and optional local archives",
    )
    parser.add_argument(
        "--keep-local-zip",
        action="store_true",
        help="keep checked-out source files in one ZIP archive",
    )
    parser.add_argument(
        "--keep-working-copies",
        action="store_true",
        help="keep normal checkouts of each source repository's default branch",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "replace the branches and tags of every existing destination "
            "that differs from the source, without asking"
        ),
    )
    return parser


def main() -> int:
    arguments = build_parser().parse_args()
    try:
        if arguments.cli:
            return run_cli(arguments)
        run_ui(arguments.port, not arguments.no_browser)
        return 0
    except CopierError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
