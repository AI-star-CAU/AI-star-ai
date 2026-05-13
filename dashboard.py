#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen


BASE_DIR = Path(__file__).resolve().parent
WORKER_SCRIPT = BASE_DIR / "llm_server.py"
PID_FILE = BASE_DIR / ".llm_server.pid"
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "llm-server.log"


@dataclass(frozen=True)
class DashboardConfig:
    host: str
    port: int
    worker_host: str
    worker_port: int

    @property
    def worker_url(self) -> str:
        return f"http://{self.worker_host}:{self.worker_port}"


CONFIG = DashboardConfig("127.0.0.1", 8765, "127.0.0.1", 8101)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "AiStarAiDashboard/0.1"

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self._write_html(DASHBOARD_HTML)
            return

        if path == "/api/status":
            self._write_json(status_payload())
            return

        if path == "/api/logs":
            self._write_json({"log": tail_log()})
            return

        self.send_error(404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/start":
            self._write_json(start_worker())
            return

        if path == "/api/stop":
            self._write_json(stop_worker())
            return

        self.send_error(404)

    def _write_html(self, html: str) -> None:
        encoded = html.encode("utf-8")
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _write_json(self, payload: dict[str, Any], status: int = 200) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def log_message(self, format: str, *args: Any) -> None:
        print("%s - %s" % (self.address_string(), format % args))


def status_payload() -> dict[str, Any]:
    pid = read_pid()
    health = worker_health()
    pid_running = is_pid_running(pid) if pid else False
    running = bool(health) or pid_running

    if pid and not running:
        remove_pid_file()

    return {
        "running": running,
        "pid": pid if running else None,
        "workerUrl": CONFIG.worker_url,
        "health": health,
        "logFile": str(LOG_FILE),
    }


def start_worker() -> dict[str, Any]:
    existing = status_payload()
    if existing["running"]:
        return {"started": False, "message": "worker is already running", "status": existing}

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
    PID_FILE.write_text(str(process.pid), encoding="utf-8")

    for _ in range(30):
        health = worker_health()
        if health:
            return {"started": True, "message": "worker started", "status": status_payload()}
        if process.poll() is not None:
            remove_pid_file()
            return {
                "started": False,
                "message": "worker exited before health check passed. Check the worker log.",
                "status": status_payload(),
            }
        time.sleep(0.2)

    return {
        "started": True,
        "message": "worker process started, health check is still pending",
        "status": status_payload(),
    }


def stop_worker() -> dict[str, Any]:
    pid = read_pid()
    if not pid:
        return {"stopped": False, "message": "no worker pid file", "status": status_payload()}

    if is_pid_running(pid):
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not is_pid_running(pid):
                break
            time.sleep(0.1)

    if is_pid_running(pid):
        os.kill(pid, signal.SIGKILL)

    remove_pid_file()
    return {"stopped": True, "message": "worker stopped", "status": status_payload()}


def worker_health() -> dict[str, Any] | None:
    try:
        with urlopen(f"{CONFIG.worker_url}/health", timeout=0.6) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, json.JSONDecodeError):
        return None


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


def is_pid_running(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def tail_log(max_bytes: int = 12_000) -> str:
    try:
        size = LOG_FILE.stat().st_size
        with LOG_FILE.open("rb") as log_file:
            log_file.seek(max(0, size - max_bytes))
            return log_file.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AI-star AI Dashboard</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f8;
      --panel: #ffffff;
      --ink: #182026;
      --muted: #67717c;
      --line: #d9dee3;
      --green: #167a4a;
      --red: #b42318;
      --blue: #1f5eff;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
    }
    main {
      width: min(1120px, calc(100vw - 32px));
      margin: 28px auto;
      display: grid;
      gap: 16px;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    h1 {
      margin: 0;
      font-size: 24px;
      line-height: 1.2;
      letter-spacing: 0;
    }
    .sub {
      margin-top: 4px;
      color: var(--muted);
      font-size: 14px;
    }
    .grid {
      display: grid;
      grid-template-columns: 360px 1fr;
      gap: 16px;
      align-items: start;
    }
    section {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
    }
    .stack { display: grid; gap: 12px; }
    .row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    .label {
      color: var(--muted);
      font-size: 13px;
    }
    .value {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px;
      overflow-wrap: anywhere;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      padding: 0 10px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 650;
      border: 1px solid var(--line);
      background: #f0f2f4;
    }
    .pill.on {
      color: var(--green);
      border-color: #a8d8bf;
      background: #edf8f2;
    }
    .pill.off {
      color: var(--red);
      border-color: #f0b8b2;
      background: #fff1ef;
    }
    .buttons {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
    }
    button {
      min-height: 38px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fff;
      color: var(--ink);
      cursor: pointer;
      font-weight: 650;
    }
    button.primary {
      border-color: var(--blue);
      background: var(--blue);
      color: white;
    }
    button.danger {
      border-color: #d92d20;
      background: #d92d20;
      color: white;
    }
    button:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }
    textarea {
      width: 100%;
      min-height: 112px;
      resize: vertical;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 12px;
      font: inherit;
      line-height: 1.45;
    }
    .output, pre {
      margin: 0;
      min-height: 180px;
      max-height: 360px;
      overflow: auto;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      background: #111820;
      color: #edf2f7;
      border-radius: 6px;
      padding: 12px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px;
      line-height: 1.5;
    }
    .hint {
      color: var(--muted);
      font-size: 13px;
      line-height: 1.45;
    }
    @media (max-width: 820px) {
      header, .row { align-items: flex-start; flex-direction: column; }
      .grid { grid-template-columns: 1fr; }
      .buttons { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>AI-star AI Dashboard</h1>
        <div class="sub">Start the PyTorch worker only while developing.</div>
      </div>
      <span id="statePill" class="pill off">Stopped</span>
    </header>

    <div class="grid">
      <section class="stack">
        <div class="row">
          <span class="label">Worker URL</span>
          <span id="workerUrl" class="value">-</span>
        </div>
        <div class="row">
          <span class="label">PID</span>
          <span id="pid" class="value">-</span>
        </div>
        <div class="row">
          <span class="label">PyTorch</span>
          <span id="torch" class="value">-</span>
        </div>
        <div class="buttons">
          <button id="startBtn" class="primary">Start</button>
          <button id="stopBtn" class="danger">Stop</button>
          <button id="refreshBtn">Refresh</button>
        </div>
        <div id="message" class="hint"></div>
      </section>

      <section class="stack">
        <textarea id="prompt">Explain how this local AI server should be used during development.</textarea>
        <div class="buttons">
          <button id="sendBtn" class="primary">Send Test Prompt</button>
          <button id="clearBtn">Clear</button>
          <button id="logsBtn">Reload Logs</button>
        </div>
        <div id="output" class="output"></div>
      </section>
    </div>

    <section class="stack">
      <div class="row">
        <strong>Worker Log</strong>
        <span id="logPath" class="label"></span>
      </div>
      <pre id="logs"></pre>
    </section>
  </main>

  <script>
    const statePill = document.querySelector("#statePill");
    const workerUrl = document.querySelector("#workerUrl");
    const pid = document.querySelector("#pid");
    const torch = document.querySelector("#torch");
    const message = document.querySelector("#message");
    const output = document.querySelector("#output");
    const logs = document.querySelector("#logs");
    const logPath = document.querySelector("#logPath");
    const startBtn = document.querySelector("#startBtn");
    const stopBtn = document.querySelector("#stopBtn");
    const sendBtn = document.querySelector("#sendBtn");

    let currentStatus = null;

    async function requestJson(url, options = {}) {
      const response = await fetch(url, options);
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      return response.json();
    }

    function renderStatus(status) {
      currentStatus = status;
      statePill.textContent = status.running ? "Running" : "Stopped";
      statePill.className = `pill ${status.running ? "on" : "off"}`;
      workerUrl.textContent = status.workerUrl || "-";
      pid.textContent = status.pid || "-";
      torch.textContent = status.health?.torch || "-";
      logPath.textContent = status.logFile || "";
      startBtn.disabled = status.running;
      stopBtn.disabled = !status.running;
      sendBtn.disabled = !status.running;
    }

    async function refresh() {
      const status = await requestJson("/api/status");
      renderStatus(status);
      return status;
    }

    async function refreshLogs() {
      const data = await requestJson("/api/logs");
      logs.textContent = data.log || "";
      logs.scrollTop = logs.scrollHeight;
    }

    async function startWorker() {
      message.textContent = "Starting worker...";
      const data = await requestJson("/api/start", { method: "POST" });
      renderStatus(data.status);
      message.textContent = data.message;
      await refreshLogs();
    }

    async function stopWorker() {
      message.textContent = "Stopping worker...";
      const data = await requestJson("/api/stop", { method: "POST" });
      renderStatus(data.status);
      message.textContent = data.message;
      await refreshLogs();
    }

    function parseSse(buffer, onData) {
      const events = buffer.split("\\n\\n");
      const rest = events.pop();
      for (const event of events) {
        const line = event.split("\\n").find((value) => value.startsWith("data: "));
        if (!line) continue;
        onData(line.slice(6));
      }
      return rest;
    }

    async function sendPrompt() {
      await refresh();
      if (!currentStatus?.running) return;

      output.textContent = "";
      const prompt = document.querySelector("#prompt").value;
      const response = await fetch(`${currentStatus.workerUrl}/v1/chat/completions/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt, max_new_tokens: 180, stream: true })
      });

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = parseSse(buffer, (data) => {
          if (data === "[DONE]") return;
          const parsed = JSON.parse(data);
          output.textContent += parsed.text || "";
        });
      }
    }

    document.querySelector("#startBtn").addEventListener("click", startWorker);
    document.querySelector("#stopBtn").addEventListener("click", stopWorker);
    document.querySelector("#refreshBtn").addEventListener("click", refresh);
    document.querySelector("#sendBtn").addEventListener("click", sendPrompt);
    document.querySelector("#clearBtn").addEventListener("click", () => output.textContent = "");
    document.querySelector("#logsBtn").addEventListener("click", refreshLogs);

    refresh().then(refreshLogs).catch((error) => message.textContent = error.message);
  </script>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the AI-star local AI dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--worker-host", default="127.0.0.1")
    parser.add_argument("--worker-port", type=int, default=8101)
    return parser.parse_args()


def main() -> None:
    global CONFIG
    args = parse_args()
    CONFIG = DashboardConfig(args.host, args.port, args.worker_host, args.worker_port)
    server = ThreadingHTTPServer((CONFIG.host, CONFIG.port), DashboardHandler)
    print(f"AI-star AI dashboard listening on http://{CONFIG.host}:{CONFIG.port}")
    print(f"Worker target is {CONFIG.worker_url}")
    server.serve_forever()


if __name__ == "__main__":
    main()
