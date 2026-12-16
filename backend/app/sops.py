"""SOP library on Hoistra's own tables.

One SOP is one plenum_cafm.task_groups row; its steps are plenum_cafm.scheduled_tasks rows with
task_group_id set and maintenance_plan_id NULL. Rows that a PPM owns (maintenance_plan_id set)
belong to Hoistra and are never read or changed here.

Applying an SOP to a work order copies its steps into work_order_tasks (task_group_id set on each)
and sets work_orders.task_group_id, so Hoistra can tell which SOP a job followed. A PPM carries an
SOP through maintenance_plans.task_group_id, and a work order raised from that PPM starts with it.

Every write goes through the request's ChangeSet, so one Undo takes it back.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from . import db
from .rules import Actor, Refused, ValidationError, _cs, _reload_wo, _uuid
from .spec import CHECKLISTS
from .store import Store

NAME_MAX = 255
STEP_MAX = 2000
STEPS_MAX = 100
# A work order in one of these states is finished; its task list is a record of what was done.
FINISHED_WO = ("Completed", "Rejected")


def _ref(sop_id: Any) -> str:
    return "SOP-" + str(sop_id).replace("-", "")[:6].upper()


def templates() -> list[dict]:
    """The starting points the CMMS offers. Nothing is written until someone saves one as an SOP."""
    return [{"name": k + " service", "category": k, "steps": [{"text": t, "hours": None} for t in v]} for k, v in CHECKLISTS.items()]


def list_sops(conn, org: str) -> list[dict]:
    S = db._schema
    groups = conn.execute(f"SELECT id, name, description, updated_at FROM {S}.task_groups WHERE organization_id::text = %s ORDER BY lower(name)", (org,)).fetchall()
    if not groups:
        return []
    ids = [g["id"] for g in groups]
    steps: dict[str, list[dict]] = {str(i): [] for i in ids}
    for r in conn.execute(f"SELECT id, task_group_id, description, estimated_hours FROM {S}.scheduled_tasks "
                          "WHERE task_group_id = ANY(%s) AND maintenance_plan_id IS NULL ORDER BY sort_order, created_at, id", (ids,)).fetchall():
        steps[str(r["task_group_id"])].append({"id": str(r["id"]), "text": r["description"] or "",
                                               "hours": float(r["estimated_hours"]) if r["estimated_hours"] is not None else None})
    used = {str(i): {"plans": 0, "wos": 0} for i in ids}
    for table, key in (("maintenance_plans", "plans"), ("work_orders", "wos")):
        for r in conn.execute(f"SELECT task_group_id, count(*) AS n FROM {S}.{table} WHERE task_group_id = ANY(%s) GROUP BY task_group_id", (ids,)).fetchall():
            used[str(r["task_group_id"])][key] = int(r["n"])
    return [{"id": str(g["id"]), "ref": _ref(g["id"]), "name": g["name"] or "", "description": g["description"] or "",
             "updated": g["updated_at"].isoformat() if g["updated_at"] else "", "steps": steps[str(g["id"])], **used[str(g["id"])]}
            for g in groups]


def _group(st: Store, sop_id: Any) -> dict:
    sid = _uuid(sop_id)
    g = st.conn.execute(f"SELECT * FROM {db._schema}.task_groups WHERE id = %s AND organization_id::text = %s", (sid, st.org)).fetchone() if sid else None
    if not g:
        raise Refused("That SOP is not on record.")
    return g


def _steps(st: Store, sop_id: Any) -> list[dict]:
    return st.conn.execute(f"SELECT * FROM {db._schema}.scheduled_tasks WHERE task_group_id = %s AND maintenance_plan_id IS NULL "
                           "ORDER BY sort_order, created_at, id", (str(sop_id),)).fetchall()


def _clean(st: Store, data: dict, sop_id: str | None) -> tuple[dict, list[dict]]:
    errs: dict[str, str] = {}
    name = str(data.get("name") or "").strip()
    if not name:
        errs["name"] = "Give the SOP a name."
    elif len(name) > NAME_MAX:
        errs["name"] = f"{NAME_MAX} characters at most."
    else:
        clash = st.conn.execute(f"SELECT id FROM {db._schema}.task_groups WHERE organization_id::text = %s AND lower(name) = lower(%s)"
                                + (" AND id <> %s" if sop_id else ""), (st.org, name, sop_id) if sop_id else (st.org, name)).fetchone()
        if clash:
            errs["name"] = f"Your company already has an SOP called {name}."
    raw = data.get("steps")
    steps: list[dict] = []
    if not isinstance(raw, list):
        errs["steps"] = "List the steps."
    else:
        for i, x in enumerate(raw):
            x = {"text": x} if isinstance(x, str) else (x if isinstance(x, dict) else {})
            text = str(x.get("text") or "").strip()
            if not text:
                continue  # a blank line in the form is not a step
            if len(text) > STEP_MAX:
                errs["steps"] = f"Step {i + 1} is longer than {STEP_MAX} characters."
                break
            hours = x.get("hours")
            if hours in (None, ""):
                hours = None
            else:
                try:
                    hours = float(hours)
                except (TypeError, ValueError):
                    errs["steps"] = f"Step {i + 1}: hours must be a number."
                    break
                if hours < 0:
                    errs["steps"] = f"Step {i + 1}: hours cannot be negative."
                    break
            steps.append({"text": text, "hours": hours})
        if "steps" not in errs and not steps:
            errs["steps"] = "Add at least one step."
        if len(steps) > STEPS_MAX:
            errs["steps"] = f"{STEPS_MAX} steps at most."
    if errs:
        raise ValidationError(errs)
    return {"name": name, "description": str(data.get("description") or "").strip() or None}, steps


def save_sop(st: Store, actor: Actor, data: dict, sop_id: str | None = None) -> dict:
    """Create an SOP, or replace an existing one's name, description and steps."""
    if sop_id:
        g = _group(st, sop_id)
        sop_id = str(g["id"])
    head, steps = _clean(st, data or {}, sop_id)
    cs = _cs(st)
    if sop_id:
        cs.update("task_groups", sop_id, head | {"updated_at": datetime.now()})
        for r in _steps(st, sop_id):
            cs.delete("scheduled_tasks", r["id"])
    else:
        sop_id = str(cs.insert("task_groups", head | {"organization_id": st.org})["id"])
    for i, x in enumerate(steps):
        cs.insert("scheduled_tasks", {"task_group_id": sop_id, "maintenance_plan_id": None, "description": x["text"],
                                      "estimated_hours": x["hours"], "sort_order": i})
    return next(s for s in list_sops(st.conn, st.org) if s["id"] == sop_id)


def delete_sop(st: Store, actor: Actor, sop_id: str) -> dict:
    """Refused while a PPM or a work order still follows the SOP: Hoistra's keys would quietly unlink them instead."""
    g = _group(st, sop_id)
    sid = str(g["id"])
    S = db._schema
    n_plans = st.conn.execute(f"SELECT count(*) AS n FROM {S}.maintenance_plans WHERE task_group_id = %s", (sid,)).fetchone()["n"]
    n_wos = st.conn.execute(f"SELECT count(*) AS n FROM {S}.work_orders WHERE task_group_id = %s", (sid,)).fetchone()["n"]
    n_tasks = st.conn.execute(f"SELECT count(*) AS n FROM {S}.work_order_tasks WHERE task_group_id = %s", (sid,)).fetchone()["n"]
    if n_plans or n_wos or n_tasks:
        parts = [f"{n_plans} PPM{'s' if n_plans != 1 else ''}" if n_plans else "", f"{n_wos} work order{'s' if n_wos != 1 else ''}" if n_wos else ""]
        where = " and ".join(p for p in parts if p) or "work order tasks"
        raise Refused(f"{g['name']} is still used by {where}. Take it off them first.")
    owned = st.conn.execute(f"SELECT count(*) AS n FROM {S}.scheduled_tasks WHERE task_group_id = %s AND maintenance_plan_id IS NOT NULL", (sid,)).fetchone()["n"]
    if owned:
        raise Refused(f"{g['name']} has steps that a Hoistra maintenance plan owns, so the CMMS leaves it alone.")
    cs = _cs(st)
    for r in _steps(st, sid):
        cs.delete("scheduled_tasks", r["id"])
    cs.delete("task_groups", sid)
    return {"deleted": sid, "name": g["name"]}


def _apply(st: Store, wo_id: str, sop_id: str) -> None:
    S = db._schema
    start = st.conn.execute(f"SELECT coalesce(max(sort_order) + 1, 0) AS n FROM {S}.work_order_tasks WHERE work_order_id = %s", (wo_id,)).fetchone()["n"]
    cs = _cs(st)
    for i, x in enumerate(_steps(st, sop_id)):
        text = x["description"] or ""
        cs.insert("work_order_tasks", {"work_order_id": wo_id, "task_group_id": sop_id, "title": text[:255],
                                       "description": text if len(text) > 255 else None, "sort_order": start + i,
                                       "estimated_hours": x["estimated_hours"], "task_type": x["task_type"], "status": "pending"})
    cs.update("work_orders", wo_id, {"task_group_id": sop_id})


def apply_to_wo(st: Store, actor: Actor, wo_id: str, sop_id: str) -> dict:
    w = st.get("wo", wo_id)
    if not w:
        raise Refused("That work order is not on record, or is outside your buildings.")
    if w.get("status") in FINISHED_WO:
        raise Refused(f"{w['ref']} is {w['status'].lower()}; its task list is a record of what was done.")
    g = _group(st, sop_id)
    sid = str(g["id"])
    row = st.conn.execute(f"SELECT task_group_id FROM {db._schema}.work_orders WHERE id = %s", (w["id"],)).fetchone()
    if row and str(row["task_group_id"] or "") == sid:
        raise Refused(f"{w['ref']} already follows {g['name']}.")
    if not _steps(st, sid):
        raise Refused(f"{g['name']} has no steps.")
    _apply(st, w["id"], sid)
    return {"wo": _reload_wo(st, w["id"]), "sop": {"id": sid, "name": g["name"]}}


def set_ppm_sop(st: Store, actor: Actor, ppm_id: str, sop_id: str | None) -> dict:
    """Point a PPM at an SOP (or at none). Work orders it raises from then on start with the SOP's steps."""
    p = st.get("ppm", ppm_id)
    if not p:
        raise Refused("That PPM is not on record, or is outside your buildings.")
    sid = str(_group(st, sop_id)["id"]) if sop_id else None
    _cs(st).update("maintenance_plans", p["id"], {"task_group_id": sid})
    return {"ppm": p["id"], "sop": sid}


def sop_of_plan(st: Store, plan_id: Any) -> str | None:
    """The SOP a PPM carries, for the rule that raises its work orders."""
    pid = _uuid(plan_id)
    r = st.conn.execute(f"SELECT task_group_id FROM {db._schema}.maintenance_plans WHERE id = %s AND organization_id::text = %s",
                        (pid, st.org)).fetchone() if pid else None
    return str(r["task_group_id"]) if r and r["task_group_id"] else None


def start_wo_with_plan_sop(st: Store, wo_id: str, plan_id: Any) -> bool:
    """A work order raised from a PPM that carries an SOP starts with the SOP's steps. True when it did."""
    sid = sop_of_plan(st, plan_id)
    if not sid or not _steps(st, sid):
        return False
    _apply(st, wo_id, sid)
    return True
