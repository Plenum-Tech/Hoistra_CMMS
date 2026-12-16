"""The records the CMMS works with, read from the shared UDR tables into the shape the screens use,
and written back through a ChangeSet.

One Store is built per request, for one organisation (and optionally one building), so the rules
in rules.py can read related records without a query each time. Each record carries:
  id   the row's uuid (what the API and links use)
  ref  a short code people read (the row's own code where the UDR has one, e.g. wo_code)
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql

from . import catalog, db, places, scope, vocab
from .changes import ChangeSet

PREFIX = {"building": "B", "asset": "AST", "part": "PRT", "meter": "MTR", "ppm": "PPM", "wo": "WO", "request": "REQ",
          "vendor": "VND", "cert": "CRT", "po": "PO", "person": "USR", "team": "TM"}
ENTITIES = list(PREFIX)
LIST_KEY = {"building": "buildings", "asset": "assets", "part": "parts", "meter": "meters", "ppm": "ppm", "wo": "wos",
            "request": "requests", "vendor": "vendors", "cert": "certs", "po": "pos", "person": "people", "team": "teams"}
CLOSED_WO = ("completed", "closed", "complete", "done", "resolved", "finished", "cancelled", "canceled", "rejected", "void")
RECENT_CLOSED_DAYS = 120
WO_LIMIT = 10000
WO_COLUMNS = ("id", "wo_code", "workorder_ref", "wo_type", "title", "description", "issue_description", "status", "priority", "maintenance_type", "building_id", "asset_id", "vendor_id",
              "assigned_vendor", "assigned_technician", "maintenance_plan_id", "task_group_id", "floor_id", "unit", "location", "sla_due_at", "scheduled_date", "completed_at", "closed_at",
              "approved_at", "approval_type", "special_requirements", "solution", "actual_cost", "estimated_cost", "request_type", "attended_at", "first_fix", "requester_email", "requester_phone", "source", "source_reference", "created_by", "created_at", "raised_at", "reported_at", "requester_name")
# An update's files are work_order_attachments rows; the comment names each one on its own line (documents.doc_type 'update').
ATTACHMENT_MARK = re.compile(r"^\[attachment:([^\]\s]+)\][ \t]*$\n?", re.M)


def short(uid: Any) -> str:
    return str(uid).replace("-", "")[:6].upper()


def iso(v: Any) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v)[:10]


def iso_dt(v: Any) -> str:
    """A full ISO date-time in UTC, e.g. 2026-12-14T09:30:00+00:00 ('' when empty). A bare date reads as midnight UTC."""
    if v is None or v == "":
        return ""
    if isinstance(v, datetime):
        d = v.astimezone(timezone.utc) if v.tzinfo else v.replace(tzinfo=timezone.utc)
        return d.replace(microsecond=0).isoformat()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=timezone.utc).isoformat()
    return str(v)


def file_url(doc_id: Any, fallback: Any = "") -> str:
    return f"/api/files/{doc_id}" if doc_id else s(fallback)


def num(v: Any) -> Any:
    if v is None or v == "":
        return ""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def s(v: Any) -> str:
    return "" if v is None else str(v)


class Store:
    def __init__(self, conn: psycopg.Connection, org_id: str, today: date, building: str | None = None, allowed: list[str] | None = None):
        self.conn = conn
        self.org = str(org_id)
        self.allowed = [str(b) for b in allowed] if allowed is not None else None
        self.today = today
        self.building = building
        self.D: dict[str, list[dict]] = {k: [] for k in LIST_KEY.values()}
        self.idx: dict[str, dict[str, dict]] = {e: {} for e in ENTITIES}
        self.verify_sources: list[dict] = []
        self.has_group_members = False
        self.places: dict[str, dict] = {}
        self.types = catalog.CertTypes([])
        self.country: dict[str, str] = {}
        self.po_limit: float | None = None  # set by main from CMMS_PO_APPROVAL_LIMIT
        self.cs: ChangeSet | None = None

    # ------------------------------------------------------------------ reads
    def q(self, query: str, params: Any = None) -> list[dict]:
        return self.conn.execute(sql.SQL(query).format(S=sql.Identifier(db._schema)), params or {}).fetchall()

    def add(self, e: str, r: dict) -> dict:
        self.D[LIST_KEY[e]].append(r)
        self.idx[e][r["id"]] = r
        return r

    def get(self, e: str, id_: str | None) -> dict | None:
        return self.idx[e].get(str(id_)) if id_ else None

    def list(self, e: str) -> list[dict]:
        return self.D[LIST_KEY[e]]

    def load(self) -> "Store":
        o, b = self.org, self.building
        self.has_group_members = db.has_table(self.conn, "user_group_members")
        P = {"o": o, "b": b}

        self.verify_sources = self.q("SELECT certificate_type_code, cert_scope, register, source_url, code_aliases, country_code FROM {S}.compliance_verification_sources")
        self.types = catalog.CertTypes(catalog.cert_types(self.conn, self.verify_sources))
        self.country = scope.countries(self.conn, o)
        for r in self.q("SELECT * FROM {S}.buildings WHERE organization_id::text = %(o)s " + ("AND building_id = %(b)s" if b else "") + " ORDER BY name", P):
            if self.allowed is None or str(r["building_id"]) in self.allowed:
                self.add("building", self.building_rec(r))
        bids = list(self.idx["building"])
        self.places = places.load(self.conn, bids)
        # Scoped to one building, or to the buildings a user is allowed: records outside them are not loaded.
        scoped = bool(b) or self.allowed is not None
        P["bs"] = bids
        bfilter = "AND building_id = ANY(%(bs)s::uuid[])" if scoped else ""
        self.scoped = scoped

        # work_orders.assigned_technician points at plenum_cafm.technicians, which points at a user
        self.tech_user = {str(r["id"]): str(r["user_id"]) for r in self.q("SELECT id, user_id FROM {S}.technicians WHERE organization_id::text = %(o)s", P)} \
            if db.has_table(self.conn, "technicians") else {}
        for r in self.q("SELECT * FROM {S}.users WHERE organization_id::text = %(o)s AND coalesce(status,'active') <> 'deleted' ORDER BY full_name", P):
            self.add("team" if r["is_group"] else "person", self.user_rec(r))
        if self.has_group_members:
            for m in self.q("SELECT gm.* FROM {S}.user_group_members gm JOIN {S}.users u ON u.id = gm.group_user_id WHERE u.organization_id::text = %(o)s", P):
                p = self.get("person", m["user_id"])
                if p and not p["team"]:
                    p["team"] = str(m["group_user_id"])
                    p["_member"] = str(m["id"])

        for r in self.q("SELECT v.*, (SELECT row_to_json(c) FROM {S}.vendor_contacts c WHERE c.vendor_id = v.id ORDER BY c.name LIMIT 1) AS contact FROM {S}.vendors v WHERE v.organization_id::text = %(o)s ORDER BY v.vendor_name", P):
            self.add("vendor", self.vendor_rec(r))
        self.fill_vendor_lists(list(self.idx["vendor"]))

        cats = {str(r["id"]): r["name"] for r in self.q("SELECT id, name FROM {S}.asset_categories WHERE organization_id::text = %(o)s", P)}
        spaces = {str(r["space_id"]): r["name"] for r in self.q("SELECT space_id, name FROM {S}.spaces WHERE building_id = ANY(%(bids)s::uuid[])", {"bids": bids})} if bids else {}
        for r in self.q("SELECT * FROM {S}.assets WHERE organization_id::text = %(o)s " + bfilter + " ORDER BY asset_name", P):
            self.add("asset", self.asset_rec(r, cats, spaces))
        aids = list(self.idx["asset"])
        self.fill_asset_docs(aids)

        # Meters are plenum_cafm.energy_meters: that is the table Hoistra's energy pages and meter_readings use.
        meter_rows = self.q("SELECT * FROM {S}.energy_meters WHERE organization_id::text = %(o)s AND coalesce(active, true)"
                            + (" AND building_id = ANY(%(bs)s::uuid[])" if scoped else "") + " ORDER BY description NULLS LAST, meter_ref NULLS LAST", P)
        mids = [str(m["id"]) for m in meter_rows]
        reads: dict[str, list] = {}
        if mids:
            for r in self.q(
                "SELECT x.meter_id, x.consumption_kwh, x.reading_at FROM unnest(%(m)s::uuid[]) AS mm(id) CROSS JOIN LATERAL ("
                "SELECT meter_id, consumption_kwh, reading_at FROM {S}.meter_readings WHERE meter_id = mm.id ORDER BY reading_at DESC LIMIT 12) x",
                {"m": mids},
            ):
                reads.setdefault(str(r["meter_id"]), []).append(r)
        for m in meter_rows:
            rs = sorted(reads.get(str(m["id"]), []), key=lambda x: x["reading_at"])
            self.add("meter", self.meter_rec(m, rs))

        part_rows = self.q("SELECT * FROM {S}.spare_parts WHERE organization_id::text = %(o)s ORDER BY part_name", P)
        pids = [str(p["id"]) for p in part_rows]
        moves: dict[str, list] = {}
        if pids:
            for r in self.q("SELECT * FROM {S}.inventory_transactions WHERE part_id = ANY(%(p)s::uuid[]) ORDER BY created_at DESC LIMIT 2000", {"p": pids}):
                moves.setdefault(str(r["part_id"]), []).append(r)
        fits: dict[str, str] = {}
        if pids:
            # A part fits an asset through the asset's bill of materials: a bom_group the CMMS keeps per asset
            # (description 'cmms:asset:<asset uuid>'), linked from bom_group_parts and spare_parts.bom_group_id.
            for r in self.q("SELECT bgp.part_id, bg.description FROM {S}.bom_group_parts bgp JOIN {S}.bom_groups bg ON bg.id = bgp.bom_group_id"
                            " WHERE bgp.part_id = ANY(%(p)s::uuid[]) AND bg.description LIKE 'cmms:asset:%%'", {"p": pids}):
                fits.setdefault(str(r["part_id"]), r["description"].split(":", 2)[2])
            for r in self.q("SELECT sp.id AS part_id, bg.description FROM {S}.spare_parts sp JOIN {S}.bom_groups bg ON bg.id = sp.bom_group_id"
                            " WHERE sp.id = ANY(%(p)s::uuid[]) AND bg.description LIKE 'cmms:asset:%%'", {"p": pids}):
                fits.setdefault(str(r["part_id"]), r["description"].split(":", 2)[2])
        for p in part_rows:
            self.add("part", self.part_rec(p, moves.get(str(p["id"]), []), fits.get(str(p["id"]), "")))

        P["a"] = aids
        near = "AND (building_id = ANY(%(bs)s::uuid[]) OR asset_id = ANY(%(a)s::uuid[]))" if scoped else ""
        for r in self.q("SELECT * FROM {S}.maintenance_plans WHERE organization_id::text = %(o)s " + near + " ORDER BY next_due_date NULLS LAST", P):
            self.add("ppm", self.ppm_rec(r))
        self.fill_ppm_extras(list(self.idx["ppm"]))

        # Only the columns the records use: the table has over a hundred, and a company can have thousands of rows. What is still
        # to be done always comes first, so the limit can only ever leave out old finished work.
        have = db.columns(self.conn, "work_orders")
        cols = ", ".join('"' + c + '"' for c in WO_COLUMNS if c in have)
        wo_rows = self.q(
            "SELECT " + cols + " FROM {S}.work_orders WHERE organization_id::text = %(o)s " + near
            + " AND (coalesce(lower(status),'open') NOT IN ('completed','closed','complete','done','resolved','finished','cancelled','canceled','rejected','void')"
            "      OR coalesce(completed_at, closed_at, updated_at) >= now() - make_interval(days => %(days)s)"
            "      OR wo_type = 'request')"
            " ORDER BY (coalesce(lower(status),'open') IN ('completed','closed','complete','done','resolved','finished','cancelled','canceled','rejected','void')),"
            f" created_at DESC LIMIT {WO_LIMIT}",
            P | {"days": RECENT_CLOSED_DAYS},
        )
        wids = [str(w["id"]) for w in wo_rows if (w.get("wo_type") or "") != vocab.REQUEST_WO_TYPE]
        kids = self._wo_children(wids, light=True)
        for w in wo_rows:
            if (w.get("wo_type") or "") == vocab.REQUEST_WO_TYPE:
                self.add("request", self.request_rec(w))
        for w in wo_rows:
            if (w.get("wo_type") or "") != vocab.REQUEST_WO_TYPE:
                self.add("wo", self.wo_rec(w, kids) | {"light": True})
        for w in self.list("wo"):  # a ticket names the work order made from it
            r = self.get("request", w.get("request"))
            if r is not None and not r["wo"]:
                r["wo"] = w["id"]

        cert_rows = self.q(
            "SELECT c.*, d.file_name AS doc_file_name, d.blob_url AS doc_url FROM {S}.compliance_certificates c LEFT JOIN {S}.documents d ON d.document_id = c.document_id"
            " WHERE (c.organization_id::text = %(o)s OR c.org_id::text = %(o)s) "
            + ("AND (c.building_id = ANY(%(bs)s::uuid[]) OR c.asset_id = ANY(%(a)s::uuid[]) OR (c.building_id IS NULL AND lower(c.cert_scope) = 'vendor'))" if scoped else "")
            + " ORDER BY c.expiry_date NULLS LAST",
            P,
        )
        for c in cert_rows:
            self.add("cert", self.cert_rec(c))

        po_rows = self.q("SELECT * FROM {S}.purchase_orders WHERE organization_id::text = %(o)s ORDER BY created_at DESC LIMIT 2000", P)
        lines: dict[str, dict] = {}
        if po_rows:
            for li in self.q("SELECT * FROM {S}.purchase_order_line_items WHERE purchase_order_id = ANY(%(p)s::uuid[])", {"p": [str(p["id"]) for p in po_rows]}):
                lines.setdefault(str(li["purchase_order_id"]), li)
        for p in po_rows:
            self.add("po", self.po_rec(p, lines.get(str(p["id"]))))

        return self

    def one_wo(self, wid: str) -> dict | None:
        """A single work order in full, without loading the company. Its team and people are resolved from users."""
        rows = self.q("SELECT * FROM {S}.work_orders WHERE id::text = %(w)s AND organization_id::text = %(o)s AND coalesce(wo_type, '') <> 'request'", {"w": str(wid), "o": self.org})
        if not rows:
            return None
        w = rows[0]
        if self.allowed is not None and str(w.get("building_id") or "") not in self.allowed:
            asset = self.q("SELECT building_id FROM {S}.assets WHERE id = %(a)s", {"a": w["asset_id"]}) if w.get("asset_id") else []
            if not asset or str(asset[0]["building_id"] or "") not in self.allowed:
                return None
        for u in self.q("SELECT * FROM {S}.users WHERE organization_id::text = %(o)s", {"o": self.org}):
            self.add("team" if u["is_group"] else "person", self.user_rec(u))
        self.tech_user = {str(r["id"]): str(r["user_id"]) for r in self.q("SELECT id, user_id FROM {S}.technicians WHERE organization_id::text = %(o)s", {"o": self.org})}
        self.places = places.load(self.conn, [str(w["building_id"])]) if w.get("building_id") else {}
        return self.wo_rec(w, self._wo_children([str(w["id"])]))

    def _wo_children(self, wids: list[str], light: bool = False) -> dict[str, dict[str, list]]:
        """light leaves out what only an open record shows: its updates, files and history. GET /api/records/wo/{id} reads those."""
        out: dict[str, dict[str, list]] = {w: {"tasks": [], "parts": [], "comments": [], "files": [], "users": [], "history": []} for w in wids}
        if not wids:
            return out
        # For the whole list the database picks out the company's rows itself, rather than being sent thousands of ids three times.
        P = {"w": wids, "o": self.org}
        which = "work_order_id IN (SELECT id FROM {S}.work_orders WHERE organization_id::text = %(o)s)" if light else "work_order_id = ANY(%(w)s::uuid[])"
        for r in self.q("SELECT * FROM {S}.work_order_tasks WHERE " + which + " ORDER BY sort_order, created_at", P):
            if str(r["work_order_id"]) in out:
                out[str(r["work_order_id"])]["tasks"].append(r)
        for r in self.q("SELECT * FROM {S}.work_order_parts WHERE " + which, P):
            if str(r["work_order_id"]) in out:
                out[str(r["work_order_id"])]["parts"].append(r)
        for r in [] if light else self.q("SELECT * FROM {S}.work_order_comments WHERE work_order_id = ANY(%(w)s::uuid[]) ORDER BY created_at", P):
            out[str(r["work_order_id"])]["comments"].append(r)
        for r in [] if light else self.q("SELECT a.*, d.file_name, d.doc_type, d.title AS doc_title FROM {S}.work_order_attachments a LEFT JOIN {S}.documents d ON d.document_id = a.document_id"
                        " WHERE a.work_order_id = ANY(%(w)s::uuid[]) ORDER BY a.uploaded_at, a.id", P):
            out[str(r["work_order_id"])]["files"].append(r)
        for r in self.q("SELECT * FROM {S}.work_order_users WHERE " + which, P):
            if str(r["work_order_id"]) in out:
                out[str(r["work_order_id"])]["users"].append(r)
        for r in [] if light else self.q("SELECT * FROM {S}.work_order_history WHERE work_order_id = ANY(%(w)s::uuid[]) ORDER BY changed_at", P):
            out[str(r["work_order_id"])]["history"].append(r)
        return out

    # ------------------------------------------------------------------ lists that hang off a record
    def fill_asset_docs(self, aids: list[str]) -> None:
        """asset.docs: asset_documents rows. A certificate's expiry is the compliance certificate filed from the same file
        for the same asset; a warranty's is the asset's warranty_expiry."""
        out: dict[str, list] = {a: [] for a in aids}
        if aids and db.has_table(self.conn, "asset_documents"):
            for r in self.q(
                "SELECT ad.*, d.file_name, d.title AS doc_title, (SELECT c.expiry_date FROM {S}.compliance_certificates c WHERE ad.document_id IS NOT NULL"
                " AND c.document_id = ad.document_id AND c.asset_id = ad.asset_id ORDER BY c.expiry_date DESC NULLS LAST LIMIT 1) AS cert_expiry"
                " FROM {S}.asset_documents ad LEFT JOIN {S}.documents d ON d.document_id = ad.document_id"
                " WHERE ad.asset_id = ANY(%(a)s::uuid[]) ORDER BY ad.uploaded_at, d.file_name, ad.id", {"a": aids}):  # files added together: by name
                a = self.get("asset", r["asset_id"]) or {}
                kind = s(r.get("document_type"))
                exp = iso(r.get("cert_expiry")) if kind == "Certificate" else (a.get("warranty", "") if kind == "Warranty document" else "")
                out[str(r["asset_id"])].append({"id": str(r["id"]), "docId": s(r.get("document_id")), "n": s(r.get("file_name")) or s(r["file_url"]).rsplit("/", 1)[-1],
                                                "url": file_url(r.get("document_id"), r.get("file_url")), "kind": kind, "title": s(r.get("doc_title")),
                                                "expires": exp, "d": iso(r.get("uploaded_at"))})
        for a, docs in out.items():
            if self.get("asset", a) is not None:
                self.get("asset", a)["docs"] = docs

    def fill_vendor_lists(self, vids: list[str]) -> None:
        """vendor.contracts (vendor_contracts), vendor.docs (contract_documents) and vendor.buildings (vendor_buildings, the ones not ended)."""
        if vids and db.has_table(self.conn, "vendor_buildings"):
            for r in self.q("SELECT vendor_id, building_id FROM {S}.vendor_buildings WHERE organization_id::text = %(o)s AND removed_at IS NULL ORDER BY building_name", {"o": self.org}):
                v = self.get("vendor", r["vendor_id"])
                if v is not None and str(r["building_id"]) not in v["buildings"]:
                    v["buildings"].append(str(r["building_id"]))
        contracts: dict[str, list] = {v: [] for v in vids}
        docs: dict[str, list] = {v: [] for v in vids}
        if vids and db.has_table(self.conn, "vendor_contracts"):
            for r in self.q("SELECT * FROM {S}.vendor_contracts WHERE vendor_id::text = ANY(%(v)s::text[]) ORDER BY contract_start NULLS LAST, created_at, id", {"v": vids}):
                url = s(r.get("contract_document"))
                contracts.setdefault(str(r["vendor_id"]), []).append({"id": str(r["id"]), "name": s(r.get("contract_name")), "start": iso(r.get("contract_start")),
                                                                     "end": iso(r.get("contract_end")), "value": num(r.get("contract_value")), "country": scope.country(s(r.get("country_code"))) or "",
                                                                     "url": url if url.startswith("/api/files/") else "", "status": s(r.get("status"))})
        if vids and db.has_table(self.conn, "contract_documents"):
            for r in self.q("SELECT cd.*, d.file_name FROM {S}.contract_documents cd LEFT JOIN {S}.documents d ON d.document_id = cd.document_id"
                            " WHERE cd.vendor_id::text = ANY(%(v)s::text[]) ORDER BY cd.linked_at NULLS LAST, cd.created_at, cd.id", {"v": vids}):
                docs.setdefault(str(r["vendor_id"]), []).append({"id": str(r["id"]), "docId": s(r.get("document_id")),
                                                                "n": s(r.get("file_name")) or s(r.get("document_name")) or "file",
                                                                "url": file_url(r.get("document_id"), r.get("blob_url")),
                                                                "name": s(r.get("document_name")) or s(r.get("file_name")), "d": iso(r.get("linked_at") or r.get("created_at"))})
        for v in vids:
            rec = self.get("vendor", v)
            if rec is not None:
                rec["contracts"], rec["docs"] = contracts.get(v, []), docs.get(v, [])

    def fill_ppm_extras(self, pids: list[str]) -> None:
        """ppm.endsOn: a schedule_triggers row (trigger_type cmms_ends_on, next_due_date = the end date). ppm.document: maintenance_plans.document_id."""
        ends: dict[str, str] = {}
        if pids and db.has_table(self.conn, "schedule_triggers"):
            for r in self.q("SELECT maintenance_plan_id, next_due_date FROM {S}.schedule_triggers WHERE maintenance_plan_id = ANY(%(p)s::uuid[]) AND trigger_type = %(t)s"
                            " ORDER BY created_at, id", {"p": pids, "t": vocab.PPM_ENDS_TRIGGER}):
                ends.setdefault(str(r["maintenance_plan_id"]), iso(r.get("next_due_date")))
        dids = [p["_doc"] for p in (self.get("ppm", x) for x in pids) if p and p.get("_doc")]
        names = {str(r["document_id"]): s(r.get("file_name")) for r in self.q("SELECT document_id, file_name FROM {S}.documents WHERE document_id = ANY(%(d)s::uuid[])", {"d": dids})} if dids else {}
        for x in pids:
            p = self.get("ppm", x)
            if p is None:
                continue
            p["endsOn"] = ends.get(x, "")
            p["document"] = {"id": p["_doc"], "n": names.get(p["_doc"]) or "file", "url": file_url(p["_doc"])} if p.get("_doc") else None

    # ------------------------------------------------------------------ row → record
    def building_rec(self, r: dict) -> dict:
        return {"id": str(r["building_id"]), "ref": r.get("building_code") or "B-" + short(r["building_id"]), "name": s(r.get("name")),
                "code": s(r.get("building_code")), "primaryUse": s(r.get("primary_use")), "floors": num(r.get("floors")),
                "gfa": num(r.get("gross_area_sqft")), "city": s((r.get("raw_metadata") or {}).get("city")) or s(r.get("city")), "country": self.country.get(str(r["building_id"]), ""), "src": _src(r.get("raw_metadata"))}

    def user_rec(self, r: dict) -> dict:
        rec = {"id": str(r["id"]), "ref": r.get("personnel_code") or ("TM-" if r["is_group"] else "USR-") + short(r["id"]), "name": s(r.get("full_name")),
               "src": {"k": "form", "label": "Hoistra users"}}
        if r["is_group"]:
            rec["description"] = s(r.get("role") or r.get("job_title"))
        else:
            rec |= {"email": s(r.get("email")), "role": _role(r.get("role") or r.get("access_role")), "team": "", "phone": s(r.get("phone")), "code": s(r.get("personnel_code"))}
        return rec

    def vendor_rec(self, r: dict) -> dict:
        c = r.get("contact") or {}
        return {"id": str(r["id"]), "ref": r.get("vendor_code") or "VND-" + short(r["id"]), "name": s(r.get("vendor_name")), "code": s(r.get("vendor_code")),
                "trade": s(r.get("trade") or r.get("primary_discipline")), "contact": s(c.get("name")), "email": s(c.get("email")), "phone": s(r.get("phone") or c.get("phone")),
                "address": s(r.get("address")), "city": s(r.get("city")), "postcode": s(r.get("postal_code")), "country": s(r.get("country")), "accreditation": s(r.get("accreditation")),
                "buildings": [], "retired": (r.get("status") or "").lower() in ("deleted", "retired", "inactive"), "website": s(r.get("website")),
                "stub": (r.get("status") or "") == "pending_details", "_contact": s(c.get("id")), "contracts": [], "docs": [], "src": {"k": "form", "label": "Vendors"}}

    def asset_rec(self, r: dict, cats: dict, spaces: dict) -> dict:
        meta = r.get("raw_metadata") or {}
        vendor = s(r.get("vendor_id"))
        if vendor and vendor not in self.idx["vendor"]:
            hit = next((v for v in self.D["vendors"] if v["name"] and v["name"] == (r.get("vendor_name") or r.get("maintained_by"))), None)
            vendor = hit["id"] if hit else vendor
        elif not vendor and (r.get("vendor_name") or r.get("maintained_by")):
            hit = next((v for v in self.D["vendors"] if v["name"] == (r.get("vendor_name") or r.get("maintained_by"))), None)
            vendor = hit["id"] if hit else ""
        return {"id": str(r["id"]), "ref": "AST-" + short(r["id"]), "name": s(r.get("asset_name")), "tag": s(r.get("asset_code")),
                "building": s(r.get("building_id")), "location": spaces.get(s(r.get("space_id")), "") or s(r.get("section_name")),
                "space": s(r.get("space_id")), "floor": (places.space_in(self.places, s(r.get("building_id")), r.get("space_id")) or {}).get("floor", ""),
                "category": cats.get(s(r.get("category_id")), "") or s(r.get("category")), "status": vocab.read(vocab.ASSET_STATUS_READ, r.get("status"), "Active"),
                "vendor": vendor, "criticality": vocab.read(vocab.CRITICALITY_READ, r.get("criticality") or r.get("criticality_level")),
                "section": s(r.get("section_id")), "condition": num(r.get("condition_score")), "replacement": num(r.get("replacement_value")), "life": num(r.get("design_life_years")),
                "currency": s(r.get("replacement_currency")) if re.match(r"^[A-Z]{3}$", s(r.get("replacement_currency"))) else catalog.CURRENCY.get(self.country.get(s(r.get("building_id")), ""), ""),
                "parent": s(r.get("parent_asset_id")), "manufacturer": s(r.get("manufacturer")), "model": s(r.get("model") or r.get("model_number")),
                "serial": s(r.get("serial_number")), "installed": iso(r.get("installation_date")), "warranty": iso(r.get("warranty_expiry")), "notes": s(r.get("notes")),
                "stub": bool(meta.get("stub")), "docs": [], "src": _src(meta)}

    def meter_rec(self, m: dict, reads: list[dict]) -> dict:
        meta = m.get("raw_metadata") or {}
        utility = (s(m.get("meter_type")) or "Electricity").strip().capitalize()
        # Hoistra keeps every reading in kWh. "readIn" is only how the meter is read: a gas meter counts cubic metres, converted when a reading is added.
        unit = "m³" if utility.lower() == "water" else "kWh"
        read_in = s(meta.get("unit")) or ("m³" if utility.lower() in ("gas", "water") else "kWh")
        alert = meta.get("alert_level")
        return {"id": str(m["id"]), "ref": s(m.get("meter_ref")) or "MTR-" + short(m["id"]),
                "name": s(meta.get("name")) or s(m.get("description")) or s(m.get("meter_ref")) or utility + " meter",
                "building": s(m.get("building_id")), "asset": s(m.get("asset_id")), "utility": utility, "unit": unit, "readIn": read_in, "serial": s(m.get("dcc_device_id")), "tariff": num(m.get("tariff_gbp_per_kwh")), "section": s(m.get("section_id")),
                "mpan": s(m.get("mpan") or m.get("mprn")), "triggerAbove": num(alert) if alert not in (None, "") else "",
                "readings": [float(r["consumption_kwh"]) for r in reads], "readAt": [iso(r["reading_at"]) for r in reads],
                "src": _src(meta)}

    def vendor_named(self, name: Any) -> str:
        """Imported parts name their supplier in words, with no link. One vendor of that name is that vendor."""
        n = vocab.norm(name)
        hits = [v["id"] for v in self.D["vendors"] if vocab.norm(v["name"]) == n] if n else []
        return hits[0] if len(hits) == 1 else ""

    def part_rec(self, p: dict, moves: list[dict], fits: str) -> dict:
        return {"id": str(p["id"]), "ref": "PRT-" + short(p["id"]), "name": s(p.get("part_name")), "partNo": s(p.get("part_code")), "asset": fits,
                "quantity": num(p.get("stock_quantity")) or 0, "minQuantity": num(p.get("reorder_level")) or 0, "maxQuantity": num(p.get("max_quantity")), "warrantyMonths": num(p.get("warranty_months")), "description": s(p.get("description")), "unitCost": num(p.get("unit_price")),
                "vendor": s(p.get("supplier_id")) or self.vendor_named(p.get("supplier") or p.get("vendor_name")), "supplierName": s(p.get("supplier") or p.get("vendor_name")), "uom": s(p.get("unit_of_measure")), "store": s(p.get("bin_number")),
                "moves": [{"d": iso(m["created_at"]), "q": (m["quantity"] if (m["transaction_type"] or "") in ("in", "receipt", "received", "adjust_in") else -abs(m["quantity"])), "why": s(m.get("reference_id"))} for m in moves],
                "src": {"k": "form", "label": "Parts"}}

    def ppm_rec(self, r: dict) -> dict:
        stat = s(r.get("statutory")).lower()
        statutory = "Yes" if stat in ("yes", "true", "y", "1", "statutory") or (r.get("maintenance_type") or "").lower() == "statutory" else "No"
        return {"id": str(r["id"]), "ref": r.get("sm_code") or "PPM-" + short(r["id"]), "title": s(r.get("description")), "asset": s(r.get("asset_id")),
                "building": s(r.get("building_id")), "frequency": vocab.freq_read(r.get("frequency_type"), r.get("frequency_value")), "nextDue": iso(r.get("next_due_date")),
                "vendor": s(r.get("vendor_id")), "maintType": catalog.ppm_kind(r.get("maintenance_type")), "statutory": statutory, "code": s(r.get("sm_code")), "contract": s(r.get("contract_id")), "hours": num(r.get("duration_hours")),
                "certType": self.types.code(r.get("standard_reference")), "endsOn": "", "document": None, "_doc": s(r.get("document_id")), "sop": s(r.get("task_group_id")),
                "src": {"k": "form", "label": "Planned maintenance"}}

    def request_rec(self, w: dict) -> dict:
        decision = vocab.request_status_read(w)
        return {"id": str(w["id"]), "ref": "REQ-" + short(w["id"]), "title": s(w.get("title")), "building": s(w.get("building_id")), "asset": s(w.get("asset_id")),
                "raisedBy": s(w.get("requester_name")), "priority": vocab.read(vocab.PRIORITY_READ, w.get("priority"), "Medium"),
                "raised": iso_dt(w.get("reported_at") or w.get("raised_at") or w.get("created_at")), "decision": decision,
                "status": "Closed" if decision == "Rejected" or w.get("closed_at") else "Open", "closed": iso_dt(w.get("closed_at")),
                "why": s(w.get("solution")) if decision == "Rejected" else "", "wo": "", "src": _wo_src(w)}

    def bring_in(self, refs: list[str]) -> None:
        """Work orders by number that the list leaves out because they were finished long ago, so an import still finds them."""
        have = db.columns(self.conn, "work_orders")
        cols = ", ".join('"' + c + '"' for c in WO_COLUMNS if c in have)
        for w in self.q("SELECT " + cols + " FROM {S}.work_orders WHERE organization_id::text = %(o)s AND coalesce(wo_type, '') <> 'request' "
                        "AND (wo_code = ANY(%(r)s) OR workorder_ref = ANY(%(r)s))", {"o": self.org, "r": refs}):
            if not self.get("wo", w["id"]) and (self.allowed is None or str(w.get("building_id")) in self.allowed):
                self.add("wo", self.wo_rec(w, {}) | {"light": True})

    def wo_rec(self, w: dict, kids: dict) -> dict:
        k = kids.get(str(w["id"]), {"tasks": [], "parts": [], "comments": [], "files": [], "users": [], "history": []})
        status = vocab.read(vocab.WO_STATUS_READ, w.get("status"), "Approved")
        names = {s(f.get("document_id")): s(f.get("file_name")) or s(f["file_url"]).rsplit("/", 1)[-1] for f in k["files"] if f.get("document_id")}
        team = next((str(u["user_id"]) for u in k["users"] if (u.get("hours_spent") is None) and self.get("team", u["user_id"])), "")
        time = [{"who": (self.get("person", u["user_id"]) or {}).get("name", "Someone"), "h": float(u["hours_spent"]), "d": "", "user": str(u["user_id"])}
                for u in k["users"] if u.get("hours_spent") is not None]
        tech_user = getattr(self, "tech_user", {}).get(s(w.get("assigned_technician")), "")
        sent = next((iso(h["changed_at"]) for h in reversed(k["history"]) if (h.get("notes") or "").startswith("Job sheet sent")), "")
        src_kind = (w.get("source") or "").lower()
        rec = {"id": str(w["id"]), "theirRef": s(w.get("workorder_ref")), "ref": s(w.get("wo_code")) or s(w.get("workorder_ref")) or "WO-" + short(w["id"]), "title": s(w.get("title")),
               "building": s(w.get("building_id")), "asset": s(w.get("asset_id")), "description": s(w.get("description")) or ("" if s(w.get("issue_description")) == s(w.get("title")) else s(w.get("issue_description"))),
               "estimate": num(w.get("estimated_cost")), "kind": s(w.get("request_type")).capitalize(), "scheduled": iso(w.get("scheduled_date")), "requester": s(w.get("requester_name")),
               "requesterEmail": s(w.get("requester_email")), "requesterPhone": s(w.get("requester_phone")), "started": iso_dt(w.get("attended_at")), "firstFix": w.get("first_fix"),
               "priority": vocab.read(vocab.PRIORITY_READ, w.get("priority"), "Medium"), "due": iso(w.get("sla_due_at") or w.get("scheduled_date")),
               "vendor": s(w.get("assigned_vendor") or w.get("vendor_id")), "assignee": tech_user if self.get("person", tech_user) else "",
               "team": team,
               "maintType": catalog.wo_kind(w.get("wo_type"), w.get("maintenance_type")), "status": status,
               "rejectReason": s(w.get("solution")) if status == "Rejected" else "",
               "sop": s(w.get("task_group_id")), "floor": s(w.get("floor_id")), "unit": (places.unit_by_code(self.places, s(w.get("building_id")), w.get("unit")) or {}).get("id", ""),
               "space": (places.space_by_name(self.places, s(w.get("building_id")), w.get("location")) or {}).get("id", ""), "location": s(w.get("location")),
               "ppm": s(w.get("maintenance_plan_id")), "request": s(w.get("source_reference")) if src_kind == "cmms:request" else "",
               "meter": s(w.get("source_reference")) if src_kind == "cmms:meter" else "", "cert": s(w.get("source_reference")) if src_kind == "cmms:certificate" else "",
               "cost": num(w.get("actual_cost")), "completed": iso(w.get("completed_at") or w.get("closed_at")),
               "parts": [{"part": str(p["part_id"]), "qty": p["quantity_used"], "used": p.get("fitted_at") is not None, "_id": str(p["id"])} for p in k["parts"]],
               "tasks": [{"t": t["title"], "done": (t.get("status") or "") in ("completed", "done"), "_id": str(t["id"])} for t in k["tasks"]],
               "time": time, "updates": [update_rec(c, names) for c in k["comments"]],
               "attachments": [{"id": str(f["id"]), "docId": s(f.get("document_id")), "n": s(f.get("file_name")) or s(f["file_url"]).rsplit("/", 1)[-1],
                                "url": file_url(f.get("document_id"), f.get("file_url")), "kind": s(f.get("doc_type")), "title": s(f.get("doc_title")),
                                "d": iso(f.get("uploaded_at"))} for f in k["files"] if (f.get("doc_type") or "") != "update"],
               "sent": sent, "src": _wo_src(w)}
        if (w.get("approval_type") or "") == "blocked_vendor_override" and rec["vendor"]:
            rec["override"] = {"vendor": rec["vendor"], "why": s(w.get("special_requirements")), "who": s(w.get("created_by")), "d": iso(w.get("approved_at"))}
        return rec

    def cert_rec(self, c: dict) -> dict:
        meta = c.get("raw_metadata") or {}
        scope = "Vendor" if (c.get("cert_scope") or "").lower() == "vendor" or (not c.get("building_id") and not c.get("asset_id") and c.get("vendor_id")) else "Building"
        typ = self.types.code(c.get("certificate_type_code") or c.get("cert_type"))
        doc_url = s(c.get("doc_url"))
        rec = {"id": str(c["id"]), "ref": s(c.get("certificate_ref")) or "CRT-" + short(c["id"]), "type": typ, "code": s(c.get("certificate_type_code")),
               "holder": scope, "building": s(c.get("building_id")), "asset": s(c.get("asset_id")), "vendor": s(c.get("vendor_id")),
               "certNo": s(c.get("certificate_number")), "issued": iso(c.get("issue_date")), "expires": iso(c.get("expiry_date")),
               "file": s(c.get("doc_file_name") or c.get("file_name")), "fileUrl": doc_url if doc_url.startswith("/api/files/") else "",
               "issuer": s(c.get("issuer")), "inspector": s(c.get("inspector_name")), "accreditation": s(c.get("inspector_accreditation_number")),
               "result": s(c.get("result") or c.get("outcome")), "defects": s(c.get("defects_found")), "remedial": s(c.get("remedial_actions")), "remedialStatus": vocab.read({"open": "Open", "in_progress": "In Progress", "closed": "Closed"}, c.get("remedial_status")),
               "rating": s(c.get("energy_rating")), "score": num(c.get("energy_score")), "state": s(c.get("state") or c.get("region")), "country": s(c.get("country_code")), "wo": s(meta.get("work_order_id")),
               "src": _src(meta)}
        v = meta.get("verification")
        if isinstance(v, dict) and (v.get("status") or v.get("verified") is not None):
            st = vocab.VERIFY_READ.get(str(v.get("status") or "").lower()) or ("confirmed" if v.get("verified") is True else "")
            if st:
                rec["verification"] = {"status": st, "note": s(v.get("human_note") or v.get("note")), "by": s(v.get("checked_by")),
                                       "byLabel": s(v.get("checked_by_label")), "d": iso(v.get("checked_at")), "channel": s(v.get("channel"))}
        if meta.get("superseded_by"):
            rec["superseded"] = s(meta["superseded_by"])
        return rec

    def po_rec(self, p: dict, line: dict | None) -> dict:
        part = s(line.get("part_id")) if line else ""
        qty = num(line.get("quantity")) if line else ""
        pr = self.get("part", part)
        return {"id": str(p["id"]), "ref": s(p.get("po_code")) or "PO-" + short(p["id"]), "part": part, "quantity": qty, "vendor": s(p.get("supplier_id")),
                "status": vocab.read(vocab.PO_STATUS_READ, p.get("status"), "Draft"), "raised": iso(p.get("created_at")), "notes": s(p.get("notes")),
                "total": num(p.get("total_amount")),
                "overLimit": self.po_limit is not None and float(p.get("total_amount") or 0) > self.po_limit,
                "title": f"{qty or 1} × {(pr or {}).get('name', 'part')}", "_line": s(line.get("id")) if line else "", "src": {"k": "form", "label": "Purchase orders"}}


def update_rec(c: dict, names: dict[str, str]) -> dict:
    """A work order update: the comment without its attachment lines, and the files those lines name."""
    text = s(c.get("comment"))
    ids = ATTACHMENT_MARK.findall(text)
    return {"who": s(c.get("user_id")), "d": iso(c.get("created_at")), "t": ATTACHMENT_MARK.sub("", text).strip(),
            "files": [{"n": names.get(i) or "file", "url": file_url(i), "kind": "update"} for i in ids]}


def _src(meta: Any) -> dict:
    m = meta if isinstance(meta, dict) else {}
    src = m.get("cmms_source")
    if isinstance(src, dict) and src.get("k"):
        return src
    if m.get("source_file") or m.get("source_dataset"):
        return {"k": "import", "label": s(m.get("source_file") or m.get("source_dataset"))}
    return {"k": "form", "label": "Hoistra"}


def _wo_src(w: dict) -> dict:
    src = (w.get("source") or "").lower()
    if src.startswith("cmms:import"):
        return {"k": "import", "label": s(w.get("source_reference")) or "Import"}
    if src.startswith("cmms:chat"):
        return {"k": "chat", "label": "Ask Hoistra"}
    if src.startswith("cmms"):
        return {"k": "form", "label": "CMMS"}
    return {"k": "form", "label": s(w.get("source")) or "Hoistra"}


def _role(v: Any) -> str:
    t = vocab.norm(v)
    if "admin" in t or "manager" in t or "owner" in t:
        return "Admin"
    if "tech" in t or "engineer" in t:
        return "Technician"
    if "request" in t or "tenant" in t or "occupier" in t:
        return "Requester"
    return "Viewer" if t in ("viewer", "read only", "readonly") else ("Admin" if not t else "Technician")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
