"""The active profile is the Airflow runs, joined to the catalogue."""

from gaius.engine.services.coordination import active_profile, deployment_required


def _running(kind: str, **extra: object) -> dict:
    row = {"state": "running", "kind": kind, "peer": "", "dag_id": "", "run_id": "", "postures": {}, "claims": []}
    row.update(extra)
    return row


CATALOGUE = (
    {
        "id": "task.ambient_synthesis",
        "kind": "ambient_synthesis",
        "peer": "gaius",
        "dag_id": "gaius_ambient_synthesis",
        "runner": "metaflow",
        "source": "airflow",
        "state": "materialized",
    },
    {
        "id": "interactive.agent_rtc",
        "kind": "interactive_session",
        "peer": "hermes",
        "dag_id": "",
        "runner": "interactive",
        "source": "engine",
        "state": "engine_declared",
        "postures": {
            "gaius.endpoint.thinking": "yield",
            "gaius.endpoint.vision": "deploy",
        },
    },
)


def test_a_catalogue_entry_is_not_an_active_workload() -> None:
    profile = active_profile({}, CATALOGUE)
    assert profile == ()
    assert deployment_required({}, CATALOGUE) == frozenset()


def test_a_running_dag_joins_its_catalogue_row_and_keeps_the_run_claims() -> None:
    activities = {
        "act": _running(
            "ambient_synthesis",
            peer="gaius",
            dag_id="gaius_ambient_synthesis",
            run_id="scheduled__2026-12-29T23:40:00+00:00",
            claims=[{"leaf": "root.internal.inference.light", "gpu": 1}],
            postures={"zndx.logical_date": "2026-12-29T23:40:00+00:00"},
        )
    }
    profile = active_profile(activities, CATALOGUE)
    assert len(profile) == 1
    workload = profile[0]
    assert workload.workload_id == "task.ambient_synthesis"
    assert workload.runner == "metaflow"
    assert workload.source == "airflow"
    assert workload.claims == (("root.internal.inference.light", 1),)
    assert deployment_required(activities, CATALOGUE) == frozenset()


def test_an_interactive_session_run_requires_moshi_and_the_template_does_not() -> None:
    assert deployment_required({}, CATALOGUE) == frozenset()
    activities = {"act": _running("interactive_session", peer="hermes")}
    assert deployment_required(activities, CATALOGUE) == frozenset({"moshi"})
    assert active_profile(activities, CATALOGUE)[0].workload_id == "interactive.agent_rtc"


def test_a_decisions_run_requires_the_replicas() -> None:
    activities = {"act": _running("decisions")}
    assert deployment_required(activities) == frozenset({"decisions"})


def test_a_released_session_drops_out_of_the_profile() -> None:
    activities = {"old": {"state": "released", "kind": "interactive_session", "peer": "hermes"}}
    assert active_profile(activities, CATALOGUE) == ()
    assert deployment_required(activities, CATALOGUE) == frozenset()
