"""The CMMS rules, enforced on the server.

Everything here reads the records a Store loaded and writes through the Store's ChangeSet,
so each request is one transaction and one undoable entry in ops_audit_log.
The record shapes and rule wording match the screens (frontend/js/core.js) one for one.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from . import catalog, db, places, scope, vocab
from .spec import CHECKLISTS, DATE_FIELDS, LABELS, LINKS, NUMBER_FIELDS, PRIMARY_USE, REQ
from .store import Store, iso_dt, short


class ValidationError(Exception):
    def __init__(self, errors: dict[str, str] | None = None, message: str = ""):
        self.errors = errors or {}
        self.message = message or (next(iter(self.errors.values())) if self.errors else "Not saved.")
        super().__init__(self.message)


class Refused(Exception):
    """A rule says no (for example deleting a record others still link to)."""

    def __init__(self, message: str, refs: list | None = None):
        super().__init__(message)
        self.refs = refs or []


class Actor:
    def __init__(self, user_id: str | None, label: str, role: str = "Admin"):
        self.user_id = user_id
        self.label = label
        self.role = role


def _uuid(v: Any) -> str | None:
    try:
        return str(uuid.UUID(str(v))) if v not in (None, "") else None
    except (ValueError, TypeError, AttributeError):
        return None


def _date(v: Any) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _dt(v: Any) -> datetime | None:
    """A date-time from a full ISO string or a bare date (midnight). No zone means UTC."""
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, date):
        return datetime.combine(v, time.min, tzinfo=timezone.utc)
    t = str(v).strip()
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        x = _date(t)
        return datetime.combine(x, time.min, tzinfo=timezone.utc) if x else None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def now() -> datetime:
    return datetime.now(timezone.utc)


def find_doc(st: Store, document_id: Any) -> dict:
    """A file this company uploaded through POST /api/files, to link to a record."""
    did = _uuid(document_id)
    d = st.conn.execute(f"SELECT document_id, file_name FROM {db._schema}.documents WHERE document_id = %s AND organization_id::text = %s",
                        (did, st.org)).fetchone() if did else None
    if not d:
        raise ValidationError({"file": "Upload the file first."})
    return {"document_id": str(d["document_id"]), "file_name": d["file_name"] or "file"}


# ====================================================================== states
def days(st: Store, d: Any) -> int | None:
    x = _date(d)
    return (x - st.today).days if x else None


def cert_info(st: Store, c_or_type: Any) -> dict | None:
    """Hoistra's pack entry for a certificate or a type: its name, trade, issuing body and register."""
    if isinstance(c_or_type, dict):
        return st.types.get(c_or_type.get("type"), catalog.pack_country(c_or_type.get("country")))
    return st.types.get(c_or_type)


def live_certs(st: Store) -> list[dict]:
    return [c for c in st.list("cert") if not c.get("superseded")]


def ver_failed(c: dict) -> bool:
    v = c.get("verification") or {}
    return v.get("status") in ("not_found", "mismatch")


def cert_state(st: Store, c: dict) -> tuple[str, str]:
    if c.get("superseded"):
        return ("Replaced", "neutral")
    if ver_failed(c):
        return ("Failed verification", "risk")
    d = days(st, c.get("expires"))
    if d is None:
        return ("No expiry date", "warn")
    if d < 0:
        return (f"Expired {-d} d ago", "risk")
    if d <= 30:
        return (f"Expires in {d} d", "warn")
    return ("Valid", "ok")


def vendor_state(st: Store, v: dict | None) -> tuple[str, str]:
    if not v:
        return ("No vendor", "neutral")
    cs = [c for c in live_certs(st) if c.get("vendor") == v["id"] and c.get("holder") == "Vendor"]
    bad = [c for c in cs if ver_failed(c) or (days(st, c.get("expires")) is not None and days(st, c.get("expires")) < 0)]
    if bad:
        return ("Blocked: " + ", ".join(c["type"] + (" failed verification" if ver_failed(c) else " expired") for c in bad), "risk")
    if not cs:
        return ("Not approved yet", "warn")
    return ("Approved", "ok")


def blocked(st: Store, vid: Any) -> bool:
    v = st.get("vendor", vid)
    return bool(v) and vendor_state(st, v)[1] == "risk"


def approved(st: Store, vid: Any) -> bool:
    v = st.get("vendor", vid)
    return bool(v) and vendor_state(st, v)[1] == "ok"


def alt_vendors(st: Store, vid: Any) -> list[dict]:
    v = st.get("vendor", vid)
    if not v:
        return []
    return [x for x in st.list("vendor") if x["id"] != v["id"] and x.get("trade") and x.get("trade") == v.get("trade") and approved(st, x["id"])]


def pick_vendor(st: Store, usual: Any) -> tuple[str, str]:
    """The vendor a new job should go to: the usual one, or an approved one of the same trade when the usual one is blocked."""
    if not usual or not blocked(st, usual):
        return (str(usual or ""), "")
    alt = alt_vendors(st, usual)
    return (alt[0]["id"] if alt else "", str(usual))


def wo_active(w: dict | None) -> bool:
    return bool(w) and w.get("status") in vocab.WO_ACTIVE


def overridden(w: dict) -> bool:
    o = w.get("override") or {}
    return bool(o) and o.get("vendor") == w.get("vendor")


def wo_blocked(st: Store, w: dict) -> bool:
    return wo_active(w) and blocked(st, w.get("vendor")) and not overridden(w)


def low_part(p: dict) -> bool:
    return float(p.get("quantity") or 0) < float(p.get("minQuantity") or 0)


def open_po(st: Store, pid: str) -> dict | None:
    return next((o for o in st.list("po") if o.get("part") == pid and o.get("status") not in ("Received", "Rejected")), None)


def meter_base(m: dict) -> float | None:
    r = m.get("readings") or []
    if len(r) < 6:
        return None
    head = r[:-3]
    return sum(head) / len(head)


def meter_alert(m: dict) -> float | None:
    t = m.get("triggerAbove")
    if t not in (None, ""):
        try:
            return float(t)
        except (TypeError, ValueError):
            pass
    b = meter_base(m)
    return None if b is None else b * 1.2


def meter_wo(st: Store, m: dict) -> dict | None:
    return next((w for w in st.list("wo") if w.get("meter") == m["id"] and wo_active(w)), None)


def ppm_wo(st: Store, p: dict) -> dict | None:
    return next((w for w in st.list("wo") if w.get("ppm") == p["id"] and wo_active(w)), None)


def cert_due(st: Store, w: dict) -> str:
    """Which certificate a work order has to produce before it can close."""
    c = st.get("cert", w.get("cert"))
    if c:
        return c.get("type") or ""
    p = st.get("ppm", w.get("ppm"))
    if p and p.get("statutory") == "Yes" and p.get("certType"):
        return p["certType"]
    return ""


def suggested_tasks(st: Store, asset_id: Any) -> list[str]:
    a = st.get("asset", asset_id)
    return CHECKLISTS.get((a or {}).get("category", ""), [])


def add_period(d: date, freq: str) -> date:
    unit, n = vocab.FREQ.get(freq, ("months", 12))
    if unit == "weeks":
        return d + timedelta(days=7 * n)
    months = n * (12 if unit == "years" else 1)
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    import calendar
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def refs_to(st: Store, e: str, id_: str) -> list[tuple[str, str]]:
    """Records that link to this one. A record others link to cannot be deleted until they are moved."""
    out = []
    for oe, fields in LINKS.items():
        for x in st.list(oe):
            if oe == e and x["id"] == id_:
                continue
            if any(fe == e and x.get(f) == id_ for f, fe in fields.items()):
                out.append((oe, x["id"]))
    if e == "part":
        out += [("wo", w["id"]) for w in st.list("wo") if any(p["part"] == id_ for p in w.get("parts", []))]
    if e == "meter":
        m = st.get("meter", id_)
        if m and m.get("readings"):
            out.append(("meter", id_ + ":readings"))
    return out


# ====================================================================== validation
EMAIL = re.compile(r"^\S+@\S+\.\S+$")


# Place pickers: ids from the building's floors, spaces and units (places.py). Not typed fields, so not in LABELS.
PLACE_FIELDS = {"asset": {"space", "section"}, "wo": {"floor", "unit", "space"}, "meter": {"section"}}
PLACE_KIND = {"floor": ("floors", "floor"), "space": ("spaces", "space"), "unit": ("units", "unit"), "section": ("sections", "section")}


def _place_errors(st: Store, e: str, merged: dict, data: dict) -> dict[str, str]:
    """A picked floor, space or unit must be one of the record's building's own; a space must sit on the picked floor."""
    errs: dict[str, str] = {}
    building = merged.get("building") or (st.get("asset", merged.get("asset")) or {}).get("building") or ""
    for k in PLACE_FIELDS.get(e, set()):
        v = data.get(k)
        if v in ("", None):
            continue
        kind, word = PLACE_KIND[k]
        if not places._in(st.places, building, kind, v):
            errs[k] = f"Choose a {word} in this building."
    sp = places.space_in(st.places, building, merged.get("space"))
    if sp and merged.get("floor") and sp["floor"] and sp["floor"] != str(merged["floor"]):
        errs["space"] = "That space is on another floor."
    return errs


def clean(e: str, data: dict) -> dict:
    """Trim text, turn number fields into numbers, keep only fields the record type has."""
    allowed = set(LABELS[e]) | set(LINKS.get(e, {})) | PLACE_FIELDS.get(e, set()) | {"stub", "src", "_why", "file"}
    out = {}
    for k, v in data.items():
        if k not in allowed:
            continue
        if isinstance(v, str):
            v = v.strip()
        if k == "buildings":
            v = [str(x) for x in v] if isinstance(v, (list, tuple)) else [x for x in str(v or "").split(",") if x]
        if k in NUMBER_FIELDS.get(e, []) and v not in ("", None):
            try:
                v = float(v)
                v = int(v) if v == int(v) else v
            except (TypeError, ValueError):
                v = "bad-number"
        out[k] = v
    return out


def _taken(st: Store, table: str, col: str, value: Any, own_id: str | None) -> bool:
    r = st.conn.execute(f"SELECT 1 FROM {db._schema}.{table} WHERE organization_id::text = %s AND {col} = %s AND id::text <> %s LIMIT 1",
                        (st.org, str(value), own_id or "")).fetchone()
    return r is not None


def validate(st: Store, e: str, data: dict, prev: dict | None, why: str = "") -> None:
    merged = dict(prev or {}) | data
    errs: dict[str, str] = {}
    lab = LABELS[e]
    for k in REQ.get(e, []):
        if merged.get(k) in ("", None):
            errs[k] = ("Choose the " + lab[k].lower() if k in LINKS.get(e, {}) else lab[k] + " is needed") + "."
    for k in NUMBER_FIELDS.get(e, []):
        v = data.get(k)
        if v == "bad-number" or (isinstance(v, (int, float)) and v < 0):
            errs[k] = lab[k].split(" (")[0] + " must be a number of 0 or more."
    for k in DATE_FIELDS.get(e, []):
        if data.get(k) not in ("", None) and _date(data.get(k)) is None:
            errs[k] = lab[k] + " is not a date."
    for k, le in LINKS.get(e, {}).items():
        v = data.get(k)
        if v not in ("", None) and not st.get(le, v):
            errs[k] = f"That {lab.get(k, k).lower()} is not on record, or is outside your buildings."
    if e == "building" and merged.get("primaryUse") and merged["primaryUse"] not in PRIMARY_USE:
        errs["primaryUse"] = "Choose one of: " + ", ".join(PRIMARY_USE) + "."
    if e == "cert":
        if merged.get("holder") == "Building" and not merged.get("building") and not merged.get("asset"):
            errs["building"] = "Choose the building this certificate covers."
        if merged.get("holder") == "Vendor" and not merged.get("vendor"):
            errs["vendor"] = "Choose the vendor this certificate belongs to."
        t = st.types.get(merged.get("type"))
        if data.get("type") and (not prev or prev.get("type") != data["type"]):
            where = catalog.pack_country((st.get("building", merged.get("building") or (st.get("asset", merged.get("asset")) or {}).get("building")) or {}).get("country"))
            if not t:
                errs["type"] = "Choose a certificate type from the list. It is Hoistra's own, so the certificate counts there."
            elif merged.get("holder") and t["scope"] != merged["holder"]:
                errs["type"] = f"{t['name']} is a {t['scope'].lower()} certificate."
            elif t["scope"] == "Building" and where in st.types.countries_listed and where not in st.types.countries[t["code"]]:
                errs["type"] = f"{t['name']} is for {' and '.join(sorted(st.types.countries[t['code']]))} buildings; this one is in {where}."
        if data.get("rating") and not re.match(r"^[A-Ga-g][+]?$", str(data["rating"])):
            errs["rating"] = "The energy rating is a letter from A to G."
        if _date(merged.get("issued")) and _date(merged.get("expires")) and _date(merged["expires"]) <= _date(merged["issued"]):
            errs["expires"] = "The expiry date must be after the issue date."
    if e in ("wo", "request", "meter", "cert") and merged.get("asset") and merged.get("building"):
        a = st.get("asset", merged["asset"])
        if a and a.get("building") and a["building"] != merged["building"]:
            errs["asset"] = "This asset is in another building."
    if e == "po" and not (isinstance(merged.get("quantity"), (int, float)) and merged["quantity"] > 0):
        errs["quantity"] = "Enter how many to order."
    if e == "person" and merged.get("email") and not EMAIL.match(str(merged["email"])):
        errs["email"] = "This does not look like an email address."
    if e == "vendor":
        gone = [b for b in data.get("buildings") or [] if not st.get("building", b)]
        if gone:
            errs["buildings"] = "One of those buildings is not on record, or is outside your buildings."
    if e == "wo" and merged.get("requesterEmail") and not EMAIL.match(str(merged["requesterEmail"])):
        errs["requesterEmail"] = "This does not look like an email address."
    if e == "meter" and data.get("utility") == "Water" and (not prev or prev.get("utility") != "Water"):
        errs["utility"] = "Water meters cannot be added yet: Hoistra would count the readings as electricity."
    if e == "meter" and merged.get("utility") == "Gas" and merged.get("tariff") in ("", None) and (not prev or prev.get("utility") != "Gas"):
        errs["tariff"] = "Enter the gas price per kWh. Without it Hoistra prices gas as electricity."
    if e == "ppm" and data.get("contract"):
        v = st.get("vendor", merged.get("vendor")) or {}
        if not any(c["id"] == data["contract"] for c in v.get("contracts", [])):
            errs["contract"] = "Choose one of this vendor's contracts."
    if e == "asset":
        if data.get("condition") not in (None, "", "bad-number") and data["condition"] not in (1, 2, 3, 4, 5):
            errs["condition"] = "The condition grade is 1 (as new) to 5 (end of life)."
        if prev and merged.get("parent") == prev["id"]:
            errs["parent"] = "An asset cannot be part of itself."
        # the UDR keeps asset codes and serial numbers unique across the whole company (uq_assets_org_asset_code / _serial_number)
        if merged.get("tag") and _taken(st, "assets", "asset_code", merged["tag"], (prev or {}).get("id")):
            errs["tag"] = "Another asset in your company already has this code."
        if merged.get("serial") and _taken(st, "assets", "serial_number", merged["serial"], (prev or {}).get("id")):
            errs["serial"] = "Another asset in your company already has this serial number."
    if e == "part" and merged.get("partNo") and _taken(st, "spare_parts", "part_code", merged["partNo"], (prev or {}).get("id")):
        errs["partNo"] = "Another part in your company already has this code."
    if e == "vendor" and merged.get("code") and _taken(st, "vendors", "vendor_code", merged["code"], (prev or {}).get("id")):
        errs["code"] = "Another vendor in your company already has this code."
    if e == "wo":
        v = merged.get("vendor")
        if v and blocked(st, v) and (not prev or prev.get("vendor") != v) and not why:
            errs["vendor"] = st.get("vendor", v)["name"] + " is blocked. Choose another vendor, or say why it is needed."
    if e == "ppm" and data.get("file"):
        try:
            find_doc(st, data["file"])
        except ValidationError as err:
            errs |= err.errors
    if e == "po":
        if data.get("status") == "Received" and (not prev or prev.get("status") != "Received"):
            errs["status"] = "Use Mark received, so the stock is added."
        if prev and prev.get("status") == "Received" and data.get("status") not in (None, "", "Received"):
            errs["status"] = "This order is already in stock and cannot go back."
        if data.get("status") in ("Approved", "Rejected") and (not prev or prev.get("status") != data["status"]):
            errs["status"] = "Use Approve or Reject on the order, so the approval limit is checked."
    errs |= _place_errors(st, e, merged, data)
    if errs:
        raise ValidationError(errs)


# ====================================================================== writing records
def _cs(st: Store):
    assert st.cs is not None, "a write needs a ChangeSet"
    return st.cs


def _find_or_create_category(st: Store, name: str) -> str | None:
    if not name:
        return None
    r = st.conn.execute(f"SELECT id FROM {db._schema}.asset_categories WHERE organization_id::text = %s AND lower(name) = lower(%s) LIMIT 1", (st.org, name)).fetchone()
    if r:
        return str(r["id"])
    return str(_cs(st).insert("asset_categories", {"organization_id": st.org, "name": name})["id"])


def _wo_place(st: Store, building: str, k: str, v: Any) -> dict:
    """Hoistra's work order columns for a place: floor_id (text), unit (the unit's code), location (the space's name)."""
    if k == "floor":
        f = places.floor_in(st.places, building, v)
        return {"floor_id": f["id"] if f else None}
    if k == "unit":
        u = places.unit_in(st.places, building, v)
        return {"unit": u["code"] if u else None}
    sp = places.space_in(st.places, building, v)
    return {"location": sp["name"] if sp else None}


def add_floor(st: Store, actor: Actor, building: str, name: Any, level: Any = None) -> dict:
    b = st.get("building", building)
    if not b:
        raise Refused("That building is not on record, or is outside your buildings.")
    name = str(name or "").strip()
    errs: dict[str, str] = {}
    if not name:
        errs["name"] = "Name the floor, for example Level 3 or Basement."
    elif any(f["name"].lower() == name.lower() for f in st.places.get(b["id"], {}).get("floors", [])):
        errs["name"] = f"{b['name']} already has {name}."
    lvl = None
    if level not in (None, ""):
        try:
            lvl = int(level)
        except (TypeError, ValueError):
            errs["level"] = "The level is a whole number: 0 for ground, -1 for the first basement."
    if errs:
        raise ValidationError(errs)
    r = _cs(st).insert("floors", {"building_id": b["id"], "name": name, "level": lvl, "organization_id": st.org})
    f = {"id": str(r["floor_id"]), "name": name, "level": lvl}
    st.places.setdefault(b["id"], {"floors": [], "spaces": [], "units": []})["floors"].append(f)
    return {"floor": f, "building": b["id"]}


def add_space(st: Store, actor: Actor, building: str, floor: Any, name: Any, space_type: Any = None) -> dict:
    b = st.get("building", building)
    if not b:
        raise Refused("That building is not on record, or is outside your buildings.")
    name = str(name or "").strip()
    errs: dict[str, str] = {}
    f = places.floor_in(st.places, b["id"], floor) if floor else None
    if floor and not f:
        errs["floor"] = "Choose a floor in this building."
    if not name:
        errs["name"] = "Name the space, for example Plant room or Unit 4B."
    elif any(x["name"].lower() == name.lower() and x["floor"] == (f or {}).get("id", "") for x in st.places.get(b["id"], {}).get("spaces", [])):
        errs["name"] = f"{name} is already on " + (f["name"] if f else "this building's list") + "."
    if errs:
        raise ValidationError(errs)
    r = _cs(st).insert("spaces", {"building_id": b["id"], "floor_id": f["id"] if f else None, "name": name,
                                  "space_type": str(space_type or "").strip() or None, "organization_id": st.org})
    sp = {"id": str(r["space_id"]), "name": name, "floor": f["id"] if f else "", "type": str(space_type or "").strip()}
    st.places.setdefault(b["id"], {"floors": [], "spaces": [], "units": []})["spaces"].append(sp)
    return {"space": sp, "building": b["id"]}


def _find_or_create_space(st: Store, building: str, name: str) -> str | None:
    if not name or not building:
        return None
    r = st.conn.execute(f"SELECT space_id FROM {db._schema}.spaces WHERE building_id = %s AND lower(name) = lower(%s) LIMIT 1", (building, name)).fetchone()
    if r:
        return str(r["space_id"])
    return str(_cs(st).insert("spaces", {"building_id": building, "name": name, "organization_id": st.org})["space_id"])


def _bom_group_for(st: Store, asset_id: str) -> str:
    desc = f"cmms:asset:{asset_id}"
    r = st.conn.execute(f"SELECT id FROM {db._schema}.bom_groups WHERE organization_id::text = %s AND description = %s LIMIT 1", (st.org, desc)).fetchone()
    if r:
        return str(r["id"])
    a = st.get("asset", asset_id) or {}
    return str(_cs(st).insert("bom_groups", {"organization_id": st.org, "name": ("Parts for " + (a.get("tag") or a.get("name") or "asset"))[:230] + " · " + asset_id[:8], "description": desc})["id"])


def _meta(prev_raw: Any, **kv) -> dict:
    m = dict(prev_raw or {}) if isinstance(prev_raw, dict) else {}
    for k, v in kv.items():
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v
    return m


def _raw(st: Store, table: str, pk_value: str, col: str = "raw_metadata") -> dict:
    pk = db.pk_of(table)
    r = st.conn.execute(f"SELECT {col} FROM {db._schema}.{table} WHERE {pk} = %s", (pk_value,)).fetchone()
    return (r or {}).get(col) or {}


def save(st: Store, actor: Actor, e: str, data: dict, id_: str | None = None, source: dict | None = None, why: str = "", skip_validation: bool = False,
         start_status: str | None = None, past: dict | None = None) -> dict:
    """Create or update one record from the form fields, after checking every rule the form shows.
    A new work order starts Awaiting approval; start_status is for the rules that make one already decided (approve-request),
    and past is for an import, whose jobs come with the number, status and dates they had before."""
    prev = st.get(e, id_) if id_ else None
    if id_ and not prev:
        raise Refused("That record is not on record, or is outside your buildings.")
    data = clean(e, data)
    for k in {"cert": ("type",), "ppm": ("certType",)}.get(e, ()):
        if data.get(k):
            data[k] = st.types.code(data[k])
    why = (why or data.pop("_why", "") or "").strip()
    if not skip_validation:
        validate(st, e, data, prev, why)
    merged = dict(prev or {}) | {k: v for k, v in data.items() if v is not None}
    if start_status and not prev:
        merged["_start_status"] = start_status
    if past and not prev:
        merged["_past"] = past
    src = source or (prev or {}).get("src") or {"k": "form", "label": "CMMS"}
    fn = globals()["_save_" + e]
    rec = fn(st, actor, merged, prev, src, why)
    return rec


def _replace(st: Store, e: str, rec: dict) -> dict:
    lst = st.list(e)
    for i, x in enumerate(lst):
        if x["id"] == rec["id"]:
            for k in ("parts", "tasks", "time", "updates", "attachments", "sent", "readings", "readAt", "moves", "override"):
                if k in x and k not in rec:
                    rec[k] = x[k]
            lst[i] = rec
            st.idx[e][rec["id"]] = rec
            return rec
    return st.add(e, rec)


def _row(st: Store, table: str, pk_value: str) -> dict:
    pk = db.pk_of(table)
    return st.conn.execute(f"SELECT * FROM {db._schema}.{table} WHERE {pk} = %s", (pk_value,)).fetchone()


def _reload_wo(st: Store, wid: str) -> dict:
    """Read a work order back from the rows this change set wrote. The record keeps its identity, so callers holding it see the change."""
    rec = st.wo_rec(_row(st, "work_orders", wid), st._wo_children([wid]))
    old = st.get("wo", wid)
    if old is None:
        return st.add("wo", rec)
    old.clear()
    old.update(rec)
    return old


def _save_building(st, actor, d, prev, src, why):
    cols = {"name": d.get("name"), "building_code": d.get("code") or None, "primary_use": d.get("primaryUse") or None,
            "floors": d.get("floors") if d.get("floors") not in ("", None) else None, "gross_area_sqft": d.get("gfa") if d.get("gfa") not in ("", None) else None}
    if prev:
        _cs(st).update("buildings", prev["id"], cols)
        r = _row(st, "buildings", prev["id"])
    else:
        r = _cs(st).insert("buildings", cols | {"organization_id": st.org, "raw_metadata": {"cmms_source": src}})
    return _replace(st, "building", st.building_rec(r))


ASSET_USES = {"asset_name": ("name",), "building_id": ("building",), "asset_code": ("tag",), "category_id": ("category",), "category": ("category",), "space_id": ("space", "location", "building"),
              "section_id": ("section", "building"), "status": ("status",), "vendor_id": ("vendor",), "vendor_name": ("vendor",), "maintained_by": ("vendor",), "criticality": ("criticality",),
              "parent_asset_id": ("parent",), "manufacturer": ("manufacturer",), "model": ("model",), "model_number": ("model",), "serial_number": ("serial",), "installation_date": ("installed",),
              "warranty_expiry": ("warranty",), "notes": ("notes",), "condition_score": ("condition",), "condition_updated_at": ("condition",), "replacement_value": ("replacement",),
              "replacement_currency": ("replacement",), "design_life_years": ("life",)}


def _save_asset(st, actor, d, prev, src, why):
    v = st.get("vendor", d.get("vendor"))
    picked = places.space_in(st.places, d.get("building") or "", d.get("space"))
    if picked:
        d = d | {"location": picked["name"]}
    moved = lambda *ks: not prev or any((d.get(k) or "") != (prev.get(k) or "") for k in ks)  # noqa: E731
    value = d.get("replacement") if d.get("replacement") not in ("", None) else None
    cols = {"asset_name": d.get("name"), "building_id": d.get("building") or None, "asset_code": d.get("tag") or None,
            "category_id": _find_or_create_category(st, d.get("category") or "") if moved("category") else None, "category": d.get("category") or None,
            "space_id": (picked["id"] if picked else _find_or_create_space(st, d.get("building") or "", d.get("location") or "")) if moved("space", "location", "building") else None,
            "section_id": _uuid(d.get("section")) if places.section_in(st.places, d.get("building") or "", d.get("section")) else None,
            "status": vocab.ASSET_STATUS.get(d.get("status") or "Active", "active"), "vendor_id": d.get("vendor") or None,
            "vendor_name": v["name"] if v else None, "maintained_by": v["name"] if v else None,
            "criticality": vocab.CRITICALITY.get(d.get("criticality") or "", d.get("criticality") or None), "parent_asset_id": d.get("parent") or None,
            "manufacturer": d.get("manufacturer") or None, "model": d.get("model") or None, "model_number": d.get("model") or None, "serial_number": d.get("serial") or None,
            "installation_date": _date(d.get("installed")), "warranty_expiry": _date(d.get("warranty")), "notes": d.get("notes") or None,
            "condition_score": int(d["condition"]) if d.get("condition") not in ("", None) else None, "condition_updated_at": now() if d.get("condition") not in ("", None) else None,
            "replacement_value": value, "replacement_currency": catalog.CURRENCY.get((st.get("building", d.get("building")) or {}).get("country") or "UK") if value is not None else None,
            "design_life_years": d.get("life") if d.get("life") not in ("", None) else None}
    cols = catalog.only_changed(cols, d, prev, ASSET_USES)
    if prev:
        raw = _meta(_raw(st, "assets", prev["id"]), stub=None if not d.get("stub") else True)
        _cs(st).update("assets", prev["id"], cols | {"raw_metadata": raw})
        r = _row(st, "assets", prev["id"])
    else:
        r = _cs(st).insert("assets", cols | {"organization_id": st.org, "is_online": True, "is_site": False,
                                             "raw_metadata": _meta({}, cmms_source=src, stub=True if d.get("stub") else None)})
    rec = st.asset_rec(r, {}, {})
    rec["category"], rec["location"] = d.get("category") or "", d.get("location") or ""
    if prev:
        rec["docs"] = prev.get("docs", [])
    return _replace(st, "asset", rec)


PART_USES = {"part_name": ("name",), "part_code": ("partNo",), "stock_quantity": ("quantity",), "reorder_level": ("minQuantity",), "max_quantity": ("maxQuantity",), "unit_price": ("unitCost",),
             "supplier_id": ("vendor",), "supplier": ("vendor",), "vendor_name": ("vendor",), "unit_of_measure": ("uom",), "bin_number": ("store",), "warranty_months": ("warrantyMonths",),
             "description": ("description",)}


def _save_part(st, actor, d, prev, src, why):
    cols = {"part_name": d.get("name"), "part_code": d.get("partNo") or None, "stock_quantity": int(d.get("quantity") or 0),
            "reorder_level": int(d.get("minQuantity") or 0), "max_quantity": int(d["maxQuantity"]) if d.get("maxQuantity") not in ("", None) else None,
            "warranty_months": int(d["warrantyMonths"]) if d.get("warrantyMonths") not in ("", None) else None, "description": d.get("description") or None,
            "supplier": (st.get("vendor", d.get("vendor")) or {}).get("name"), "vendor_name": (st.get("vendor", d.get("vendor")) or {}).get("name"), "unit_price": d.get("unitCost") if d.get("unitCost") not in ("", None) else None,
            "supplier_id": _uuid(d.get("vendor")), "unit_of_measure": d.get("uom") or None, "bin_number": d.get("store") or None}
    cols = catalog.only_changed(cols, d, prev, PART_USES)
    asset = d.get("asset") or ""
    if asset:
        cols["bom_group_id"] = _bom_group_for(st, asset)
    elif prev and prev.get("asset"):
        cols["bom_group_id"] = None
    if prev:
        if cols:
            _cs(st).update("spare_parts", prev["id"], cols)
        pid = prev["id"]
    else:
        pid = str(_cs(st).insert("spare_parts", cols | {"organization_id": st.org})["id"])
    if (prev or {}).get("asset") != asset:
        for r in st.conn.execute(f"SELECT bgp.id FROM {db._schema}.bom_group_parts bgp JOIN {db._schema}.bom_groups bg ON bg.id = bgp.bom_group_id "
                                 "WHERE bgp.part_id = %s AND bg.description LIKE 'cmms:asset:%%'", (pid,)).fetchall():
            _cs(st).delete("bom_group_parts", str(r["id"]))
        if asset:
            _cs(st).insert("bom_group_parts", {"bom_group_id": cols["bom_group_id"], "part_id": pid, "quantity": 1})
    rec = st.part_rec(_row(st, "spare_parts", pid), (prev or {}).get("_moves_raw", []), asset)
    if prev:
        rec["moves"] = prev.get("moves", [])
    return _replace(st, "part", rec)


METER_USES = {"building_id": ("building",), "asset_id": ("asset",), "meter_type": ("utility",), "mpan": ("mpan", "utility"), "mprn": ("mpan", "utility"), "description": ("name",),
              "is_sub_meter": ("asset",), "dcc_device_id": ("serial",), "tariff_gbp_per_kwh": ("tariff",), "section_id": ("section", "building")}


def _save_meter(st, actor, d, prev, src, why):
    utility = d.get("utility") or "Electricity"
    gas = utility == "Gas"
    meta = _meta(_raw(st, "energy_meters", prev["id"]) if prev else {}, name=d.get("name"), unit=(d.get("readIn") or ("m³" if gas else "kWh")) if utility != "Water" else "m³",
                 alert_level=d.get("triggerAbove") if d.get("triggerAbove") not in ("", None) else None)
    if not prev:
        meta["cmms_source"] = src
    ref = d.get("mpan") or None
    cols = {"building_id": d.get("building") or None, "asset_id": _uuid(d.get("asset")), "meter_type": utility.lower(),  # Hoistra matches electricity and gas in lower case
            "mpan": ref if not gas else None, "mprn": ref if gas else None, "description": d.get("name"), "is_sub_meter": bool(d.get("asset")), "dcc_device_id": d.get("serial") or None,
            "section_id": _uuid(d.get("section")) if places.section_in(st.places, d.get("building") or "", d.get("section")) else None}
    if d.get("tariff") not in ("", None):
        cols["tariff_gbp_per_kwh"] = d["tariff"]
    cols = catalog.only_changed(cols, d, prev, METER_USES) | {"raw_metadata": meta}
    if prev:
        _cs(st).update("energy_meters", prev["id"], cols)
        r = _row(st, "energy_meters", prev["id"])
    else:
        r = _cs(st).insert("energy_meters", cols | {"organization_id": st.org, "active": True, "meter_ref": "MTR-" + short(uuid.uuid4())})
    rec = st.meter_rec(r, [])
    if prev:
        rec["readings"], rec["readAt"] = prev.get("readings", []), prev.get("readAt", [])
    return _replace(st, "meter", rec)


PPM_USES = {"description": ("title",), "asset_id": ("asset",), "asset_code": ("asset",), "asset_category": ("asset",), "building_id": ("asset",), "building_code": ("asset",), "frequency_type": ("frequency",),
            "frequency_value": ("frequency",), "next_due_date": ("nextDue",), "vendor_id": ("vendor",), "vendor_name": ("vendor",), "maintenance_type": ("maintType", "statutory"),
            "statutory": ("statutory",), "standard_reference": ("certType",), "sm_code": ("code",), "contract_id": ("contract",), "duration_hours": ("hours",)}


def _save_ppm(st, actor, d, prev, src, why):
    a = st.get("asset", d.get("asset")) or {}
    b = st.get("building", a.get("building")) or {}
    ftype, fval = vocab.FREQ.get(d.get("frequency") or "Annual", ("months", 12))
    statutory = d.get("statutory") == "Yes"
    cols = {"description": d.get("title"), "asset_id": d.get("asset"), "building_id": a.get("building") or None, "building_code": b.get("code") or None,
            "frequency_type": ftype, "frequency_value": fval, "next_due_date": _date(d.get("nextDue")), "vendor_id": d.get("vendor") or None,
            "vendor_name": (st.get("vendor", d.get("vendor")) or {}).get("name"), "maintenance_type": catalog.PPM_KIND_WRITE["Statutory" if statutory else d.get("maintType") or "Planned"]
            if (statutory or (d.get("maintType") or "Planned") in catalog.PPM_KIND_WRITE) else d.get("maintType"),
            "statutory": "Yes" if statutory else "No", "standard_reference": d.get("certType") or None, "asset_code": a.get("tag") or None, "asset_category": a.get("category") or None,
            "contract_id": d.get("contract") or None, "duration_hours": d.get("hours") if d.get("hours") not in ("", None) else None, "sm_code": d.get("code") or None}
    cols = catalog.only_changed(cols, d, prev, PPM_USES)
    if "file" in d:  # one file per PPM: maintenance_plans.document_id ('' takes it off)
        cols["document_id"] = _uuid(d.get("file"))
    if prev:
        if cols:
            _cs(st).update("maintenance_plans", prev["id"], cols)
        r = _row(st, "maintenance_plans", prev["id"])
    else:
        cols["sm_code"] = cols.get("sm_code") or "PPM-" + short(uuid.uuid4())
        r = _cs(st).insert("maintenance_plans", cols | {"organization_id": st.org, "status": "active"})
    pid = str(r["id"])
    ends = _date(d.get("endsOn"))
    if (prev or {}).get("endsOn", "") != (ends.isoformat() if ends else ""):
        _set_ppm_end(st, pid, ends)
    rec = _replace(st, "ppm", st.ppm_rec(r))
    st.fill_ppm_extras([pid])
    if not prev or any((prev.get(k) or "") != (rec.get(k) or "") for k in ("nextDue", "vendor", "asset", "frequency", "contract", "title")):
        _plan_visit(st, rec, (prev or {}).get("nextDue") or "")
    return rec


# ---- PPM visits. Hoistra's PPM page is built from ppm_visits (what was scheduled, what was done and how late), not from the plan, so a
# plan kept here needs its next visit there. A visit belongs to a plan through the asset and the plan's reference.
def _open_visit(st: Store, p: dict, due: str) -> dict | None:
    if not due or not p.get("asset") or not db.has_table(st.conn, "ppm_visits"):
        return None
    return st.conn.execute(f"SELECT * FROM {db._schema}.ppm_visits WHERE organization_id::text = %s AND asset_id::text = %s AND completed_date IS NULL AND scheduled_date = %s "
                           "ORDER BY (ppm_ref IS NOT DISTINCT FROM %s) DESC, (vendor_id::text IS NOT DISTINCT FROM %s) DESC LIMIT 1",
                           (st.org, p["asset"], due, p.get("code") or None, p.get("vendor") or None)).fetchone()


def _visit_cols(st: Store, p: dict) -> dict:
    v = st.get("vendor", p.get("vendor")) or {}
    a = st.get("asset", p.get("asset")) or {}
    c = next((x for x in v.get("contracts", []) if x["id"] == p.get("contract")), None)
    due = _date(p.get("nextDue"))
    return {"vendor_id": _uuid(p.get("vendor")), "vendor_name": v.get("name"), "contract_id": _uuid(p.get("contract")), "contract_name": (c or {}).get("name"), "asset_id": _uuid(p.get("asset")),
            "asset_code": a.get("tag") or None, "building_code": (st.get("building", a.get("building")) or {}).get("code") or None, "ppm_ref": p.get("code") or None, "task": p.get("title"),
            "frequency": vocab.FREQ_VISIT.get(p.get("frequency") or "", p.get("frequency") or None), "scheduled_date": due, "score_month": due.replace(day=1) if due else None,
            "tolerance_days": 7 if p.get("frequency") in ("Weekly", "Fortnightly", "Monthly") else 14}


def _plan_visit(st: Store, p: dict, was: str = "") -> None:
    """Keep the plan's next visit in step: move the one already scheduled, or schedule it."""
    if not p.get("nextDue") or not p.get("asset") or not db.has_table(st.conn, "ppm_visits"):
        return
    old = _open_visit(st, p, was) or _open_visit(st, p, p["nextDue"])
    if old:
        _cs(st).update("ppm_visits", str(old["id"]), {k: v for k, v in _visit_cols(st, p).items() if k != "tolerance_days" and v is not None} | {"updated_at": now()})
    else:
        _cs(st).insert("ppm_visits", _visit_cols(st, p) | {"organization_id": st.org, "status": "Scheduled", "source": "cmms", "raw_metadata": {"maintenance_plan_id": p["id"]},
                                                           "created_at": now(), "updated_at": now()})


def _visit_done(st: Store, p: dict, w: dict, due: str) -> None:
    """The visit that was due is completed by this work order; on time means within its tolerance either side."""
    if not due or not db.has_table(st.conn, "ppm_visits"):
        return
    old = _open_visit(st, p, due)
    late = (st.today - _date(due)).days
    tol = int((old or {}).get("tolerance_days") or _visit_cols(st, p)["tolerance_days"])
    done = {"completed_date": st.today, "status": "Completed", "variance_days": late, "within_tolerance": abs(late) <= tol, "work_order_id": w["id"], "wo_code": w["ref"], "updated_at": now()}
    if old:
        _cs(st).update("ppm_visits", str(old["id"]), done)
    else:
        _cs(st).insert("ppm_visits", _visit_cols(st, p | {"nextDue": due}) | done | {"organization_id": st.org, "source": "cmms", "raw_metadata": {"maintenance_plan_id": p["id"]}, "created_at": now()})


def _set_ppm_end(st: Store, pid: str, ends: date | None) -> None:
    """A PPM's end date is a schedule_triggers row (trigger_type cmms_ends_on, next_due_date = the date); no row means no end."""
    if not db.has_table(st.conn, "schedule_triggers"):
        if ends:
            raise ValidationError({"endsOn": "This database has no schedule_triggers table, so an end date cannot be kept."})
        return
    rows = st.conn.execute(f"SELECT id FROM {db._schema}.schedule_triggers WHERE maintenance_plan_id = %s AND trigger_type = %s ORDER BY created_at, id",
                           (pid, vocab.PPM_ENDS_TRIGGER)).fetchall()
    keep = rows[:1] if ends else []
    for r in rows:
        if r not in keep:
            _cs(st).delete("schedule_triggers", str(r["id"]))
    if ends and keep:
        _cs(st).update("schedule_triggers", str(keep[0]["id"]), {"next_due_date": ends})
    elif ends:
        _cs(st).insert("schedule_triggers", {"maintenance_plan_id": pid, "trigger_type": vocab.PPM_ENDS_TRIGGER, "next_due_date": ends})


def _technician_for(st: Store, user_id: Any) -> str | None:
    """work_orders.assigned_technician points at plenum_cafm.technicians, not at users. Find the person's technician row,
    or add one (a technician record for an existing Hoistra user, nothing else about the user changes)."""
    uid = _uuid(user_id)
    if not uid:
        return None
    r = st.conn.execute(f"SELECT id FROM {db._schema}.technicians WHERE user_id = %s AND organization_id::text = %s LIMIT 1", (uid, st.org)).fetchone()
    if r:
        return str(r["id"])
    p = st.get("person", uid) or {}
    tid = str(_cs(st).insert("technicians", {"organization_id": st.org, "user_id": uid, "full_name": p.get("name"), "user_full_name": p.get("name"),
                                             "availability_status": "available"})["id"])
    if hasattr(st, "tech_user"):
        st.tech_user[tid] = uid
    return tid


def _wo_source(d: dict, src: dict) -> tuple[str, str | None]:
    if d.get("request"):
        return "cmms:request", d["request"]
    if d.get("meter"):
        return "cmms:meter", d["meter"]
    if d.get("cert"):
        return "cmms:certificate", d["cert"]
    k = (src or {}).get("k")
    if k == "import":
        return "cmms:import", (src or {}).get("label")
    if k == "chat":
        return "cmms:chat", None
    return "cmms", None


WO_USES = {"title": ("title",), "description": ("description",), "issue_description": ("description", "title"), "building_id": ("building", "asset"), "asset_id": ("asset",), "asset": ("asset",),
           "asset_code": ("asset",), "asset_name": ("asset",), "wo_type": ("maintType",), "maintenance_type": ("maintType",), "request_type": ("kind",), "estimated_cost": ("estimate",),
           "scheduled_date": ("scheduled",), "requester_name": ("requester",), "requester_email": ("requesterEmail",), "requester_phone": ("requesterPhone",), "priority": ("priority",),
           "sla_due_at": ("due",), "assigned_vendor": ("vendor",), "vendor_id": ("vendor",), "vendor_name": ("vendor",), "assigned_technician": ("assignee",), "maintenance_plan_id": ("ppm",),
           "actual_cost": ("cost",)}


def _wo_past(p: dict, status: str) -> dict:
    """A job's own history, when it comes from a file. A date the file does not give is left empty, never invented."""
    if not p:
        return {}
    c: dict[str, Any] = {}
    if p.get("ref"):
        c["workorder_ref" if p.get("theirs") else "wo_code"] = p["ref"]
    if p.get("reported"):
        c |= {"reported_at": p["reported"], "raised_at": p["reported"]}
    if p.get("attended"):
        c["attended_at"] = p["attended"]
    if status in ("Approved", "In progress", "Completed"):
        c["approved_at"] = p.get("reported") or now()
    if status == "Completed":
        c |= {"completed_at": p.get("completed") or None, "closed_at": p.get("completed") or None}
        c |= {k: p[f] == "Yes" for k, f in (("first_fix", "firstFix"), ("recall", "recall")) if p.get(f)}
    if status == "Rejected":
        c |= {"approval_type": vocab.WO_REJECTED_APPROVAL, "closed_at": p.get("completed") or None}
    return c


def _save_wo(st, actor, d, prev, src, why):
    v = st.get("vendor", d.get("vendor"))
    a = st.get("asset", d.get("asset")) or {}
    building = d.get("building") or a.get("building") or None
    source, ref = _wo_source(d, src)
    kind, mtype = catalog.WO_KIND_WRITE.get(d.get("maintType") or "Reactive", (d.get("maintType"), str(d.get("maintType") or "").lower()))
    cols = {"title": d.get("title"), "description": d.get("description") or None, "building_id": building, "asset_id": d.get("asset") or None,
            "asset": (a.get("name") or "")[:255] or None, "issue_description": d.get("description") or d.get("title"), "wo_type": kind, "request_type": vocab.REQUEST_TYPES.get(d.get("kind") or ""),
            "estimated_cost": d.get("estimate") if d.get("estimate") not in ("", None) else None, "scheduled_date": _date(d.get("scheduled")), "requester_name": d.get("requester") or None,
            "requester_email": d.get("requesterEmail") or None, "requester_phone": d.get("requesterPhone") or None,
            "priority": vocab.PRIORITY.get(d.get("priority") or "Medium", "medium"), "sla_due_at": _date(d.get("due")),
            "assigned_vendor": _uuid(d.get("vendor")), "vendor_id": _uuid(d.get("vendor")), "vendor_name": v["name"] if v else None,
            "assigned_technician": _technician_for(st, d.get("assignee")) if not prev or (prev.get("assignee") or "") != (d.get("assignee") or "") else None, "maintenance_type": mtype,
            "maintenance_plan_id": _uuid(d.get("ppm")), "actual_cost": d.get("cost") if d.get("cost") not in ("", None) else None,
            "asset_code": a.get("tag") or None, "asset_name": a.get("name") or None}
    cols = catalog.only_changed(cols, d, prev, WO_USES)
    for k in ("floor", "unit", "space"):  # only what the form sent, so a save without the pickers keeps the place
        if k in d:
            cols |= _wo_place(st, building or "", k, d.get(k))
    if not prev or (prev.get("request"), prev.get("meter"), prev.get("cert")) != (d.get("request"), d.get("meter"), d.get("cert")):
        cols |= {"source": source, "source_reference": ref}
    blocked_now = bool(v) and blocked(st, v["id"])
    if blocked_now and why:
        cols |= {"approval_type": "blocked_vendor_override", "approved_at": now(), "special_requirements": why}
    elif prev and prev.get("vendor") != d.get("vendor"):
        cols |= {"approval_type": None, "special_requirements": None}
    # The status is never saved from the form: a new order starts Awaiting approval (or Approved when a rule made the decision),
    # and from then on it moves only through approve-wo, reject-wo, start-wo, complete-wo and reopen-wo.
    if prev:
        _cs(st).update("work_orders", prev["id"], cols)
        wid = prev["id"]
    else:
        past = d.get("_past") or {}
        start = past.get("status") or d.get("_start_status") or "Awaiting approval"
        status = vocab.WO_STATUS[start]
        if start == "Approved":
            cols["approved_at"] = now()
        r = _cs(st).insert("work_orders", cols | {"status": status, "organization_id": st.org, "created_by": _uuid(actor.user_id),
                                                  "raised_at": now(), "reported_at": now(), "conflict_flag": False} | _wo_past(past, start))
        wid = str(r["id"])
        _cs(st).insert("work_order_history", {"work_order_id": wid, "old_status": None, "new_status": status, "changed_by": _uuid(actor.user_id),
                                              "notes": f"Imported from {src['label']}." if past else "Raised in the CMMS" + (" by Ask Hoistra." if (src or {}).get("k") == "chat" else ".")})
    # the team on the job is a work_order_users row for the team (a group user) with no hours
    team = d.get("team") or ""
    old_team = (prev or {}).get("team") or ""
    if team != old_team:
        for r in st.conn.execute(f"SELECT id FROM {db._schema}.work_order_users WHERE work_order_id = %s AND user_id = %s AND hours_spent IS NULL", (wid, old_team or None)).fetchall() if old_team else []:
            _cs(st).delete("work_order_users", str(r["id"]))
        if team:
            _cs(st).insert("work_order_users", {"work_order_id": wid, "user_id": team, "hours_spent": None})
    if blocked_now and why:
        _comment(st, actor, wid, f"Blocked vendor {v['name']} used anyway: {why}")
    rec = st.wo_rec(_row(st, "work_orders", wid) if prev or team or (blocked_now and why) else r, {})
    rec["team"] = team
    if prev:
        for k in ("parts", "tasks", "time", "updates", "attachments", "sent", "light"):
            rec[k] = prev.get(k, rec.get(k))
    if blocked_now and why:
        rec["override"] = {"vendor": v["id"], "why": why, "who": actor.user_id or "", "d": st.today.isoformat()}
    return _replace(st, "wo", rec)


def _save_request(st, actor, d, prev, src, why):
    a = st.get("asset", d.get("asset")) or {}
    # The decision (Pending / Approved / Rejected) is not a form field: it changes only through approve-request and reject-request.
    cols = {"title": d.get("title"), "building_id": d.get("building") or a.get("building") or None, "asset_id": d.get("asset") or None,
            "requester_name": d.get("raisedBy") or actor.label, "priority": vocab.PRIORITY.get(d.get("priority") or "Medium", "medium"),
            "reported_at": _dt(d.get("raised")) or now(), "asset": (a.get("name") or "")[:255] or None, "issue_description": d.get("title")}
    cols = catalog.only_changed(cols, d, prev, {"title": ("title",), "issue_description": ("title",), "building_id": ("building", "asset"), "asset_id": ("asset",), "asset": ("asset",),
                                                "requester_name": ("raisedBy",), "priority": ("priority",), "reported_at": ("raised",)})
    if prev:
        _cs(st).update("work_orders", prev["id"], cols)
        r = _row(st, "work_orders", prev["id"])
    else:
        r = _cs(st).insert("work_orders", cols | {"status": vocab.REQUEST_WRITE["Pending"], "organization_id": st.org, "wo_type": vocab.REQUEST_WO_TYPE,
                                                  "request_type": "cmms_request", "source": "cmms:" + ((src or {}).get("k") or "form"),
                                                  "created_by": _uuid(actor.user_id), "raised_at": now(), "conflict_flag": False, "maintenance_type": "Reactive"})
    rec = st.request_rec(r)
    if prev:
        rec["wo"] = prev.get("wo", "")
    return _replace(st, "request", rec)


VENDOR_USES = {"vendor_name": ("name",), "vendor_code": ("code",), "trade": ("trade",), "phone": ("phone",), "address": ("address",), "city": ("city",), "postal_code": ("postcode",),
               "website": ("website",), "country": ("country",), "accreditation": ("accreditation",), "status": ("stub",)}


def _save_vendor(st, actor, d, prev, src, why):
    cols = {"vendor_name": d.get("name"), "vendor_code": d.get("code") or None, "trade": d.get("trade") or None, "phone": d.get("phone") or None,
            "address": d.get("address") or None, "city": d.get("city") or None, "postal_code": d.get("postcode") or None, "website": d.get("website") or None,
            "country": d.get("country") or None, "accreditation": d.get("accreditation") or None,
            "status": "pending_details" if d.get("stub") else "active"}
    if prev:
        cols = catalog.only_changed(cols, d, prev, VENDOR_USES)
        if cols:
            _cs(st).update("vendors", prev["id"], cols)
        vid = prev["id"]
    else:
        vid = str(_cs(st).insert("vendors", cols | {"organization_id": st.org, "block_state": "Clear"})["id"])
    told = not prev or any((d.get(k) or "") != (prev.get(k) or "") for k in ("contact", "email", "phone"))
    if told and (d.get("contact") or d.get("email")):
        contact = {"name": d.get("contact") or d.get("email"), "email": d.get("email") or None, "phone": d.get("phone") or None}
        if (prev or {}).get("_contact"):
            _cs(st).update("vendor_contacts", prev["_contact"], contact)
        else:
            _cs(st).insert("vendor_contacts", contact | {"vendor_id": vid, "contact_type": "primary", "designation": "Main contact"})
    r = st.conn.execute(f"SELECT v.*, (SELECT row_to_json(c) FROM {db._schema}.vendor_contacts c WHERE c.vendor_id = v.id ORDER BY c.name LIMIT 1) AS contact FROM {db._schema}.vendors v WHERE v.id = %s", (vid,)).fetchone()
    rec = st.vendor_rec(r)
    if prev:
        rec["contracts"], rec["docs"] = prev.get("contracts", []), prev.get("docs", [])
    rec["buildings"] = _serve_buildings(st, actor, vid, list((prev or {}).get("buildings") or []), d.get("buildings") if "buildings" in d else None)
    return _replace(st, "vendor", rec)


def _serve_buildings(st: Store, actor: Actor, vid: str, had: list[str], want: list[str] | None) -> list[str]:
    """The buildings a vendor serves, in Hoistra's vendor_buildings: one open row per building, ended (never deleted) when it stops."""
    if want is None or not db.has_table(st.conn, "vendor_buildings"):
        return had
    want = list(dict.fromkeys(want))
    for b in want:
        if b not in had:
            _cs(st).insert("vendor_buildings", {"organization_id": st.org, "vendor_id": vid, "building_id": b, "building_name": (st.get("building", b) or {}).get("name"),
                                                "source": "cmms", "assigned_by": actor.user_id, "assigned_at": now()})
    seen = {b["id"] for b in st.list("building")}  # a building outside this person's own is never ended by them
    for b in had:
        if b not in want and b in seen:
            for r in st.conn.execute(f"SELECT id FROM {db._schema}.vendor_buildings WHERE organization_id::text = %s AND vendor_id = %s AND building_id::text = %s AND removed_at IS NULL",
                                     (st.org, vid, b)).fetchall():
                _cs(st).update("vendor_buildings", str(r["id"]), {"removed_at": now(), "removed_by": actor.user_id})
    return want + [b for b in had if b not in want and b not in seen]


CERT_USES = {"cert_type": ("type",), "certificate_type_code": ("type",), "cert_scope": ("holder",), "building_id": ("building", "asset"), "building_name": ("building", "asset"),
             "building_reference": ("building", "asset"), "site_ref": ("building", "asset"), "country_code": ("building", "asset", "type"), "asset_id": ("asset",), "asset_code": ("asset",),
             "vendor_id": ("vendor",), "vendor_name": ("vendor",), "certificate_number": ("certNo",), "certificate_ref": ("certNo",), "issue_date": ("issued",), "expiry_date": ("expires",),
             "next_due_date": ("expires",), "inspection_frequency_months": ("type",), "issuer": ("issuer",), "inspector_name": ("inspector",), "inspector_accreditation_number": ("accreditation",),
             "result": ("result",), "defects_found": ("defects",), "remedial_actions": ("remedial",), "remedial_status": ("remedialStatus", "result"), "energy_rating": ("rating",),
             "energy_score": ("score",), "state": ("state",)}


def _cert_cols(st: Store, d: dict, prev: dict | None = None) -> dict:
    """The columns Hoistra's own certificate upload fills, so the certificate reads the same there: the pack code in both type
    columns, the building's reference and country, the issuing body from the pack, and a remedial opened by a poor result."""
    a = st.get("asset", d.get("asset")) or {}
    bid = d.get("building") or a.get("building") or None
    b, v = st.get("building", bid) or {}, st.get("vendor", d.get("vendor")) or {}
    t = st.types.get(d.get("type"), catalog.pack_country(b.get("country"))) or {}
    code = st.types.code(d.get("type")) or None
    country = (catalog.pack_country(b.get("country")) if d.get("holder") != "Vendor" else "") or t.get("country") or "UK"
    dte = days(st, d.get("expires"))
    poor = d.get("result") in vocab.CERT_RESULTS_OPEN
    cols = {"cert_type": code, "certificate_type_code": code, "cert_scope": d.get("holder") or "Building", "country_code": country,
            "building_id": bid, "asset_id": d.get("asset") or None, "vendor_id": _uuid(d.get("vendor")),
            "certificate_number": d.get("certNo") or None, "certificate_ref": d.get("certNo") or None, "issue_date": _date(d.get("issued")), "expiry_date": _date(d.get("expires")),
            "next_due_date": _date(d.get("expires")), "inspection_frequency_months": t.get("months"),
            "issuer": d.get("issuer") or t.get("issuer") or None, "inspector_name": d.get("inspector") or None, "inspector_accreditation_number": d.get("accreditation") or None,
            "result": d.get("result") or None, "defects_found": d.get("defects") or None, "remedial_actions": d.get("remedial") or None,
            "remedial_status": d.get("remedialStatus") or ("Open" if poor else "Closed"), "energy_rating": str(d["rating"]).upper() if d.get("rating") else None,
            "energy_score": int(d["score"]) if d.get("score") not in ("", None) else None, "state": d.get("state") or None,
            "building_name": b.get("name"), "building_reference": b.get("code") or None, "site_ref": b.get("code") or None, "vendor_name": v.get("name"), "asset_code": a.get("tag") or None}
    if prev and poor and prev.get("result") != d.get("result") and (d.get("remedialStatus") or "Closed") == "Closed":
        cols["remedial_status"] = "Open"
    return catalog.only_changed(cols, d, prev, CERT_USES) | {"status": vocab.cert_status(dte), "days_to_expiry": dte}


def _save_cert(st, actor, d, prev, src, why):
    cols = _cert_cols(st, d, prev)
    if d.get("file"):
        cols["document_id"] = _uuid(d["file"])
    if prev:
        raw = _meta(_raw(st, "compliance_certificates", prev["id"]), work_order_id=d.get("wo") or None)
        _cs(st).update("compliance_certificates", prev["id"], cols | {"raw_metadata": raw})
        cid = prev["id"]
    else:
        r = _cs(st).insert("compliance_certificates", cols | {"organization_id": st.org, "org_id": st.org,
                                                              "raw_metadata": _meta({}, cmms_source=src, work_order_id=d.get("wo") or None)})
        cid = str(r["id"])
    rec = _cert_rec(st, cid)
    _replace(st, "cert", rec)
    if not prev:
        supersede(st, rec)
    _sync_vendor_block(st, rec.get("vendor"))
    return st.get("cert", cid)


def _cert_rec(st: Store, cid: str) -> dict:
    r = st.conn.execute(f"SELECT c.*, d.file_name AS doc_file_name, d.blob_url AS doc_url FROM {db._schema}.compliance_certificates c "
                        f"LEFT JOIN {db._schema}.documents d ON d.document_id = c.document_id WHERE c.id = %s", (cid,)).fetchone()
    return st.cert_rec(r)


def _save_po(st, actor, d, prev, src, why):
    p = st.get("part", d.get("part")) or {}
    qty = int(d.get("quantity") or 1)
    price = float(p.get("unitCost") or 0)
    cols = {"supplier_id": _uuid(d.get("vendor")), "status": vocab.PO_STATUS.get(d.get("status") or "Awaiting approval", "awaiting_approval"),
            "notes": d.get("notes") or None, "subtotal": qty * price, "total_amount": qty * price}
    if prev:
        _cs(st).update("purchase_orders", prev["id"], cols)
        poid = prev["id"]
    else:
        new_id = str(uuid.uuid4())
        poid = str(_cs(st).insert("purchase_orders", cols | {"id": new_id, "organization_id": st.org, "po_code": "PO-" + short(new_id), "created_by": _uuid(actor.user_id)})["id"])
    line = {"part_id": d.get("part"), "quantity": qty, "unit_price": price or None, "total_price": qty * price, "description": p.get("name")}
    if (prev or {}).get("_line"):
        _cs(st).update("purchase_order_line_items", prev["_line"], line)
    else:
        _cs(st).insert("purchase_order_line_items", line | {"purchase_order_id": poid})
    li = st.conn.execute(f"SELECT * FROM {db._schema}.purchase_order_line_items WHERE purchase_order_id = %s LIMIT 1", (poid,)).fetchone()
    rec = _replace(st, "po", st.po_rec(_row(st, "purchase_orders", poid), li))
    _po_queue(st, actor, rec)
    return rec


# A purchase order above the limit waits in Hoistra's approvals queue (approvals_queue_items) under the CMMS's own
# source letter, so Hoistra's compliance, vendor and energy queues (A, B, C) do not list it as one of theirs.
PO_QUEUE = {"source_feature": "M", "item_type": "cmms_purchase_order", "related_entity_type": "purchase_order"}


def _po_item(st: Store, po_id: str) -> dict | None:
    return st.conn.execute(f"SELECT * FROM {db._schema}.approvals_queue_items WHERE related_entity_type = 'purchase_order' AND related_entity_id = %s "
                           "AND source_feature = 'M' AND status = 'pending' ORDER BY created_at DESC LIMIT 1", (po_id,)).fetchone()


def _po_queue(st: Store, actor: Actor, o: dict) -> None:
    """Over the limit and waiting: one pending queue item. No longer over it, or no longer waiting: the item is withdrawn."""
    item = _po_item(st, o["id"])
    if o.get("overLimit") and o["status"] == "Awaiting approval":
        if not item:
            v = st.get("vendor", o.get("vendor")) or {}
            _cs(st).insert("approvals_queue_items", PO_QUEUE | {
                "organization_id": st.org, "related_entity_id": o["id"], "severity": "medium", "status": "pending",
                "summary": f"{o['ref']}: {o['title']}" + (f" from {v['name']}" if v.get("name") else "") + f" costs {o['total']:,.2f}, over the approval limit of {st.po_limit:,.2f}.",
                "payload": {"po": o["id"], "ref": o["ref"], "total": o["total"], "limit": st.po_limit, "requested_by": actor.label, "source": "cmms"}})
    elif item:
        _cs(st).update("approvals_queue_items", item["id"], {"status": "withdrawn", "updated_at": now()})


def _save_team(st, actor, d, prev, src, why):
    cols = {"full_name": d.get("name"), "role": d.get("description") or None}
    if prev:
        _cs(st).update("users", prev["id"], cols)
        tid = prev["id"]
    else:
        new_id = str(uuid.uuid4())
        # A team is a group user: it can be assigned work but can never sign in (no live status, no password).
        tid = str(_cs(st).insert("users", cols | {"id": new_id, "organization_id": st.org, "is_group": True, "status": "group",
                                                  "email": f"team-{new_id}@groups.invalid", "password_hash": "!group-cannot-sign-in"})["id"])
    return _replace(st, "team", st.user_rec(_row(st, "users", tid)))


def _save_person(st, actor, d, prev, src, why):
    if not prev:
        raise Refused("People are Hoistra users. Add them in Hoistra under Users & access, so they get a proper invitation and sign-in.")
    cols = {"full_name": d.get("name"), "phone": d.get("phone") or None, "personnel_code": d.get("code") or None}
    # Role, email and access stay with Hoistra's user management: the CMMS never changes who can sign in or what they can see.
    _cs(st).update("users", prev["id"], cols)
    rec = st.user_rec(_row(st, "users", prev["id"]))
    rec["team"] = prev.get("team", "")
    team = d.get("team") or ""
    if team != prev.get("team", ""):
        team_set(st, actor, prev["id"], team)
        rec["team"] = team
    return _replace(st, "person", rec)


def team_set(st: Store, actor: Actor, person_id: str, team_id: str) -> None:
    if not st.has_group_members:
        raise Refused("Team membership needs the plenum_cafm.user_group_members table, which this database does not have yet. "
                      "See backend/migrations/optional_team_members.sql.")
    for r in st.conn.execute(f"SELECT id FROM {db._schema}.user_group_members WHERE user_id = %s", (person_id,)).fetchall():
        _cs(st).delete("user_group_members", str(r["id"]))
    if team_id:
        _cs(st).insert("user_group_members", {"group_user_id": team_id, "user_id": person_id})
    p = st.get("person", person_id)
    if p:
        p["team"] = team_id


def delete(st: Store, actor: Actor, e: str, id_: str) -> None:
    rec = st.get(e, id_)
    if not rec:
        raise Refused("That record is not on record, or is outside your buildings.")
    if e == "person":
        raise Refused("People are removed in Hoistra under Users & access.")
    refs = refs_to(st, e, id_)
    if refs:
        raise Refused(f"{rec['ref']} cannot be deleted while {len(refs)} record{'s' if len(refs) != 1 else ''} still link to it."
                      + (" Reject it instead." if e == "wo" else " Move or delete those first."), refs)
    table = TABLE_OF[e]
    held = held_elsewhere(st, table, id_, OWN_CHILDREN.get(e, set()), OWN_ROWS.get(e, {}))
    if held:
        raise Refused(f"{rec['ref']} cannot be deleted: Hoistra still has " + ", ".join(f"{n} {t.replace('_', ' ')}" for t, n in held[:4])
                      + (" and more" if len(held) > 4 else "") + " linked to it." + (" Reject it instead." if e == "wo" else ""),
                      [(t, str(n)) for t, n in held])
    cs = _cs(st)
    if e in ("wo", "request"):
        for t in ("work_order_tasks", "work_order_parts", "work_order_comments", "work_order_attachments", "work_order_users", "work_order_history"):
            for r in st.conn.execute(f"SELECT id FROM {db._schema}.{t} WHERE work_order_id = %s", (id_,)).fetchall():
                cs.delete(t, str(r["id"]))
        cs.delete("work_orders", id_)
    elif e == "vendor":
        for r in st.conn.execute(f"SELECT id FROM {db._schema}.vendor_contacts WHERE vendor_id = %s", (id_,)).fetchall():
            cs.delete("vendor_contacts", str(r["id"]))
        if db.has_table(st.conn, "contract_documents"):
            for r in st.conn.execute(f"SELECT id FROM {db._schema}.contract_documents WHERE vendor_id::text = %s AND {OWN_ROWS['vendor']['contract_documents']}", (id_,)).fetchall():
                cs.delete("contract_documents", str(r["id"]))
        cs.delete("vendors", id_)
    elif e == "asset":
        if db.has_table(st.conn, "asset_documents"):
            for r in st.conn.execute(f"SELECT id FROM {db._schema}.asset_documents WHERE asset_id = %s", (id_,)).fetchall():
                cs.delete("asset_documents", str(r["id"]))
        cs.delete("assets", id_)
    elif e == "ppm":
        if db.has_table(st.conn, "schedule_triggers"):
            for r in st.conn.execute(f"SELECT id FROM {db._schema}.schedule_triggers WHERE maintenance_plan_id = %s AND {OWN_ROWS['ppm']['schedule_triggers']}", (id_,)).fetchall():
                cs.delete("schedule_triggers", str(r["id"]))
        cs.delete("maintenance_plans", id_)
    elif e == "po":
        for r in st.conn.execute(f"SELECT id FROM {db._schema}.purchase_order_line_items WHERE purchase_order_id = %s", (id_,)).fetchall():
            cs.delete("purchase_order_line_items", str(r["id"]))
        cs.delete("purchase_orders", id_)
    elif e == "part":
        for r in st.conn.execute(f"SELECT id FROM {db._schema}.bom_group_parts WHERE part_id = %s", (id_,)).fetchall():
            cs.delete("bom_group_parts", str(r["id"]))
        cs.delete("spare_parts", id_)
    else:
        table = {"building": "buildings", "meter": "energy_meters", "cert": "compliance_certificates", "team": "users"}[e]
        cs.delete(table, id_)
    st.list(e).remove(rec)
    st.idx[e].pop(id_, None)


TABLE_OF = {"building": "buildings", "asset": "assets", "part": "spare_parts", "meter": "energy_meters", "ppm": "maintenance_plans", "wo": "work_orders",
            "request": "work_orders", "vendor": "vendors", "cert": "compliance_certificates", "po": "purchase_orders", "team": "users", "person": "users"}
# Child rows the CMMS deletes itself (and records for Undo) when it deletes the parent.
OWN_CHILDREN = {"wo": {"work_order_tasks", "work_order_parts", "work_order_comments", "work_order_attachments", "work_order_users", "work_order_history"},
                "request": {"work_order_tasks", "work_order_parts", "work_order_comments", "work_order_attachments", "work_order_users", "work_order_history"},
                "vendor": {"vendor_contacts"}, "po": {"purchase_order_line_items"}, "part": {"bom_group_parts"},
                "asset": {"asset_documents"}}
# Child rows of which the CMMS owns only some: those matching the condition are deleted with the parent, any others still refuse the delete.
# A PPM's end date (schedule_triggers cmms_ends_on) goes with the PPM; a vendor document the CMMS linked goes with the vendor.
# A vendor's contracts (vendor_contracts, which Hoistra's contract pages use) are not deleted: a vendor with contracts is refused.
OWN_ROWS = {"ppm": {"schedule_triggers": f"trigger_type = '{vocab.PPM_ENDS_TRIGGER}'"},
            "vendor": {"contract_documents": "relationship = 'vendor_document'"}}
# Links that have no foreign key in the UDR but are still links.
SOFT_REFS = {"vendors": [("work_orders", "vendor_id"), ("assets", "vendor_id"), ("maintenance_plans", "vendor_id"), ("compliance_certificates", "vendor_id"),
                         ("contract_documents", "vendor_id")],
             "assets": [("energy_meters", "asset_id"), ("meter_readings", "asset_id"), ("compliance_certificates", "asset_id")],
             "buildings": [("assets", "building_id"), ("work_orders", "building_id"), ("energy_meters", "building_id"), ("compliance_certificates", "building_id"),
                           ("maintenance_plans", "building_id"), ("spaces", "building_id")],
             "energy_meters": [("meter_readings", "meter_id")], "users": [("work_order_users", "user_id"), ("technicians", "user_id")]}


def held_elsewhere(st: Store, table: str, id_: str, own: set[str], own_rows: dict[str, str] | None = None) -> list[tuple[str, int]]:
    """Every row anywhere in the UDR that still points at this one, found from the database's own foreign keys plus the
    known links without one. Deleting would cascade into, or orphan, records the CMMS does not show, so it is refused."""
    own_rows = own_rows or {}
    fks = st.conn.execute(
        "SELECT c.conrelid::regclass::text AS child, a.attname AS col FROM pg_constraint c "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) "
        "WHERE c.contype = 'f' AND c.confrelid = %s::regclass", (f"{db._schema}.{table}",)).fetchall()
    pairs = {(r["child"].split(".")[-1], r["col"]) for r in fks} | set(SOFT_REFS.get(table, []))
    out = []
    for child, col in sorted(pairs):
        if child in own or (child == table and col in ("id",)) or not db.has_table(st.conn, child):
            continue
        n = st.conn.execute(f'SELECT count(*) AS n FROM {db._schema}."{child}" WHERE "{col}"::text = %s' + (f' AND "{db.pk_of(child) if child in db.TABLES else "id"}"::text <> %s' if child == table else "")
                            + (f" AND NOT ({own_rows[child]})" if child in own_rows else ""),
                            (id_, id_) if child == table else (id_,)).fetchone()["n"]
        if n:
            out.append((child, int(n)))
    return out


# ====================================================================== the rules that link modules
def _comment(st: Store, actor: Actor, wid: str, text: str) -> None:
    _cs(st).insert("work_order_comments", {"work_order_id": wid, "user_id": _uuid(actor.user_id), "comment": text})
    w = st.get("wo", wid)
    if w is not None:
        w.setdefault("updates", []).append({"who": actor.user_id or actor.label, "d": st.today.isoformat(), "t": text, "files": []})


def _history(st: Store, actor: Actor, wid: str, old: str | None, new: str | None, notes: str) -> None:
    _cs(st).insert("work_order_history", {"work_order_id": wid, "old_status": old, "new_status": new, "changed_by": _uuid(actor.user_id), "notes": notes})


def add_tasks(st: Store, wid: str, titles: list[str]) -> None:
    w = st.get("wo", wid)
    start = len(w.get("tasks", [])) if w else 0
    for i, t in enumerate(titles):
        r = _cs(st).insert("work_order_tasks", {"work_order_id": wid, "title": t[:255], "sort_order": start + i, "status": "pending"})
        if w is not None:
            w.setdefault("tasks", []).append({"t": t, "done": False, "_id": str(r["id"])})


def raise_wo(st: Store, actor: Actor, data: dict, source: dict | None, usual: Any) -> dict:
    """A work order raised by a rule: usual vendor unless it is blocked, its PPM's SOP or else the asset's checklist, a note when the vendor was swapped."""
    vendor, swapped = pick_vendor(st, usual)
    d = {"priority": "Medium", "due": (st.today + timedelta(days=7)).isoformat(), "maintType": "Reactive"} | data | {"vendor": vendor}
    w = save(st, actor, "wo", d, source=source, skip_validation=True)
    if swapped:
        _comment(st, actor, w["id"], f"{st.get('vendor', swapped)['name']} is blocked, so "
                 + (f"{st.get('vendor', vendor)['name']} was chosen." if vendor else "no vendor is set yet."))
    if not w.get("tasks"):
        _first_tasks(st, w)
    return w


def _first_tasks(st: Store, w: dict) -> None:
    """A new work order's first tasks: the SOP its PPM carries (maintenance_plans.task_group_id), else the asset's checklist."""
    from . import sops  # sops imports this module
    if w.get("ppm") and sops.start_wo_with_plan_sop(st, w["id"], w["ppm"]):
        _reload_wo(st, w["id"])
    else:
        add_tasks(st, w["id"], suggested_tasks(st, w.get("asset")))


def approve_request(st: Store, actor: Actor, req_id: str, pick: dict) -> dict:
    """Request → work order, assigned to the vendor the approver picked, linked both ways."""
    r = st.get("request", req_id)
    if not r:
        raise Refused("That request is not on record.")
    if r["decision"] == "Approved":
        w = next((w for w in st.list("wo") if w.get("request") == r["id"]), None)
        return {"wo": w, "existed": True}
    if r["decision"] == "Rejected":
        raise Refused(f"{r['ref']} was rejected, so it cannot be approved.")
    vendor = pick.get("vendor") or ""
    why = (pick.get("why") or "").strip()
    errs = {}
    if not vendor:
        errs["vendor"] = "Choose the vendor who will do the work."
    elif not st.get("vendor", vendor):
        errs["vendor"] = "That vendor is not on record."
    elif blocked(st, vendor) and not why:
        errs["vendor"] = st.get("vendor", vendor)["name"] + " is blocked. Choose another vendor, or say why it is needed."
    if pick.get("due") and not _date(pick["due"]):
        errs["due"] = "SLA due is not a date."
    if errs:
        raise ValidationError(errs)
    a = st.get("asset", r.get("asset")) or {}
    w = save(st, actor, "wo", {"requester": r.get("raisedBy") or "", "kind": "Repair", "title": r["title"], "building": r.get("building") or a.get("building") or "", "asset": r.get("asset") or "",
                               "request": r["id"], "priority": pick.get("priority") or r.get("priority") or "Medium",
                               "due": pick.get("due") or (st.today + timedelta(days=3)).isoformat(), "maintType": "Reactive",
                               "assignee": pick.get("assignee") or "", "team": pick.get("team") or "", "vendor": vendor},
             source={"k": "form", "label": "Approved from " + r["ref"]}, why=why, skip_validation=True, start_status="Approved")
    add_tasks(st, w["id"], suggested_tasks(st, w.get("asset")))
    _history(st, actor, w["id"], None, "open", f"Approved from {r['ref']} and assigned to {st.get('vendor', vendor)['name']}.")
    _cs(st).update("work_orders", r["id"], {"status": vocab.REQUEST_WRITE["Approved"], "approved_at": now(), "solution": "Converted to " + w["ref"]})
    r["decision"], r["wo"] = "Approved", w["id"]
    return {"wo": w}


def reject_request(st: Store, actor: Actor, req_id: str, why: str) -> dict:
    r = st.get("request", req_id)
    if not r:
        raise Refused("That request is not on record.")
    why = (why or "").strip()
    if not why:
        raise ValidationError({"why": "Say why, so the person who raised it knows."})
    if r["decision"] == "Approved":
        raise Refused("This request already has a work order. Reject that work order instead.")
    t = now()
    _cs(st).update("work_orders", r["id"], {"status": vocab.REQUEST_WRITE["Rejected"], "solution": why, "closed_at": t})
    r["decision"], r["why"], r["status"], r["closed"] = "Rejected", why, "Closed", iso_dt(t)
    return {"request": r}


def _close_ticket(st: Store, w: dict) -> None:
    """A ticket closes when the work order made from it is completed or rejected."""
    r = st.get("request", w.get("request"))
    if r is not None and not r.get("closed"):
        t = now()
        _cs(st).update("work_orders", r["id"], {"closed_at": t})
        r["closed"], r["status"] = iso_dt(t), "Closed"


def _reopen_ticket(st: Store, w: dict) -> None:
    """Reopening the work order opens its (approved) ticket again."""
    r = st.get("request", w.get("request"))
    if r is not None and r.get("decision") == "Approved" and r.get("closed"):
        _cs(st).update("work_orders", r["id"], {"closed_at": None})
        r["closed"], r["status"] = "", "Open"


def raise_from_ppm(st: Store, actor: Actor, ppm_id: str, source: dict | None = None) -> dict:
    p = st.get("ppm", ppm_id)
    if not p:
        raise Refused("That planned task is not on record.")
    ppm_not_ended(st, p)
    open_ = ppm_wo(st, p)
    if open_:
        return {"wo": open_, "existed": True}
    w = raise_wo(st, actor, {"title": p["title"], "asset": p["asset"], "ppm": p["id"], "priority": "High" if p.get("statutory") == "Yes" else "Medium",
                             "due": p.get("nextDue") or st.today.isoformat(), "maintType": "Statutory" if p.get("statutory") == "Yes" else "Planned"},
                 source or {"k": "form", "label": "Raised from " + p["ref"]}, p.get("vendor"))
    return {"wo": w}


def ppm_not_ended(st: Store, p: dict) -> None:
    """A PPM with an end date in the past raises no more work orders."""
    ends = _date(p.get("endsOn"))
    if ends and st.today > ends:
        raise Refused(f"This PPM ended on {ends.isoformat()}, so it raises no more work orders.")


def raise_from_meter(st: Store, actor: Actor, meter_id: str, source: dict | None = None) -> dict:
    m = st.get("meter", meter_id)
    if not m:
        raise Refused("That meter is not on record.")
    open_ = meter_wo(st, m)
    if open_:
        return {"wo": open_, "existed": True}
    a = st.get("asset", m.get("asset")) or {}
    w = raise_wo(st, actor, {"title": f"Investigate high {m.get('utility', 'energy').lower()} use" + (f" on {a.get('tag') or a.get('name')}" if a else ""),
                             "asset": m.get("asset") or "", "building": m.get("building") or a.get("building") or "", "meter": m["id"],
                             "priority": "High", "due": (st.today + timedelta(days=3)).isoformat()},
                 source or {"k": "form", "label": "Raised from " + m["ref"]}, a.get("vendor"))
    reads = m.get("readings") or []
    b = meter_base(m)
    if reads:
        _comment(st, actor, w["id"], f"{m['name']} last read {reads[-1]:,.0f} {m.get('unit', '')}" + (f", normal is about {b:,.0f} {m.get('unit', '')}." if b else "."))
    return {"wo": w}


def add_reading(st: Store, actor: Actor, meter_id: str, value: Any) -> dict:
    m = st.get("meter", meter_id)
    if not m:
        raise Refused("That meter is not on record.")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValidationError({"v": "Enter a reading of 0 or more."})
    if v < 0:
        raise ValidationError({"v": "Enter a reading of 0 or more."})
    alert = meter_alert(m)
    typed, read_in = v, m.get("readIn") or "kWh"
    if m.get("utility") == "Gas" and read_in == "m³":  # Hoistra's readings are energy: cubic metres of gas are turned into kWh its own way
        v = round(v * catalog.GAS_KWH_PER_M3, 2)
    _cs(st).insert("meter_readings", {"organization_id": st.org, "meter_id": m["id"], "asset_id": _uuid(m.get("asset")), "reading_at": now(), "meter_type": (m.get("utility") or "").lower() or None,
                                      "period_minutes": 30, "consumption_kwh": v, "source": "manual", "unit": read_in, "value": str(typed), "meter_ref": m.get("ref"),
                                      "building_id": m.get("building") or None, "date": st.today, "data_provenance": "cmms"})
    m.setdefault("readings", []).append(v)
    m.setdefault("readAt", []).append(st.today.isoformat())
    if alert is not None and v > alert:
        return {"reading": v, **raise_from_meter(st, actor, m["id"], {"k": "form", "label": "Alert level on " + m["ref"]})}
    return {"reading": v}


def renew_cert(st: Store, actor: Actor, cert_id: str, source: dict | None = None) -> dict:
    c = st.get("cert", cert_id)
    if not c:
        raise Refused("That certificate is not on record.")
    open_ = next((w for w in st.list("wo") if w.get("cert") == c["id"] and wo_active(w)), None)
    if open_:
        return {"wo": open_, "existed": True}
    if c.get("holder") == "Vendor":
        raise Refused("A vendor's own certificate is renewed by recording the new one, not by a work order.")
    a = st.get("asset", c.get("asset")) or {}
    d = days(st, c.get("expires"))
    w = raise_wo(st, actor, {"title": f"Renew {c['type']}" + (f" for {a.get('tag') or a.get('name')}" if a else ""), "asset": c.get("asset") or "",
                             "building": c.get("building") or a.get("building") or "", "cert": c["id"],
                             "priority": "High" if d is not None and d < 0 else "Medium",
                             "due": (st.today + timedelta(days=3)).isoformat() if d is None or d < 0 else c["expires"], "maintType": "Statutory"},
                 source or {"k": "form", "label": "Renewal of " + c["ref"]}, c.get("vendor"))
    return {"wo": w}


def supersede(st: Store, c: dict) -> dict | None:
    """A newer certificate of the same type for the same building/asset or vendor replaces the older one."""
    if not c.get("type"):
        return None
    for x in live_certs(st):
        if x["id"] == c["id"] or x.get("type") != c.get("type") or x.get("holder") != c.get("holder"):
            continue
        same = x.get("vendor") == c.get("vendor") if c.get("holder") == "Vendor" else (x.get("building") == c.get("building") and (x.get("asset") or "") == (c.get("asset") or ""))
        if same and str(x.get("expires") or "") < str(c.get("expires") or ""):
            raw = _meta(_raw(st, "compliance_certificates", x["id"]), superseded_by=c["id"], superseded_duplicate=True)
            _cs(st).update("compliance_certificates", x["id"], {"raw_metadata": raw, "status": "Superseded"})
            x["superseded"] = c["id"]
            return x
    return None


def record_renewal(st: Store, actor: Actor, cert_id: str, f: dict) -> dict:
    c = st.get("cert", cert_id)
    if not c:
        raise Refused("That certificate is not on record.")
    errs = {}
    cert_no = (f.get("certNo") or "").strip()
    issued = _date(f.get("issued")) or st.today
    expires = _date(f.get("expires"))
    if not cert_no:
        errs["certNo"] = "Enter the number printed on the new certificate."
    if not expires:
        errs["expires"] = "Enter the expiry date."
    elif expires <= issued:
        errs["expires"] = "The expiry date must be after the issue date."
    elif c.get("expires") and expires <= _date(c["expires"]):
        errs["expires"] = f"This must expire later than the certificate it replaces ({c['expires']})."
    if errs:
        raise ValidationError(errs)
    was_blocked = c.get("holder") == "Vendor" and blocked(st, c.get("vendor"))
    n = save(st, actor, "cert", {"type": c["type"], "holder": c["holder"], "vendor": c.get("vendor") or "", "building": c.get("building") or "",
                                 "asset": c.get("asset") or "", "certNo": cert_no, "issued": issued.isoformat(), "expires": expires.isoformat(),
                                 "file": f.get("file") or ""}, source={"k": "form", "label": "Renewal of " + c["ref"]}, skip_validation=True)
    if not c.get("superseded"):
        raw = _meta(_raw(st, "compliance_certificates", c["id"]), superseded_by=n["id"], superseded_duplicate=True)
        _cs(st).update("compliance_certificates", c["id"], {"raw_metadata": raw, "status": "Superseded"})
        c["superseded"] = n["id"]
    _sync_vendor_block(st, c.get("vendor"))
    return {"cert": n, "replaced": c["id"], "approvedAgain": was_blocked and not blocked(st, c.get("vendor"))}


def _wo(st: Store, wo_id: str) -> dict:
    w = st.get("wo", wo_id)
    if not w:
        raise Refused("That work order is not on record.")
    return w


def _cannot(w: dict, verb: str) -> Refused:
    return Refused(f"{w['ref']} is {w['status'].lower()}, so it cannot be {verb}.")


def _attach(st: Store, actor: Actor, wid: str, document_id: str, doc_type: str, title: str | None) -> None:
    """A file on a work order: a work_order_attachments row, and the document marked with what it is.
    uploaded_at is the clock, not the transaction start, so files added in one change keep the order they were given in."""
    at = st.conn.execute("SELECT clock_timestamp()::timestamp AS t").fetchone()["t"]
    _cs(st).insert("work_order_attachments", {"work_order_id": wid, "file_url": f"/api/files/{document_id}", "uploaded_by": _uuid(actor.user_id),
                                              "document_id": document_id, "uploaded_at": at})
    _cs(st).update("documents", document_id, {"doc_type": doc_type} | ({"title": title} if title is not None else {}))


def _proof(st: Store, proof: Any) -> tuple[list[tuple[dict, str, str, str]], str]:
    """The files that prove a job was done. Returns (files, error)."""
    if not isinstance(proof, list) or not proof:
        return [], "Add proof of the work before completing it: an inspection report, a photo or another document, and who reviewed it."
    out = []
    for i, x in enumerate(proof, 1):
        name = f"Proof {i}" if len(proof) > 1 else "The proof"
        if not isinstance(x, dict):
            return [], f"{name} is not readable. Add the file again."
        kind, who = x.get("kind"), x.get("reviewedBy")
        if kind not in vocab.PROOF_KINDS:
            return [], f"{name}: choose what it is, an inspection report, a photo or another document."
        if who not in vocab.PROOF_REVIEWERS:
            return [], f"{name}: say who reviewed it, the vendor or the facility manager."
        try:
            doc = find_doc(st, x.get("document_id"))
        except ValidationError:
            return [], f"{name}: upload the file first."
        out.append((doc, kind, who, str(x.get("description") or "").strip()))
    return out, ""


def complete_wo(st: Store, actor: Actor, wo_id: str, f: dict) -> dict:
    w = _wo(st, wo_id)
    if w["status"] not in ("Approved", "In progress"):
        raise Refused(f"{w['ref']} is {w['status'].lower()}, so it cannot be completed." + (" Approve it first." if w["status"] == "Awaiting approval" else ""))
    t = cert_due(st, w)
    errs = {}
    cert_no = (f.get("certNo") or "").strip()
    expires = _date(f.get("expires"))
    if t and not cert_no:
        errs["certNo"] = "Enter the number printed on the new certificate."
    if t and (not expires or expires <= st.today):
        errs["expires"] = "The new certificate must expire after today."
    hours = f.get("hours")
    if hours not in (None, ""):
        try:
            hours = float(hours)
            if hours < 0:
                raise ValueError
        except (TypeError, ValueError):
            errs["hours"] = "Hours must be a number of 0 or more."
    proof, perr = _proof(st, f.get("proof"))
    if perr:
        errs["proof"] = perr
    if errs:
        raise ValidationError(errs)
    old = vocab.WO_STATUS[w["status"]]
    _cs(st).update("work_orders", w["id"], {"status": "completed", "completed_at": now(), "closed_at": now(), "completion_notes": (f.get("note") or "").strip() or None}
                   # Hoistra scores a vendor on when they attended and whether one visit was enough. Never guessed: first_fix stays empty unless answered.
                   | ({"attended_at": now()} if not w.get("started") else {}) | ({"first_fix": f["firstFix"] == "Yes", "recall": f["firstFix"] == "No"} if f.get("firstFix") in ("Yes", "No") else {}))
    _history(st, actor, w["id"], old, "completed", "Completed in the CMMS." + (" " + f["note"].strip() if f.get("note") else ""))
    for doc, kind, who, desc in proof:
        _attach(st, actor, w["id"], doc["document_id"], "completion:" + kind, f"{desc or vocab.PROOF_KINDS[kind]} — reviewed by {who}")
    if hours:
        log_time(st, actor, w["id"], hours)
    if f.get("note"):
        _comment(st, actor, w["id"], "Completed. " + f["note"].strip())
    _close_ticket(st, w)
    p = st.get("ppm", w.get("ppm"))
    if p:
        nd = add_period(_date(p.get("nextDue")) or st.today, p.get("frequency") or "Annual")  # always one period on
        while nd <= st.today:
            nd = add_period(nd, p.get("frequency") or "Annual")
        _visit_done(st, p, w, p.get("nextDue") or "")
        _cs(st).update("maintenance_plans", p["id"], {"next_due_date": nd})
        p["nextDue"] = nd.isoformat()
        if not (p.get("endsOn") and nd > _date(p["endsOn"])):
            _plan_visit(st, p)
    new_cert = None
    if t and cert_no:
        old_c = st.get("cert", w.get("cert"))
        new_cert = save(st, actor, "cert", {"type": t, "holder": "Building", "building": (old_c or {}).get("building") or w.get("building") or "",
                                            "asset": w.get("asset") or "", "vendor": w.get("vendor") or "", "certNo": cert_no,
                                            "issued": st.today.isoformat(), "expires": expires.isoformat(), "wo": w["id"], "file": f.get("file") or ""},
                        source={"k": "form", "label": "Completed " + w["ref"]}, skip_validation=True)
        if old_c and not old_c.get("superseded"):
            raw = _meta(_raw(st, "compliance_certificates", old_c["id"]), superseded_by=new_cert["id"], superseded_duplicate=True)
            _cs(st).update("compliance_certificates", old_c["id"], {"raw_metadata": raw, "status": "Superseded"})
            old_c["superseded"] = new_cert["id"]
    return {"wo": _reload_wo(st, w["id"]), "cert": new_cert, "ppm": p}


def approve_wo(st: Store, actor: Actor, wo_id: str, why: str = "") -> dict:
    """An administrator approves a work order that waits: it needs someone to do it, and a reason when that vendor is blocked."""
    w = _wo(st, wo_id)
    if w["status"] != "Awaiting approval":
        raise _cannot(w, "approved")
    if not (w.get("vendor") or w.get("assignee") or w.get("team")):
        raise ValidationError({"vendor": "Assign a vendor, a technician or a team before approving."})
    why = (why or "").strip()
    cols: dict[str, Any] = {"status": vocab.WO_STATUS["Approved"], "approved_at": now()}
    v = st.get("vendor", w.get("vendor"))
    override = bool(v) and blocked(st, v["id"]) and not overridden(w)
    if override:
        if not why:
            raise ValidationError({"vendor": v["name"] + " is blocked. Choose another vendor, or say why it is needed."})
        cols |= {"approval_type": "blocked_vendor_override", "special_requirements": why}
    _cs(st).update("work_orders", w["id"], cols)
    if override:
        _comment(st, actor, w["id"], f"Blocked vendor {v['name']} used anyway: {why}")
    _history(st, actor, w["id"], vocab.WO_STATUS[w["status"]], cols["status"], "Approved." + (f" {why}" if why else ""))
    return {"wo": _reload_wo(st, w["id"])}


def reject_wo(st: Store, actor: Actor, wo_id: str, why: str) -> dict:
    """An administrator rejects a work order that waits or is approved: cancelled, approval_type 'rejected', the reason in solution."""
    w = _wo(st, wo_id)
    if w["status"] not in ("Awaiting approval", "Approved"):
        raise _cannot(w, "rejected")
    why = (why or "").strip()
    if not why:
        raise ValidationError({"why": "Say why it is rejected, so the people on it know."})
    _cs(st).update("work_orders", w["id"], {"status": vocab.WO_STATUS["Rejected"], "approval_type": vocab.WO_REJECTED_APPROVAL, "solution": why})
    _history(st, actor, w["id"], vocab.WO_STATUS[w["status"]], vocab.WO_STATUS["Rejected"], f"Rejected: {why}")
    _close_ticket(st, w)
    return {"wo": _reload_wo(st, w["id"])}


def start_wo(st: Store, actor: Actor, wo_id: str) -> dict:
    w = _wo(st, wo_id)
    if w["status"] != "Approved":
        raise _cannot(w, "started") if w["status"] != "Awaiting approval" else Refused(f"{w['ref']} is awaiting approval, so it cannot be started yet. Approve it first.")
    _cs(st).update("work_orders", w["id"], {"status": vocab.WO_STATUS["In progress"], "attended_at": now()})
    _history(st, actor, w["id"], vocab.WO_STATUS["Approved"], vocab.WO_STATUS["In progress"], "Work started.")
    return {"wo": _reload_wo(st, w["id"])}


def reopen_wo(st: Store, actor: Actor, wo_id: str) -> dict:
    """An administrator reopens a completed or rejected work order: it waits for approval again."""
    w = _wo(st, wo_id)
    if w["status"] not in ("Completed", "Rejected"):
        raise Refused(f"{w['ref']} is {w['status'].lower()}, so there is nothing to reopen.")
    cols: dict[str, Any] = {"status": vocab.WO_STATUS["Awaiting approval"], "completed_at": None, "closed_at": None}
    if w["status"] == "Rejected":
        cols |= {"solution": None}
        if (_row(st, "work_orders", w["id"]).get("approval_type") or "") == vocab.WO_REJECTED_APPROVAL:
            cols["approval_type"] = None
    _cs(st).update("work_orders", w["id"], cols)
    _history(st, actor, w["id"], vocab.WO_STATUS[w["status"]], cols["status"], "Reopened.")
    _reopen_ticket(st, w)
    return {"wo": _reload_wo(st, w["id"])}


def wo_edit_guard(st: Store, wo_id: str, data: dict) -> None:
    """The work order form saves until the order is completed or rejected. Once approved, who does the work changes through
    Reassign, which keeps the change in the order's history. The status is never a form field."""
    w = st.get("wo", wo_id)
    if not w:
        return
    st_ = w["status"]
    if st_ in ("Completed", "Rejected"):
        raise Refused(f"{w['ref']} is {st_.lower()}, so it can no longer be edited. Reopen it first.")
    if st_ != "Awaiting approval":
        moved = [k for k in ("vendor", "assignee", "team") if k in (data or {}) and (data[k] or "") != (w.get(k) or "")]
        if moved:
            raise ValidationError({moved[0]: f"{w['ref']} is {st_.lower()}. Change who does the work with Reassign, so the change is kept in its history."})
    if (data or {}).get("status") not in (None, "", st_):
        raise ValidationError({"status": "The status changes through Approve, Reject, Start, Complete and Reopen, not the form."})


def assign_wo(st: Store, actor: Actor, wo_id: str, vendor: str | None, assignee: str | None, team: str | None, why: str = "") -> dict:
    w = _wo(st, wo_id)
    if not wo_active(w):
        raise Refused(f"{w['ref']} is {w['status'].lower()}, so it cannot be reassigned." + (" Reopen it first." if w["status"] in ("Completed", "Rejected") else ""))
    d = {k: v for k, v in {"vendor": vendor, "assignee": assignee, "team": team}.items() if v is not None}
    rec = save(st, actor, "wo", dict(w) | d, id_=w["id"], why=why)
    if vendor is not None and vendor != w.get("vendor"):
        _history(st, actor, w["id"], None, None, ("Vendor set to " if not w.get("vendor") else f"Vendor {(st.get('vendor', w['vendor']) or {}).get('name', '')} → ")
                 + ((st.get("vendor", vendor) or {}).get("name", "none")) + (f". Why: {why}" if why else "."))
    return {"wo": rec}


def send_wo(st: Store, actor: Actor, wo_id: str) -> dict:
    w = st.get("wo", wo_id)
    v = st.get("vendor", (w or {}).get("vendor"))
    if not w or not v:
        raise Refused("Assign a vendor first.")
    if wo_blocked(st, w):
        raise Refused(f"{v['name']} is blocked, so the job sheet is not sent.")
    _history(st, actor, w["id"], None, None, f"Job sheet sent to {v['name']}.")
    w["sent"] = st.today.isoformat()
    return {"wo": w}


def task_toggle(st: Store, actor: Actor, wo_id: str, index: int, done: bool) -> dict:
    w = st.get("wo", wo_id)
    if not w or index < 0 or index >= len(w.get("tasks", [])):
        raise Refused("That task is not on record.")
    t = w["tasks"][index]
    _cs(st).update("work_order_tasks", t["_id"], {"status": "completed" if done else "pending", "completed_at": now() if done else None,
                                                   "completed_by": _uuid(actor.user_id) if done else None})
    t["done"] = done
    return {"wo": w}


def issue_part(st: Store, actor: Actor, wo_id: str, part_id: str, qty: Any) -> dict:
    """Add a part to a work order. If it is in stock it is issued at once; otherwise the order waits for it."""
    w = st.get("wo", wo_id)
    p = st.get("part", part_id)
    if not w or not p:
        raise Refused("That work order or part is not on record.")
    try:
        q = max(1, int(float(qty or 1)))
    except (TypeError, ValueError):
        raise ValidationError({"qty": "Enter a quantity of 1 or more."})
    row = next((x for x in w.get("parts", []) if x["part"] == part_id and not x["used"]), None)
    in_stock = float(p.get("quantity") or 0) >= q
    if row is None:
        r = _cs(st).insert("work_order_parts", {"work_order_id": w["id"], "part_id": part_id, "asset_id": _uuid(w.get("asset")), "quantity_used": q,
                                                "unit_cost": p.get("unitCost") or None, "fitted_at": st.today if in_stock else None})
        row = {"part": part_id, "qty": q, "used": False, "_id": str(r["id"])}
        w.setdefault("parts", []).append(row)
    if in_stock:
        _cs(st).update("spare_parts", p["id"], {"stock_quantity": int(float(p["quantity"]) - q)})
        _cs(st).update("work_order_parts", row["_id"], {"fitted_at": st.today, "quantity_used": q})
        _cs(st).insert("inventory_transactions", {"part_id": p["id"], "transaction_type": "issue", "quantity": q, "unit_cost": p.get("unitCost") or None,
                                                  "total_cost": q * float(p.get("unitCost") or 0), "reference_type": "work_order", "reference_id": w["id"],
                                                  "notes": f"Issued to {w['ref']}"})
        p["quantity"] = float(p["quantity"]) - q
        row["used"] = True
    return {"wo": w, "issued": in_stock}


def log_time(st: Store, actor: Actor, wo_id: str, hours: Any) -> dict:
    w = st.get("wo", wo_id)
    if not w:
        raise Refused("That work order is not on record.")
    h = float(hours)
    if h <= 0 or h > 24 * 14:
        raise ValidationError({"h": "Enter the hours worked, more than 0."})
    who = w.get("assignee") or actor.user_id
    if not _uuid(who):
        raise Refused("Time is logged against a person; sign in as a Hoistra user or assign a technician.")
    # one work_order_users row per person per work order (uq_wo_user): logged time adds to it
    row = st.conn.execute(f"SELECT id, hours_spent FROM {db._schema}.work_order_users WHERE work_order_id = %s AND user_id = %s", (w["id"], who)).fetchone()
    if row:
        _cs(st).update("work_order_users", str(row["id"]), {"hours_spent": float(row["hours_spent"] or 0) + h})
    else:
        _cs(st).insert("work_order_users", {"work_order_id": w["id"], "user_id": who, "hours_spent": h})
    total = sum(t["h"] for t in w.get("time", [])) + h
    _cs(st).update("work_orders", w["id"], {"actual_hours": total, "labour_hours": total})
    w.setdefault("time", []).append({"who": (st.get("person", who) or {}).get("name", actor.label), "h": h, "d": st.today.isoformat()})
    return {"wo": w}


def add_update(st: Store, actor: Actor, wo_id: str, text: str, attachments: Any = None) -> dict:
    """An update is a work_order_comments row. Each file on it is a work_order_attachments row (documents.doc_type 'update'),
    named in the comment on its own line as [attachment:<document_id>]."""
    text = (text or "").strip()
    atts = attachments if isinstance(attachments, list) else ([] if attachments in (None, "") else None)
    if atts is None:
        raise ValidationError({"t": "Attachments must be a list of uploaded files."})
    if not text and not atts:
        raise ValidationError({"t": "Write the update or attach a file first."})
    w = _wo(st, wo_id)
    docs = []
    for i, a in enumerate(atts, 1):
        try:
            docs.append(find_doc(st, a.get("document_id") if isinstance(a, dict) else a))
        except ValidationError:
            raise ValidationError({"t": (f"File {i}" if len(atts) > 1 else "The file") + " is not on record. Upload it first."})
    body = "\n".join(([text] if text else []) + [f"[attachment:{d['document_id']}]" for d in docs])
    _cs(st).insert("work_order_comments", {"work_order_id": w["id"], "user_id": _uuid(actor.user_id), "comment": body})
    for d in docs:
        _attach(st, actor, w["id"], d["document_id"], "update", None)
    return {"wo": _reload_wo(st, w["id"])}


def add_task(st: Store, actor: Actor, wo_id: str, title: str) -> dict:
    title = (title or "").strip()
    if not title:
        raise ValidationError({"t": "Write the task first."})
    if not st.get("wo", wo_id):
        raise Refused("That work order is not on record.")
    add_tasks(st, wo_id, [title])
    return {"wo": st.get("wo", wo_id)}


def use_checklist(st: Store, actor: Actor, wo_id: str) -> dict:
    w = st.get("wo", wo_id)
    if not w:
        raise Refused("That work order is not on record.")
    if not w.get("tasks"):
        _first_tasks(st, w)
    return {"wo": w}


def attach_wo_file(st: Store, actor: Actor, wo_id: str, document_id: Any, kind: Any, description: Any = "") -> dict:
    """A paper the job needs (site or police clearance, vendor prequalification, permit, other): documents.doc_type 'wo:<kind>'."""
    w = _wo(st, wo_id)
    if kind not in vocab.WO_FILE_KINDS:
        raise ValidationError({"kind": "Choose what the file is: site clearance, police clearance, vendor prequalification, permit or other."})
    doc = find_doc(st, document_id)
    _attach(st, actor, w["id"], doc["document_id"], "wo:" + kind, str(description or "").strip() or vocab.WO_FILE_KINDS[kind])
    return {"wo": _reload_wo(st, w["id"])}


def attach_asset_doc(st: Store, actor: Actor, asset_id: str, b: dict) -> dict:
    """A document on an asset (asset_documents). A certificate with an expiry is also filed in Compliance through the certificate
    rules (supersede, vendor block); a warranty document's expiry becomes the asset's warranty expiry."""
    a = st.get("asset", asset_id)
    if not a:
        raise Refused("That asset is not on record, or is outside your buildings.")
    kind = b.get("kind")
    errs: dict[str, str] = {}
    if kind not in vocab.ASSET_DOC_KINDS:
        errs["kind"] = "Choose what the document is: " + ", ".join(vocab.ASSET_DOC_KINDS) + "."
    desc = str(b.get("description") or "").strip()  # the note on the document
    if len(desc) > 500:
        errs["description"] = "Keep the note to 500 characters."
    expires = _date(b.get("expires"))
    if b.get("expires") not in (None, "") and not expires:
        errs["expires"] = "Expiry date is not a date."
    cert_type = str(b.get("certType") or "").strip()
    if kind == "Certificate" and expires and not cert_type and st.types.get(desc):
        cert_type = desc  # described by its name
    if cert_type and not st.types.get(cert_type):
        errs["certType"] = "Choose one of the certificate types listed."
    elif kind == "Certificate" and expires and not cert_type:
        errs["certType"] = "Choose the certificate type, so it is filed in Compliance and counts in Hoistra."
    try:
        doc = find_doc(st, b.get("document_id"))
    except ValidationError as err:
        errs |= err.errors
    if errs:
        raise ValidationError(errs)
    did = doc["document_id"]
    _cs(st).insert("asset_documents", {"asset_id": a["id"], "file_url": f"/api/files/{did}", "document_type": kind, "uploaded_by": _uuid(actor.user_id),
                                       "document_id": did, "organization_id": st.org})
    # Filed on the asset's building too, so it lists with that building's documents here and in Hoistra.
    _cs(st).update("documents", did, {"title": desc or kind, "doc_type": "asset:" + kind} | ({"building_id": a["building"]} if a.get("building") else {}))
    cert = None
    if kind == "Certificate" and expires:
        cert = save(st, actor, "cert", {"type": (cert_type or desc or "Asset certificate")[:80], "holder": "Building", "building": a.get("building") or "",
                                        "asset": a["id"], "expires": expires.isoformat(), "file": did},
                    source={"k": "form", "label": "Document on " + a["ref"]})
    if kind == "Warranty document" and expires:
        _cs(st).update("assets", a["id"], {"warranty_expiry": expires})
        a["warranty"] = expires.isoformat()
    st.fill_asset_docs([a["id"]])
    return {"asset": a, "cert": cert}


def _money(v: Any) -> tuple[float | None, bool]:
    if v in (None, ""):
        return None, True
    try:
        x = float(str(v).replace(",", "").replace("£", "").strip())
    except ValueError:
        return None, False
    return (round(x, 2), True) if 0 <= x < 1e16 else (None, False)


def add_vendor_contract(st: Store, actor: Actor, vendor_id: str, b: dict) -> dict:
    """A contract with a vendor: a vendor_contracts row, its file (if any) in contract_document."""
    v = st.get("vendor", vendor_id)
    if not v:
        raise Refused("That vendor is not on record.")
    errs: dict[str, str] = {}
    name = str(b.get("name") or "").strip()
    if not name:
        errs["name"] = "Contract name is needed."
    start, end = _date(b.get("start")), _date(b.get("end"))
    if b.get("start") not in (None, "") and not start:
        errs["start"] = "Start date is not a date."
    if b.get("end") not in (None, "") and not end:
        errs["end"] = "End date is not a date."
    if start and end and end < start:
        errs["end"] = "The end date must be on or after the start date."
    value, ok = _money(b.get("value"))
    if not ok:
        errs["value"] = "Value must be a number of 0 or more."
    doc = None
    if b.get("document_id"):
        try:
            doc = find_doc(st, b.get("document_id"))
        except ValidationError as err:
            errs |= err.errors
    if errs:
        raise ValidationError(errs)
    _cs(st).insert("vendor_contracts", {"organization_id": st.org, "vendor_id": v["id"], "contract_name": name[:255], "contract_start": start,
                                        "contract_end": end, "contract_value": value, "contract_document": f"/api/files/{doc['document_id']}" if doc else None,
                                        "status": "active", "vendor_name": v.get("name") or None,
                                        "country_code": scope.country(b.get("country")) or None})  # the value is in this country's money
    st.fill_vendor_lists([v["id"]])
    return {"vendor": v}


def add_vendor_doc(st: Store, actor: Actor, vendor_id: str, b: dict) -> dict:
    """Any other vendor document: a contract_documents row (relationship 'vendor_document')."""
    v = st.get("vendor", vendor_id)
    if not v:
        raise Refused("That vendor is not on record.")
    if not _uuid(v["id"]):
        raise Refused(f"{v['name']} has a legacy id, so documents cannot be linked to it here.")
    doc = find_doc(st, b.get("document_id"))
    name = str(b.get("name") or "").strip() or doc["file_name"]
    _cs(st).insert("contract_documents", {"organization_id": st.org, "vendor_id": v["id"], "document_id": doc["document_id"], "document_kind": "other",
                                          "document_name": name[:400], "blob_url": f"/api/files/{doc['document_id']}", "relationship": "vendor_document",
                                          "extraction_status": "pending", "extracted_fields": {}, "vector_chunk_ids": [],
                                          "linked_by": _uuid(actor.user_id), "linked_at": now()})
    st.fill_vendor_lists([v["id"]])
    return {"vendor": v}


def attach_cert_file(st: Store, actor: Actor, cert_id: str, doc: dict) -> dict:
    c = st.get("cert", cert_id)
    if not c:
        raise Refused("That certificate is not on record.")
    _cs(st).update("compliance_certificates", c["id"], {"document_id": doc["document_id"], "file_name": doc["file_name"]})
    c["file"], c["fileUrl"] = doc["file_name"], f"/api/files/{doc['document_id']}"
    return {"cert": c}


def verify_cert(st: Store, actor: Actor, cert_id: str, outcome: str, note: str = "") -> dict:
    """Record what a person found on the register, in the same shape Hoistra's own check writes."""
    c = st.get("cert", cert_id)
    if not c:
        raise Refused("That certificate is not on record.")
    key = (outcome or "").strip().lower()
    if key not in vocab.VERIFY_WRITE:
        raise ValidationError({"outcome": "Choose Confirmed, Not found or Details differ."})
    note = (note or "").strip()
    if key != "confirmed" and not note:
        raise ValidationError({"note": "Add a note saying what was wrong."})
    was = c.get("holder") == "Vendor" and blocked(st, c.get("vendor"))
    raw = _raw(st, "compliance_certificates", c["id"])
    ver = dict(raw.get("verification") or {})
    previous = ver.get("status")
    info = cert_info(st, c) or {}
    ver.update(vocab.VERIFY_WRITE[key] | {"channel": "human", "checked_at": now().isoformat(), "checked_by": actor.user_id, "checked_by_label": actor.label,
                                          "human_note": note or None, "human_register_url": info.get("url") or ver.get("verification_url") or ver.get("source_url"),
                                          "previous_status": previous})
    raw["verification"] = ver
    _cs(st).update("compliance_certificates", c["id"], {"raw_metadata": raw})
    c["verification"] = {"status": key, "note": note, "by": actor.user_id or "", "byLabel": actor.label, "d": st.today.isoformat(), "channel": "human"}
    _sync_vendor_block(st, c.get("vendor"))
    return {"cert": c, "approvedAgain": was and not blocked(st, c.get("vendor")), "blockedNow": c.get("holder") == "Vendor" and blocked(st, c.get("vendor"))}


def po_status(st: Store, actor: Actor, po_id: str, status: str, why: str = "") -> dict:
    o = st.get("po", po_id)
    if not o:
        raise Refused("That purchase order is not on record.")
    allowed = {"Draft": ["Awaiting approval"], "Awaiting approval": ["Approved", "Rejected"], "Approved": ["Rejected"]}
    if status not in allowed.get(o["status"], []):
        raise Refused(f"{o['ref']} is {o['status'].lower()}, so it cannot be set to {status.lower()}.")
    if status in ("Approved", "Rejected") and o.get("overLimit") and actor.role not in ("admin", "superadmin", "facility_manager"):
        raise Refused(f"{o['ref']} costs {o['total']:,.2f}, over the approval limit of {st.po_limit:,.2f}, so a facility manager or an administrator decides it.")
    _cs(st).update("purchase_orders", o["id"], {"status": vocab.PO_STATUS[status]})
    o["status"] = status
    item = _po_item(st, o["id"])
    if item and status in ("Approved", "Rejected"):
        _cs(st).update("approvals_queue_items", item["id"], {"status": status.lower(), "decided_by": _uuid(actor.user_id), "decided_at": now(),
                                                             "pm_notes": str(why or "").strip() or None, "updated_at": now()})
    else:
        _po_queue(st, actor, o)
    return {"po": o}


def receive_po(st: Store, actor: Actor, po_id: str) -> dict:
    o = st.get("po", po_id)
    if not o:
        raise Refused("That purchase order is not on record.")
    if o["status"] != "Approved":
        raise Refused(f"{o['ref']} is {o['status'].lower()}. Only an approved order can be received.")
    _cs(st).update("purchase_orders", o["id"], {"status": "received", "received_at": now()})
    o["status"] = "Received"
    p = st.get("part", o.get("part"))
    if p:
        q = int(o.get("quantity") or 0)
        _cs(st).update("spare_parts", p["id"], {"stock_quantity": int(float(p.get("quantity") or 0)) + q})
        _cs(st).insert("inventory_transactions", {"part_id": p["id"], "transaction_type": "receipt", "quantity": q, "unit_cost": p.get("unitCost") or None,
                                                  "total_cost": q * float(p.get("unitCost") or 0), "reference_type": "purchase_order", "reference_id": o["id"],
                                                  "notes": f"Received on {o['ref']}"})
        p["quantity"] = float(p.get("quantity") or 0) + q
    waiting = [w for w in st.list("wo") if wo_active(w) and any(x["part"] == o.get("part") and not x["used"] for x in w.get("parts", []))]
    return {"po": o, "waiting": [w["id"] for w in waiting]}


def _sync_vendor_block(st: Store, vendor_id: Any) -> None:
    """Keep vendors.block_state in step with the vendor's own certificates, so Hoistra's pages see the same block."""
    v = st.get("vendor", vendor_id)
    if not v:
        return
    label, tone = vendor_state(st, v)
    if tone == "risk":
        cols = {"block_state": "Blocked", "block_reason": label.replace("Blocked: ", ""), "block_date": now(),
                "blocked_accreditation_type": label.replace("Blocked: ", "").split(",")[0].replace(" expired", "").replace(" failed verification", "")}
    else:
        cols = {"block_state": "Clear", "block_reason": None, "block_date": None, "blocked_accreditation_type": None}
    cur = st.conn.execute(f"SELECT block_state FROM {db._schema}.vendors WHERE id = %s", (v["id"],)).fetchone()
    if cur and (cur["block_state"] or "Clear") != cols["block_state"]:
        _cs(st).update("vendors", v["id"], cols)
