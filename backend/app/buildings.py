"""Adding and editing a building.

Signed in through Hoistra (CMMS_AUTH_MODE=hoistra), the CMMS does not write the building itself. It calls
Hoistra's own POST /api/energy/buildings with the user's token, so the building gets Hoistra's code, its
location and regulation pack, and Hoistra's audit row, exactly as if it had been added in hoistra.ai.

Signed in locally (CMMS_AUTH_MODE=local, a test database only), the same rules run here: validate() is a
copy of validate_payload in Hoistra's svc-operations-intelligence/src/engines/energy/building_create.py,
and the code follows the same scheme. Keep the two in step. Locally no location row is made.

An edit goes the same way, through Hoistra's PATCH /api/energy/buildings/{id}: a changed country or region moves the
building to that market's regulation pack, which only Hoistra does. Only the fields that changed are sent, so a building
with gaps can be edited without filling every gap first.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

import httpx

from . import auth, db, scope as scopes
from .rules import Actor, Refused, ValidationError, _cs, now
from .store import Store

# Copied from Hoistra (building_create.py and building_rollup.py).
USE_TYPE_STORES_AS: dict[str, str] = {
    "commercial": "Commercial", "office": "Commercial", "retail": "Retail", "mall": "Retail", "shopping centre": "Retail",
    "residential": "Residential", "mixed": "Mixed", "hospital": "Hospital", "healthcare": "Hospital", "hotel": "Hotel",
    "industrial": "Industrial", "logistics": "Logistics", "warehouse": "Logistics", "education": "Education", "school": "Education",
    "laboratory": "Laboratory", "leisure": "Leisure", "other": "Other",
}
COUNTRY_CODES = {"UK", "US", "AE", "SG"}
GRANULARITIES = {"none", "building-level", "sub-metered"}
MAX_FLOORS = 300
CODE_MAX = 50
NAME_MAX = 200
SQFT_PER_SQM = 10.763910416709722
SOURCE = "hoistra-cmms"
_USE_SHORT = {"Commercial": "COM", "Retail": "RET", "Residential": "RES", "Mixed": "MIX", "Hospital": "HSP", "Hotel": "HTL",
              "Industrial": "IND", "Logistics": "LOG", "Education": "EDU", "Laboratory": "LAB", "Leisure": "LEI", "Other": "OTH"}
_ALPHA_ONLY = re.compile(r"[^A-Z]")
_LEGACY_CODE = re.compile(r"^B-(\d{2,6})$")


def _s(v: Any, limit: int = 400) -> str | None:
    if v is None:
        return None
    t = str(v).strip()
    return t[:limit] if t else None


def _country(v: Any) -> str:
    cc = (_s(v) or "").upper()
    return {"GB": "UK", "UAE": "AE"}.get(cc, cc)


def options() -> dict:
    """What the form offers, so its pickers match what Hoistra accepts."""
    return {"countries": sorted(COUNTRY_CODES), "uses": sorted(set(USE_TYPE_STORES_AS.values())),
            "granularities": sorted(GRANULARITIES), "maxFloors": MAX_FLOORS, "areaUnit": "m²"}


def sites(conn, org: str) -> list[dict]:
    """The sites a new building can be placed on: the ones this company's buildings already stand on.
    Hoistra's sites carry no company of their own, so the rest could be anybody's and are not offered."""
    if not db.has_table(conn, "sites"):
        return []
    rows = conn.execute(f"SELECT DISTINCT x.site_id::text AS id, coalesce(nullif(x.site_name, ''), x.site_id::text) AS name FROM {db._schema}.sites x "
                        f"JOIN {db._schema}.buildings b ON b.site_id::text = x.site_id::text WHERE b.organization_id::text = %s ORDER BY 2, 1", (org,)).fetchall()
    return [{"id": r["id"], "name": r["name"]} for r in rows]


def portfolios(conn, org: str) -> list[dict]:
    if not db.has_table(conn, "portfolios") or "portfolio_id" not in db.columns(conn, "buildings"):
        return []
    return [{"id": r["id"], "name": r["name"] or "Portfolio"} for r in
            conn.execute(f"SELECT portfolio_id::text AS id, name FROM {db._schema}.portfolios WHERE organization_id::text = %s ORDER BY name", (org,)).fetchall()]


def portfolio_of(conn, org: str, raw: Any) -> tuple[str, list[str]] | None:
    """The portfolio chosen for a new building and the buildings it holds now."""
    pid = _s(raw)
    if not pid:
        return None
    if pid not in {x["id"] for x in portfolios(conn, org)}:
        raise ValidationError({"portfolio_id": "That portfolio is not on record."})
    return pid, [r["id"] for r in conn.execute(f"SELECT building_id::text AS id FROM {db._schema}.buildings WHERE portfolio_id::text = %s AND organization_id::text = %s", (pid, org)).fetchall()]


def validate(body: dict) -> tuple[dict, dict]:
    """Field-keyed errors and the cleaned values. Same rules and the same messages as Hoistra."""
    e: dict[str, str] = {}
    c: dict[str, Any] = {}
    name = _s(body.get("name") or body.get("site_name"), NAME_MAX)
    if not name:
        e["name"] = "Required. The building's name, 1–200 characters."
    else:
        c["name"] = name
    cc = _country(body.get("country_code"))
    if cc not in COUNTRY_CODES:
        e["country_code"] = f"Required. One of {', '.join(sorted(COUNTRY_CODES))}."
    else:
        c["country_code"] = cc
    c["country"] = _s(body.get("country")) or c.get("country_code")
    region = _s(body.get("region") or body.get("state"))
    if not region:
        e["region"] = "Required. The state, emirate or region."
    else:
        c["region"] = region
    raw_use = _s(body.get("use_type"))
    if not raw_use:
        e["use_type"] = "Required."
    elif raw_use.lower() not in USE_TYPE_STORES_AS:
        e["use_type"] = ("Unknown use. One of: " + ", ".join(sorted(set(USE_TYPE_STORES_AS.values()))) + " (Mall is accepted and stored as Retail).")
    else:
        c["use_type"] = raw_use
        c["primary_use"] = USE_TYPE_STORES_AS[raw_use.lower()]
    mix = body.get("use_mix")
    if not isinstance(mix, list) or not mix:
        e["use_mix"] = "Required. A list of {use, pct} summing to 100."
    else:
        clean_mix: list[dict] = []
        total, bad = 0.0, False
        for item in mix:
            if not isinstance(item, dict):
                bad = True
                break
            use = _s(item.get("use") or item.get("use_type"))
            try:
                pct = float(item.get("pct"))
            except (TypeError, ValueError):
                bad = True
                break
            if not use or pct <= 0:
                bad = True
                break
            total += pct
            clean_mix.append({"use": use, "pct": round(pct, 2)})
        if bad:
            e["use_mix"] = "Each entry needs a use and a positive pct."
        elif abs(total - 100.0) > 0.5:
            e["use_mix"] = f"Percentages must sum to 100 — these sum to {round(total, 2)}."
        else:
            c["use_mix"] = clean_mix
    try:
        fl = int(body.get("floors"))
    except (TypeError, ValueError):
        e["floors"] = f"Required. A whole number of floors, 1–{MAX_FLOORS}."
    else:
        if not 1 <= fl <= MAX_FLOORS:
            e["floors"] = f"Must be between 1 and {MAX_FLOORS}."
        else:
            c["floors"] = fl
    gran = _s(body.get("metering_granularity"))
    if not gran:
        e["metering_granularity"] = f"Required. One of {', '.join(sorted(GRANULARITIES))}."
    elif gran not in GRANULARITIES:
        e["metering_granularity"] = f"One of {', '.join(sorted(GRANULARITIES))}."
    else:
        c["metering_granularity"] = gran
    c["source"] = _s(body.get("source")) or SOURCE
    gfa = body.get("gfa_sqm")
    if gfa is not None and _s(gfa) is not None:
        try:
            g = float(gfa)
        except (TypeError, ValueError):
            e["gfa_sqm"] = "Must be a number of square metres."
        else:
            if g <= 0:
                e["gfa_sqm"] = "Must be greater than zero."
            elif g > 5_000_000:
                e["gfa_sqm"] = "Implausibly large — check the units are square metres."
            else:
                c["gfa_sqm"] = g
                c["gross_area_sqft"] = round(g * SQFT_PER_SQM, 2)
    code = _s(body.get("building_code"))
    if code:
        if len(code) > CODE_MAX:
            e["building_code"] = f"Too long — {CODE_MAX} characters at most."
        else:
            c["building_code"] = code.upper()
    for opt in ("city", "postcode", "created_by"):
        v = _s(body.get(opt))
        if v:
            c[opt] = v
    site_id = _s(body.get("site_id"))
    if site_id:
        c["site_id"] = site_id
    return c, e


# ------------------------------------------------------------------ through Hoistra
def _hoistra(method: str, path: str, token: str, scope: dict[str, str], **kw) -> tuple[int, dict]:
    try:
        r = httpx.request(method, auth.HOISTRA_URL.rstrip("/") + path, headers={"Authorization": "Bearer " + token} | scope, timeout=20, **kw)
    except httpx.HTTPError as e:
        raise Refused(f"Hoistra did not answer, so nothing was added ({type(e).__name__}). Try again in a moment.") from e
    try:
        body = r.json()
    except ValueError:
        body = {}
    return r.status_code, body if isinstance(body, dict) else {"detail": body}


def _errors_of(body: dict) -> dict[str, str]:
    d = body.get("detail")
    errs = body.get("errors") or (d.get("errors") if isinstance(d, dict) else None)
    if isinstance(errs, dict) and errs:
        return {k if k != "_" else "name": str(v) for k, v in errs.items()}
    return {"name": d if isinstance(d, str) and d else "Hoistra refused the building."}


def hoistra_next_code(token: str, scope: dict[str, str], q: dict, org_id: str) -> str:
    """The code Hoistra would give. Asked with country, region and use it builds a code from the company's own; on a database
    whose companies have no code it fails there, and asked with the country alone it gives the next plain B-NN."""
    full = {k: v for k, v in q.items() if v and k in ("country_code", "region", "state", "use_type")}
    for ask in (full, {k: v for k, v in full.items() if k == "country_code"}):
        status, body = _hoistra("GET", "/api/energy/buildings/next-code", token, scope, params=ask | {"organization_id": org_id})
        if status == 200 and body.get("building_code"):
            return str(body["building_code"])
    raise Refused("Hoistra could not give a building code. Type one for this building.")


def hoistra_create(token: str, scope: dict[str, str], body: dict, created_by: str, org_id: str, portfolio: tuple[str, list[str]] | None = None) -> dict:
    """org_id is the company in view. Hoistra refuses any but the caller's own unless they are a superadmin."""
    clean, errs = validate(body)  # the same checks first, so a bad form never reaches Hoistra
    if errs:
        raise ValidationError(errs)
    payload = {"site_name": clean["name"], "country_code": clean["country_code"], "state": clean["region"], "floors": clean["floors"],
               "use_type": clean["use_type"], "use_mix": clean["use_mix"], "metering_granularity": clean["metering_granularity"],
               "source": SOURCE, "created_by": created_by, "organization_id": org_id}
    for k in ("gfa_sqm", "city", "postcode", "site_id", "building_code"):
        if clean.get(k) is not None:
            payload[k] = clean[k]
    # Hoistra's own form always sends the code it shows, and so does this: left to make one up while saving, Hoistra can fail.
    given = "building_code" not in payload
    for attempt in (1, 2):
        if given:
            payload["building_code"] = hoistra_next_code(token, scope, {"country_code": clean["country_code"], "state": clean["region"], "use_type": clean["use_type"]}, org_id)
        status, out = _hoistra("POST", "/api/energy/buildings", token, scope, json=payload)
        if not (given and status == 409 and attempt == 1):  # someone took that code in the meantime: ask once more
            break
    if status in (400, 409, 422):
        raise ValidationError(_errors_of(out))
    if status in (401, 403):
        raise auth.AuthError(str(out.get("detail") or "Only an administrator can add a building."), 403 if status == 403 else 401)
    if status >= 300:
        raise Refused(f"Hoistra could not add the building (HTTP {status}).")
    bid, warnings = str(out.get("building_id") or ""), list(out.get("warnings") or [])
    if portfolio and bid:  # Hoistra sets a portfolio's whole list; the building is saved whatever it answers
        try:
            status, _ = _hoistra("PUT", f"/api/portfolios/{portfolio[0]}/buildings", token, scope, params={"organization_id": org_id}, json={"building_ids": [*portfolio[1], bid]})
        except Refused:
            status = 0
        if status != 200:
            warnings.append("It could not be put in the portfolio; add it there in Hoistra.")
    return {"id": bid, "code": out.get("building_code") or "", "storedAs": out.get("stored_as") or "", "warnings": warnings, "via": "hoistra"}


# ------------------------------------------------------------------ editing
# The form's fields. "state" is the region, "use_type" the primary use.
EDITABLE = ("name", "country_code", "state", "city", "postcode", "use_type", "use_mix", "floors", "gfa_sqm", "metering_granularity", "building_code", "site_id")
NEEDED = {"name": "Name the building.", "country_code": "Choose the country.", "state": "Enter the region or state.", "use_type": "Choose the primary use.",
          "floors": "Enter how many floors.", "metering_granularity": "Choose how the building is metered.", "use_mix": "Give each use a name and a share above zero.",
          "building_code": "A building keeps a code.", "gfa_sqm": "Hoistra cannot empty a floor area. Enter the right one."}
CHANGED = "This building was changed since you opened it. Close the form, open it again and redo your edit."


def _clean_mix(v: Any) -> list[dict]:
    """[{use, pct}] as the form compares it: named uses, shares as numbers."""
    out = []
    for x in v if isinstance(v, list) else []:
        if isinstance(x, dict) and (_s(x.get("use")) or x.get("pct") not in (None, "", 0)):
            try:
                pct = round(float(x.get("pct") or 0), 2)
            except (TypeError, ValueError):
                pct = 0.0
            out.append({"use": _s(x.get("use")) or "", "pct": int(pct) if pct == int(pct) else pct})
    return out


def current(conn, org: str, building_id: str) -> dict | None:
    """One building as the form shows it, each value read from where Hoistra reads it. A gap is an empty value."""
    S = db._schema
    r = conn.execute(f"SELECT b.*, b.primary_use::text AS use_text, b.updated_at::text AS upd FROM {S}.buildings b WHERE b.building_id::text = %s AND b.organization_id::text = %s",
                     (building_id, org)).fetchone()
    if not r:
        return None
    meta = r.get("raw_metadata") if isinstance(r.get("raw_metadata"), dict) else {}
    loc: dict = {}
    if r.get("location_id") and "region" in db.columns(conn, "locations"):
        loc = conn.execute(f"SELECT region, city, postcode FROM {S}.locations WHERE id::text = %s OR '00000000-0000-0000-0000-' || lpad(id::text, 12, '0') = %s",
                           (str(r["location_id"]), str(r["location_id"]))).fetchone() or {}
    sqm = round(float(r["gross_area_sqft"]) / SQFT_PER_SQM, 1) if r.get("gross_area_sqft") is not None else ""
    return {"id": str(r["building_id"]), "updated_at": r["upd"], "name": _s(r.get("name")) or "", "country_code": scopes.countries(conn, org).get(str(r["building_id"]), ""),
            "state": _s(loc.get("region")) or _s(r.get("region")) or _s(meta.get("region")) or "",
            # Hoistra's edit keeps city and postcode in raw_metadata, so what is there is newest.
            "city": _s(meta.get("city")) or _s(r.get("city")) or _s(loc.get("city")) or "", "postcode": _s(meta.get("postcode")) or _s(loc.get("postcode")) or "",
            "use_type": _s(r.get("use_text")) or "", "use_mix": _clean_mix(meta.get("use_mix")), "floors": r["floors"] if r.get("floors") is not None else "",
            "gfa_sqm": int(sqm) if sqm != "" and sqm == int(sqm) else sqm, "metering_granularity": _s(meta.get("metering_granularity")) or "",
            "building_code": _s(r.get("building_code")) or "", "site_id": _s(r.get("site_id")) or ""}


def changes_to(was: dict, data: dict) -> dict:
    """What the person changed, checked by the rules of adding one. A gap that was already there may stay."""
    def same(k: str) -> bool:
        a, b = was.get(k), data.get(k)
        if k == "use_mix":
            return _clean_mix(a) == _clean_mix(b)
        if k in ("floors", "gfa_sqm"):
            try:
                return (a in (None, "") and b in (None, "")) or float(a) == float(b)
            except (TypeError, ValueError):
                return False
        return (_s(a) or "") == (_s(b) or "")

    sent = {k: data[k] for k in EDITABLE if k in data and not same(k)}
    if "country_code" in sent or "state" in sent:  # the two name one market and go together
        sent = {"country_code": data.get("country_code", was["country_code"]), "state": data.get("state", was["state"])} | sent
    if "use_type" in sent and _clean_mix(data.get("use_mix", was["use_mix"])):
        sent.setdefault("use_mix", data.get("use_mix", was["use_mix"]))
    if "use_mix" in sent:
        sent["use_mix"] = _clean_mix(sent["use_mix"])
    errs = {k: NEEDED[k] for k in sent if k in NEEDED and (sent[k] in (None, "", []) or not str(sent[k]).strip())}
    ok = {"name": "x", "country_code": "UK", "state": "x", "use_type": "Commercial", "use_mix": [{"use": "office", "pct": 100}], "floors": 1, "metering_granularity": "none"}
    _, found = validate(ok | {k: v for k, v in sent.items() if k not in errs and v not in (None, "")})
    for k, msg in found.items():
        k = "state" if k == "region" else k
        if k in sent:
            errs.setdefault(k, msg)
    if errs:
        raise ValidationError(errs)
    return sent


def hoistra_edit(token: str, scope: dict[str, str], building_id: str, was: dict, data: dict, opened_at: str | None, by: str) -> dict:
    sent = changes_to(was, data)
    if not sent:
        return {"id": building_id, "changed": [], "warnings": [], "via": "hoistra"}
    body = {("site_name" if k == "name" else k): (_s(v) or "" if k in ("city", "postcode", "site_id") else v) for k, v in sent.items()}
    status, out = _hoistra("PATCH", f"/api/energy/buildings/{building_id}", token, scope,
                           json=body | {"updated_by": by, "expected_updated_at": opened_at or was["updated_at"]})
    if status in (400, 409, 422):
        errs = out.get("errors") if isinstance(out.get("errors"), dict) else {}
        if errs.get("_") or not errs:
            raise Refused(CHANGED if out.get("current_updated_at") else str(errs.get("_") or "Hoistra refused the change."))
        raise ValidationError({{"region": "state", "site_name": "name"}.get(k, k): str(v) for k, v in errs.items()})
    if status in (401, 403):
        d = out.get("detail")
        raise auth.AuthError(str((d.get("error") if isinstance(d, dict) else d) or "Your account cannot change this building."), 403 if status == 403 else 401)
    if status >= 300:
        raise Refused(f"Hoistra could not save the building (HTTP {status}).")
    return {"id": building_id, "changed": sorted(sent), "warnings": out.get("warnings") or [], "via": "hoistra"}


def edit_local(st: Store, building_id: str, was: dict, data: dict, opened_at: str | None, by: str) -> dict:
    """The same edit on the local test database, where it can be undone. No location is kept there."""
    if opened_at and opened_at != was["updated_at"]:
        raise Refused(CHANGED)
    sent = changes_to(was, data)
    if not sent:
        return {"id": building_id, "changed": [], "warnings": [], "via": "local"}
    code = (_s(sent.get("building_code")) or "").upper()
    if code and st.conn.execute(f"SELECT 1 FROM {db._schema}.buildings WHERE upper(building_code) = %s AND building_id::text <> %s", (code, building_id)).fetchone():
        raise ValidationError({"building_code": f"{code} already in use."})
    if sent.get("site_id") and sent["site_id"] not in {x["id"] for x in sites(st.conn, st.org)}:
        raise ValidationError({"site_id": f"No site {sent['site_id']} exists."})
    cols: dict[str, Any] = {}
    for k, col, val in (("name", "name", lambda v: _s(v, NAME_MAX)), ("country_code", "country_code", _country), ("state", "region", _s), ("city", "city", _s),
                        ("use_type", "primary_use", lambda v: USE_TYPE_STORES_AS[str(v).strip().lower()]), ("floors", "floors", int),
                        ("gfa_sqm", "gross_area_sqft", lambda v: round(float(v) * SQFT_PER_SQM, 2)), ("building_code", "building_code", lambda v: code), ("site_id", "site_id", _s)):
        if k in sent:
            cols[col] = val(sent[k])
    meta = dict(st.conn.execute(f"SELECT raw_metadata FROM {db._schema}.buildings WHERE building_id::text = %s", (building_id,)).fetchone()["raw_metadata"] or {})
    for k in ("country_code", "city", "postcode", "use_type", "use_mix", "metering_granularity", "state"):
        if k in sent:
            meta["region" if k == "state" else k] = sent[k]
            if sent[k] in (None, ""):
                meta.pop(k)
    meta["last_patched_by"] = by
    _cs(st).update("buildings", building_id, cols | {"raw_metadata": meta, "updated_at": now()})
    return {"id": building_id, "changed": sorted(sent), "warnings": [], "via": "local"}


# ------------------------------------------------------------------ local test database only
def next_code_local(conn, org: str, country_code: str | None, region: str | None, primary_use: str | None) -> str:
    S = db._schema
    org_code = None
    if "code" in db.columns(conn, "organizations"):
        r = conn.execute(f"SELECT code FROM {S}.organizations WHERE id::text = %s", (org,)).fetchone()
        org_code = _s(r["code"]) if r else None
    if org_code and country_code and region and primary_use:
        rs = _ALPHA_ONLY.sub("", region.upper())[:3] or "REG"
        us = _USE_SHORT.get(primary_use) or (_ALPHA_ONLY.sub("", primary_use.upper())[:3] or "OTH")
        pattern = f"^{re.escape(org_code)}-{re.escape(country_code)}-([0-9]{{2,6}})-{rs}-{us}$"
        rows = conn.execute(f"SELECT building_code FROM {S}.buildings WHERE building_code ~ %s", (pattern,)).fetchall()
        rx = re.compile(pattern)
        hi = max([int(m.group(1)) for r in rows if (m := rx.match(str(r["building_code"] or "")))] or [0])
        return f"{org_code}-{country_code}-{hi + 1:02d}-{rs}-{us}"
    rows = conn.execute(f"SELECT building_code FROM {S}.buildings WHERE building_code ~ '^B-[0-9]+$'").fetchall()
    hi = max([int(m.group(1)) for r in rows if (m := _LEGACY_CODE.match(str(r["building_code"] or "").upper()))] or [0])
    return f"B-{hi + 1:02d}"


def preview_local(conn, org: str, q: dict) -> str:
    cc = _country(q.get("country_code")) or None
    use = USE_TYPE_STORES_AS.get((q.get("use_type") or "").strip().lower())
    return next_code_local(conn, org, cc, _s(q.get("region") or q.get("state")), use)


def create_local(st: Store, actor: Actor, body: dict) -> dict:
    clean, errs = validate(body)
    if errs:
        raise ValidationError(errs)
    code = clean.get("building_code")
    if code:  # a building's own code is never given to a second one, as in Hoistra
        if st.conn.execute(f"SELECT 1 FROM {db._schema}.buildings WHERE upper(building_code) = %s", (code,)).fetchone():
            raise ValidationError({"building_code": f"{code} already exists."})
    else:
        code = next_code_local(st.conn, st.org, clean["country_code"], clean["region"], clean["primary_use"])
    if clean.get("site_id") and clean["site_id"] not in {x["id"] for x in sites(st.conn, st.org)}:
        raise ValidationError({"site_id": f"No site {clean['site_id']} exists."})
    portfolio = portfolio_of(st.conn, st.org, body.get("portfolio_id"))
    extras = {k: clean[k] for k in ("use_mix", "metering_granularity", "postcode", "city", "country", "use_type", "source") if clean.get(k) is not None}
    extras["created_by"] = actor.label
    extras["created_via"] = "cmms:local (Hoistra's rules)"
    row = _cs(st).insert("buildings", {"building_id": str(uuid.uuid4()), "name": clean["name"], "building_code": code,
                                       "primary_use": clean["primary_use"], "floors": clean["floors"],
                                       "gross_area_sqft": clean.get("gross_area_sqft"), "site_id": clean.get("site_id"),
                                       "organization_id": st.org, "raw_metadata": extras, "portfolio_id": portfolio[0] if portfolio else None,
                                       # Hoistra keeps country and region on the location it makes; locally there is none, so the
                                       # building's own columns hold them (Hoistra's reads fall back to buildings.country_code too).
                                       "country_code": clean["country_code"], "region": clean["region"], "city": clean.get("city")})
    warnings = ["Stored as Retail — the database has no Mall category."] if clean["use_type"].lower() == "mall" else []
    return {"id": str(row["building_id"]), "code": code, "storedAs": clean["primary_use"], "warnings": warnings, "via": "local"}
