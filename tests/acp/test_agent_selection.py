"""Tests for ACP agent selection (acp.agent config key / GAIUS_ACP_AGENT).

The default harness is prime-agent. grok-build (alias ``thinking``) and
vibe remain local harnesses. They think through the facade capability
token. ``grok`` is the subscription escalation and is not the KB search
harness. vibe fails closed until its argv names that facade. prime-agent
writes an isolated profile aimed at the facade and spawns in ACP mode; a
missing binary still fails closed. Unset search selection follows the ACP
agent, except subscription grok and the grok-build aliases.
"""

import shutil
import stat
from pathlib import Path

import pytest

from gaius.acp import (
    ACP_AGENT_KEYS,
    DEFAULT_ACP_AGENT,
    ACPConfig,
    ACPConnectionError,
    load_acp_agent_selection,
    resolve_acp_agent,
    write_thinking_grok_home,
)
from gaius.acp.attribution import get_model_attribution
from gaius.acp.client import acp_agent_environ, search_harness_key


def test_default_agent_is_prime_agent(monkeypatch):
    """With no env override and no config key, default is prime-agent."""
    monkeypatch.delenv("GAIUS_ACP_AGENT", raising=False)
    monkeypatch.delenv("GAIUS_ACP_SEARCH_HARNESS", raising=False)
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    monkeypatch.setattr(Path, "home", lambda: Path("/nonexistent"))
    monkeypatch.setattr(Path, "cwd", lambda: Path("/nonexistent"))
    assert load_acp_agent_selection() == "prime-agent"
    assert DEFAULT_ACP_AGENT == "prime-agent"
    assert search_harness_key() == "prime-agent"
    assert get_model_attribution("prime-agent").name == "Prime Agent"
    assert get_model_attribution("grok-build").name == "Grok"


def test_env_override(monkeypatch):
    monkeypatch.setenv("GAIUS_ACP_AGENT", "grok")
    assert load_acp_agent_selection() == "grok"


def test_unknown_agent_fails_fast(monkeypatch):
    monkeypatch.setenv("GAIUS_ACP_AGENT", "claude")
    with pytest.raises(ACPConnectionError, match="ACP.00000011.BADAGENT"):
        load_acp_agent_selection()


def _executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def test_vibe_is_a_facade_harness(monkeypatch):
    """vibe is on the roster. A binary that is not aimed at the facade fails closed."""
    monkeypatch.setenv("GAIUS_ACP_AGENT", "vibe")
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    assert load_acp_agent_selection() == "vibe"
    assert "vibe" in ACP_AGENT_KEYS
    assert "prime-agent" in ACP_AGENT_KEYS


def test_vibe_that_does_not_start(tmp_path, monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    script = tmp_path / "vibe"
    _executable(script, "#!/bin/sh\necho broken >&2\nexit 1\n")
    monkeypatch.setenv("GAIUS_ACP_VIBE_BIN", str(script))
    monkeypatch.delenv("GAIUS_ACP_VIBE_ARGS", raising=False)
    with pytest.raises(ACPConnectionError, match="does not start"):
        resolve_acp_agent("vibe")


def test_vibe_without_facade_args_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    script = tmp_path / "vibe"
    _executable(script, "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("GAIUS_ACP_VIBE_BIN", str(script))
    monkeypatch.delenv("GAIUS_ACP_VIBE_ARGS", raising=False)
    with pytest.raises(ACPConnectionError, match="not aimed at the local-heavy facade"):
        resolve_acp_agent("vibe")


def test_vibe_aimed_at_the_facade(tmp_path, monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    monkeypatch.setenv("GAIUS_UI_BIND", "127.0.0.1:9890")
    script = tmp_path / "vibe"
    _executable(script, "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("GAIUS_ACP_VIBE_BIN", str(script))
    monkeypatch.setenv(
        "GAIUS_ACP_VIBE_ARGS",
        "acp --base-url http://127.0.0.1:9890/v1",
    )
    command, args = resolve_acp_agent("vibe")
    assert command == str(script)
    assert args == ["acp", "--base-url", "http://127.0.0.1:9890/v1"]


def test_prime_agent_missing_fails_closed(monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    monkeypatch.delenv("GAIUS_ACP_PRIME_AGENT_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr("gaius.acp.client._default_prime_agent_bins", lambda: [])
    with pytest.raises(ACPConnectionError, match="ACP.00000012.AGENTMISSING") as raised:
        resolve_acp_agent("prime-agent")
    assert "substitute" in str(raised.value)


def test_prime_agent_uses_the_local_facade(tmp_path, monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    monkeypatch.setenv("GAIUS_UI_BIND", "127.0.0.1:9890")
    monkeypatch.setenv("GAIUS_ACP_PRIME_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIUS_ACP_PRIME_AGENT_ARGS", raising=False)
    monkeypatch.delenv("GAIUS_LOCAL_HEAVY_CAPABILITY", raising=False)
    script = tmp_path / "prime-agent"
    _executable(script, "#!/bin/sh\necho prime-agent 0\nexit 0\n")
    monkeypatch.setenv("GAIUS_ACP_PRIME_AGENT_BIN", str(script))
    monkeypatch.setattr("gaius.acp.client._prime_kernel_python", lambda: "")
    command, args = resolve_acp_agent("prime-agent")
    assert command == str(script)
    assert args == ["--mode", "acp", "--provider", "gaius", "--model", "thinking"]
    models = (tmp_path / "home" / "models.json").read_text()
    settings = (tmp_path / "home" / "settings.json").read_text()
    assert "http://127.0.0.1:9890/v1" in models
    assert '"id": "thinking"' in models
    assert "Qwen" not in models
    assert "Inkling" not in models
    assert '"defaultProvider": "gaius"' in settings
    home = tmp_path / "home"
    home.chmod(0o775)
    (home / "sessions").chmod(0o775)
    env = acp_agent_environ("prime-agent")
    assert env["PRIME_AGENT_CODING_AGENT_DIR"] == str(home)
    assert home.stat().st_mode & 0o777 == 0o700
    assert (home / "sessions").stat().st_mode & 0o777 == 0o700
    assert env["DO_NOT_TRACK"] == "1"
    assert env["PRIME_AGENT_DAEMON_SOCKET"] == str(tmp_path / "home" / "daemon.sock")
    assert "PRIME_AGENT_KERNEL_PYTHON" not in env
    monkeypatch.setattr(
        "gaius.acp.client._prime_kernel_python",
        lambda: "/opt/kernel/bin/python",
    )
    env = acp_agent_environ("prime-agent")
    assert env["PRIME_AGENT_KERNEL_PYTHON"] == "/opt/kernel/bin/python"
    child = {"OPENAI_API_KEY": "sk-test", "PRIME_API_KEY": "p", "PRIME_AGENT_KEEP": "1"}
    from gaius.acp.client import _strip_hosted_provider_env

    _strip_hosted_provider_env(child)
    assert "OPENAI_API_KEY" not in child
    assert "PRIME_API_KEY" not in child
    assert child["PRIME_AGENT_KEEP"] == "1"


def test_prime_agent_override_must_name_the_facade(tmp_path, monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    script = tmp_path / "prime-agent"
    _executable(script, "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("GAIUS_ACP_PRIME_AGENT_BIN", str(script))
    monkeypatch.setenv("GAIUS_ACP_PRIME_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIUS_ACP_PRIME_AGENT_ARGS", "--mode acp --provider openai")
    with pytest.raises(ACPConnectionError, match="not aimed at the local-heavy facade"):
        resolve_acp_agent("prime-agent")


def test_search_harness_rejects_subscription_grok(monkeypatch):
    monkeypatch.setenv("GAIUS_ACP_SEARCH_HARNESS", "grok")
    with pytest.raises(ACPConnectionError, match="ACP.00000011.BADAGENT"):
        search_harness_key()


def test_search_harness_follows_local_alias(monkeypatch):
    monkeypatch.setattr("gaius.acp.client._parse_acp_conf", lambda: None)
    monkeypatch.delenv("GAIUS_ACP_SEARCH_HARNESS", raising=False)
    monkeypatch.setenv("GAIUS_ACP_AGENT", "grok")
    assert search_harness_key() == "grok-build"
    monkeypatch.setenv("GAIUS_ACP_SEARCH_HARNESS", "thinking")
    assert search_harness_key() == "grok-build"
    monkeypatch.setenv("GAIUS_ACP_SEARCH_HARNESS", "prime-agent")
    assert search_harness_key() == "prime-agent"


def test_profile_stores_the_capability_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GAIUS_LOCAL_HEAVY_CAPABILITY", raising=False)
    text = (write_thinking_grok_home(tmp_path) / "config.toml").read_text()
    assert 'model = "thinking"' in text
    assert "Qwen" not in text
    assert "Inkling" not in text
    monkeypatch.setenv("GAIUS_LOCAL_HEAVY_CAPABILITY", "instruct")
    text = (write_thinking_grok_home(tmp_path) / "config.toml").read_text()
    assert 'model = "instruct"' in text
    assert "Qwen" not in text


@pytest.mark.skipif(shutil.which("grok") is None, reason="grok CLI not installed")
def test_thinking_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIUS_ACP_GROK_HOME", str(tmp_path))
    command, args = resolve_acp_agent("thinking")
    assert command.endswith("grok")
    assert args == ["agent", "--always-approve", "--model", "gaius-thinking", "stdio"]
    cfg = (tmp_path / "config.toml").read_text()
    assert "[model.gaius-thinking]" in cfg
    assert "base_url" in cfg
    same_command, same_args = resolve_acp_agent("grok-build")
    assert same_command == command
    assert same_args == args
    assert acp_agent_environ("grok-build")["GROK_HOME"] == str(tmp_path)


@pytest.mark.skipif(shutil.which("grok") is None, reason="grok CLI not installed")
def test_grok_resolution(monkeypatch):
    """grok resolves to subscription grok-build when credentials exist."""
    if not (Path.home() / ".grok/auth.json").exists():
        monkeypatch.setenv("XAI_API_KEY", "test-key")
    command, args = resolve_acp_agent("grok")
    assert command.endswith("grok")
    assert args == ["agent", "--always-approve", "--model", "grok-build", "stdio"]


@pytest.mark.skipif(shutil.which("grok") is None, reason="grok CLI not installed")
def test_grok_without_credentials_fails_fast(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", lambda: Path("/nonexistent"))
    with pytest.raises(ACPConnectionError, match="ACP.00000013.GROKAUTH"):
        resolve_acp_agent("grok")


def test_acp_config_explicit_command_respected(monkeypatch):
    """Explicit agent_command bypasses registry resolution."""
    monkeypatch.delenv("GAIUS_ACP_AGENT", raising=False)
    config = ACPConfig(agent="thinking", agent_command="/usr/bin/custom-acp")
    assert config.agent_command == "/usr/bin/custom-acp"
    assert config.agent_args == []


@pytest.mark.skipif(shutil.which("grok") is None, reason="grok CLI not installed")
def test_acp_config_grok_agent(monkeypatch):
    if not (Path.home() / ".grok/auth.json").exists():
        monkeypatch.setenv("XAI_API_KEY", "test-key")
    config = ACPConfig(agent="grok")
    assert config.agent_command.endswith("grok")
    assert config.agent_args == ["agent", "--always-approve", "--model", "grok-build", "stdio"]


@pytest.mark.skipif(shutil.which("grok") is None, reason="grok CLI not installed")
def test_acp_config_thinking_sets_grok_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIUS_ACP_GROK_HOME", str(tmp_path))
    config = ACPConfig(agent="thinking")
    assert config.agent_env["GROK_HOME"] == str(tmp_path)
    assert (tmp_path / "config.toml").is_file()


def test_write_thinking_home_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIUS_UI_BIND", "0.0.0.0:9890")
    home = write_thinking_grok_home(tmp_path)
    text = (home / "config.toml").read_text()
    assert "http://127.0.0.1:9890/v1" in text


def test_registry_keys_have_attribution():
    """Every roster agent maps to a non-default attribution."""
    assert get_model_attribution("thinking").name == "Qwen3.8-27B"
    assert get_model_attribution("grok").name == "Grok"
    assert "grok" not in ACP_AGENT_KEYS or get_model_attribution("grok").url
