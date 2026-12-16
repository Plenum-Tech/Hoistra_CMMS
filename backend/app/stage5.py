"""Routes for the vendor's link to one work order (app/vendor_link.py). main.py calls register() once at start-up."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, FastAPI, Request

from . import auth, changes, db, rbac, rules, vendor_link
from .body import json_body
from .store import Store


def register(app: FastAPI, *, principal: Callable[[Request], auth.Principal], write: Callable[..., dict], settings: Any) -> None:

    @app.post("/api/work-orders/{wo_id}/vendor-link")
    def make_link(wo_id: str, req: Request) -> dict:
        p = principal(req)
        if not p.may_write("wo"):
            raise auth.AuthError("Your account cannot change these records.", 403)
        rbac.check_record(p, "wo", "update")

        def go(st: Store, a: rules.Actor) -> dict:
            w = st.get("wo", wo_id)
            v = st.get("vendor", (w or {}).get("vendor"))
            if not w or not v:
                raise rules.Refused("Assign a vendor first.")
            if w["status"] not in vendor_link.OPEN:
                raise rules.Refused(f"{w['ref']} is {w['status'].lower()}. A vendor gets a link once the work order is approved.")
            if rules.wo_blocked(st, w):
                raise rules.Refused(f"{v['name']} is blocked, so no link is made.")
            token, until = vendor_link.make(settings.files_dir, st.org, w)
            rules._history(st, a, w["id"], None, None, f"Link made for {v['name']}, good for {vendor_link.DAYS} days.")
            return {"path": "/job.html#" + token, "until": until, "vendor": v["name"], "ref": w["ref"]}

        return {"result": write(p, "action:vendor-link", lambda r: f"Vendor link made for {r['ref']}", go)["result"], "undo": None}

    # ---- what the link itself may do. The token is in a header, so it is in no server log.
    def _open(req: Request) -> dict:
        return vendor_link.read(settings.files_dir, req.headers.get("x-vendor-link", ""))

    def _read(conn, d: dict) -> dict:
        org = conn.execute(f"SELECT name FROM {db._schema}.organizations WHERE id::text = %s", (d["o"],)).fetchone()
        return vendor_link.view(Store(conn, d["o"], settings.today).load(), d, (org or {}).get("name") or "")

    @app.get("/api/vendor-job")
    def job(req: Request) -> dict:
        d = _open(req)
        with db.connection(read_only=True) as conn:
            return _read(conn, d)

    def _change(d: dict, action: str, summary: str, fn: Callable[[Store, dict], Any]) -> dict:
        if settings.read_only:
            raise changes.ReadOnlyError("This is read-only at the moment. Nothing was saved.")
        with db.connection() as conn:
            st = Store(conn, d["o"], settings.today).load()
            who = (st.get("vendor", d["v"]) or {}).get("name", "")
            st.cs = changes.ChangeSet(conn, org_id=d["o"], actor=f"vendor: {who}", user_id=None, action=action)
            fn(st, d)
            st.cs.finish(summary)
        with db.connection(read_only=True) as conn:
            return _read(conn, d)

    @app.post("/api/vendor-job/sop")
    def job_sop(req: Request, b: dict = Depends(json_body)) -> dict:
        return _change(_open(req), "vendor:sop", "SOP chosen by the vendor", lambda st, d: vendor_link.use_sop(st, d, b))

    @app.post("/api/vendor-job/step")
    def job_step(req: Request, b: dict = Depends(json_body)) -> dict:
        return _change(_open(req), "vendor:step", "Step ticked by the vendor", lambda st, d: vendor_link.tick(st, d, b))
