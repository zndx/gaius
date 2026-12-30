"""Inkling's vLLM is the 0.35 binary, on loopback, with its own libraries."""
import glob
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

from gaius.engine.backends.vllm_controller import (
    VLLMController,
    VLLMProcess,
    _NVRTC_WRAPPER_MARK,
    ensure_cuda12_nvrtc_home,
    install_nvrtc_wrapper,
)
from gaius.engine.services.workload_profile import WorkloadProfilePublisher


def _controller() -> VLLMController:
    ctrl = VLLMController.__new__(VLLMController)
    ctrl._binary = "vllm"
    ctrl._gpu_memory_util = 0.9
    ctrl._dtype = "auto"
    ctrl._extra_args = []
    ctrl._startup_timeout = 900
    return ctrl


def _proc(model: str) -> VLLMProcess:
    return VLLMProcess(
        agent_alias="vision" if "Inkling" in model else "thinking",
        model=model,
        port=8084,
        gpu_ids=[0, 1, 2, 3],
        tensor_parallel=4,
        context_length=8192,
        max_num_seqs=2,
    )


def _endpoint() -> SimpleNamespace:
    return SimpleNamespace(
        gpu_memory_utilization=0.9,
        dtype="bfloat16",
        enforce_eager=False,
        swap_space=4,
        extra_args=["--trust-remote-code", "--limit-mm-per-prompt", '{"image": 4}'],
    )


def test_inkling_argv_binds_loopback_and_skips_kv_offload() -> None:
    ctrl = _controller()
    argv = ctrl.default_serve_argv(
        _proc("thinkingmachines/Inkling-2-Mini"), _endpoint(), ctrl._binary_for("thinkingmachines/Inkling-2-Mini")
    )
    assert argv[0] == "/raid/cache/vllm-qwen4/bin/vllm"
    assert argv[argv.index("--host") + 1] == "127.0.0.1"
    assert "--kv-offloading-size" not in argv
    assert "--tensor-parallel-size" in argv


def test_child_env_uses_the_hub_that_holds_the_snapshot(tmp_path: Path) -> None:
    side = tmp_path / "side"
    hub = tmp_path / "home" / "hub"
    (side / "models--Other--only").mkdir(parents=True)
    (hub / "models--Qwen--Qwen3.8-27B").mkdir(parents=True)
    ctrl = _controller()
    env = ctrl._child_env(
        "Qwen/Qwen3.8-27B",
        {
            "HF_HUB_CACHE": str(side),
            "HF_HOME": str(tmp_path / "home"),
            "HF_HUB_OFFLINE": "1",
            "LD_LIBRARY_PATH": "/keep",
            "PATH": "/usr/bin",
        },
    )
    assert env["HF_HUB_CACHE"] == str(hub)


def test_child_env_keeps_a_cache_that_already_has_the_snapshot(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    (cache / "models--Qwen--Qwen3.8-27B").mkdir(parents=True)
    ctrl = _controller()
    env = ctrl._child_env(
        "Qwen/Qwen3.8-27B",
        {
            "HF_HUB_CACHE": str(cache),
            "HF_HOME": str(tmp_path / "missing"),
            "LD_LIBRARY_PATH": "/keep",
            "PATH": "/usr/bin",
        },
    )
    assert env["HF_HUB_CACHE"] == str(cache)


def test_stock_argv_uses_the_recent_binary() -> None:
    ctrl = _controller()
    argv = ctrl.default_serve_argv(_proc("Qwen/Qwen3.8-27B"), _endpoint(), ctrl._binary_for("Qwen/Qwen3.8-27B"))
    assert argv[0] == "/raid/cache/vllm-qwen4/bin/vllm"
    assert "--host" not in argv
    assert "--kv-offloading-size" in argv
    assert "--task" not in argv


def test_embed_argv_is_the_clipstral_server() -> None:
    """vLLM 0.35 rejects mistral_contrastive. The replica is the serve script."""
    ctrl = _controller()
    proc = _proc("mistralai/Mistral-Multimodal-Embed-1B")
    proc.task = "embed"
    proc.agent_alias = "embed-5"
    proc.tensor_parallel = 1
    proc.gpu_ids = [5]
    proc.port = 8105
    argv = ctrl.default_serve_argv(proc, _endpoint(), ctrl._binary_for(proc.model))
    assert argv[0] == "/raid/cache/vllm-qwen4/bin/python"
    assert argv[1].endswith("embeddings/clipstral_serve.py")
    assert argv[argv.index("--port") + 1] == "8105"
    assert "--runner" not in argv
    assert "--task" not in argv
    assert "--kv-offloading-size" not in argv


def test_inkling_env_keeps_cuda13_and_nix_zlib() -> None:
    ctrl = _controller()
    env = ctrl._child_env(
        "thinkingmachines/Inkling-2-Mini",
        {"LD_LIBRARY_PATH": "/nix/store/gcc-lib/lib:/keep", "PATH": "/usr/bin"},
    )
    libs = env["LD_LIBRARY_PATH"].split(":")
    assert any(path.endswith("/nvidia/cuda_runtime/lib") or "/site-packages/nvidia/" in path for path in libs)
    assert libs[0].startswith("/raid/cache/vllm-qwen4/")
    assert any("zlib" in path for path in libs)
    assert "/nix/store/gcc-lib/lib" in libs
    assert env["VIRTUAL_ENV"] == "/raid/cache/vllm-qwen4"
    assert env["PATH"].startswith("/raid/cache/vllm-qwen4/bin:")


def test_inkling_env_keeps_nix_libstdcxx_for_torch() -> None:
    """Torch's extension modules need Nix libstdc++. The venv wrapper re-adds it."""
    gcc_libs = [
        os.path.dirname(path)
        for path in glob.glob("/nix/store/*gcc*-lib/lib/libstdc++.so.6")
    ]
    assert gcc_libs, "this host's Nix gcc libstdc++ is the regression"
    ctrl = _controller()
    env = ctrl._child_env(
        "thinkingmachines/Inkling-2-Mini",
        {"LD_LIBRARY_PATH": ":".join(gcc_libs + ["/keep"]), "PATH": "/usr/bin"},
    )
    libs = env["LD_LIBRARY_PATH"].split(":")
    assert "/keep" in libs
    assert any(path in gcc_libs for path in libs)


def test_nvrtc_wrapper_drops_libstdcxx_for_the_ubuntu_loader(tmp_path: Path) -> None:
    """The helper exec strips Nix libstdc++; the parent environment keeps it."""
    binary = tmp_path / "nvrtc_compile"
    binary.write_bytes(b"\x7fELF-not-a-real-binary")
    install_nvrtc_wrapper(binary)
    assert _NVRTC_WRAPPER_MARK in binary.read_text()
    real = tmp_path / "nvrtc_compile.elf"
    real.write_text("#!/bin/bash\nprintf '%s\\n' \"$LD_LIBRARY_PATH\"\n")
    real.chmod(0o755)
    nix = tmp_path / "nixlib"
    nix.mkdir()
    (nix / "libstdc++.so.6").write_text("x")
    keep = tmp_path / "keep"
    keep.mkdir()
    proc = subprocess.run(
        [str(binary), "--help"],
        env={"LD_LIBRARY_PATH": f"{nix}:{keep}", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert str(keep) in proc.stdout
    assert str(nix) not in proc.stdout
    install_nvrtc_wrapper(binary)  # a wrapper is left in place


def test_inkling_cuda_home_is_nvrtc_12_9(tmp_path: Path) -> None:
    """System NVRTC 12.4 drops Humming's anonymous reduce member."""
    nvrtc = Path(
        "/raid/cache/vllm-qwen4/lib/python3.12/site-packages/nvidia/cuda_nvrtc/lib/libnvrtc.so.12"
    )
    home = ensure_cuda12_nvrtc_home(
        tmp_path / "cuda", nvrtc, Path("/usr/local/cuda/include"), None
    )
    version = json.loads((home / "version.json").read_text())
    assert version["cuda"]["version"].startswith("12.9")
    assert (home / "lib64" / "libnvrtc.so").resolve() == nvrtc.resolve()
    ctrl = _controller()
    env = ctrl._child_env(
        "thinkingmachines/Inkling-2-Mini",
        {"LD_LIBRARY_PATH": "/keep", "PATH": "/usr/bin"},
    )
    assert env["CUDA_HOME"].endswith("/cuda-12.9")
    assert json.loads(Path(env["CUDA_HOME"], "version.json").read_text())["cuda"]["version"].startswith(
        "12.9"
    )


def test_inkling_env_disables_the_flashinfer_sampler_probe() -> None:
    """The sampler probe imports flashinfer. This venv does not have it."""
    ctrl = _controller()
    env = ctrl._child_env(
        "thinkingmachines/Inkling-2-Mini",
        {"LD_LIBRARY_PATH": "/keep", "PATH": "/usr/bin"},
    )
    assert env["VLLM_USE_FLASHINFER_SAMPLER"] == "0"


def test_vision_warmup_covers_the_inkling_load() -> None:
    pub = WorkloadProfilePublisher(orchestrator=None)
    assert pub._warmup("vision", ["vision"]) == 1800
    assert pub._warmup("thinking", ["thinking", "vision", "instruct"]) < 1800
