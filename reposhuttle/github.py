"""GitHub REST adapter."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from typing import Any

from . import VERSION
from .errors import CopierError

GITHUB_API = "https://api.github.com"


class GitHubAPIError(CopierError):
    """A GitHub REST failure whose status callers may handle precisely."""

    def __init__(self, status: int, detail: str = ""):
        self.status = status
        message = f"GitHub API returned {status}"
        if detail:
            message += f": {detail}"
        super().__init__(message)


def authorization_header(token: str) -> str:
    """Select the GitHub-supported scheme for each personal access token type."""
    scheme = "Bearer" if token.startswith("github_pat_") else "token"
    return f"{scheme} {token}"


class GitHubClient:
    """Small interface over all GitHub behavior the migration module needs."""

    def __init__(self, token: str):
        self.token = token
        self.oauth_scopes: set[str] | None = None

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        body, _headers = self._request(method, path, payload)
        return body

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> tuple[Any, Message]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{GITHUB_API}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": authorization_header(self.token),
                "User-Agent": f"reposhuttle/{VERSION}",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                body = response.read()
                return (json.loads(body) if body else None), response.headers
        except urllib.error.HTTPError as error:
            detail = ""
            try:
                detail = json.loads(error.read().decode("utf-8")).get("message", "")
            except (ValueError, UnicodeDecodeError):
                pass
            finally:
                error.close()
            raise GitHubAPIError(error.code, detail) from error
        except urllib.error.URLError as error:
            raise CopierError(f"cannot reach GitHub: {error.reason}") from error

    def authenticated_user(self) -> str:
        user, headers = self._request("GET", "/user")
        reported_scopes = headers.get("X-OAuth-Scopes")
        if reported_scopes is not None:
            self.oauth_scopes = {
                scope.strip() for scope in reported_scopes.split(",") if scope.strip()
            }
        return str(user["login"])

    def validate_repository_creation(self, visibility: str) -> None:
        """Fail early when GitHub reports inadequate classic PAT scopes."""
        if not self.token.startswith("ghp_") or self.oauth_scopes is None:
            return
        acceptable_scopes = (
            {"repo"} if visibility == "private" else {"repo", "public_repo"}
        )
        if self.oauth_scopes & acceptable_scopes:
            return
        reported = ", ".join(sorted(self.oauth_scopes)) or "none"
        required = (
            "`repo`" if visibility == "private" else "`public_repo` or `repo`"
        )
        token_hint = f"{self.token[:4]}…{self.token[-4:]}"
        raise CopierError(
            "GitHub authenticated the classic destination token "
            f"({token_hint}), but reports its effective OAuth scopes as "
            f"{reported}. Creating this {visibility} repository requires "
            f"{required}. Paste the intended destination token and save it, "
            "then retry."
        )

    def repository(self, owner: str, name: str) -> dict[str, Any]:
        owner = urllib.parse.quote(owner, safe="")
        name = urllib.parse.quote(name, safe="")
        return self.request("GET", f"/repos/{owner}/{name}")

    def repository_exists(self, owner: str, name: str) -> bool:
        try:
            self.repository(owner, name)
            return True
        except GitHubAPIError as error:
            if error.status == 404:
                return False
            raise

    def list_owned_repositories(self, owner: str) -> list[str]:
        names: list[str] = []
        page = 1
        while True:
            repositories = self.request(
                "GET", f"/user/repos?affiliation=owner&per_page=100&page={page}"
            )
            names.extend(
                repository["name"]
                for repository in repositories
                if repository["owner"]["login"].casefold() == owner.casefold()
            )
            if len(repositories) < 100:
                return names
            page += 1

    def create_repository(self, metadata: dict[str, Any]) -> None:
        visibility = metadata.get("visibility", "private")
        if visibility == "internal":
            raise CopierError(
                "internal repositories cannot be created in a personal account"
            )
        try:
            self.request(
                "POST",
                "/user/repos",
                {
                    "name": metadata["name"],
                    "description": metadata.get("description") or "",
                    "homepage": metadata.get("homepage") or "",
                    "private": visibility == "private",
                    "has_issues": metadata.get("has_issues", True),
                    "has_projects": metadata.get("has_projects", True),
                    "has_wiki": metadata.get("has_wiki", True),
                    "auto_init": False,
                },
            )
        except GitHubAPIError as error:
            if error.status == 404:
                raise CopierError(
                    self._repository_creation_404_message(visibility)
                ) from error
            raise

    def _repository_creation_404_message(self, visibility: str) -> str:
        if self.token.startswith("ghp_"):
            creation_scope = (
                "the `repo` scope"
                if visibility == "private"
                else "the `public_repo` or `repo` scope"
            )
            return (
                "GitHub returned 404 while creating the repository with the "
                "classic destination token. Confirm that the destination account "
                "can create repositories and that this token has "
                f"{creation_scope}. If the repository contains "
                "`.github/workflows`, also add the `workflow` scope. GitHub uses "
                "404 for several access and policy failures."
            )
        if self.token.startswith("github_pat_"):
            return (
                "GitHub rejected repository creation for the fine-grained "
                "destination token. Set its resource owner to the destination "
                "account, choose All repositories, and grant Administration, "
                "Contents, and Workflows read/write access, then retry. GitHub "
                "can report missing token permissions as 404 Not Found."
            )
        return (
            "GitHub rejected repository creation. Confirm the destination token "
            "belongs to that account and has repository creation permission. "
            "GitHub can report missing token permissions as 404 Not Found."
        )

    def bypass_push_protection(
        self, owner: str, name: str, placeholder_id: str
    ) -> None:
        """Allow one secret that push protection blocked, as the pusher."""
        owner = urllib.parse.quote(owner, safe="")
        name = urllib.parse.quote(name, safe="")
        self.request(
            "POST",
            f"/repos/{owner}/{name}/secret-scanning/push-protection-bypasses",
            {"reason": "will_fix_later", "placeholder_id": placeholder_id},
        )

    def update_repository(self, owner: str, name: str, **updates: Any) -> None:
        owner = urllib.parse.quote(owner, safe="")
        name = urllib.parse.quote(name, safe="")
        self.request("PATCH", f"/repos/{owner}/{name}", updates)
