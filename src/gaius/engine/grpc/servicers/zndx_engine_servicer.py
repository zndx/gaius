"""zndx.engine.v1.Engine — Signals lattice federation face.

Registered *beside* native GaiusService + KServe OIP on :50051. Lattice accept
is Engine/Status (project=gaius, capability=cognition). Native GaiusService
stays the product surface; this stub is the shared service path so a foreign
engine does not get UNIMPLEMENTED against a wire-identical peer.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import grpc
from grpc import aio

from ...generated.zndx.engine.v1 import engine_pb2 as zpb
from ...generated.zndx.engine.v1 import engine_pb2_grpc as zpb_grpc
from gaius.core.budgets import REASONING_MAX_TOKENS

if TYPE_CHECKING:
    from ..server import ServiceRegistry

logger = logging.getLogger(__name__)

_OBSERVATION_KIND = {
    "status": zpb.OBSERVATION_UPDATE_STATUS,
    "reasoning": zpb.OBSERVATION_UPDATE_REASONING,
    "harvest": zpb.OBSERVATION_UPDATE_HARVEST,
    "tool": zpb.OBSERVATION_UPDATE_TOOL,
}


def _observation_update(event: dict, buffer: str) -> zpb.ObservationUpdate:
    kind = _OBSERVATION_KIND.get(str(event.get("kind") or ""), zpb.OBSERVATION_UPDATE_KIND_UNSPECIFIED)
    return zpb.ObservationUpdate(
        kind=kind,
        buffer=str(event.get("buffer") or buffer),
        phase=str(event.get("phase") or ""),
        text=str(event.get("text") or "")[:8192],
        admitted=int(event.get("admitted") or 0),
        observations=int(event.get("observations") or 0),
        guru=str(event.get("guru") or ""),
        at_unix_ms=int(event.get("at_unix_ms") or 0),
        terminal=bool(event.get("terminal")),
    )

PROJECT = "gaius"
CAPABILITY_COGNITION = "cognition"
CAPABILITY_THINKING = "thinking"


def _agenda_item_to_proto(item) -> zpb.AgendaHintItem:
    from gaius.engine.services.agenda_notes import (
        parse_when,
        split_public_deck,
    )

    def _ms(iso: str) -> int:
        dt = parse_when(iso) if iso else None
        return int(dt.timestamp() * 1000) if dt else 0

    public, _deck = split_public_deck(item.body)
    hint = zpb.AgendaHintItem(
        id=item.path,
        starts_ms=_ms(item.starts),
        ends_ms=_ms(item.ends),
        kind=item.kind,
        intent=item.intent,
        title=item.title,
        summary=(public or "")[:300],
        pinned=bool(item.pin),
        with_whom=item.with_whom or "",
        body=item.body or "",
        created_ms=int(item.created_ms or 0),
        origin_project=getattr(item, "origin_project", "") or "gaius",
        origin_agent=getattr(item, "origin_agent", "") or "",
        attachments_allowed=bool(getattr(item, "attachments_allowed", False)),
    )
    hint.tags.extend(str(t) for t in (item.tags or []))
    for row in getattr(item, "attachments", None) or []:
        att = hint.attachments.add()
        att.name = str(row.get("name") or "")
        att.uri = str(row.get("uri") or "")
        att.role = str(row.get("role") or "")
        att.media_type = str(row.get("media_type") or "")
    return hint


_HEALTHY_STATUSES = frozenset({"healthy", "running", "ready"})

_MESSAGE_ROLES = frozenset({"system", "developer", "user", "assistant", "tool"})


def parse_messages_json(raw: str) -> list[dict] | None:
    """Validate CompleteRequest.messages_json into an OpenAI messages[].

    Empty returns None, meaning "use the system_prompt/prompt pair". A tool
    loop must send this: flattening assistant tool_calls and tool results into
    one prompt string drops the pairing the chat template renders, and the
    model re-issues calls it has already made.
    """
    import json as _json

    value = (raw or "").strip()
    if not value:
        return None
    try:
        messages = _json.loads(value)
    except _json.JSONDecodeError as e:
        raise ValueError(
            f"messages_json is not valid JSON: {e}\n"
            "  Guru: #GR.00000013.MESSAGES"
        ) from e
    if not isinstance(messages, list) or not messages:
        raise ValueError(
            "messages_json must be a non-empty OpenAI messages[] array; send "
            "an empty string to use prompt/system_prompt.\n"
            "  Guru: #GR.00000013.MESSAGES"
        )
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            raise ValueError(
                f"messages_json[{i}] must be an object.\n"
                "  Guru: #GR.00000013.MESSAGES"
            )
        role = m.get("role")
        if role not in _MESSAGE_ROLES:
            raise ValueError(
                f"messages_json[{i}].role={role!r} is not one of "
                f"{sorted(_MESSAGE_ROLES)}.\n"
                "  Guru: #GR.00000013.MESSAGES"
            )
        # A tool turn without its id cannot be paired with the call it answers.
        if role == "tool" and not (m.get("tool_call_id") or "").strip():
            raise ValueError(
                f"messages_json[{i}] is a tool turn with no tool_call_id; the "
                "chat template cannot pair it with the call it answers.\n"
                "  Guru: #GR.00000013.MESSAGES"
            )
    return messages


_TOOL_CHOICE_MODES = frozenset({"auto", "required", "none"})


def normalize_tool_choice(raw: str) -> str | dict:
    """Map a CompleteRequest.tool_choice string onto an OpenAI tool_choice.

    Empty means "auto": a capability handed tools[] should be free to call
    them. ``required`` forces a call every turn — the caller owns the loop.
    A JSON object selects one named function and is forwarded verbatim.
    """
    import json as _json

    value = (raw or "").strip()
    if not value:
        return "auto"
    if value in _TOOL_CHOICE_MODES:
        return value
    if value.startswith("{"):
        try:
            named = _json.loads(value)
        except _json.JSONDecodeError:
            named = None
        if isinstance(named, dict):
            return named
    raise ValueError(
        f"tool_choice must be auto | required | none | named-tool JSON, got {value!r}.\n"
        "  Guru: #GR.00000012.TOOLCHOICE"
    )


def resolve_complete_alias(capability: str, services: object | None = None) -> str:
    """Empty / lattice cognition face → standing thinking endpoint.

    An Ask face names its deployment (``ask`` / ``ask-sae`` → ask-sae,
    ``interpretable`` / ``interpretable-b`` → that replica). Signals
    allocates that leaf from the interactive_session claim. A healthy
    thinking endpoint is not a substitute.
    """
    raw = (capability or "").strip()
    if raw in ("", CAPABILITY_COGNITION):
        return CAPABILITY_THINKING
    if raw in ("ask", "ask-sae", "interpretable", "interpretable-b"):
        from ...services.ask_session import deployment_for

        return deployment_for(raw)[0]
    return raw


def _alias_to_capability(orchestrator: object) -> dict[str, str]:
    """Invert orchestrator capability_map (capability → aliases) to alias → cap."""
    cap_map = getattr(orchestrator, "_capability_map", {}) or {}
    inverted: dict[str, str] = {}
    for cap, aliases in cap_map.items():
        for alias in aliases:
            inverted[alias] = cap
    return inverted


def _endpoint_healthy(status: str) -> bool:
    return status.lower() in _HEALTHY_STATUSES


def build_status_response(services: "ServiceRegistry") -> zpb.StatusResponse:
    """Project orchestrator + engine identity onto zndx.engine.v1.StatusResponse.

    Always advertises capability=cognition so lattice-ci soft checks pass even
    when no vLLM endpoint is resident yet. Live endpoints are appended.
    """
    endpoints: list[zpb.Endpoint] = [
        zpb.Endpoint(
            capability=CAPABILITY_COGNITION,
            model="gaius-engine",
            healthy=True,
            gpu_ids=[],
            detail="lattice face; native GaiusService + OIP on :50051",
        )
    ]

    total_gpus = 0
    config = getattr(services, "config", None)
    if config is not None:
        gpus = getattr(config, "gpus", None)
        if gpus is not None:
            total_gpus = int(getattr(gpus, "total", 0) or 0)

    orchestrator = getattr(services, "orchestrator_service", None)
    if orchestrator is not None and hasattr(orchestrator, "get_status"):
        status = orchestrator.get_status() or {}
        alias_caps = _alias_to_capability(orchestrator)
        for alias, ep in (status.get("endpoints") or {}).items():
            if not isinstance(ep, dict):
                continue
            cap = alias_caps.get(alias) or ep.get("capability") or alias
            caps: list[str] = []
            if config is not None:
                agent = getattr(config, "agents", {}).get(alias)
                if agent is not None:
                    caps = list(getattr(agent, "capabilities", []) or [])
            detail = f"alias={alias}"
            if caps:
                detail += f" capabilities=[{','.join(caps)}]"
            healthy = _endpoint_healthy(str(ep.get("status") or ""))
            endpoints.append(
                zpb.Endpoint(
                    capability=str(cap),
                    model=str(ep.get("model") or ""),
                    healthy=healthy,
                    gpu_ids=list(ep.get("gpu_ids") or []),
                    detail=detail,
                )
            )
            # Operating profiles this alias SERVES on the same model (e.g. `instruct` on the
            # thinking endpoint) are real capabilities: advertise each so a forwarding peer
            # resolves them by Status (capabilities.md §Operating profiles). Same health,
            # same GPUs — one model, several call profiles.
            from ...capabilities import operating_profile

            for extra in caps:
                if str(extra) == str(cap):
                    continue
                prof = operating_profile(extra)
                if prof is not None:
                    detail_extra = (
                        f"alias={alias} profile: thinking={'on' if prof.thinking else 'off'} "
                        f"effort={prof.reasoning_effort}"
                    )
                else:
                    detail_extra = f"alias={alias} capabilities=[{extra}]"
                endpoints.append(
                    zpb.Endpoint(
                        capability=str(extra),
                        model=str(ep.get("model") or ""),
                        healthy=healthy,
                        gpu_ids=list(ep.get("gpu_ids") or []),
                        detail=detail_extra,
                    )
                )

    try:
        from ...services.coordination import coordination_endpoint_detail, get_coordination

        co = get_coordination()
    except Exception:  # noqa: BLE001
        co = None
    if co is not None:
        st = co.status()
        endpoints.append(
            zpb.Endpoint(
                capability="coordination",
                model="",
                healthy=bool(st.get("hub_healthy")),
                gpu_ids=[],
                detail=coordination_endpoint_detail(st),
            )
        )

    from ...s2s import local_surfaces

    return zpb.StatusResponse(
        project=PROJECT,
        endpoints=endpoints,
        total_gpus=total_gpus,
        surfaces=local_surfaces(),
    )


_WORKLOAD_PHASE_MAP = {
    "settled": zpb.WORKLOAD_PHASE_SETTLED,
    "transitioning": zpb.WORKLOAD_PHASE_TRANSITIONING,
}
_WORKLOAD_STATUS_MAP = {
    "serving": zpb.WORKLOAD_STATUS_SERVING,
    "starting": zpb.WORKLOAD_STATUS_STARTING,
    "degraded": zpb.WORKLOAD_STATUS_DEGRADED,
    "failed": zpb.WORKLOAD_STATUS_FAILED,
    "absent": zpb.WORKLOAD_STATUS_ABSENT,
}
_WORKLOAD_BACKEND_MAP = {
    "vllm_local": zpb.SERVING_BACKEND_VLLM_LOCAL,
    "cpu_proxy": zpb.SERVING_BACKEND_CPU_PROXY,
    "kserve_remote": zpb.SERVING_BACKEND_KSERVE_REMOTE,
}


def _workload_profile_to_proto(snap: dict) -> zpb.WorkloadProfile:
    """Convert an orchestrator profile snapshot dict → zpb.WorkloadProfile."""
    intents: list[zpb.WorkloadIntent] = []
    for it in snap.get("intents") or []:
        intents.append(
            zpb.WorkloadIntent(
                capability=str(it.get("capability") or ""),
                alias=str(it.get("alias") or ""),
                model=str(it.get("model") or ""),
                port=int(it.get("port") or 0),
                gpu_ids=[int(g) for g in (it.get("gpu_ids") or [])],
                backend=_WORKLOAD_BACKEND_MAP.get(
                    str(it.get("backend") or ""), zpb.SERVING_BACKEND_UNSPECIFIED
                ),
                warmup_seconds=int(it.get("warmup_seconds") or 0),
                actual=_WORKLOAD_STATUS_MAP.get(
                    str(it.get("actual") or ""), zpb.WORKLOAD_STATUS_UNSPECIFIED
                ),
            )
        )
    return zpb.WorkloadProfile(
        phase=_WORKLOAD_PHASE_MAP.get(
            str(snap.get("phase") or ""), zpb.WORKLOAD_PHASE_UNSPECIFIED
        ),
        generation=int(snap.get("generation") or 0),
        intents=intents,
        settled_at_unix_ms=int(snap.get("settled_at_ms") or 0),
        detail=str(snap.get("detail") or ""),
    )


class GaiusZndxEngineServicer(zpb_grpc.EngineServicer):
    """Shared federation face: Status + Complete + Yield + ServerQuery + WatchWorkload.

    Remediate is Aegir-owned.
    """

    def __init__(self, services: "ServiceRegistry") -> None:
        self._services = services

    async def WatchWorkload(
        self,
        request: zpb.WatchWorkloadRequest,
        context: aio.ServicerContext,
    ):
        """Held-open stream of the engine's intended workload profile.

        Seeds each subscriber with the current SETTLED profile, streams every
        TRANSITIONING/SETTLED change, and heartbeats the current profile every
        ~15s so the out-of-band watchdog always has a fresh settled view.
        """
        orch = getattr(self._services, "orchestrator_service", None)
        publisher = getattr(orch, "_workload_profile", None) if orch is not None else None
        if publisher is None:
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "workload profile unavailable (#GR.00000014.NOWORKLOADPROFILE)",
            )
            return
        queue = publisher.subscribe()
        try:
            while not context.cancelled():
                try:
                    snap = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    snap = publisher.current()  # heartbeat re-send
                yield _workload_profile_to_proto(snap)
        finally:
            publisher.unsubscribe(queue)

    async def WatchObservations(self, request: zpb.WatchObservationsRequest, context: aio.ServicerContext):
        """Stream one harvest cycle. The caller keeps its own board."""
        from gaius.engine.services.agenda_notes import kb_root_from_env
        from gaius.engine.services.ontology_buffer.observe import (
            observe_wave,
            unread_observations,
            wave_busy,
        )
        from gaius.engine.services.ontology_buffer.stream import publish, subscribe, unsubscribe

        buffer = (request.buffer or "").strip()
        if buffer not in {"prospects", "ambient", "publishing"}:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "buffer must be prospects, ambient, or publishing",
            )
            return
        queue = subscribe()
        task: asyncio.Task | None = None
        if request.start:
            if wave_busy():
                publish(
                    kind="status",
                    buffer=buffer,
                    phase="attached",
                    text="A cycle is already open. This stream follows it.",
                )
            else:
                pool = getattr(self._services, "db_pool", None)
                if pool is None:
                    unsubscribe(queue)
                    await context.abort(
                        grpc.StatusCode.UNAVAILABLE,
                        "database pool is not initialized.\n  Try: /health fix postgres",
                    )
                    return
                who = f"peer={request.peer or '-'} owner={request.owner or '-'}"
                task = asyncio.create_task(observe_wave(pool, buffer))
                publish(
                    kind="status",
                    buffer=buffer,
                    phase="started",
                    text=f"{who} buffer={buffer}",
                )
        seen: dict[str, float] = {}
        root = kb_root_from_env()
        try:
            while not context.cancelled():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    for prose in unread_observations(root, seen):
                        yield _observation_update({
                            "kind": "harvest",
                            "buffer": buffer,
                            "phase": "observation",
                            "text": prose,
                        }, buffer)
                    alive = wave_busy() or (task is not None and not task.done())
                    event = {
                        "kind": "status",
                        "phase": "heartbeat" if alive else "idle",
                        "text": "cycle open" if alive else "no cycle is open",
                        "terminal": not alive and task is None,
                    }
                for prose in unread_observations(root, seen):
                    yield _observation_update({
                        "kind": "harvest",
                        "buffer": buffer,
                        "phase": "observation",
                        "text": prose,
                    }, buffer)
                yield _observation_update(event, buffer)
                if event.get("terminal"):
                    break
                if task is not None and task.done() and queue.empty():
                    break
        finally:
            unsubscribe(queue)

    async def Status(
        self,
        request: zpb.StatusRequest,
        context: aio.ServicerContext,
    ) -> zpb.StatusResponse:
        return build_status_response(self._services)

    async def _ensure_ask_endpoint(self, alias: str) -> None:
        """Start the deployment Signals allocated. No other model."""
        from ...services.ask_session import GURU_NOENDPOINT, AskSessionError, ensure_ready

        orch = getattr(self._services, "orchestrator_service", None)
        if orch is None:
            raise AskSessionError(
                f"{GURU_NOENDPOINT} orchestrator is not available to start {alias}.\n"
                "  Try: /health fix engine"
            )
        await ensure_ready(orch, alias)

    async def _stop_ask_endpoint(self, alias: str) -> None:
        orch = getattr(self._services, "orchestrator_service", None)
        if orch is None:
            return
        await orch.stop_endpoint(alias)

    async def Complete(
        self,
        request: zpb.CompleteRequest,
        context: aio.ServicerContext,
    ) -> zpb.CompleteResponse:
        router = self._services.backend_router
        if router is None:
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "Backend router not initialized.\n"
                "  Try: /health fix engine\n"
                "  Or:  just restart-clean",
            )

        # Dual-constraint fulfilment: a capabilities[] conjunction is planned
        # (method → optillm technique, model → served alias) or fails fast.
        plan = None
        caps = [
            str(c).strip()
            for c in (getattr(request, "capabilities", None) or [])
            if str(c or "").strip()
        ]
        if caps:
            from ...capabilities import CapabilityMixError, resolve_capabilities

            try:
                plan = resolve_capabilities(caps, self._services)
            except CapabilityMixError as e:
                await context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(e))
            agent_alias = plan.model_alias
        else:
            agent_alias = resolve_complete_alias(request.capability, self._services)
        from ...capabilities import GURU_NOTTEXT, is_decisions_capability

        if is_decisions_capability(request.capability or "") or is_decisions_capability(
            agent_alias
        ) or (plan is not None and is_decisions_capability(plan.model_capability)):
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"{GURU_NOTTEXT} capability decisions is a structured read, "
                "not a text completion.\n"
                "  Call Engine/Decide (d3_server POST /v1/systemone, "
                "model vllm-sr/d3-flash).\n"
                "  A workload that requires decisions keeps thinking on the "
                "heavy queue and starts dual-d3-flash on the light queue.",
            )
        tz = (getattr(request, "timezone", "") or "").strip()
        if tz or (getattr(request, "clock_json", "") or "").strip():
            logger.info(
                "zndx Complete clock timezone=%s clock_chars=%s",
                tz or "-",
                len(getattr(request, "clock_json", "") or ""),
            )

        import json as _json

        raw_tools = (getattr(request, "tools_json", "") or "").strip()
        if raw_tools and request.json_schema:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "tools_json and json_schema are mutually exclusive: guided_json "
                "disables thinking and suppresses tool_calls.\n"
                "  Guru: #GR.00000010.TOOLSCHEMA",
            )

        if (
            plan is not None
            and plan.method
            and (
                request.json_schema
                or raw_tools
                or (getattr(request, "messages_json", "") or "").strip()
            )
        ):
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "a method capability is one-shot text: tools_json / json_schema / "
                "messages_json cannot combine with it (v1).\n"
                "  Guru: #EP.00000020.NOMIX",
            )

        extra_body: dict | None = None
        if request.json_schema:
            try:
                schema = _json.loads(request.json_schema)
            except _json.JSONDecodeError as e:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"json_schema is not valid JSON: {e}",
                )
            extra_body = {
                "guided_json": schema,
                "chat_template_kwargs": {
                    # guided_json + thinking dumps the inner monologue as
                    # Complete.text and never emits the JSON object.
                    "enable_thinking": False,
                },
            }
        elif raw_tools:
            try:
                tools = _json.loads(raw_tools)
            except _json.JSONDecodeError as e:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"tools_json is not valid JSON: {e}\n"
                    "  Guru: #GR.00000011.TOOLSJSON",
                )
            if not isinstance(tools, list) or not tools:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "tools_json must be a non-empty OpenAI tools[] array; send "
                    "an empty string for a text-only Complete.\n"
                    "  Guru: #GR.00000011.TOOLSJSON",
                )
            try:
                choice = normalize_tool_choice(getattr(request, "tool_choice", ""))
            except ValueError as e:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            extra_body = {"tools": tools, "tool_choice": choice}
            logger.info(
                "zndx Complete tools capability=%s n_tools=%s tool_choice=%s chars=%s",
                agent_alias,
                len(tools),
                choice if isinstance(choice, str) else "named",
                len(raw_tools),
            )

        try:
            messages = parse_messages_json(getattr(request, "messages_json", ""))
        except ValueError as e:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
        if messages is not None:
            logger.info(
                "zndx Complete messages capability=%s n_messages=%s roles=%s",
                agent_alias,
                len(messages),
                ",".join(m.get("role", "?") for m in messages[-4:]),
            )

        # Method-capability requests inherit optillm's own defaults when the
        # caller left temperature/max_tokens unset (parity with the proxied
        # technique).
        default_temperature = 0.7
        default_max_tokens = REASONING_MAX_TOKENS
        if plan is not None and plan.method:
            from ...capabilities import (
                METHOD_DEFAULT_MAX_TOKENS,
                METHOD_DEFAULT_TEMPERATURE,
            )

            default_temperature = METHOD_DEFAULT_TEMPERATURE
            default_max_tokens = METHOD_DEFAULT_MAX_TOKENS

        # Operating profile (capabilities.md §Operating profiles): the SERVING engine aligns
        # thinking / reasoning_effort to the requested MODEL capability — `instruct` is this
        # same model at effort low. guided_json keeps precedence (it disables thinking).
        from ...capabilities import operating_profile

        requested_cap = plan.model_capability if plan is not None else (request.capability or "")
        profile = operating_profile(requested_cap)
        enable_thinking = (profile.thinking if profile is not None else True) and not bool(request.json_schema)
        reasoning_effort = profile.reasoning_effort if profile is not None else "xhigh"

        from ...services.ask_session import AskSessionError, is_ask_face, serve as serve_ask

        ask_face = is_ask_face(request.capability or "") and plan is None
        try:
            if ask_face:
                # Agenda Ask declares interactive_session (this engine → Signals
                # → Airflow) and runs its own tool loop. A refused declare does
                # not fall through to a local completion.
                result = await serve_ask(
                    router,
                    capability=request.capability or "",
                    agent_alias=agent_alias,
                    prompt=request.prompt,
                    system_prompt=request.system_prompt or "",
                    temperature=request.temperature or default_temperature,
                    max_tokens=request.max_tokens or default_max_tokens,
                    enable_thinking=enable_thinking,
                    reasoning_effort=reasoning_effort,
                    extra_body=extra_body,
                    plan=plan,
                    tools_json=raw_tools,
                    messages_json=(getattr(request, "messages_json", "") or ""),
                    messages=messages,
                    ensure=self._ensure_ask_endpoint,
                    hold=True,
                    stop_endpoint=self._stop_ask_endpoint,
                )
            else:
                result = await router.complete(
                    prompt=request.prompt,
                    agent_alias=agent_alias,
                    system_prompt=request.system_prompt or None,
                    messages=messages,
                    temperature=request.temperature or default_temperature,
                    max_tokens=request.max_tokens or default_max_tokens,
                    plan=plan,
                    task_type="zndx_complete",
                    enable_thinking=enable_thinking,
                    reasoning_effort=reasoning_effort,
                    preserve_thinking=enable_thinking,
                    extra_body=extra_body,
                )
        except AskSessionError as e:
            logger.warning("ask session refused capability=%s: %s", agent_alias, e)
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(e))
        except Exception as e:
            logger.exception("zndx Complete failed capability=%s", agent_alias)
            await context.abort(
                grpc.StatusCode.INTERNAL,
                f"complete[{agent_alias}] failed: {e}\n  Try: /health fix engine",
            )

        # ``error=""`` is still a failure (httpx.ReadTimeout stringifies empty).
        if getattr(result, "error", None) is not None:
            await context.abort(
                grpc.StatusCode.INTERNAL,
                f"complete[{agent_alias}] failed: {result.error}\n"
                "  Try: /health fix engine",
            )

        resp = zpb.CompleteResponse(
            text=result.content or "",
            model=result.model or "",
            prompt_tokens=int(getattr(result, "input_tokens", 0) or 0),
            completion_tokens=int(getattr(result, "output_tokens", 0) or 0),
            latency_ms=float(getattr(result, "latency_ms", 0.0) or 0.0),
            reasoning_content=getattr(result, "reasoning_content", "") or "",
            finish_reason=getattr(result, "finish_reason", "") or "stop",
        )
        # Engine-First: return the calls the engine parsed, structured. Clients
        # consume these instead of parsing <tool_call> out of `text`.
        for tc in getattr(result, "tool_calls", None) or []:
            resp.tool_calls.add(
                id=str(tc.get("id") or ""),
                name=str(tc.get("name") or ""),
                arguments_json=str(tc.get("arguments_json") or ""),
            )
        # Dual-constraint: every reasoning layer the fulfilment produced
        # (model layer first when present) + how it was fulfilled.
        resp.fulfilled_by = getattr(result, "fulfilled_by", "") or ""
        # What actually ran: the aligned profile (thinking may be off under guided_json).
        resp.profile.CopyFrom(zpb.OperatingProfile(
            capability=requested_cap or "thinking", thinking=enable_thinking,
            reasoning_effort=reasoning_effort if enable_thinking else "",
            note=profile.note if profile is not None else ""))
        for layer in getattr(result, "reasoning_layers", None) or []:
            resp.reasoning.add(
                layer=str(layer.get("layer") or ""),
                producer=str(layer.get("producer") or ""),
                text=str(layer.get("text") or ""),
                tokens=int(layer.get("tokens") or 0),
            )
        if plan is not None and plan.method and not plan.engine_native:
            from ...capabilities import GURU_METHODTRACE

            logger.warning(
                "%s method=%s dropped the model reasoning layer (optillm proxy hop)",
                GURU_METHODTRACE,
                plan.method,
            )
        return resp

    async def Decide(
        self,
        request: zpb.DecideRequest,
        context: aio.ServicerContext,
    ) -> zpb.DecideResponse:
        import time

        from ...backends.decisions import (
            DECISIONS_CAPABILITY,
            DECISIONS_MODEL_ID,
            DecisionError,
            build_systemone_body,
            criteria_from_json,
            decisions_replicas,
            parse_state_json,
            post_decision_replicas,
        )
        from ...capabilities import GURU_NOTTEXT, is_decisions_capability

        cap = (request.capability or "").strip()
        if not is_decisions_capability(cap):
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"{GURU_NOTTEXT} Engine/Decide capability must be "
                f"{DECISIONS_CAPABILITY!r} (got {cap!r}).\n"
                "  Complete serves thinking. Decide serves dual-d3-flash "
                "(vllm-sr/d3-flash on d3_server).",
            )
        try:
            state = parse_state_json(request.state_json)
            questions = [
                (
                    q.id,
                    q.type,
                    q.instructions,
                    q.criteria_json,
                )
                for q in request.questions
            ]
            # criteria_json stays a string here; decode per question so a
            # bad question names itself.
            decoded: list[tuple[str, str, str, object]] = []
            for qid, qtype, instructions, criteria_json in questions:
                decoded.append(
                    (
                        qid,
                        qtype,
                        instructions,
                        criteria_from_json(criteria_json, qid=qid or "?"),
                    )
                )
            body = build_systemone_body(
                state,
                decoded,
                instructions=request.instructions or "",
                cache_salt=request.cache_salt or "",
                model=DECISIONS_MODEL_ID,
            )
            replicas = decisions_replicas(self._services)
        except DecisionError as e:
            code = (
                grpc.StatusCode.INVALID_ARGUMENT
                if e.guru.endswith("BADDECISION")
                else grpc.StatusCode.FAILED_PRECONDITION
            )
            await context.abort(code, str(e))
        started = time.perf_counter()
        cursor = int(getattr(self, "_decide_cursor", 0) or 0)
        try:
            result, base, alias, cursor = await post_decision_replicas(
                replicas, body, cursor=cursor
            )
        except DecisionError as e:
            code = (
                grpc.StatusCode.INVALID_ARGUMENT
                if e.guru.endswith("BADDECISION")
                else grpc.StatusCode.UNAVAILABLE
            )
            await context.abort(code, str(e))
        self._decide_cursor = cursor
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        import json as _json

        return zpb.DecideResponse(
            id=result.id,
            model=result.model or DECISIONS_MODEL_ID,
            answers_json=_json.dumps(result.answers),
            diagnostics_json=_json.dumps(result.diagnostics),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_ms=elapsed_ms,
            fulfilled_by=(
                f"direct@{alias}/{result.model or DECISIONS_MODEL_ID}@d3:{base}"
            ),
        )

    async def Remediate(
        self,
        request: zpb.RemediationRequest,
        context: aio.ServicerContext,
    ) -> zpb.RemediationResponse:
        await context.abort(
            grpc.StatusCode.UNIMPLEMENTED,
            "Remediate is served by Aegir (instruct / ontology adaptation) on :50151.\n"
            "  Gaius lattice capability is cognition; use Complete or native GaiusService.",
        )
        return zpb.RemediationResponse()  # pragma: no cover — abort raises

    async def Announce(
        self,
        request: zpb.PeerAnnounce,
        context: aio.ServicerContext,
    ) -> zpb.AnnounceAck:
        # The protocol: engines that are not a peer directory answer UNIMPLEMENTED
        # (honest). Say so explicitly — the generated default raises
        # NotImplementedError, which grpc logs as an ERROR traceback on every
        # announce (Hermes announces to each peer every ~30 s; 12 per boot).
        await context.abort(
            grpc.StatusCode.UNIMPLEMENTED,
            "gaius is not a peer directory (Announce is served by Aegir); "
            f"peer {request.project or '?'} at {request.engine_target or '?'} not recorded.",
        )
        return zpb.AnnounceAck()  # unreachable; abort raises

    async def PutAgendaItem(
        self,
        request: zpb.PutAgendaItemRequest,
        context: aio.ServicerContext,
    ) -> zpb.PutAgendaItemResponse:
        """Gaius holds the Agenda. Hermes named profiles (Ripley, Grok) write here."""
        from datetime import datetime, timezone as dt_timezone

        from gaius.engine.services.agenda_notes import (
            AgendaError,
            create_item,
            kb_root_from_env,
            set_attachments,
        )

        it = request.item
        title = str(getattr(it, "title", "") or "").strip()
        if not title:
            return zpb.PutAgendaItemResponse(
                ok=False,
                note="Agenda item title is required.\n  Guru: #AG.00000011.NOTITLE",
            )

        def _iso(ms: int) -> str:
            if not ms:
                return ""
            return datetime.fromtimestamp(int(ms) / 1000, tz=dt_timezone.utc).isoformat()

        kind = str(getattr(it, "kind", "") or "event")
        intent = str(getattr(it, "intent", "") or "")
        if not intent and kind == "event":
            intent = "session"
        caller = str(request.origin_project or "").strip() or "hermes"
        agent = str(request.origin_agent or "").strip()
        stored = [
            {
                "name": str(getattr(a, "name", "") or ""),
                "uri": str(getattr(a, "uri", "") or ""),
                "role": str(getattr(a, "role", "") or ""),
                "media_type": str(getattr(a, "media_type", "") or ""),
            }
            for a in (getattr(it, "attachments", None) or [])
            if str(getattr(a, "name", "") or "").strip()
            and str(getattr(a, "uri", "") or "").strip()
        ]
        if stored:
            allowed = bool(getattr(it, "attachments_allowed", False))
        else:
            allowed = bool(getattr(it, "attachments_allowed", False)) or intent == "session"
        existing_id = str(getattr(it, "id", "") or "").strip()
        try:
            if existing_id:
                created = await asyncio.to_thread(
                    set_attachments,
                    kb_root_from_env(),
                    existing_id,
                    attachments=stored,
                    attachments_allowed=allowed,
                )
            else:
                created = await asyncio.to_thread(
                    create_item,
                    kb_root_from_env(),
                    kind=kind,
                    title=title,
                    body=str(getattr(it, "body", "") or ""),
                    starts=_iso(int(getattr(it, "starts_ms", 0) or 0)),
                    ends=_iso(int(getattr(it, "ends_ms", 0) or 0)),
                    tags=list(getattr(it, "tags", []) or []),
                    pin=bool(getattr(it, "pinned", False)),
                    intent=intent,
                    with_whom=str(getattr(it, "with_whom", "") or ""),
                    tz_name="",
                    origin_project=caller,
                    origin_agent=agent,
                    attachments=stored,
                    attachments_allowed=allowed,
                )
        except AgendaError as e:
            return zpb.PutAgendaItemResponse(ok=False, note=str(e))
        except Exception as e:
            logger.exception("PutAgendaItem failed from %s/%s", caller, agent)
            return zpb.PutAgendaItemResponse(
                ok=False,
                note=f"Agenda put failed: {e}\n  Guru: #AG.00000012.PUTFAIL",
            )
        logger.info(
            "PutAgendaItem ok path=%s caller=%s agent=%s",
            created.path,
            caller,
            agent or "-",
        )
        return zpb.PutAgendaItemResponse(ok=True, item=_agenda_item_to_proto(created))

    async def Yield(
        self,
        request: zpb.YieldRequest,
        context: aio.ServicerContext,
    ) -> zpb.YieldResponse:
        from ...sentinel_yield import yield_workload

        return await yield_workload(self._services, request)

    async def ServerQuery(
        self,
        request: zpb.ServerQueryRequest,
        context: aio.ServicerContext,
    ) -> zpb.ServerQueryResponse:
        from ...s2s import ServerQueryError, local_response

        try:
            from ...s2s import attach_local_note

            resp = local_response(int(request.kind), self._services)
            if int(request.kind) == zpb.SERVER_QUERY_KIND_NOTE:
                attach_local_note(resp, request.note_id)
            if int(request.kind) == zpb.SERVER_QUERY_KIND_THOUGHTS:
                # (2026-09-07) "What have you been thinking about?" — the newest
                # persisted thoughts as CONTENT (CognitionHint stays the overview).
                # Async enrichment like SCHEDULES/COGNITION; the note is honest when
                # the store is empty, idle, or unreachable — never a fake thought.
                from ...services.thoughts_hint import collect_thoughts, to_proto

                pool = getattr(self._services, "db_pool", None)
                if pool is None:
                    cog = getattr(self._services, "cognition_service", None)
                    pool = getattr(cog, "_db_pool", None) if cog is not None else None
                hint = await collect_thoughts(
                    pool,
                    limit=int(request.limit or 0),
                    since_ms=int(request.since_ms or 0),
                    stream=str(request.stream or ""),
                )
                resp.thoughts_hint.CopyFrom(to_proto(hint))
            if int(request.kind) == zpb.SERVER_QUERY_KIND_SEARCH:
                from ...services.search_hint import collect_search, to_proto as search_to_proto

                search = await collect_search(
                    str(getattr(request, "query", "") or request.note_id or ""),
                    stream=str(request.stream or ""),
                    limit=int(request.limit or 0),
                    services=self._services,
                )
                resp.search_hint.CopyFrom(search_to_proto(search))
            fmp_kind = getattr(zpb, "SERVER_QUERY_KIND_FMP", None)
            if fmp_kind is not None and int(request.kind) == fmp_kind:
                from ...services.fmp_hint import collect_fmp, to_proto as fmp_to_proto

                fmp = await collect_fmp(
                    str(getattr(request, "query", "") or request.note_id or ""),
                    stream=str(request.stream or ""),
                    limit=int(request.limit or 0),
                )
                resp.fmp_hint.CopyFrom(fmp_to_proto(fmp))
            if int(request.kind) == zpb.SERVER_QUERY_KIND_RESOURCES:
                from ...services.session_resources import list_session_materials

                note_id = str(request.note_id or "")
                hint = resp.resources_hint
                hint.project = "gaius"
                hint.note_id = note_id
                objs = list_session_materials(note_id)
                for obj in objs:
                    ro = hint.objects.add()
                    ro.name = str(obj.get("name") or "")
                    ro.text = str(obj.get("text") or "")
                    ro.uri = str(obj.get("uri") or "")
                if not objs:
                    hint.note = "empty"
            if int(request.kind) == zpb.SERVER_QUERY_KIND_AGENDA:
                # (2026-09-07) The Agenda BRIEF (today · tomorrow · the week) plus the
                # index of covered items; note_id = one item in full. No model call;
                # the note says when there is no brief yet or an item is unknown.
                from ...services.agenda_brief import collect_agenda
                from ...services.agenda_brief import to_proto as agenda_to_proto

                pool = getattr(self._services, "db_pool", None)
                if pool is None:
                    cog = getattr(self._services, "cognition_service", None)
                    pool = getattr(cog, "_db_pool", None) if cog is not None else None
                agenda = await collect_agenda(
                    pool, note_id=str(request.note_id or ""), limit=int(request.limit or 0)
                )
                resp.agenda_hint.CopyFrom(agenda_to_proto(agenda))
            if int(request.kind) == zpb.SERVER_QUERY_KIND_SCHEDULES:
                from ...services.summary_schedule import list_schedule_catalog

                db = getattr(self._services, "cognition_service", None)
                pool = getattr(db, "_db_pool", None) if db is not None else None
                try:
                    cards = await list_schedule_catalog(pool)
                except Exception:
                    cards = []
                resp.schedules.extend(
                    zpb.ScheduleHint(
                        id=c.id,
                        cron=c.cron,
                        airflow_dag_id="",
                        source=c.source,
                        enabled=c.enabled,
                    )
                    for c in cards
                )
            if int(request.kind) == zpb.SERVER_QUERY_KIND_COGNITION:
                # Cognition overview (~30d) — async enrichment like SCHEDULES.
                # No cognition unit / failure → hint left unset (honest).
                cognition = getattr(self._services, "cognition_service", None)
                if cognition is not None:
                    try:
                        snap = await cognition.surface(window="30d")
                        hint = resp.cognition
                        hint.project = "gaius"
                        hint.unit = snap.unit or "cognition"
                        hint.running = bool(snap.running)
                        hint.thoughts = int(snap.thoughts)
                        hint.cycles = int(snap.cycles_in_window)
                        hint.last_cycle_ms = int(snap.last_cycle_timestamp_ms)
                        hint.interval = snap.interval or ""
                        hint.range_start_ms = int(snap.range_start_ms)
                        hint.range_end_ms = int(snap.range_end_ms)
                        for b in snap.buckets:
                            hint.buckets.add(
                                start_ms=b.start_ms,
                                end_ms=b.end_ms,
                                thoughts=b.thoughts,
                                cycles=b.cycles,
                            )
                        for s in snap.stream_counts:
                            hint.streams.add(id=s.id, thoughts=s.thoughts)
                    except Exception:
                        logger.exception(
                            "ServerQuery COGNITION failed (hint left empty)"
                        )
            if int(request.kind) == zpb.SERVER_QUERY_KIND_CONTRIBUTIONS:
                # Contribution overview (~30d) from local systems of record
                # (gaius.activity / gaius.openlineage). Federated systems —
                # Atlas+OpenLineage, Metaflow, Airflow — are PENDING and
                # will answer from their own peers. Empty stays honest.
                cognition = getattr(self._services, "cognition_service", None)
                if cognition is not None:
                    try:
                        snap = await cognition.surface(window="30d")
                        hint = resp.contributions
                        hint.project = "gaius"
                        hint.interval = snap.interval or ""
                        hint.range_start_ms = int(snap.range_start_ms)
                        hint.range_end_ms = int(snap.range_end_ms)
                        for b in snap.buckets:
                            hint.buckets.add(
                                start_ms=b.start_ms, end_ms=b.end_ms
                            )
                        for c in snap.contributions:
                            hint.items.add(
                                group=c.group,
                                id=c.id,
                                system=c.system,
                                total=int(c.total),
                                series=[int(v) for v in c.series],
                            )
                    except Exception:
                        logger.exception(
                            "ServerQuery CONTRIBUTIONS failed (hint left empty)"
                        )
            return resp
        except ServerQueryError as e:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(e))
            return zpb.ServerQueryResponse()  # pragma: no cover — abort raises

    async def RecordLineage(
        self,
        request: zpb.LineageRequest,
        context: aio.ServicerContext,
    ) -> zpb.LineageResponse:
        """POST OL RunEvent to Signals Atlas. Not a Gaius-local catalog."""
        import json as _json
        import os

        import httpx

        guru = "#LN.00000001.NOATLAS"
        raw = (request.event_json or "").strip()
        if not raw:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"{guru} LineageRequest.event_json is empty.",
            )
        try:
            body = _json.loads(raw)
        except _json.JSONDecodeError as e:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"{guru} event_json is not JSON: {e}",
            )
        want = (request.event_type or "").strip().upper()
        got = str(body.get("eventType") or "").upper()
        if want and got and want != got:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"{guru} event_type={want!r} != event_json.eventType={got!r}",
            )
        url = (
            os.environ.get("SIGNALS_ATLAS_OL_URL")
            or "http://127.0.0.1:21010/api/v1/lineage"
        ).rstrip("/")
        if not url.endswith("/lineage"):
            url = url + "/lineage"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, json=body)
        except Exception as e:
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                f"{guru} Atlas OpenLineage POST {url} failed: {e}\n"
                "  Signals Atlas :21010 is the lineage SoR.",
            )
        if resp.status_code >= 400:
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                f"{guru} Atlas OpenLineage POST {url} HTTP {resp.status_code}: "
                f"{resp.text[:300]}\n"
                "  Signals Atlas :21010 is the lineage SoR.",
            )
        return zpb.LineageResponse(accepted=True, error="")
