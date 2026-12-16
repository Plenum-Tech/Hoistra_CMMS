"""Routes for Home (numbers and presence) and people profiles. main.py calls register() once at start-up."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, FastAPI, Request

from . import auth, db, home, people, rbac
from .body import json_body


def register(app: FastAPI, *, principal: Callable[[Request], auth.Principal], write: Callable[..., dict], read_store: Callable[..., Any]) -> None:

    def _writer(p: auth.Principal) -> None:
        if rbac.role_of(p) == rbac.VIEWER:
            raise auth.AuthError("Your account can read the CMMS but not change it.", 403)

    @app.get("/api/home")
    def home_summary(req: Request, building: str | None = None) -> dict:
        p = principal(req)
        with db.connection(read_only=True) as conn:
            return home.summary(read_store(conn, p, req, building), may_page=p.may_page)

    @app.post("/api/home/presence")
    def home_presence(req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:presence", lambda r: "", lambda st, a: home.mark(st, a, str(b.get("who") or ""), str(b.get("state") or ""), rbac.may_decide(p)))

    @app.get("/api/people/{person_id}")
    def person_profile(person_id: str, req: Request) -> dict:
        p = principal(req)
        with db.connection(read_only=True) as conn:
            return people.profile(read_store(conn, p, req), person_id, p.user_id, rbac.role_of(p))

    @app.post("/api/people/{person_id}/availability")
    def person_availability(person_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:availability", lambda r: f"Availability set to {r['availability']}",
                     lambda st, a: people.set_availability(st, a, person_id, b.get("status")))

    @app.post("/api/people/{person_id}/trade")
    def person_trade(person_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:trade", lambda r: "Trade saved", lambda st, a: people.set_trade(st, a, person_id, b.get("trade"), b.get("base")))

    @app.post("/api/people/{person_id}/documents")
    def person_document(person_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:person-document", lambda r: "Document filed", lambda st, a: people.add_document(st, a, person_id, b))

    @app.delete("/api/people/{person_id}/documents/{doc_id}")
    def person_document_remove(person_id: str, doc_id: str, req: Request) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:person-document-remove", lambda r: "Document removed", lambda st, a: people.remove_document(st, a, person_id, doc_id))

    @app.post("/api/people/{person_id}/photo")
    def person_photo(person_id: str, req: Request, b: dict = Depends(json_body)) -> dict:
        p = principal(req)
        _writer(p)
        return write(p, "action:person-photo", lambda r: "Photo saved", lambda st, a: people.set_photo(st, a, person_id, b.get("document_id")))
