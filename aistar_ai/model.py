from __future__ import annotations

import os
import re
import threading
import time
from typing import Any

from aistar_ai.runtime import DEFAULT_MAX_MODEL_LEN, configure_cuda_visible_devices, default_model_name

configure_cuda_visible_devices()

import torch  # noqa: E402
from torch import nn  # noqa: E402


DEFAULT_MODEL_NAME = default_model_name()
DEFAULT_BACKEND = os.environ.get("AISTAR_AI_BACKEND", "vllm")
TINY_MODEL_NAME = "tiny-torch-dev-llm"


class TinyTorchLlm(nn.Module):
    """Small prompt-conditioned model for local development.

    This is intentionally lightweight. It exists to exercise local AI server
    startup, streaming, cancellation, and backend integration before replacing
    it with a real checkpoint.
    """

    def __init__(self) -> None:
        super().__init__()
        self.backend = "tiny"
        self.model_name = TINY_MODEL_NAME
        self.device_name = "cpu"
        torch.manual_seed(17)
        self.embedding = nn.Embedding(256, 48)
        self.scorer = nn.Sequential(
            nn.Linear(48, 64),
            nn.Tanh(),
            nn.Linear(64, 5),
        )
        self.templates = [
            (
                "Local TinyTorch response. The main topic appears to be '{topic}'. "
                "For development, split the request into inputs, expected output, "
                "edge cases, and one quick verification step. This server is useful "
                "for streaming and integration checks, not final answer quality."
            ),
            (
                "I read the prompt as a debugging task about '{topic}'. Start by "
                "reproducing the behavior, then inspect the smallest boundary where "
                "data changes shape. Add a narrow test after the fix so the same "
                "failure is visible next time."
            ),
            (
                "For '{topic}', a practical implementation path is: define the API "
                "contract, keep the first version small, stream partial output, and "
                "log failures with enough context to diagnose local development runs."
            ),
            (
                "The request around '{topic}' looks like a design decision. Prefer "
                "the simpler local path first, make configuration explicit, and keep "
                "the expensive worker disabled until a developer starts it."
            ),
            (
                "Here is a concise draft for '{topic}': keep the state machine clear, "
                "return predictable errors, verify the happy path manually, and leave "
                "room to swap this tiny model for a real checkpoint later."
            ),
        ]

    def complete(
        self,
        prompt: str = "",
        max_new_tokens: int = 160,
        temperature: float = 0.8,
        messages: list[dict[str, Any]] | None = None,
    ) -> str:
        if messages is not None:
            prompt = prompt_from_messages(messages)
        prompt = prompt.strip()
        topic = extract_topic(prompt)
        index = self._template_index(prompt, temperature)
        text = self.templates[index].format(topic=topic)

        if prompt:
            text += f" Prompt summary: {compact(prompt, 220)}"

        words = text.split()
        max_words = max(12, min(max_new_tokens, 400))
        return " ".join(words[:max_words])

    def iter_chunks(
        self,
        prompt: str = "",
        max_new_tokens: int = 160,
        temperature: float = 0.8,
        messages: list[dict[str, Any]] | None = None,
        delay_seconds: float = 0.04,
    ):
        words = self.complete(prompt, max_new_tokens, temperature, messages).split()
        for word in words:
            yield f"{word} "
            if delay_seconds > 0:
                time.sleep(delay_seconds)

    def _template_index(self, prompt: str, temperature: float) -> int:
        token_ids = encode_prompt(prompt)
        with torch.no_grad():
            pooled = self.embedding(token_ids).mean(dim=0)
            logits = self.scorer(pooled)
            if temperature <= 0:
                return int(torch.argmax(logits).item())
            probabilities = torch.softmax(logits / max(temperature, 0.1), dim=0)
            return int(torch.multinomial(probabilities, 1).item())


class QwenVllmLlm:
    """Qwen3-VL FP8 backend using vLLM.

    The FP8 checkpoint is intended for vLLM/SGLang deployment, so this wrapper
    keeps the existing lightweight HTTP API while using vLLM for generation.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL_NAME,
        max_model_len: int | None = None,
    ) -> None:
        try:
            from qwen_vl_utils import process_vision_info
            from transformers import AutoProcessor
            from vllm import LLM, SamplingParams
        except ImportError as exc:
            raise RuntimeError(
                "Qwen3-VL FP8 requires vLLM, transformers, and qwen-vl-utils. "
                "Install them with `pip install -r requirements.txt`."
            ) from exc

        os.environ.setdefault("VLLM_WORKER_MULTIPROC_METHOD", "spawn")
        self.backend = "vllm"
        self.model_name = model_name
        self.device_name = "cuda" if torch.cuda.is_available() else "cpu"
        self.processor = AutoProcessor.from_pretrained(model_name, trust_remote_code=True)
        self._process_vision_info = process_vision_info
        self._sampling_params_cls = SamplingParams
        self._lock = threading.Lock()

        tensor_parallel_size = int(
            os.environ.get("AISTAR_AI_TENSOR_PARALLEL_SIZE", str(max(torch.cuda.device_count(), 1)))
        )
        gpu_memory_utilization = float(os.environ.get("AISTAR_AI_GPU_MEMORY_UTILIZATION", "0.70"))
        if max_model_len is None:
            max_model_len = int(os.environ.get("AISTAR_AI_MAX_MODEL_LEN", str(DEFAULT_MAX_MODEL_LEN)))
        enforce_eager = env_flag("AISTAR_AI_ENFORCE_EAGER", default=False)
        self.max_model_len = max_model_len

        self.llm = LLM(
            model=model_name,
            trust_remote_code=True,
            gpu_memory_utilization=gpu_memory_utilization,
            max_model_len=max_model_len,
            tensor_parallel_size=tensor_parallel_size,
            enforce_eager=enforce_eager,
        )

    def complete(
        self,
        prompt: str = "",
        max_new_tokens: int = 160,
        temperature: float = 0.8,
        messages: list[dict[str, Any]] | None = None,
    ) -> str:
        request_messages = messages if messages is not None else messages_from_prompt(prompt)
        llm_input = self._prepare_input(request_messages)
        sampling_params = self._sampling_params_cls(
            temperature=max(temperature, 0.0),
            max_tokens=max_new_tokens,
            top_k=-1,
            stop_token_ids=[],
        )

        with self._lock:
            outputs = self.llm.generate([llm_input], sampling_params=sampling_params)
        if not outputs or not outputs[0].outputs:
            return ""
        return outputs[0].outputs[0].text

    def iter_chunks(
        self,
        prompt: str = "",
        max_new_tokens: int = 160,
        temperature: float = 0.8,
        messages: list[dict[str, Any]] | None = None,
        delay_seconds: float = 0.0,
    ):
        text = self.complete(prompt, max_new_tokens, temperature, messages)
        for chunk in chunk_text(text):
            yield chunk
            if delay_seconds > 0:
                time.sleep(delay_seconds)

    def _prepare_input(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        text = self.processor.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        llm_input: dict[str, Any] = {"prompt": text}
        if not has_vision_content(messages):
            return llm_input

        image_inputs, video_inputs, video_kwargs = self._process_vision_info(
            messages,
            image_patch_size=self.processor.image_processor.patch_size,
            return_video_kwargs=True,
            return_video_metadata=True,
        )
        multi_modal_data = {}
        if image_inputs is not None:
            multi_modal_data["image"] = image_inputs
        if video_inputs is not None:
            multi_modal_data["video"] = video_inputs
        if multi_modal_data:
            llm_input["multi_modal_data"] = multi_modal_data
        if video_kwargs:
            llm_input["mm_processor_kwargs"] = video_kwargs
        return llm_input


def create_llm() -> TinyTorchLlm | QwenVllmLlm:
    backend = DEFAULT_BACKEND.strip().lower()
    if backend == "tiny":
        return TinyTorchLlm()
    if backend == "vllm":
        return QwenVllmLlm(DEFAULT_MODEL_NAME)
    raise ValueError("AISTAR_AI_BACKEND must be either 'vllm' or 'tiny'")


def env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def messages_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    messages = payload.get("messages")
    if isinstance(messages, list):
        normalized = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role", "user"))
            normalized.append({"role": role, "content": normalize_content(message.get("content", ""))})
        if normalized:
            return normalized

    prompt = payload.get("prompt")
    if not isinstance(prompt, str):
        prompt = payload.get("userMessage", "")
    return messages_from_prompt(str(prompt))


def messages_from_prompt(prompt: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": [{"type": "text", "text": prompt}]}]


def normalize_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return [{"type": "text", "text": str(content)}]

    normalized = []
    for part in content:
        if isinstance(part, str):
            normalized.append({"type": "text", "text": part})
            continue
        if not isinstance(part, dict):
            normalized.append({"type": "text", "text": str(part)})
            continue

        part_type = str(part.get("type", "text"))
        if part_type == "image_url":
            image_url = part.get("image_url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if url:
                normalized.append({"type": "image", "image": url})
            continue
        if part_type == "image":
            image = part.get("image", part.get("url"))
            if image:
                normalized.append(copy_media_part(part, "image", image))
            continue
        if part_type in {"video", "video_url"}:
            video = part.get("video", part.get("url", part.get("video_url")))
            if isinstance(video, dict):
                video = video.get("url")
            if video:
                normalized.append(copy_media_part(part, "video", video))
            continue
        if part_type == "text":
            normalized.append({"type": "text", "text": str(part.get("text", ""))})
            continue

        normalized.append({"type": "text", "text": str(part.get("text", part))})

    return normalized or [{"type": "text", "text": ""}]


def copy_media_part(part: dict[str, Any], media_type: str, value: Any) -> dict[str, Any]:
    copied = {"type": media_type, media_type: value}
    for key in ("min_pixels", "max_pixels", "fps", "resized_height", "resized_width"):
        if key in part:
            copied[key] = part[key]
    return copied


def has_vision_content(messages: list[dict[str, Any]]) -> bool:
    for message in messages:
        content = message.get("content", [])
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in {"image", "video"}:
                    return True
    return False


def prompt_from_messages(messages: list[dict[str, Any]]) -> str:
    lines = []
    for message in messages:
        role = str(message.get("role", "user"))
        parts = []
        content = message.get("content", [])
        if not isinstance(content, list):
            content = normalize_content(content)
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                parts.append(str(part.get("text", "")))
            elif part.get("type") in {"image", "video"}:
                parts.append(f"[{part.get('type')}]")
        lines.append(f"{role}: {' '.join(parts).strip()}")
    return "\n".join(lines)


def chunk_text(text: str, chunk_size: int = 24):
    if not text:
        return
    for index in range(0, len(text), chunk_size):
        yield text[index : index + chunk_size]


def encode_prompt(prompt: str) -> torch.Tensor:
    values = [ord(ch) % 256 for ch in prompt[-512:]]
    if not values:
        values = [0]
    return torch.tensor(values, dtype=torch.long)


def compact(text: str, limit: int) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def extract_topic(prompt: str) -> str:
    cleaned = compact(prompt, 120)
    if not cleaned:
        return "local development"

    words = re.findall(r"[A-Za-z0-9_./:-]+|[가-힣]+", cleaned)
    if not words:
        return cleaned
    return " ".join(words[:8])
