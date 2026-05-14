from __future__ import annotations

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CUDA_VISIBLE_DEVICES = "1"
DEFAULT_MAX_MODEL_LEN = 8192
DEFAULT_REMOTE_MODEL_NAME = "Qwen/Qwen3-VL-8B-Instruct-FP8"
DEFAULT_LOCAL_MODEL_DIR = PROJECT_ROOT / "models" / "Qwen3-VL-8B-Instruct-FP8"


def default_model_name() -> str:
    configured_model = os.environ.get("AISTAR_AI_MODEL")
    if configured_model:
        return configured_model
    if DEFAULT_LOCAL_MODEL_DIR.exists():
        return str(DEFAULT_LOCAL_MODEL_DIR)
    return DEFAULT_REMOTE_MODEL_NAME


def configure_cuda_visible_devices() -> str:
    """Default local runs to physical GPU 1 unless the caller overrides it."""
    if "CUDA_VISIBLE_DEVICES" not in os.environ:
        os.environ["CUDA_VISIBLE_DEVICES"] = os.environ.get(
            "AISTAR_AI_CUDA_VISIBLE_DEVICES",
            DEFAULT_CUDA_VISIBLE_DEVICES,
        )
    return os.environ["CUDA_VISIBLE_DEVICES"]
