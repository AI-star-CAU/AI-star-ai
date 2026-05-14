#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import queue
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aistar_ai.env import load_env_file
from aistar_ai.http_security import allowed_cors_origin, request_is_authorized
from aistar_ai.runtime import configure_cuda_visible_devices

BASE_DIR = Path(__file__).resolve().parent
load_env_file(BASE_DIR / ".env")
configure_cuda_visible_devices()

import torch  # noqa: E402

from aistar_ai.model import DEFAULT_MODEL_NAME, create_llm, messages_from_payload, prompt_from_messages


class LlmRequestHandler(BaseHTTPRequestHandler):
    server_version = "AitLlmServer/0.2"
    model: Any = None

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        if not self._ensure_authorized():
            return

        path = urlparse(self.path).path
        if path == "/health":
            model = self._model()
            self._write_json(
                {
                    "status": "ok",
                    "model": model.model_name,
                    "backend": model.backend,
                    "torch": torch.__version__,
                    "device": model.device_name,
                    "maxModelLen": getattr(model, "max_model_len", None),
                    "cudaVisibleDevices": os.environ.get("CUDA_VISIBLE_DEVICES", ""),
                }
            )
            return

        if path == "/":
            self._write_json(
                {
                    "name": "AIT local worker",
                    "health": "/health",
                    "stream": "/v1/chat/completions/stream",
                }
            )
            return

        self.send_error(404)

    def do_POST(self) -> None:
        if not self._ensure_authorized():
            return

        path = urlparse(self.path).path
        if path not in {"/v1/chat/completions", "/v1/chat/completions/stream"}:
            self.send_error(404)
            return

        try:
            payload = self._read_json()
            max_new_tokens = bounded_int(payload.get("max_new_tokens", payload.get("max_tokens", 160)), 1, 4096)
            temperature = float(payload.get("temperature", 0.8))
            messages = messages_from_payload(payload)
            messages = add_response_budget_instruction(messages, max_new_tokens)
            prompt = prompt_from_messages(messages)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._write_json({"error": f"invalid request: {exc}"}, status=400)
            return

        should_stream = path.endswith("/stream") or bool(payload.get("stream", False))
        if should_stream:
            self._stream_completion(prompt, max_new_tokens, temperature, messages)
            return

        try:
            text = self._model().complete(
                prompt,
                max_new_tokens=max_new_tokens,
                temperature=temperature,
                messages=messages,
            )
        except Exception as exc:
            traceback.print_exc()
            self._write_json({"error": f"completion failed: {exc}"}, status=500)
            return

        self._write_json(
            {
                "id": f"local-{int(time.time() * 1000)}",
                "model": payload.get("model", self._model().model_name),
                "text": text,
                "usage": {"output_tokens": len(text.split())},
            }
        )

    def _read_json(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length).decode("utf-8")
        if not raw_body:
            return {}
        payload = json.loads(raw_body)
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def _stream_completion(
        self,
        prompt: str,
        max_new_tokens: int,
        temperature: float,
        messages: list[dict[str, Any]],
    ) -> None:
        self.close_connection = True
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        chunks: queue.Queue[tuple[str, str]] = queue.Queue()
        producer = threading.Thread(
            target=produce_stream_chunks,
            args=(chunks, self._model(), prompt, max_new_tokens, temperature, messages),
            daemon=True,
        )
        producer.start()

        try:
            self.wfile.write(b": ready\n\n")
            self.wfile.flush()

            while True:
                try:
                    event, value = chunks.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": waiting\n\n")
                    self.wfile.flush()
                    continue

                if event == "chunk":
                    data = json.dumps({"text": value}, ensure_ascii=False)
                    self.wfile.write(f"event: chunk\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    continue

                if event == "error":
                    data = json.dumps({"error": value}, ensure_ascii=False)
                    self.wfile.write(f"event: error\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    return

                if event == "done":
                    break

            self.wfile.write(b"event: done\ndata: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

    def _write_json(self, payload: dict[str, Any], status: int = 200) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _cors_headers(self) -> None:
        origin = allowed_cors_origin(self.headers)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            if origin != "*":
                self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, CF-Access-Client-Id, CF-Access-Client-Secret",
        )

    def log_message(self, format: str, *args: Any) -> None:
        print("%s - %s" % (self.address_string(), format % args))

    def _model(self) -> Any:
        if self.model is None:
            raise RuntimeError("LLM model has not been initialized")
        return self.model

    def _ensure_authorized(self) -> bool:
        if request_is_authorized(self.headers):
            return True
        self._write_json({"error": "unauthorized"}, status=401)
        return False


def add_response_budget_instruction(messages: list[dict[str, Any]], max_new_tokens: int) -> list[dict[str, Any]]:
    budget = max(32, max_new_tokens)
    instruction = (
        f"You have a hard response budget of {budget} tokens. "
        "Plan the answer to fit inside that budget. Prefer a concise, complete answer "
        "over a long answer that ends abruptly. If the budget is small, summarize and "
        "finish with a complete final sentence."
    )
    budget_message = {"role": "system", "content": [{"type": "text", "text": instruction}]}

    if messages and messages[0].get("role") == "system":
        merged = dict(messages[0])
        content = merged.get("content", [])
        if not isinstance(content, list):
            content = [{"type": "text", "text": str(content)}]
        merged["content"] = [{"type": "text", "text": instruction}, *content]
        return [merged, *messages[1:]]

    return [budget_message, *messages]


def bounded_int(value: Any, minimum: int, maximum: int) -> int:
    return max(minimum, min(int(value), maximum))


def produce_stream_chunks(
    chunks: queue.Queue[tuple[str, str]],
    model: Any,
    prompt: str,
    max_new_tokens: int,
    temperature: float,
    messages: list[dict[str, Any]],
) -> None:
    try:
        for chunk in model.iter_chunks(prompt, max_new_tokens, temperature, messages=messages):
            chunks.put(("chunk", chunk))
        chunks.put(("done", ""))
    except Exception as exc:
        traceback.print_exc()
        chunks.put(("error", str(exc)))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the AIT local LLM worker.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print(f"Loading AIT model: {DEFAULT_MODEL_NAME}", flush=True)
    LlmRequestHandler.model = create_llm()
    server = ThreadingHTTPServer((args.host, args.port), LlmRequestHandler)
    print(f"AIT local worker listening on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
