"""CLT warehouse rows keep the position and the join ref."""

from datetime import datetime, timezone

from gaius.engine.services.clt_warehouse import (
    MODEL_NAME,
    activation_rows,
    model_id_of,
    text_id_of,
)


def test_model_id_is_a_stable_hash_of_the_resident_model():
    assert model_id_of() == model_id_of(MODEL_NAME)
    assert model_id_of() != model_id_of("other")
    assert 0 < model_id_of() < 2**31


def test_one_position_keeps_both_features_and_the_trace_ref():
    when = datetime(2026, 12, 28, 3, 21, 42, tzinfo=timezone.utc)
    rows = activation_rows(
        [
            {"layer_idx": 0, "position": 4, "feature_idx": 9, "activation": 0.2},
            {"layer_idx": 0, "position": 4, "feature_idx": 3, "activation": 0.8},
            {"layer_idx": 0, "position": 4, "feature_idx": 3, "activation": 0.1},
            {"layer_idx": 1, "position": 4, "feature_idx": 5, "activation": 0.4},
        ],
        ts=when,
        text="a pattern thought",
        ref="01a2ba74-2e16-7350-9044-4a3c34713507",
    )
    assert len(rows) == 2
    first = rows[0]
    assert first["pos"] == 4
    assert first["layer"] == 0
    assert first["feat_idx"] == [3, 9]
    assert first["feat_val"] == [0.8, 0.2]
    assert first["nnz"] == 2
    assert first["ref"] == "01a2ba74-2e16-7350-9044-4a3c34713507"
    assert first["text_id"] == text_id_of("a pattern thought")
    assert rows[1]["layer"] == 1
    assert first["epoch_hour"] == int(when.timestamp()) // 3600


def test_open_text_uses_its_kb_path_and_caps_the_sparse_vector():
    features = [
        {"layer": 0, "position": 0, "feature_idx": i, "activation": float(i)}
        for i in range(120)
    ]
    rows = activation_rows(
        features,
        ts=datetime(2026, 12, 28, tzinfo=timezone.utc),
        text="open",
        ref="scratch/note.md",
        top_k=115,
    )
    assert rows[0]["ref"] == "scratch/note.md"
    assert rows[0]["nnz"] == 115
    assert rows[0]["feat_idx"][0] == 119


def test_a_missing_ref_does_not_invent_a_firing():
    assert activation_rows(
        [{"layer_idx": 0, "feature_idx": 1, "activation": 1.0}],
        ts=datetime(2026, 12, 28, tzinfo=timezone.utc),
        text="orphan",
        ref="",
    ) == []
