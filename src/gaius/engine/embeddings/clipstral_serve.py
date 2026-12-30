#!/usr/bin/env python3
"""One-card server for mistralai/Mistral-Multimodal-Embed-1B.

vLLM 0.35 has no ``mistral_contrastive`` architecture. The engine starts
this process instead of ``vllm serve`` for an embed replica. It answers
the same HTTP the engine already uses: ``GET /v1/models`` and
``POST /v1/embeddings``.

Run it with the vLLM 0.35 interpreter. That tree has the transformers
build that loads this checkpoint. The engine venv does not.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModel, AutoTokenizer

MODEL_DIM = 1024
GURU_LOAD = "#EP.00000008.NOCLIPSTRAL"


def _device_dtype(model: torch.nn.Module) -> tuple[torch.device, torch.dtype]:
    weight = next(model.parameters())
    return weight.device, weight.dtype


def _as_frames(processor: Any, images: list[Image.Image]) -> torch.Tensor:
    """(T, 3, H, W) after the checkpoint's image processor."""
    processed = processor(images)
    pixels = processed["pixel_values"]
    if isinstance(pixels, torch.Tensor):
        if pixels.ndim == 3:
            pixels = pixels.unsqueeze(0)
        return pixels
    frames = list(pixels)
    shapes = {tuple(frame.shape) for frame in frames}
    if len(shapes) != 1:
        raise RuntimeError(
            f"{GURU_LOAD} clip frames resolved to different shapes {sorted(shapes)}. "
            "A window has to be one resolution."
        )
    return torch.stack(frames, dim=0)


def _text_ids(tokenizer: Any, text: str) -> dict[str, torch.Tensor]:
    encoded = tokenizer(text, return_tensors="pt", add_special_tokens=True)
    eos = tokenizer.eos_token_id
    if eos is None:
        raise RuntimeError(f"{GURU_LOAD} tokenizer has no eos token for EOS pooling.")
    row = encoded["input_ids"]
    if int(row[0, -1]) != int(eos):
        extra = torch.tensor([[int(eos)]], dtype=row.dtype)
        encoded["input_ids"] = torch.cat([row, extra], dim=1)
        if "attention_mask" in encoded:
            mask = encoded["attention_mask"]
            encoded["attention_mask"] = torch.cat(
                [mask, torch.ones((1, 1), dtype=mask.dtype)], dim=1
            )
    return encoded


def _data_url_image(url: str) -> Image.Image:
    marker = "base64,"
    if marker not in url:
        raise RuntimeError(f"{GURU_LOAD} image_url is not a base64 data URL.")
    raw = base64.b64decode(url.split(marker, 1)[1])
    return Image.open(io.BytesIO(raw)).convert("RGB")


def _images_from_body(body: dict[str, Any]) -> list[Image.Image]:
    images: list[Image.Image] = []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, str):
            continue
        for part in content or []:
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            url = (part.get("image_url") or {}).get("url") or ""
            images.append(_data_url_image(url))
    return images


class Clipstral:
    def __init__(self, model_id: str) -> None:
        if not torch.cuda.is_available():
            raise RuntimeError(
                f"{GURU_LOAD} CUDA is not visible. "
                "The engine sets CUDA_VISIBLE_DEVICES to the one card for this replica."
            )
        self.model_id = model_id
        self.tokenizer = AutoTokenizer.from_pretrained(
            model_id, trust_remote_code=True, local_files_only=True
        )
        self.processor = AutoImageProcessor.from_pretrained(
            model_id, trust_remote_code=True, local_files_only=True
        )
        self.model = AutoModel.from_pretrained(
            model_id,
            trust_remote_code=True,
            local_files_only=True,
            dtype=torch.bfloat16,
        )
        self.model.to("cuda").eval()
        self._lock = threading.Lock()

    def embed_text(self, text: str) -> list[float]:
        query = (text or "").strip()
        if not query:
            raise RuntimeError(f"{GURU_LOAD} a text embedding needs text.")
        encoded = _text_ids(self.tokenizer, query)
        device, _ = _device_dtype(self.model)
        input_ids = encoded["input_ids"].to(device)
        mask = encoded.get("attention_mask")
        if mask is not None:
            mask = mask.to(device)
        with self._lock, torch.inference_mode():
            vector = self.model.get_text_features(input_ids, mask)
        return self._vector(vector)

    def embed_images(self, images: list[Image.Image]) -> list[float]:
        if not images:
            raise RuntimeError(f"{GURU_LOAD} a clip embedding needs frames.")
        frames = _as_frames(self.processor, images)
        device, dtype = _device_dtype(self.model)
        frames = frames.to(device=device, dtype=dtype)
        with self._lock, torch.inference_mode():
            if frames.shape[0] == 1:
                vector = self.model.get_image_features([frames[0]])
            else:
                vector = self.model.get_video_features([frames])
        return self._vector(vector)

    def _vector(self, vector: torch.Tensor) -> list[float]:
        flat = vector.detach().float().reshape(-1).cpu().tolist()
        if len(flat) != MODEL_DIM:
            raise RuntimeError(
                f"{GURU_LOAD} embedding has {len(flat)} dims, expected {MODEL_DIM}."
            )
        return [float(item) for item in flat]


def _response(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def make_handler(server: Clipstral) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/v1/models", "/models"):
                _response(
                    self,
                    200,
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": server.model_id,
                                "object": "model",
                                "owned_by": "gaius",
                            }
                        ],
                    },
                )
                return
            if path in ("/health", "/v1/health"):
                _response(self, 200, {"status": "ok"})
                return
            _response(self, 404, {"error": f"unknown path {path}"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path not in ("/v1/embeddings", "/embeddings"):
                _response(self, 404, {"error": f"unknown path {path}"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                images = _images_from_body(body)
                if images:
                    vector = server.embed_images(images)
                else:
                    text = body.get("input")
                    if not isinstance(text, str):
                        raise RuntimeError(
                            f"{GURU_LOAD} POST /v1/embeddings needs input text "
                            "or messages with image_url parts."
                        )
                    vector = server.embed_text(text)
            except Exception as exc:
                sys.stderr.write(f"{GURU_LOAD} embed failed: {exc}\n")
                _response(self, 500, {"error": str(exc)})
                return
            _response(
                self,
                200,
                {
                    "object": "list",
                    "model": server.model_id,
                    "data": [
                        {"object": "embedding", "index": 0, "embedding": vector}
                    ],
                },
            )

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Serve Clipstral on one GPU")
    parser.add_argument("--model", required=True)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        loaded = Clipstral(args.model)
    except Exception as exc:
        sys.stderr.write(f"{GURU_LOAD} failed to load {args.model}: {exc}\n")
        raise SystemExit(1) from exc
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(loaded))
    sys.stderr.write(
        f"clipstral ready model={args.model} host={args.host} port={args.port} dim={MODEL_DIM}\n"
    )
    sys.stderr.flush()
    httpd.serve_forever()


if __name__ == "__main__":
    main()
