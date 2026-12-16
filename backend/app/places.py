"""Where in a building: Hoistra's floors, spaces and units.

A space belongs to a floor (spaces.floor_id) and a building. An asset points at a space (assets.space_id),
which gives its floor too. A work order keeps its floor in work_orders.floor_id, the unit's code in
work_orders.unit and the space's name in work_orders.location, because those are the columns Hoistra has.
Units are the residential register; the CMMS picks from them and never adds one (a unit needs rent,
area and type that only the property team has).
"""
from __future__ import annotations

from typing import Any

from . import db


def _s(v: Any) -> str:
    return "" if v is None else str(v)


def load(conn, building_ids: list[str]) -> dict[str, dict]:
    """{building id: {floors, spaces, units}} for the buildings the user can see."""
    out: dict[str, dict] = {b: {"floors": [], "spaces": [], "units": [], "sections": []} for b in building_ids}
    if not building_ids:
        return out
    S = db._schema
    if db.has_table(conn, "floors"):
        for r in conn.execute(f"SELECT floor_id, building_id, name, level FROM {S}.floors WHERE building_id = ANY(%s::uuid[]) "
                              "ORDER BY level NULLS LAST, name", (building_ids,)).fetchall():
            out[str(r["building_id"])]["floors"].append({"id": str(r["floor_id"]), "name": _s(r["name"]) or f"Level {r['level']}", "level": r["level"]})
    for r in conn.execute(f"SELECT space_id, building_id, floor_id, name, space_type FROM {S}.spaces WHERE building_id = ANY(%s::uuid[]) ORDER BY name",
                          (building_ids,)).fetchall():
        out[str(r["building_id"])]["spaces"].append({"id": str(r["space_id"]), "name": _s(r["name"]), "floor": _s(r["floor_id"]), "type": _s(r["space_type"])})
    if db.has_table(conn, "building_sections"):  # Hoistra's Assets and Energy pages place a thing by its section
        for r in conn.execute(f"SELECT section_id, building_id, name, floor_id, floor_name FROM {S}.building_sections WHERE building_id = ANY(%s::uuid[]) ORDER BY name", (building_ids,)).fetchall():
            out[str(r["building_id"])]["sections"].append({"id": str(r["section_id"]), "name": _s(r["name"]), "floor": _s(r["floor_id"]), "floorName": _s(r["floor_name"])})
    if db.has_table(conn, "units"):
        for r in conn.execute(f"SELECT id, building_id, unit_code, unit_name, floor_label, unit_type FROM {S}.units WHERE building_id = ANY(%s::uuid[]) "
                              "ORDER BY unit_code", (building_ids,)).fetchall():
            out[str(r["building_id"])]["units"].append({"id": str(r["id"]), "code": _s(r["unit_code"]), "name": _s(r["unit_name"]),
                                                        "floorLabel": _s(r["floor_label"]), "type": _s(r["unit_type"])})
    return out


def _in(places: dict, building: str, kind: str, id_: Any) -> dict | None:
    return next((x for x in places.get(building or "", {}).get(kind, []) if x["id"] == _s(id_)), None)


def floor_in(places: dict, building: str, id_: Any) -> dict | None:
    return _in(places, building, "floors", id_)


def space_in(places: dict, building: str, id_: Any) -> dict | None:
    return _in(places, building, "spaces", id_)


def section_in(places: dict, building: str, id_: Any) -> dict | None:
    return _in(places, building, "sections", id_)


def unit_in(places: dict, building: str, id_: Any) -> dict | None:
    return _in(places, building, "units", id_)


def unit_by_code(places: dict, building: str, code: Any) -> dict | None:
    return next((x for x in places.get(building or "", {}).get("units", []) if code and x["code"] == _s(code)), None)


def space_by_name(places: dict, building: str, name: Any) -> dict | None:
    n = _s(name).strip().lower()
    return next((x for x in places.get(building or "", {}).get("spaces", []) if n and x["name"].strip().lower() == n), None)
