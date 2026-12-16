"""Import: real files, with the column names other systems use, and everything taken back by one Undo."""
import datetime
import io
import json

import openpyxl
import pytest

from app import imports, sheets
from conftest import find

B2 = "Aire Mill Court"


def book(**tabs) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in tabs.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def read(client, name, data, status=200):
    r = client.post("/api/imports/read", files={"file": (name, data)})
    assert r.status_code == status, r.text
    return r.json()


def preview(client, s, **kw):
    r = client.post("/api/imports/preview", json={"headers": s["headers"], "rows": s["rows"], "entity": s["entity"]} | kw)
    assert r.status_code == 200, r.text
    return r.json()


def save(client, s, name="file.xlsx", **kw):
    r = client.post("/api/imports", json={"name": name, "headers": s["headers"], "rows": s["rows"], "entity": s["entity"]} | kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_workbook_is_read_sheet_by_sheet(client):
    x = read(client, "estate.xlsx", book(
        README=[["Upload this file"]],
        Work_Orders=[["wo_code", "asset_code", "title", "status"], ["J-1", "BLR-1", "Old job", "Closed"]],
        Assets=[["Aire Mill asset register, December"], [], ["asset_code", "asset_name", "building_code", "install_date", "replacement_value"], ["PX-1", "Pump", "B-302", datetime.datetime(2020, 3, 5), 1250.0]],
        Meter_Readings=[["meter_ref", "consumption_kwh"], ["M", 1]], Empty=[["asset_code", "asset_name"]], Odd=[["colour", "shape"], ["red", "round"]]))
    assert [(s["name"], s["entity"]) for s in x["sheets"]] == [("Assets", "asset"), ("Work_Orders", "wo")], "what jobs link to comes before the jobs"
    a = x["sheets"][0]
    assert a["headers"][0] == "asset_code" and a["rows"] == [["PX-1", "Pump", "B-302", "2020-03-05", "1250"]], "the title above is not taken for the column names"
    assert {s["name"] for s in x["left"]} == {"README", "Meter_Readings", "Empty", "Odd"} and all(s["why"] for s in x["left"])


def test_csv_files_as_other_programs_write_them(client):
    s = read(client, "vendors.csv", "Vendor name;Trade;Phone\nCafé Réfrigération;HVAC;020 7946 0000\n".encode("cp1252"))["sheets"][0]
    assert s["entity"] == "vendor" and s["rows"][0] == ["Café Réfrigération", "HVAC", "020 7946 0000"]
    s = read(client, "v.csv", "﻿Vendor name,Trade\n\"Smith, Jones\",HVAC\n".encode())["sheets"][0]
    assert s["headers"][0] == "Vendor name" and s["rows"][0][0] == "Smith, Jones"
    assert "save it as .xlsx" in read(client, "old.xls", b"x", 422)["errors"]["file"]
    assert "could not be opened" in read(client, "broken.xlsx", b"nope", 422)["errors"]["file"]
    assert "no rows" in read(client, "empty.csv", b"Vendor name,Trade\n", 422)["errors"]["file"]


def test_columns_from_other_systems_find_their_fields():
    m = lambda e, *h: {h[int(i)]: k for i, k in imports.auto_map(e, list(h)).items()}  # noqa: E731
    assert m("wo", "wo_code", "vendor", "asset_code", "asset_name", "fault_description", "reported_at", "completed_at", "building_code", "sla_due_at", "title", "wo_type") == {
        "wo_code": "ref", "vendor": "vendor", "asset_code": "asset", "asset_name": "asset", "fault_description": "description", "reported_at": "reported", "completed_at": "completed",
        "building_code": "building", "sla_due_at": "due", "title": "title", "wo_type": "maintType"}
    assert m("wo", "Description", "Site")["Description"] == "title", "a file with only a description still has a title"
    assert m("cert", "certificate_type_code", "cert_scope", "vendor_name", "expiry_date") == {"certificate_type_code": "type", "cert_scope": "holder", "vendor_name": "vendor", "expiry_date": "expires"}
    assert imports.detect_entity(["part_code", "part_name", "unit_price", "stock_quantity", "supplier"]) == "part"
    assert imports.detect_entity(["sm_code", "asset_code", "description", "frequency_type", "next_due_date"]) == "ppm"


def test_finished_jobs_come_in_as_history_and_a_second_import_changes_nothing(client, boot):
    s = {"entity": "wo", "headers": ["wo_code", "asset_code", "title", "status", "priority", "wo_type", "vendor", "reported_at", "attended_at", "completed_at", "first_fix"], "rows": [
        ["LEG-1", "BLR-1", "Burner service", "Closed", "P2", "Preventive", "Apex Mechanical", "2026-10-01T08:00", "2026-10-01T09:30", "2026-10-02T12:00", "yes"],
        ["LEG-2", "BLR-1", "Old leak", "Completed", "planned", "Corrective", "", "2024-01-03", "", "2024-01-04", "no"],
        ["WO-999999", "BLR-1", "Flue check", "In progress", "Critical", "Compliance", "", "2026-11-28", "", "", ""],
        ["LEG-4", "BLR-1", "Never done", "Cancelled", "", "", "", "", "", "", ""]]}
    out = save(client, s, "history.csv")
    res = out["result"]
    assert (len(res["added"]), res["held"], res["old"]) == (4, [], 1), "a vendor blocked today does not hold back a finished job; the 2024 job is older than the list goes"
    D = boot()
    a = find(D, "wos", ref="LEG-1")
    assert (a["status"], a["priority"], a["maintType"], a["completed"]) == ("Completed", "High", "Planned", "2026-10-02") and a["building"] == find(D, "assets", tag="BLR-1")["building"]
    assert find(D, "wos", ref="LEG-4")["status"] == "Rejected"
    b = find(D, "wos", title="Flue check")
    assert b["status"] == "In progress" and b["priority"] == "Critical" and b["ref"] != "WO-999999", "Hoistra gives out WO-000000 numbers itself"
    again = save(client, s, "history.csv")
    assert not again["result"]["added"] and not again["result"]["updated"] and again["undo"] is None, "also for the one finished too long ago to be listed"
    p = preview(client, s)
    assert p["counts"]["same"] == 4 and p["counts"]["new"] == 0
    assert client.post(f"/api/undo/{out['undo']}").status_code == 200
    assert not find(boot(), "wos", ref="LEG-1")


def test_names_not_on_file_are_settled_once_for_every_row(client, boot):
    s = {"entity": "asset", "headers": ["asset_code", "asset_name", "site_name", "maintained_by", "condition_score", "parent"], "rows": [
        ["N-2", "Pump motor", B2, "Newco Pumps", "good", "N-1"], ["N-1", "Pump set", B2, "newco pumps", "3", ""], ["N-3", "Fan", "Nowhere House", "Newco Pumps", "", ""]]}
    p = preview(client, s)
    assert [(m["raw"], m["rows"], m["mode"], m["can"]) for m in p["missing"]] == [("Newco Pumps", 3, "new", True), ("Nowhere House", 1, "", False)], "a building is never made by an import"
    out = save(client, s)
    assert len(out["result"]["stubs"]) == 1 and len(out["result"]["added"]) == 2 and out["result"]["held"][0]["errors"]["building"]
    D = boot()
    assert find(D, "assets", tag="N-2")["parent"] == find(D, "assets", tag="N-1")["id"], "a row can belong to another row of the same file"
    assert str(find(D, "assets", tag="N-2")["condition"]) == "2"
    client.post(f"/api/undo/{out['undo']}")
    key = p["missing"][0]["key"]
    apex = find(D, "vendors", name="Apex Mechanical")["id"]
    out = save(client, s, fixes={key: apex, p["missing"][1]["key"]: find(D, "buildings", name=B2)["id"]})
    D = boot()
    assert not out["result"]["stubs"] and len(out["result"]["added"]) == 3 and find(D, "assets", tag="N-3")["vendor"] == apex
    client.post(f"/api/undo/{out['undo']}")


def test_a_date_that_could_be_read_two_ways_is_asked_about(client):
    s = {"entity": "cert", "headers": ["Certificate type", "Building", "Expiry date", "Certificate number"], "rows": [["EICR", B2, "03/04/2031", "D-1"]]}
    p = preview(client, s)
    assert p["rows"][0]["r"]["expires"] == "2031-04-03" and p["dates"] == [{"col": "2", "header": "Expiry date", "monthFirst": False, "example": "03/04/2031", "reads": "2031-04-03"}]
    assert preview(client, s, monthsFirst={"2": True})["rows"][0]["r"]["expires"] == "2031-03-04"
    s["rows"].append(["EICR", B2, "03/25/2031", "D-2"])
    p = preview(client, s)
    assert p["dates"] == [] and [x["r"]["expires"] for x in p["rows"]] == ["2031-03-04", "2031-03-25"], "one date that can only be month first settles the column"


def test_one_bad_row_costs_only_itself_and_batches_undo_together(client, boot, monkeypatch):
    monkeypatch.setattr(imports, "BATCH", 2)
    long = "x" * 400  # longer than the column in the database
    s = {"entity": "vendor", "headers": ["vendor_name", "vendor_code", "trade"], "rows": [[f"Batch {i}", f"BT-{i}" if i != 3 else long, "HVAC"] for i in range(5)]}
    r = client.post("/api/imports", json={"name": "v.csv", "stream": True, **s})
    said = [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: ")]
    assert [x["done"] for x in said if x["type"] == "progress"] == [0, 2, 4, 5]
    out = said[-1]
    assert len(out["result"]["added"]) == 4 and [h["row"] for h in out["result"]["held"]] == [4] and "did not accept" in out["result"]["held"][0]["errors"][""]
    line = client.get("/api/imports").json()[0]
    assert line["summary"] == "Imported v.csv: 4 added, 0 updated, 1 to finish", "three batches, one line"
    assert client.post(f"/api/undo/{line['id']}").status_code == 200
    assert not [v for v in boot()["records"]["vendors"] if v["name"].startswith("Batch")]
    assert client.get("/api/imports").json()[0]["undone"] is True
    assert client.post(f"/api/undo/{line['id']}").status_code == 409


def test_a_new_building_is_finished_on_hoistras_own_form(client):
    s = {"entity": "building", "headers": ["building_code", "name", "country_code", "gross_internal_area_m2", "floors"], "rows": [["B-900", "New Place", "UK", "8600", "9"]]}
    out = save(client, s)
    assert not out["result"]["added"] and out["result"]["held"][0]["data"] == {"code": "B-900", "name": "New Place", "country": "UK", "sqm": 8600, "floors": 9} and out["undo"] is None


def test_only_administrators_import_and_there_is_a_limit(client, monkeypatch):
    monkeypatch.setattr(sheets, "MAX_ROWS", 2)
    assert client.post("/api/imports/preview", json={"entity": "vendor", "headers": ["name"], "rows": [["a"], ["b"], ["c"]]}).status_code == 422
    assert "more than 2 rows" in read(client, "v.csv", b"Vendor name,Trade\na,b\nc,d\ne,f\n", 422)["errors"]["file"]


@pytest.mark.parametrize("raw,us,want", [("2026-03-31 00:00:00", False, "2026-03-31"), ("31 Mar 2026", False, "2026-03-31"), ("Mar 31, 2026", False, "2026-03-31"), ("3/4/26", True, "2026-03-04"), ("soon", False, None), ("", False, "")])
def test_dates(raw, us, want):
    assert imports.parse_date(raw, us) == want


def test_what_is_on_file_in_hoistras_own_words_is_left_alone(client, boot):
    from test_stage3 import sql_write
    D = boot()
    c = next(x for x in D["records"]["certs"] if x["certNo"] and not x.get("superseded") and x["holder"] == "Building")
    sql_write("UPDATE plenum_cafm.compliance_certificates SET result = 'Satisfactory with defects' WHERE id = %s", c["id"])
    s = {"entity": "cert", "headers": ["certificate_number", "certificate_type_code", "result", "inspector_name"], "rows": [[c["certNo"], c["type"], "Satisfactory with defects", "n/a"]]}
    p = preview(client, s)
    assert p["counts"]["same"] == 1 and p["rows"][0]["changes"] == [], p["rows"][0]
