"""Routes for the SOP library and for adding a building. main.py calls register() once at start-up."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, FastAPI, Request

from . import auth, building_docs, buildings, changes, db, rbac, rules, share, sops
from .body import json_body
from .rules import ValidationError


def register(app: FastAPI, *, principal: Callable[[Request], auth.Principal], write: Callable[..., dict], settings: Any,
             scope_headers: tuple[str, ...]) -> None:

    def _may(p: auth.Principal, entity: str, op: str = "update") -> None:
        if not p.may_write(entity):
            raise auth.AuthError("Your account cannot change these records.", 403)
        rbac.check_record(p, entity, op)

    # ------------------------------------------------------------------ SOP library
    @app.get("/api/sops")
    def sop_list(req: Request) -> dict:
        p = principal(req)
        with db.connection(read_only=True) as conn:
            return {"sops": sops.list_sops(conn, p.org_id) if p.may_page("ops") else [], "templates": sops.templates()}

    @app.post("/api/sops")
    def sop_create(req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        if not p.may_write("ppm"):
            raise auth.AuthError("Your account cannot change these records.", 403)
        rbac.check_action(p, "create-sop")  # whoever does the work may write a new SOP; editing and deleting one stay with staff
        return write(p, "create:sop", lambda r: f"{r['name']} SOP added", lambda st, a: sops.save_sop(st, a, b.get("data") or {}))

    @app.patch("/api/sops/{sop_id}")
    def sop_update(sop_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _may(p, "ppm")
        return write(p, "update:sop", lambda r: f"{r['name']} SOP saved", lambda st, a: sops.save_sop(st, a, b.get("data") or {}, sop_id))

    @app.delete("/api/sops/{sop_id}")
    def sop_delete(sop_id: str, req: Request) -> dict:
        p = principal(req)
        if not p.is_admin:
            raise auth.AuthError("Only an administrator can delete an SOP.", 403)
        return write(p, "delete:sop", lambda r: f"{r['name']} SOP deleted", lambda st, a: sops.delete_sop(st, a, sop_id))

    @app.post("/api/sops/{sop_id}/apply")
    def sop_apply(sop_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        if not p.may_write("wo"):
            raise auth.AuthError("Your account cannot change these records.", 403)
        rbac.check_action(p, "apply-sop")
        if not isinstance(b.get("wo"), str):
            raise ValidationError({"wo": "Choose the work order."})

        def go(st, a):
            if rbac.role_of(p) == rbac.TECHNICIAN:
                rbac.check_action(p, "apply-sop", rbac.assigned(st, p, b["wo"]))
            return sops.apply_to_wo(st, a, b["wo"], sop_id)

        return write(p, "action:apply-sop", lambda r: f"{r['sop']['name']} added to {r['wo']['ref']}", go)

    @app.post("/api/ppm/{ppm_id}/sop")
    def ppm_sop(ppm_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _may(p, "ppm")
        sop = b.get("sop")
        if sop is not None and not isinstance(sop, str):
            raise ValidationError({"sop": "Choose an SOP, or none."})
        return write(p, "action:ppm-sop", lambda r: "PPM SOP set" if r["sop"] else "PPM SOP removed",
                     lambda st, a: sops.set_ppm_sop(st, a, ppm_id, sop or None))

    # ------------------------------------------------------------------ floors and spaces (picked in the asset and work order forms)
    @app.post("/api/places/floor")
    def place_floor(req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _may(p, "asset", "create")
        return write(p, "create:floor", lambda r: f"{r['floor']['name']} added",
                     lambda st, a: rules.add_floor(st, a, str(b.get("building") or ""), b.get("name"), b.get("level")))

    @app.post("/api/places/space")
    def place_space(req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _may(p, "asset", "create")
        return write(p, "create:space", lambda r: f"{r['space']['name']} added",
                     lambda st, a: rules.add_space(st, a, str(b.get("building") or ""), b.get("floor"), b.get("name"), b.get("type")))

    # ------------------------------------------------------------------ adding a building
    def _token(req: Request) -> str:
        h = req.headers.get("authorization", "")
        return h[7:] if h.lower().startswith("bearer ") else ""

    def _scope(req: Request) -> dict[str, str]:
        return {k: v for k, v in req.headers.items() if k.lower() in scope_headers}

    @app.get("/api/buildings/options")
    def building_options(req: Request) -> dict:
        p = principal(req)
        with db.connection(read_only=True) as conn:
            sites, pfs = buildings.sites(conn, p.org_id), buildings.portfolios(conn, p.org_id)
        return buildings.options() | {"via": "hoistra" if auth.MODE != "local" else "local", "sites": sites, "portfolios": pfs, "docTypes": building_docs.types()}

    def _building(conn, p: auth.Principal, building_id: str) -> dict:
        b = buildings.current(conn, p.org_id, building_id) if building_docs.may_read(conn, p, building_id) else None
        if not b:
            raise auth.AuthError("That building is not on record, or is outside your buildings.", 404)
        return b

    @app.get("/api/buildings/{building_id}/form")
    def building_form(building_id: str, req: Request) -> dict:
        """One building as the Edit form shows it, floor area in square metres."""
        p = principal(req)
        with db.connection(read_only=True) as conn:
            return _building(conn, p, building_id)

    @app.patch("/api/buildings/{building_id}")
    def building_edit(building_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _may(p, "building")
        if settings.read_only:
            raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")
        data, opened = b.get("data"), b.get("updated_at")
        if not isinstance(data, dict):
            raise ValidationError({"name": "Send the building as a JSON object."})
        who = p.email or p.user_id or ""
        if auth.MODE == "local":
            return write(p, "update:building", lambda r: "Building saved", lambda st, a: buildings.edit_local(st, building_id, _building(st.conn, p, building_id), data, opened, who))
        with db.connection(read_only=True) as conn:
            was = _building(conn, p, building_id)
        # Hoistra writes it and keeps its own audit row; the CMMS cannot undo an edit Hoistra made.
        return {"result": buildings.hoistra_edit(_token(req), _scope(req), building_id, was, data, opened, who), "undo": None}

    @app.get("/api/buildings/{building_id}/documents")
    def building_documents(building_id: str, req: Request) -> dict:
        """The documents filed on a building, by Hoistra or by the CMMS, and the types a new one can be."""
        p = principal(req)
        with db.connection(read_only=True) as conn:
            if not building_docs.may_read(conn, p, building_id):
                raise auth.AuthError("That building is not on record, or is outside your buildings.", 404)
            return {"documents": building_docs.list_for(conn, p, building_id, share.store(settings)), "types": building_docs.types()}

    @app.get("/api/buildings/next-code")
    def building_next_code(req: Request) -> dict:
        p = principal(req)
        q = dict(req.query_params)
        if auth.MODE != "local":
            return {"code": buildings.hoistra_next_code(_token(req), _scope(req), q, p.org_id)}
        with db.connection(read_only=True) as conn:
            return {"code": buildings.preview_local(conn, p.org_id, q)}

    @app.post("/api/buildings")
    def building_create(req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        if not p.is_admin:
            raise auth.AuthError("Only an administrator can add a building.", 403)
        if settings.read_only:
            raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")
        data = b.get("data") or {}
        if not isinstance(data, dict):
            raise ValidationError({"name": "Send the building as a JSON object."})
        if auth.MODE != "local":
            # Hoistra writes it and keeps its own audit row; the CMMS cannot undo a building Hoistra made.
            with db.connection(read_only=True) as conn:
                pf = buildings.portfolio_of(conn, p.org_id, data.get("portfolio_id"))
            return {"result": buildings.hoistra_create(_token(req), _scope(req), data, p.email or p.user_id or "", p.org_id, pf), "undo": None}
        return write(p, "create:building", lambda r: f"{r['code']} added", lambda st, a: buildings.create_local(st, a, data))

