from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import dashboard


class QuietDashboardHandler(dashboard.DashboardHandler):
    def log_message(self, format: str, *args) -> None:
        pass


class DashboardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.originals = {
            "PID_FILE": dashboard.PID_FILE,
            "STATE_FILE": dashboard.STATE_FILE,
            "LOG_DIR": dashboard.LOG_DIR,
            "LOG_FILE": dashboard.LOG_FILE,
            "CONFIG": dashboard.CONFIG,
            "worker_health": dashboard.worker_health,
            "find_project_worker_process_groups": dashboard.find_project_worker_process_groups,
        }
        temp_path = Path(self.temp_dir.name)
        dashboard.PID_FILE = temp_path / ".llm_server.pid"
        dashboard.STATE_FILE = temp_path / ".dashboard_state.json"
        dashboard.LOG_DIR = temp_path / "logs"
        dashboard.LOG_FILE = dashboard.LOG_DIR / "llm-server.log"
        dashboard.worker_health = lambda: None
        self.env_backup = os.environ.copy()

    def tearDown(self) -> None:
        for name, value in self.originals.items():
            setattr(dashboard, name, value)
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.temp_dir.cleanup()


class ProcessLifecycleTests(DashboardTestCase):
    def test_stop_worker_terminates_registered_process_group(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import subprocess, time; subprocess.Popen(['sleep', '30']); time.sleep(30)"],
            cwd=str(dashboard.BASE_DIR),
            start_new_session=True,
        )
        try:
            dashboard.find_project_worker_process_groups = lambda: [proc.pid]
            dashboard.PID_FILE.write_text(str(proc.pid), encoding="utf-8")

            result = dashboard.stop_worker()

            self.assertTrue(result["stopped"])
            self.assertFalse(dashboard.PID_FILE.exists())
            self.assertFalse(dashboard.is_process_group_running(proc.pid))
        finally:
            kill_process(proc)

    def test_stale_pid_does_not_kill_unrelated_process(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=str(dashboard.BASE_DIR),
            start_new_session=True,
        )
        try:
            dashboard.find_project_worker_process_groups = lambda: []
            dashboard.PID_FILE.write_text(str(proc.pid), encoding="utf-8")

            result = dashboard.stop_worker()

            self.assertFalse(result["stopped"])
            self.assertIsNone(proc.poll())
            self.assertFalse(dashboard.PID_FILE.exists())
        finally:
            kill_process(proc)

    def test_project_worker_group_discovery_uses_cwd_and_command(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", str(dashboard.WORKER_SCRIPT)],
            cwd=str(dashboard.BASE_DIR),
            start_new_session=True,
        )
        try:
            deadline = time.time() + 2
            while time.time() < deadline and proc.pid not in dashboard.find_project_worker_process_groups():
                time.sleep(0.05)

            self.assertIn(proc.pid, dashboard.find_project_worker_process_groups())
        finally:
            kill_process(proc)


class AccessControlTests(DashboardTestCase):
    def test_admin_uses_only_trusted_access_email_header(self) -> None:
        os.environ[dashboard.ADMIN_EMAILS_ENV] = "admin@example.com"
        headers = Message()
        headers["X-User-Email"] = "admin@example.com"

        self.assertFalse(dashboard.request_is_admin(headers))
        self.assertFalse(dashboard.request_is_dashboard_user(headers))
        self.assertFalse(dashboard.status_payload(headers)["dashboardUser"])

        headers[dashboard.ACCESS_EMAIL_HEADER] = "user@example.com"
        self.assertFalse(dashboard.request_is_admin(headers))
        self.assertTrue(dashboard.request_is_dashboard_user(headers))
        self.assertTrue(dashboard.status_payload(headers)["dashboardUser"])

        headers.replace_header(dashboard.ACCESS_EMAIL_HEADER, "admin@example.com")
        self.assertTrue(dashboard.request_is_admin(headers))

    def test_control_endpoints_require_dashboard_user_when_admins_are_configured(self) -> None:
        os.environ[dashboard.ADMIN_EMAILS_ENV] = "admin@example.com"
        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietDashboardHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(f"http://127.0.0.1:{server.server_port}/api/start", data=b"", method="POST")
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=2)
            self.assertEqual(raised.exception.code, 401)
        finally:
            server.shutdown()
            server.server_close()

    def test_logs_and_identity_debug_are_admin_only(self) -> None:
        os.environ[dashboard.ADMIN_EMAILS_ENV] = "admin@example.com"
        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietDashboardHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path in ("/api/logs", "/api/debug/identity"):
                with self.assertRaises(HTTPError) as raised:
                    urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=2)
                self.assertEqual(raised.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()


class DashboardHttpTests(DashboardTestCase):
    def test_head_request_returns_static_page_headers(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietDashboardHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(f"http://127.0.0.1:{server.server_port}/", method="HEAD")
            response = urlopen(request, timeout=2)

            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.headers.get("Content-Type", ""))
            self.assertEqual(response.read(), b"")
        finally:
            server.shutdown()
            server.server_close()

    def test_occupied_dashboard_port_returns_readable_error(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]

            result = subprocess.run(
                [sys.executable, str(dashboard.BASE_DIR / "dashboard.py"), "--port", str(port)],
                cwd=str(dashboard.BASE_DIR),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"Port {port} is already in use", result.stderr)


class RequestNormalizationTests(DashboardTestCase):
    def test_ai_request_body_normalization_clamps_tokens(self) -> None:
        body = dashboard.normalize_ai_request_body(
            b'{"content":"hello","maxNewTokens":999999,"temperature":"0.2"}',
            stream=True,
        )
        self.assertIn(b'"prompt": "hello"', body)
        self.assertIn(b'"max_new_tokens": 4096', body)
        self.assertIn(b'"stream": true', body)


class DoneThenMoreWorkerHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"event: done\ndata: [DONE]\n\n")
        self.wfile.flush()
        self.wfile.write(b"event: chunk\ndata: {\"text\":\"after marker\"}\n\n")

    def log_message(self, format: str, *args) -> None:
        pass


class StreamProxyTests(DashboardTestCase):
    def test_stream_proxy_does_not_close_when_done_marker_is_seen(self) -> None:
        os.environ.pop(dashboard.ADMIN_EMAILS_ENV, None)
        worker = ThreadingHTTPServer(("127.0.0.1", 0), DoneThenMoreWorkerHandler)
        worker_thread = Thread(target=worker.serve_forever, daemon=True)
        worker_thread.start()
        dashboard.CONFIG = dashboard.DashboardConfig(
            dashboard.CONFIG.host,
            dashboard.CONFIG.port,
            "127.0.0.1",
            worker.server_port,
            dashboard.CONFIG.public_worker_url,
        )

        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietDashboardHandler)
        dashboard_thread = Thread(target=server.serve_forever, daemon=True)
        dashboard_thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{server.server_port}/api/chat/completions/stream",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            response = urlopen(request, timeout=2)
            body = response.read().decode("utf-8")

            self.assertEqual(response.status, 200)
            self.assertIn("data: [DONE]", body)
            self.assertIn("after marker", body)
        finally:
            server.shutdown()
            server.server_close()
            worker.shutdown()
            worker.server_close()


def kill_process(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


if __name__ == "__main__":
    unittest.main()
