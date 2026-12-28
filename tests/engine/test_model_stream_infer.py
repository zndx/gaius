"""Foundry's agent calls ModelStreamInfer. The frame must be a completion."""

import asyncio
from types import SimpleNamespace

from gaius.engine.generated.open_inference_grpc_pb2 import ModelInferRequest
from gaius.engine.grpc.servicers.inference_servicer import InferenceServicer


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
