from __future__ import annotations

import re
import time

import torch
from torch import nn


DEFAULT_MODEL_NAME = "tiny-torch-dev-llm"


class TinyTorchLlm(nn.Module):
    """Small prompt-conditioned model for local development.

    This is intentionally lightweight. It exists to exercise local AI server
    startup, streaming, cancellation, and backend integration before replacing
    it with a real checkpoint.
    """

    def __init__(self) -> None:
        super().__init__()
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

    def complete(self, prompt: str, max_new_tokens: int = 160, temperature: float = 0.8) -> str:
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
        prompt: str,
        max_new_tokens: int = 160,
        temperature: float = 0.8,
        delay_seconds: float = 0.04,
    ):
        words = self.complete(prompt, max_new_tokens, temperature).split()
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
