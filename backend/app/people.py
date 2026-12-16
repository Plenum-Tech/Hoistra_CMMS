"""People profiles: who someone is, what they hold, and what they are working on.

Everything is on Hoistra's tables. The person is a users row (the CMMS changes only name, phone and personnel
code; sign-in, role and access stay with Hoistra). A person who takes jobs has a technicians row: trade,
base location and availability_status (available | busy | on_leave). Their documents are user_certifications
rows (name, issuer, issue and expiry dates) whose document_url points at the uploaded file, /api/files/<id>.
Their photo is the newest documents row with doc_type 'person:photo:<user id>'.

Personal papers (passport, ID card, visa, right to work) are filed with documents.sensitivity 'personal'. Only
the person and an administrator can list or open them; nobody else sees that they exist. They stay on the CMMS
server, never in Hoistra's shared storage, until decision 4 (private storage and retention) is made.
"""
from __future__ import annotations

from typing import Any

from . import db, rbac, rules
from .rules import Actor, Refused, ValidationError, _cs, _date, _uuid, now
from .store import Store, iso

PRIVATE_KINDS = {"passport": "Passport", "id_card": "ID card", "visa": "Visa", "right_to_work": "Right to work"}
OPEN_KINDS = {"qualification": "Qualification", "licence": "Licence", "training": "Training record", "medical": "Medical clearance", "other": "Other"}
KINDS = PRIVATE_KINDS | OPEN_KINDS
AVAILABILITY = {"Available": "available", "Busy": "busy", "On leave": "on_leave"}
AVAILABILITY_READ = {v: k for k, v in AVAILABILITY.items()}
IMAGE = (".jpg", ".jpeg", ".png", ".webp", ".heic")


def _doc_id(url: Any) -> str | None:
    u = str(url or "")
    return _uuid(u.rsplit("/", 1)[-1]) if u.startswith("/api/files/") else None


def _person(st: Store, person_id: Any) -> dict:
    p = st.get("person", person_id)
    if not p:
        raise Refused("That person is not in your company.")
    return p


def _self_or(actor: Actor, person_id: str, *roles: str) -> bool:
    return actor.user_id == person_id or actor.role in roles


def may_see_private(viewer_id: str | None, viewer_role: str, owner_id: str | None) -> bool:
    return viewer_role == rbac.ADMIN or (owner_id is not None and viewer_id == owner_id)


def _doc_state(st: Store, expires: Any) -> tuple[str, str]:
    d = rules.days(st, expires)
    if d is None:
        return ("No expiry", "neutral")
    if d < 0:
        return (f"Expired {-d} d ago", "risk")
    if d <= 30:
        return (f"Expires in {d} d", "warn")
    return ("Valid", "ok")


def profile(st: Store, person_id: str, viewer_id: str | None, viewer_role: str) -> dict:
    p = _person(st, person_id)
    S = db._schema
    u = st.conn.execute(f"SELECT platform_role, access_role, job_title, role FROM {S}.users WHERE id = %s", (p["id"],)).fetchone() or {}
    t = st.conn.execute(f"SELECT trade, base_location, availability_status, certification FROM {S}.technicians WHERE user_id = %s AND organization_id::text = %s "
                        "LIMIT 1", (p["id"], st.org)).fetchone()
    mine = may_see_private(viewer_id, viewer_role, p["id"])
    docs = []
    for r in st.conn.execute(f"SELECT c.*, d.doc_type, d.sensitivity, d.file_name FROM {S}.user_certifications c "
                             f"LEFT JOIN {S}.documents d ON c.document_url = '/api/files/' || d.document_id::text "
                             "WHERE c.user_id = %s ORDER BY c.expiry_date NULLS LAST, c.name", (p["id"],)).fetchall():
        private = (r.get("sensitivity") or "") == "personal"
        if private and not mine:
            continue
        kind = (r.get("doc_type") or "person:qualification").split(":")[1] if (r.get("doc_type") or "").startswith("person:") else "qualification"
        label, tone = _doc_state(st, r["expiry_date"])
        docs.append({"id": str(r["id"]), "name": r["name"], "kind": kind, "kindLabel": KINDS.get(kind, "Other"), "private": private,
                     "issuedBy": r["issued_by"] or "", "issued": iso(r["issued_date"]), "expires": iso(r["expiry_date"]),
                     "state": label, "tone": tone, "note": r["description"] or "", "file": _doc_id(r["document_url"]), "fileName": r.get("file_name") or ""})
    photo = st.conn.execute(f"SELECT document_id FROM {S}.documents WHERE organization_id::text = %s AND doc_type = %s ORDER BY uploaded_at DESC NULLS LAST LIMIT 1",
                            (st.org, "person:photo:" + p["id"])).fetchone()
    jobs = [w for w in st.list("wo") if w.get("assignee") == p["id"] or (p.get("team") and w.get("team") == p.get("team"))]
    hours = sum(float(x["h"]) for w in st.list("wo") for x in w.get("time", []) if x.get("user") == p["id"])
    role = rbac.role_from(u.get("platform_role"), u.get("access_role"), u.get("job_title") or u.get("role"))
    return {"id": p["id"], "ref": p["ref"], "name": p["name"], "email": p.get("email", ""), "phone": p.get("phone", ""), "code": p.get("code", ""),
            "jobTitle": u.get("job_title") or u.get("role") or "", "team": p.get("team", ""), "cmmsRole": rbac.LABEL[role],
            "photo": str(photo["document_id"]) if photo else None,
            "technician": {"trade": t["trade"] or "", "base": t["base_location"] or "", "certification": t["certification"] or "",
                           "availability": AVAILABILITY_READ.get((t["availability_status"] or "").lower(), "Not set")} if t else None,
            "documents": docs, "canSeePrivate": mine, "canEdit": mine,
            "work": {"active": [{"id": w["id"], "ref": w["ref"], "title": w["title"], "status": w["status"], "due": w.get("due", "")} for w in jobs if rules.wo_active(w)],
                     "completed": sum(1 for w in jobs if w.get("status") == "Completed"), "hoursLogged": round(hours, 2)}}


def set_availability(st: Store, actor: Actor, person_id: str, status: Any) -> dict:
    p = _person(st, person_id)
    if not _self_or(actor, p["id"], rbac.ADMIN, rbac.MANAGER):
        raise Refused("Only the person, a facility manager or an administrator sets availability.")
    if status not in AVAILABILITY:
        raise ValidationError({"availability": "Choose Available, Busy or On leave."})
    tid = rules._technician_for(st, p["id"])
    _cs(st).update("technicians", tid, {"availability_status": AVAILABILITY[status]})
    return {"person": p["id"], "availability": status}


def set_trade(st: Store, actor: Actor, person_id: str, trade: Any, base: Any) -> dict:
    p = _person(st, person_id)
    if actor.role not in (rbac.ADMIN, rbac.MANAGER):
        raise Refused("Only a facility manager or an administrator sets a trade.")
    tid = rules._technician_for(st, p["id"])
    _cs(st).update("technicians", tid, {"trade": str(trade or "").strip()[:255] or None, "base_location": str(base or "").strip()[:255] or None})
    return {"person": p["id"]}


def add_document(st: Store, actor: Actor, person_id: str, b: dict) -> dict:
    p = _person(st, person_id)
    if not _self_or(actor, p["id"], rbac.ADMIN):
        raise Refused("Only the person or an administrator files their documents.")
    kind = b.get("kind")
    errs: dict[str, str] = {}
    if kind not in KINDS:
        errs["kind"] = "Choose what the document is: " + ", ".join(KINDS.values()) + "."
    name = str(b.get("name") or KINDS.get(kind, "")).strip()
    if not name:
        errs["name"] = "Name the document."
    for k in ("issued", "expires"):
        if b.get(k) not in (None, "") and _date(b.get(k)) is None:
            errs[k] = "Not a date."
    if kind in PRIVATE_KINDS and not b.get("document_id"):
        errs["file"] = "Upload the scan, so it can be checked."
    if not errs and b.get("issued") and b.get("expires") and _date(b["expires"]) < _date(b["issued"]):
        errs["expires"] = "The expiry is before the issue date."
    doc = None
    if b.get("document_id"):
        try:
            doc = rules.find_doc(st, b["document_id"])
        except ValidationError as e:
            errs |= e.errors
    if errs:
        raise ValidationError(errs)
    if doc:
        _cs(st).update("documents", doc["document_id"], {"doc_type": "person:" + kind, "sensitivity": "personal" if kind in PRIVATE_KINDS else "internal",
                                                         "building_id": None, "title": f"{name} · {p['name']}"})
    r = _cs(st).insert("user_certifications", {"user_id": p["id"], "name": name[:255], "description": str(b.get("note") or "").strip() or None,
                                               "issued_by": str(b.get("issuedBy") or "").strip()[:255] or None, "issued_date": _date(b.get("issued")),
                                               "expiry_date": _date(b.get("expires")), "document_url": f"/api/files/{doc['document_id']}" if doc else None})
    return {"person": p["id"], "document": str(r["id"])}


def remove_document(st: Store, actor: Actor, person_id: str, cert_id: str) -> dict:
    p = _person(st, person_id)
    if not _self_or(actor, p["id"], rbac.ADMIN):
        raise Refused("Only the person or an administrator removes their documents.")
    r = st.conn.execute(f"SELECT * FROM {db._schema}.user_certifications WHERE id::text = %s AND user_id = %s", (str(cert_id), p["id"])).fetchone()
    if not r:
        raise Refused("That document is not on this person's record.")
    _cs(st).delete("user_certifications", r["id"])
    did = _doc_id(r["document_url"])
    if did and st.conn.execute(f"SELECT 1 FROM {db._schema}.documents WHERE document_id = %s AND organization_id::text = %s", (did, st.org)).fetchone():
        _cs(st).delete("documents", did)
    return {"person": p["id"], "removed": str(r["id"])}


def set_photo(st: Store, actor: Actor, person_id: str, document_id: Any) -> dict:
    p = _person(st, person_id)
    if not _self_or(actor, p["id"], rbac.ADMIN):
        raise Refused("Only the person or an administrator changes their photo.")
    doc = rules.find_doc(st, document_id)
    if not str(doc.get("file_name") or "").lower().endswith(IMAGE):
        raise ValidationError({"file": "A photo is a JPG, PNG, WebP or HEIC file."})
    _cs(st).update("documents", doc["document_id"], {"doc_type": "person:photo:" + p["id"], "sensitivity": "internal", "building_id": None,
                                                     "title": f"Photo · {p['name']}", "uploaded_at": now()})
    return {"person": p["id"], "photo": str(doc["document_id"])}


def file_owner(conn, org: str, doc: dict) -> str | None:
    """Whose personal file this is: the photo's person, or the person whose document links to it."""
    t = doc.get("doc_type") or ""
    if t.startswith("person:photo:"):
        return t.rsplit(":", 1)[-1]
    r = conn.execute(f"SELECT c.user_id::text AS u FROM {db._schema}.user_certifications c JOIN {db._schema}.users u ON u.id = c.user_id "
                     "WHERE c.document_url = %s AND u.organization_id::text = %s LIMIT 1", (f"/api/files/{doc['document_id']}", org)).fetchone()
    return r["u"] if r else None
