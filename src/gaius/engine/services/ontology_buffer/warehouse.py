"""Kudu via impala_fdw, then Iceberg. Foundry reads the Iceberg table.

Helix is not dialed. The hot insert is ``aperture_schema_tier0`` through
``kudu_scan``. The settled copy is ``gaius.aperture.schema``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from gaius.engine.services.ontology_buffer.models import Instance

GURU_WAREHOUSE = (
    "Attention schema did not land in the warehouse.\n"
    "  Guru: #OB.00000004.WAREHOUSE\n"
    "  Kudu INSERT is impala_fdw kudu_scan on aperture_schema_tier0. "
    "Iceberg gaius.aperture.schema is the copy Foundry reads."
)

KUDU_TABLE = "aperture_schema_tier0"
ICEBERG_NAMESPACE = "gaius.aperture"
ICEBERG_TABLE = "schema"

INSERT_SQL = """
    INSERT INTO aperture_schema_tier0 (
        epoch_hour, ts_ns, individual_iri, class_iri, relation_iri, object_iri,
        valid_from, valid_to, source_slice_id, buffer, proof_count, hermit,
        manchester, narrative, salience, prev_path, next_path
    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
"""


def kudu_tuples(instances: list[Instance], *, now: datetime | None = None) -> list[tuple[Any, ...]]:
    moment = now or datetime.now(timezone.utc)
    epoch_hour = int(moment.timestamp()) // 3600
    base = int(moment.timestamp() * 1_000_000_000)
    rows = []
    for offset, item in enumerate(instances):
        rows.append(
            (
                epoch_hour,
                base + offset,
                item.individual_iri,
                item.class_iri,
                item.relation_iri,
                item.object_iri,
                item.valid_from.date().isoformat(),
                item.valid_to.date().isoformat(),
                item.source_slice_id,
                item.buffer,
                item.proof_count,
                "consistent",
                item.manchester,
                item.narrative,
                item.salience,
                item.prev_path,
                item.next_path,
            )
        )
    return rows


def iceberg_rows(instances: list[Instance], *, now: datetime | None = None) -> list[dict[str, Any]]:
    moment = now or datetime.now(timezone.utc)
    out = []
    for item in instances:
        out.append(
            {
                "slice_id": item.source_slice_id,
                "individual_iri": item.individual_iri,
                "class_iri": item.class_iri,
                "relation_iri": item.relation_iri,
                "object_iri": item.object_iri,
                "valid_from": item.valid_from.date().isoformat(),
                "valid_to": item.valid_to.date().isoformat(),
                "source_slice_id": item.source_slice_id,
                "buffer": item.buffer,
                "proof_count": item.proof_count,
                "hermit": "consistent",
                "manchester": item.manchester,
                "narrative": item.narrative,
                "salience": item.salience,
                "prev_path": item.prev_path,
                "next_path": item.next_path,
                "landed_at": moment,
            }
        )
    return out


async def land_kudu_async(instances: list[Instance], *, conn: Any | None = None) -> dict[str, Any]:
    payload = kudu_tuples(instances)
    if not payload:
        return {"ok": True, "kudu_table": KUDU_TABLE, "rows": 0}
    own = conn is None
    if own:
        import asyncpg
        from gaius.engine.services.warehouse_ingest import warehouse_dsn

        try:
            conn = await asyncpg.connect(warehouse_dsn(), timeout=60)
        except Exception as exc:
            raise RuntimeError(f"{GURU_WAREHOUSE}\n  {exc}") from exc
    try:
        await conn.executemany(INSERT_SQL, payload)
    except Exception as exc:
        raise RuntimeError(
            f"{GURU_WAREHOUSE}\n  INSERT {KUDU_TABLE} failed: {exc}\n"
            "  Create the Kudu table with signals_kudu_create, then "
            "scripts/warehouse/aperture-fdw.sql on :5444."
        ) from exc
    finally:
        if own and conn is not None:
            await conn.close()
    return {"ok": True, "kudu_table": KUDU_TABLE, "rows": len(payload)}


def land_iceberg(instances: list[Instance], *, catalog: Any | None = None) -> dict[str, Any]:
    """Settled Parquet. Foundry is the consumer."""
    rows = iceberg_rows(instances)
    table_id = f"{ICEBERG_NAMESPACE}.{ICEBERG_TABLE}"
    if not rows:
        return {"ok": True, "table": table_id, "rows": 0, "consumer": "foundry"}
    if catalog is None:
        from gaius.hx.catalog import get_catalog

        try:
            catalog = get_catalog()
        except Exception as exc:
            raise RuntimeError(f"{GURU_WAREHOUSE}\n  {exc}") from exc
    import pyarrow as pa

    table = _ensure_iceberg(catalog)
    arrow = pa.Table.from_pylist(rows, schema=table.schema().as_arrow())
    table.append(arrow)
    snap = table.current_snapshot()
    return {
        "ok": True,
        "table": table_id,
        "rows": len(rows),
        "snapshot_id": getattr(snap, "snapshot_id", None),
        "consumer": "foundry",
    }


async def land(instances: list[Instance]) -> dict[str, Any]:
    """Kudu first. Iceberg second. Foundry reads the Iceberg table."""
    kudu = await land_kudu_async(instances)
    iceberg = land_iceberg(instances)
    return {"kudu": kudu, "iceberg": iceberg}


def _schema():
    from pyiceberg.schema import Schema
    from pyiceberg.types import (
        DoubleType,
        IntegerType,
        NestedField,
        StringType,
        TimestamptzType,
    )

    return Schema(
        NestedField(1, "slice_id", StringType(), required=True),
        NestedField(2, "individual_iri", StringType(), required=True),
        NestedField(3, "class_iri", StringType(), required=True),
        NestedField(4, "relation_iri", StringType(), required=True),
        NestedField(5, "object_iri", StringType(), required=True),
        NestedField(6, "valid_from", StringType(), required=True),
        NestedField(7, "valid_to", StringType(), required=True),
        NestedField(8, "source_slice_id", StringType(), required=True),
        NestedField(9, "buffer", StringType(), required=True),
        NestedField(10, "proof_count", IntegerType(), required=True),
        NestedField(11, "hermit", StringType(), required=True),
        NestedField(12, "manchester", StringType(), required=True),
        NestedField(13, "narrative", StringType(), required=True),
        NestedField(14, "salience", DoubleType(), required=True),
        NestedField(15, "prev_path", StringType(), required=False),
        NestedField(16, "next_path", StringType(), required=False),
        NestedField(17, "landed_at", TimestamptzType(), required=True),
    )


def _ensure_iceberg(catalog: Any) -> Any:
    from gaius.hx.catalog import _ensure_namespace

    table_id = f"{ICEBERG_NAMESPACE}.{ICEBERG_TABLE}"
    try:
        table = catalog.load_table(table_id)
    except Exception:
        _ensure_namespace(catalog, ICEBERG_NAMESPACE)
        return catalog.create_table(table_id, schema=_schema())
    have = {field.name for field in table.schema().fields}
    missing = [field for field in _schema().fields if field.name not in have]
    if missing:
        with table.update_schema() as update:
            for field in missing:
                update.add_column(field.name, field.field_type, doc=field.doc)
    return table
