"""Credential-safe Git execution and dependency checks."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

from .errors import CopierError


class GitRunner:
    """Run Git without placing tokens in arguments, remotes, or files."""

    credential_helper = (
        "!f() { printf 'username=x-access-token\\npassword=%s\\n' "
        '"$REPOSHUTTLE_GITHUB_TOKEN"; }; f'
    )

    def __init__(self, logger: Callable[[str], None]):
        self.logger = logger

    def run(
        self,
        arguments: list[str],
        *,
        token: str | None = None,
        cwd: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        command = ["git"]
        environment = os.environ.copy()
        if token:
            command.extend(
                [
                    "-c",
                    "credential.helper=",
                    "-c",
                    f"credential.helper={self.credential_helper}",
                ]
            )
            environment["REPOSHUTTLE_GITHUB_TOKEN"] = token
            environment["GIT_TERMINAL_PROMPT"] = "0"
        command.extend(arguments)
        self.logger(f"$ git {' '.join(arguments)}")
        result = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        for line in result.stdout.rstrip().splitlines():
            self.logger(line)
        if check and result.returncode != 0:
            raise CopierError(self.failure_message(result))
        return result

    @staticmethod
    def failure_message(result: subprocess.CompletedProcess[str]) -> str:
        output = result.stdout
        if "GH013" in output and "secret" in output.lower():
            return (
                "GitHub push protection blocked the push because this "
                "repository's history contains a secret, and allowing it "
                "automatically did not work. Open the unblock-secret links in "
                "the log while signed into the destination account, or turn "
                "off push protection for that account, then run again"
            )
        detail = next(
            (
                line.strip()
                for line in reversed(output.splitlines())
                if line.strip().startswith(("fatal:", "error:", "! ["))
            ),
            "",
        )
        message = f"Git command failed with exit code {result.returncode}"
        return f"{message}: {detail}" if detail else message


def dependency_status() -> dict[str, str | bool]:
    status: dict[str, str | bool] = {}
    for label, command in (
        ("git", ["git", "--version"]),
        ("git_lfs", ["git", "lfs", "version"]),
    ):
        try:
            result = subprocess.run(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=15,
                check=False,
            )
            status[label] = result.stdout.strip() if result.returncode == 0 else False
        except (FileNotFoundError, subprocess.TimeoutExpired):
            status[label] = False
    return status


def require_dependencies() -> None:
    missing = [name for name, value in dependency_status().items() if not value]
    if missing:
        raise CopierError(
            "missing dependencies: "
            + ", ".join(missing)
            + ". Run the platform installer/launcher first."
        )
