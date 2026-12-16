"""What Hoistra calls things: its certificate types, countries, currencies and the words it stores.

Certificate types are Hoistra's own list, read from plenum_cafm.country_certificate_packs on every load, so a type added in
Hoistra can be chosen here at once. A certificate is stored under its pack code (EICR, CP17, US_ELEVATOR_A17): that code is what
Hoistra joins on for the name, the trade, the issuing body, the register link and building coverage.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import db, vocab

# The words the CMMS used before 16 Dec 2026, and codes of the verification registers, read as the pack code they mean.
ALIASES = {
    "fire risk assessment": "FRA", "loler thorough examination": "LOLER", "loler_lift": "LOLER", "gas safety": "CP17", "gas_cp17": "CP17", "gas safety certificate": "CP17",
    "legionella risk assessment": "L8_RISK", "legionella_ra": "L8_RISK", "emergency lighting": "EMERGENCY_LIGHTING", "chas": "CHAS_SSIP", "safecontractor": "CHAS_SSIP", "ssip": "CHAS_SSIP",
    "public liability insurance": "CONTRACTOR_PL_INSURANCE", "contractor_pl": "CONTRACTOR_PL_INSURANCE", "employers liability insurance": "CONTRACTOR_EL_INSURANCE",
    "bafe sp203": "BAFE_SP203_1", "bafe_sp203": "BAFE_SP203_1", "gas safe registration": "GAS_SAFE", "gassafe_company": "GAS_SAFE", "niceic registration": "NICEIC", "niceic_contractor": "NICEIC",
    "electrical installation condition report": "EICR", "energy performance certificate": "EPC", "pat testing": "PAT", "f gas": "FGAS", "pressure vessel": "WSE", "pressure system examination": "WSE", "written scheme of examination": "WSE",
}
# The packs say UAE where a building's country says AE.
PACK_COUNTRY = {"AE": "UAE", "GB": "UK"}
CURRENCY = {"UK": "GBP", "US": "USD", "AE": "AED", "UAE": "AED", "SG": "SGD"}
COUNTRIES = {"UK": "United Kingdom", "US": "United States", "AE": "United Arab Emirates", "SG": "Singapore"}
# Cubic metres of gas to kWh, as Hoistra does it (engines/energy/pricing.py): volume x correction x calorific value / 3.6.
GAS_KWH_PER_M3 = 1.02264 * 39.5 / 3.6


def pack_country(cc: Any) -> str:
    c = str(cc or "").strip().upper()
    return PACK_COUNTRY.get(c, c)


def _packaged() -> list[dict]:
    return json.loads((Path(__file__).parent / "cert_types.json").read_text())


def cert_types(conn, sources: list[dict]) -> list[dict]:
    """Every certificate type that can be chosen, with the register it is checked against."""
    rows: list[dict] = []
    if db.has_table(conn, "country_certificate_packs"):
        rows = conn.execute(f"SELECT country_code AS country, certificate_type_code AS code, certificate_type_name AS name, certificate_scope AS scope, trade_category AS trade, "
                            f"frequency_months AS months, issuing_body AS issuer, verification_url AS url FROM {db._schema}.country_certificate_packs WHERE coalesce(is_active, true) "
                            "ORDER BY array_position(ARRAY['UK','US','UAE'], country_code::text), certificate_scope, trade_category, certificate_type_name").fetchall()
    rows = [dict(r) for r in rows] or _packaged()
    by: dict[tuple[str, str], dict] = {}
    for x in sources:
        al = x.get("code_aliases") or []
        al = json.loads(al) if isinstance(al, str) else al
        for c in [x["certificate_type_code"], *al]:
            by.setdefault((str(c), str(x.get("country_code") or "UK")), x)
    out = []
    for r in rows:
        reg = by.get((r["code"], r["country"])) or {}
        name = str(reg.get("register") or "")
        out.append({"code": r["code"], "name": r["name"], "scope": "Vendor" if str(r["scope"]).lower() == "vendor" else "Building", "trade": r.get("trade") or "General", "country": r["country"],
                    "months": r.get("months"), "issuer": r.get("issuer") or "", "register": name, "url": reg.get("source_url") or r.get("url") or "", "selfHeld": name.lower().startswith("self-held")})
    return out


class CertTypes:
    """The list, looked up by code and by any name a person or a file might use."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.by_code: dict[str, dict] = {}
        self.countries: dict[str, set[str]] = {}
        self.by_name: dict[str, str] = {}
        for r in rows:
            self.by_code.setdefault(r["code"], r)
            self.countries.setdefault(r["code"], set()).add(r["country"])
            self.by_name.setdefault(vocab.norm(r["name"]), r["code"])
            self.by_name.setdefault(vocab.norm(r["code"]), r["code"])
        self.countries_listed = {r["country"] for r in rows}

    def code(self, v: Any) -> str:
        """The pack code for a code, a name or a word the CMMS used to use. Anything else comes back as it was: Hoistra holds
        certificates of types outside its packs, and they keep their own words."""
        t = str(v or "").strip()
        if not t or t in self.by_code:
            return t
        n = vocab.norm(t)
        alias = ALIASES.get(t.lower()) or next((c for k, c in ALIASES.items() if vocab.norm(k) == n), None)
        return self.by_name.get(n) or (alias if alias in self.by_code else None) or t

    def get(self, v: Any, country: str = "") -> dict | None:
        c = self.code(v)
        return next((r for r in self.rows if r["code"] == c and r["country"] == country), None) or self.by_code.get(c)


# ---- work orders: Hoistra reads wo_type first (PPM, Reactive, Statutory PPM, Inspection), then maintenance_type
WO_KIND_WRITE = {"Reactive": ("Reactive", "reactive"), "Planned": ("PPM", "planned"), "Statutory": ("Statutory PPM", "statutory"), "Inspection": ("Inspection", "inspection")}
_KIND = {"reactive": "Reactive", "corrective": "Reactive", "breakdown": "Reactive", "emergency": "Reactive", "unplanned": "Reactive",
         "ppm": "Planned", "planned": "Planned", "preventive": "Planned", "preventative": "Planned", "pm": "Planned", "scheduled": "Planned", "predictive": "Planned", "servicing": "Planned",
         "statutory ppm": "Statutory", "statutory": "Statutory", "compliance": "Statutory", "inspection": "Inspection"}
PLANNED_WORDS = "('" + "','".join(k for k, v in _KIND.items() if v != "Reactive") + "')"


def wo_kind(wo_type: Any, maintenance_type: Any) -> str:
    a, b = vocab.norm(wo_type), vocab.norm(maintenance_type)
    return _KIND.get(a) or _KIND.get(b) or (str(maintenance_type).strip().capitalize() if b and b != "synthetic" else "Reactive")


PPM_KIND_WRITE = {"Planned": "preventive", "Statutory": "statutory", "Inspection": "inspection", "Servicing": "servicing"}


def ppm_kind(v: Any) -> str:
    n = vocab.norm(v)
    return next((k for k, w in PPM_KIND_WRITE.items() if n in (w, k.lower())), "Planned" if not n or n in ("ppm", "preventative", "pm") else str(v).strip().capitalize())


# ---- only what changed
def only_changed(cols: dict, d: dict, prev: dict | None, uses: dict[str, tuple[str, ...]]) -> dict:
    """A save must not rewrite what the person did not touch. Hoistra's own words (a priority of P1, a criticality of 3) would
    otherwise turn into the CMMS's nearest one whenever anything else on the record was edited. uses names the form fields each
    column is made from; a column is written only when one of them changed. Columns not listed are always written."""
    if not prev:
        return cols
    moved = {k for k in set(d) | set(prev) if (d.get(k) if d.get(k) is not None else "") != (prev.get(k) if prev.get(k) is not None else "")}
    return {c: v for c, v in cols.items() if c not in uses or moved & set(uses[c])}
