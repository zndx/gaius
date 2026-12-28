"""Cognition spans commit through review before Postgres."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gaius.flows.dataproduct import DataProductError
from gaius.flows.trace_spans import (
    COGNITION_PRODUCT,
    GURU_NOREVIEW,
    commit_thoughts,
    cycle_product,
)


@pytest.mark.asyncio
async def test_theta_well_is_not_stored_when_review_fails():
    from gaius.engine.services.theta_understanding import persist_well

    class Conn:
        def __init__(self):
            self.calls = 0

        async def fetchval(self, *args, **kwargs):
            self.calls += 1
            return None

        async def execute(self, *args, **kwargs):
            self.calls += 1

    conn = Conn()

    def review(product_id, facts, *, kind, summary):
        assert product_id == "gaius.theta.cycle"
        assert facts["thought_type.thought-0"] == "consolidation"
        raise DataProductError(GURU_NOREVIEW, product_id, "down")

    with pytest.raises(DataProductError):
        await persist_well(
            conn,
            "2026-W52",
            {"title": "week", "summary": "held", "content": "the well"},
            review=review,
        )
    assert conn.calls == 0


def test_cycle_product_records_thought_type_not_a_weight():
    product = cycle_product(
        [{"type": "pattern", "summary": "Raft mentions are up"}],
        "018f6b2e-7c3a-7b2e-8c11-111111111111",
        product_id=COGNITION_PRODUCT,
    )
    assert product["thought_type.thought-0"] == "pattern"
    assert product["spans"][0]["agent"] == "thought-0"
    blob = str(product)
    assert "Qwen" not in blob
    assert "ColBERT" not in blob


def test_commit_requires_the_string_flag():
    def review(product_id, facts, *, kind, summary):
        assert facts["tx_id"]
        assert facts["thought_type.thought-0"] == "pattern"
        return {"tx_id": facts["tx_id"], "trace_committed": "true"}

    tid = commit_thoughts(
        [{"type": "pattern", "summary": "up"}],
        product_id=COGNITION_PRODUCT,
        review=review,
        tx_id="018f6b2e-7c3a-7b2e-8c11-111111111111",
    )
    assert tid == "018f6b2e-7c3a-7b2e-8c11-111111111111"


def test_commit_refuses_a_missing_flag():
    def review(product_id, facts, *, kind, summary):
        return {"tx_id": facts["tx_id"], "trace_committed": True}

    with pytest.raises(DataProductError) as caught:
        commit_thoughts(
            [{"type": "pattern", "summary": "up"}],
            product_id=COGNITION_PRODUCT,
            review=review,
            tx_id="018f6b2e-7c3a-7b2e-8c11-111111111111",
        )
    assert GURU_NOREVIEW in str(caught.value)


@pytest.mark.asyncio
async def test_cycle_does_not_save_when_review_fails():
    from gaius.engine.services.cognition_logic import process_cognition_cycle

    pool = MagicMock()
    conn = AsyncMock()
    now_row = {"title": "t", "domain": "d", "fetched_at": None}
    conn.fetch = AsyncMock(side_effect=[[now_row], [], [{"domain": "d", "entry_count": 1}], [], []])
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    client = AsyncMock()
    client.call = AsyncMock(
        return_value={"content": "TYPE: pattern\nTITLE: t\nSUMMARY: s\nSALIENCE: 0.5", "output_tokens": 10}
    )
    save = AsyncMock()
    with patch("gaius.flows.trace_spans.commit_thoughts", side_effect=DataProductError(GURU_NOREVIEW, COGNITION_PRODUCT, "down")), patch(
        "gaius.engine.services.cognition_logic._save_thoughts", save
    ):
        result = await process_cognition_cycle(db_pool=pool, payload={}, inference_client=client)
    assert result.success is False
    assert GURU_NOREVIEW in (result.error or "")
    save.assert_not_called()
