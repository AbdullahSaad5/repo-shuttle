"""Local-only web interface."""

from __future__ import annotations

import json
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import APP_NAME, VERSION
from .config import ConfigStore
from .errors import CopierError, ValidationError
from .folders import select_working_directory
from .git import dependency_status, require_dependencies
from .migration import CopyRequest, MigrationService, MigrationState

HTML_PATH = Path(__file__).with_name("assets") / "index.html"


def require_json_boolean(
    payload: dict[str, Any], key: str, *, default: bool = False
) -> bool:
    if key not in payload:
        return default
    value = payload[key]
    if type(value) is not bool:
        raise ValidationError(f"'{key}' must be a JSON boolean")
    return value


class LocalRequestHandler(BaseHTTPRequestHandler):
    server_version = "RepoShuttle/1.0"

    @property
    def app(self) -> "LocalServer":
        return self.server  # type: ignore[return-value]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self' data:; frame-ancestors 'none'",
        )

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        return secrets.compare_digest(
            self.headers.get("X-Copier-Key", ""), self.app.request_key
        )

    def _local_host(self) -> bool:
        host = self.headers.get("Host", "").partition(":")[0].casefold()
        return host in {"127.0.0.1", "localhost"}

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return origin == f"http://{self.headers.get('Host', '')}"

    def _read_json(self) -> dict[str, Any]:
        if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
            raise ValidationError("Content-Type must be application/json")
        length = int(self.headers.get("Content-Length", "0"))
        if length > 2_000_000:
            raise ValidationError("request is too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self) -> None:
        if not self._local_host():
            self._send_json({"error": "invalid host"}, HTTPStatus.FORBIDDEN)
            return
        if self.path == "/":
            body = (
                HTML_PATH.read_text(encoding="utf-8")
                .replace("__REQUEST_KEY__", self.app.request_key)
                .replace("__VERSION__", VERSION)
                .encode()
            )
            self.send_response(HTTPStatus.OK)
            self._security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self._authorized():
            self._send_json({"error": "unauthorized"}, HTTPStatus.FORBIDDEN)
            return
        if self.path == "/api/config":
            payload: dict[str, Any] = self.app.config.public_config()
            payload.update(
                repository_text=self.app.config.load_repository_text(),
                dependencies=dependency_status(),
                suggested_working_directory=str(
                    Path.home() / "RepoShuttle Backups"
                ),
                version=VERSION,
            )
            self._send_json(payload)
        elif self.path == "/api/status":
            self._send_json(self.app.state.snapshot())
        else:
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._local_host() or not self._same_origin():
            self._send_json({"error": "invalid origin"}, HTTPStatus.FORBIDDEN)
            return
        if not self._authorized():
            self._send_json({"error": "unauthorized"}, HTTPStatus.FORBIDDEN)
            return
        try:
            payload = self._read_json()
            if self.path == "/api/select-directory":
                selected = select_working_directory()
                self._send_json({"path": str(selected) if selected else ""})
                return
            if self.path == "/api/repositories":
                self.app.config.save_repository_text(
                    str(payload.get("repository_text", ""))
                )
                self._send_json({"ok": True})
                return
            if self.path == "/api/decision":
                self.app.state.answer(
                    str(payload.get("repository", "")),
                    str(payload.get("choice", "")),
                )
                self._send_json({"ok": True})
                return
            if self.path != "/api/start":
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            if self.app.state.snapshot()["running"]:
                raise CopierError("a copy operation is already running")
            saved_source, saved_destination = self.app.config.load_tokens()
            source_token = str(payload.get("source_token", "")).strip() or saved_source
            destination_token = (
                str(payload.get("destination_token", "")).strip() or saved_destination
            )
            if not source_token or not destination_token:
                raise ValidationError("both account tokens are required")
            repository_text = str(payload.get("repository_text", ""))
            self.app.config.save_repository_text(repository_text)
            copy_all = require_json_boolean(payload, "copy_all")
            save_tokens = require_json_boolean(payload, "save_tokens")
            dry_run = require_json_boolean(payload, "dry_run")
            keep_local_zip = require_json_boolean(payload, "keep_local_zip")
            keep_working_copies = require_json_boolean(
                payload, "keep_working_copies"
            )
            working_directory_text = str(
                payload.get("working_directory", "")
            ).strip()
            if save_tokens:
                self.app.config.save_tokens(source_token, destination_token)
            request = CopyRequest(
                source_token=source_token,
                destination_token=destination_token,
                repository_text=repository_text,
                copy_all=copy_all,
                dry_run=dry_run,
                keep_local_zip=keep_local_zip,
                working_directory=Path(working_directory_text).expanduser()
                if working_directory_text
                else None,
                keep_working_copies=keep_working_copies,
            )
            self.app.state.reserve()
            threading.Thread(
                target=self.app.migration.execute,
                args=(request,),
                daemon=True,
                name="repository-copy",
            ).start()
            self._send_json({"ok": True}, HTTPStatus.ACCEPTED)
        except (CopierError, ValueError, json.JSONDecodeError) as error:
            self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)


class LocalServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        config: ConfigStore,
        state: MigrationState,
    ):
        super().__init__(address, LocalRequestHandler)
        self.config = config
        self.state = state
        self.migration = MigrationService(state, conflict_resolver=state.ask)
        self.request_key = secrets.token_urlsafe(32)


def run_ui(port: int, open_browser: bool) -> None:
    require_dependencies()
    server = LocalServer(("127.0.0.1", port), ConfigStore(), MigrationState())
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"{APP_NAME} {VERSION}\nLocal UI: {url}\nPress Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()
