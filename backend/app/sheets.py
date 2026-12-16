"""Reading a spreadsheet or CSV file into rows for the import. Nothing is stored.

Excel workbooks often hold one kind of record per sheet, with a title above the column names. Each sheet is read on its
own: where its column names are, what kind of record its rows are, and, for a sheet the CMMS does not keep, why it is left out."""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, time
from typing import Any, Iterable

from . import imports, vocab
from .rules import ValidationError

MAX_ROWS = 5000
HEAD = 15  # how far down the column names may start
NAMES = {"building": ["buildings", "building register", "properties", "estate"], "vendor": ["vendors", "vendor register", "suppliers", "contractors"],
         "asset": ["assets", "asset register", "equipment", "plant register"], "part": ["spare parts", "parts", "inventory", "stock", "spares"],
         "meter": ["energy meters", "meters", "meter register"], "ppm": ["maintenance plans", "ppm", "ppms", "ppm plans", "ppm schedule", "planned maintenance"],
         "wo": ["work orders", "jobs", "workorders", "job history"], "request": ["tickets", "requests", "service requests", "helpdesk"],
         "cert": ["compliance certificates", "certificates", "compliance", "certificate register"]}
ORDER = ["building", "vendor", "asset", "part", "meter", "ppm", "wo", "request", "cert"]  # what others link to comes first
# Sheets that look like something the CMMS imports and are not: a PPM visit is not a plan, an invoice line is not a job.
NOT_KEPT = re.compile(r"\b(readings?|visits?|bands?|lines?|invoices?|sections?|sites|contracts?|terms|technicians?|engineers?|inspections?|tariffs?|tenants?|leases?)\b")
NOT_DATA = re.compile(r"\b(read ?me|notes?|instructions?|guide|cover|index|contents|lookups?|lists?|summary|dashboard)\b")


def _text(v: Any) -> str:
    """A cell as the import reads it: dates as 2026-03-31, whole numbers without .0, formula errors as nothing."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == time(0) else v.replace(microsecond=0, tzinfo=None).isoformat(timespec="minutes")
    if isinstance(v, (date, time)):
        return v.isoformat()
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(round(v, 10))
    t = str(v).replace(" ", " ").strip()
    return "" if re.match(r"^#(REF|N/A|VALUE|NAME|DIV/0|NULL|NUM)[!?]?$", t) else t


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # what Excel saves as plain "CSV" on Windows


def _csv_rows(text: str) -> Iterable[list[str]]:
    head = [x for x in text.splitlines() if x.strip()][:8]
    sep = max([",", ";", "\t", "|"], key=lambda c: (min((x.count(c) for x in head), default=0), sum(x.count(c) for x in head)))
    return csv.reader(io.StringIO(text, newline=""), delimiter=sep)


def _known() -> set[str]:
    return {vocab.norm(x) for e in imports.IMPORTABLE for k, syns in imports.SYNONYMS[e].items() for x in [imports.FIELDS[e].get(k, k), *syns]}


def _table(raw: Iterable[Iterable[Any]]) -> tuple[list[str], list[list[str]], bool]:
    """(column names, rows, whether there were more rows than the limit). The names are the early row that reads most like names."""
    known, it, head = _known(), iter(raw), []
    for r in it:
        cells = [_text(v) for v in r]
        if any(cells):
            head.append(cells)
        if len(head) >= HEAD:
            break
    if not head:
        return [], [], False
    score = [sum(1 for c in r if vocab.norm(c) in known) for r in head]
    best = max(range(len(head)), key=lambda i: (score[i], -i))
    if score[best] < 2:
        best = next((i for i, r in enumerate(head) if sum(1 for c in r if c) > 1), 0)
    names = head[best]
    last = max((i for i, c in enumerate(names) if c), default=-1)
    rows, more = [], False

    def keep(r: list[str]) -> None:
        nonlocal last
        rows.append(r)
        last = max([last] + [i for i, c in enumerate(r) if c])
    for r in head[best + 1:]:
        keep(r)
    for r in it:
        cells = [_text(v) for v in r]
        if not any(cells):
            continue
        if len(rows) >= MAX_ROWS:
            more = True
            break
        keep(cells)
    more = more or len(rows) > MAX_ROWS
    headers = [(names[i] if i < len(names) else "") or f"Column {i + 1}" for i in range(last + 1)]
    return headers, [(r + [""] * (last + 1))[: last + 1] for r in rows], more


def _entity(sheet: str, headers: list[str], alone: bool) -> tuple[str, str]:
    """(kind of record, '') or ('', why this sheet is left out)."""
    n = vocab.norm(sheet)
    by_name = next((e for e, names in NAMES.items() if n in names), "")
    if by_name:
        return by_name, ""
    if not alone and NOT_DATA.search(n):
        return "", "It holds notes, not records."
    if not alone and NOT_KEPT.search(n):
        return "", "The CMMS does not import these. Bring them in through Hoistra’s own import."
    e = imports.detect_entity(headers)
    got = imports.auto_map(e, headers)
    if alone or (len(got) >= 3 and len(got) >= 0.4 * len(headers) and list(imports.FIELDS[e])[0] in got.values()):
        return e, ""
    return "", "Its columns are not ones the CMMS keeps."


def read(name: str, data: bytes) -> dict:
    low = name.lower()
    if low.endswith((".csv", ".tsv", ".txt")):
        headers, rows, more = _table(_csv_rows(_decode(data)))
        found = [(re.sub(r"\.\w+$", "", name), headers, rows, more)]
    elif low.endswith((".xlsx", ".xlsm")):
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001 — openpyxl raises many kinds for a damaged or locked file
            raise ValidationError({"file": "This workbook could not be opened. If it has a password, save a copy without one."})
        shown = [ws for ws in wb.worksheets if getattr(ws, "sheet_state", "visible") == "visible"]
        found, left = [], []
        for ws in shown:
            alone = len(shown) == 1
            n = vocab.norm(ws.title)
            if not alone and not any(n in names for names in NAMES.values()) and (NOT_DATA.search(n) or NOT_KEPT.search(n)):
                left.append({"name": ws.title, "why": _entity(ws.title, [], False)[1]})  # known by its name, so a year of readings is not read through
                continue
            found.append((ws.title, *_table(ws.iter_rows(values_only=True))))
        wb.close()
        return _result(name, found, left)
    elif low.endswith(".xls"):
        raise ValidationError({"file": "This is an old Excel file (.xls). Open it and save it as .xlsx, then choose it again."})
    else:
        raise ValidationError({"file": "Choose an Excel workbook (.xlsx) or a CSV file."})
    return _result(name, found, [])


def _result(name: str, found: list[tuple[str, list[str], list[list[str]], bool]], left: list[dict]) -> dict:
    sheets, alone = [], len(found) + len(left) == 1
    for title, headers, rows, more in found:
        if not rows:
            left.append({"name": title, "why": "It has no rows under its column names."})
            continue
        e, why = _entity(title, headers, alone)
        if more and e:
            e, why = "", f"It has more than {MAX_ROWS:,} rows. Split it, or bring it in through Hoistra’s own import."
        if e:
            sheets.append({"name": title, "entity": e, "headers": headers, "rows": rows})
        else:
            left.append({"name": title, "why": why})
    if not sheets:
        raise ValidationError({"file": left[0]["why"] if len(left) == 1 else "None of the sheets in this workbook hold records the CMMS can import."})
    sheets.sort(key=lambda s: ORDER.index(s["entity"]))
    return {"name": name, "sheets": sheets, "left": left}
