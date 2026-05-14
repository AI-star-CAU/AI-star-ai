from __future__ import annotations

import json
import os
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from aistar_ai.http_security import API_KEY_ENV, api_auth_headers
from llm_server import LlmRequestHandler


class QuietLlmHandler(LlmRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass


class FakeModel:
    backend = "fake"
    model_name = "fake-model"
    device_name = "cpu"
    max_model_len = 128

    def __init__(self) -> None:
        self.last_tokens = 0

    def complete(self, prompt="", max_new_tokens=160, temperature=0.8, messages=None):
        self.last_tokens = max_new_tokens
        return "fake completion"

    def iter_chunks(self, prompt="", max_new_tokens=160, temperature=0.8, messages=None):
        self.last_tokens = max_new_tokens
        yield "fake "
        yield "completion"


class WorkerHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env_backup = os.environ.copy()
        os.environ.pop(API_KEY_ENV, None)
        self.model = FakeModel()
        QuietLlmHandler.model = self.model
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietLlmHandler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self.env_backup)

    def test_non_streaming_completion_clamps_tokens(self) -> None:
        response = self.post_json("/v1/chat/completions", {"prompt": "hello", "max_new_tokens": 999999})
        payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(payload["text"], "fake completion")
        self.assertEqual(self.model.last_tokens, 4096)

    def test_streaming_completion_returns_sse_done_marker(self) -> None:
        response = self.post_json("/v1/chat/completions/stream", {"prompt": "hello", "stream": True})
        body = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn("text/event-stream", response.headers.get("Content-Type", ""))
        self.assertIn(": ready", body)
        self.assertIn("event: chunk", body)
        self.assertIn("data: [DONE]", body)

    def post_json(self, path: str, payload: dict):
        headers = {"Content-Type": "application/json"}
        headers.update(api_auth_headers())
        return urlopen(
            Request(
                f"{self.base_url}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            ),
            timeout=5,
        )


if __name__ == "__main__":
    unittest.main()
