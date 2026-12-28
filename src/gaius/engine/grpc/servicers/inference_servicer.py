"""KServe Open Inference Protocol (OIP) servicer implementation.

This module implements the GRPCInferenceService as defined by KServe OIP v2.
It provides standard inference endpoints that are compatible with any OIP client.

Reference:
- https://github.com/kserve/open-inference-protocol
- https://kserve.github.io/website/latest/modelserving/v1beta1/torchserve/
"""

import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

import grpc
from grpc import aio

from ...generated import (
    # Request/Response types
    ServerLiveRequest,
    ServerLiveResponse,
    ServerReadyRequest,
    ServerReadyResponse,
    ModelReadyRequest,
    ModelReadyResponse,
    ServerMetadataRequest,
    ServerMetadataResponse,
    ModelMetadataRequest,
    ModelMetadataResponse,
    ModelInferRequest,
    ModelInferResponse,
    InferTensorContents,
    # Servicer base class
    GRPCInferenceServiceServicer,
)
from gaius.core.budgets import REASONING_MAX_TOKENS

_BRACKET_TOOL = re.compile(r"\[tool_call:\s*([A-Za-z0-9_.:-]+)\]")

if TYPE_CHECKING:
    from ..server import ServiceRegistry

logger = logging.getLogger(__name__)


def _bytes_input(tensor) -> str:
    if tensor.contents.bytes_contents:
        return tensor.contents.bytes_contents[0].decode("utf-8")
    return ""


def openai_tools(raw: str) -> list[dict[str, Any]]:
    """OpenAI tools[] from either that array or Foundry's Tool JSON.

    Foundry's OIP client marshals ``{Name, Description, InputSchema}``.
    Engine/Complete sends ``{type: function, function: {...}}``. Both become
    the tools[] vLLM's parser accepts.
    """
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError(
            "tools_json must be a non-empty tools array.\n"
            "  Guru: #GR.00000011.TOOLSJSON"
        )
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        function = item.get("function") if item.get("type") == "function" else None
        if isinstance(function, dict) and function.get("name"):
            out.append(item)
            continue
        name = str(item.get("Name") or item.get("name") or "").strip()
        if not name:
            continue
        schema = item.get("InputSchema") or item.get("parameters") or item.get("input_schema") or {}
        if isinstance(schema, str):
            schema = json.loads(schema) if schema else {}
        if not isinstance(schema, dict):
            schema = {}
        out.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": str(item.get("Description") or item.get("description") or ""),
                    "parameters": schema,
                },
            }
        )
    if not out:
        raise ValueError(
            "tools_json did not contain a callable tool.\n"
            "  Guru: #GR.00000011.TOOLSJSON"
        )
    return out


def tool_calls_wire(calls: list[dict[str, Any]]) -> str:
    """Foundry reads ``[{id, name, arguments}]`` with arguments as an object."""
    rendered = []
    for call in calls:
        name = str(call.get("name") or "").strip()
        if not name:
            continue
        raw = call.get("arguments_json", call.get("arguments", "{}"))
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                parsed = {}
        else:
            parsed = raw
        if not isinstance(parsed, (dict, list)):
            parsed = {}
        rendered.append(
            {
                "id": str(call.get("id") or ""),
                "name": name,
                "arguments": parsed,
            }
        )
    return json.dumps(rendered)


def _promote_bracket_calls(content: str) -> tuple[str, list[dict[str, Any]]]:
    """A model that was not given tools[] sometimes writes ``[tool_call: name]``."""
    found = _BRACKET_TOOL.findall(content or "")
    if not found:
        return content, []
    cleaned = _BRACKET_TOOL.sub("", content).strip()
    calls = [
        {"id": "", "name": name, "arguments_json": "{}"}
        for name in found
    ]
    return cleaned, calls

# Server version
SERVER_VERSION = "0.2.0"
SERVER_NAME = "gaius-engine"


class InferenceServicer(GRPCInferenceServiceServicer):
    """KServe OIP GRPCInferenceService implementation.

    Implements the standard inference protocol endpoints:
    - ServerLive: Is the server alive?
    - ServerReady: Is the server ready to accept inference requests?
    - ModelReady: Is a specific model ready?
    - ServerMetadata: Get server information
    - ModelMetadata: Get model information
    - ModelInfer: Perform inference

    The servicer delegates actual inference to the backend router,
    which manages optillm and vLLM endpoints.
    """

    def __init__(self, services: "ServiceRegistry"):
        self._services = services

    async def ServerLive(
        self,
        request: ServerLiveRequest,
        context: aio.ServicerContext,
    ) -> ServerLiveResponse:
        """Check if the server is live (able to respond).

        This is the most basic health check - just confirms the server
        is running and can respond to requests.
        """
        return ServerLiveResponse(live=True)

    async def ServerReady(
        self,
        request: ServerReadyRequest,
        context: aio.ServicerContext,
    ) -> ServerReadyResponse:
        """Check if the server is ready for inference.

        Returns ready=True if at least one backend is available.
        """
        ready = False

        # Check if backend router is available
        if self._services.backend_router:
            status = self._services.backend_router.get_status()
            # Ready if any backend is healthy
            ready = any(
                b.get("healthy", False)
                for b in status.get("backends", {}).values()
            )
        else:
            # No backend router yet - server not ready
            ready = False

        return ServerReadyResponse(ready=ready)

    async def ModelReady(
        self,
        request: ModelReadyRequest,
        context: aio.ServicerContext,
    ) -> ModelReadyResponse:
        """Check if a specific model is ready for inference.

        Args:
            request: Contains model_name to check

        Returns:
            ModelReadyResponse with ready status
        """
        model_name = request.name
        ready = False

        if self._services.backend_router:
            status = self._services.backend_router.get_status()

            # Check if model is available via any backend
            for backend_name, backend_status in status.get("backends", {}).items():
                if backend_status.get("healthy", False):
                    # Check if this backend serves this model/agent
                    if model_name in backend_status.get("models", []):
                        ready = True
                        break
                    # Also check agent aliases
                    if model_name in backend_status.get("agents", []):
                        ready = True
                        break

            # Check configured agents
            if self._services.config and not ready:
                agents = self._services.config.agents
                if model_name in agents:
                    # Agent is configured, check if backend is healthy
                    agent = agents[model_name]
                    backend = status.get("backends", {}).get(agent.backend, {})
                    ready = backend.get("healthy", False)

        return ModelReadyResponse(ready=ready)

    async def ServerMetadata(
        self,
        request: ServerMetadataRequest,
        context: aio.ServicerContext,
    ) -> ServerMetadataResponse:
        """Get server metadata.

        Returns server name, version, and available extensions.
        """
        extensions = []

        # Add extensions based on available services
        if self._services.backend_router:
            extensions.append("inference")
        if self._services.get_health_metrics:
            extensions.append("health_streaming")
        if self._services.get_evolution_status:
            extensions.append("evolution")

        return ServerMetadataResponse(
            name=SERVER_NAME,
            version=SERVER_VERSION,
            extensions=extensions,
        )

    async def ModelMetadata(
        self,
        request: ModelMetadataRequest,
        context: aio.ServicerContext,
    ) -> ModelMetadataResponse:
        """Get metadata for a specific model.

        Args:
            request: Contains model_name

        Returns:
            ModelMetadataResponse with model information
        """
        model_name = request.name

        # Default response for unknown model
        response = ModelMetadataResponse(
            name=model_name,
            versions=[],
            platform="unknown",
            inputs=[],
            outputs=[],
        )

        if self._services.config:
            agents = self._services.config.agents

            if model_name in agents:
                agent = agents[model_name]
                response = ModelMetadataResponse(
                    name=model_name,
                    versions=["v1"],
                    platform=agent.backend,
                    inputs=[],  # LLM: text input
                    outputs=[],  # LLM: text output
                )

        return response

    async def ModelInfer(
        self,
        request: ModelInferRequest,
        context: aio.ServicerContext,
    ) -> ModelInferResponse:
        """Perform inference using a model.

        This is the main inference endpoint. It extracts the prompt from
        the request inputs, routes to the appropriate backend, and
        returns the result.

        OIP expects tensor inputs/outputs, but for LLMs we use:
        - Input: "prompt" tensor with string data
        - Output: "completion" tensor with string data

        Args:
            request: ModelInferRequest with model_name and inputs

        Returns:
            ModelInferResponse with inference results
        """
        start_time = time.time()
        model_name = request.model_name

        # Check if backend router is available
        if not self._services.backend_router:
            context.set_code(grpc.StatusCode.UNAVAILABLE)
            context.set_details("Backend router not initialized")
            return ModelInferResponse(model_name=model_name, id=request.id)

        # Extract prompt from inputs
        prompt = ""
        system_prompt = ""
        tools_json = ""
        messages_json = ""
        max_tokens = REASONING_MAX_TOKENS
        temperature = 0.7

        for input_tensor in request.inputs:
            text = _bytes_input(input_tensor)
            if input_tensor.name == "prompt":
                prompt = text
            elif input_tensor.name == "system_prompt":
                system_prompt = text
            elif input_tensor.name == "tools_json":
                tools_json = text
            elif input_tensor.name == "messages_json":
                messages_json = text

        # Extract parameters
        for key, value in request.parameters.items():
            if key == "max_tokens":
                max_tokens = int(value.int64_param)
            elif key == "temperature":
                temperature = float(value.double_param)

        if not prompt and not messages_json:
            context.set_code(grpc.StatusCode.INVALID_ARGUMENT)
            context.set_details("No prompt provided in inputs")
            return ModelInferResponse(model_name=model_name, id=request.id)

        extra_body = None
        if tools_json.strip():
            try:
                extra_body = {"tools": openai_tools(tools_json), "tool_choice": "auto"}
            except (ValueError, json.JSONDecodeError) as exc:
                context.set_code(grpc.StatusCode.INVALID_ARGUMENT)
                context.set_details(str(exc))
                return ModelInferResponse(model_name=model_name, id=request.id)
        messages = None
        if messages_json.strip():
            from .zndx_engine_servicer import parse_messages_json

            try:
                messages = parse_messages_json(messages_json)
            except ValueError as exc:
                context.set_code(grpc.StatusCode.INVALID_ARGUMENT)
                context.set_details(str(exc))
                return ModelInferResponse(model_name=model_name, id=request.id)

        try:
            # Perform inference via backend router
            result = await self._services.backend_router.complete(
                prompt=prompt,
                agent_alias=model_name,
                system_prompt=system_prompt or None,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                extra_body=extra_body,
            )

            # Build response
            latency_ms = (time.time() - start_time) * 1000
            content = result.content or ""
            calls = list(getattr(result, "tool_calls", None) or [])
            if not calls:
                content, calls = _promote_bracket_calls(content)
            if calls:
                from gaius.engine.backends.vllm_controller import parse_qwen_tool_call_markup

                content, _parsed = parse_qwen_tool_call_markup(content)

            # Create output tensor with completion
            output_contents = InferTensorContents(
                bytes_contents=[content.encode("utf-8")]
            )

            response = ModelInferResponse(
                model_name=model_name,
                model_version="v1",
                id=request.id,
            )

            # Add output tensor
            output = response.outputs.add()
            output.name = "completion"
            output.datatype = "BYTES"
            output.shape.extend([1])
            output.contents.CopyFrom(output_contents)

            # Add metadata as parameters
            response.parameters["tokens_used"].int64_param = result.output_tokens
            response.parameters["latency_ms"].double_param = latency_ms
            response.parameters["backend"].string_param = result.backend
            response.parameters["model"].string_param = result.model
            finish = getattr(result, "finish_reason", "") or ""
            if calls:
                response.parameters["tool_calls"].string_param = tool_calls_wire(calls)
                finish = finish or "tool_calls"
            if finish:
                response.parameters["finish_reason"].string_param = finish

            logger.debug(
                f"ModelInfer: {model_name} completed in {latency_ms:.1f}ms "
                f"({result.output_tokens} tokens)"
            )

            return response

        except Exception as e:
            logger.error(f"ModelInfer error: {e}")
            context.set_code(grpc.StatusCode.INTERNAL)
            context.set_details(str(e))
            return ModelInferResponse(model_name=model_name, id=request.id)

    async def ModelStreamInfer(self, request_iterator, context: aio.ServicerContext):
        """One completion as a stream frame.

        Foundry's agent calls this RPC. The frame carries the completion and
        finish_reason so the caller can stop. A missing request is refused.
        """
        request = None
        async for item in request_iterator:
            request = item
            break
        if request is None:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "a stream needs a request",
            )
            return
        response = await self.ModelInfer(request, context)
        if response.outputs and "finish_reason" not in response.parameters:
            response.parameters["finish_reason"].string_param = "stop"
        yield response
