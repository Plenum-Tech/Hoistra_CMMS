"""The scope bar: country, then portfolio, then building, as in Hoistra.

The screens send what the bar holds as Hoistra's own headers: X-Scope-Country, X-Scope-Portfolio and
X-Scope-Building. Each can only narrow the buildings a user already has; together they intersect, and a
country, portfolio or building the user has nothing in narrows to nothing, never to everything.

Signed in through Hoistra, Hoistra does the narrowing: /api/auth/me answers scope_building_ids for the
headers the CMMS forwards. Signed in locally, narrow_local() applies the same rules (copied from Hoistra's
engines/auth/scope_bar.py, country_scope.py and portfolio_scope.py).
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Mapping

from . import db

COUNTRY, PORTFOLIO, BUILDING = "x-scope-country", "x-scope-portfolio", "x-scope-building"
_CODE = re.compile(r"^[A-Za-z]{2,3}$")
# The folding Hoistra applies, so UK on the bar matches a building stored as GB.
_FOLD = {"GB": "UK", "GBR": "UK", "UAE": "AE", "ARE": "AE", "USA": "US", "SGP": "SG"}


def country(raw: Any) -> str | None:
    code = str(raw or "").strip()
    if not _CODE.match(code):
        return None
    code = code.upper()
    return None if code == "ALL" else _FOLD.get(code, code)


def _id(raw: Any) -> str | None:
    try:
        return str(uuid.UUID(str(raw or "").strip()))
    except (ValueError, TypeError, AttributeError):
        return None


def from_headers(h: Mapping[str, str]) -> dict:
    low = {k.lower(): v for k, v in h.items()}
    return {"country": country(low.get(COUNTRY)), "portfolio": _id(low.get(PORTFOLIO)), "building": _id(low.get(BUILDING))}


def present(sc: dict) -> bool:
    return any(sc.get(k) for k in ("country", "portfolio", "building"))


def _rows(conn, org: str) -> list[dict]:
    """Each building's country the way Hoistra's Buildings list reads it: its location's country_code first
    (locations, joined as building_rollup.py does), then the building's own, then its site's."""
    S = db._schema
    cols = db.columns(conn, "buildings")
    cc = "b.country_code" if "country_code" in cols else "NULL"
    cn = "b.country" if "country" in cols else "NULL"
    pf = "b.portfolio_id::text" if "portfolio_id" in cols else "NULL"
    joins, loc, site = "", "NULL", "NULL"
    if "location_id" in cols and "country_code" in db.columns(conn, "locations"):
        joins += (f" LEFT JOIN {S}.locations l ON (l.id::text = b.location_id::text"
                  " OR '00000000-0000-0000-0000-' || lpad(l.id::text, 12, '0') = b.location_id::text)")
        loc = "l.country_code::text"
    scols = db.columns(conn, "sites")
    if "site_id" in cols and "country_code" in scols:
        skey = "site_id" if "site_id" in scols else "id"
        joins += f" LEFT JOIN {S}.sites s ON s.{skey}::text = b.site_id::text"
        site = "s.country_code::text"
    return conn.execute(f"SELECT DISTINCT ON (b.building_id) b.building_id::text AS id, {loc} AS loc_cc, {cc} AS country_code, {cn} AS country, "
                        f"{site} AS site_cc, b.raw_metadata->>'country_code' AS meta_cc, {pf} AS portfolio "
                        f"FROM {S}.buildings b{joins} WHERE b.organization_id::text = %s ORDER BY b.building_id", (org,)).fetchall()


def _country_of(r: dict) -> str | None:
    return (country(r.get("loc_cc")) or country(r.get("country_code")) or country(r.get("country"))
            or country(r.get("site_cc")) or country(r.get("meta_cc")))


def countries(conn, org: str) -> dict[str, str]:
    """{building id: UK | US | AE | SG} for a company, read as Hoistra reads it."""
    return {r["id"]: c for r in _rows(conn, org) if (c := _country_of(r))}


def narrow_local(conn, org: str, held: list[str] | None, sc: dict) -> list[str] | None:
    """The user's buildings (None = all of the company's) held to the bar's country, portfolio and building."""
    if not present(sc):
        return held
    rows = _rows(conn, org)
    keep = [r["id"] for r in rows if held is None or r["id"] in held]
    if sc.get("country"):
        keep = [r["id"] for r in rows if r["id"] in keep and _country_of(r) == sc["country"]]
    if sc.get("portfolio"):
        keep = [r["id"] for r in rows if r["id"] in keep and r["portfolio"] == sc["portfolio"]]
    if sc.get("building"):
        keep = [b for b in keep if b == sc["building"]]
    return keep


def options(conn, org: str, held: list[str] | None) -> dict:
    """What the bar offers: the countries and portfolios of the buildings the user has, with how many in each."""
    rows = [r for r in _rows(conn, org) if held is None or r["id"] in held]
    countries: dict[str, int] = {}
    for r in rows:
        c = _country_of(r)
        if c:
            countries[c] = countries.get(c, 0) + 1
    out_pf: list[dict] = []
    if db.has_table(conn, "portfolios"):
        n: dict[str, int] = {}
        where: dict[str, set] = {}
        for r in rows:
            if r["portfolio"]:
                n[r["portfolio"]] = n.get(r["portfolio"], 0) + 1
                if _country_of(r):
                    where.setdefault(r["portfolio"], set()).add(_country_of(r))
        for p in conn.execute(f"SELECT portfolio_id::text AS id, name FROM {db._schema}.portfolios WHERE organization_id::text = %s ORDER BY name", (org,)).fetchall():
            if n.get(p["id"]):  # the bar narrows its portfolio list to the chosen country with `countries`
                out_pf.append({"id": p["id"], "name": p["name"] or "Portfolio", "buildings": n[p["id"]], "countries": sorted(where.get(p["id"], set()))})
    return {"countries": [{"code": c, "buildings": k} for c, k in sorted(countries.items())], "portfolios": out_pf}
