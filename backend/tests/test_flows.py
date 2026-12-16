"""End-to-end rules through the HTTP API, against the local copy of the UDR."""
import psycopg
from psycopg.rows import dict_row

from conftest import TEST_URL, find


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def act(client, name, **body):
    r = client.post(f"/api/actions/{name}", json=body)
    return r


def upload(client, name="report.pdf"):
    data = b"%PDF-1.4\n%%EOF\n" if name.endswith(".pdf") else b"\x89PNG\r\n\x1a\n" + b"0" * 32
    r = client.post("/api/files", files={"file": (name, data, "application/pdf" if name.endswith(".pdf") else "image/png")})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_needs_a_session(client):
    assert client.get("/api/bootstrap", headers={"Authorization": ""}).status_code == 401
    assert client.get("/api/bootstrap", headers={"Authorization": "Bearer forged"}).status_code == 401


def test_bootstrap_reads_the_udr_tables(boot, ids):
    D = boot()
    assert D["today"] == "2026-12-01"
    assert {b["name"] for b in D["records"]["buildings"]} == {"Bishopsgate Tower", "Aire Mill Court"}
    a1 = find(D, "assets", id=ids["a1"])
    assert a1["tag"] == "AHU-3" and a1["building"] == ids["b1"] and a1["category"] == "HVAC" and a1["location"] == "Plant room, Level B2"
    assert find(D, "parts", id=ids["p11"])["asset"] == ids["a1"], "a part fits its asset through the asset's BOM group"
    m = find(D, "meters", id=ids["m21"])
    assert len(m["readings"]) == 12 and m["readings"][-1] > m["readings"][0] * 1.3
    w = find(D, "wos", id=ids["w1"])
    assert w["ref"].startswith("WO-") and len(w["tasks"]) == 5, "wo_code comes from the database sequence; checklist tasks are work_order_tasks"
    assert [find(D, "wos", id=ids[k])["status"] for k in ("w1", "w2", "w3")] == ["Awaiting approval", "Approved", "In progress"]
    assert w["attachments"] == [] and "files" not in w and w["rejectReason"] == ""
    assert len(D["records"]["requests"]) == 1
    t = D["records"]["requests"][0]
    assert (t["decision"], t["status"], t["closed"], t["wo"]) == ("Pending", "Open", "", "")
    assert t["raised"] == "2026-11-30T09:30:00+00:00", "a ticket keeps the time it was reported"
    assert all(a["docs"] == [] for a in D["records"]["assets"]) and all(v["contracts"] == [] and v["docs"] == [] for v in D["records"]["vendors"])
    assert all(p["endsOn"] == "" and p["document"] is None for p in D["records"]["ppm"])
    assert "status" not in D["spec"]["labels"]["request"] and D["spec"]["labels"]["ppm"]["endsOn"] == "Ends on"


def test_building_scope(boot, ids):
    D = boot(ids["b2"])
    assert [a["tag"] for a in D["records"]["assets"]] == ["BLR-1"]
    assert all(w["building"] == ids["b2"] for w in D["records"]["wos"])


def test_blocked_vendor_needs_a_reason_and_the_reason_is_kept(client, boot, ids):
    r = client.post("/api/records/wo", json={"data": {"title": "Check AHU-3 vibration", "building": ids["b1"], "asset": ids["a1"], "vendor": ids["v1"]}})
    assert r.status_code == 422 and "blocked" in r.json()["errors"]["vendor"]
    r = client.post("/api/records/wo", json={"data": {"title": "Check AHU-3 vibration", "building": ids["b1"], "asset": ids["a1"], "vendor": ids["v1"]},
                                            "why": "Only firm with the part on the van"})
    assert r.status_code == 200, r.text
    w = r.json()["result"]
    assert w["override"]["why"] == "Only firm with the part on the van"
    row = sql("SELECT approval_type, special_requirements, status, priority FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]
    assert row == {"approval_type": "blocked_vendor_override", "special_requirements": "Only firm with the part on the van", "status": "pending_approval", "priority": "medium"}
    assert w["status"] == "Awaiting approval", "a new work order waits for approval"
    assert r.json()["undo"], "every write is undoable"
    log = sql("SELECT action_type, detail FROM plenum_cafm.ops_audit_log WHERE id = %s", r.json()["undo"])[0]
    assert log["action_type"] == "cmms.change" and any(x["t"] == "work_orders" for x in log["detail"]["rows"])


def test_undo_restores_and_refuses_when_the_record_moved_on(client, ids):
    r = client.post("/api/records/wo", json={"data": {"title": "Temporary job", "building": ids["b1"], "asset": ids["a2"] if "a2" in ids else ids["a1"]}})
    w, undo = r.json()["result"], r.json()["undo"]
    assert client.post(f"/api/undo/{undo}").status_code == 200
    assert not sql("SELECT 1 FROM plenum_cafm.work_orders WHERE id = %s", w["id"])
    assert client.post(f"/api/undo/{undo}").status_code == 409, "an undo cannot run twice"
    r = client.post("/api/records/wo", json={"data": {"title": "Second job", "building": ids["b1"]}})
    w, undo = r.json()["result"], r.json()["undo"]
    client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "Second job, renamed"}})
    r = client.post(f"/api/undo/{undo}")
    assert r.status_code == 409 and "changed after" in r.json()["message"]


def test_approving_a_request_asks_for_the_vendor_and_assigns_it(client, boot, ids):
    req = boot()["records"]["requests"][0]
    assert act(client, "approve-request", id=req["id"]).status_code == 422
    r = act(client, "approve-request", id=req["id"], vendor=ids["v1"])
    assert r.status_code == 422 and "blocked" in r.json()["errors"]["vendor"]
    r = act(client, "approve-request", id=req["id"], vendor=ids["v5"], priority="High")
    assert r.status_code == 200, r.text
    w = r.json()["result"]["wo"]
    assert w["vendor"] == ids["v5"] and w["request"] == req["id"] and w["priority"] == "High" and len(w["tasks"]) == 5
    assert w["status"] == "Approved", "approving the ticket is the decision, so its work order starts approved"
    row = sql("SELECT status, approved_at, solution, closed_at FROM plenum_cafm.work_orders WHERE id = %s", req["id"])[0]
    assert row["status"] == "closed" and row["approved_at"] and row["solution"] == "Converted to " + w["ref"] and row["closed_at"] is None
    t = find(boot(), "requests", id=req["id"])
    assert (t["decision"], t["status"], t["wo"]) == ("Approved", "Open", w["id"]), "the ticket stays open until its work order is done"
    assert sql("SELECT status, approved_at FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]["status"] == "open"


def test_meter_above_its_alert_level_raises_one_work_order(client, boot, ids):
    r = act(client, "raise-meter", id=ids["m21"])
    w = r.json()["result"]["wo"]
    assert w["meter"] == ids["m21"] and w["vendor"] == ids["v5"], "the blocked usual vendor is swapped for an approved one"
    assert act(client, "raise-meter", id=ids["m21"]).json()["result"]["existed"] is True
    r = act(client, "add-reading", id=ids["m21"], value=2400)
    assert r.json()["result"]["existed"] is True
    assert find(boot(), "meters", id=ids["m21"])["readings"][-1] == 2400


def test_statutory_task_completes_by_filing_the_certificate(client, boot, ids):
    D = boot()
    ppm = find(D, "ppm", statutory="Yes")
    r = act(client, "raise-ppm", id=ppm["id"])
    w = r.json()["result"]["wo"]
    assert w["status"] == "Awaiting approval", "a work order a rule raises waits for approval"
    assert act(client, "complete-wo", id=w["id"]).status_code == 409, "it cannot be completed before it is approved"
    assert act(client, "approve-wo", id=w["id"]).status_code == 200
    r = act(client, "complete-wo", id=w["id"])
    assert r.status_code == 422 and "certNo" in r.json()["errors"] and "proof" in r.json()["errors"]
    report = upload(client, "LOLER-report.pdf")
    r = act(client, "complete-wo", id=w["id"], certNo="LOL-L2-1226", expires="2027-06-01", note="All good", hours=2,
            proof=[{"document_id": report["document_id"], "kind": "inspection_report", "reviewedBy": "Vendor"}])
    assert r.status_code == 200, r.text
    assert r.json()["result"]["wo"]["status"] == "Completed"
    c = r.json()["result"]["cert"]
    assert c["type"] == "LOLER" and c["asset"] == ids["a3"] and c["wo"] == w["id"]
    D = boot()
    assert find(D, "certs", id=ids["c43"])["superseded"] == c["id"]
    assert find(D, "ppm", id=ppm["id"])["nextDue"] > ppm["nextDue"]
    row = sql("SELECT status, cert_scope, certificate_type_code FROM plenum_cafm.compliance_certificates WHERE id = %s", c["id"])[0]
    assert row == {"status": "Current", "cert_scope": "Building", "certificate_type_code": "LOLER"}


def test_recording_a_vendor_certificate_unblocks_the_vendor(client, boot, ids):
    D = boot()
    chas = find(D, "certs", vendor=ids["v1"], type="CHAS_SSIP")
    assert sql("SELECT block_state FROM plenum_cafm.vendors WHERE id = %s", ids["v1"])[0]["block_state"] in ("Clear", "Blocked", None)
    r = act(client, "record-renewal", id=chas["id"], certNo="")
    assert r.status_code == 422
    r = act(client, "record-renewal", id=chas["id"], certNo="CHAS-91004", expires="2027-11-30")
    assert r.status_code == 200, r.text
    assert r.json()["result"]["approvedAgain"] is True
    assert sql("SELECT block_state FROM plenum_cafm.vendors WHERE id = %s", ids["v1"])[0]["block_state"] == "Clear"
    assert find(boot(), "certs", id=chas["id"])["superseded"]


def test_failed_verification_blocks_the_vendor_in_hoistras_format(client, boot, ids):
    D = boot()
    c = find(D, "certs", vendor=ids["v5"], type="CHAS_SSIP")
    assert act(client, "verify-cert", id=c["id"], outcome="mismatch").status_code == 422, "a failed check needs a note"
    r = act(client, "verify-cert", id=c["id"], outcome="mismatch", note="Name on register differs")
    assert r.status_code == 200 and r.json()["result"]["blockedNow"] is True
    v = sql("SELECT raw_metadata->'verification' AS v FROM plenum_cafm.compliance_certificates WHERE id = %s", c["id"])[0]["v"]
    assert v["status"] == "human_mismatch" and v["verified"] is False and v["channel"] == "human" and v["human_note"] == "Name on register differs"
    assert sql("SELECT block_state FROM plenum_cafm.vendors WHERE id = %s", ids["v5"])[0]["block_state"] == "Blocked"
    act(client, "verify-cert", id=c["id"], outcome="confirmed")
    assert sql("SELECT block_state FROM plenum_cafm.vendors WHERE id = %s", ids["v5"])[0]["block_state"] == "Clear"


def test_parts_purchase_order_and_stock(client, boot, ids):
    D = boot()
    w3 = find(D, "wos", id=ids["w3"])
    assert w3["parts"] and w3["parts"][0]["used"] is False, "no stock, so the order waits for the part"
    po = find(D, "pos", part=ids["p14"])
    assert act(client, "receive-po", id=po["id"]).status_code == 409, "only an approved order can be received"
    assert act(client, "po-status", id=po["id"], status="Approved").status_code == 200
    r = act(client, "receive-po", id=po["id"])
    assert r.status_code == 200 and ids["w3"] in r.json()["result"]["waiting"]
    assert find(boot(), "parts", id=ids["p14"])["quantity"] == 2
    assert sql("SELECT stock_quantity FROM plenum_cafm.spare_parts WHERE id = %s", ids["p14"])[0]["stock_quantity"] == 2


def test_delete_refuses_linked_records(client, ids, boot):
    r = client.delete(f"/api/records/asset/{ids['a1']}")
    assert r.status_code == 409 and r.json()["refs"]
    r = client.post("/api/records/team", json={"data": {"name": "Night shift"}})
    t = r.json()["result"]
    assert client.delete(f"/api/records/team/{t['id']}").status_code == 200
    assert not find(boot(), "teams", id=t["id"])


def test_forms_check_their_fields(client, ids):
    r = client.post("/api/records/asset", json={"data": {"name": "Pump"}})
    assert r.status_code == 422 and "building" in r.json()["errors"]
    r = client.post("/api/records/cert", json={"data": {"type": "EICR", "holder": "Building", "building": ids["b1"], "issued": "2026-12-01", "expires": "2026-01-01"}})
    assert r.status_code == 422 and "expires" in r.json()["errors"]
    r = client.post("/api/records/part", json={"data": {"name": "Belt", "quantity": -3}})
    assert r.status_code == 422 and "quantity" in r.json()["errors"]
    r = client.post("/api/records/wo", json={"data": {"title": "X", "building": ids["b2"], "asset": ids["a1"]}})
    assert r.status_code == 422 and "another building" in r.json()["errors"]["asset"]


def test_import_cleans_values_links_and_undoes(client, boot, ids):
    headers = ["Asset name", "Asset code", "Building", "Maintained by", "Installation date", "Status"]
    rows = [["Cold water booster pump", "CWP-2", "Aire Mill Court", "Hydroflow Services", "05/12/2021", "in service"],
            ["BLR-1 Gas boiler", "BLR-1", "Aire Mill Court", "Apex Mechanical", "2016-10-03", "active"],
            ["", "X-9", "Aire Mill Court", "", "", ""],
            ["Duplicate", "CWP-2", "Aire Mill Court", "", "", ""]]
    r = client.post("/api/imports/preview", json={"name": "assets.csv", "headers": headers, "rows": rows})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["entity"] == "asset" and p["counts"]["merge"] == 1 and p["counts"]["skip"] == 2 and p["counts"]["create"] == 1
    assert p["rows"][0]["r"]["installed"] == "2021-12-05", "dates are read UK-first"
    assert p["rows"][0]["r"]["status"] == "Active"
    r = client.post("/api/imports", json={"name": "assets.csv", "headers": headers, "rows": rows})
    assert r.status_code == 200, r.text
    out, undo = r.json()["result"], r.json()["undo"]
    assert len(out["added"]) == 1 and len(out["updated"]) == 1 and out["stubs"][0]["e"] == "vendor"
    D = boot()
    cwp = find(D, "assets", tag="CWP-2")
    hydro = find(D, "vendors", name="Hydroflow Services")
    assert cwp["vendor"] == hydro["id"] and hydro["stub"] is True
    assert client.post(f"/api/undo/{undo}").status_code == 200
    D = boot()
    assert not find(D, "assets", tag="CWP-2") and not find(D, "vendors", name="Hydroflow Services")


def test_files_are_checked_stored_and_linked(client, boot, ids):
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    r = client.post("/api/files", files={"file": ("EICR.pdf", pdf, "application/pdf")}, data={"building": ids["b1"]})
    assert r.status_code == 200, r.text
    doc = r.json()["result"]
    assert client.get(doc["url"]).content == pdf
    r = client.post("/api/files", files={"file": ("fake.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 422
    r = client.post("/api/records/cert", json={"data": {"type": "EICR", "holder": "Building", "building": ids["b1"], "certNo": "EICR-NEW", "issued": "2026-12-01",
                                                        "expires": "2031-12-01", "file": doc["document_id"]}})
    assert r.status_code == 200, r.text
    c = r.json()["result"]
    assert c["file"] == "EICR.pdf" and c["fileUrl"] == doc["url"]
    assert find(boot(), "certs", id=ids["c41"])["superseded"] == c["id"], "a newer EICR for the same building replaces the old one"


def test_files_attach_to_work_orders_and_certificates(client, boot, ids):
    pdf = b"%PDF-1.4\n%%EOF\n"
    doc = client.post("/api/files", files={"file": ("GS-new.pdf", pdf, "application/pdf")}).json()["result"]
    r = act(client, "attach-cert-file", id=ids["c44"], document_id=doc["document_id"])
    assert r.status_code == 200, r.text
    assert find(boot(), "certs", id=ids["c44"])["fileUrl"] == doc["url"]
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    photo = client.post("/api/files", files={"file": ("belt.png", png, "image/png")}).json()["result"]
    assert act(client, "attach-wo-file", id=ids["w1"], document_id=photo["document_id"]).status_code == 422, "a file on a work order says what it is"
    r = act(client, "attach-wo-file", id=ids["w1"], document_id=photo["document_id"], kind="permit", description="Hot works permit")
    assert r.status_code == 200, r.text
    att = client.get(f"/api/records/wo/{ids['w1']}").json()["attachments"]
    assert [(f["n"], f["kind"], f["title"], f["url"]) for f in att] == [("belt.png", "wo:permit", "Hot works permit", photo["url"])]
    assert sql("SELECT doc_type, title FROM plenum_cafm.documents WHERE document_id = %s", photo["document_id"])[0] == {"doc_type": "wo:permit", "title": "Hot works permit"}
    assert act(client, "attach-wo-file", id=ids["w1"], document_id="00000000-0000-4000-8000-00000000dead", kind="other").status_code == 422


def test_a_new_work_order_can_start_with_its_checklist_and_one_undo_takes_both(client, boot, ids):
    r = client.post("/api/records/wo", json={"data": {"title": "Belt check", "building": ids["b1"], "asset": ids["a1"], "vendor": ids["v5"]}, "checklist": True})
    assert r.status_code == 200, r.text
    w, undo = r.json()["result"], r.json()["undo"]
    assert len(find(boot(), "wos", id=w["id"])["tasks"]) == 5
    assert client.post(f"/api/undo/{undo}").status_code == 200
    assert not find(boot(), "wos", id=w["id"])


def test_local_sign_in_refreshes_like_hoistra(client):
    from conftest import PASSWORD
    r = client.post("/api/auth/login", json={"email": "asha.patel@example.com", "password": PASSWORD}, headers={"Authorization": ""})
    t = r.json()["tokens"]
    assert t["refresh_token"], "a reload signs back in with the refresh token"
    assert client.get("/api/bootstrap", headers={"Authorization": "Bearer " + t["refresh_token"]}).status_code == 401, "a refresh token is not an access token"
    r = client.post("/api/auth/refresh", json={"refresh_token": t["refresh_token"]}, headers={"Authorization": ""})
    assert r.status_code == 200, r.text
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer " + r.json()["tokens"]["access_token"]}).json()["email"] == "asha.patel@example.com"
    assert client.post("/api/auth/refresh", json={"refresh_token": t["access_token"]}, headers={"Authorization": ""}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": "forged"}, headers={"Authorization": ""}).status_code == 401


def test_assignee_goes_through_technicians_and_time_adds_up(client, boot, ids):
    D = boot()
    lee = find(D, "people", name="Lee Morgan")
    w = find(D, "wos", id=ids["w1"])
    r = act(client, "assign-wo", id=w["id"], assignee=lee["id"])
    assert r.status_code == 200, r.text
    row = sql("SELECT t.user_id::text AS u FROM plenum_cafm.work_orders w JOIN plenum_cafm.technicians t ON t.id = w.assigned_technician WHERE w.id = %s", w["id"])
    assert row and row[0]["u"] == lee["id"], "assigned_technician holds a technicians row for the person"
    assert find(boot(), "wos", id=w["id"])["assignee"] == lee["id"]
    assert act(client, "log-time", id=w["id"], hours=1.5).status_code == 200
    assert act(client, "log-time", id=w["id"], hours=2).status_code == 200
    rows = sql("SELECT hours_spent FROM plenum_cafm.work_order_users WHERE work_order_id = %s AND user_id = %s", w["id"], lee["id"])
    assert len(rows) == 1 and float(rows[0]["hours_spent"]) == 3.5, "one row per person per job (uq_wo_user); time adds to it"


def test_codes_are_unique_across_the_company(client, ids):
    r = client.post("/api/records/asset", json={"data": {"name": "Another AHU", "building": ids["b2"], "tag": "AHU-3"}})
    assert r.status_code == 422 and "company" in r.json()["errors"]["tag"]


def test_delete_refuses_when_hoistra_still_links_to_the_record(client, boot, ids):
    r = client.post("/api/records/asset", json={"data": {"name": "Spare pump", "building": ids["b2"], "tag": "SP-9"}})
    a = r.json()["result"]
    sql_write = psycopg.connect(TEST_URL, autocommit=True)
    sql_write.execute("INSERT INTO plenum_cafm.maintenance_history (id, asset_id) VALUES (gen_random_uuid(), %s)", (a["id"],))
    sql_write.close()
    r = client.delete(f"/api/records/asset/{a['id']}")
    assert r.status_code == 409 and "maintenance history" in r.json()["message"], r.text
    assert sql("SELECT 1 FROM plenum_cafm.assets WHERE id = %s", a["id"]), "nothing was deleted"
