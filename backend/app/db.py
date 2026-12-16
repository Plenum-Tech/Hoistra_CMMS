"""Connection pool and small SQL helpers. Every table name goes through T(), which only accepts tables the CMMS knows."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import Settings

# The UDR tables the CMMS reads and writes, with their primary key column.
TABLES: dict[str, str] = {
    "organizations": "id",
    "users": "id",
    "buildings": "building_id",
    "spaces": "space_id",
    "asset_categories": "id",
    "assets": "id",
    "vendors": "id",
    "vendor_contacts": "id",
    "compliance_certificates": "id",
    "compliance_verification_sources": "certificate_type_code",
    "meters": "meter_id",
    "energy_meters": "id",
    "bom_groups": "id",
    "bom_group_parts": "id",
    "meter_readings": "id",
    "spare_parts": "id",
    "inventory_transactions": "id",
    "maintenance_plans": "id",
    "schedule_triggers": "id",
    "asset_documents": "id",
    "vendor_contracts": "id",
    "contract_documents": "id",
    "work_orders": "id",
    "work_order_tasks": "id",
    "work_order_parts": "id",
    "work_order_comments": "id",
    "work_order_attachments": "id",
    "work_order_history": "id",
    "work_order_users": "id",
    "purchase_orders": "id",
    "purchase_order_line_items": "id",
    "documents": "document_id",
    "ingestion_documents": "id",
    "document_chunks": "id",
    "ops_audit_log": "id",
    "user_group_members": "id",
    "technicians": "id",
    "task_groups": "id",
    "scheduled_tasks": "id",
    "floors": "floor_id",
    "units": "id",
    "approvals_queue_items": "id",
    "country_certificate_packs": "id",
    "ppm_visits": "id",
    "vendor_buildings": "id",
    "building_sections": "section_id",
    "employees": "id",
    "staff_shifts": "id",
    "user_certifications": "id",
}

_pool: ConnectionPool | None = None
_schema = "plenum_cafm"


def init(settings: Settings) -> None:
    global _pool, _schema
    _schema = settings.schema
    if _pool is not None:
        return
    _pool = ConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row, "autocommit": False},
        check=ConnectionPool.check_connection,  # a connection dropped by the server is replaced, not handed out
        open=True,
    )


def close() -> None:
    if _pool is not None:
        _pool.close()


@contextmanager
def connection(read_only: bool = False) -> Iterator[psycopg.Connection]:
    """One transaction per request. A read-only request runs in a READ ONLY transaction, so it cannot write by mistake."""
    assert _pool is not None, "db.init() was not called"
    with _pool.connection() as conn:
        if read_only:
            conn.execute("SET TRANSACTION READ ONLY")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def T(table: str) -> sql.Composed:
    if table not in TABLES:
        raise KeyError(f"unknown table {table}")
    return sql.SQL("{}.{}").format(sql.Identifier(_schema), sql.Identifier(table))


def pk_of(table: str) -> str:
    return TABLES[table]


def select(conn: psycopg.Connection, table: str, where: str = "TRUE", params: Any = None, order: str = "", limit: int | None = None) -> list[dict]:
    q = sql.SQL("SELECT * FROM {} WHERE " + where + (" ORDER BY " + order if order else "") + (f" LIMIT {int(limit)}" if limit else "")).format(T(table))
    return conn.execute(q, params or {}).fetchall()


def one(conn: psycopg.Connection, table: str, where: str, params: Any = None) -> dict | None:
    rows = select(conn, table, where, params, limit=1)
    return rows[0] if rows else None


def columns(conn: psycopg.Connection, table: str) -> set[str]:
    """The columns a table really has in this database, so the CMMS never writes a column that is not there."""
    key = (_schema, table)
    if key not in _COLS:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
            (_schema, table),
        ).fetchall()
        _COLS[key] = {r["column_name"] for r in rows}
    return _COLS[key]


_COLS: dict[tuple[str, str], set[str]] = {}


def has_table(conn: psycopg.Connection, table: str) -> bool:
    return bool(columns(conn, table))
