"""Overwatch: the ACP + Grok judgement capability — its own capability,
distinct from Nautilus (the model-free watcher that escalates here).
Structurally immune to local-model outages.

Overwatch is invoked event-driven (never cron) when Nautilus fires a
trigger whose question deterministic verification cannot settle.

Independence properties (the load-bearing part):
- ``JUDGE_AGENT = "grok"`` is a FROZEN constant — never
  ``load_acp_agent_selection()``. The ACP default is the local
  prime-agent harness on the engine facade at 127.0.0.1:9890
  (Engine/Complete). Judging through that facade is the circular
  dependency that failed on 2026-09-01 when the incident under
  diagnosis WAS the thinking endpoint.
- Preflight requires the subscription credential (~/.grok/auth.json or
  XAI_API_KEY). Absent → FAIL CLOSED: record judge_unavailable, take no
  action, never fall back to thinking. Detection is unaffected.
- Contract-gated verdict: exactly one JSON object
  ``{in_contract, diagnosis, recommended_action, confidence}``.
  ``in_contract=true → recommend nothing`` is a first-class outcome.
  Malformed/missing JSON → judge_error, no action, no default-to-success.
- The judge is a scored forecaster: every verdict is recorded as a
  ``judge:overwatch-grok`` forecast in the efficacy ledger and resolved
  by subsequent deterministic observations or operator gold.

Autonomy: v1 is ``monitor`` (record + report). ``propose`` wiring exists
via the aiops approval machinery; promotion is gated on the judge's OWN
ledger calibration (n>=10 resolved, Brier < 0.25) — the system eating
its own dogfood.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from typing import Any
from gaius.core.budgets import (
    BUFFER_SUITE_ADAPTS_PER_DAY,
    EXTERNAL_MAX_TOKENS,
    JUDGE_CONSULTS_PER_DAY,
    RUBRIC_JUDGMENTS_PER_DAY,
)

logger = logging.getLogger(__name__)

# FROZEN. Not configurable by env or config the judge's own actions could
# reach (the PROVIDER_AFFECTING_KEYS discipline from Atelier).
JUDGE_AGENT = "grok"

MAX_JUDGE_INVOCATIONS_PER_DAY = JUDGE_CONSULTS_PER_DAY

# Objective rubric judgments (LLM-as-Judge on the final surfaced result)
# have their own budget so they never starve trigger consultations.
MAX_RUBRIC_JUDGMENTS_PER_DAY = RUBRIC_JUDGMENTS_PER_DAY

VERDICT_KEYS = {"in_contract", "diagnosis", "recommended_action", "confidence"}

RUBRIC_VERDICT_KEYS = {"sufficient", "items", "note", "confidence"}

ALLOWED_ACTIONS = {
    "none",
    "report",
    "propose_restart_endpoint",
    "propose_restart_engine",
    "propose_config_change",
    "propose_escalate_github",
    "propose_session_repair",
}


class OverwatchJudge:
    """Wraps one event-driven ACP+Grok consultation."""

    def __init__(self) -> None:
        self._invocations_today = 0
        self._rubric_today = 0
        self._adapt_today = 0
        self._counter_date: date = date.today()

    def _roll_date(self) -> None:
        today = date.today()
        if today != self._counter_date:
            self._counter_date = today
            self._invocations_today = 0
            self._rubric_today = 0
            self._adapt_today = 0

    def _budget_ok(self) -> bool:
        self._roll_date()
        return self._invocations_today < MAX_JUDGE_INVOCATIONS_PER_DAY

    def _rubric_budget_ok(self) -> bool:
        self._roll_date()
        return self._rubric_today < MAX_RUBRIC_JUDGMENTS_PER_DAY

    @staticmethod
    def preflight() -> str | None:
        """Fail-closed availability check. Returns an error string when
        the grok subscription path is unavailable, else None."""
        try:
            from gaius.acp.client import resolve_acp_agent

            resolve_acp_agent(JUDGE_AGENT)
            return None
        except Exception as e:  # noqa: BLE001 — the reason is the payload
            return str(e)

    async def consult(
        self,
        trigger: str,
        scope: str,
        detail: str,
        snapshot_markdown: str,
        ledger_report: list[dict[str, Any]],
        healing_context: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """One consultation. Returns a judge event payload; never raises.

        Outcomes: {"status": "verdict", "verdict": {...}} |
                  {"status": "judge_unavailable", "reason": ...} |
                  {"status": "judge_error", "reason": ...} |
                  {"status": "budget_exhausted"}
        """
        if not self._budget_ok():
            logger.warning(
                "#OW.00000003.BUDGET judge budget exhausted "
                f"({MAX_JUDGE_INVOCATIONS_PER_DAY}/day) — detection continues"
            )
            return {"status": "budget_exhausted"}

        unavailable = self.preflight()
        if unavailable is not None:
            logger.warning(
                f"#OW.00000001.JUDGEDOWN grok judge unavailable — fail "
                f"closed, NO thinking fallback: {unavailable}"
            )
            return {"status": "judge_unavailable", "reason": unavailable}

        self._invocations_today += 1
        prompt = self._build_prompt(
            trigger, scope, detail, snapshot_markdown, ledger_report,
            healing_context or [],
        )

        try:
            from gaius.acp import ACPConfig, GaiusACPClient

            config_kwargs: dict[str, Any] = {
                "agent": JUDGE_AGENT,
                "auto_approve_terminal": False,
                "auto_approve_fs": False,
                "include_gaius_mcp": False,
            }
            opening_root = None
            # Rough cut of Overwatch optimizing the prime-agent forge.
            # A near-future pass will let Grok fully optimize tiered
            # buffer understanding and ontology enhancements. This
            # branch only reads the aperture and the gate, and installs
            # a sealed opening.
            if trigger == "buffer_consolidation":
                from gaius.engine.services.agenda_notes import kb_root_from_env
                from gaius.engine.services.ontology_buffer.ground import repo_root
                from gaius.engine.services.ontology_buffer.trace import (
                    read_roots,
                    trace_mcp_config,
                )

                repo = repo_root()
                opening_root = kb_root_from_env()
                config_kwargs["working_directory"] = str(repo)
                config_kwargs["mcp_config"] = trace_mcp_config(str(repo))
                config_kwargs["fs_read_roots"] = [
                    str(path) for path in read_roots(repo, opening_root)
                ]
                config_kwargs["fs_write_roots"] = [
                    str(opening_root / "current" / "aperture" / "framing")
                ]
            async with GaiusACPClient(ACPConfig(**config_kwargs)) as client:
                response = await client.prompt(message=prompt)
        except Exception as e:  # noqa: BLE001 — recorded, never masked
            logger.warning(f"#OW.00000002.JUDGEERR judge consultation failed: {e}")
            return {"status": "judge_error", "reason": str(e)[:500]}

        verdict = self._parse_verdict(response or "")
        if verdict is None:
            logger.warning(
                "#OW.00000002.JUDGEERR judge returned no parseable verdict "
                "JSON — no action, no default-to-success; reply tail: %r",
                (response or "")[-400:],
            )
            return {
                "status": "judge_error",
                "reason": "no parseable verdict JSON",
                "raw_tail": (response or "")[-400:],
            }
        if trigger == "buffer_consolidation":
            stamp = str(verdict.get("opening_stamp") or "").strip()
            if not verdict.get("framing") or not stamp or opening_root is None:
                logger.warning(
                    "#OW.00000002.JUDGEERR harvest verdict named no framing "
                    "intervention; reply tail: %r",
                    (response or "")[-400:],
                )
                return {
                    "status": "judge_error",
                    "reason": "harvest verdict had no framing intervention",
                    "raw_tail": (response or "")[-400:],
                }
            try:
                from gaius.engine.services.ontology_buffer.alert import accept_opening

                accept_opening(opening_root, stamp)
            except Exception as exc:  # noqa: BLE001 — recorded, never installed
                logger.warning(
                    "#OW.00000002.JUDGEERR harvest opening was not installed: %s",
                    exc,
                )
                return {
                    "status": "judge_error",
                    "reason": str(exc)[:500],
                    "raw_tail": (response or "")[-400:],
                }

        await self._record_forecast(trigger, scope, verdict)
        return {"status": "verdict", "verdict": verdict}

    async def judge_rubric(
        self,
        objective: str,
        surface: str,
        rubric: str,
        artifacts: list[tuple[str, str]],
    ) -> dict[str, Any]:
        """LLM-as-Judge FINAL CALL on an objective's surfaced result.

        The judge reasons about the artifact the user actually receives,
        against the objective's explicit quality rubric, and renders the
        verdict that resolves the forecast chain (Brier propagation
        follows this call). Fail-closed: unavailable/budget/error never
        falls back to a local model.

        Outcomes mirror consult():
            {"status": "verdict", "verdict": {sufficient, items, note,
             confidence}} | judge_unavailable | judge_error |
            budget_exhausted
        """
        if not self._rubric_budget_ok():
            logger.warning(
                "#OW.00000003.BUDGET rubric judge budget exhausted "
                f"({MAX_RUBRIC_JUDGMENTS_PER_DAY}/day) — objective gate "
                "records an error verdict, never a default"
            )
            return {"status": "budget_exhausted"}

        unavailable = self.preflight()
        if unavailable is not None:
            logger.warning(
                f"#OW.00000001.JUDGEDOWN grok judge unavailable — fail "
                f"closed, NO thinking fallback: {unavailable}"
            )
            return {"status": "judge_unavailable", "reason": unavailable}

        self._rubric_today += 1
        blocks = "\n\n".join(
            f"--- {name} ---\n{text[:4000]}" for name, text in artifacts[:5]
        )
        prompt = f"""You are the Gaius Overwatch judge — an INDEPENDENT reviewer running
on Grok, deliberately outside the local model stack. This is an
OBJECTIVE RUBRIC judgment (LLM-as-Judge): you make the FINAL CALL on
whether the final surfaced result the user receives is sufficient to
the task. Internal checks and local-model scores are forecasts that
will be Brier-scored against your call.

OBJECTIVE: {objective}
USER SURFACE: {surface}

QUALITY RUBRIC (score each item 0 or 1 over the artifact set):
{rubric}

ARTIFACTS (verbatim — what the user actually receives):
{blocks}

Rules:
- Judge ONLY what is in front of you: the artifact text, never the
  machinery that produced it.
- sufficient=true means a reader opening these artifacts is adequately
  served for the objective's task; hollow, malformed, or padded
  content is NOT sufficient.
- Your FINAL message must be exactly one JSON object and nothing after it
  — no prose, no code fence, no trailing commentary. Reasoning before it
  is fine; the object must be last and complete:
{{"sufficient": bool, "items": {{"<rubric item>": 0 or 1, ...}},
 "note": "one line", "confidence": 0.0-1.0}}"""

        try:
            from gaius.acp import ACPConfig, GaiusACPClient

            async with GaiusACPClient(
                ACPConfig(
                    agent=JUDGE_AGENT,
                    auto_approve_terminal=False,  # judge reads, never mutates
                    auto_approve_fs=False,
                    include_gaius_mcp=False,
                )
            ) as client:
                response = await client.prompt(message=prompt)
        except Exception as e:  # noqa: BLE001 — recorded, never masked
            logger.warning(f"#OW.00000002.JUDGEERR rubric judgment failed: {e}")
            return {"status": "judge_error", "reason": str(e)[:500]}

        verdict = self._parse_rubric_verdict(response or "")
        if verdict is None:
            logger.warning(
                "#OW.00000002.JUDGEERR rubric judge returned no parseable "
                "verdict JSON — error verdict, no default-to-success; "
                f"reply tail: {(response or '')[-600:]!r}"
            )
            return {
                "status": "judge_error",
                "reason": "no parseable rubric verdict JSON",
                "raw_tail": (response or "")[-400:],
            }

        await self._record_rubric_forecast(objective, surface, verdict)
        return {"status": "verdict", "verdict": verdict}

    def _adapt_budget_ok(self) -> bool:
        self._roll_date()
        return self._adapt_today < BUFFER_SUITE_ADAPTS_PER_DAY

    async def adapt_buffer_topics(self, catalog: str) -> dict[str, Any]:
        """Name live buffer IR topics. Does not search and does not write.

        The agent is the frozen subscription judge. A missing credential
        or a bad reply fails closed. This does not call
        ``load_acp_agent_selection`` and does not fall back to the local
        harness. Outcomes match consult(): verdict | judge_unavailable |
        judge_error | budget_exhausted.
        """
        if not self._adapt_budget_ok():
            logger.warning(
                "#OW.00000003.BUDGET buffer-suite adapt budget exhausted "
                f"({BUFFER_SUITE_ADAPTS_PER_DAY}/day)"
            )
            return {
                "status": "budget_exhausted",
                "reason": "#OW.00000003.BUDGET",
            }
        unavailable = self.preflight()
        if unavailable is not None:
            logger.warning(
                "#OW.00000001.JUDGEDOWN grok judge unavailable — fail "
                f"closed, NO thinking fallback: {unavailable}"
            )
            return {"status": "judge_unavailable", "reason": unavailable}

        self._adapt_today += 1
        prompt = self._buffer_adapt_prompt(catalog)
        timeout = max(420, EXTERNAL_MAX_TOKENS // 8 + 180)
        try:
            from gaius.acp import ACPConfig, GaiusACPClient

            async with GaiusACPClient(
                ACPConfig(
                    agent=JUDGE_AGENT,
                    auto_approve_terminal=False,
                    auto_approve_fs=False,
                    include_gaius_mcp=False,
                )
            ) as client:
                response = await client.prompt(message=prompt, timeout=timeout)
        except Exception as e:  # noqa: BLE001 — recorded, never masked
            logger.warning(f"#OW.00000002.JUDGEERR buffer adapt failed: {e}")
            return {"status": "judge_error", "reason": str(e)[:500]}

        topics = self._parse_buffer_topics(response or "")
        if topics is None:
            logger.warning(
                "#OW.00000002.JUDGEERR buffer adapt returned no topics JSON; "
                "reply tail: %r",
                (response or "")[-400:],
            )
            return {
                "status": "judge_error",
                "reason": "no parseable buffer topics",
                "raw_tail": (response or "")[-400:],
            }
        return {"status": "verdict", "topics": topics}

    @staticmethod
    def _buffer_adapt_prompt(catalog: str) -> str:
        return f"""You are the Gaius Overwatch judge — an INDEPENDENT reviewer running
on Grok, deliberately outside the local model stack. Adapt the
buffer-focused topics of the Gaius IR suite. The prospects buffer
changes, so you name the rows this run should judge.

Do not answer the retrieval question. Do not write a file. Do not
invent a buffer id. Copy each id and each query phrase from the catalog.

Return at most one content topic and one summary topic. The query is a
contiguous substring of that row's excerpt, at least 24 characters,
specific enough that another live row would not contain it.

Your FINAL message must be exactly one JSON object and nothing after it:
{{"topics": [{{"id": "buf-content", "role": "content",
 "buffer_id": "<uuid from the catalog>",
 "query": "<verbatim phrase from that excerpt>"}}]}}

CATALOG:
{catalog}
"""

    @classmethod
    def _parse_buffer_topics(cls, response: str) -> list[dict[str, Any]] | None:
        """Last JSON object that carries a topics list. None when absent."""
        found: list[Any] | None = None
        for raw in reversed(cls._candidate_json_objects(response or "")):
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            topics = obj.get("topics") if isinstance(obj, dict) else None
            if isinstance(topics, list):
                found = topics
                break
        if found is None:
            return None
        clean: list[dict[str, Any]] = []
        for item in found:
            if not isinstance(item, dict):
                continue
            buffer_id = str(item.get("buffer_id") or "").strip()
            query = " ".join(str(item.get("query") or "").split())
            role = str(item.get("role") or "").strip()
            if not buffer_id or not query or not role:
                continue
            clean.append(
                {
                    "id": str(item.get("id") or ""),
                    "buffer_id": buffer_id,
                    "query": query,
                    "role": role,
                }
            )
        return clean

    @staticmethod
    def _candidate_json_objects(text: str) -> list[str]:
        """Every balanced top-level {...} span in text, in order.

        A greedy `\\{.*\\}` across a long agent reply swallows everything
        between the first and last brace and never parses (2026-09-03:
        a 30-minute rubric consultation lost to "no parseable verdict").
        Brace-match instead and let the caller pick the LAST object that
        carries the verdict keys."""
        out: list[str] = []
        depth = 0
        start = -1
        in_str = False
        esc = False
        for i, ch in enumerate(text):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    out.append(text[start : i + 1])
                    start = -1
        return out

    @classmethod
    def _parse_rubric_verdict(cls, response: str) -> dict[str, Any] | None:
        verdict: dict[str, Any] | None = None
        # Prefer the LAST well-formed object carrying the verdict keys — the
        # agent's final answer, after any tool chatter or reasoning.
        for raw in reversed(cls._candidate_json_objects(response or "")):
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and RUBRIC_VERDICT_KEYS.issubset(obj):
                verdict = obj
                break
        if verdict is None:
            return None
        verdict["sufficient"] = bool(verdict["sufficient"])
        if not isinstance(verdict.get("items"), dict):
            verdict["items"] = {}
        try:
            verdict["confidence"] = max(0.0, min(1.0, float(verdict["confidence"])))
        except (TypeError, ValueError):
            verdict["confidence"] = 0.5
        return verdict

    @staticmethod
    async def _record_rubric_forecast(
        objective: str, surface: str, verdict: dict[str, Any]
    ) -> None:
        """The judge's rubric call is itself Brier-scored (resolved gold
        by the human at the CLI, or by later surface observations)."""
        try:
            from gaius.engine.services.efficacy_ledger import get_ledger

            ledger = get_ledger()
            if ledger is None:
                return
            conf = float(verdict["confidence"])
            await ledger.record_forecast(
                observer="judge:overwatch-grok",
                observer_kind="judge",
                call_site="overwatch_judge.judge_rubric",
                proposition=(
                    f"{objective} surfaced result ({surface}) is "
                    "sufficient per rubric"
                ),
                verdict="pass" if verdict["sufficient"] else "fail",
                p=conf if verdict["sufficient"] else 1.0 - conf,
                evidence={
                    "items": verdict.get("items"),
                    "note": str(verdict.get("note", ""))[:200],
                },
                model_id="grok",
            )
        except Exception:  # noqa: BLE001 — ledger is fail-open
            logger.debug("rubric judge forecast record skipped", exc_info=True)

    @staticmethod
    def _build_framing_prompt(detail: str, snapshot_markdown: str) -> str:
        """Harvest consult. The deliverable is the next prime-agent opening.

        Rough implementation. A near-future refinement pass will improve
        this consult so subscription Grok can fully optimize prime-agent
        operations on tiered buffer understanding and ontology enhancements.
        """
        from gaius.engine.services.ontology_buffer.alert import OPENING_PINS
        from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT

        pins = "\n".join(f"- {pin}" for pin in OPENING_PINS)
        return f"""You are the Gaius Overwatch judge on subscription Grok.
This consult is not an incident ticket. It writes the opening the next
prime-agent forge session receives. That opening replaces the code prompt.
It is not a list of sentences pasted above the old prompt.

Workspace, all on the forge-trace connection:
- trace_outline, trace_search, and trace_read page the activity log. trace_search takes an offset. trace_read returns one whole event.
- aperture_list and aperture_read page current/aperture: the wave, the schema, the observations, the rubric. aperture_read refuses forge/activity.md.
- gate_read pages one ontology_buffer module (forge.py, hermit.py, zettel.py, cycle.py, verify.py, alert.py, ground.py, models.py, observe.py).
- opening_read returns this code prompt and any opening already installed.
- opening_write stores your complete next opening and returns a stamp.

You may also read those trees as files: current/aperture, src/gaius/engine/services/ontology_buffer, external/sdg-corpora/ontology, and tests/engine/test_ontology_buffer.py. The only directory you may write is current/aperture/framing. A file placed there is not the next prompt. opening_write seals the draft, and this verdict installs it by naming the stamp.

Find the stretches where prime-agent searched, grepped, or read source and tests to discover something the opening should have stated. Read the gate and the surfaced files so the new opening states those facts. That is the blind exploration.

CURRENT OPENING (the code prompt, before a sealed replacement):
{FORGE_PROMPT}

TRACE RESOURCE:
{snapshot_markdown}

FAILURE:
{detail}

Write the complete next opening with opening_write. Keep the placeholders {{forge}} and {{rubric}} as those exact tokens. The opening must contain each of these strings exactly:
{pins}

The opening must not contain the text Scheduler/complete.
Do not edit the forge scratchpad, the schema, or the ontology.

Then name the intervention:
- blind: what the session spent time discovering, each item citing a phrase from the trace
- add: what the new opening states that the current one did not
- drop: sentences in the current opening that the new opening does not keep

A diagnosis that only names the reasoner, with an empty framing or no opening_write stamp, is not a verdict.
Do not recommend an identical re-prompt or a smaller slice.
Java and HermiT are provided by devenv. Do not recommend skipping them.
Subscription grok does not forge the buffer. recommended_action is propose_session_repair.

Your FINAL message is exactly one JSON object and nothing after it:
{{"in_contract": false, "diagnosis": "one paragraph",
 "recommended_action": "propose_session_repair", "confidence": 0.0-1.0,
 "opening_stamp": "<stamp from opening_write>",
 "framing": {{"blind": ["..."], "add": ["..."], "drop": ["..."]}}}}"""

    @staticmethod
    def _build_prompt(
        trigger: str,
        scope: str,
        detail: str,
        snapshot_markdown: str,
        ledger_report: list[dict[str, Any]],
        healing_context: list[dict[str, Any]],
    ) -> str:
        ledger_rows = ledger_report or []
        ledger_lines = "\n".join(
            f"- {r['observer']} @{r.get('call_site','?')} "
            f"[{r.get('momentum_bucket')}]: Brier={r.get('brier')} "
            f"α={r.get('alpha')} (n={r.get('resolved')}/{r.get('n')})"
            for r in ledger_rows[:20]
        ) or "- (no calibrated observers yet)"
        healing_lines = "\n".join(
            f"- {e.get('event_type')} t{e.get('tier')} {e.get('created_at')}"
            for e in healing_context[:15]
        ) or "- (none)"
        if trigger == "buffer_consolidation":
            return OverwatchJudge._build_framing_prompt(detail, snapshot_markdown)
        return f"""You are the Gaius Overwatch judge — an INDEPENDENT reviewer running
on Grok, deliberately outside the local model stack, consulted because
the Nautilus detector fired a trigger that deterministic verification
could not settle.

TRIGGER: {trigger} (scope: {scope})
DETAIL: {detail}

PROBE CALIBRATION (Brier-scored efficacy ledger — a poorly-scored
observer's verdicts deserve salt; do not treat any single probe as
ground truth):
{ledger_lines}

RECENT HEALING EVENTS for this scope:
{healing_lines}

SYSTEM SNAPSHOT:
{snapshot_markdown}

Contract-gated verdict rules:
- If the signals are within normal operating tolerances, say so:
  in_contract=true and recommended_action="none". Recommending nothing
  is a first-class, expected outcome — do not invent work.
- recommended_action MUST be one of: none, report,
  propose_restart_endpoint, propose_restart_engine,
  propose_config_change, propose_escalate_github,
  propose_session_repair.
- You are in MONITOR autonomy: nothing you recommend executes
  automatically; proposals go to the operator approval queue.

Respond with EXACTLY one JSON object and nothing else:
{{"in_contract": bool, "diagnosis": "one paragraph",
 "recommended_action": "<action>", "confidence": 0.0-1.0}}"""

    @classmethod
    def _parse_verdict(cls, response: str) -> dict[str, Any] | None:
        # Same discipline as the rubric parser: scan balanced top-level
        # objects and take the LAST one carrying the verdict keys. The
        # previous `\{[^{}]*"in_contract"[^{}]*\}` could not match a verdict
        # whose diagnosis contained braces, and a fenced block earlier in
        # the reply (a draft) beat the final answer (2026-09-03 19:01 miss).
        verdict = None
        for raw in reversed(cls._candidate_json_objects(response or "")):
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and VERDICT_KEYS.issubset(obj):
                verdict = obj
                break
        if verdict is None:
            return None
        action = str(verdict.get("recommended_action", "")).strip()
        if action not in ALLOWED_ACTIONS:
            # Unknown verbs are dropped to "report" — provenance-tagged
            # merge discipline: unknown keys never execute.
            verdict["recommended_action"] = "report"
            verdict["unknown_action_dropped"] = action
        framing = _framing_of(verdict.get("framing"))
        if framing is not None:
            verdict["framing"] = framing
        else:
            verdict.pop("framing", None)
        stamp = verdict.get("opening_stamp")
        if isinstance(stamp, str) and stamp.strip():
            verdict["opening_stamp"] = stamp.strip()
        else:
            verdict.pop("opening_stamp", None)
        try:
            verdict["confidence"] = max(0.0, min(1.0, float(verdict["confidence"])))
        except (TypeError, ValueError):
            verdict["confidence"] = 0.5
        return verdict

    @staticmethod
    async def _record_forecast(
        trigger: str, scope: str, verdict: dict[str, Any]
    ) -> None:
        """The judge is Brier-scored like everyone else."""
        try:
            from gaius.engine.services.efficacy_ledger import get_ledger

            ledger = get_ledger()
            if ledger is None:
                return
            # in_contract=true claims "nothing is wrong in this scope";
            # in_contract=false claims the diagnosis identifies a real
            # fault. Both are falsifiable by subsequent observations.
            proposition = (
                f"{scope} is within contract per {trigger}"
                if verdict["in_contract"]
                else f"{scope} fault: {str(verdict.get('diagnosis', ''))[:120]}"
            )
            await ledger.record_forecast(
                observer="judge:overwatch-grok",
                observer_kind="judge",
                call_site="overwatch_judge.consult",
                proposition=proposition,
                verdict="pass",
                p=float(verdict["confidence"]),
                evidence={
                    "trigger": trigger,
                    "recommended_action": verdict["recommended_action"],
                },
                model_id="grok",
            )
        except Exception:  # noqa: BLE001 — ledger is fail-open
            logger.debug("judge forecast record skipped", exc_info=True)


def _framing_lines(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    lines: list[str] = []
    for item in value:
        text = " ".join(str(item).split())
        if text:
            lines.append(text[:500])
    return lines[:8]


def _framing_of(value: Any) -> dict[str, list[str]] | None:
    """The opening-prompt delta. Empty lists are not an intervention."""
    if not isinstance(value, dict):
        return None
    framing = {
        "blind": _framing_lines(value.get("blind")),
        "add": _framing_lines(value.get("add")),
        "drop": _framing_lines(value.get("drop")),
    }
    if not any(framing.values()):
        return None
    return framing


_JUDGE: OverwatchJudge | None = None


def get_judge() -> OverwatchJudge:
    """Process-wide judge instance — trigger consultations and rubric
    judgments share one set of daily budget counters."""
    global _JUDGE
    if _JUDGE is None:
        _JUDGE = OverwatchJudge()
    return _JUDGE


_ENV_FLAG = "GAIUS_OVERWATCH_AUTONOMY"


def autonomy_tier() -> str:
    """monitor (default) | propose. `autonomous` is deliberately not
    implemented in v1."""
    tier = os.environ.get(_ENV_FLAG, "monitor").strip().lower()
    return tier if tier in ("monitor", "propose") else "monitor"
