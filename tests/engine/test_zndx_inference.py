"""zndx.inference.v1 names a capability, and only a healthy model endpoint is ready."""

from types import SimpleNamespace

from gaius.engine.generated.zndx.inference.v1 import inference_pb2
from gaius.engine.grpc.servicers.zndx_inference_servicer import hosted_capability, messages_for_infer


def test_instruct_is_ready_only_on_the_endpoint_that_lists_it():
    services = SimpleNamespace(
        config=SimpleNamespace(
            agents={
                "thinking": SimpleNamespace(capabilities=["thinking", "instruct"]),
            }
        ),
        orchestrator_service=SimpleNamespace(
            get_status=lambda: {
                "endpoints": {
                    "thinking": {"status": "healthy", "model": "Qwen/Qwen3.8-27B"},
                }
            }
        ),
    )
    assert hosted_capability(services, "instruct")[0] == "thinking"
    assert hosted_capability(services, "thinking")[0] == "thinking"
    assert hosted_capability(services, "cot_reasoning") is None
    assert hosted_capability(services, "no-such") is None


def test_embed_is_ready_on_the_replica_that_lists_it():
    services = SimpleNamespace(
        config=SimpleNamespace(
            agents={
                "embed-5": SimpleNamespace(capabilities=["embed"]),
                "embed-4": SimpleNamespace(capabilities=["embed"]),
            }
        ),
        orchestrator_service=SimpleNamespace(
            get_status=lambda: {
                "endpoints": {
                    "embed-5": {"status": "healthy", "model": "mistralai/Mistral-Multimodal-Embed-1B"},
                    "embed-4": {"status": "starting", "model": "mistralai/Mistral-Multimodal-Embed-1B"},
                }
            }
        ),
    )
    assert hosted_capability(services, "embed")[0] == "embed-5"
    assert hosted_capability(services, "mistralai/Mistral-Multimodal-Embed-1B")[0] == "embed-5"


def test_a_starting_endpoint_is_not_the_hosted_ready_one():
    services = SimpleNamespace(
        config=SimpleNamespace(agents={"thinking": SimpleNamespace(capabilities=["thinking"])}),
        orchestrator_service=SimpleNamespace(
            get_status=lambda: {"endpoints": {"thinking": {"status": "starting", "model": "Qwen/Qwen3.8-27B"}}}
        ),
    )
    alias, ep = hosted_capability(services, "thinking")
    assert alias == "thinking"
    assert ep["status"] == "starting"


def test_a_video_tensor_becomes_a_data_url_beside_the_prompt():
    request = inference_pb2.ModelInferRequest(model_name="thinking")
    prompt = request.inputs.add()
    prompt.name = "prompt"
    prompt.datatype = "BYTES"
    prompt.contents.bytes_contents.append(b"what happens?")
    video = request.inputs.add()
    video.name = "video"
    video.datatype = "BYTES"
    video.contents.bytes_contents.append(b"\x00\x01clip")
    request.parameters["content_type"].string_param = "video/mp4"
    messages = messages_for_infer(request)
    assert messages[0]["role"] == "user"
    parts = messages[0]["content"]
    assert parts[0]["type"] == "video_url"
    assert parts[0]["video_url"]["url"].startswith("data:video/mp4;base64,")
    assert parts[1] == {"type": "text", "text": "what happens?"}


def test_embed_metadata_advertises_sixteen_png_frames_and_a_1024_vector():
    from gaius.engine.grpc.servicers.zndx_inference_servicer import clipstral_metadata

    for name in ("embed", "mistralai/Mistral-Multimodal-Embed-1B"):
        response = clipstral_metadata(name)
        assert response.platform == "clipstral"
        assert [(item.name, item.datatype, list(item.shape)) for item in response.inputs] == [
            ("frames", "BYTES", [16])
        ]
        assert [(item.name, item.datatype, list(item.shape)) for item in response.outputs] == [
            ("embedding", "FP32", [1024])
        ]
        assert response.properties["encoding"] == "image/png"
        assert response.properties["frames"] == "16"
        assert response.properties["embedding_dim"] == "1024"


def test_thinking_metadata_stays_video_and_completion():
    from gaius.engine.grpc.servicers.zndx_inference_servicer import generative_metadata

    response = generative_metadata("thinking")
    assert [(item.name, item.datatype, list(item.shape)) for item in response.outputs] == [
        ("completion", "BYTES", [1])
    ]
    assert "embedding" not in {item.name for item in response.outputs}
    assert "frames" not in {item.name for item in response.inputs}


def test_sixteen_png_frames_return_an_fp32_vector(monkeypatch):
    import asyncio

    from gaius.engine.grpc.servicers.zndx_inference_servicer import ZndxInferenceServicer
    from gaius.engine.video import embed_frames as real_embed

    seen: list[bytes] = []
    urls: list[str | None] = []

    def _embed(frames, *, base_url=None):
        seen.extend(frames)
        urls.append(base_url)
        return [0.25] * 1024

    monkeypatch.setattr("gaius.engine.video.embed_frames", _embed)
    monkeypatch.setattr(
        "gaius.engine.grpc.servicers.zndx_inference_servicer.record_generation",
        lambda **_kwargs: None,
    )
    del real_embed
    services = SimpleNamespace(
        config=SimpleNamespace(agents={"embed-5": SimpleNamespace(capabilities=["embed"])}),
        orchestrator_service=SimpleNamespace(
            get_status=lambda: {
                "endpoints": {
                    "embed-5": {
                        "status": "healthy",
                        "model": "mistralai/Mistral-Multimodal-Embed-1B",
                        "port": 8081,
                    },
                }
            }
        ),
    )
    png = b"\x89PNG\r\n\x1a\nrest"
    request = inference_pb2.ModelInferRequest(model_name="mistralai/Mistral-Multimodal-Embed-1B", id="win")
    tensor = request.inputs.add()
    tensor.name = "frames"
    tensor.datatype = "BYTES"
    tensor.shape.append(16)
    for _ in range(16):
        tensor.contents.bytes_contents.append(png)

    async def _run():
        frames = []
        async for frame in ZndxInferenceServicer(services)._generate(request, None):
            frames.append(frame)
        return frames

    frames = asyncio.run(_run())
    final = frames[-1]
    assert final.outputs[0].name == "embedding"
    assert final.outputs[0].datatype == "FP32"
    assert list(final.outputs[0].shape) == [1024]
    assert len(final.outputs[0].contents.fp32_contents) == 1024
    assert len(seen) == 16
    assert urls == ["http://127.0.0.1:8081/v1"]
    assert all(blob.startswith(b"\x89PNG") for blob in seen)


def test_a_video_blob_is_not_an_embed_window(monkeypatch):
    import asyncio

    from gaius.engine.grpc.servicers.zndx_inference_servicer import (
        ZndxInferenceServicer,
        _FrameContract,
    )

    monkeypatch.setattr(
        "gaius.engine.grpc.servicers.zndx_inference_servicer.record_generation",
        lambda **_kwargs: None,
    )

    services = SimpleNamespace(
        config=SimpleNamespace(agents={"embed-5": SimpleNamespace(capabilities=["embed"])}),
        orchestrator_service=SimpleNamespace(
            get_status=lambda: {
                "endpoints": {
                    "embed-5": {"status": "healthy", "model": "mistralai/Mistral-Multimodal-Embed-1B"},
                }
            }
        ),
    )
    request = inference_pb2.ModelInferRequest(model_name="embed")
    video = request.inputs.add()
    video.name = "video"
    video.datatype = "BYTES"
    video.shape.append(1)
    video.contents.bytes_contents.append(b"\x00\x00\x00\x18ftypmp42")

    async def _run():
        async for _frame in ZndxInferenceServicer(services)._generate(request, None):
            pass

    try:
        asyncio.run(_run())
    except _FrameContract as exc:
        assert "BYTES[16]" in str(exc)
        assert "FP32[1024]" in str(exc)
    else:
        raise AssertionError("a video completion tensor was accepted as a window")


def test_engine_registers_the_orchestrator_singleton():
    import inspect

    from gaius.engine.server import GaiusEngine

    source = inspect.getsource(GaiusEngine._init_orchestrator)
    assert "set_orchestrator_service(self._orchestrator_service)" in source


def test_a_text_request_stays_a_string_message():
    request = inference_pb2.ModelInferRequest(model_name="thinking")
    prompt = request.inputs.add()
    prompt.name = "prompt"
    prompt.contents.bytes_contents.append(b"hello")
    messages = messages_for_infer(request)
    assert messages == [{"role": "user", "content": "hello"}]
