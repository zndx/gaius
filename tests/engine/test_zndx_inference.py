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


def test_a_text_request_stays_a_string_message():
    request = inference_pb2.ModelInferRequest(model_name="thinking")
    prompt = request.inputs.add()
    prompt.name = "prompt"
    prompt.contents.bytes_contents.append(b"hello")
    messages = messages_for_infer(request)
    assert messages == [{"role": "user", "content": "hello"}]
