"""HTTP API for the Hoistra CMMS, and the screens (served from ../frontend)."""
from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import psycopg
from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import auth, building_docs, changes, config, db, doctext, files, imports, orchestrator, people, rbac, rules, scope, share, sheets, sops, stage3, stage4, stage5, vocab
from .body import json_body, maybe_body
from .spec import CHECKLISTS, LABELS, PRIMARY_USE, REQ
from .store import ENTITIES, LIST_KEY, Store

log = logging.getLogger("cmms")
settings = config.load()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init(settings)
    log.warning("CMMS started: auth=%s read_only=%s schema=%s", auth.MODE, settings.read_only, settings.schema)
    yield


app = FastAPI(title="Hoistra CMMS", version="0.1.0", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=2000)
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["*"], allow_headers=["*"])


# ------------------------------------------------------------------ errors
def _err(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"message": message} | extra, status_code=status)


@app.exception_handler(auth.AuthError)
def _auth_err(_: Request, e: auth.AuthError):
    return _err(e.status, str(e))


@app.exception_handler(rules.ValidationError)
def _val_err(_: Request, e: rules.ValidationError):
    return _err(422, e.message, errors=e.errors)


@app.exception_handler(rules.Refused)
def _refused(_: Request, e: rules.Refused):
    return _err(409, str(e), refs=[{"e": x[0], "id": x[1]} for x in e.refs])


@app.exception_handler(changes.ReadOnlyError)
def _ro(_: Request, e: changes.ReadOnlyError):
    return _err(403, str(e))


@app.exception_handler(changes.UndoConflict)
def _undo(_: Request, e: changes.UndoConflict):
    return _err(409, str(e))


# ------------------------------------------------------------------ who is calling
SCOPE_HEADERS = ("x-scope-country", "x-scope-portfolio", "x-scope-building", "x-acting-organization-id")


def principal(req: Request) -> auth.Principal:
    h = req.headers.get("authorization", "")
    token = h[7:] if h.lower().startswith("bearer ") else ""
    scope = {k: v for k, v in req.headers.items() if k.lower() in SCOPE_HEADERS}
    return auth.from_token(token, scope, jwt_secret=os.environ.get("CMMS_JWT_SECRET", ""), algorithm=settings.jwt_algorithm)


def actor_of(p: auth.Principal) -> rules.Actor:
    return rules.Actor(p.user_id, p.name or p.email, rbac.role_of(p))


def _store(conn, p: auth.Principal, building: str | None = None, allowed: list[str] | None | bool = False) -> Store:
    """allowed=False means the user's own buildings; reads pass the scope bar's narrower list."""
    held = p.building_ids if allowed is False else allowed
    if building and held is not None and building not in held:
        raise auth.AuthError("You do not have access to that building.", 403)
    st = Store(conn, p.org_id, settings.today, building=building or None, allowed=held)
    st.po_limit = settings.po_approval_limit
    return st.load()


def read_store(conn, p: auth.Principal, req: Request, building: str | None = None) -> Store:
    """The records a read shows: the user's buildings, narrowed by the scope bar, or one building they picked."""
    held = _read_scope(conn, p, scope.from_headers(req.headers))
    if building and held is not None and building not in held:
        held = [building] if p.building_ids is None or building in p.building_ids else held  # a building picked outside the bar still opens
    return _withhold(_store(conn, p, building, allowed=held), p)


def _withhold(st: Store, p: auth.Principal) -> Store:
    """Records that belong to a page this person may not open are left out of every read, as in Hoistra.
    Buildings stay: every page names them."""
    for e, page in auth.ENTITY_PAGE.items():
        if e != "building" and not p.may_page(page):
            st.D[LIST_KEY[e]].clear()
            st.idx[e].clear()
    return st


def _companies(conn, p: auth.Principal) -> list[dict]:
    """The companies a Hoistra superadmin can switch to (X-Acting-Organization-Id, which Hoistra honours for nobody else)."""
    if not p.is_superadmin or auth.MODE == "local":
        return []
    S = db._schema
    cc = "o.country_code" if "country_code" in db.columns(conn, "organizations") else "NULL"
    return conn.execute(f"SELECT o.id::text AS id, o.name, {cc} AS country, (SELECT count(*) FROM {S}.buildings b WHERE b.organization_id = o.id) AS buildings "
                        f"FROM {S}.organizations o ORDER BY lower(o.name)").fetchall()


def _read_scope(conn, p: auth.Principal, sc: dict) -> list[str] | None:
    """The buildings this read is held to: the user's own, narrowed by the scope bar (by Hoistra when signed in through it)."""
    if auth.MODE != "local":
        return p.scope_building_ids if p.has_scope else p.building_ids
    return scope.narrow_local(conn, p.org_id, p.building_ids, sc)


def write(p: auth.Principal, action: str, summary: Callable[[Any], str], fn: Callable[[Store, rules.Actor], Any]) -> dict:
    """One write = one transaction = one undoable entry in ops_audit_log."""
    if settings.read_only:
        raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")
    with db.connection() as conn:
        st = _store(conn, p)
        st.cs = changes.ChangeSet(conn, org_id=p.org_id, actor=p.email or p.user_id, user_id=p.user_id, action=action)
        result = fn(st, actor_of(p))
        undo_id = st.cs.finish(summary(result))
    return {"result": result, "undo": undo_id}


# ------------------------------------------------------------------ health and sign-in
@app.get("/api/health")
def health() -> dict:
    ok = True
    try:
        with db.connection(read_only=True) as conn:
            conn.execute("SELECT 1")
    except Exception as e:  # noqa: BLE001 — health reports, it does not raise
        ok = False
        log.warning("health: %s", type(e).__name__)
    return {"ok": ok, "authMode": auth.MODE, "readOnly": settings.read_only, "today": settings.today.isoformat()}


@app.post("/api/auth/login")
def login(body: dict = Depends(json_body)):
    if auth.MODE == "local":
        return auth.local_login(body.get("email", ""), body.get("password", ""), os.environ.get("CMMS_JWT_SECRET", ""), settings.jwt_algorithm)
    status, data = auth.hoistra_passthrough("login", {"email": body.get("email", ""), "password": body.get("password", "")})
    return JSONResponse(data, status_code=status)


@app.post("/api/auth/refresh")
def refresh(body: dict = Depends(json_body)):
    if auth.MODE == "local":
        return auth.local_refresh(body.get("refresh_token", ""), os.environ.get("CMMS_JWT_SECRET", ""), settings.jwt_algorithm)
    status, data = auth.hoistra_passthrough("refresh", {"refresh_token": body.get("refresh_token", "")})
    return JSONResponse(data, status_code=status)


@app.post("/api/auth/logout")
def logout(req: Request, body: dict = Depends(maybe_body)):
    if auth.MODE == "local":
        return {"ok": True}
    h = req.headers.get("authorization", "")
    status, data = auth.hoistra_passthrough("logout", body, h[7:] if h.lower().startswith("bearer ") else None)
    return JSONResponse(data, status_code=status)


@app.get("/api/auth/me")
def me(req: Request) -> dict:
    return principal(req).public()


# ------------------------------------------------------------------ reading
@app.get("/api/bootstrap")
def bootstrap(req: Request, building: str | None = None) -> dict:
    """Everything the screens need for one company (and one building, if chosen), in one read-only transaction."""
    p = principal(req)
    sc = scope.from_headers(req.headers)
    with db.connection(read_only=True) as conn:
        st = read_store(conn, p, req, building)
        org = conn.execute(f"SELECT name FROM {db._schema}.organizations WHERE id::text = %s", (p.org_id,)).fetchone()
        return {"me": p.public(), "role": rbac.public(p), "company": {"id": p.org_id, "name": (org or {}).get("name") or ""}, "companies": _companies(conn, p), "today": settings.today.isoformat(), "readOnly": settings.read_only, "authMode": auth.MODE,
                "building": building or "", "poApprovalLimit": settings.po_approval_limit, "scope": sc, "scopeOptions": scope.options(conn, p.org_id, p.building_ids),
                "records": st.D, "places": st.places, "verifySources": st.verify_sources, "teamsEditable": st.has_group_members,
                "spec": {"req": REQ, "labels": LABELS, "certTypes": st.types.rows, "frequencies": list(vocab.FREQ), "checklists": CHECKLISTS, "primaryUse": PRIMARY_USE}}


# ------------------------------------------------------------------ records
def _check_entity(p: auth.Principal, e: str) -> None:
    if e not in ENTITIES:
        raise rules.Refused(f"Unknown record type {e}.")
    if not p.may_write(e):
        raise auth.AuthError("Your account cannot change these records.", 403)


def _label(rec: dict | None) -> str:
    return (rec or {}).get("ref") or ""


@app.get("/api/records/wo/{id_}")
def work_order(id_: str, req: Request) -> dict:
    """One work order with its updates, files and history, which the lists leave out."""
    p = principal(req)
    with db.connection(read_only=True) as conn:
        st = Store(conn, p.org_id, settings.today, allowed=_read_scope(conn, p, {}))
        w = st.one_wo(id_) if p.may_page("ops") else None
    if not w:
        raise auth.AuthError("That work order is not on record, or is outside your buildings.", 404)
    return w


@app.post("/api/records/{entity}")
def create(entity: str, req: Request, body: dict = Depends(json_body)) -> dict:
    p = principal(req)
    _check_entity(p, entity)
    rbac.check_record(p, entity, "create")

    atts = body.get("attachments") or []
    if entity in ("wo", "asset") and not isinstance(atts, list):
        raise rules.ValidationError({"attachments": "Attachments must be a list of uploaded files."})

    def go(st: Store, a: rules.Actor) -> dict:
        rec = rules.save(st, a, entity, body.get("data") or {}, source=body.get("source"), why=body.get("why") or "")
        # A new work order can start with an SOP (or else its asset's checklist) and its papers, a new PPM with its SOP,
        # and a new asset with its documents, all in the same change set, so one Undo takes them all back.
        if entity == "wo" and body.get("sop"):
            rec = sops.apply_to_wo(st, a, rec["id"], str(body["sop"]))["wo"]
        elif entity == "wo" and body.get("checklist"):
            rules.use_checklist(st, a, rec["id"])
        if entity == "ppm" and body.get("sop"):
            sops.set_ppm_sop(st, a, rec["id"], str(body["sop"]))
            rec["sop"] = str(body["sop"])
        if entity == "wo":
            for x in atts:
                x = x if isinstance(x, dict) else {}
                rec = rules.attach_wo_file(st, a, rec["id"], x.get("document_id"), x.get("kind"), x.get("description") or "")["wo"]
        if entity == "asset":
            for x in atts:
                x = x if isinstance(x, dict) else {}
                rec = rules.attach_asset_doc(st, a, rec["id"], {"document_id": x.get("document_id"), "kind": x.get("kind"), "description": x.get("description") or ""})["asset"]
        return rec

    return write(p, f"create:{entity}", lambda r: f"{_label(r)} added", go)


@app.patch("/api/records/{entity}/{id_}")
def update(entity: str, id_: str, req: Request, body: dict = Depends(json_body)) -> dict:
    p = principal(req)
    _check_entity(p, entity)
    rbac.check_record(p, entity, "update")

    def go(st: Store, a: rules.Actor) -> dict:
        if entity == "wo":  # a work order is edited until it is completed or rejected
            rules.wo_edit_guard(st, id_, body.get("data") or {})
        rec = rules.save(st, a, entity, body.get("data") or {}, id_=id_, why=body.get("why") or "")
        if entity == "ppm" and "sop" in body:  # a changed SOP saves with the PPM, so one Undo takes both back
            sops.set_ppm_sop(st, a, rec["id"], str(body["sop"]) if body["sop"] else None)
            rec["sop"] = str(body["sop"] or "")
        return rec

    return write(p, f"update:{entity}", lambda r: f"{_label(r)} saved", go)


@app.delete("/api/records/{entity}/{id_}")
def remove(entity: str, id_: str, req: Request) -> dict:
    p = principal(req)
    _check_entity(p, entity)
    rbac.check_record(p, entity, "delete")
    if not p.is_admin:
        raise auth.AuthError("Only an administrator can delete records.", 403)
    return write(p, f"delete:{entity}", lambda r: f"{entity} deleted", lambda st, a: rules.delete(st, a, entity, id_) or {"deleted": id_})


# ------------------------------------------------------------------ actions that link modules
def _a(name: str, entity: str, fn: Callable[[Store, rules.Actor, dict], Any], summary: Callable[[Any], str]):
    return name, (entity, fn, summary)


def _wo_ref(r: Any) -> str:
    w = (r or {}).get("wo") if isinstance(r, dict) else None
    return (w or {}).get("ref", "")


def _doc(st: Store, document_id: Any) -> dict:
    """A file this company uploaded through POST /api/files, to link to a work order or certificate."""
    return rules.find_doc(st, document_id)


def _ref(key: str) -> Callable[[Any], str]:
    return lambda r: ((r or {}).get(key) or {}).get("ref", "") if isinstance(r, dict) else ""


ACTIONS = dict([
    _a("approve-request", "request", lambda st, a, b: rules.approve_request(st, a, b["id"], b), lambda r: f"Request approved, {_wo_ref(r)} assigned"),
    _a("reject-request", "request", lambda st, a, b: rules.reject_request(st, a, b["id"], b.get("why", "")), lambda r: "Request rejected"),
    _a("raise-ppm", "ppm", lambda st, a, b: rules.raise_from_ppm(st, a, b["id"]), lambda r: f"{_wo_ref(r)} raised from a planned task"),
    _a("raise-meter", "meter", lambda st, a, b: rules.raise_from_meter(st, a, b["id"]), lambda r: f"{_wo_ref(r)} raised from a meter"),
    _a("add-reading", "meter", lambda st, a, b: rules.add_reading(st, a, b["id"], b.get("value")), lambda r: "Meter reading added"),
    _a("renew-cert", "cert", lambda st, a, b: rules.renew_cert(st, a, b["id"]), lambda r: f"{_wo_ref(r)} raised to renew a certificate"),
    _a("record-renewal", "cert", lambda st, a, b: rules.record_renewal(st, a, b["id"], b), lambda r: f"{(r['cert'] or {}).get('ref', '')} filed"),
    _a("approve-wo", "wo", lambda st, a, b: rules.approve_wo(st, a, b["id"], b.get("why") or ""), lambda r: f"{_wo_ref(r)} approved"),
    _a("reject-wo", "wo", lambda st, a, b: rules.reject_wo(st, a, b["id"], b.get("why") or ""), lambda r: f"{_wo_ref(r)} rejected"),
    _a("start-wo", "wo", lambda st, a, b: rules.start_wo(st, a, b["id"]), lambda r: f"{_wo_ref(r)} started"),
    _a("complete-wo", "wo", lambda st, a, b: rules.complete_wo(st, a, b["id"], b), lambda r: f"{_wo_ref(r)} completed"),
    _a("reopen-wo", "wo", lambda st, a, b: rules.reopen_wo(st, a, b["id"]), lambda r: f"{_wo_ref(r)} reopened"),
    _a("assign-wo", "wo", lambda st, a, b: rules.assign_wo(st, a, b["id"], b.get("vendor"), b.get("assignee"), b.get("team"), b.get("why", "")), lambda r: f"{_wo_ref(r)} assigned"),
    _a("send-wo", "wo", lambda st, a, b: rules.send_wo(st, a, b["id"]), lambda r: f"{_wo_ref(r)} job sheet marked sent"),
    _a("add-task", "wo", lambda st, a, b: rules.add_task(st, a, b["id"], b.get("title", "")), lambda r: f"Task added to {_wo_ref(r)}"),
    _a("toggle-task", "wo", lambda st, a, b: rules.task_toggle(st, a, b["id"], int(b.get("index", -1)), bool(b.get("done"))), lambda r: f"Task updated on {_wo_ref(r)}"),
    _a("use-checklist", "wo", lambda st, a, b: rules.use_checklist(st, a, b["id"]), lambda r: f"Checklist added to {_wo_ref(r)}"),
    _a("issue-part", "wo", lambda st, a, b: rules.issue_part(st, a, b["id"], b.get("part", ""), b.get("qty", 1)), lambda r: f"Part added to {_wo_ref(r)}"),
    _a("log-time", "wo", lambda st, a, b: rules.log_time(st, a, b["id"], b.get("hours")), lambda r: f"Time logged on {_wo_ref(r)}"),
    _a("add-update", "wo", lambda st, a, b: rules.add_update(st, a, b["id"], b.get("text", ""), b.get("attachments")), lambda r: f"Update posted on {_wo_ref(r)}"),
    _a("attach-wo-file", "wo", lambda st, a, b: rules.attach_wo_file(st, a, b["id"], b.get("document_id"), b.get("kind"), b.get("description") or ""),
       lambda r: f"File attached to {_wo_ref(r)}"),
    _a("attach-asset-doc", "asset", lambda st, a, b: rules.attach_asset_doc(st, a, b["id"], b), lambda r: f"Document added to {_ref('asset')(r)}"),
    _a("add-vendor-contract", "vendor", lambda st, a, b: rules.add_vendor_contract(st, a, b["id"], b), lambda r: f"Contract added to {_ref('vendor')(r)}"),
    _a("add-vendor-doc", "vendor", lambda st, a, b: rules.add_vendor_doc(st, a, b["id"], b), lambda r: f"Document added to {_ref('vendor')(r)}"),
    _a("attach-cert-file", "cert", lambda st, a, b: rules.attach_cert_file(st, a, b["id"], _doc(st, b.get("document_id"))), lambda r: f"PDF attached to {r['cert']['ref']}"),
    _a("verify-cert", "cert", lambda st, a, b: rules.verify_cert(st, a, b["id"], b.get("outcome", ""), b.get("note", "")), lambda r: f"{r['cert']['ref']} verification recorded"),
    _a("po-status", "po", lambda st, a, b: rules.po_status(st, a, b["id"], b.get("status", ""), b.get("why", "")), lambda r: f"{r['po']['ref']} {r['po']['status'].lower()}"),
    _a("receive-po", "po", lambda st, a, b: rules.receive_po(st, a, b["id"]), lambda r: f"{r['po']['ref']} received"),
    _a("team-member", "team", lambda st, a, b: rules.team_set(st, a, b["person"], b.get("team", "")) or {"person": st.get("person", b["person"])}, lambda r: "Team membership changed"),
])


# Deciding on a work order is an administrator's job.


@app.post("/api/actions/{name}")
def action(name: str, req: Request, body: dict = Depends(json_body)) -> dict:
    p = principal(req)
    if name not in ACTIONS:
        raise rules.Refused(f"Unknown action {name}.")
    entity, fn, summary = ACTIONS[name]
    _check_entity(p, entity)
    rbac.check_action(p, name)
    if "id" in body and not isinstance(body["id"], str):
        raise rules.ValidationError({"id": "id must be text."})

    def go(st: Store, a: rules.Actor) -> Any:
        if entity == "wo" and rbac.role_of(p) == rbac.TECHNICIAN:
            rbac.check_action(p, name, rbac.assigned(st, p, body.get("id")))
        return fn(st, a, body)

    return write(p, f"action:{name}", summary, go)


@app.post("/api/undo/{audit_id}")
def undo(audit_id: str, req: Request) -> dict:
    p = principal(req)
    if settings.read_only:
        raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was changed.")
    with db.connection() as conn:
        log_row = conn.execute(f"SELECT detail->>'user_id' AS who, detail->'import'->>'id' AS import FROM {db._schema}.ops_audit_log WHERE id::text = %s AND action_type = 'cmms.change'", (audit_id,)).fetchone()
        if log_row and log_row["who"] not in (p.user_id, None) and not p.is_admin:
            raise auth.AuthError("Only the person who made a change, or an administrator, can undo it.", 403)
        who = {"org_id": p.org_id, "actor": p.email or p.user_id, "user_id": p.user_id}
        part = (log_row or {}).get("import")
        if not part:
            return changes.undo(conn, audit_id, **who)
        # an import was saved in batches: all of them go back together, the last one first, or none does
        ids = conn.execute(f"SELECT id::text AS id FROM {db._schema}.ops_audit_log WHERE organization_id::text = %s AND action_type = 'cmms.change' AND detail->'import'->>'id' = %s "
                           "ORDER BY created_at DESC, id DESC", (p.org_id, part)).fetchall()
        for r in ids:
            out = changes.undo(conn, r["id"], **who)
        return out


# ------------------------------------------------------------------ files
@app.post("/api/files")
def upload(req: Request, file: UploadFile = File(...), building: str = Form(""), private: str = Form(""), kind: str = Form(""), note: str = Form("")) -> dict:
    """A file, to link to a record afterwards. With `kind` it is a building's document, filed at once under that type with its note."""
    p = principal(req)
    if settings.read_only:
        raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")
    if rbac.role_of(p) == rbac.VIEWER:
        raise auth.AuthError("Your account can read the CMMS but not change it.", 403)
    kind, note = kind.strip(), note.strip()
    if kind:  # checked before anything is stored
        rbac.check_action(p, "add-building-doc")
        errs = {} if kind in building_docs.TYPES else {"kind": "Choose what the document is."}
        if not building:
            errs["building"] = "Choose the building."
        if len(note) > building_docs.NOTE_MAX:
            errs["note"] = f"Keep the note to {building_docs.NOTE_MAX} characters."
        if errs:
            raise rules.ValidationError(errs)
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise rules.ValidationError({"file": f"Files can be up to {settings.max_upload_bytes // 1024 // 1024} MB."})
    name = files.safe_name(file.filename or "file")
    ctype = files.guess_type(name, file.content_type)
    if not ctype:
        raise rules.ValidationError({"file": "Upload a PDF, a photo (JPG, PNG, WebP, HEIC), a Word or Excel file, or a CSV file."})
    if not files.looks_like(ctype, data[:16]):
        raise rules.ValidationError({"file": "The file's contents do not match its type."})
    secret = private in ("1", "true", "yes") and not kind
    fid, rel, size = files.store(settings.files_dir, p.org_id, data, name)
    pages = [] if secret else doctext.read(name, ctype, data)
    box = None if secret else share.store(settings)
    shared = box.put(f"{p.org_id}/{Path(rel).name}", data, ctype) if box else None

    def go(st: Store, a: rules.Actor) -> dict:
        if building and not st.get("building", building):
            raise rules.Refused("That building is not on record, or is outside your buildings.")
        own = name if secret else doctext.own_name(st.conn, name)
        dtype = kind or ("certificate" if ctype == "application/pdf" else "attachment")
        r = st.cs.insert("documents", {"document_id": fid, "building_id": building or None,
                                       "doc_type": dtype,
                                       "title": note or own, "file_name": own, "blob_url": shared or f"/api/files/{fid}", "uploaded_at": rules.now(), "organization_id": p.org_id,
                                       "sensitivity": "personal" if secret else "internal"})
        read = not secret and doctext.file_text(st, fid, own, ctype, dtype, data, pages, p.user_id)
        return {"document_id": str(r["document_id"]), "file_name": own, "searchable": read, "url": f"/api/files/{fid}", "size": size, "path": rel}

    out = write(p, "upload", lambda r: f"{name} filed on a building" if kind else f"{name} uploaded", go)
    res = out["result"]
    _FILE_PATHS[res["document_id"]] = res.pop("path")
    return out


_FILE_PATHS: dict[str, str] = {}


@app.get("/api/files/{document_id}")
def download(document_id: str, req: Request):
    p = principal(req)
    with db.connection(read_only=True) as conn:
        d = conn.execute(f"SELECT * FROM {db._schema}.documents WHERE document_id::text = %s AND organization_id::text = %s", (document_id, p.org_id)).fetchone()
        # A personal paper (passport, ID) opens only for its person and an administrator; to anyone else it does not exist.
        if d and (d.get("sensitivity") or "") == "personal" and not people.may_see_private(p.user_id, rbac.role_of(p), people.file_owner(conn, p.org_id, d)):
            d = None
    if not d:
        return _err(404, "No such file.")
    rel = _FILE_PATHS.get(document_id)
    base = Path(settings.files_dir) / p.org_id
    if not rel:
        hit = next(iter(base.glob(document_id + ".*")), None) if base.exists() else None
        if not hit:  # kept on another CMMS server, or by Hoistra: read from the shared storage
            box = share.store(settings)
            got = box.get(d.get("blob_url") or "") if box else None
            if got:
                return Response(got[0], media_type=got[1], headers={"Content-Disposition": "inline; filename*=UTF-8''" + quote(d["file_name"] or "file"), "Cache-Control": "private, no-store"})
            return _err(404, "The file is not on this CMMS server.")
        rel = str(hit.relative_to(settings.files_dir))
    path = files.path_for(settings.files_dir, rel)
    return FileResponse(path, filename=d["file_name"] or path.name, content_disposition_type="inline")


# ------------------------------------------------------------------ import
def _may_import(p: auth.Principal) -> None:
    if not p.is_admin:
        raise auth.AuthError("Only an administrator can import files.", 403)


@app.post("/api/imports/read")
def import_read(req: Request, file: UploadFile = File(...)) -> dict:
    """An Excel workbook or a CSV file as rows, one set per sheet. The file is read and let go: nothing is stored."""
    _may_import(principal(req))
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise rules.ValidationError({"file": f"Files can be up to {settings.max_upload_bytes // 1024 // 1024} MB."})
    return sheets.read(files.safe_name(file.filename or "file"), data)


@app.post("/api/imports/preview")
def import_preview(req: Request, body: dict = Depends(json_body)) -> dict:
    p = principal(req)
    _may_import(p)
    e = body.get("entity") or imports.detect_entity(body.get("headers") or [])
    with db.connection(read_only=True) as conn:
        return imports.preview(_store(conn, p), e, *_rows_of(body))


def _rows_of(body: dict) -> tuple:
    rows = body.get("rows") or []
    if len(rows) > sheets.MAX_ROWS:
        raise rules.ValidationError({"file": f"One import takes up to {sheets.MAX_ROWS:,} rows. Split the file, or bring it in through Hoistra."})
    return body.get("headers") or [], rows, body.get("map"), body.get("fixes"), body.get("monthsFirst")


def _import(p: auth.Principal, e: str, name: str, args: tuple):
    """Saves an import batch by batch, saying how far it is. Each batch is a transaction of its own; the last thing said is the result."""
    iid, undo_id, stopped = str(uuid.uuid4()), None, ""
    with db.connection() as conn:
        st = _store(conn, p)
        run = imports.Run(e, name, imports.preview(st, e, *args), lambda c: _store(c, p), actor_of(p))
        run.begin(conn, st)
        conn.rollback()  # reading is over: nothing is held while the first batch is prepared
        todo = run.order()
        yield {"type": "progress", "done": 0, "total": len(todo)}

        def begin(st: Store) -> None:
            st.cs = changes.ChangeSet(conn, org_id=p.org_id, actor=p.email or p.user_id, user_id=p.user_id, action="import")
        for at in range(0, len(todo), imports.BATCH):
            was = (len(run.added), len(run.updated), len(run.held))
            try:
                run.batch(conn, todo[at:at + imports.BATCH], begin)
                cs = run.st.cs
                cs.about = {"import": {"id": iid, "name": name, "added": len(run.added) - was[0], "updated": len(run.updated) - was[1], "held": len(run.held) - was[2]}}
                undo_id = cs.finish(f"Imported {name}") or undo_id
                conn.commit()
            except psycopg.Error as err:  # the connection itself failed: what is saved stays saved, and can be undone
                log.warning("import stopped: %s", type(err).__name__)
                stopped = "The connection to the database was lost part way. The rows below are saved; import the file again to add the rest."
                del run.added[was[0]:], run.updated[was[1]:], run.held[was[2]:]
                break
            yield {"type": "progress", "done": min(at + imports.BATCH, len(todo)), "total": len(todo)}
    yield {"type": "result", "result": run.result() | ({"stopped": stopped} if stopped else {}), "undo": undo_id}


@app.post("/api/imports")
def import_commit(req: Request, body: dict = Depends(json_body)):
    p = principal(req)
    _may_import(p)
    e = body.get("entity") or imports.detect_entity(body.get("headers") or [])
    _check_entity(p, e)
    if settings.read_only:
        raise changes.ReadOnlyError("The CMMS is connected read-only (CMMS_READ_ONLY=true). Nothing was saved.")
    work = _import(p, e, (body.get("name") or "import.csv")[:200], _rows_of(body))
    if not body.get("stream"):
        out = list(work)[-1]
        return {"result": out["result"], "undo": out["undo"]}

    def lines():
        try:
            for x in work:
                yield "data: " + json.dumps(x, default=str) + "\n\n"
        except Exception as err:  # noqa: BLE001 — the answer has started, so what went wrong is said in it
            log.exception("import failed")
            yield "data: " + json.dumps({"type": "error", "text": str(err) if isinstance(err, (rules.Refused, auth.AuthError)) else "The import stopped because of a problem on the server. Check Imports before trying again."}) + "\n\n"
    return StreamingResponse(lines(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/imports")
def import_list(req: Request) -> list[dict]:
    """One line per import, however many batches it was saved in."""
    p = principal(req)
    with db.connection(read_only=True) as conn:
        rows = conn.execute(f"SELECT l.id, l.created_at, l.detail->>'summary' AS summary, l.detail->'import' AS part, l.detail->>'user_id' AS who, l.detail->>'undone_by' AS old_undo, "
                            f"EXISTS (SELECT 1 FROM {db._schema}.ops_audit_log u WHERE u.action_type = 'cmms.undo' AND u.detail->>'undid' = l.id::text) AS undone "
                            f"FROM {db._schema}.ops_audit_log l WHERE l.organization_id::text = %s AND l.action_type = 'cmms.change' "
                            "AND l.detail->>'action' = 'import' ORDER BY l.created_at DESC LIMIT 400", (p.org_id,)).fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        part = r["part"] or {}
        x = out.setdefault(part.get("id") or str(r["id"]), {"id": str(r["id"]), "at": r["created_at"].isoformat(), "summary": r["summary"] or "", "undone": bool(r["undone"] or r["old_undo"]),
                                                            "mine": r["who"] == p.user_id, "n": [0, 0, 0], "name": part.get("name")})
        x["n"] = [a + int(part.get(k) or 0) for a, k in zip(x["n"], ("added", "updated", "held"))]
    for x in out.values():
        n, name = x.pop("n"), x.pop("name")
        if name:
            x["summary"] = f"Imported {name}: {n[0]:,} added, {n[1]:,} updated" + (f", {n[2]:,} to finish" if n[2] else "")
    return list(out.values())[:50]


# ------------------------------------------------------------------ Ask Hoistra: the same orchestrator as Hoistra's chat
def _may_ask() -> str:
    """Why a question cannot go to Hoistra from here, or ''. A conversation is saved in Hoistra, so a read-only CMMS sends none."""
    if not orchestrator.enabled():
        return "This copy of the CMMS is not connected to Hoistra."
    return "The CMMS is connected read-only, and a conversation would be saved in Hoistra." if settings.read_only else ""


@app.get("/api/orchestrator")
def orchestrator_status(req: Request) -> dict:
    principal(req)
    why = _may_ask()
    ok = not why and orchestrator.connected()
    return {"connected": ok, "reason": "" if ok else why or orchestrator.NOT_RUNNING}


@app.get("/api/orchestrator/threads/{session_id}")
def orchestrator_thread(session_id: str, req: Request) -> dict:
    p = principal(req)
    return {"thread": None if _may_ask() else orchestrator.thread(p, req.headers.get("authorization", ""), session_id)}


@app.post("/api/orchestrator/ask")
def orchestrator_ask(req: Request, body: dict = Depends(json_body)) -> StreamingResponse:
    p = principal(req)
    why = _may_ask()
    if why:
        raise rules.Refused(why)
    message, session = str(body.get("message") or "").strip(), str(body.get("session_id") or "")
    if not message or len(message) > orchestrator.MAX_MESSAGE:
        raise rules.ValidationError({"message": f"Ask in up to {orchestrator.MAX_MESSAGE} characters."})
    if not orchestrator.SESSION.match(session):
        raise rules.ValidationError({"session_id": "This conversation has no valid id. Start a new one."})
    lines = orchestrator.ask(p, req.headers.get("authorization", ""), scope.from_headers(req.headers), message, session, str(body.get("context") or "")[:2000])
    return StreamingResponse(lines, media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ SOP library and adding a building (app/stage3.py)
stage3.register(app, principal=principal, write=write, settings=settings, scope_headers=SCOPE_HEADERS)
stage4.register(app, principal=principal, write=write, read_store=read_store)
stage5.register(app, principal=principal, write=write, settings=settings)


# ------------------------------------------------------------------ the screens
FRONTEND = Path(os.environ.get("CMMS_FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))


class Screens(StaticFiles):
    """The browser keeps its copies but asks each time whether they are still current (a quick 304 when they are). Without
    this it went on using old scripts against a newer server after an update."""

    def file_response(self, *args: Any, **kw: Any):
        r = super().file_response(*args, **kw)
        r.headers["Cache-Control"] = "no-cache"
        return r


if FRONTEND.exists():
    app.mount("/", Screens(directory=str(FRONTEND), html=True), name="frontend")
