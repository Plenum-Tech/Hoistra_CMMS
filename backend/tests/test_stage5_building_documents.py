"""A building's own code and site, its documents, and a new asset's documents with their notes.
Runs on the example company; each test makes the records it changes."""
import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from conftest import TEST_URL, find
from test_status_and_documents import technician_headers, undo, upload

GOOD = {"name": "Quay House", "country_code": "UK", "state": "Greater Manchester", "floors": 4, "use_type": "Commercial",
        "use_mix": [{"use": "office", "pct": 100}], "metering_granularity": "sub-metered"}
PDF = b"%PDF-1.4\n%%EOF\n"
DOCX = b"PK\x03\x04" + b"0" * 40
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def file_on(client, building, name, kind, note="", data=PDF, ctype="application/pdf", headers=None):
    return client.post("/api/files", files={"file": (name, data, ctype)}, data={"building": building, "kind": kind, "note": note}, headers=headers or {})


# ------------------------------------------------------------------ the building's code and site
def test_a_building_takes_the_code_typed_for_it_and_never_anothers(client, boot):
    opts = client.get("/api/buildings/options").json()
    assert opts["sites"] == [], "the example data has no sites table"
    assert [t["key"] for t in opts["docTypes"]][:3] == ["compliance_certificate", "contract", "invoice"]
    assert not {"visa", "passport", "emirates_id", "labour_card"} & {t["key"] for t in opts["docTypes"]}, "identity papers belong to a person"

    assert client.post("/api/buildings", json={"data": GOOD | {"building_code": "x" * 51}}).json()["errors"] == {"building_code": "Too long — 50 characters at most."}
    r = client.post("/api/buildings", json={"data": GOOD | {"building_code": " qh-manchester-1 "}})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["code"] == "QH-MANCHESTER-1", "stored in capitals, as Hoistra stores it"
    again = client.post("/api/buildings", json={"data": GOOD | {"name": "Quay House 2", "building_code": "qh-manchester-1"}})
    assert again.status_code == 422 and again.json()["errors"] == {"building_code": "QH-MANCHESTER-1 already exists."}
    assert not find(boot(), "buildings", name="Quay House 2")
    nowhere = client.post("/api/buildings", json={"data": GOOD | {"name": "Quay House 3", "site_id": "SITE-404"}})
    assert nowhere.status_code == 422 and nowhere.json()["errors"] == {"site_id": "No site SITE-404 exists."}
    undo(client, r.json())
    assert not find(boot(), "buildings", name="Quay House")


def test_through_hoistra_a_typed_code_and_site_are_sent_and_otherwise_hoistras_next_code(monkeypatch):
    from app import buildings
    seen = []

    asked, taken = [], []

    def fake(method, url, headers=None, timeout=None, **kw):
        if method == "GET":  # a database whose companies have no code: Hoistra fails when asked for more than the country
            asked.append(kw["params"])
            return httpx.Response(500) if "use_type" in kw["params"] else httpx.Response(200, json={"building_code": f"B-{30 + len(taken)}"})
        seen.append(dict(kw["json"]))
        if kw["json"]["building_code"] == "B-30":  # somebody took it in the meantime
            taken.append(1)
            return httpx.Response(409, json={"detail": {"errors": {"building_code": "B-30 already exists."}}})
        return httpx.Response(201, json={"ok": True, "building_id": "b-1", "building_code": kw["json"]["building_code"]})

    monkeypatch.setattr(httpx, "request", fake)
    out = buildings.hoistra_create("tok", {}, GOOD | {"building_code": "b-01", "site_id": "SITE-7"}, "asha.patel@example.com", "org-1")
    assert out["code"] == "B-01" and (seen[0]["building_code"], seen[0]["site_id"]) == ("B-01", "SITE-7")
    assert buildings.hoistra_create("tok", {}, GOOD, "asha.patel@example.com", "org-1")["code"] == "B-31"
    assert [x["building_code"] for x in seen] == ["B-01", "B-30", "B-31"] and "site_id" not in seen[1]
    assert asked[0]["use_type"] and "use_type" not in asked[1]


# ------------------------------------------------------------------ a building's documents
def test_a_document_is_filed_on_a_building_under_hoistras_type_with_its_note(client, boot, ids):
    b = ids["b1"]
    before = client.get(f"/api/buildings/{b}/documents").json()
    assert [t["label"] for t in before["types"]][:2] == ["Compliance certificate", "Contract"]

    assert file_on(client, b, "lease.pdf", "brochure").json()["errors"] == {"kind": "Choose what the document is."}
    assert file_on(client, "", "lease.pdf", "contract").json()["errors"] == {"building": "Choose the building."}
    assert file_on(client, b, "lease.pdf", "contract", note="n" * 501).json()["errors"] == {"note": "Keep the note to 500 characters."}
    assert file_on(client, b, "lease.pdf", "passport").status_code == 422, "an identity paper is not a building's document"
    assert file_on(client, b, "fake.docx", "contract", data=PDF, ctype=WORD).json()["errors"] == {"file": "The file's contents do not match its type."}
    assert sql("SELECT count(*) AS n FROM plenum_cafm.documents WHERE building_id = %s", b)[0]["n"] == sql(
        "SELECT count(*) AS n FROM plenum_cafm.documents WHERE building_id = %s AND file_name NOT IN ('lease.pdf', 'fake.docx')", b)[0]["n"], "a refused file leaves no row"

    r = file_on(client, b, "lease.pdf", "contract", note="Head lease, break clause on page 12")
    assert r.status_code == 200, r.text
    word = file_on(client, b, "fire-strategy.docx", "risk_assessment", data=DOCX, ctype=WORD)
    assert word.status_code == 200, word.text
    did = r.json()["result"]["document_id"]
    assert sql("SELECT doc_type, title, file_name, building_id::text AS b, sensitivity, blob_url FROM plenum_cafm.documents WHERE document_id = %s", did)[0] == {
        "doc_type": "contract", "title": "Head lease, break clause on page 12", "file_name": "lease.pdf", "b": b, "sensitivity": "internal", "blob_url": f"/api/files/{did}"}

    docs = client.get(f"/api/buildings/{b}/documents").json()["documents"]
    mine = {d["n"]: d for d in docs}
    assert (mine["lease.pdf"]["kind"], mine["lease.pdf"]["title"], mine["lease.pdf"]["url"]) == ("Contract", "Head lease, break clause on page 12", f"/api/files/{did}")
    assert (mine["fire-strategy.docx"]["kind"], mine["fire-strategy.docx"]["title"]) == ("Risk assessment / method statement", "fire-strategy.docx"), "no note: the file's name"
    assert len(docs) == len(before["documents"]) + 2
    assert client.get(f"/api/files/{did}").content == PDF

    undo(client, r.json())
    assert "lease.pdf" not in {d["n"] for d in client.get(f"/api/buildings/{b}/documents").json()["documents"]}
    undo(client, word.json())


def test_a_buildings_documents_show_what_hoistra_filed_and_hide_what_is_not_a_document(client, ids):
    b = ids["b2"]
    rows = [("service_contract", "Lift maintenance agreement", "lift.pdf", "https://store.example/c/lift.pdf", "internal"),
            ("compliance_certificate", None, "eicr.pdf", None, None),
            ("passport", "Passport", "passport.pdf", "https://store.example/c/p.pdf", "personal"),
            ("update", "site photo", "photo.png", "/api/files/x", "internal"),
            ("wo:permit", "Permit", "permit.pdf", "/api/files/y", "internal")]
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        for t, title, name, url, sens in rows:
            c.execute("INSERT INTO plenum_cafm.documents (building_id, doc_type, title, file_name, blob_url, uploaded_at, organization_id, sensitivity) "
                      "VALUES (%s, %s, %s, %s, %s, now(), '00000000-0000-4000-8000-000000000001', %s)", (b, t, title, name, url, sens))
    try:
        docs = {d["n"]: d for d in client.get(f"/api/buildings/{b}/documents").json()["documents"]}
        assert (docs["lift.pdf"]["kind"], docs["lift.pdf"]["url"]) == ("Contract", "hoistra"), "Hoistra's own name for a contract; its address stays on the server"
        assert (docs["eicr.pdf"]["kind"], docs["eicr.pdf"]["url"]) == ("Compliance certificate", ""), "a record with no stored file"
        assert not {"passport.pdf", "photo.png", "permit.pdf"} & set(docs)
    finally:
        with psycopg.connect(TEST_URL, autocommit=True) as c:
            c.execute("DELETE FROM plenum_cafm.documents WHERE building_id = %s AND file_name = ANY(%s)", (b, [r[2] for r in rows]))


def test_a_buildings_documents_keep_to_the_person(client, boot, ids):
    b = ids["b1"]
    tech = technician_headers(boot)
    assert file_on(client, b, "plan.pdf", "drawing", headers=tech).status_code == 403, "a technician works jobs; filing is not theirs"
    assert client.get("/api/buildings/00000000-0000-4000-8000-00000000dead/documents").status_code == 404
    assert client.get("/api/buildings/not-an-id/documents").status_code == 404
    assert client.get(f"/api/buildings/{b}/documents", headers={"Authorization": ""}).status_code == 401


# ------------------------------------------------------------------ a new asset's documents
def test_a_new_asset_brings_its_documents_and_notes_in_the_same_change(client, boot, ids):
    manual, photo = upload(client, "ahu-manual.pdf"), upload(client, "nameplate.png")
    r = client.post("/api/records/asset", json={"data": {"name": "AHU-9 Air handling unit", "building": ids["b1"], "tag": "AHU-9"},
                                               "attachments": [{"document_id": manual["document_id"], "kind": "Manual", "description": "Filter change is section 4"},
                                                               {"document_id": photo["document_id"], "kind": "Photo"}]})
    assert r.status_code == 200, r.text
    a = r.json()["result"]
    assert [(d["kind"], d["title"], d["n"]) for d in a["docs"]] == [("Manual", "Filter change is section 4", "ahu-manual.pdf"), ("Photo", "Photo", "nameplate.png")]
    assert sql("SELECT doc_type, title FROM plenum_cafm.documents WHERE document_id = %s", manual["document_id"])[0] == {"doc_type": "asset:Manual", "title": "Filter change is section 4"}
    on_building = {d["n"]: d["kind"] for d in client.get(f"/api/buildings/{ids['b1']}/documents").json()["documents"]}
    assert on_building["ahu-manual.pdf"] == "Manual", "an asset's document also lists on its building"

    bad = client.post("/api/records/asset", json={"data": {"name": "Bad paper unit", "building": ids["b1"]},
                                                 "attachments": [{"document_id": manual["document_id"], "kind": "Brochure"}]})
    assert bad.status_code == 422 and "kind" in bad.json()["errors"]
    long = client.post("/api/records/asset", json={"data": {"name": "Bad paper unit", "building": ids["b1"]},
                                                  "attachments": [{"document_id": manual["document_id"], "kind": "Manual", "description": "n" * 501}]})
    assert long.json()["errors"] == {"description": "Keep the note to 500 characters."}
    assert not find(boot(), "assets", name="Bad paper unit"), "nothing is saved when a document is wrong"

    undo(client, r.json())
    assert not find(boot(), "assets", id=a["id"]) and not sql("SELECT 1 FROM plenum_cafm.asset_documents WHERE asset_id = %s", a["id"])


@pytest.mark.parametrize("name,ctype,data,ok", [("notes.docx", WORD, DOCX, True), ("book.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", DOCX, True),
                                               ("run.exe", "application/octet-stream", b"MZ", False)])
def test_word_and_excel_files_are_taken_and_programs_are_not(client, name, ctype, data, ok):
    r = client.post("/api/files", files={"file": (name, data, ctype)})
    assert (r.status_code == 200) is ok, r.text
    if not ok:
        assert "Word or Excel" in r.json()["errors"]["file"]


# ------------------------------------------------------------------ a work order: edited until it is done, and its SOP
def test_a_finished_work_order_is_not_edited_and_whoever_does_the_work_may_write_its_sop(client, boot, ids):
    from test_status_and_documents import act, new_wo, proof_of
    lee = find(boot(), "people", name="Lee Morgan")
    w = new_wo(client, ids, title="Check riser damper", assignee=lee["id"])
    assert act(client, "approve-wo", id=w["id"]).status_code == 200 and act(client, "start-wo", id=w["id"]).status_code == 200
    assert client.patch(f"/api/records/wo/{w['id']}", json={"data": {"description": "Riser 2A, level 6"}}).status_code == 200, "in progress: still edited"

    tech = technician_headers(boot)
    r = client.post("/api/sops", json={"data": {"name": "Riser damper check", "steps": [{"text": "Open the access hatch"}, {"text": "Test the actuator"}]}}, headers=tech)
    assert r.status_code == 200, r.text
    sop = r.json()["result"]
    used = client.post(f"/api/sops/{sop['id']}/apply", json={"wo": w["id"]}, headers=tech)
    assert used.status_code == 200 and [x["t"] for x in used.json()["result"]["wo"]["tasks"]] == ["Open the access hatch", "Test the actuator"]
    assert client.patch(f"/api/sops/{sop['id']}", json={"data": {"name": "Changed", "steps": [{"text": "x"}]}}, headers=tech).status_code == 403, "editing the library stays with staff"
    assert client.delete(f"/api/sops/{sop['id']}", headers=tech).status_code == 403

    done = act(client, "complete-wo", id=w["id"], proof=proof_of(upload(client, "damper.pdf")))
    assert done.status_code == 200, done.text
    r = client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "Changed when done"}})
    assert r.status_code == 409 and "Reopen it first" in r.json()["message"]


# ------------------------------------------------------------------ editing a building
def test_editing_a_building_changes_only_what_was_changed_and_lets_old_gaps_stay(client, boot, ids):
    b = ids["b2"]
    was = client.get(f"/api/buildings/{b}/form").json()
    assert was["gfa_sqm"] == pytest.approx(64500 / 10.763910416709722, abs=0.06), "square metres, like Add building"
    same = client.patch(f"/api/buildings/{b}", json={"data": was, "updated_at": was["updated_at"]})
    assert same.status_code == 200 and same.json()["result"]["changed"] == [], same.text

    gap = was | {"metering_granularity": "", "use_mix": []}
    r = client.patch(f"/api/buildings/{b}", json={"data": gap | {"gfa_sqm": "7000", "postcode": "LS1 4AP", "use_mix": was["use_mix"], "metering_granularity": was["metering_granularity"]}, "updated_at": was["updated_at"]})
    assert r.status_code == 200 and r.json()["result"]["changed"] == ["gfa_sqm", "postcode"], r.text
    row = sql("SELECT gross_area_sqft, raw_metadata FROM plenum_cafm.buildings WHERE building_id = %s", b)[0]
    assert float(row["gross_area_sqft"]) == 75347.37 and row["raw_metadata"]["postcode"] == "LS1 4AP"
    stale = client.patch(f"/api/buildings/{b}", json={"data": was | {"name": "Other"}, "updated_at": was["updated_at"]})
    assert stale.status_code == 409 and "changed since you opened it" in stale.json()["message"]

    now = client.get(f"/api/buildings/{b}/form").json()
    bad = client.patch(f"/api/buildings/{b}", json={"data": now | {"name": " ", "floors": 900, "gfa_sqm": "", "building_code": "bg-110"}, "updated_at": now["updated_at"]}).json()["errors"]
    assert bad == {"name": "Name the building.", "floors": "Must be between 1 and 300.", "gfa_sqm": "Hoistra cannot empty a floor area. Enter the right one."}
    taken = client.patch(f"/api/buildings/{b}", json={"data": now | {"building_code": "bg-110"}, "updated_at": now["updated_at"]})
    assert taken.status_code == 422 and taken.json()["errors"] == {"building_code": "BG-110 already in use."}
    assert client.patch(f"/api/buildings/{b}", json={"data": now | {"name": "x"}}, headers=technician_headers(boot)).status_code == 403
    assert client.get("/api/buildings/00000000-0000-4000-8000-00000000dead/form").status_code == 404
    undo(client, r.json())
    assert client.get(f"/api/buildings/{b}/form").json()["gfa_sqm"] == was["gfa_sqm"]


def test_through_hoistra_an_edit_sends_the_changes_with_country_and_region_together(monkeypatch):
    from app import buildings, rules
    was = {"id": "b-1", "updated_at": "T1", "name": "Quay House", "country_code": "UK", "state": "London", "city": "London", "postcode": "", "use_type": "Commercial", "use_mix": [],
           "floors": 4, "gfa_sqm": 1000, "metering_granularity": "half-hourly", "building_code": "B-01", "site_id": "S1"}
    seen, answer = {}, {"status": 200, "body": {"ok": True, "warnings": ["Moved to a new location"]}}

    def fake(method, url, headers=None, timeout=None, **kw):
        seen.update(method=method, url=url, json=kw["json"])
        return httpx.Response(answer["status"], json=answer["body"])

    monkeypatch.setattr(httpx, "request", fake)
    go = lambda **d: buildings.hoistra_edit("tok", {}, "b-1", was, was | d, "T0", "asha.patel@example.com")  # noqa: E731
    assert go(state="Leeds", city="", site_id="")["changed"] == ["city", "country_code", "site_id", "state"]
    assert seen["method"] == "PATCH" and seen["url"].endswith("/api/energy/buildings/b-1")
    assert seen["json"] == {"country_code": "UK", "state": "Leeds", "city": "", "site_id": "", "updated_by": "asha.patel@example.com", "expected_updated_at": "T0"}
    seen.clear()
    assert go()["changed"] == [] and not seen, "nothing changed: Hoistra is not called, and its own metering word is left alone"
    answer.update(status=409, body={"errors": {"_": "changed"}, "current_updated_at": "T2"})
    with pytest.raises(rules.Refused, match="changed since you opened it"):
        go(name="New name")
    answer.update(status=400, body={"errors": {"region": "Too short."}})
    with pytest.raises(rules.ValidationError) as e:
        go(state="L")
    assert e.value.errors == {"state": "Too short."}
