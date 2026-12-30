"""A RUNNING activity can order Gaius to yield thinking and deploy vision."""
import asyncio
from types import SimpleNamespace

from gaius.engine.services.coordination import (
    ModelOrder,
    embed_card_decision,
    model_orders,
)
from gaius.engine.services.orchestrator_service import OrchestratorService


def test_vision_deploy_order_is_tp4_bf16() -> None:
    view = {
        "act-1": {
            "state": "running",
            "postures": {
                "gaius.endpoint.thinking": "yield",
                "gaius.endpoint.vision": "deploy",
                "gaius.vision.model": "thinkingmachines/Inkling-2-Mini",
                "gaius.vision.precision": "bf16",
                "gaius.vision.tensor_parallel": "4",
            },
        }
    }
    assert model_orders(view) == [
        ModelOrder(
            activity_id="act-1",
            stop=("thinking",),
            start="vision",
            model="thinkingmachines/Inkling-2-Mini",
            precision="bf16",
            tensor_parallel=4,
        )
    ]


def test_fp8_order_is_tp2() -> None:
    view = {
        "act-1": {
            "state": "running",
            "postures": {
                "gaius.endpoint.thinking": "yield",
                "gaius.endpoint.vision": "deploy",
                "gaius.vision.precision": "fp8",
                "gaius.vision.tensor_parallel": "2",
            },
        }
    }
    order = model_orders(view)[0]
    assert order.tensor_parallel == 2
    assert order.precision == "fp8"


def test_nvfp4_is_not_an_order() -> None:
    view = {
        "act-1": {
            "state": "running",
            "postures": {
                "gaius.endpoint.vision": "deploy",
                "gaius.vision.precision": "nvfp4",
                "gaius.vision.tensor_parallel": "2",
            },
        }
    }
    assert model_orders(view) == []


def test_apply_model_order_starts_by_alias_and_gpu_ids() -> None:
    calls: list[tuple] = []

    class _Host:
        config = None

        def __init__(self) -> None:
            self._evicted_endpoints: set[str] = set()

        async def stop_endpoint(self, alias: str) -> bool:
            calls.append(("stop", alias))
            return True

        async def start_endpoint(self, alias: str, *, gpu_ids: list[int] | None = None):
            calls.append(("start", alias, tuple(gpu_ids or ())))
            return None

        def _apply_vision_parallel(self, alias: str, tensor_parallel: int) -> None:
            calls.append(("tp", alias, tensor_parallel))

    order = ModelOrder(
        activity_id="act-1",
        stop=("thinking",),
        start="vision",
        model="thinkingmachines/Inkling-2-Mini",
        precision="bf16",
        tensor_parallel=4,
    )
    host = _Host()
    asyncio.run(OrchestratorService._apply_model_order(host, order))
    assert calls == [
        ("stop", "thinking"),
        ("tp", "vision", 4),
        ("start", "vision", (0, 1, 2, 3)),
    ]
    assert host._evicted_endpoints == {"thinking"}


def test_embed_replicas_are_a_count_and_do_not_name_devices() -> None:
    postures = {
        "gaius.endpoint.thinking": "hold-uptime",
        "gaius.endpoint.embed": "deploy",
        "gaius.embed.model": "mistralai/Mistral-Multimodal-Embed-1B",
        "gaius.embed.replicas": "2",
    }
    expected = [
        ModelOrder(
            activity_id="act-embed",
            stop=(),
            start="embed",
            model="mistralai/Mistral-Multimodal-Embed-1B",
            precision="",
            tensor_parallel=1,
            replicas=2,
            gpus=(),
        )
    ]
    assert model_orders({"act-embed": {"state": "running", "postures": postures}}) == expected
    named = dict(postures)
    named["gaius.embed.gpus"] = "4,5"
    assert model_orders({"act-embed": {"state": "running", "postures": named}}) == expected


def test_video_activity_deploys_thinking_beside_two_embedders() -> None:
    view = {
        "act-video": {
            "state": "running",
            "postures": {
                "gaius.endpoint.thinking": "deploy",
                "gaius.endpoint.embed": "deploy",
                "gaius.embed.model": "mistralai/Mistral-Multimodal-Embed-1B",
                "gaius.embed.replicas": "2",
                "gaius.thinking.gpus": "0,1,2,3",
                "gaius.embed.gpus": "4,5",
            },
        }
    }
    assert model_orders(view) == [
        ModelOrder(
            activity_id="act-video",
            stop=(),
            start="embed",
            model="mistralai/Mistral-Multimodal-Embed-1B",
            precision="",
            tensor_parallel=1,
            replicas=2,
            gpus=(),
            start_thinking=True,
        )
    ]


def _occ(gpu: int, workload: str, command: str, memory: int = 8000) -> SimpleNamespace:
    return SimpleNamespace(gpu=gpu, workload=workload, command=command, memory_mib=memory, pid=1000 + gpu)


def test_the_engine_assigns_leftover_cards_and_skips_an_imperative_holder() -> None:
    from gaius.engine.services.coordination import assign_embed_gpus

    moshi = _occ(5, "resident-9", "/home/rch/.cargo/bin/moshi-server worker")
    assert assign_embed_gpus(2, []) == (5, 4)
    assert assign_embed_gpus(2, [moshi]) == (4,)


def test_a_free_leftover_card_is_taken() -> None:
    assert embed_card_decision(5, []) == "free"


def test_scheduled_work_yields_and_an_interactive_holder_does_not() -> None:
    from gaius.engine.services.coordination import set_in_force_queues

    clt = _occ(4, "clt", "python -m gaius.engine.services.clt_worker")
    moshi = _occ(5, "resident-9", "/home/rch/.cargo/bin/moshi-server worker")
    assert embed_card_decision(4, [clt]) == "reclaim"
    set_in_force_queues({"root.internal.inference.agent-rtc"})
    try:
        assert embed_card_decision(5, [moshi]) == "wait"
    finally:
        set_in_force_queues(None)


def test_moshi_without_a_running_session_is_residue() -> None:
    from gaius.engine.services.coordination import set_in_force_queues

    moshi = _occ(5, "resident-9", "/home/rch/.cargo/bin/moshi-server worker")
    set_in_force_queues(set())
    try:
        assert embed_card_decision(5, [moshi]) == "reclaim"
    finally:
        set_in_force_queues(None)


def test_thinking_on_a_leftover_card_is_not_taken() -> None:
    thinking = _occ(5, "thinking", "vllm serve Qwen/Qwen3.8-27B")
    assert embed_card_decision(5, [thinking]) == "wait"


def test_hold_uptime_is_not_a_deploy() -> None:
    view = {
        "act-1": {
            "state": "running",
            "postures": {"gaius.endpoint.thinking": "hold-uptime"},
        }
    }
    assert model_orders(view) == []
