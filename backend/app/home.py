"""Home: numbers to read at a glance, and who is in today.

Work order figures come straight from work_orders for the buildings in view, so they are not limited to the
work orders the screens load. Presence reads Hoistra's own staff tables: technicians.availability_status
(available | busy | on_leave) for the people who take jobs, and staff_shifts joined to employees for the site
team's shifts today. Hoistra has no record of who actually came in, so that is marked here, a day at a time, as rows of
ops_audit_log (action_type 'cmms.presence'); the last mark of the day counts.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Callable

from psycopg.types.json import Jsonb

from . import catalog, db, rules, vocab
from .store import Store

WEEKS = 8
# Status words are compared in lower case, as Hoistra does: imported work orders say Completed, the CMMS writes completed.
DONE = "('completed', 'complete', 'done', 'resolved', 'finished', 'closed')"
REJECTED = "('cancelled', 'canceled', 'rejected', 'void')"


def _bfilter(st: Store, alias: str = "") -> tuple[str, dict]:
    ids = list(st.idx["building"]) if st.scoped else None
    col = (alias + "." if alias else "") + "building_id"
    return (f" AND {col} = ANY(%(bs)s::uuid[])", {"bs": ids}) if ids is not None else ("", {})


def _pct(n: int, d: int) -> float | None:
    return round(100.0 * n / d, 1) if d else None


def work_orders(st: Store) -> dict:
    S = db._schema
    bf, bp = _bfilter(st)
    p = {"o": st.org, "today": st.today, "d30": st.today - timedelta(days=30), "d90": st.today - timedelta(days=90),
         "w0": st.today - timedelta(days=st.today.weekday() + 7 * (WEEKS - 1))} | bp
    base = f"FROM {S}.work_orders WHERE organization_id::text = %(o)s AND coalesce(wo_type, 'work_order') <> 'request'{bf}"
    # A work order on no site is usually an imported cost line. The Work orders page lists those apart and says so; so do these figures.
    homeless = st.conn.execute(f"SELECT count(*) AS n {base} AND building_id IS NULL AND asset_id IS NULL AND coalesce(lower(status), 'open') NOT IN {DONE} AND coalesce(lower(status), 'open') NOT IN {REJECTED}", p).fetchone()["n"]
    base += " AND (building_id IS NOT NULL OR asset_id IS NOT NULL)"
    by_status: dict[str, int] = {k: 0 for k in vocab.WO_STATUS}
    overdue = 0
    for r in st.conn.execute(f"SELECT status, (sla_due_at IS NOT NULL AND sla_due_at::date < %(today)s) AS late, count(*) AS n {base} GROUP BY 1, 2", p).fetchall():
        word = vocab.read(vocab.WO_STATUS_READ, r["status"], "Approved")
        if word == "Completed" or word == "Rejected":
            continue  # counted below over a window, not since the beginning of time
        by_status[word] = by_status.get(word, 0) + r["n"]
        if r["late"]:
            overdue += r["n"]
    done = st.conn.execute(
        f"SELECT count(*) FILTER (WHERE completed_at::date >= %(d30)s) AS d30, "
        f"count(*) FILTER (WHERE completed_at::date >= %(d90)s) AS d90, "
        f"count(*) FILTER (WHERE completed_at::date >= %(d90)s AND sla_due_at IS NOT NULL) AS d90_due, "
        f"count(*) FILTER (WHERE completed_at::date >= %(d90)s AND sla_due_at IS NOT NULL AND completed_at::date <= sla_due_at::date) AS d90_on_time, "
        f"avg(EXTRACT(EPOCH FROM (completed_at - coalesce(reported_at, raised_at, created_at))) / 86400.0) FILTER (WHERE completed_at::date >= %(d90)s) AS avg_days "
        f"{base} AND lower(status) IN {DONE} AND completed_at IS NOT NULL", p).fetchone()
    rej = st.conn.execute(f"SELECT count(*) AS n {base} AND lower(status) IN {REJECTED} AND coalesce(updated_at, created_at)::date >= %(d30)s", p).fetchone()["n"]
    by_status["Completed"], by_status["Rejected"] = done["d30"], rej
    mix = st.conn.execute(f"SELECT lower(coalesce(nullif(wo_type, 'work_order'), maintenance_type, 'reactive')) AS t, count(*) AS n {base} "
                          f"AND coalesce(reported_at, raised_at, created_at)::date >= %(d90)s GROUP BY 1", p).fetchall()
    total90 = sum(r["n"] for r in mix)
    planned90 = sum(r["n"] for r in mix if catalog.wo_kind(r["t"], None) != "Reactive")
    weeks = {p["w0"] + timedelta(weeks=i): {"raised": 0, "completed": 0} for i in range(WEEKS)}
    for col, key in (("coalesce(reported_at, raised_at, created_at)", "raised"), ("completed_at", "completed")):
        for r in st.conn.execute(f"SELECT date_trunc('week', {col})::date AS w, count(*) AS n {base} AND {col} IS NOT NULL AND {col}::date >= %(w0)s GROUP BY 1", p).fetchall():
            if r["w"] in weeks:
                weeks[r["w"]][key] += r["n"]
    return {"byStatus": by_status, "noBuilding": homeless, "overdue": overdue, "completed30": done["d30"],
            "avgDaysToComplete": round(float(done["avg_days"]), 1) if done["avg_days"] is not None else None,
            "onTimePct": _pct(done["d90_on_time"], done["d90_due"]), "plannedPct": _pct(planned90, total90),
            "weeks": [{"week": w.isoformat()} | v for w, v in sorted(weeks.items())]}


def spend(st: Store) -> dict:
    S = db._schema
    month0 = st.today.replace(day=1)
    bf, bp = _bfilter(st)
    po = st.conn.execute(f"SELECT coalesce(sum(total_amount), 0) AS n FROM {S}.purchase_orders WHERE organization_id::text = %(o)s "
                         "AND lower(status) IN ('approved', 'received', 'ordered', 'complete', 'closed') AND created_at::date >= %(m)s", {"o": st.org, "m": month0}).fetchone()["n"]
    wo = st.conn.execute(f"SELECT building_id::text AS b, coalesce(sum(actual_cost), 0) AS n FROM {S}.work_orders WHERE organization_id::text = %(o)s "
                         f"AND lower(status) IN {DONE} AND completed_at::date >= %(m)s{bf} GROUP BY 1", {"o": st.org, "m": month0} | bp).fetchall()
    by: dict[str, float] = {}
    for r in wo:  # a cost is in its building's money, so the countries are not added together
        c = st.country.get(r["b"] or "", "")
        by[c] = by.get(c, 0.0) + float(r["n"])
    return {"month": month0.isoformat(), "purchaseOrders": float(po), "workOrders": round(sum(by.values()), 2), "workOrdersBy": by}


def registers(st: Store) -> dict:
    certs: dict[str, int] = {"ok": 0, "warn": 0, "risk": 0}
    for c in rules.live_certs(st):
        tone = rules.cert_state(st, c)[1]
        certs[tone] = certs.get(tone, 0) + 1
    ppm = st.list("ppm")
    due = [rules.days(st, x.get("nextDue")) for x in ppm]
    meters = [m for m in st.list("meter") if m.get("readings") and rules.meter_alert(m) is not None and float(m["readings"][-1]) > rules.meter_alert(m)]
    reqs = st.list("request")
    return {"certs": {"valid": certs.get("ok", 0), "attention": certs.get("warn", 0), "expiredOrFailed": certs.get("risk", 0)},
            "ppm": {"overdue": sum(1 for d in due if d is not None and d < 0), "due30": sum(1 for d in due if d is not None and 0 <= d <= 30)},
            "meters": {"aboveAlert": len(meters)},
            "tickets": {"pending": sum(1 for r in reqs if r.get("decision") == "Pending"), "open": sum(1 for r in reqs if r.get("status") == "Open")}}


def _on_shift(start: time, end: time, now: time) -> bool:
    return start <= now < end if start < end else (now >= start or now < end)  # a night shift runs past midnight


def presence(st: Store, now: datetime) -> dict:
    S = db._schema
    techs = []
    for r in st.conn.execute(f"SELECT t.user_id::text AS user, t.availability_status AS status, t.trade, u.full_name AS name, u.job_title "
                             f"FROM {S}.technicians t JOIN {S}.users u ON u.id = t.user_id WHERE t.organization_id::text = %s AND NOT coalesce(u.is_group, false) "
                             "ORDER BY u.full_name", (st.org,)).fetchall():
        s = (r["status"] or "").strip().lower()
        busy = sum(1 for w in st.list("wo") if w.get("assignee") == r["user"] and w.get("status") == "In progress")
        techs.append({"user": r["user"], "name": r["name"] or "", "trade": r["trade"] or r["job_title"] or "",
                      "status": {"available": "Available", "busy": "Busy", "on_leave": "On leave"}.get(s, "Not set"), "jobsInProgress": busy})
    counts: dict[str, int] = {}
    for t in techs:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    shifts = {"now": [], "later": [], "done": []}
    off: list[dict] = []
    has = db.has_table(st.conn, "staff_shifts") and db.has_table(st.conn, "employees")
    if has:
        bf, bp = _bfilter(st, "s")
        seen = set()
        for r in st.conn.execute(f"SELECT s.employee_id::text AS emp, s.building_id::text AS building, s.start_time, s.end_time, s.shift_type, "
                                 f"e.full_name AS name, e.job_title FROM {S}.staff_shifts s LEFT JOIN {S}.employees e ON e.id = s.employee_id "
                                 f"WHERE s.organization_id::text = %(o)s AND s.shift_date = %(d)s{bf} ORDER BY s.start_time, e.full_name",
                                 {"o": st.org, "d": now.date()} | bp).fetchall():
            seen.add(r["emp"])
            x = {"emp": r["emp"], "name": r["name"] or "Staff member", "role": r["job_title"] or "", "building": r["building"],
                 "from": r["start_time"].strftime("%H:%M"), "to": r["end_time"].strftime("%H:%M"), "type": r["shift_type"] or ""}
            t = now.time()
            shifts["now" if _on_shift(r["start_time"], r["end_time"], t) else "later" if t < r["start_time"] else "done"].append(x)
        bf, bp = _bfilter(st)
        for r in st.conn.execute(f"SELECT id::text AS emp, full_name AS name, job_title, building_id::text AS building FROM {S}.employees "
                                 f"WHERE organization_id::text = %(o)s AND (termination_date IS NULL OR termination_date > %(d)s) "
                                 f"AND lower(coalesce(employment_status, 'active')) NOT IN ('terminated', 'inactive', 'left'){bf} ORDER BY full_name",
                                 {"o": st.org, "d": now.date()} | bp).fetchall():
            if r["emp"] not in seen:
                off.append({"name": r["name"] or "Staff member", "role": r["job_title"] or "", "building": r["building"]})
    marks = {r["k"]: r["s"] for r in st.conn.execute(f"SELECT detail->>'who' AS k, detail->>'state' AS s FROM {S}.ops_audit_log WHERE organization_id::text = %s "
                                                     "AND action_type = 'cmms.presence' AND created_at > now() - interval '3 days' AND detail->>'date' = %s ORDER BY created_at, id",
                                                     (st.org, now.date().isoformat())).fetchall()}
    due = {x["emp"]: x for k in ("now", "later", "done") for x in shifts[k]}
    roll = [{"who": "user:" + x["id"], "name": x["name"], "role": x.get("role") or "", "building": "", "shift": ""} for x in st.list("person")]
    roll += [{"who": "employee:" + k, "name": x["name"], "role": x["role"], "building": x["building"], "shift": x["from"] + "–" + x["to"]} for k, x in due.items()]
    for x in roll:
        x["state"] = marks.get(x["who"]) or ""
    return {"asOf": now.strftime("%Y-%m-%d %H:%M"), "roll": roll, "technicians": techs, "technicianCounts": counts, "shifts": shifts,
            "offToday": off[:100], "offTodayCount": len(off), "hasShiftData": has}


def mark(st: Store, actor: rules.Actor, who: str, state: str, may_mark_others: bool) -> dict:
    """Someone is present or absent today; an empty state takes the mark away."""
    kind, _, pid = str(who or "").partition(":")
    if state not in ("present", "absent", ""):
        raise rules.ValidationError({"state": "Choose present or absent."})
    if not may_mark_others and who != f"user:{actor.user_id}":
        raise rules.Refused("Only a facility manager or an administrator marks other people.")
    name = (st.get("person", pid) or {}).get("name") if kind == "user" else None
    if kind == "employee" and db.has_table(st.conn, "employees"):
        r = st.conn.execute(f"SELECT full_name, building_id::text AS b FROM {db._schema}.employees WHERE id::text = %s AND organization_id::text = %s", (pid, st.org)).fetchone()
        name = r["full_name"] if r and (st.allowed is None or r["b"] in st.allowed) else None
    if not name:
        raise rules.Refused("That person is not on record, or is outside your buildings.")
    st.conn.execute(f"INSERT INTO {db._schema}.ops_audit_log (organization_id, actor, action_type, detail) VALUES (%s, %s, 'cmms.presence', %s)",
                    (st.org, actor.label[:160], Jsonb({"cmms": 1, "date": st.today.isoformat(), "who": who, "state": state, "user_id": actor.user_id})))
    return {"who": who, "name": name, "state": state}


def summary(st: Store, now: datetime | None = None, may_page: Callable[[str], bool] = lambda page: True) -> dict:
    """A figure from a page the person may not open is null, which Home shows as a dash: not zero, which would be a claim."""
    now = now or datetime.combine(st.today, datetime.now().time())
    ops, r = may_page("ops"), registers(st)
    return {"today": st.today.isoformat(), "wo": work_orders(st) if ops else None, "spend": spend(st) if ops and may_page("assets") else None,
            "certs": r["certs"] if may_page("compliance") else None, "ppm": r["ppm"] if ops else None, "tickets": r["tickets"] if ops else None,
            "meters": r["meters"] if may_page("energy") else None, "presence": presence(st, now) if ops else None}
