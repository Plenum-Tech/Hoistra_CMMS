"""Import: rows from a file become records through the same save() and rules as the forms.

sheets.py reads the file. Here the columns are matched to fields, records already on file are found by their number or name
(an update instead of a duplicate), values that name another record become links, and dates, list values and numbers are
put right. preview() says what would happen and writes nothing. Run saves it, in short batches that Undo takes back together.

A job that was finished before it came here is saved as finished, with its own dates. It is history, so it does not wait for approval.
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any, Callable

import psycopg

from . import catalog, db, rules, vocab
from .spec import DATE_FIELDS, LABELS, LINKS, NUMBER_FIELDS, PRIMARY_USE
from .store import RECENT_CLOSED_DAYS, Store

IMPORTABLE = ["asset", "part", "meter", "ppm", "wo", "request", "vendor", "cert", "building"]
# What finds a record already on file: its number first, then its name.
KEYS = {"building": ["code", "name"], "asset": ["tag"], "part": ["partNo"], "meter": ["mpan"], "vendor": ["code", "name"], "cert": ["certNo"], "wo": ["ref"], "ppm": ["code"]}
# Columns an import understands and a form does not ask for.
EXTRA = {
    "building": {"country": "Country", "state": "State or region", "city": "City", "postcode": "Postcode", "sqm": "Gross area (m²)", "metering": "How it is metered"},
    "asset": {"section": "Part of the building"}, "meter": {"section": "Part of the building"},
    "ppm": {"every": "Every (number)", "unit": "Every (weeks or months)"},
    "wo": {"ref": "Work order number", "reported": "Reported at", "attended": "Attended at", "completed": "Completed at", "firstFix": "Fixed first time", "recall": "Recall"},
}
FIELDS = {e: LABELS[e] | EXTRA.get(e, {}) for e in IMPORTABLE}
WHEN = {"wo": ["reported", "attended", "completed"]}  # a date with, if the file has it, a time
# Several columns may fill these: the first with a value that is on file wins (a vendor's name, else its code).
MANY = {"building", "vendor", "asset", "mpan"}
_BUILDING = ["building", "building code", "building name", "building ref", "building reference", "building id", "property", "property name", "site", "site name", "location name"]
_VENDOR = ["vendor", "vendor name", "contractor", "contractor name", "supplier", "supplier name", "maintained by", "maintainer", "vendor code"]
_ASSET = ["asset", "asset code", "asset tag", "asset no", "asset number", "asset id", "asset ref", "asset name", "equipment", "equipment name", "plant"]
SYNONYMS = {
    "building": {"name": ["building name", "property name", "name", "property", "site name", "building", "site"], "code": ["building code", "code", "building ref", "building id", "reference"],
                 "primaryUse": ["primary use", "use", "use type", "type", "property type"], "floors": ["floors", "storeys", "stories", "levels", "number of floors"],
                 "gfa": ["gross area sqft", "gross area sq ft", "gross area", "area sqft", "sqft", "square feet"], "country": ["country code", "country"], "state": ["state", "region", "emirate"],
                 "city": ["city", "town"], "postcode": ["postcode", "postal code", "zip", "zip code"], "sqm": ["gross internal area m2", "gfa sqm", "gross area m2", "gia", "gia m2", "area m2", "sqm", "area"],
                 "metering": ["metering granularity", "metering"]},
    "asset": {"name": ["asset name", "name", "equipment name", "description", "asset description", "equipment", "asset"], "tag": ["asset code", "asset tag", "tag", "asset no", "asset number", "asset id", "asset ref", "code"],
              "building": _BUILDING, "location": ["location", "space", "space name", "room", "area", "floor"], "category": ["category", "asset category", "system", "asset type", "type", "class", "discipline"],
              "vendor": ["maintained by", *_VENDOR], "status": ["status", "asset status"], "criticality": ["criticality", "critical"], "parent": ["parent", "parent asset", "parent asset code", "part of"],
              "manufacturer": ["manufacturer", "make", "brand"], "model": ["model", "model number", "model no"], "serial": ["serial", "serial number", "serial no", "s n"],
              "installed": ["installation date", "install date", "installed", "date installed", "commissioned", "commissioning date"], "warranty": ["warranty expiry", "warranty", "warranty end", "warranty expires"],
              "notes": ["notes", "comments", "remarks"], "condition": ["condition score", "condition grade", "condition", "grade"], "replacement": ["replacement value", "replacement cost", "asset value"],
              "life": ["design life years", "design life", "life expectancy", "useful life", "expected life"], "section": ["section name", "section", "building section", "zone"]},
    "part": {"name": ["part name", "name", "item", "item name", "description"], "partNo": ["part code", "part no", "part number", "sku", "item code", "code"], "asset": ["fits asset", "used on", *_ASSET],
             "quantity": ["stock quantity", "quantity", "qty", "on hand", "in stock", "stock"], "minQuantity": ["reorder level", "min quantity", "minimum", "min", "reorder", "reorder point"],
             "unitCost": ["unit price", "unit cost", "unit price gbp", "price", "cost"], "vendor": ["supplier", *_VENDOR], "uom": ["unit of measure", "uom", "unit"], "store": ["bin number", "bin", "store", "location", "shelf"],
             "maxQuantity": ["max quantity", "maximum stock", "maximum", "max"], "warrantyMonths": ["warranty months", "warranty"], "description": ["details", "notes", "part description"]},
    "meter": {"name": ["meter name", "description", "name", "meter"], "building": _BUILDING, "asset": ["sub meter of", *_ASSET], "utility": ["meter type", "utility", "fuel", "energy type", "commodity", "type"],
              "mpan": ["mpan", "mprn", "mpan mprn", "meter point", "meter ref", "meter reference", "meter number", "meter id"], "triggerAbove": ["alert level", "threshold", "trigger", "alarm"],
              "readIn": ["readings are taken in", "unit", "units", "unit of measure"], "serial": ["meter serial number", "meter serial", "serial number", "serial"],
              "tariff": ["tariff per kwh", "tariff gbp per kwh", "tariff", "price per kwh", "unit rate", "rate"], "section": ["section name", "section", "zone"]},
    "ppm": {"title": ["title", "task", "plan name", "ppm", "activity", "description", "task description", "name"], "asset": _ASSET, "frequency": ["frequency", "interval"], "every": ["frequency value", "interval value", "every"],
            "unit": ["frequency type", "frequency unit", "interval unit"], "nextDue": ["next due date", "next due", "due date", "next date", "due"], "vendor": _VENDOR, "maintType": ["maintenance type", "type", "ppm type"],
            "statutory": ["statutory", "legal", "is statutory"], "certType": ["certificate it renews", "certificate type code", "certificate type", "standard", "standard reference"], "endsOn": ["ends on", "end date", "until"],
            "code": ["ppm reference", "ppm ref", "sm code", "plan code", "ppm code", "reference", "code"], "hours": ["hours per visit", "estimated hours", "duration", "hours"]},
    "wo": {"title": ["title", "work order title", "job title", "job", "summary", "subject", "fault", "fault description", "issue", "description"], "building": _BUILDING, "asset": _ASSET,
           "description": ["description", "fault description", "details", "problem", "issue description", "notes"], "priority": ["priority", "urgency"], "due": ["sla due", "sla due at", "due date", "due at", "due", "target date", "target"],
           "vendor": ["assigned vendor", *_VENDOR], "assignee": ["assigned technician", "technician", "engineer", "assignee", "assigned to"], "maintType": ["maintenance type", "wo type", "work order type", "job type", "type"],
           "status": ["status", "wo status", "job status"], "cost": ["actual cost", "total cost", "cost", "amount"], "estimate": ["estimated cost", "estimate", "quote", "quoted cost"], "kind": ["type of request", "request type"],
           "scheduled": ["scheduled for", "scheduled date", "planned date", "scheduled"], "requester": ["requested by", "requester", "requester name", "reported by", "raised by"], "requesterEmail": ["requester email", "email"],
           "requesterPhone": ["requester phone", "phone"], "ppm": ["maintenance plan", "ppm ref", "ppm reference", "sm code"], "ref": ["work order number", "wo code", "wo number", "wo no", "work order no", "work order code", "work order id", "job number", "job no", "wo"],
           "reported": ["reported at", "raised at", "created at", "reported", "raised", "date raised", "date reported", "created", "opened"], "attended": ["attended at", "attended", "started at", "started"],
           "completed": ["completed at", "completed", "completion date", "date completed", "closed at", "closed", "finished"], "firstFix": ["first fix", "fixed first time", "first time fix"], "recall": ["recall", "repeat visit"]},
    "request": {"title": ["title", "request", "issue", "subject", "summary", "description", "problem"], "building": _BUILDING, "asset": _ASSET, "raisedBy": ["requested by", "raised by", "requester", "reported by", "name"],
                "priority": ["priority", "urgency"], "raised": ["reported at", "raised at", "raised", "reported", "created at", "date"]},
    "vendor": {"name": ["vendor name", "company", "company name", "supplier name", "contractor name", "name", "vendor", "contractor", "supplier"], "code": ["vendor code", "supplier code", "code", "vendor id"],
               "trade": ["trade", "discipline", "service", "services", "category", "vendor type"], "contact": ["contact name", "primary contact", "contact", "contact person"], "email": ["contact email", "email", "e mail", "email address"],
               "phone": ["phone", "telephone", "phone number", "tel", "mobile", "contact phone"], "address": ["address", "street", "address line 1"], "city": ["city", "town"], "postcode": ["postal code", "postcode", "zip", "zip code"],
               "website": ["website", "web", "url"], "accreditation": ["accreditation", "accreditations"], "country": ["country", "country code"], "buildings": ["buildings served", "buildings", "sites", "building codes", "building code"]},
    "cert": {"type": ["certificate type", "certificate type code", "cert type", "certificate", "certificate name", "type"], "holder": ["scope", "cert scope", "certificate scope", "held by", "holder"], "building": _BUILDING, "asset": _ASSET,
             "vendor": [*_VENDOR, "company", "issued by"], "certNo": ["certificate number", "certificate no", "cert no", "certificate ref", "reference", "number"], "issued": ["issue date", "issued", "date issued", "inspection date"],
             "expires": ["expiry date", "expires", "expiry", "expiration date", "valid until", "valid to"], "issuer": ["issuer", "issuing body"], "inspector": ["inspector name", "inspector"],
             "accreditation": ["inspector accreditation number", "accreditation number", "accreditation"], "result": ["result", "outcome"], "defects": ["defects found", "defects"], "remedial": ["remedial actions", "remedials", "actions required"],
             "remedialStatus": ["remedial status"], "rating": ["energy rating", "epc rating", "rating"], "score": ["energy score", "sap score"], "state": ["state", "region", "state or region"]},
}
SELECTS = {
    "asset": {"status": list(vocab.ASSET_STATUS), "criticality": list(vocab.CRITICALITY)},
    "meter": {"utility": ["Electricity", "Gas", "Water"], "readIn": ["kWh", "m³"]},
    "ppm": {"frequency": list(vocab.FREQ), "statutory": ["Yes", "No"], "maintType": ["Planned", "Statutory", "Inspection", "Servicing"]},
    "wo": {"priority": list(vocab.PRIORITY), "kind": list(vocab.REQUEST_TYPES), "status": list(vocab.WO_STATUS), "maintType": ["Reactive", "Planned", "Statutory", "Inspection"], "firstFix": ["Yes", "No"], "recall": ["Yes", "No"]},
    "request": {"priority": list(vocab.PRIORITY)},
    "cert": {"holder": ["Building", "Vendor"], "result": list(vocab.CERT_RESULTS), "remedialStatus": list(vocab.REMEDIAL)},
    "building": {"primaryUse": PRIMARY_USE},
}
NOTHING = {"n/a", "na", "null", "nil", "-", "–", "—"}  # how other systems write an empty cell
_YES = {"y": "Yes", "yes": "Yes", "true": "Yes", "1": "Yes", "n": "No", "no": "No", "false": "No", "0": "No"}
# Other systems' words for the same thing. The database reads its own older values through the same lists.
WORDS: dict[tuple[str, str], dict[str, str] | Callable[[str], str]] = {
    ("wo", "priority"): vocab.PRIORITY_READ, ("request", "priority"): vocab.PRIORITY_READ, ("wo", "status"): vocab.WO_STATUS_READ | {"blocked": "Approved", "held": "Approved"},
    ("wo", "maintType"): lambda v: catalog.wo_kind(v, ""), ("ppm", "maintType"): catalog.ppm_kind, ("asset", "status"): vocab.ASSET_STATUS_READ, ("asset", "criticality"): vocab.CRITICALITY_READ,
    ("ppm", "frequency"): lambda v: vocab.freq_read(v, 1), ("ppm", "statutory"): _YES, ("wo", "firstFix"): _YES, ("wo", "recall"): _YES,
    ("meter", "utility"): {"electric": "Electricity", "elec": "Electricity", "power": "Electricity", "natural gas": "Gas"}, ("meter", "readIn"): {"m3": "m³", "cubic metres": "m³"},
    ("cert", "holder"): {"asset": "Building", "site": "Building", "property": "Building", "contractor": "Vendor", "company": "Vendor", "supplier": "Vendor"},
    ("cert", "result"): {"passed": "Pass", "ok": "Pass", "compliant": "Pass", "failed": "Fail", "satisfactory with defects": "Advisory", "pass with defects": "Advisory", "advisories": "Advisory"},
}
GRADE = {"new": 1, "as new": 1, "excellent": 1, "good": 2, "fair": 3, "average": 3, "poor": 4, "end of life": 5, "very poor": 5}
MON = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
# A link to something not on file can make it, to be completed later. Never a building: Hoistra gives a building its code and place.
CREATABLE = {"vendor": lambda v: {"name": v, "stub": True}, "asset": lambda v: {"name": v, "tag": v, "status": "Active", "stub": True}}
_SLASH = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})\b")
BATCH = 200  # rows saved in one transaction: a few seconds, so nobody else on the database waits on an import


def parse_date(v: Any, us: bool = False) -> str | None:
    """'' for empty, None when it cannot be read. 03/04/2026 is 3 April unless the file writes the month first."""
    t = str(v or "").strip()
    if not t:
        return ""
    if (m := re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", t)):
        y, mo, d = m.groups()
    elif (m := _SLASH.match(t)):
        d, mo, y = m.groups()
        if us:
            d, mo = mo, d
        if int(mo) > 12 and int(d) <= 12:
            d, mo = mo, d
    elif (m := re.match(r"^(\d{1,2})(?:st|nd|rd|th)?[ \-]([a-z]{3})[a-z]*[ \-,]+(\d{2,4})\b", t, re.I)) and m.group(2).lower() in MON:
        d, y, mo = m.group(1), m.group(3), MON[m.group(2).lower()]
    elif (m := re.match(r"^([a-z]{3})[a-z]* (\d{1,2}),? (\d{4})\b", t, re.I)) and m.group(1).lower() in MON:
        mo, d, y = MON[m.group(1).lower()], m.group(2), m.group(3)
    else:
        return None
    y = "20" + y if len(str(y)) == 2 else str(y)
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return None


def parse_when(v: Any, us: bool = False) -> str | None:
    d = parse_date(v, us)
    m = re.search(r"[ T](\d{1,2}):(\d{2})(?::\d{2})?\s*([ap]m)?", str(v or ""), re.I)
    if not d or not m:
        return d
    h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0) if m.group(3) else int(m.group(1))
    return f"{d}T{h:02d}:{m.group(2)}" if h < 24 and int(m.group(2)) < 60 else d


def day_first(values: list[str], us: bool) -> tuple[bool, bool, str]:
    """(month comes first, whether the file settles it, an example). One value such as 25/03/2026 settles the whole column."""
    got = [(int(m.group(1)), int(m.group(2)), v) for v in values if (m := _SLASH.match(v.strip()))]
    if any(a > 12 for a, _, _ in got):
        return False, True, ""
    if any(b > 12 for _, b, _ in got):
        return True, True, ""
    open_ = next((v for a, b, v in got if a != b), "")
    return us, not open_, open_


def pick_option(e: str, k: str, v: Any) -> str | None:
    t = str(v or "").strip()
    if not t:
        return ""
    opts, n, words = SELECTS[e][k], vocab.norm(t), WORDS.get((e, k))
    hit = next((o for o in opts if vocab.norm(o) == n), None)
    if hit or words is None:
        return hit
    w = words(t) if callable(words) else {vocab.norm(a): b for a, b in words.items()}.get(n)
    return w if w in opts else None


def _names(e: str, k: str) -> list[str]:
    return [vocab.norm(x) for x in [FIELDS[e][k], *SYNONYMS[e].get(k, [])]]


def auto_map(e: str, headers: list[str]) -> dict[str, str]:
    """{column number: field}. Each field looks for its own best-named column, so "title" beats "fault description" for a title."""
    cols = [vocab.norm(h) for h in headers]
    out: dict[str, str] = {}
    for k in sorted(FIELDS[e], key=lambda k: 0 if k == next(iter(FIELDS[e])) else 1):
        for n in _names(e, k):
            i = next((i for i, h in enumerate(cols) if h == n and str(i) not in out), None)
            if i is not None:
                out[str(i)] = k
                if k not in MANY:
                    break
    return out


def detect_entity(headers: list[str]) -> str:
    def score(e: str) -> float:
        got = auto_map(e, headers)
        own = sum(1 for k in got.values() if k not in ("building", "vendor", "asset", "status", "description", "notes"))
        return own + 0.2 * len(got) + (1 if next(iter(FIELDS[e])) in got.values() else 0)
    return max(IMPORTABLE, key=score)


class Finder:
    """Which record a value names: its number, code or name, worked out once for each kind of record."""

    def __init__(self, st: Store):
        self.st, self.by = st, {}

    def ids(self, e: str, raw: Any) -> list[str]:
        if e not in self.by:
            idx: dict[str, list[str]] = {}
            for r in self.st.list(e):
                for k in {vocab.norm(r.get(x)) for x in ("id", "ref", "theirRef", "tag", "partNo", "code", "certNo", "mpan", "name", "title") if r.get(x)}:
                    idx.setdefault(k, []).append(r["id"])
            self.by[e] = idx
        return self.by[e].get(vocab.norm(raw), []) if vocab.norm(raw) else []

    def same(self, e: str, r: dict) -> dict | None:
        """The record on file this row is about, found by its number, else by its name when only one has it."""
        for k in KEYS.get(e, []):
            v = vocab.norm(r.get(k))
            if v:
                hits = [x for x in (self.st.get(e, i) for i in self.ids(e, v)) if x and v in (vocab.norm(x.get(k)), vocab.norm(x.get("theirRef")) if k == "ref" else None)]
                if len(hits) == 1:
                    return hits[0]
        return None


def _same(new: Any, old: Any) -> bool:
    if isinstance(new, list):
        return set(new) <= set(old or [])
    try:
        return float(new) == float(old)
    except (TypeError, ValueError):
        return str(new).strip() == str(old or "").strip()


def _label(st: Store, e: str, id_: str) -> str:
    r = st.get(e, id_) or {}
    return r.get("name") or r.get("title") or r.get("ref") or ""


def _section(st: Store, building: str, raw: str) -> str:
    n = vocab.norm(raw)
    return next((str(s["id"]) for s in ((st.places or {}).get(building) or {}).get("sections", []) if vocab.norm(s.get("name")) == n), "")


def fields_of(e: str) -> list[dict]:
    """What the columns can be matched to, for the screen."""
    def kind(k: str) -> str:
        return "link:" + LINKS[e][k] if k in LINKS.get(e, {}) else "number" if k in NUMBER_FIELDS.get(e, []) + ["sqm", "every"] else "date" if k in DATE_FIELDS.get(e, []) + WHEN.get(e, []) else "text"
    return [{"k": k, "label": lab, "type": kind(k), "many": k in MANY} for k, lab in FIELDS[e].items()]


def preview(st: Store, e: str, headers: list[str], rows: list[list[str]], mapping: dict[str, str] | None = None, fixes: dict[str, str] | None = None, months_first: dict[str, bool] | None = None) -> dict:
    if e not in IMPORTABLE:
        raise rules.ValidationError({"entity": "This record type cannot be imported."})
    mapping = {i: k for i, k in (mapping or auto_map(e, headers)).items() if k in FIELDS[e] and str(i).isdigit()}
    fixes, months_first = fixes or {}, months_first or {}

    def col(row: list[str], i: str) -> str:
        v = str((row[int(i)] if int(i) < len(row) else "") or "").strip()
        return "" if v.lower() in NOTHING else v
    if e == "wo":
        st.bring_in([x for i, k in mapping.items() if k == "ref" for x in (col(r, i) for r in rows) if x])
    find, first, links_of = Finder(st), next(iter(FIELDS[e])), LINKS.get(e, {})
    # Columns are read best-named first, so a vendor's name is tried before its code.
    rank = lambda i: (_names(e, mapping[i]) + [vocab.norm(headers[int(i)]) if int(i) < len(headers) else ""]).index(vocab.norm(headers[int(i)]) if int(i) < len(headers) else "")  # noqa: E731
    order = sorted(mapping, key=lambda i: (mapping[i], rank(i)))
    american = bool(st.country) and sum(1 for c in st.country.values() if c == "US") * 2 > len(st.country)
    us, dates = {}, []
    for i in order:
        if mapping[i] in DATE_FIELDS.get(e, []) + WHEN.get(e, []):
            us[i], sure, eg = day_first([col(r, i) for r in rows], american)
            if not sure:
                us[i] = bool(months_first.get(i, us[i]))
                dates.append({"col": i, "header": headers[int(i)], "monthFirst": us[i], "example": eg, "reads": parse_date(eg, us[i])})
    mine: dict[str, int] = {}  # what the rows of this file call themselves, so one row can point at another
    for n, row in enumerate(rows):
        for i in order:
            if mapping[i] in KEYS.get(e, []) + [first] and (v := vocab.norm(col(row, i))):
                mine.setdefault(v, n)
    seen: dict[str, int] = {}
    missing: dict[str, dict] = {}
    out = []
    for n, row in enumerate(rows):
        r: dict[str, Any] = {}
        links: dict[str, dict] = {}
        issues: list[str] = []
        said = {mapping[i]: col(row, i) for i in order if mapping[i] in SELECTS.get(e, {})}
        for i in order:
            k, v = mapping[i], col(row, i)
            lab = FIELDS[e][k]
            if k in links_of:
                le = links_of[k]
                if not v or (links.get(k) or {}).get("id") or (links.get(k) or {}).get("row") is not None:
                    r.setdefault(k, "")
                    continue
                hits = find.ids(le, v)
                if len(hits) > 1 and le == "asset" and r.get("building"):  # the same asset name exists in many buildings
                    hits = [x for x in hits if (st.get("asset", x) or {}).get("building") == r["building"]] or hits
                if len(hits) == 1:
                    r[k], links[k] = hits[0], {"le": le, "id": hits[0]}
                elif le == e and mine.get(vocab.norm(v), n) != n:
                    r[k], links[k] = "", {"le": le, "raw": v, "row": mine[vocab.norm(v)]}
                elif k not in links:
                    r[k], links[k] = "", {"le": le, "raw": v, "ambiguous": hits}
            elif k in NUMBER_FIELDS.get(e, []) + ["sqm", "every"]:
                r[k] = ""
                if v and k == "condition" and vocab.norm(v) in GRADE:
                    r[k] = GRADE[vocab.norm(v)]
                elif v:
                    try:
                        x = float(re.sub(r"(?i)[£$€,\s]|aed|gbp|usd|kwh|/", "", v))
                        if x < 0:
                            raise ValueError
                        r[k] = int(x) if x == int(x) else x
                    except (ValueError, OverflowError):
                        issues.append(f"{lab} “{v}” is not a number of 0 or more, so it is left empty")
            elif i in us:
                d = (parse_when if k in WHEN.get(e, []) else parse_date)(v, us[i])
                r[k] = d or ""
                if d is None:
                    issues.append(f"{lab} “{v}” is not a date Hoistra can read, so it is left empty")
            elif (e, k) in (("cert", "type"), ("ppm", "certType")):  # Hoistra's own list of certificate types, by code or by name
                if not r.get(k):
                    r[k] = st.types.code(v) if v and st.types.get(v) else ""
                    if v and not r[k]:
                        issues.append(f"{lab} “{v}” is not a certificate type Hoistra knows, so it is left empty")
            elif k == "buildings":
                ids = [(x, find.ids("building", x)) for x in re.split(r"[;,|]", v) if x.strip()]
                r[k] = [h[0] for _, h in ids if len(h) == 1]
                if len(r[k]) < len(ids):
                    issues.append(f"{lab} “{v}”: a building in it is not on record, so it is left out")
            elif k in SELECTS.get(e, {}):
                o = pick_option(e, k, v)
                r[k] = o or ""
                if o is None:
                    issues.append(f"{lab} “{v}” is not one of {', '.join(SELECTS[e][k])}, so it is left empty")
            elif k in MANY:
                r[k] = r.get(k) or v
            else:
                r[k] = v
        _complete(st, e, r, links, issues)
        skip = ""
        if not str(r.get(first) or "").strip():
            skip = f"No {FIELDS[e][first].lower()}, so this row is not saved"
        dup = None if skip else find.same(e, r)
        kv = next((f"{k}:{vocab.norm(r.get(k))}" for k in KEYS.get(e, []) if r.get(k)), "")
        if not skip and kv:
            if kv in seen:
                skip, dup = f"Same {FIELDS[e][kv.split(':')[0]].lower()} as row {seen[kv] + 1}, so this row is not saved", None
            else:
                seen[kv] = n
        changes = []
        if dup:
            for k, v in said.items():  # the file says what is on file, in words of Hoistra's own: those are kept
                if v and _same(v, dup.get(k)):
                    r[k] = dup[k]
            for k, v in r.items():
                if k == "status" and e == "wo" or k not in LABELS[e] and k != "section" or v in ("", None, []) or _same(v, dup.get(k)):
                    continue
                say = lambda x: " and ".join(_label(st, links_of.get(k) or "building", i) for i in (x if isinstance(x, list) else [x]) if i) if k in links_of or k == "buildings" else str(x or "")  # noqa: E731, B023
                changes.append({"field": FIELDS[e][k], "from": say(dup.get(k)), "to": say(v)})
        if not skip:
            for k, l in links.items():
                if l.get("id") or l.get("row") is not None:
                    continue
                g = f"{k}={vocab.norm(l['raw'])}"
                can = l["le"] in CREATABLE and not l["ambiguous"]
                l["group"], l["mode"] = g, fixes.get(g, "new" if can else "")
                m = missing.setdefault(g, {"key": g, "field": FIELDS[e][k], "le": l["le"], "raw": l["raw"], "ambiguous": l["ambiguous"], "can": can, "mode": l["mode"], "rows": 0})
                m["rows"] += 1
                if l["mode"] not in ("", "new"):
                    r[k] = l["mode"]
                    if dup and r[k] != (dup.get(k) or ""):
                        changes.append({"field": FIELDS[e][k], "from": _label(st, l["le"], dup.get(k) or ""), "to": _label(st, l["le"], r[k])})
                elif dup and l["mode"] == "new":
                    changes.append({"field": FIELDS[e][k], "from": _label(st, l["le"], dup.get(k) or ""), "to": l["raw"]})
        out.append({"r": r, "links": links, "dup": {"id": dup["id"], "ref": dup["ref"]} if dup else None, "changes": changes, "issues": issues, "skip": skip})
    live = [x for x in out if not x["skip"]]
    each = [l for x in live for l in x["links"].values()]
    counts = {"rows": len(out), "skip": len(out) - len(live), "merge": sum(1 for x in live if x["dup"]), "found": sum(1 for l in each if l.get("id") or l.get("row") is not None or l.get("mode") not in (None, "", "new")),
              "create": sum(1 for m in missing.values() if m["mode"] == "new"), "orphan": sum(1 for l in each if l.get("mode") == ""), "ambiguous": sum(1 for l in each if l.get("ambiguous")), "issues": sum(1 for x in live if x["issues"])}
    counts["new"] = len(live) - counts["merge"]
    counts["same"] = sum(1 for x in live if x["dup"] and not x["changes"])  # on file just as the file has it
    return {"entity": e, "map": mapping, "fields": fields_of(e), "keys": [FIELDS[e][k] for k in KEYS.get(e, [])], "dates": dates, "missing": list(missing.values()), "rows": out, "counts": counts}


def _complete(st: Store, e: str, r: dict, links: dict, issues: list[str]) -> None:
    """What the row does not say in so many words: the building of its asset, the frequency from its two halves, who a certificate is about."""
    a = st.get("asset", r.get("asset")) if r.get("asset") else None
    if a and "building" in LINKS.get(e, {}) and not r.get("building") and a.get("building") and not (links.get("building") or {}).get("raw"):
        r["building"], links["building"] = a["building"], {"le": "building", "id": a["building"]}
    if e in ("asset", "meter") and r.get("section"):
        raw = r["section"]
        r["section"] = _section(st, r.get("building") or "", raw)
        if not r["section"] and r.get("building"):
            issues.append(f"Part of the building “{raw}” is not on record there, so it is left empty")
    if e == "ppm":
        every, unit = r.pop("every", ""), r.pop("unit", "")
        if not r.get("frequency") and (every or unit):
            word = vocab.freq_read(unit or "months", every or 1)
            if word in vocab.FREQ:
                r["frequency"] = word
            else:
                issues.append(f"Every {every} {unit} is not one of {', '.join(vocab.FREQ)}, so it is left empty")
    if e == "cert":
        t = st.types.get(r.get("type")) if r.get("type") else None
        r["holder"] = (t or {}).get("scope") or r.get("holder") or ("Vendor" if r.get("vendor") and not r.get("building") else "Building")


# ------------------------------------------------------------------ saving
FINISHED = ("Completed", "Rejected")
OURS = re.compile(r"^WO-\d{6}$")  # the numbers Hoistra gives out itself


class Run:
    """Saves the rows of a preview, one batch per transaction. Every batch's entry in the change log carries the import's id,
    so the list of imports shows one line and Undo takes all of it back."""

    def __init__(self, e: str, name: str, plan: dict, store: Callable[[psycopg.Connection], Store], actor: rules.Actor):
        self.e, self.name, self.plan, self.store, self.actor = e, name, plan, store, actor
        self.src = {"k": "import", "label": name[:200]}
        self.made: dict[str, str] = {}  # records created for names that were not on file
        self.ids: dict[int, str] = {}  # row number -> its record
        self.added, self.updated, self.stubs, self.held, self.links = [], [], [], [], 0
        self.old = 0  # finished longer ago than the work order list goes back
        self.st: Store | None = None
        self.refs: set[str] = set()

    def begin(self, conn: psycopg.Connection, st: Store) -> None:
        self.st, self.refs = st, self.taken_elsewhere(conn)

    def order(self) -> list[int]:
        """The rows to save, each after the row it points at."""
        rows = self.plan["rows"]
        self.ids |= {i: x["dup"]["id"] for i, x in enumerate(rows) if x["dup"]}
        same = {i for i, x in enumerate(rows) if x["dup"] and not x["changes"]}  # nothing to save
        left, out, done = [i for i, x in enumerate(rows) if not x["skip"] and i not in same], [], set(same)
        while left:
            ready = [i for i in left if all(l.get("row") is None or l["row"] in done or rows[l["row"]]["skip"] for l in rows[i]["links"].values())] or left
            out += ready
            done |= set(ready)
            left = [i for i in left if i not in done]
        return out

    def taken_elsewhere(self, conn: psycopg.Connection) -> set[str]:
        """Work order numbers are unique across every company in Hoistra."""
        refs = [x["r"]["ref"] for x in self.plan["rows"] if x["r"].get("ref") and not x["dup"]] if self.e == "wo" else []
        return {r["c"] for r in conn.execute(f"SELECT wo_code AS c FROM {db._schema}.work_orders WHERE wo_code = ANY(%s)", (refs,)).fetchall()} if refs else set()

    def batch(self, conn: psycopg.Connection, nums: list[int], start: Callable[[Store], None]) -> None:
        """One batch. If the database refuses anything in it, the batch is taken again row by row, so one bad row costs only itself."""
        keep = (dict(self.made), dict(self.ids), len(self.added), len(self.updated), len(self.stubs), len(self.held), self.links, self.old)
        start(self.st)
        try:
            for n in nums:
                self.row(n)
        except (psycopg.Error, rules.ValidationError, rules.Refused):
            conn.rollback()
            self.made, self.ids = keep[0], keep[1]
            for L, size in zip((self.added, self.updated, self.stubs, self.held), keep[2:6]):
                del L[size:]
            self.links, self.old = keep[6], keep[7]
            self.st = self.store(conn)
            start(self.st)
            for n in nums:
                mark, made = len(self.st.cs.rows), dict(self.made)
                try:
                    with conn.transaction():
                        self.row(n)
                except (psycopg.Error, rules.ValidationError, rules.Refused) as err:
                    del self.st.cs.rows[mark:]
                    self.made = made
                    self.hold(n, err.errors if isinstance(err, rules.ValidationError) else {"": str(err) if isinstance(err, rules.Refused) else "The database did not accept this row."})

    def hold(self, n: int, errors: dict) -> None:
        r = self.plan["rows"][n]["r"]
        self.held.append({"row": n + 1, "data": {k: v for k, v in r.items() if v not in ("", None, [])}, "errors": errors})

    def row(self, n: int) -> None:
        st, e, x = self.st, self.e, self.plan["rows"][n]
        r = dict(x["r"])
        for k, l in x["links"].items():
            if l.get("row") is not None:
                r[k] = self.ids.get(l["row"], "")
            elif l.get("mode") == "new":
                key = l["le"] + "|" + vocab.norm(l["raw"])
                if key not in self.made:
                    extra = {"building": r["building"]} if l["le"] == "asset" and r.get("building") else {}
                    if l["le"] == "asset" and not extra:
                        continue  # an asset cannot be created without a building
                    new = rules.save(st, self.actor, l["le"], CREATABLE[l["le"]](l["raw"]) | extra, source=self.src, skip_validation=True)
                    self.made[key] = new["id"]
                    self.stubs.append({"e": l["le"], "id": new["id"], "ref": new["ref"]})
                r[k] = self.made[key]
            self.links += bool(r.get(k))
        if x["dup"]:
            prev = st.get(e, x["dup"]["id"])
            data = {k: v for k, v in r.items() if v not in ("", None, []) and (k in LABELS[e] or k == "section") and not (k == "status" and e == "wo")}
            if data.get("buildings"):
                data["buildings"] = list(dict.fromkeys((prev.get("buildings") or []) + data["buildings"]))  # a file adds buildings to a vendor, it does not take any away
            rec = rules.save(st, self.actor, e, dict(prev) | data, id_=prev["id"], source=prev.get("src"), skip_validation=True)
            self.updated.append({"id": rec["id"], "ref": rec["ref"]})
            self.ids[n] = rec["id"]
            return
        if e == "building":  # Hoistra makes a building: its code, its place and its energy targets. The form opens with what the file says.
            return self.hold(n, {"": "New building. Add it on the form, which gives it its code and place."})
        past = None
        if e == "wo":
            past = {k: r.pop(k, "") for k in ("ref", "reported", "attended", "completed", "firstFix", "recall", "status")}
            past["status"] = past["status"] or ("Completed" if past["completed"] else "")
            past["theirs"] = bool(past["ref"]) and (bool(OURS.match(past["ref"])) or past["ref"] in self.refs)
        data = {k: v for k, v in r.items() if k in LABELS[e] or k == "section"}
        try:
            rules.validate(st, e, rules.clean(e, data), None, "")
        except rules.ValidationError as err:
            # A blocked vendor matters for work still to be done, not for a job that was finished long ago.
            if not (past and past["status"] in FINISHED and set(err.errors) == {"vendor"}):
                return self.hold(n, err.errors)  # it comes back with its values, and the form opens with what is wrong marked
        rec = rules.save(st, self.actor, e, data, source=self.src, skip_validation=True, past=past)
        self.added.append({"id": rec["id"], "ref": rec["ref"]})
        self.ids[n] = rec["id"]
        if past and past["status"] in FINISHED:
            when = str(past["completed"] or "")[:10]
            self.old += bool(when) and (st.today - date.fromisoformat(when)).days > RECENT_CLOSED_DAYS

    def result(self) -> dict:
        return {"added": self.added, "updated": self.updated, "stubs": self.stubs, "held": self.held, "links": self.links, "old": self.old, "oldDays": RECENT_CLOSED_DAYS, "counts": self.plan["counts"], "label": self.name}
