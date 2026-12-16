"""A building's documents: the ones filed on it in Hoistra's document register (plenum_cafm.documents.building_id).

The types are Hoistra's own (svc-operations-intelligence/src/engines/document_register.py, DOC_TYPES), so a document
added here lists under the same type on the building in Hoistra. Keep the two in step. Identity papers (visa, passport,
ID, labour card) are left out: in the CMMS they belong to a person's profile, where only that person and an
administrator can open them.

The register has no column for a note, so the note a person writes is kept as the document's title, which is what both
systems show next to the file name.
"""
from __future__ import annotations

from typing import Any

from . import auth, db
from .store import iso, s

# key -> label, in the order the picker shows them.
TYPES: dict[str, str] = {
    "compliance_certificate": "Compliance certificate",
    "contract": "Contract",
    "invoice": "Invoice",
    "inspection_report": "Inspection / service report",
    "warranty": "Warranty",
    "om_manual": "O&M manual / procedure",
    "drawing": "Drawing / plan",
    "risk_assessment": "Risk assessment / method statement",
    "staff_list": "Staff / operatives list",
    "access_pass": "Access pass / e-pass register",
    "other": "Other",
}
# The names Hoistra's ingest writers use for the same types.
ALIASES = {"vendor_invoice": "invoice", "service_contract": "contract", "certificate": "compliance_certificate",
           "report": "inspection_report", "manual": "om_manual"}
PERSONAL = ("visa", "emirates_id", "passport", "labour_card")
# Files the CMMS keeps for its own records: a work order update's photo, an upload nothing was done with.
INTERNAL = ("update", "attachment")
# The page that owns a type, as in Hoistra (shared/page_filter.py, DOC_TYPE_PAGE). Anything else is the building's own.
PAGE = {"compliance_certificate": "compliance", "risk_assessment": "compliance", "contract": "vendors", "invoice": "vendors",
        "inspection_report": "ops", "warranty": "assets", "om_manual": "assets", "utility_bill": "energy", "energy_bill": "energy",
        "meter_readings": "energy"}
NOTE_MAX = 500
LIMIT = 400


def types() -> list[dict]:
    return [{"key": k, "label": v} for k, v in TYPES.items()]


def key_of(doc_type: Any) -> str:
    k = str(doc_type or "").strip().lower()
    return ALIASES.get(k, k)


def label_of(doc_type: Any) -> str:
    raw = str(doc_type or "").strip()
    k = key_of(raw)
    if k in TYPES:
        return TYPES[k]
    if raw.lower().startswith("asset:"):  # a document the CMMS attached to an asset in this building
        return raw[6:] or "Asset document"
    return raw.replace("_", " ").capitalize() or "Document"


def page_of(doc_type: Any) -> str:
    raw = str(doc_type or "").strip().lower()
    return "assets" if raw.startswith("asset:") else PAGE.get(key_of(raw), "buildings")


def may_read(conn, p: auth.Principal, building_id: str) -> bool:
    """The building is this company's and within the person's own buildings."""
    if p.building_ids is not None and building_id not in p.building_ids:
        return False
    return bool(conn.execute(f"SELECT 1 FROM {db._schema}.buildings WHERE building_id::text = %s AND organization_id::text = %s",
                             (building_id, p.org_id)).fetchone())


def list_for(conn, p: auth.Principal, building_id: str, box=None) -> list[dict]:
    """Newest first. A document of a page the person may not open is left out, as in Hoistra."""
    rows = conn.execute(
        f"SELECT document_id::text AS id, title, file_name, doc_type, blob_url, coalesce(uploaded_at, created_at) AS added FROM {db._schema}.documents "
        "WHERE building_id::text = %s AND (organization_id::text = %s OR organization_id IS NULL) AND lower(coalesce(sensitivity, '')) <> 'personal' "
        "AND NOT (lower(coalesce(doc_type, '')) = ANY(%s)) AND coalesce(doc_type, '') NOT LIKE 'wo:%%' AND coalesce(doc_type, '') NOT LIKE 'person:%%' "
        "ORDER BY added DESC NULLS LAST, document_id LIMIT %s", (building_id, p.org_id, list(PERSONAL + INTERNAL), LIMIT)).fetchall()
    out = []
    for r in rows:
        if not p.may_page(page_of(r["doc_type"])):
            continue
        url = s(r["blob_url"])
        out.append({"id": r["id"], "n": s(r["file_name"]) or s(r["title"]) or "file", "title": s(r["title"]), "kind": label_of(r["doc_type"]),
                    # A file opens here when the CMMS holds it or can read Hoistra's storage; its address there stays on the server.
                    "url": f"/api/files/{r['id']}" if url.startswith("/api/files/") or (box and box.holds(url)) else ("hoistra" if url else ""), "d": iso(r["added"])})
    return out
