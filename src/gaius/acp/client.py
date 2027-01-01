"""ACP Client for connecting Gaius to grok-build.

This module provides the ACP (Agent Client Protocol) client that enables
Gaius to delegate complex reasoning tasks to grok-build for autonomous
health maintenance, diagnosis, and remediation.

Default harness is prime-agent in ACP mode, with a provider profile
aimed at the engine facade. The model token is the local-heavy
capability the engine advertises (today ``thinking``); the weight
behind that token is not named here. ``thinking`` and ``grok-build``
remain the grok-build harness. ``grok`` is the subscription escalation
and is not the search harness. ``vibe`` spawns only when its argv names
that facade.

The client wraps the agent-client-protocol Python SDK to manage:
- Connection lifecycle (spawn, initialize, session management)
- Permission handling for filesystem and terminal operations
- Prompt/response communication with the agent

Architecture:
    Gaius (this client) → grok agent stdio → Engine/Complete (thinking)
                                    ↘ subscription grok-build (escalate)
                                    ↓
                            Gaius MCP Server (tools)

Usage:
    client = GaiusACPClient()
    await client.connect()

    response = await client.prompt(
        "Analyze this health report and recommend fixes",
        context={"report": health_report.to_dict()}
    )

    await client.close()
"""

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Awaitable
from gaius.core.budgets import (
    ACP_CONNECTION_TIMEOUT_S,
    ACP_INFERENCE_IDLE_TIMEOUT_S,
    AGENT_TURN_MAX_TOKENS,
    THINKING_CONTEXT_WINDOW,
)

logger = logging.getLogger(__name__)

# Type alias for streaming callback
# Receives: (chunk_type: str, content: str)
# chunk_type is one of: "text", "tool_use", "thought", "status"
StreamCallback = Callable[[str, str], Awaitable[None]]


class ACPConnectionError(Exception):
    """Raised when ACP connection fails.

    Guru Meditation: #ACP.00000001.CONNFAIL
    """
    pass


class ACPRateLimitError(ACPConnectionError):
    """Rate limit hit during ACP session.

    Guru Meditation: #ACP.00000006.RATELIMIT

    This exception indicates the underlying model hit a rate limit.
    The client supports exponential backoff retry - callers should check
    `is_rate_limited()` after `prompt()` returns to detect mid-stream rate limits.
    """
    def __init__(self, message: str, retry_after: int = 60):
        super().__init__(message)
        self.retry_after = retry_after


# `prime-agent` is the default local harness: Gaius writes its provider
# profile at the facade. `thinking` is the grok-build alias, not a weight.
# `grok` is the subscription escalation. `vibe` stays fail-closed until
# its own argv names that facade.
DEFAULT_ACP_AGENT = "prime-agent"
ACP_AGENT_KEYS = ("thinking", "grok", "grok-build", "vibe", "prime-agent")
_LOCAL_HARNESS_KEYS = ("thinking", "grok-build")
_PRIME_PROVIDER = "gaius"
_FACADE_HARNESS_BIN_ENV = {
    "vibe": "GAIUS_ACP_VIBE_BIN",
}
_FACADE_HARNESS_ARGS_ENV = {
    "vibe": "GAIUS_ACP_VIBE_ARGS",
    "prime-agent": "GAIUS_ACP_PRIME_AGENT_ARGS",
}
_FACADE_HARNESS_HOCON = {
    "vibe": "acp.vibe_bin",
    "prime-agent": "acp.prime_agent_bin",
}
# Child env of a local-only harness. Names, not values. PRIME_AGENT_* stays.
_HOSTED_PROVIDER_ENV_PREFIXES = (
    "OPENAI_",
    "ANTHROPIC_",
    "XAI_",
    "GEMINI_",
    "MISTRAL_",
    "GROQ_",
    "CEREBRAS_",
    "OPENROUTER_",
    "DEEPSEEK_",
    "TOGETHER_",
    "FIREWORKS_",
    "AZURE_OPENAI_",
    "PRIME_API_",
    "PRIME_TEAM_",
)
_HOSTED_PROVIDER_ENV_KEYS = frozenset({
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "GOOGLE_API_KEY",
})


def _repo_root() -> Path:
    for key in ("GAIUS_REPO_ROOT", "DEVENV_ROOT"):
        val = os.environ.get(key)
        if val:
            return Path(val)
    return Path.cwd()


def local_heavy_capability() -> str:
    """Capability token Engine/Complete advertises for local heavy inference.

    The weight behind the token is the engine's business. Harness profiles
    store this token. ``GAIUS_LOCAL_HEAVY_CAPABILITY`` overrides it when the
    engine moves the advertisement.
    """
    token = os.environ.get("GAIUS_LOCAL_HEAVY_CAPABILITY", "").strip()
    return token or "thinking"


def thinking_facade_url() -> str:
    """OpenAI-compatible base URL for Engine/Complete (gaius-ui :9890/v1)."""
    bind = (
        os.environ.get("GAIUS_PRIMARY_UI")
        or os.environ.get("GAIUS_UI_ORIGIN")
        or ""
    ).rstrip("/")
    if bind.startswith("http"):
        return f"{bind}/v1"
    raw = os.environ.get("GAIUS_UI_BIND", "127.0.0.1:9890")
    host, _, port = raw.rpartition(":")
    if not port:
        port = "9890"
        host = raw or "127.0.0.1"
    if host in ("0.0.0.0", "", "::", "[::]"):
        host = "127.0.0.1"
    return f"http://{host}:{port}/v1"


def write_thinking_grok_home(dest: Path | None = None) -> Path:
    """Write a GROK_HOME that aims grok-build at local thinking.

    Isolated from ~/.grok so the interactive TUI can stay on a
    subscription default. Override dest with GAIUS_ACP_GROK_HOME.
    """
    if dest is None:
        override = os.environ.get("GAIUS_ACP_GROK_HOME", "").strip()
        dest = Path(override) if override else _repo_root() / "build/dev/.gaius-acp-grok"
    dest.mkdir(parents=True, exist_ok=True)
    base = thinking_facade_url()
    capability = local_heavy_capability()
    toml = f"""
[models]
default = "gaius-thinking"
max_retries = 2

[agent]
system_prompt_label = "local heavy inference (Engine/Complete)"

[model.gaius-thinking]
model = "{capability}"
base_url = "{base}"
name = "Gaius local heavy (Engine/Complete)"
api_key = "gaius"
api_backend = "chat_completions"
context_window = {THINKING_CONTEXT_WINDOW}
max_completion_tokens = {AGENT_TURN_MAX_TOKENS}
inference_idle_timeout_secs = {ACP_INFERENCE_IDLE_TIMEOUT_S}
max_retries = 2
system_prompt_label = "local heavy inference (Engine/Complete)"

[ui]
permission_mode = "always-approve"

[features]
telemetry = false
remote_fetch = false
"""
    (dest / "config.toml").write_text(toml.lstrip(), encoding="utf-8")
    return dest


def write_prime_agent_home(dest: Path | None = None) -> Path:
    """Write a Prime Agent profile aimed only at the local-heavy facade.

    Isolated from ~/.prime/agent so a hosted login cannot become the
    search mind. The model id is the capability token, not a weight.
    """
    if dest is None:
        override = os.environ.get("GAIUS_ACP_PRIME_AGENT_HOME", "").strip()
        dest = (
            Path(override)
            if override
            else _repo_root() / "build/dev/.gaius-acp-prime-agent"
        )
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "sessions").mkdir(exist_ok=True)
    # prime-agent refuses to bind daemon.sock when this directory is
    # group- or world-writable, then the ACP parent waits out the connect
    # timeout. A umask of 002 creates 0775. 0700 is the mode it accepts.
    os.chmod(dest, 0o700)
    os.chmod(dest / "sessions", 0o700)
    capability = local_heavy_capability()
    models = {
        "providers": {
            _PRIME_PROVIDER: {
                "baseUrl": thinking_facade_url(),
                "apiKey": "gaius",
                "api": "openai-completions",
                "authHeader": True,
                "models": [
                    {
                        "id": capability,
                        "name": "Gaius local heavy (Engine/Complete)",
                        "reasoning": True,
                        "input": ["text"],
                        "contextWindow": THINKING_CONTEXT_WINDOW,
                        "maxTokens": AGENT_TURN_MAX_TOKENS,
                        "compat": {
                            "supportsDeveloperRole": False,
                            "supportsReasoningEffort": False,
                            "maxTokensField": "max_tokens",
                        },
                    }
                ],
            }
        }
    }
    settings = {
        "defaultProvider": _PRIME_PROVIDER,
        "defaultModel": capability,
    }
    (dest / "models.json").write_text(
        json.dumps(models, indent=2) + "\n", encoding="utf-8"
    )
    (dest / "settings.json").write_text(
        json.dumps(settings, indent=2) + "\n", encoding="utf-8"
    )
    return dest


def _prime_kernel_python() -> str:
    """Python that already has prime-agent-runtime, when one is installed.

    Prime Agent's own bootstrap asks uv for CPython 3.11. This host refuses
    Python downloads, so the kernel venv is built from the interpreter
    already on the machine and selected here.
    """
    override = os.environ.get("GAIUS_ACP_PRIME_AGENT_PYTHON", "").strip()
    if override:
        return override
    candidate = Path.home() / ".prime/agent/kernel-venv/bin/python"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return ""


def acp_agent_environ(agent: str) -> dict[str, str]:
    """Extra env for the spawned ACP process.

    grok-build gets an isolated GROK_HOME. prime-agent gets an isolated
    config dir, its own daemon socket, and telemetry off. The socket is
    not the installer's default, so a hosted Prime Agent daemon cannot
    serve this session.
    """
    if agent in _LOCAL_HARNESS_KEYS:
        return {"GROK_HOME": str(write_thinking_grok_home())}
    if agent == "prime-agent":
        home = write_prime_agent_home()
        env = {
            "PRIME_AGENT_CODING_AGENT_DIR": str(home),
            "PRIME_AGENT_SESSION_DIR": str(home / "sessions"),
            "PRIME_AGENT_DAEMON_SOCKET": str(home / "daemon.sock"),
            "DO_NOT_TRACK": "1",
            "PI_SKIP_VERSION_CHECK": "1",
        }
        kernel = _prime_kernel_python()
        if kernel:
            env["PRIME_AGENT_KERNEL_PYTHON"] = kernel
        return env
    return {}


_MCP_ENV_KEYS = (
    "DATABASE_URL",
    "GAIUS_DATABASE_URL",
    "GAIUS_KB_ROOT",
    "PGPORT",
    "PGHOST",
)


def _mcp_env_variables(env_variable: Any) -> list[Any]:
    """ACP env entries for the stdio MCP server."""
    return [
        env_variable(name=item["name"], value=item["value"])
        for item in gaius_mcp_stdio_env()
    ]


def gaius_mcp_stdio_env() -> list[dict[str, str]]:
    """Variables the stdio MCP server needs from this process.

    prime-agent starts that server with only this list. An empty list leaves
    HOCON on the file default. DATABASE_URL is the live postgres port when
    devenv's allocator has moved it off the declared port.
    """
    return [
        {"name": key, "value": os.environ[key]}
        for key in _MCP_ENV_KEYS
        if os.environ.get(key)
    ]


def _strip_hosted_provider_env(env: dict[str, str]) -> None:
    """Drop hosted-provider credentials from a child environment."""
    for key in list(env):
        if key in _HOSTED_PROVIDER_ENV_KEYS or key.startswith(
            _HOSTED_PROVIDER_ENV_PREFIXES
        ):
            env.pop(key, None)


def _parse_acp_conf() -> Any | None:
    """Parse the first ACP HOCON config found on the standard search paths.

    Env-var substitutions (`${?VAR}`) resolve against the current process
    environment at parse time, so `.env` values (sourced into the engine by
    gaius-engine.sh) are picked up here. Returns None if no config file exists or
    pyhocon is unavailable.
    """
    candidates = [
        Path.home() / ".config/gaius/acp.conf",
        Path.home() / ".gaius/acp.conf",
        Path.cwd() / "config/acp.conf",
        Path.cwd() / ".gaius/acp.conf",
    ]
    for candidate in candidates:
        if candidate.exists():
            try:
                from pyhocon import ConfigFactory

                return ConfigFactory.parse_file(str(candidate))
            except ImportError:
                logger.warning("pyhocon not installed; ACP HOCON config ignored")
            return None
    return None


def load_acp_agent_selection() -> str:
    """Load the configured ACP agent key.

    Precedence:
    1. GAIUS_ACP_AGENT environment variable
    2. `acp.agent` in the HOCON config (same search paths as security config)
    3. Default: "prime-agent" (local ACP harness on the local-heavy facade)

    Returns:
        Agent key. ``thinking`` remains the alias of the grok-build harness.

    Raises:
        ACPConnectionError: Unknown agent key.
        Guru Meditation: #ACP.00000011.BADAGENT
    """
    agent = os.environ.get("GAIUS_ACP_AGENT", "").strip().lower()

    if not agent:
        hocon = _parse_acp_conf()
        if hocon is not None:
            agent = str(hocon.get("acp.agent", "")).strip().lower()

    if not agent:
        agent = DEFAULT_ACP_AGENT

    if agent not in ACP_AGENT_KEYS:
        raise ACPConnectionError(
            f"Unknown ACP agent '{agent}' (#ACP.00000011.BADAGENT)\n"
            f"  Valid values: {', '.join(ACP_AGENT_KEYS)}\n"
            f"  thinking / grok-build = grok-build on the local-heavy facade\n"
            f"  grok = subscription escalation, not the search harness\n"
            f"  vibe / prime-agent = ACP harnesses aimed at that same facade\n"
            f"  Set acp.agent in ~/.config/gaius/acp.conf or GAIUS_ACP_AGENT"
        )
    return agent


def _grok_bin() -> str:
    """Resolve the grok-build CLI path.

    The engine's systemd/process-compose PATH omits ~/.local/bin, so
    `shutil.which("grok")` fails there — every ACP escalation then died with
    #ACP.00000012.AGENTMISSING. Prefer an explicit path from `acp.grok_bin`
    (HOCON `${?GAIUS_GROK_BIN}`, sourced from .env by gaius-engine.sh), then the
    GAIUS_GROK_BIN env var directly, then PATH.
    """
    import shutil

    explicit = ""
    hocon = _parse_acp_conf()
    if hocon is not None:
        explicit = str(hocon.get("acp.grok_bin", "") or "").strip()
    if not explicit:
        explicit = os.environ.get("GAIUS_GROK_BIN", "").strip()

    if explicit:
        if os.path.isfile(explicit) and os.access(explicit, os.X_OK):
            return explicit
        raise ACPConnectionError(
            f"grok CLI configured but not an executable file: '{explicit}' "
            f"(#ACP.00000012.AGENTMISSING)\n"
            f"  Fix GAIUS_GROK_BIN (.env) / acp.grok_bin to point at the grok binary"
        )

    grok_cmd = shutil.which("grok")
    if grok_cmd:
        return grok_cmd
    raise ACPConnectionError(
        "grok CLI not found in PATH (#ACP.00000012.AGENTMISSING)\n"
        "  Install: https://docs.x.ai/grok-cli\n"
        "  Or set GAIUS_GROK_BIN=/path/to/grok in .env (surfaced via acp.grok_bin)"
    )


def _default_prime_agent_bins() -> list[Path]:
    """Paths the engine checks when PATH omits ~/.local/bin."""
    return [Path.home() / ".local/bin/prime-agent"]


def _executable_file(path: str) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _probe_harness(agent: str, path: str) -> None:
    """Fail closed when the binary does not start. No hosted substitute."""
    import subprocess

    try:
        probe = subprocess.run(
            [path, "--version"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        err = (probe.stderr or probe.stdout or b"").decode(errors="replace")[:240]
        started = probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        err = str(e)
        started = False
    if not started:
        raise ACPConnectionError(
            f"{agent} does not start (#ACP.00000012.AGENTMISSING)\n"
            f"  {err}\n"
            f"  Refusing a hosted-model fallback."
        )


def _configured_harness_bin(agent: str, env_key: str) -> str:
    """HOCON bin, then the env var, then PATH. Empty when none resolve."""
    import shutil

    hocon = _parse_acp_conf()
    explicit = ""
    if hocon is not None:
        explicit = str(hocon.get(_FACADE_HARNESS_HOCON[agent], "") or "").strip()
    if not explicit:
        explicit = os.environ.get(env_key, "").strip()
    if explicit:
        return explicit
    return shutil.which(agent) or ""


def _prime_agent_bin() -> str:
    """Resolve prime-agent. The engine PATH omits ~/.local/bin.

    An explicit path that is not executable fails. Gaius does not hunt
    for a different binary after that.
    """
    hocon = _parse_acp_conf()
    explicit = ""
    if hocon is not None:
        explicit = str(hocon.get("acp.prime_agent_bin", "") or "").strip()
    if not explicit:
        explicit = os.environ.get("GAIUS_ACP_PRIME_AGENT_BIN", "").strip()
    if explicit:
        if _executable_file(explicit):
            return explicit
        raise ACPConnectionError(
            f"prime-agent configured but not an executable file: '{explicit}' "
            "(#ACP.00000012.AGENTMISSING)\n"
            "  Fix GAIUS_ACP_PRIME_AGENT_BIN or acp.prime_agent_bin."
        )
    import shutil

    found = shutil.which("prime-agent") or ""
    if not _executable_file(found):
        for candidate in _default_prime_agent_bins():
            if _executable_file(str(candidate)):
                found = str(candidate)
                break
    if not _executable_file(found):
        raise ACPConnectionError(
            "prime-agent is not installed (#ACP.00000012.AGENTMISSING)\n"
            "  Install: curl -fsSL https://app.primeintellect.ai/prime-agent/install.sh | sh\n"
            "  Gaius spawns it in ACP mode against the local-heavy facade.\n"
            "  It will not substitute grok-build or a hosted model.\n"
            "  Set GAIUS_ACP_PRIME_AGENT_BIN when the binary is outside PATH\n"
            "  and ~/.local/bin."
        )
    return found


def _resolve_prime_agent() -> tuple[str, list[str]]:
    """Spawn prime-agent in ACP mode against the local provider profile.

    The profile's base URL is the facade. An explicit args override must
    name that URL. There is no fall-through to grok-build or a hosted model.

    The buffer forge uses this harness. Overwatch's optimization of that
    prime-agent work is a rough implementation. A near-future refinement
    pass will let subscription Grok fully optimize the operations that
    build tiered buffer understanding and ontology enhancements.
    """
    import shlex

    path = _prime_agent_bin()
    _probe_harness("prime-agent", path)
    write_prime_agent_home()
    args_raw = os.environ.get("GAIUS_ACP_PRIME_AGENT_ARGS", "").strip()
    facade = thinking_facade_url()
    if args_raw:
        if facade not in args_raw:
            raise ACPConnectionError(
                "prime-agent is not aimed at the local-heavy facade "
                "(#ACP.00000012.AGENTMISSING)\n"
                f"  Facade: {facade}\n"
                "  Unset GAIUS_ACP_PRIME_AGENT_ARGS to use the local profile,\n"
                "  or include that base URL in the override.\n"
                "  Refusing a hosted model."
            )
        return path, shlex.split(args_raw)
    return path, [
        "--mode",
        "acp",
        "--provider",
        _PRIME_PROVIDER,
        "--model",
        local_heavy_capability(),
    ]


def _resolve_facade_harness(agent: str) -> tuple[str, list[str]]:
    """Spawn vibe only when its argv names the local facade.

    A missing binary, a binary that does not start, or arguments that do
    not mention the facade URL fail closed. There is no fall-through to
    grok-build or to a hosted model.
    """
    import shlex

    env_key = _FACADE_HARNESS_BIN_ENV[agent]
    path = _configured_harness_bin(agent, env_key)
    if not _executable_file(path):
        raise ACPConnectionError(
            f"{agent} is not installed (#ACP.00000012.AGENTMISSING)\n"
            f"  It is a search harness only when its binary speaks ACP stdio\n"
            f"  to the local-heavy facade. Gaius will not substitute another harness\n"
            f"  or a hosted model.\n"
            f"  Set {env_key} when the binary is outside PATH."
        )
    _probe_harness(agent, path)
    args_raw = os.environ.get(_FACADE_HARNESS_ARGS_ENV[agent], "").strip()
    facade = thinking_facade_url()
    if facade not in args_raw:
        raise ACPConnectionError(
            f"{agent} is not aimed at the local-heavy facade "
            f"(#ACP.00000012.AGENTMISSING)\n"
            f"  Facade: {facade}\n"
            f"  Set {_FACADE_HARNESS_ARGS_ENV[agent]} to the ACP stdio arguments, "
            f"including that base URL.\n"
            f"  Refusing a hosted model."
        )
    return path, shlex.split(args_raw)


def search_harness_key() -> str:
    """Harness for KB answers. Subscription grok is never the search mind.

    ``GAIUS_ACP_SEARCH_HARNESS`` wins. ``thinking`` is the grok-build alias.
    An explicit ``grok`` is rejected. When the env is unset, the configured
    ACP agent is the search harness, except subscription ``grok`` and the
    grok-build aliases, which still search through grok-build.
    """
    explicit = os.environ.get("GAIUS_ACP_SEARCH_HARNESS", "").strip().lower()
    if explicit:
        if explicit == "thinking":
            return "grok-build"
        if explicit == "grok":
            raise ACPConnectionError(
                "Subscription grok is not the KB search harness "
                "(#ACP.00000011.BADAGENT)\n"
                "  Use grok-build, vibe, or prime-agent. The mind is the "
                "local-heavy facade."
            )
        if explicit not in ("grok-build", "vibe", "prime-agent"):
            raise ACPConnectionError(
                f"Unknown search harness '{explicit}' (#ACP.00000011.BADAGENT)\n"
                f"  Valid values: grok-build, vibe, prime-agent"
            )
        return explicit
    selected = load_acp_agent_selection()
    if selected in ("thinking", "grok", "grok-build"):
        return "grok-build"
    return selected


def resolve_acp_agent(agent: str) -> tuple[str, list[str]]:
    """Resolve an agent key to its spawn command and default args.

    Fail-fast: verifies the grok binary exists. Subscription grok also
    requires credentials (login token or XAI_API_KEY). Local thinking
    does not — it uses Engine/Complete via gaius-thinking.

    Args:
        agent: Agent key from ACP_AGENT_KEYS

    Returns:
        (command, default_args) to spawn the ACP agent over stdio

    Raises:
        ACPConnectionError: Agent binary missing, unknown key, or grok unauthenticated.
        Guru Meditations: #ACP.00000011.BADAGENT, #ACP.00000012.AGENTMISSING, #ACP.00000013.GROKAUTH
    """
    if agent in _LOCAL_HARNESS_KEYS:
        write_thinking_grok_home()
        return _grok_bin(), [
            "agent",
            "--always-approve",
            "--model",
            "gaius-thinking",
            "stdio",
        ]

    if agent == "prime-agent":
        return _resolve_prime_agent()

    if agent in _FACADE_HARNESS_BIN_ENV:
        return _resolve_facade_harness(agent)

    if agent == "grok":
        grok_cmd = _grok_bin()
        # SUBSCRIPTION method of execution is REQUIRED for ACP grok.
        # An XAI_API_KEY is deliberately NOT accepted as credentials:
        # the CLI prefers an env API key over the stored login token,
        # which would silently switch every consultation to per-token
        # API billing. The spawn path strips XAI_* from the child env
        # for the same reason (see connect()).
        has_token = (Path.home() / ".grok/auth.json").exists()
        if not has_token:
            raise ACPConnectionError(
                "grok CLI has no subscription credentials "
                "(#ACP.00000013.GROKAUTH)\n"
                "  Required: grok login --device-auth (QR-friendly)\n"
                "  Note: XAI_API_KEY is NOT accepted here — ACP grok runs "
                "on the subscription, never per-token API billing.\n"
            )
        return grok_cmd, [
            "agent",
            "--always-approve",
            "--model",
            "grok-build",
            "stdio",
        ]

    raise ACPConnectionError(
        f"Unknown ACP agent '{agent}' (#ACP.00000011.BADAGENT)\n"
        f"  Valid values: {', '.join(ACP_AGENT_KEYS)}"
    )


@dataclass
class ACPConfig:
    """Configuration for ACP client.

    Requires the grok CLI (grok-build) in PATH.

    Attributes:
        agent: ACP agent key. Empty = load from config
            (acp.agent in ~/.config/gaius/acp.conf, or GAIUS_ACP_AGENT env).
            Default is prime-agent on the local-heavy facade. thinking is
            grok-build. grok is subscription escalation.
        agent_command: Command to spawn the ACP agent. Empty = resolve from agent key
        agent_args: Arguments for the agent command
        agent_env: Extra environment for the spawned process (GROK_HOME for thinking)
        working_directory: Directory for agent operations
        connection_timeout: Seconds to wait for connection
        prompt_timeout: Seconds to wait for prompt response
        auto_approve_fs: Auto-approve filesystem operations
        auto_approve_terminal: Auto-approve terminal operations
        fs_read_roots: When auto_approve_fs is false, reads under these paths are still allowed
        fs_write_roots: When auto_approve_fs is false, writes under these paths are still allowed
        mcp_config: MCP server configuration for the agent to use
        include_gaius_mcp: Automatically include Gaius MCP server
        github_repo: GitHub repository for issue tracking (MUST be in allowlist)
        stream_callback: Optional async callback for streaming responses to TUI
        buffer_limit: Asyncio stream buffer limit in bytes (default 16MB for large files)
        security_config_path: Path to HOCON security config (None for auto-discovery)

    Security Note:
        GitHub security verification is MANDATORY and cannot be disabled.
        The github_repo must be in the allowlist at ~/.config/gaius/acp.conf
        and must have private visibility.
    """
    # Empty loads acp.agent, then GAIUS_ACP_AGENT, then prime-agent.
    # thinking is the grok-build alias. grok is subscription escalation.
    # Resolved in __post_init__. The facade profile stores the capability
    # token, not a weight name.
    agent: str = ""
    agent_command: str = ""
    agent_args: list[str] | None = None
    agent_env: dict[str, str] = field(default_factory=dict)
    working_directory: str = field(default_factory=lambda: os.getcwd())
    connection_timeout: float = ACP_CONNECTION_TIMEOUT_S
    prompt_timeout: float | None = None  # None = no timeout, let the agent run to completion
    auto_approve_fs: bool = True  # Trust the agent with KB files
    auto_approve_terminal: bool = True  # Allow gh CLI for issue management
    fs_read_roots: list[str] | None = None  # Extra read paths when auto_approve_fs is false
    fs_write_roots: list[str] | None = None  # Extra write paths when auto_approve_fs is false
    trace_surface: str = "acp"  # forge, kb, or acp; names the warehouse trajectory
    mcp_config: dict[str, Any] | None = None  # Additional MCP servers
    include_gaius_mcp: bool = True  # Include Gaius MCP server in session
    github_repo: str = "zndx/gaius-acp"  # GitHub repo for issue tracking
    stream_callback: StreamCallback | None = None  # Streaming to TUI panel
    buffer_limit: int = 16 * 1024 * 1024  # 16MB buffer for large ACP agent responses
    security_config_path: Path | None = None  # HOCON config for GitHub security
    # NOTE: verify_github_security removed - security is MANDATORY, not optional

    def __post_init__(self) -> None:
        if not self.agent:
            self.agent = load_acp_agent_selection()
        if not self.agent_command:
            self.agent_command, default_args = resolve_acp_agent(self.agent)
            if self.agent_args is None:
                self.agent_args = default_args
        if self.agent_args is None:
            self.agent_args = []
        if not self.agent_env:
            self.agent_env = acp_agent_environ(self.agent)


def path_within(path: str, roots: list[str] | None) -> bool:
    """True when path resolves to a root or to a file inside one.

    Symlinks are resolved, so a link inside a root that points outside is refused.
    """
    if not path or not roots:
        return False
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        return False
    for root in roots:
        try:
            base = Path(root).expanduser().resolve()
        except OSError:
            continue
        if resolved == base or base in resolved.parents:
            return True
    return False


class GaiusACPClient:
    """ACP client for connecting to grok-build.

    This client implements the Agent Client Protocol to communicate with
    grok-build, enabling Gaius to delegate complex tasks like:
    - Health report analysis and root cause diagnosis
    - Remediation planning and execution
    - GitHub issue creation and management

    Default inference is the local-heavy facade (Engine/Complete).
    Pass ACPConfig(agent="grok") to escalate to a Grok subscription.

    The client handles permission requests for filesystem and terminal
    operations, with configurable auto-approval policies.

    Example:
        async with GaiusACPClient() as client:
            response = await client.prompt(
                "Analyze GPU health and suggest optimizations"
            )
    """

    def __init__(self, config: ACPConfig | None = None):
        """Initialize ACP client.

        Args:
            config: ACP configuration (uses defaults if None)
        """
        self.config = config or ACPConfig()
        self._connection = None
        self._process = None
        self._session_id: str | None = None
        self._connected = False
        self._last_activity: datetime | None = None
        self._context_manager = None
        self._gaius_client = None  # Reference to inner client for response extraction
        self._prime_trace = None  # Open prime-agent trajectory, if a prompt is running

        # Metrics
        self._prompts_sent = 0
        self._prompts_succeeded = 0
        self._total_latency_ms = 0

    @property
    def connected(self) -> bool:
        """Check if client is connected."""
        return self._connected and self._connection is not None

    @property
    def session_id(self) -> str | None:
        """Get current session ID."""
        return self._session_id

    async def connect(self) -> None:
        """Connect to grok-build via ACP.

        Spawns `grok agent stdio` and establishes an ACP session.
        Verifies GitHub repository security before connecting.

        Raises:
            ACPConnectionError: If connection fails
            GitHubSecurityError: If GitHub repository fails security checks
        """
        if self._connected:
            logger.warning("ACP client already connected")
            return

        # MANDATORY security check: verify GitHub repo before connecting
        # This check cannot be disabled - it prevents information leakage
        # and prompt injection attacks via public GitHub repos
        if self.config.github_repo:
            from .security import GitHubSecurityGuard

            try:
                guard = GitHubSecurityGuard.from_config(self.config.security_config_path)
                await guard.verify_repo(self.config.github_repo)
                logger.info(
                    f"GitHub security verified: {self.config.github_repo} is private and allowed"
                )
            except Exception as e:
                raise ACPConnectionError(
                    f"GitHub security check failed for {self.config.github_repo}.\n"
                    f"Ensure the repository is private and in your allowlist.\n"
                    f"Config file: ~/.config/gaius/acp.conf\n"
                    f"Guru Meditation: #ACP.00000010.GHSECFAIL\n"
                    f"Error: {e}"
                )

        try:
            # Import ACP SDK
            from acp import (
                Client,
                PROTOCOL_VERSION,
                spawn_agent_process,
                text_block,
            )
            from acp.schema import EnvVariable, Implementation, McpServerStdio

            logger.info(f"Connecting to ACP agent: {self.config.agent_command}")

            # Import schema types for session updates
            from acp.schema import (
                AgentMessageChunk,
                AgentThoughtChunk,
                TextContentBlock,
                ToolCallStart,
                ToolCallUpdate,
                ToolCallProgress,
            )

            # Create custom client class with permission handlers
            class GaiusClient(Client):
                def __init__(self, parent: "GaiusACPClient"):
                    super().__init__()
                    self._parent = parent
                    # Buffer to accumulate response text from session updates
                    self._response_buffer: list[str] = []
                    # Rate limit detection state
                    self._rate_limit_detected: bool = False
                    self._rate_limit_message: str | None = None

                async def read_text_file(self, path: str, session_id: str, **kwargs) -> str | None:
                    """Handle filesystem read permission request."""
                    allowed = self._parent.config.auto_approve_fs or path_within(
                        path, self._parent.config.fs_read_roots
                    )
                    if allowed:
                        logger.debug(f"Auto-approved read: {path}")
                        try:
                            return Path(path).read_text()
                        except Exception as e:
                            logger.warning(f"Failed to read {path}: {e}")
                            return None
                    logger.warning(f"Denied read (auto_approve_fs=False): {path}")
                    return None

                async def write_text_file(self, path: str, content: str, session_id: str, **kwargs) -> bool:
                    """Handle filesystem write permission request."""
                    allowed = self._parent.config.auto_approve_fs or path_within(
                        path, self._parent.config.fs_write_roots
                    )
                    if allowed:
                        logger.debug(f"Auto-approved write: {path}")
                        try:
                            Path(path).parent.mkdir(parents=True, exist_ok=True)
                            Path(path).write_text(content)
                            return True
                        except Exception as e:
                            logger.warning(f"Failed to write {path}: {e}")
                            return False
                    logger.warning(f"Denied write (auto_approve_fs=False): {path}")
                    return False

                async def create_terminal(self, **kwargs) -> str | None:
                    """Handle terminal creation request."""
                    if self._parent.config.auto_approve_terminal:
                        logger.info("Auto-approved terminal creation")
                        return "terminal-1"  # Return terminal ID
                    logger.warning("Denied terminal creation (auto_approve_terminal=False)")
                    return None

                async def session_update(self, session_id: str, update, **kwargs) -> None:
                    """Handle session update notifications.

                    Streams updates to TUI panel via callback if configured,
                    and also buffers text for final response.

                    Chunk types streamed:
                    - "text": Agent message text chunks
                    - "thought": Agent thinking/reasoning chunks
                    - "tool_start": Tool call initiated
                    - "tool_progress": Tool execution progress
                    - "tool_update": Tool call result
                    """
                    logger.info("ACP %s", type(update).__name__)
                    callback = self._parent.config.stream_callback

                    # Handle agent message chunks (the actual response text)
                    if isinstance(update, AgentMessageChunk):
                        if isinstance(update.content, TextContentBlock):
                            text = update.content.text
                            if text:
                                self._response_buffer.append(text)

                                # Check for rate limit error mid-stream
                                if "Error: API error from" in text and "Rate limit" in text:
                                    self._rate_limit_detected = True
                                    self._rate_limit_message = text
                                    logger.warning(f"Rate limit detected: {text[:100]}...")
                                    if callback:
                                        await callback("error", text)
                                elif callback:
                                    await callback("text", text)

                                logger.debug(f"Captured text chunk: {text[:50]}...")

                    # Handle agent thought chunks (reasoning/thinking)
                    elif isinstance(update, AgentThoughtChunk):
                        if hasattr(update, 'content') and isinstance(update.content, TextContentBlock):
                            text = update.content.text
                            if text:
                                logger.info("ACP thought: %s", text[:240].replace("\n", " "))
                                self._parent._note_prime("thought", text)
                                if callback:
                                    await callback("thought", text)

                    # Handle tool call start
                    elif isinstance(update, ToolCallStart):
                        from gaius.acp.prime_trace import tool_line

                        tool_name = getattr(update, 'title', 'unknown')
                        logger.info("ACP tool: %s", tool_name)
                        self._parent._note_prime("tool", update)
                        if callback:
                            await callback("tool_start", tool_line(update) or f"[TOOL] {tool_name}")

                    # Handle tool call progress
                    elif isinstance(update, ToolCallProgress):
                        self._parent._note_prime("tool", update)
                        progress = getattr(update, 'message', '')
                        if progress and callback:
                            await callback("tool_progress", progress)

                    # Handle tool call update (result)
                    elif isinstance(update, ToolCallUpdate):
                        from gaius.acp.prime_trace import tool_line

                        logger.info("ACP tool complete")
                        self._parent._note_prime("tool", update)
                        if callback:
                            await callback("tool_update", tool_line(update) or "Tool complete")

                def get_response(self) -> str:
                    """Get accumulated response and clear buffer."""
                    response = "".join(self._response_buffer)
                    self._response_buffer.clear()
                    return response

                def is_rate_limited(self) -> bool:
                    """Check if rate limit was detected during streaming."""
                    return self._rate_limit_detected

                def get_rate_limit_message(self) -> str | None:
                    """Get the rate limit error message if detected."""
                    return self._rate_limit_message

                def reset_rate_limit_state(self) -> None:
                    """Reset rate limit detection for retry."""
                    self._rate_limit_detected = False
                    self._rate_limit_message = None

            # Create client instance and store reference for response extraction
            gaius_client = GaiusClient(self)
            self._gaius_client = gaius_client

            # Build environment with MCP config if provided
            env = dict(os.environ)
            agent_key = (self.config.agent or "").strip()
            if agent_key == "grok":
                # Subscription-only execution: the grok CLI prefers an
                # env API key over the stored login token, so an
                # inherited XAI_API_KEY would silently switch the judge
                # to per-token API billing. Strip all XAI_* so the
                # subscription token is the only credential available.
                for key in [k for k in env if k.startswith("XAI_")]:
                    env.pop(key)
            if agent_key == "prime-agent":
                # This harness is local-only. A hosted key in the engine
                # environment must not authenticate another provider.
                _strip_hosted_provider_env(env)
            env.update(self.config.agent_env)

            if self.config.mcp_config:
                env["VIBE_MCP_CONFIG"] = json.dumps(self.config.mcp_config)

            # Spawn agent process with timeout and increased buffer limit
            async with asyncio.timeout(self.config.connection_timeout):
                # spawn_agent_process returns an async context manager
                # Pass buffer limit via transport_kwargs to handle large agent responses
                self._context_manager = spawn_agent_process(
                    gaius_client,
                    self.config.agent_command,
                    *(self.config.agent_args or []),
                    env=env,
                    cwd=self.config.working_directory,
                    transport_kwargs={"limit": self.config.buffer_limit},
                )
                self._connection, self._process = await self._context_manager.__aenter__()

                # Initialize the connection with protocol version
                await self._connection.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_info=Implementation(
                        name="gaius-health-observer",
                        version="0.1.0",
                    ),
                )

                # Build MCP servers list
                mcp_servers: list[McpServerStdio] = []

                # Include Gaius MCP server by default
                if self.config.include_gaius_mcp:
                    # Find the venv python for running gaius-mcp
                    venv_python = Path(self.config.working_directory) / ".devenv/state/venv/bin/python"
                    if not venv_python.exists():
                        # Fallback to uv run
                        mcp_servers.append(McpServerStdio(
                            name="gaius",
                            command="uv",
                            args=["run", "--no-sync", "python", "-m", "gaius.mcp_server"],
                            cwd=self.config.working_directory,  # type: ignore[unknown-argument] - SDK stubs missing cwd kwarg
                            env=_mcp_env_variables(EnvVariable),
                        ))
                    else:
                        mcp_servers.append(McpServerStdio(
                            name="gaius",
                            command=str(venv_python),
                            args=["-m", "gaius.mcp_server"],
                            cwd=self.config.working_directory,  # type: ignore[unknown-argument] - SDK stubs missing cwd kwarg
                            env=_mcp_env_variables(EnvVariable),
                        ))
                    logger.info("Gaius MCP server configured for ACP session")

                # Add any additional configured MCP servers
                if self.config.mcp_config:
                    for name, cfg in self.config.mcp_config.items():
                        raw_env = cfg.get("env") or []
                        if raw_env and isinstance(raw_env[0], dict):
                            raw_env = [
                                EnvVariable(name=item["name"], value=item["value"])
                                for item in raw_env
                            ]
                        mcp_servers.append(McpServerStdio(
                            name=name,
                            command=cfg.get("command", ""),
                            args=cfg.get("args", []),
                            cwd=cfg.get("cwd"),  # type: ignore[unknown-argument] - SDK stubs missing cwd kwarg
                            env=raw_env,
                        ))

                # Create a new session with cwd and MCP servers
                session = await self._connection.new_session(
                    cwd=self.config.working_directory,
                    mcp_servers=mcp_servers,
                )
                self._session_id = session.session_id

            self._connected = True
            self._last_activity = datetime.now()
            logger.info(f"ACP connected, session_id={self._session_id}")

        except ImportError as e:
            raise ACPConnectionError(
                f"ACP SDK not available. Install with: pip install agent-client-protocol\n"
                f"Guru Meditation: #ACP.00000001.CONNFAIL\n"
                f"Error: {e}"
            )
        except asyncio.TimeoutError:
            raise ACPConnectionError(
                f"Connection timed out after {self.config.connection_timeout}s.\n"
                f"Guru Meditation: #ACP.00000002.TIMEOUT\n"
                f"Ensure grok CLI is in PATH and the selected agent can start.\n"
                f"  thinking: gaius-ui :9890 + Engine Complete capability=thinking\n"
                f"  grok:     grok login --device-auth (subscription escalation)"
            )
        except Exception as e:
            raise ACPConnectionError(
                f"Failed to connect to ACP agent ({self.config.agent}).\n"
                f"Guru Meditation: #ACP.00000001.CONNFAIL\n"
                f"Error: {e}"
            )

    async def prompt(
        self,
        message: str,
        context: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Send a prompt to the ACP agent and get response.

        Args:
            message: The prompt message
            context: Optional context dict to include
            timeout: Override default prompt timeout

        Returns:
            Response text from the agent

        Raises:
            ACPConnectionError: If not connected or prompt fails
        """
        if not self._connected:
            raise ACPConnectionError(
                "Not connected. Call connect() first.\n"
                "Guru Meditation: #ACP.00000003.NOTCONN"
            )

        # Connection is guaranteed to exist when _connected is True
        assert self._connection is not None

        try:
            from acp import text_block

            # Build prompt with context
            full_prompt = message
            if context:
                full_prompt = f"{message}\n\nContext:\n```json\n{json.dumps(context, indent=2)}\n```"

            start_time = datetime.now()
            self._prompts_sent += 1
            self._begin_prime_trace(full_prompt)

            # Send prompt - no timeout by default, let the ACP agent run to completion
            # Response text comes via session_update callbacks, not the return value
            effective_timeout = timeout if timeout is not None else self.config.prompt_timeout

            if effective_timeout is not None:
                # With explicit timeout
                async with asyncio.timeout(effective_timeout):
                    await self._connection.prompt(
                        prompt=[text_block(full_prompt)],
                        session_id=self._session_id,
                    )
            else:
                # No timeout - let the ACP agent run until natural completion
                await self._connection.prompt(
                    prompt=[text_block(full_prompt)],
                    session_id=self._session_id,
                )

            # Extract text from accumulated session updates
            response_text = self._gaius_client.get_response() if self._gaius_client else ""
            self._finish_prime_trace(response_text, "OK")

            # Update metrics
            latency_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._prompts_succeeded += 1
            self._total_latency_ms += latency_ms
            self._last_activity = datetime.now()

            logger.debug(f"Prompt completed in {latency_ms}ms")
            return response_text

        except asyncio.TimeoutError:
            self._finish_prime_trace("", "ERROR", "prompt timed out", required=False)
            raise ACPConnectionError(
                f"Prompt timed out after {effective_timeout}s.\n"
                f"Guru Meditation: #ACP.00000004.PROMPTTIMEOUT"
            )
        except Exception as e:
            self._finish_prime_trace("", "ERROR", str(e), required=False)
            raise ACPConnectionError(
                f"Prompt failed: {e}\n"
                f"Guru Meditation: #ACP.00000005.PROMPTFAIL"
            )

    def _begin_prime_trace(self, prompt: str) -> None:
        if (self.config.agent or "").strip() != "prime-agent":
            return
        from gaius.acp.prime_trace import PrimeSessionTrace

        trace = PrimeSessionTrace(self._session_id or "", self.config.trace_surface)
        trace.begin(prompt)
        self._prime_trace = trace

    def _note_prime(self, kind: str, payload: Any) -> None:
        trace = self._prime_trace
        if trace is None:
            return
        try:
            if kind == "thought":
                trace.thought(str(payload))
            else:
                trace.tool(payload)
        except Exception:
            logger.exception("prime-agent trajectory span was not recorded")

    def _finish_prime_trace(
        self,
        output: str,
        status: str,
        message: str = "",
        *,
        required: bool = True,
    ) -> None:
        trace = self._prime_trace
        self._prime_trace = None
        if trace is None:
            return
        try:
            uri = trace.finish(output, status, message)
            logger.info("prime-agent trajectory landed %s", uri)
        except Exception:
            if required:
                raise
            logger.exception("prime-agent trajectory was not landed after a failed prompt")

    def _extract_text(self, response) -> str:
        """Extract text content from ACP response.

        Args:
            response: ACP response object

        Returns:
            Extracted text content
        """
        # Response structure varies by implementation
        # Handle common formats
        if hasattr(response, "content"):
            content = response.content
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                texts = []
                for block in content:
                    if hasattr(block, "text"):
                        texts.append(block.text)
                    elif isinstance(block, dict) and "text" in block:
                        texts.append(block["text"])
                    elif isinstance(block, str):
                        texts.append(block)
                return "\n".join(texts)

        # Fallback: convert to string
        return str(response)

    async def close(self) -> None:
        """Close the ACP connection gracefully."""
        if not self._connected:
            return

        try:
            if self._context_manager:
                await self._context_manager.__aexit__(None, None, None)
        except Exception as e:
            logger.warning(f"Error closing ACP connection: {e}")
        finally:
            self._connected = False
            self._connection = None
            self._process = None
            self._session_id = None
            self._context_manager = None
            logger.info("ACP connection closed")

    def get_metrics(self) -> dict[str, Any]:
        """Get client metrics.

        Returns:
            Dict with prompts_sent, prompts_succeeded, avg_latency_ms, etc.
        """
        avg_latency = (
            self._total_latency_ms / self._prompts_succeeded
            if self._prompts_succeeded > 0
            else 0
        )

        return {
            "connected": self._connected,
            "session_id": self._session_id,
            "prompts_sent": self._prompts_sent,
            "prompts_succeeded": self._prompts_succeeded,
            "success_rate": (
                self._prompts_succeeded / self._prompts_sent
                if self._prompts_sent > 0
                else 0
            ),
            "avg_latency_ms": round(avg_latency, 2),
            "last_activity": (
                self._last_activity.isoformat()
                if self._last_activity
                else None
            ),
        }

    def is_rate_limited(self) -> bool:
        """Check if rate limit was detected during streaming.

        Call this after prompt() returns to check if the underlying model
        hit a rate limit. The response may still contain partial
        content before the error occurred.
        """
        return self._gaius_client.is_rate_limited() if self._gaius_client else False

    def get_rate_limit_message(self) -> str | None:
        """Get rate limit error message if detected."""
        return self._gaius_client.get_rate_limit_message() if self._gaius_client else None

    def reset_rate_limit_state(self) -> None:
        """Reset rate limit state for retry.

        Call this before retrying after a rate limit error.
        """
        if self._gaius_client:
            self._gaius_client.reset_rate_limit_state()

    async def __aenter__(self) -> "GaiusACPClient":
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit."""
        await self.close()


# Module-level singleton for shared client
_acp_client: GaiusACPClient | None = None


async def get_acp_client(config: ACPConfig | None = None) -> GaiusACPClient:
    """Get or create ACP client singleton.

    Args:
        config: Optional config (only used on first call)

    Returns:
        Connected GaiusACPClient instance
    """
    global _acp_client

    if _acp_client is None:
        _acp_client = GaiusACPClient(config)

    if not _acp_client.connected:
        await _acp_client.connect()

    return _acp_client


async def close_acp_client() -> None:
    """Close the global ACP client if open."""
    global _acp_client

    if _acp_client is not None:
        await _acp_client.close()
        _acp_client = None
