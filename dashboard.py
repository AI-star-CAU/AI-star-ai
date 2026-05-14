#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import binascii
import errno
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from aistar_ai.env import load_env_file
from aistar_ai.http_security import allowed_cors_origin, api_auth_headers, request_is_authorized
from aistar_ai.openapi import OPENAPI_SPEC


BASE_DIR = Path(__file__).resolve().parent
load_env_file(BASE_DIR / ".env")


def configured_path(env_name: str, default: Path) -> Path:
    configured = os.environ.get(env_name)
    path = Path(configured).expanduser() if configured else default
    return path if path.is_absolute() else BASE_DIR / path


UI_DIR = BASE_DIR / "dashboard_ui"
WORKER_SCRIPT = BASE_DIR / "llm_server.py"
STATE_DIR = configured_path("AISTAR_AI_STATE_DIR", BASE_DIR)
PID_FILE = configured_path("AISTAR_AI_PID_FILE", STATE_DIR / ".llm_server.pid")
LOG_DIR = configured_path("AISTAR_AI_LOG_DIR", BASE_DIR / "logs")
LOG_FILE = LOG_DIR / "llm-server.log"
STATE_FILE = configured_path("AISTAR_AI_STATE_FILE", STATE_DIR / ".dashboard_state.json")
ADMIN_EMAILS_ENV = "AISTAR_AI_ADMIN_EMAILS"
ACCESS_EMAIL_HEADER = "Cf-Access-Authenticated-User-Email"
ACCESS_JWT_HEADER = "Cf-Access-Jwt-Assertion"
ACCESS_COOKIE_NAME = "CF_Authorization"
EMAIL_PATTERN = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
WORKER_LOCK = threading.RLock()


@dataclass(frozen=True)
class DashboardConfig:
    host: str
    port: int
    worker_host: str
    worker_port: int
    public_worker_url: str | None = None

    @property
    def worker_url(self) -> str:
        return f"http://{self.worker_host}:{self.worker_port}"

    @property
    def display_worker_url(self) -> str:
        return self.public_worker_url or self.worker_url


CONFIG = DashboardConfig("127.0.0.1", 8765, "127.0.0.1", 8101)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "AITDashboard/0.2"

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path == "/":
            self._write_file(UI_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path == "/swagger":
            self._write_file(UI_DIR / "swagger.html", "text/html; charset=utf-8")
            return

        if path.startswith("/assets/"):
            self._write_ui_asset(path[len("/assets/") :])
            return

        if path == "/openapi.json":
            self._write_json(OPENAPI_SPEC)
            return

        if path == "/api/status":
            self._write_json(status_payload(self.headers))
            return

        if path == "/api/debug/identity":
            if not self._ensure_admin():
                return
            self._write_json(identity_debug_payload(self.headers))
            return

        if path == "/api/logs":
            if not self._ensure_admin():
                return
            self._write_json({"log": tail_log()})
            return

        self.send_error(404)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path

        if path == "/api/start":
            if not self._ensure_dashboard_user():
                return
            self._write_json(start_worker(self.headers))
            return

        if path == "/api/stop":
            if not self._ensure_dashboard_user():
                return
            self._write_json(stop_worker(self.headers))
            return

        if path == "/api/activate":
            if not self._ensure_admin():
                return
            self._write_json(set_server_active(True, self.headers))
            return

        if path == "/api/deactivate":
            if not self._ensure_admin():
                return
            self._write_json(set_server_active(False, self.headers))
            return

        if path == "/api/v1/ai/completions":
            if not self._ensure_api_client():
                return
            if not read_dashboard_state()["active"]:
                self._write_json({"error": "server is inactive"}, status=503)
                return
            self._proxy_ai_json(stream=False)
            return

        if path == "/api/v1/ai/completions/stream":
            if not self._ensure_api_client():
                return
            if not read_dashboard_state()["active"]:
                self._write_json({"error": "server is inactive"}, status=503)
                return
            self._proxy_ai_stream()
            return

        if path == "/api/chat/completions":
            if not self._ensure_dashboard_user():
                return
            if not read_dashboard_state()["active"]:
                self._write_json({"error": "server is inactive"}, status=503)
                return
            self._proxy_worker_json("/v1/chat/completions")
            return

        if path == "/api/chat/completions/stream":
            if not self._ensure_dashboard_user():
                return
            if not read_dashboard_state()["active"]:
                self._write_json({"error": "server is inactive"}, status=503)
                return
            self._proxy_worker_stream("/v1/chat/completions/stream")
            return

        self.send_error(404)

    def do_DELETE(self) -> None:
        self.send_error(404)

    def _write_file(self, path: Path, content_type: str) -> None:
        try:
            encoded = path.read_bytes()
        except OSError:
            self.send_error(404)
            return

        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, max-age=0, must-revalidate")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(encoded)

    def _write_ui_asset(self, asset_name: str) -> None:
        ui_root = UI_DIR.resolve()
        asset_path = (UI_DIR / asset_name).resolve()

        try:
            asset_path.relative_to(ui_root)
        except ValueError:
            self.send_error(404)
            return

        content_type = mimetypes.guess_type(str(asset_path))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type = f"{content_type}; charset=utf-8"

        self._write_file(asset_path, content_type)

    def _write_json(self, payload: dict[str, Any], status: int = 200) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(encoded)

    def _cors_headers(self) -> None:
        origin = allowed_cors_origin(self.headers)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            if origin != "*":
                self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, CF-Access-Client-Id, CF-Access-Client-Secret",
        )

    def _read_body(self) -> bytes:
        content_length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(content_length)

    def _proxy_ai_json(self, *, stream: bool) -> None:
        try:
            body = normalize_ai_request_body(self._read_body(), stream=stream)
        except (json.JSONDecodeError, ValueError) as exc:
            self._write_json({"error": f"invalid request: {exc}"}, status=400)
            return
        self._proxy_worker_json("/v1/chat/completions", body=body, content_type="application/json")

    def _proxy_ai_stream(self) -> None:
        try:
            body = normalize_ai_request_body(self._read_body(), stream=True)
        except (json.JSONDecodeError, ValueError) as exc:
            self._write_json({"error": f"invalid request: {exc}"}, status=400)
            return
        self._proxy_worker_stream("/v1/chat/completions/stream", body=body, content_type="application/json")

    def _proxy_worker_json(
        self,
        worker_path: str,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> None:
        try:
            request_body = self._read_body() if body is None else body
            request_content_type = content_type or self.headers.get("Content-Type")
            with open_worker_request(worker_path, request_body, request_content_type) as response:
                body = response.read()
                self.send_response(response.status)
                self._cors_headers()
                self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return
        except HTTPError as exc:
            body = exc.read()
            self.send_response(exc.code)
            self._cors_headers()
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (OSError, URLError) as exc:
            self._write_json({"error": f"worker request failed: {exc}"}, status=502)

    def _proxy_worker_stream(
        self,
        worker_path: str,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> None:
        try:
            request_body = self._read_body() if body is None else body
            request_content_type = content_type or self.headers.get("Content-Type")
            with open_worker_request(worker_path, request_body, request_content_type) as response:
                self.close_connection = True
                self.send_response(response.status)
                self._cors_headers()
                self.send_header("Content-Type", response.headers.get("Content-Type", "text/event-stream"))
                self.send_header("Cache-Control", response.headers.get("Cache-Control", "no-cache"))
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                for line in response:
                    if not line:
                        break
                    self.wfile.write(line)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        except HTTPError as exc:
            body = exc.read()
            self.send_response(exc.code)
            self._cors_headers()
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (OSError, URLError) as exc:
            self._write_json({"error": f"worker stream failed: {exc}"}, status=502)

    def log_message(self, format: str, *args: Any) -> None:
        print("%s - %s" % (self.address_string(), format % args))

    def _ensure_admin(self) -> bool:
        if request_is_admin(self.headers):
            return True
        self._write_json({"error": "admin access required"}, status=403)
        return False

    def _ensure_api_client(self) -> bool:
        if request_is_authorized(self.headers):
            return True
        self._write_json({"error": "unauthorized"}, status=401)
        return False

    def _ensure_dashboard_user(self) -> bool:
        if request_is_dashboard_user(self.headers):
            return True
        self._write_json({"error": "dashboard user access required"}, status=401)
        return False


def status_payload(headers: Any | None = None) -> dict[str, Any]:
    pid = read_pid()
    health = worker_health()
    worker_groups = worker_process_groups(pid)
    running = bool(health) or bool(worker_groups)
    state = read_dashboard_state()
    admin = request_is_admin(headers)
    dashboard_user = request_is_dashboard_user(headers)

    if pid and not worker_groups:
        remove_pid_file()

    visible_health = dict(health or {})
    if not admin:
        visible_health = {
            key: visible_health[key]
            for key in ("status", "model", "backend", "device")
            if key in visible_health
        }

    return {
        "active": state["active"],
        "updatedAt": state.get("updatedAt"),
        "updatedBy": state.get("updatedBy"),
        "userEmail": authenticated_user_email(headers),
        "admin": admin,
        "dashboardUser": dashboard_user,
        "adminConfigured": bool(configured_admin_emails()),
        "identityEmails": identity_emails(headers),
        "accessEmailHeaderPresent": bool(headers and headers.get(ACCESS_EMAIL_HEADER)),
        "accessJwtHeaderPresent": bool(headers and headers.get(ACCESS_JWT_HEADER)),
        "accessCookiePresent": bool(access_cookie_token(headers)),
        "running": running,
        "ready": bool(health),
        "pid": (pid or worker_groups[0]) if admin and worker_groups else None,
        "workerUrl": CONFIG.display_worker_url if admin else "",
        "health": visible_health or None,
        "logFile": str(LOG_FILE) if admin else "",
    }


def identity_debug_payload(headers: Any | None = None) -> dict[str, Any]:
    emails = identity_emails(headers)
    admin_emails = configured_admin_emails()
    trusted_email = access_email_header(headers)
    return {
        "admin": trusted_email in admin_emails if admin_emails else True,
        "adminConfigured": bool(admin_emails),
        "configuredAdminCount": len(admin_emails),
        "configuredAdminDomains": sorted({email.split("@", 1)[1] for email in admin_emails if "@" in email}),
        "trustedAccessEmail": trusted_email,
        "identityEmails": emails,
        "identityDomains": sorted({email.split("@", 1)[1] for email in emails if "@" in email}),
        "accessEmailHeaderPresent": bool(headers and headers.get(ACCESS_EMAIL_HEADER)),
        "accessJwtHeaderPresent": bool(headers and headers.get(ACCESS_JWT_HEADER)),
        "accessCookiePresent": bool(access_cookie_token(headers)),
        "cookieNames": cookie_names(headers),
        "relevantHeaderNames": relevant_header_names(headers),
    }


def start_worker(headers: Any | None = None) -> dict[str, Any]:
    with WORKER_LOCK:
        existing = status_payload(headers)
        if not existing["active"]:
            return {
                "started": False,
                "message": "server is inactive. Activate it before starting the worker.",
                "status": existing,
            }
        if existing["running"]:
            return {"started": False, "message": "worker is already running", "status": existing}

        clear_log()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("ab") as log_handle:
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(WORKER_SCRIPT),
                    "--host",
                    CONFIG.worker_host,
                    "--port",
                    str(CONFIG.worker_port),
                ],
                cwd=str(BASE_DIR),
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        atomic_write_text(PID_FILE, str(process.pid))

        for _ in range(30):
            health = worker_health()
            if health:
                return {"started": True, "message": "worker started", "status": status_payload(headers)}
            if process.poll() is not None:
                terminate_worker_process_group(process.pid)
                remove_pid_file()
                return {
                    "started": False,
                    "message": "worker exited before health check passed. Check the worker log.",
                    "status": status_payload(headers),
                }
            time.sleep(0.2)

        return {
            "started": True,
            "message": "worker process started, health check is still pending",
            "status": status_payload(headers),
        }


def stop_worker(headers: Any | None = None) -> dict[str, Any]:
    with WORKER_LOCK:
        pid = read_pid()
        groups = worker_process_groups(pid)
        if not groups:
            if pid:
                remove_pid_file()
            return {"stopped": False, "message": "no worker process", "status": status_payload(headers)}

        for group in groups:
            terminate_worker_process_group(group)

        remove_pid_file()
        return {"stopped": True, "message": "worker stopped", "status": status_payload(headers)}


def set_server_active(active: bool, headers: Any | None = None) -> dict[str, Any]:
    with WORKER_LOCK:
        write_dashboard_state(active, authenticated_user_email(headers))
        if not active:
            stop_result = stop_worker(headers)
            return {
                "active": False,
                "message": "server deactivated and worker stopped",
                "stop": stop_result,
                "status": status_payload(headers),
            }
        return {"active": True, "message": "server activated", "status": status_payload(headers)}


def worker_health() -> dict[str, Any] | None:
    try:
        request = Request(f"{CONFIG.worker_url}/health", headers=api_auth_headers())
        with urlopen(request, timeout=0.6) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, json.JSONDecodeError):
        return None


def open_worker_request(worker_path: str, body: bytes, content_type: str | None) -> Any:
    headers = {"Content-Type": content_type or "application/json"}
    headers.update(api_auth_headers())
    request = Request(f"{CONFIG.worker_url}{worker_path}", data=body, headers=headers, method="POST")
    return urlopen(request, timeout=600)


def normalize_ai_request_body(raw_body: bytes, *, stream: bool) -> bytes:
    if not raw_body:
        raise ValueError("request body is required")

    payload = json.loads(raw_body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")

    if "content" in payload and "prompt" not in payload and "messages" not in payload:
        payload["prompt"] = payload["content"]

    has_prompt = bool(str(payload.get("prompt", "")).strip())
    has_messages = isinstance(payload.get("messages"), list) and bool(payload["messages"])
    if not has_prompt and not has_messages:
        raise ValueError("prompt or messages is required")

    if "maxNewTokens" in payload and "max_new_tokens" not in payload:
        payload["max_new_tokens"] = payload["maxNewTokens"]
    if "max_new_tokens" not in payload and "max_tokens" not in payload:
        payload["max_new_tokens"] = 512

    token_key = "max_new_tokens" if "max_new_tokens" in payload else "max_tokens"
    if token_key in payload:
        payload[token_key] = max(1, min(int(payload[token_key]), 4096))

    if "temperature" in payload:
        payload["temperature"] = float(payload["temperature"])

    payload["stream"] = stream
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def read_pid() -> int | None:
    try:
        text = PID_FILE.read_text(encoding="utf-8").strip()
        return int(text) if text else None
    except (FileNotFoundError, ValueError):
        return None


def remove_pid_file() -> None:
    try:
        PID_FILE.unlink()
    except FileNotFoundError:
        pass


def configured_admin_emails() -> set[str]:
    return {
        email.strip().lower()
        for email in os.environ.get(ADMIN_EMAILS_ENV, "").split(",")
        if email.strip()
    }


def authenticated_user_email(headers: Any | None) -> str:
    return access_email_header(headers) or first_identity_email(headers)


def first_identity_email(headers: Any | None) -> str:
    emails = identity_emails(headers)
    return emails[0] if emails else ""


def access_email_header(headers: Any | None) -> str:
    if headers is None:
        return ""
    candidates: list[str] = []
    add_email_candidates(candidates, headers.get(ACCESS_EMAIL_HEADER, ""))
    return candidates[0] if candidates else ""


def identity_emails(headers: Any | None) -> list[str]:
    if headers is None:
        return []

    candidates: list[str] = []
    add_email_candidates(candidates, headers.get(ACCESS_EMAIL_HEADER, ""))
    add_email_candidates(candidates, access_jwt_email_values(headers.get(ACCESS_JWT_HEADER, "")))

    cookie_token = access_cookie_token(headers)
    add_email_candidates(candidates, access_jwt_email_values(cookie_token))

    for key, value in headers.items():
        normalized = key.lower()
        if not any(part in normalized for part in ("access", "auth", "email", "user")):
            continue
        add_email_candidates(candidates, value)
        if value.count(".") >= 2:
            add_email_candidates(candidates, access_jwt_email_values(value))

    return list(dict.fromkeys(candidates))


def add_email_candidates(candidates: list[str], value: Any) -> None:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list):
        values = [str(item) for item in value]
    else:
        values = [str(value)] if value else []

    for item in values:
        for match in EMAIL_PATTERN.findall(item):
            candidates.append(match.strip().lower())


def access_cookie_token(headers: Any | None) -> str:
    if headers is None:
        return ""
    cookie_header = headers.get("Cookie", "")
    if not cookie_header:
        return ""
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return ""
    morsel = cookie.get(ACCESS_COOKIE_NAME)
    return morsel.value if morsel else ""


def cookie_names(headers: Any | None) -> list[str]:
    if headers is None:
        return []
    cookie_header = headers.get("Cookie", "")
    if not cookie_header:
        return []
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return []
    return sorted(cookie.keys())


def relevant_header_names(headers: Any | None) -> list[str]:
    if headers is None:
        return []
    names = []
    for key in headers.keys():
        normalized = key.lower()
        if any(part in normalized for part in ("access", "auth", "cookie", "cf-", "user", "email")):
            names.append(key)
    return sorted(set(names), key=str.lower)


def access_jwt_email(token: str) -> str:
    emails = access_jwt_email_values(token)
    return emails[0] if emails else ""


def access_jwt_email_values(token: str) -> list[str]:
    parts = token.split(".")
    if len(parts) < 2:
        return []
    try:
        payload = parts[1]
        padding = "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(f"{payload}{padding}".encode("ascii"))
        claims = json.loads(decoded.decode("utf-8"))
    except (binascii.Error, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return []
    values: list[str] = []
    collect_email_values(claims, values)
    return list(dict.fromkeys(values))


def collect_email_values(value: Any, emails: list[str]) -> None:
    if isinstance(value, dict):
        for nested in value.values():
            collect_email_values(nested, emails)
        return
    if isinstance(value, list):
        for nested in value:
            collect_email_values(nested, emails)
        return
    if isinstance(value, str):
        add_email_candidates(emails, value)


def request_is_admin(headers: Any | None) -> bool:
    admin_emails = configured_admin_emails()
    if not admin_emails:
        return True
    return access_email_header(headers) in admin_emails


def read_dashboard_state() -> dict[str, Any]:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("dashboard state must be an object")
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        state = {}
    return {
        "active": bool(state.get("active", True)),
        "updatedAt": state.get("updatedAt"),
        "updatedBy": state.get("updatedBy"),
    }


def write_dashboard_state(active: bool, updated_by: str) -> None:
    payload = {
        "active": active,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "updatedBy": updated_by,
    }
    atomic_write_text(STATE_FILE, json.dumps(payload, indent=2, sort_keys=True))


def request_is_dashboard_user(headers: Any | None) -> bool:
    if not configured_admin_emails():
        return True
    return bool(access_email_header(headers))


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp_path.write_text(text, encoding="utf-8")
    temp_path.replace(path)


def is_pid_running(pid: int | None) -> bool:
    if not pid:
        return False
    if linux_process_state(pid) == "Z":
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def worker_process_groups(pid: int | None = None) -> list[int]:
    groups: list[int] = []
    if pid and is_project_worker_process_group(pid):
        groups.append(pid)

    groups.extend(find_project_worker_process_groups())
    return sorted(set(groups))


def is_project_worker_process_group(pgid: int) -> bool:
    return pgid in find_project_worker_process_groups()


def find_project_worker_process_groups() -> list[int]:
    if not sys.platform.startswith("linux"):
        return []

    groups: set[int] = set()
    for stat_path in Path("/proc").glob("[0-9]*/stat"):
        info = linux_process_info(stat_path)
        if not info:
            continue
        if info["cwd"] != str(BASE_DIR):
            continue
        if not is_worker_process_command(info["command"]):
            continue
        groups.add(int(info["pgid"]))

    return sorted(groups)


def is_worker_process_command(command: str) -> bool:
    if str(WORKER_SCRIPT) in command:
        return True
    return "VLLM::EngineCore" in command


def terminate_worker_process_group(pgid: int) -> None:
    if not is_project_worker_process_group(pgid):
        return

    if is_process_group_running(pgid):
        signal_process_group(pgid, signal.SIGTERM)
        for _ in range(50):
            if not is_process_group_running(pgid):
                return
            time.sleep(0.1)

    if is_process_group_running(pgid):
        signal_process_group(pgid, signal.SIGKILL)
        for _ in range(20):
            if not is_process_group_running(pgid):
                return
            time.sleep(0.1)


def signal_process_group(pgid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass


def is_process_group_running(pgid: int) -> bool:
    live_pids = linux_process_group_live_pids(pgid)
    if live_pids is not None:
        return bool(live_pids)

    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def linux_process_group_live_pids(pgid: int) -> list[int] | None:
    if not sys.platform.startswith("linux"):
        return None

    live_pids: list[int] = []
    for stat_path in Path("/proc").glob("[0-9]*/stat"):
        try:
            stat_text = stat_path.read_text(encoding="utf-8")
            _, _, stat_tail = stat_text.partition(") ")
            fields = stat_tail.split()
            if len(fields) < 3:
                continue
            state = fields[0]
            process_group_id = int(fields[2])
        except (OSError, ValueError):
            continue

        if process_group_id == pgid and state != "Z":
            live_pids.append(int(stat_path.parent.name))

    return live_pids


def linux_process_info(stat_path: Path) -> dict[str, str | int] | None:
    try:
        stat_text = stat_path.read_text(encoding="utf-8")
        _, _, stat_tail = stat_text.partition(") ")
        fields = stat_tail.split()
        if len(fields) < 3:
            return None
        pid = int(stat_path.parent.name)
        pgid = int(fields[2])
        cwd = str(stat_path.parent.joinpath("cwd").resolve())
        command = stat_path.parent.joinpath("cmdline").read_bytes().replace(b"\0", b" ").decode(
            "utf-8",
            errors="replace",
        )
        if not command:
            command = stat_path.parent.joinpath("comm").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, OSError, ValueError):
        return None
    return {"pid": pid, "pgid": pgid, "cwd": cwd, "command": command}


def linux_process_state(pid: int) -> str:
    if not sys.platform.startswith("linux"):
        return ""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
    except (FileNotFoundError, IndexError, OSError):
        return ""


def tail_log(max_bytes: int = 12_000) -> str:
    try:
        size = LOG_FILE.stat().st_size
        with LOG_FILE.open("rb") as log_file:
            log_file.seek(max(0, size - max_bytes))
            return normalize_log_text(log_file.read().decode("utf-8", errors="replace"))
    except FileNotFoundError:
        return ""


def normalize_log_text(text: str) -> str:
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def clear_log() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_FILE.write_bytes(b"")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the AIT local dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--worker-host", default="127.0.0.1")
    parser.add_argument("--worker-port", type=int, default=8101)
    parser.add_argument(
        "--public-worker-url",
        default=os.environ.get("AISTAR_AI_PUBLIC_WORKER_URL"),
        help="Public API URL shown in the dashboard, for example https://worker-api.example.com.",
    )
    return parser.parse_args()


def main() -> None:
    global CONFIG
    args = parse_args()
    CONFIG = DashboardConfig(args.host, args.port, args.worker_host, args.worker_port, args.public_worker_url)
    try:
        server = ThreadingHTTPServer((CONFIG.host, CONFIG.port), DashboardHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise SystemExit(
                f"Port {CONFIG.port} is already in use on {CONFIG.host}. "
                f"Another dashboard may already be running. Stop that process or start this one with --port <port>."
            ) from None
        raise
    print(f"AIT dashboard listening on http://{CONFIG.host}:{CONFIG.port}")
    print(f"Worker target is {CONFIG.worker_url}")
    server.serve_forever()


if __name__ == "__main__":
    main()
