"""A RUNNING activity can order Gaius to yield thinking and deploy vision."""
from gaius.engine.services.coordination import ModelOrder, model_orders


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


def test_hold_uptime_is_not_a_deploy() -> None:
    view = {
        "act-1": {
            "state": "running",
            "postures": {"gaius.endpoint.thinking": "hold-uptime"},
        }
    }
    assert model_orders(view) == []
