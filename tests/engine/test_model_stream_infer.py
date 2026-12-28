"""Foundry's agent calls ModelStreamInfer. The frame must be a completion."""

import asyncio
import json
from types import SimpleNamespace

from gaius.engine.generated.open_inference_grpc_pb2 import ModelInferRequest
from gaius.engine.grpc.servicers.inference_servicer import (
    InferenceServicer,
    openai_tools,
)


class _Router:
    async def complete(self, **_kwargs):
        return SimpleNamespace(
            content="lattice ok",
            output_tokens=2,
            backend="test",
            model="thinking",
        )


class _Context:
    def set_code(self, code):
        self.code = code

    def set_details(self, details):
        self.details = details


def _request() -> ModelInferRequest:
    request = ModelInferRequest(model_name="thinking", id="stream-1")
    tensor = request.inputs.add()
    tensor.name = "prompt"
    tensor.datatype = "BYTES"
    tensor.shape.append(1)
    tensor.contents.bytes_contents.append(b"ping")
    request.parameters["max_tokens"].int64_param = 8
    return request


async def _one(request):
    yield request


def test_stream_yields_the_completion_and_a_stop():
    servicer = InferenceServicer(SimpleNamespace(backend_router=_Router(), config=None))

    async def run():
        frames = []
        async for frame in servicer.ModelStreamInfer(_one(_request()), _Context()):
            frames.append(frame)
        return frames

    frames = asyncio.run(run())
    assert len(frames) == 1
    texts = {out.name: out.contents.bytes_contents[0] for out in frames[0].outputs}
    assert texts["completion"] == b"lattice ok"
    assert frames[0].parameters["finish_reason"].string_param == "stop"


def test_foundry_tool_json_becomes_an_openai_tool():
    tools = openai_tools(
        json.dumps(
            [
                {
                    "Name": "helix_list_projects",
                    "Description": "List projects",
                    "InputSchema": {"type": "object", "properties": {}},
                }
            ]
        )
    )
    assert tools[0]["function"]["name"] == "helix_list_projects"


def test_stream_returns_a_structured_tool_call():
    seen: dict = {}

    class _Tools:
        async def complete(self, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(
                content="Let me check.\n<tool_call>{\"name\":\"helix_list_projects\",\"arguments\":{}}</tool_call>",
                output_tokens=6,
                backend="test",
                model="thinking",
                tool_calls=[
                    {"id": "c1", "name": "helix_list_projects", "arguments_json": "{}"}
                ],
                finish_reason="tool_calls",
                error=None,
                reasoning_content="",
            )

    request = _request()
    tensor = request.inputs.add()
    tensor.name = "tools_json"
    tensor.datatype = "BYTES"
    tensor.shape.append(1)
    tensor.contents.bytes_contents.append(
        b'[{"Name":"helix_list_projects","Description":"List projects","InputSchema":{"type":"object"}}]'
    )
    servicer = InferenceServicer(SimpleNamespace(backend_router=_Tools(), config=None))

    async def run():
        frames = []
        async for frame in servicer.ModelStreamInfer(_one(request), _Context()):
            frames.append(frame)
        return frames

    frames = asyncio.run(run())
    sent = seen["extra_body"]["tools"]
    assert sent[0]["function"]["name"] == "helix_list_projects"
    calls = json.loads(frames[0].parameters["tool_calls"].string_param)
    assert calls[0]["name"] == "helix_list_projects"
    assert calls[0]["arguments"] == {}
    assert b"tool_call" not in frames[0].outputs[0].contents.bytes_contents[0]
    assert b"Let me check." in frames[0].outputs[0].contents.bytes_contents[0]
