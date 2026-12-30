"""zndx.inference.v1.Inference on the same server as zndx.engine.v1.Engine.

Signals is the only federation caller. This class is the one signals-protocol
implementation. It does not dial the laptop and it does not publish the vLLM
URL. The KServe registration stays until in-process callers move.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timezone
from typing import Any

import grpc
from grpc import aio

from gaius.engine.capabilities import operating_profile
from gaius.engine.embeddings.clipstral import EMBEDDING_DIM, FRAMES_PER_CLIP, MODEL_ID
from gaius.engine.inference_trace import record_generation, traceparent_of
from gaius.engine.generated.zndx.inference.v1 import inference_pb2 as ipb
from gaius.engine.generated.zndx.inference.v1 import inference_pb2_grpc as ipb_grpc

_PNG = b"\x89PNG\r\n\x1a\n"
_FRAME_CONTRACT = (
    f"embed input is frames BYTES[{FRAMES_PER_CLIP}], each element one image/png. "
    f"Output is embedding FP32[{EMBEDDING_DIM}]. "
    "A video BYTES[1] completion request is not this contract."
)

_HEALTHY = frozenset({"healthy", "running", "ready"})


def hosted_capability(services: Any, name: str) -> tuple[str, dict[str, Any]] | None:
    """The endpoint that serves model capability ``name``, if one is configured.

    ``instruct`` is not a substitute for ``thinking``. A method capability
    such as ``cot_reasoning`` is not a model and returns None.
    """
    raw = (name or "").strip()
    if not raw:
        return None
    config = getattr(services, "config", None)
    orch = getattr(services, "orchestrator_service", None)
    endpoints = {}
    if orch is not None and hasattr(orch, "get_status"):
        endpoints = (orch.get_status() or {}).get("endpoints") or {}
    agents = getattr(config, "agents", {}) if config is not None else {}
    fallback = None
    for alias, ep in endpoints.items():
        if not isinstance(ep, dict):
            continue
        agent = agents.get(alias)
        caps = list(getattr(agent, "capabilities", []) or []) if agent is not None else []
        model = str(ep.get("model") or "")
        # A caller may name the capability (thinking, embed) or the model id
        # the activity deployed (mistralai/Mistral-Multimodal-Embed-1B).
        if raw != alias and raw not in caps and raw != model:
            continue
        if str(ep.get("status") or "").lower() in _HEALTHY:
            return alias, ep
        fallback = fallback or (alias, ep)
    if fallback is not None:
        return fallback
    # No endpoint carries this name. Operating profiles and embed are the
    # names we understand; anything else is not a model.
    if operating_profile(raw) is None and raw != "embed":
        return None
    return None


def _tensor_bytes(tensor) -> bytes:
    contents = getattr(tensor, "contents", None)
    blobs = getattr(contents, "bytes_contents", None) if contents is not None else None
    if blobs:
        return bytes(blobs[0])
    return b""


def _parameter(request, name: str, default: str = "") -> str:
    params = getattr(request, "parameters", None)
    if not params or name not in params:
        return default
    value = params[name]
    text = getattr(value, "string_param", "") or ""
    return text or default


def _request_io(request) -> tuple[str, int, str]:
    """Prompt text and the clip size. The clip bytes are not returned."""
    prompt = ""
    video_bytes = 0
    for tensor in getattr(request, "inputs", []) or []:
        if tensor.name == "video":
            video_bytes = len(_tensor_bytes(tensor))
        elif tensor.name == "prompt":
            prompt = _tensor_bytes(tensor).decode("utf-8", "replace")
    return prompt, video_bytes, _parameter(request, "content_type", "")


def messages_for_infer(request) -> list[dict[str, Any]]:
    """OpenAI chat messages for one OIP request.

    A ``video`` BYTES input is the clip for the thinking model. It is sent as
    a ``video_url`` data URL next to the prompt. A request with no clip stays
    a plain text user message.
    """
    prompt = ""
    system = ""
    video = b""
    for tensor in getattr(request, "inputs", []) or []:
        if tensor.name == "video":
            video = _tensor_bytes(tensor)
            continue
        text = _tensor_bytes(tensor).decode("utf-8", errors="replace")
        if tensor.name == "prompt":
            prompt = text
        elif tensor.name == "system_prompt":
            system = text
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    if video:
        mime = _parameter(request, "content_type", "video/mp4") or "video/mp4"
        encoded = base64.b64encode(video).decode("ascii")
        parts: list[dict[str, Any]] = [
            {"type": "video_url", "video_url": {"url": f"data:{mime};base64,{encoded}"}},
        ]
        if prompt:
            parts.append({"type": "text", "text": prompt})
        messages.append({"role": "user", "content": parts})
    elif prompt or not messages:
        messages.append({"role": "user", "content": prompt})
    return messages


def _healthy(ep: dict[str, Any] | None) -> bool:
    if not ep:
        return False
    return str(ep.get("status") or "").lower() in _HEALTHY


def serves_clipstral(services: Any, name: str, found: tuple[str, dict[str, Any]]) -> bool:
    """True when this call is the 16-frame embedder, not a completion."""
    alias, ep = found
    asked = (name or "").strip()
    if asked in {"embed", MODEL_ID}:
        return True
    if str(ep.get("model") or "") == MODEL_ID or str(alias).startswith("embed-"):
        return True
    config = getattr(services, "config", None)
    agents = getattr(config, "agents", {}) if config is not None else {}
    agent = agents.get(alias)
    caps = list(getattr(agent, "capabilities", []) or [])
    caps.extend(str(item) for item in (ep.get("capabilities") or []))
    return "embed" in caps


def clipstral_metadata(name: str) -> ipb.ModelMetadataResponse:
    """The only embed contract: sixteen PNG frames, one 1024-float vector."""
    tensor = ipb.ModelMetadataResponse.TensorMetadata
    response = ipb.ModelMetadataResponse(
        name=name,
        versions=["v1"],
        platform="clipstral",
        inputs=[tensor(name="frames", datatype="BYTES", shape=[FRAMES_PER_CLIP])],
        outputs=[tensor(name="embedding", datatype="FP32", shape=[EMBEDDING_DIM])],
    )
    response.properties["encoding"] = "image/png"
    response.properties["frames"] = str(FRAMES_PER_CLIP)
    response.properties["embedding_dim"] = str(EMBEDDING_DIM)
    return response


def generative_metadata(name: str) -> ipb.ModelMetadataResponse:
    tensor = ipb.ModelMetadataResponse.TensorMetadata
    return ipb.ModelMetadataResponse(
        name=name,
        versions=["v1"],
        platform="vllm",
        inputs=[
            tensor(name="prompt", datatype="BYTES", shape=[1]),
            tensor(name="messages", datatype="BYTES", shape=[1]),
            tensor(name="video", datatype="BYTES", shape=[1]),
        ],
        outputs=[tensor(name="completion", datatype="BYTES", shape=[1])],
    )


def frame_blobs(request) -> list[bytes]:
    """PNG payloads from the ``frames`` tensor. Other tensors are not a window."""
    blobs: list[bytes] = []
    for tensor in getattr(request, "inputs", []) or []:
        if getattr(tensor, "name", "") != "frames":
            continue
        contents = getattr(tensor, "contents", None)
        raw = getattr(contents, "bytes_contents", None) if contents is not None else None
        blobs.extend(bytes(item) for item in (raw or []))
    return blobs


def require_png_window(frames: list[bytes]) -> None:
    if len(frames) == FRAMES_PER_CLIP and all(blob.startswith(_PNG) for blob in frames):
        return
    raise _FrameContract(f"{_FRAME_CONTRACT} Got {len(frames)} element(s).")


def embedding_response(
    *,
    capability: str,
    request_id: str,
    model: str,
    vector: list[float],
) -> ipb.ModelInferResponse:
    if len(vector) != EMBEDDING_DIM:
        raise _FrameContract(
            f"embed returned {len(vector)} floats, expected FP32[{EMBEDDING_DIM}]."
        )
    response = ipb.ModelInferResponse(model_name=capability, id=request_id)
    out = response.outputs.add()
    out.name = "embedding"
    out.datatype = "FP32"
    out.shape.append(EMBEDDING_DIM)
    out.contents.fp32_contents.extend(float(item) for item in vector)
    response.parameters["capability"].string_param = capability
    response.parameters["model"].string_param = model
    response.parameters["finish_reason"].string_param = "stop"
    return response


def _bytes_tensor(response: ipb.ModelInferResponse, name: str, text: str) -> None:
    out = response.outputs.add()
    out.name = name
    out.datatype = "BYTES"
    out.shape.append(1)
    out.contents.bytes_contents.append(text.encode("utf-8"))


def _frame(
    *,
    capability: str,
    request_id: str,
    tensor: str,
    text: str,
    model: str = "",
    finish: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    tool_calls: str = "",
) -> ipb.ModelInferResponse:
    response = ipb.ModelInferResponse(model_name=capability, id=request_id)
    _bytes_tensor(response, tensor, text)
    response.parameters["capability"].string_param = capability
    if model:
        response.parameters["model"].string_param = model
    if finish:
        response.parameters["finish_reason"].string_param = finish
    if prompt_tokens:
        response.parameters["prompt_tokens"].int64_param = int(prompt_tokens)
    if completion_tokens:
        response.parameters["tokens_used"].int64_param = int(completion_tokens)
    if tool_calls:
        response.parameters["tool_calls"].string_param = tool_calls
    return response


def _finish(reason: str, *, tools: bool) -> str:
    if reason == "length":
        return "length"
    if reason in {"cancelled", "superseded", "stop"}:
        return reason
    if tools:
        return "stop"
    return "stop"


class ZndxInferenceServicer(ipb_grpc.InferenceServicer):
    """The federation OIP face. vLLM stays a private HTTP call."""

    def __init__(self, services: Any) -> None:
        self._services = services
        self._live = True

    def mark_shutting_down(self) -> None:
        self._live = False

    async def ServerLive(self, request, context):
        return ipb.ServerLiveResponse(live=self._live)

    async def ServerReady(self, request, context):
        orch = getattr(self._services, "orchestrator_service", None)
        ready = False
        if orch is not None and hasattr(orch, "get_status"):
            for ep in ((orch.get_status() or {}).get("endpoints") or {}).values():
                if isinstance(ep, dict) and _healthy(ep):
                    ready = True
                    break
        return ipb.ServerReadyResponse(ready=ready)

    async def ModelReady(self, request, context):
        found = hosted_capability(self._services, request.name)
        return ipb.ModelReadyResponse(ready=bool(found and _healthy(found[1])))

    async def ServerMetadata(self, request, context):
        return ipb.ServerMetadataResponse(
            name="gaius-engine",
            version="zndx.inference.v1",
            extensions=["zndx.engine.v1.Engine", "zndx.inference.v1.Inference"],
        )

    async def ModelMetadata(self, request, context):
        found = hosted_capability(self._services, request.name)
        if found is None or not _healthy(found[1]):
            await context.abort(
                grpc.StatusCode.NOT_FOUND,
                f"capability {request.name or '?'} is not a healthy model endpoint",
            )
        alias, ep = found
        if serves_clipstral(self._services, request.name, (alias, ep)):
            return clipstral_metadata(request.name)
        return generative_metadata(request.name)

    async def ModelInfer(self, request, context):
        name = (request.model_name or "").strip()
        found = hosted_capability(self._services, name)
        if found is None or not _healthy(found[1]):
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"capability {name or '?'} is not ready",
            )
        last = None
        try:
            async for frame in self._generate(request, cancel=None, parent=traceparent_of(context)):
                last = frame
        except _FrameContract as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except _Precondition as exc:
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"capability {exc.capability} is not ready",
            )
        return last

    async def ModelStreamInfer(self, request_iterator, context):
        async for request in request_iterator:
            name = (request.model_name or "").strip()
            found = hosted_capability(self._services, name)
            if found is None or not _healthy(found[1]):
                await context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"capability {name or '?'} is not ready",
                )
            control = ""
            if "control" in request.parameters:
                control = request.parameters["control"].string_param
            if control == "cancel":
                yield _frame(
                    capability=name,
                    request_id=request.id,
                    tensor="completion",
                    text="",
                    finish="cancelled",
                )
                return
            try:
                async for frame in self._generate(
                    request, cancel=None, parent=traceparent_of(context)
                ):
                    yield frame
            except _FrameContract as exc:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            except _Precondition as exc:
                await context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"capability {exc.capability} is not ready",
                )

    async def _generate(self, request, cancel, parent: str = ""):
        started = datetime.now(timezone.utc)
        name = (request.model_name or "").strip()
        prompt, video_bytes, video_mime = _request_io(request)
        model = ""
        finish = ""
        answer = ""
        trace = ""
        usage: dict = {}
        vllm_started: datetime | None = None
        vllm_ended: datetime | None = None
        status = "OK"
        status_message = ""
        max_tokens = (
            int(request.parameters["max_tokens"].int64_param)
            if "max_tokens" in request.parameters
            else 256
        )
        invocation: dict[str, Any] = {"max_tokens": max_tokens}
        try:
            found = hosted_capability(self._services, name)
            if found is None or not _healthy(found[1]):
                status, status_message = "ERROR", "not ready"
                yield _frame(
                    capability=name or "?",
                    request_id=request.id,
                    tensor="progress",
                    text=json.dumps({"phase": "refused", "detail": name or "?"}),
                    finish="stop",
                )
                raise _Precondition(name or "?")
            alias, ep = found
            if serves_clipstral(self._services, name, found):
                frames = frame_blobs(request)
                require_png_window(frames)
                video_bytes = sum(len(blob) for blob in frames)
                video_mime = "image/png"
                model = str(ep.get("model") or MODEL_ID)
                yield _frame(
                    capability=name,
                    request_id=request.id,
                    tensor="progress",
                    text=json.dumps({"phase": "generating", "detail": "frames"}),
                    model=model,
                )
                from gaius.engine.video import embed_frames, endpoint_base_url

                vector = await asyncio.to_thread(
                    embed_frames, frames, base_url=endpoint_base_url(ep)
                )
                finish = "stop"
                yield embedding_response(
                    capability=name,
                    request_id=request.id,
                    model=model,
                    vector=vector,
                )
                return
            profile = operating_profile(name)
            model = str(ep.get("model") or "")
            invocation["temperature"] = 0.2
            if profile is not None:
                invocation["reasoning_effort"] = profile.reasoning_effort
                invocation["enable_thinking"] = bool(profile.thinking)
            yield _frame(
                capability=name,
                request_id=request.id,
                tensor="progress",
                text=json.dumps({"phase": "generating", "detail": name}),
                model=model,
            )
            vllm = getattr(getattr(self._services, "backend_router", None), "vllm", None)
            if vllm is None or not hasattr(vllm, "iter_pieces"):
                finish = "stop"
                yield _frame(
                    capability=name,
                    request_id=request.id,
                    tensor="completion",
                    text="",
                    model=model,
                    finish="stop",
                )
                return
            from gaius.engine.backends.vllm_controller import VLLMRequest

            req = VLLMRequest(
                messages=messages_for_infer(request),
                agent_alias=alias,
                model=model,
                temperature=0.2,
                max_tokens=max_tokens,
                enable_thinking=bool(profile and profile.thinking),
                reasoning_effort=(profile.reasoning_effort if profile else "xhigh"),
                preserve_thinking=bool(profile and profile.thinking),
            )
            content: list[str] = []
            reasoning: list[str] = []
            vllm_started = datetime.now(timezone.utc)
            try:
                async for ev in vllm.iter_pieces(req, cancel):
                    if cancel is not None and cancel.is_set():
                        finish = "cancelled"
                        break
                    kind = ev.get("kind")
                    if kind == "error":
                        raise _Precondition(name)
                    if kind == "text":
                        content.append(ev["text"])
                        yield _frame(
                            capability=name,
                            request_id=request.id,
                            tensor="text_delta",
                            text=ev["text"],
                            model=model,
                        )
                    elif kind == "reasoning":
                        reasoning.append(ev["text"])
                        yield _frame(
                            capability=name,
                            request_id=request.id,
                            tensor="reasoning_delta",
                            text=ev["text"],
                            model=model,
                        )
                    elif kind == "model":
                        model = ev.get("model") or model
                    elif kind == "usage":
                        usage = ev.get("usage") or {}
                    elif kind == "finish":
                        finish = ev.get("reason") or finish
            except _Precondition:
                raise
            except Exception:
                answer = "".join(content)
                yield _frame(
                    capability=name,
                    request_id=request.id,
                    tensor="completion",
                    text=answer,
                    model=model,
                    finish="stop",
                )
                raise
            finally:
                vllm_ended = datetime.now(timezone.utc)
            if cancel is not None and cancel.is_set() and finish != "cancelled":
                finish = "cancelled"
            answer = "".join(content)
            trace = "".join(reasoning)
            final = ipb.ModelInferResponse(model_name=name, id=request.id)
            if answer:
                _bytes_tensor(final, "completion", answer)
            if trace:
                _bytes_tensor(final, "reasoning_content", trace)
            if not answer and not trace:
                _bytes_tensor(final, "completion", "")
            final.parameters["capability"].string_param = name
            final.parameters["model"].string_param = model
            final.parameters["finish_reason"].string_param = _finish(finish, tools=False)
            if usage.get("prompt_tokens"):
                final.parameters["prompt_tokens"].int64_param = int(usage["prompt_tokens"])
            if usage.get("completion_tokens"):
                final.parameters["tokens_used"].int64_param = int(usage["completion_tokens"])
            yield final
        except Exception as exc:
            if status == "OK":
                status = "ERROR"
                status_message = type(exc).__name__
            raise
        finally:
            record_generation(
                parent_header=parent,
                capability=name,
                model=model,
                prompt=prompt,
                video_bytes=video_bytes,
                video_mime=video_mime,
                completion=answer,
                reasoning=trace,
                finish=finish,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                invocation=invocation,
                started=started,
                vllm_started=vllm_started,
                vllm_ended=vllm_ended,
                ended=datetime.now(timezone.utc),
                status=status,
                status_message=status_message,
            )


class _Precondition(Exception):
    def __init__(self, capability: str) -> None:
        super().__init__(capability)
        self.capability = capability


class _FrameContract(Exception):
    """The embed call did not carry sixteen PNG frames."""
