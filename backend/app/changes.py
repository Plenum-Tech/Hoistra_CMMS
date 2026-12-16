"""Every write the CMMS makes goes through a ChangeSet.

A ChangeSet records a before and after copy of each row it touches and, when the request
finishes, writes one entry to Hoistra's own audit table (plenum_cafm.ops_audit_log) with
action_type 'cmms.change'. Undo reads that entry back and restores the rows, but only if
nobody has changed them since; otherwise it refuses and says which record moved on.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from . import db

IGNORED_ON_COMPARE = {"updated_at"}


class ReadOnlyError(RuntimeError):
    pass


class UndoConflict(RuntimeError):
    def __init__(self, message: str, rows: list[dict] | None = None):
        super().__init__(message)
        self.rows = rows or []


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


class ChangeSet:
    def __init__(self, conn: psycopg.Connection, *, org_id: str | None, actor: str, user_id: str | None, action: str, read_only: bool = False):
        self.conn = conn
        self.org_id = org_id
        self.actor = actor
        self.user_id = user_id
        self.action = action
        self.read_only = read_only
        self.rows: list[dict] = []
        self.audit_id: str | None = None
        self.summary = ""
        self.about: dict = {}  # what else the log entry says, such as which import it is part of

    # ---- reads used by writes ----
    def _row_json(self, table: str, pk_value: Any, lock: bool = False) -> dict | None:
        pk = db.pk_of(table)
        q = sql.SQL("SELECT to_jsonb(t) AS j FROM {} t WHERE {} = %s" + (" FOR UPDATE" if lock else "")).format(db.T(table), sql.Identifier(pk))
        r = self.conn.execute(q, (pk_value,)).fetchone()
        return r["j"] if r else None

    def _guard(self) -> None:
        if self.read_only:
            raise ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")

    def _record(self, table: str, pk_value: Any, before: dict | None, after: dict | None) -> None:
        for r in self.rows:
            if r["t"] == table and r["id"] == str(pk_value):
                r["after"] = after
                return
        self.rows.append({"t": table, "id": str(pk_value), "before": before, "after": after})

    # ---- writes ----
    def insert(self, table: str, values: dict) -> dict:
        self._guard()
        pk = db.pk_of(table)
        cols = db.columns(self.conn, table)
        values = {k: v for k, v in values.items() if k in cols}
        if pk not in values and pk in cols and table != "compliance_verification_sources":
            values[pk] = str(uuid.uuid4())
        names = list(values)
        # The row comes back twice in one trip: as it is, and as the JSON copy the change log keeps.
        q = sql.SQL("INSERT INTO {} AS t ({}) VALUES ({}) RETURNING *, to_jsonb(t) AS _copy").format(
            db.T(table), sql.SQL(", ").join(map(sql.Identifier, names)), sql.SQL(", ").join(sql.Placeholder() * len(names))
        )
        row = self.conn.execute(q, [_adapt(v) for v in values.values()]).fetchone()
        self._record(table, row[pk], None, row.pop("_copy"))
        return row

    def update(self, table: str, pk_value: Any, values: dict) -> dict:
        self._guard()
        pk = db.pk_of(table)
        cols = db.columns(self.conn, table)
        values = {k: v for k, v in values.items() if k in cols and k != pk}
        before = self._row_json(table, pk_value, lock=True)
        if before is None:
            raise KeyError(f"{table} {pk_value} not found")
        if "updated_at" in cols:
            values.setdefault("updated_at", sql.SQL("now()"))
        if not values:
            return self.conn.execute(sql.SQL("SELECT * FROM {} WHERE {} = %s").format(db.T(table), sql.Identifier(pk)), (pk_value,)).fetchone()
        sets = []
        params = []
        for k, v in values.items():
            if isinstance(v, sql.Composable):
                sets.append(sql.SQL("{} = {}").format(sql.Identifier(k), v))
            else:
                sets.append(sql.SQL("{} = %s").format(sql.Identifier(k)))
                params.append(_adapt(v))
        q = sql.SQL("UPDATE {} AS t SET {} WHERE {} = %s RETURNING *, to_jsonb(t) AS _copy").format(db.T(table), sql.SQL(", ").join(sets), sql.Identifier(pk))
        row = self.conn.execute(q, params + [pk_value]).fetchone()
        # _record keeps the first "before" when a row is written twice in one change set
        self._record(table, pk_value, before, row.pop("_copy"))
        return row

    def delete(self, table: str, pk_value: Any) -> None:
        self._guard()
        pk = db.pk_of(table)
        before = self._row_json(table, pk_value, lock=True)
        if before is None:
            return
        self.conn.execute(sql.SQL("DELETE FROM {} WHERE {} = %s").format(db.T(table), sql.Identifier(pk)), (pk_value,))
        existing = next((r for r in self.rows if r["t"] == table and r["id"] == str(pk_value)), None)
        if existing is not None:
            if existing["before"] is None:
                self.rows.remove(existing)  # inserted and deleted in the same change: nothing to undo
            else:
                existing["after"] = None
        else:
            self.rows.append({"t": table, "id": str(pk_value), "before": before, "after": None})

    def finish(self, summary: str) -> str | None:
        """Write the audit entry. Returns its id (the undo handle), or None when nothing changed."""
        self.summary = summary
        if not self.rows or self.read_only:
            return None
        detail = {"cmms": 1, "action": self.action, "summary": summary, "user_id": self.user_id, "rows": _jsonable(self.rows)} | self.about
        r = self.conn.execute(
            sql.SQL("INSERT INTO {} (organization_id, actor, action_type, detail) VALUES (%s, %s, %s, %s) RETURNING id").format(db.T("ops_audit_log")),
            (self.org_id, self.actor[:160], "cmms.change", Jsonb(detail)),  # ops_audit_log.actor is varchar(160)
        ).fetchone()
        self.audit_id = str(r["id"])
        return self.audit_id


def _adapt(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return Jsonb(v)
    return v


def _same(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    ka = {k: v for k, v in a.items() if k not in IGNORED_ON_COMPARE}
    kb = {k: v for k, v in b.items() if k not in IGNORED_ON_COMPARE}
    return json.dumps(ka, sort_keys=True, default=str) == json.dumps(kb, sort_keys=True, default=str)


def _by_key(conn: psycopg.Connection, q: str, table: str, ids: list[str]):
    """One statement for many rows of a table, by key. The key's own type is named, so its index is used."""
    pk = db.pk_of(table)
    kind = conn.execute("SELECT format_type(a.atttypid, NULL) AS t FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attname = %s", (db.T(table).as_string(conn), pk)).fetchone()["t"]
    return conn.execute(sql.SQL(q).format(db.T(table), sql.Identifier(pk), sql.SQL(kind)), (ids,))


def _current(conn: psycopg.Connection, rows: list[dict]) -> dict[tuple[str, str], dict]:
    """The rows of a change as they are now, locked until the undo is done."""
    out: dict[tuple[str, str], dict] = {}
    for t in dict.fromkeys(r["t"] for r in rows):
        pk = db.pk_of(t)
        for x in _by_key(conn, "SELECT to_jsonb(t) AS j FROM {} t WHERE {} = ANY(%s::{}[]) FOR UPDATE", t, [r["id"] for r in rows if r["t"] == t]).fetchall():
            out[(t, str(x["j"][pk]))] = x["j"]
    return out


def undone(conn: psycopg.Connection, audit_id: Any) -> bool:
    return conn.execute(sql.SQL("SELECT 1 FROM {} WHERE action_type = 'cmms.undo' AND detail->>'undid' = %s LIMIT 1").format(db.T("ops_audit_log")),
                        (str(audit_id),)).fetchone() is not None


def undo(conn: psycopg.Connection, audit_id: str, *, org_id: str | None, actor: str, user_id: str | None, read_only: bool = False, describe=None) -> dict:
    """Restore the rows a change set wrote. Refuses when any of them changed afterwards."""
    if read_only:
        raise ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was changed.")
    log = conn.execute(
        sql.SQL("SELECT * FROM {} WHERE id = %s AND action_type = 'cmms.change' FOR UPDATE").format(db.T("ops_audit_log")), (audit_id,)
    ).fetchone()
    if log is None or (org_id and log["organization_id"] and str(log["organization_id"]) != str(org_id)):
        raise KeyError("No such change.")
    detail = log["detail"] or {}
    if detail.get("undone_by") or undone(conn, audit_id):
        raise UndoConflict("This change was already undone.")
    rows = detail.get("rows", [])
    now_ = _current(conn, rows)
    moved = [r for r in rows if not _same(now_.get((r["t"], r["id"])), r["after"])]
    if moved:
        names = [describe(r) if describe else f"{r['t']} {r['id']}" for r in moved]
        raise UndoConflict("Not undone: " + ", ".join(names[:3]) + (" and more" if len(names) > 3 else "") + " changed after this. Undo those changes first, or edit the record directly.", moved)
    bulk = len(rows) > 20 and all(r["after"] is not None for r in rows)
    for r in reversed(rows):
        t, pk = r["t"], db.pk_of(r["t"])
        if bulk and r["before"] is None:
            continue  # an import: what it added goes below, a table at a time
        if r["before"] is None:  # it was inserted: remove it
            conn.execute(sql.SQL("DELETE FROM {} WHERE {} = %s").format(db.T(t), sql.Identifier(pk)), (r["id"],))
        elif r["after"] is None:  # it was deleted: put it back
            conn.execute(
                sql.SQL("INSERT INTO {} SELECT * FROM jsonb_populate_record(NULL::{}, %s)").format(db.T(t), db.T(t)), (Jsonb(r["before"]),)
            )
        else:  # it was updated: put the old values back
            cols = [c for c in r["before"].keys() if c != pk and r["before"].get(c) != r["after"].get(c)]
            if cols:
                conn.execute(
                    sql.SQL("UPDATE {} t SET ({}) = (SELECT {} FROM jsonb_populate_record(NULL::{}, %s)) WHERE t.{} = %s").format(
                        db.T(t),
                        sql.SQL(", ").join(map(sql.Identifier, cols)),
                        sql.SQL(", ").join(map(sql.Identifier, cols)),
                        db.T(t),
                        sql.Identifier(pk),
                    ),
                    (Jsonb(r["before"]), r["id"]),
                )
    if bulk:  # rows that point at others were added after them, so their tables are emptied first
        for t in reversed(list(dict.fromkeys(r["t"] for r in rows if r["before"] is None))):
            _by_key(conn, "DELETE FROM {} WHERE {} = ANY(%s::{}[])", t, [r["id"] for r in rows if r["t"] == t and r["before"] is None])
    gone = [r["id"] for r in rows if r["t"] == "ingestion_documents" and r["before"] is None]
    if gone:  # a document's searchable text goes with it; it is too long to keep in the log
        conn.execute(sql.SQL("DELETE FROM {} WHERE ingestion_id = ANY(%s::uuid[])").format(db.T("document_chunks")), (gone,))
    # Hoistra keeps ops_audit_log append-only (triggers refuse UPDATE and DELETE), so the change's own row is never edited:
    # the undo is a row of its own, and "already undone" means such a row exists.
    conn.execute(
        sql.SQL("INSERT INTO {} (organization_id, actor, action_type, detail) VALUES (%s, %s, %s, %s)").format(db.T("ops_audit_log")),
        (org_id, actor[:160], "cmms.undo", Jsonb({"cmms": 1, "undid": str(audit_id), "user_id": user_id, "summary": detail.get("summary")})),
    )
    return {"undone": audit_id, "summary": detail.get("summary", "")}
