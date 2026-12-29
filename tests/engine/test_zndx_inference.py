"""zndx.inference.v1 names a capability, and only a healthy model endpoint is ready."""

from types import SimpleNamespace

from gaius.engine.grpc.servicers.zndx_inference_servicer import hosted_capability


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
