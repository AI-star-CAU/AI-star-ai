#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from aistar_ai.runtime import DEFAULT_MAX_MODEL_LEN, configure_cuda_visible_devices, default_model_name


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Locate and smoke-test the AIT local model.",
    )
    parser.add_argument("--model", default=default_model_name())
    parser.add_argument(
        "--backend",
        choices=("vllm", "tiny"),
        default=os.environ.get("AISTAR_AI_BACKEND", "vllm").strip().lower(),
    )
    parser.add_argument("--prompt", default="AIT local model verification")
    parser.add_argument("--max-new-tokens", type=int, default=32)
    parser.add_argument(
        "--max-model-len",
        type=int,
        default=int(os.environ.get("AISTAR_AI_MAX_MODEL_LEN", str(DEFAULT_MAX_MODEL_LEN))),
        help=(
            "Maximum vLLM context length to reserve KV cache for. "
            "Lower this when the GPU cannot fit the model's advertised context."
        ),
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="Only resolve the model path, prefetching a remote model when needed, then exit.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    args.backend = args.backend.strip().lower()
    os.environ["AISTAR_AI_BACKEND"] = args.backend
    os.environ["AISTAR_AI_MODEL"] = args.model
    os.environ["AISTAR_AI_MAX_MODEL_LEN"] = str(args.max_model_len)

    configure_cuda_visible_devices()
    print_runtime(args.model, args.backend, args.max_model_len)

    if args.download_only:
        if args.backend == "tiny":
            print("Tiny backend has no remote checkpoint to download.")
            return
        path = download_snapshot(args.model)
        if Path(args.model).expanduser().exists():
            print(f"Local model path: {path}")
        else:
            print(f"Downloaded snapshot: {path}")
        return

    llm = load_model(args.backend, args.model, args.max_model_len)
    text = llm.complete(
        args.prompt,
        max_new_tokens=args.max_new_tokens,
        temperature=args.temperature,
    ).strip()
    if not text:
        raise SystemExit("Model verification failed: empty response.")

    print("Verification response:")
    print(text)


def print_runtime(model_name: str, backend: str, max_model_len: int) -> None:
    print(f"model={model_name}")
    print(f"backend={backend}")
    print(f"max_model_len={max_model_len}")
    print(f"CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES', '<unset>')}")

    try:
        import torch
    except ImportError:
        print("torch=not installed")
        print("cuda_available=unknown")
        return

    print(f"torch={torch.__version__}")
    print(f"cuda_available={torch.cuda.is_available()}")
    if not torch.cuda.is_available():
        return

    device_count = torch.cuda.device_count()
    print(f"visible_cuda_devices={device_count}")
    for index in range(device_count):
        print(f"cuda:{index}={torch.cuda.get_device_name(index)}")


def download_snapshot(model_name: str) -> str:
    local_path = Path(model_name).expanduser()
    if local_path.exists():
        return str(local_path)

    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "huggingface-hub is required for --download-only. "
            "Install dependencies with `pip install -r requirements.txt`."
        ) from exc

    return snapshot_download(repo_id=model_name)


def load_model(backend: str, model_name: str, max_model_len: int) -> Any:
    if backend == "tiny":
        from aistar_ai.model import TinyTorchLlm

        return TinyTorchLlm()

    from aistar_ai.model import QwenVllmLlm

    return QwenVllmLlm(model_name, max_model_len=max_model_len)


if __name__ == "__main__":
    main()
