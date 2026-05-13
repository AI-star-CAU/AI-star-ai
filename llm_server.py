#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import torch

from aistar_ai.model import DEFAULT_MODEL_NAME, TinyTorchLlm


class LlmRequestHandler(BaseHTTPRequestHandler):
    server_version = "TinyTorchLlmServer/0.1"
    model = TinyTorchLlm()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._write_json(
                {
                    "status": "ok",
                    "model": DEFAULT_MODEL_NAME,
                    "torch": torch.__version__,
                    "device": "cpu",
                }
            )
            return

        if path == "/":
            self._write_json(
                {
                    "name": "AI-star local AI worker",
                    "health": "/health",
                    "stream": "/v1/chat/completions/stream",
                }
            )
            return

        self.send_error(404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/v1/chat/completions", "/v1/chat/completions/stream"}:
            self.send_error(404)
            return

        try:
            payload = self._read_json()
            prompt = prompt_from_payload(payload)
            max_new_tokens = int(payload.get("max_new_tokens", payload.get("max_tokens", 160)))
            temperature = float(payload.get("temperature", 0.8))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._write_json({"error": f"invalid request: {exc}"}, status=400)
            return

        should_stream = path.endswith("/stream") or bool(payload.get("stream", False))
        if should_stream:
            self._stream_completion(prompt, max_new_tokens, temperature)
            return

        text = self.model.complete(prompt, max_new_tokens=max_new_tokens, temperature=temperature)
        self._write_json(
            {
                "id": f"local-{int(time.time() * 1000)}",
                "model": payload.get("model", DEFAULT_MODEL_NAME),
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

    def _stream_completion(self, prompt: str, max_new_tokens: int, temperature: float) -> None:
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        try:
            self.wfile.write(b": ready\n\n")
            self.wfile.flush()
            for chunk in self.model.iter_chunks(prompt, max_new_tokens, temperature):
                data = json.dumps({"text": chunk}, ensure_ascii=False)
                self.wfile.write(f"event: chunk\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def log_message(self, format: str, *args: Any) -> None:
        print("%s - %s" % (self.address_string(), format % args))


def prompt_from_payload(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("prompt"), str):
        return payload["prompt"]
    if isinstance(payload.get("userMessage"), str):
        return payload["userMessage"]

    messages = payload.get("messages")
    if isinstance(messages, list):
        lines = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role", "user"))
            content = str(message.get("content", ""))
            lines.append(f"{role}: {content}")
        return "\n".join(lines)

    return ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the local TinyTorch LLM worker.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    server = ThreadingHTTPServer((args.host, args.port), LlmRequestHandler)
    print(f"AI-star local AI worker listening on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
