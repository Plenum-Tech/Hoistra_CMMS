"""Work order approval flow, tickets, PPM end dates, completion proof, update files, asset and vendor documents.
Runs after test_flows.py on the same example company; each test makes the records it changes."""
import os

import psycopg
from psycopg.rows import dict_row

from conftest import TEST_URL, find


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def sql_write(q, *a):
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        c.execute(q, a)


def act(client, action_, headers=None, **body):
    return client.post(f"/api/actions/{action_}", json=body, headers=headers or {})


def upload(client, name="report.pdf"):
    data = b"%PDF-1.4\n%%EOF\n" if name.endswith(".pdf") else b"\x89PNG\r\n\x1a\n" + b"0" * 32
    r = client.post("/api/files", files={"file": (name, data, "application/pdf" if name.endswith(".pdf") else "image/png")})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def new_wo(client, ids, **data):
    r = client.post("/api/records/wo", json={"data": {"title": "Test job", "building": ids["b1"]} | data})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def undo(client, out):
    r = client.post(f"/api/undo/{out['undo']}")
    assert r.status_code == 200, r.text


def coolflow(boot):
    return find(boot(), "vendors", name="Coolflow Chillers")["id"]


def technician_headers(boot):
    """A signed-in technician (platform role 'user'), not an administrator."""
    from app import auth
    lee = find(boot(), "people", name="Lee Morgan")
    t = auth._local_tokens(lee["id"], os.environ["CMMS_JWT_SECRET"], "HS256")
    return {"Authorization": "Bearer " + t["access_token"]}


def proof_of(doc, kind="inspection_report", who="Vendor", **kw):
    return [{"document_id": doc["document_id"], "kind": kind, "reviewedBy": who} | kw]


# ---------------------------------------------------------------- work order status flow
def test_a_work_order_moves_through_approval_with_its_guards(client, boot, ids):
    v = coolflow(boot)
    tech = technician_headers(boot)
    w = new_wo(client, ids, vendor=v, status="Completed")
    assert w["status"] == "Awaiting approval", "a new work order always waits for approval, whatever status was sent"
    assert sql("SELECT status FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]["status"] == "pending_approval"

    r = client.patch(f"/api/records/wo/{w['id']}", json={"data": {"status": "Approved"}})
    assert r.status_code == 422 and "status" in r.json()["errors"], "the status is not a form field"
    assert client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "Test job, renamed"}}).status_code == 200, "editable while it waits"

    r = act(client, "approve-wo", headers=tech, id=w["id"])
    assert r.status_code == 403, "only an administrator approves"
    r = act(client, "approve-wo", id=w["id"])
    assert r.status_code == 200, r.text
    assert r.json()["result"]["wo"]["status"] == "Approved"
    row = sql("SELECT status, approved_at FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]
    assert row["status"] == "open" and row["approved_at"]
    h = sql("SELECT old_status, new_status FROM plenum_cafm.work_order_history WHERE work_order_id = %s ORDER BY changed_at DESC, notes LIMIT 1", w["id"])[0]
    assert h == {"old_status": "pending_approval", "new_status": "open"}
    assert act(client, "approve-wo", id=w["id"]).status_code == 409

    r = client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "Changed after approval", "description": "Access is from the service yard"}})
    assert r.status_code == 200 and r.json()["result"]["title"] == "Changed after approval", "an approved order can still be edited"
    assert r.json()["result"]["status"] == "Approved", "editing does not send it back for approval"
    other = next(v for v in boot()["records"]["vendors"] if v["id"] != w.get("vendor") and not v.get("retired"))
    r = client.patch(f"/api/records/wo/{w['id']}", json={"data": {"vendor": other["id"]}})
    assert r.status_code == 422 and "Reassign" in r.json()["errors"]["vendor"], "who does the work changes through Reassign once approved"
    assert client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "Test job", "vendor": w.get("vendor") or ""}}).status_code == 200, "the same vendor sent back is no change"
    lee = find(boot(), "people", name="Lee Morgan")
    assert act(client, "assign-wo", id=w["id"], assignee=lee["id"]).status_code == 200, "an approved order can still be reassigned"

    assert act(client, "complete-wo", id=w["id"], proof=[]).status_code == 422
    assert act(client, "start-wo", id=w["id"]).status_code == 200
    assert find(boot(), "wos", id=w["id"])["status"] == "In progress"
    assert act(client, "start-wo", id=w["id"]).status_code == 409
    assert act(client, "reject-wo", id=w["id"], why="Not needed").status_code == 409, "work under way is not rejected"

    doc = upload(client, "service-report.pdf")
    r = act(client, "complete-wo", id=w["id"])
    assert r.status_code == 422 and "proof" in r.json()["errors"], "completing needs proof"
    assert act(client, "complete-wo", id=w["id"], proof=proof_of(doc, kind="selfie")).json()["errors"]["proof"]
    assert act(client, "complete-wo", id=w["id"], proof=proof_of(doc, who="Tenant")).json()["errors"]["proof"]
    r = act(client, "complete-wo", id=w["id"], proof=proof_of(doc))
    assert r.status_code == 200, r.text
    assert r.json()["result"]["wo"]["status"] == "Completed"
    assert act(client, "assign-wo", id=w["id"], vendor=v).status_code == 409, "a completed order is not reassigned"
    assert act(client, "start-wo", id=w["id"]).status_code == 409

    assert act(client, "reopen-wo", headers=tech, id=w["id"]).status_code == 403
    r = act(client, "reopen-wo", id=w["id"])
    assert r.status_code == 200 and r.json()["result"]["wo"]["status"] == "Awaiting approval"
    assert sql("SELECT status, completed_at FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0] == {"status": "pending_approval", "completed_at": None}
    assert act(client, "start-wo", id=w["id"]).status_code == 409, "it waits for approval again"

    assert act(client, "reject-wo", headers=tech, id=w["id"], why="Duplicate").status_code == 403
    r = act(client, "reject-wo", id=w["id"])
    assert r.status_code == 422 and "why" in r.json()["errors"], "a rejection needs a reason"
    r = act(client, "reject-wo", id=w["id"], why="Duplicate of another job")
    assert r.status_code == 200, r.text
    rec = r.json()["result"]["wo"]
    assert rec["status"] == "Rejected" and rec["rejectReason"] == "Duplicate of another job"
    assert sql("SELECT status, approval_type, solution FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0] == \
        {"status": "cancelled", "approval_type": "rejected", "solution": "Duplicate of another job"}
    assert act(client, "complete-wo", id=w["id"], proof=proof_of(doc)).status_code == 409
    assert act(client, "assign-wo", id=w["id"], vendor=v).status_code == 409
    r = client.patch(f"/api/records/wo/{w['id']}", json={"data": {"title": "x"}})
    assert r.status_code == 409 and "Reopen" in r.json()["message"]

    r = act(client, "reopen-wo", id=w["id"])
    assert r.status_code == 200 and r.json()["result"]["wo"]["rejectReason"] == ""
    assert sql("SELECT status, approval_type, solution FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0] == \
        {"status": "pending_approval", "approval_type": None, "solution": None}
    assert act(client, "set-wo-status", id=w["id"], status="Approved").status_code == 409, "the old status action is gone"


def test_approving_needs_someone_to_do_the_work(client, ids):
    w = new_wo(client, ids)
    r = act(client, "approve-wo", id=w["id"])
    assert r.status_code == 422 and r.json()["errors"]["vendor"] == "Assign a vendor, a technician or a team before approving."
    team = client.post("/api/records/team", json={"data": {"name": "Day shift"}}).json()["result"]
    assert act(client, "assign-wo", id=w["id"], team=team["id"]).status_code == 200
    assert act(client, "approve-wo", id=w["id"]).status_code == 200, "a team is enough"


def test_approving_a_blocked_vendor_needs_a_reason_and_records_the_override(client, boot, ids):
    v = client.post("/api/records/vendor", json={"data": {"name": "Brightline Electrical", "trade": "Electrical"}}).json()["result"]
    w = new_wo(client, ids, vendor=v["id"])
    r = client.post("/api/records/cert", json={"data": {"type": "NICEIC registration", "holder": "Vendor", "vendor": v["id"], "certNo": "NIC-1",
                                                        "issued": "2025-01-01", "expires": "2026-06-30"}})
    assert r.status_code == 200, r.text
    r = act(client, "approve-wo", id=w["id"])
    assert r.status_code == 422 and "is blocked" in r.json()["errors"]["vendor"]
    out = act(client, "approve-wo", id=w["id"], why="Only firm on site today").json()
    rec = out["result"]["wo"]
    assert rec["status"] == "Approved" and rec["override"]["why"] == "Only firm on site today"
    assert sql("SELECT approval_type, special_requirements FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0] == \
        {"approval_type": "blocked_vendor_override", "special_requirements": "Only firm on site today"}
    undo(client, out)
    row = sql("SELECT status, approval_type, special_requirements, approved_at FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]
    assert row == {"status": "pending_approval", "approval_type": None, "special_requirements": None, "approved_at": None}, "Undo takes the approval back"
    assert not sql("SELECT 1 FROM plenum_cafm.work_order_history WHERE work_order_id = %s AND new_status = 'open'", w["id"])


def test_legacy_statuses_are_read_into_the_five_words(boot, ids):
    rows = {"on_hold": "Awaiting approval", "prepared": "Approved", "active": "In progress", "void": "Rejected", "done": "Completed"}
    made = []
    for raw in rows:
        r = sql("INSERT INTO plenum_cafm.work_orders (id, organization_id, title, status, conflict_flag, building_id, wo_type) "
                "VALUES (gen_random_uuid(), %s, %s, %s, false, %s, 'work_order') RETURNING id::text AS id", ids["org"], "Legacy " + raw, raw, ids["b2"])
        made.append(r[0]["id"])
    D = boot()
    for raw, word in rows.items():
        assert find(D, "wos", title="Legacy " + raw)["status"] == word, raw
    for i in made:
        sql_write("DELETE FROM plenum_cafm.work_orders WHERE id = %s", i)


def test_reject_and_complete_with_proof_are_undone_in_one_step(client, boot, ids):
    v = coolflow(boot)
    w = new_wo(client, ids, vendor=v)
    assert act(client, "approve-wo", id=w["id"]).status_code == 200
    report, photo = upload(client, "inspection.pdf"), upload(client, "after.png")
    out = act(client, "complete-wo", id=w["id"], proof=proof_of(report) + proof_of(photo, kind="photo", who="Facility manager", description="New belt fitted")).json()
    rec = out["result"]["wo"]
    assert [(a["kind"], a["title"]) for a in rec["attachments"]] == [("completion:inspection_report", "Inspection report — reviewed by Vendor"),
                                                                     ("completion:photo", "New belt fitted — reviewed by Facility manager")]
    rows = sql("SELECT document_id::text AS d, file_url FROM plenum_cafm.work_order_attachments WHERE work_order_id = %s ORDER BY uploaded_at", w["id"])
    assert {r["d"] for r in rows} == {report["document_id"], photo["document_id"]} and all(r["file_url"] == "/api/files/" + r["d"] for r in rows)
    assert sql("SELECT doc_type, title FROM plenum_cafm.documents WHERE document_id = %s", photo["document_id"])[0] == \
        {"doc_type": "completion:photo", "title": "New belt fitted — reviewed by Facility manager"}
    undo(client, out)
    assert sql("SELECT status FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]["status"] == "open"
    assert not sql("SELECT 1 FROM plenum_cafm.work_order_attachments WHERE work_order_id = %s", w["id"])
    assert sql("SELECT doc_type, title FROM plenum_cafm.documents WHERE document_id = %s", photo["document_id"])[0] == {"doc_type": "attachment", "title": "after.png"}

    out = act(client, "reject-wo", id=w["id"], why="Vendor cannot attend").json()
    assert out["result"]["wo"]["status"] == "Rejected"
    undo(client, out)
    assert sql("SELECT status, approval_type, solution FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0] == \
        {"status": "open", "approval_type": None, "solution": None}


# ---------------------------------------------------------------- tickets
def new_ticket(client, ids, title, raised="2026-11-28T14:05:00+01:00"):
    r = client.post("/api/records/request", json={"data": {"title": title, "building": ids["b1"], "raisedBy": "Reception", "raised": raised}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_a_ticket_has_a_decision_and_closes_with_its_work(client, boot, ids):
    v = coolflow(boot)
    t = new_ticket(client, ids, "Leak under sink, Level 4")
    assert (t["decision"], t["status"], t["closed"], t["wo"]) == ("Pending", "Open", "", "")
    assert t["raised"] == "2026-11-28T13:05:00+00:00", "a full date-time is kept, in UTC"
    r = client.patch(f"/api/records/request/{t['id']}", json={"data": {"status": "Approved", "title": "Leak under sink, Level 4 kitchen"}})
    assert r.status_code == 200 and r.json()["result"]["decision"] == "Pending", "the form does not decide a ticket"
    assert new_ticket(client, ids, "Date only", raised="2026-11-29")["raised"] == "2026-11-29T00:00:00+00:00"

    r = act(client, "reject-request", id=t["id"], why="Landlord's repair")
    assert r.status_code == 200, r.text
    t2 = find(boot(), "requests", id=t["id"])
    assert (t2["decision"], t2["status"], t2["why"]) == ("Rejected", "Closed", "Landlord's repair") and t2["closed"].endswith("+00:00")
    assert sql("SELECT closed_at FROM plenum_cafm.work_orders WHERE id = %s", t["id"])[0]["closed_at"] is not None

    # approved → its work order is completed → the ticket closes; Undo reopens both
    t = new_ticket(client, ids, "Door closer broken, Level 2")
    w = act(client, "approve-request", id=t["id"], vendor=v).json()["result"]["wo"]
    assert w["status"] == "Approved" and find(boot(), "requests", id=t["id"])["wo"] == w["id"]
    out = act(client, "complete-wo", id=w["id"], proof=proof_of(upload(client, "door.png"), kind="photo")).json()
    t2 = find(boot(), "requests", id=t["id"])
    assert (t2["decision"], t2["status"]) == ("Approved", "Closed") and t2["closed"]
    undo(client, out)
    assert sql("SELECT closed_at FROM plenum_cafm.work_orders WHERE id = %s", t["id"])[0]["closed_at"] is None
    assert find(boot(), "requests", id=t["id"])["status"] == "Open"

    # approved → its work order is rejected → the ticket closes; reopening the work order opens it again
    t = new_ticket(client, ids, "Blind stuck, Level 6")
    w = act(client, "approve-request", id=t["id"], vendor=v).json()["result"]["wo"]
    out = act(client, "reject-wo", id=w["id"], why="Tenant fixed it").json()
    assert find(boot(), "requests", id=t["id"])["status"] == "Closed"
    undo(client, out)
    assert find(boot(), "requests", id=t["id"])["status"] == "Open", "Undo of the rejection reopens the ticket"
    act(client, "reject-wo", id=w["id"], why="Tenant fixed it")
    assert act(client, "reopen-wo", id=w["id"]).status_code == 200
    assert find(boot(), "requests", id=t["id"])["status"] == "Open"


# ---------------------------------------------------------------- PPM end date
def test_a_ppm_end_date_is_kept_and_stops_new_work(client, boot, ids):
    doc = upload(client, "boiler-schedule.pdf")
    r = client.post("/api/records/ppm", json={"data": {"title": "BLR-1 annual service", "asset": ids["a5"], "frequency": "Annual", "nextDue": "2026-11-20",
                                                       "endsOn": "2026-11-30", "file": doc["document_id"]}})
    assert r.status_code == 200, r.text
    p = r.json()["result"]
    assert p["endsOn"] == "2026-11-30" and p["document"] == {"id": doc["document_id"], "n": "boiler-schedule.pdf", "url": doc["url"]}
    rows = sql("SELECT trigger_type, next_due_date::text AS d FROM plenum_cafm.schedule_triggers WHERE maintenance_plan_id = %s", p["id"])
    assert rows == [{"trigger_type": "cmms_ends_on", "d": "2026-11-30"}]
    assert sql("SELECT document_id::text AS d FROM plenum_cafm.maintenance_plans WHERE id = %s", p["id"])[0]["d"] == doc["document_id"]
    D = boot()
    assert find(D, "ppm", id=p["id"])["endsOn"] == "2026-11-30"

    r = act(client, "raise-ppm", id=p["id"])
    assert r.status_code == 409 and r.json()["message"] == "This PPM ended on 2026-11-30, so it raises no more work orders."
    assert client.post("/api/records/ppm", json={"data": {"title": "x", "asset": ids["a5"], "frequency": "Annual", "nextDue": "2026-12-20",
                                                         "file": "00000000-0000-4000-8000-00000000dead"}}).status_code == 422

    out = client.patch(f"/api/records/ppm/{p['id']}", json={"data": {"endsOn": "2027-06-30"}}).json()
    assert out["result"]["endsOn"] == "2027-06-30"
    assert [r["d"] for r in sql("SELECT next_due_date::text AS d FROM plenum_cafm.schedule_triggers WHERE maintenance_plan_id = %s", p["id"])] == ["2027-06-30"]
    undo(client, out)
    assert find(boot(), "ppm", id=p["id"])["endsOn"] == "2026-11-30", "Undo puts the old end date back"

    out = client.patch(f"/api/records/ppm/{p['id']}", json={"data": {"endsOn": ""}}).json()
    assert out["result"]["endsOn"] == "" and not sql("SELECT 1 FROM plenum_cafm.schedule_triggers WHERE maintenance_plan_id = %s", p["id"])
    r = act(client, "raise-ppm", id=p["id"])
    assert r.status_code == 200 and r.json()["result"]["wo"]["status"] == "Awaiting approval"
    undo(client, r.json())
    undo(client, out)

    out = client.delete(f"/api/records/ppm/{p['id']}")
    assert out.status_code == 200, out.text
    assert not sql("SELECT 1 FROM plenum_cafm.schedule_triggers WHERE maintenance_plan_id = %s", p["id"]), "its end date goes with it"
    undo(client, out.json())
    assert find(boot(), "ppm", id=p["id"])["endsOn"] == "2026-11-30"


def test_a_ppm_with_another_schedule_trigger_is_not_deleted(client, ids):
    p = client.post("/api/records/ppm", json={"data": {"title": "Pump PPM", "asset": ids["a5"], "frequency": "Monthly", "nextDue": "2026-12-20"}}).json()["result"]
    sql_write("INSERT INTO plenum_cafm.schedule_triggers (id, maintenance_plan_id, trigger_type, interval_value, interval_unit) "
              "VALUES (gen_random_uuid(), %s, 'time', 30, 'days')", p["id"])
    r = client.delete(f"/api/records/ppm/{p['id']}")
    assert r.status_code == 409 and "schedule triggers" in r.json()["message"]


# ---------------------------------------------------------------- updates and papers on a work order
def test_an_update_carries_files(client, boot, ids):
    w = new_wo(client, ids, vendor=coolflow(boot))
    assert act(client, "add-update", id=w["id"]).json()["errors"]["t"]
    a, b = upload(client, "leak-1.png"), upload(client, "leak-2.pdf")
    out = act(client, "add-update", id=w["id"], text="Found the leak at the valve.", attachments=[{"document_id": a["document_id"]}, {"document_id": b["document_id"]}]).json()
    u = client.get(f"/api/records/wo/{w['id']}").json()
    assert u["updates"][-1]["t"] == "Found the leak at the valve."
    assert u["updates"][-1]["files"] == [{"n": "leak-1.png", "url": a["url"], "kind": "update"}, {"n": "leak-2.pdf", "url": b["url"], "kind": "update"}]
    assert u["attachments"] == [], "update files are not the order's papers"
    c = sql("SELECT comment FROM plenum_cafm.work_order_comments WHERE work_order_id = %s", w["id"])[0]["comment"]
    assert c == f"Found the leak at the valve.\n[attachment:{a['document_id']}]\n[attachment:{b['document_id']}]"
    assert sql("SELECT doc_type FROM plenum_cafm.documents WHERE document_id = %s", a["document_id"])[0]["doc_type"] == "update"
    assert len(sql("SELECT 1 FROM plenum_cafm.work_order_attachments WHERE work_order_id = %s", w["id"])) == 2
    r = act(client, "add-update", id=w["id"], attachments=[{"document_id": upload(client, "only.png")["document_id"]}])
    assert r.status_code == 200 and r.json()["result"]["wo"]["updates"][-1]["t"] == "", "a file alone is an update"
    undo(client, r.json())
    undo(client, out)
    assert not sql("SELECT 1 FROM plenum_cafm.work_order_comments WHERE work_order_id = %s", w["id"])
    assert not sql("SELECT 1 FROM plenum_cafm.work_order_attachments WHERE work_order_id = %s", w["id"])
    assert sql("SELECT doc_type FROM plenum_cafm.documents WHERE document_id = %s", a["document_id"])[0]["doc_type"] == "attachment"


def test_a_new_work_order_brings_its_papers_in_the_same_change(client, boot, ids):
    permit, police = upload(client, "permit.pdf"), upload(client, "police.pdf")
    r = client.post("/api/records/wo", json={"data": {"title": "Roof access works", "building": ids["b1"]},
                                            "attachments": [{"document_id": permit["document_id"], "kind": "permit", "description": "Roof access permit"},
                                                            {"document_id": police["document_id"], "kind": "police_clearance"}]})
    assert r.status_code == 200, r.text
    out, w = r.json(), r.json()["result"]
    assert [(a["kind"], a["title"], a["n"]) for a in w["attachments"]] == [("wo:permit", "Roof access permit", "permit.pdf"),
                                                                          ("wo:police_clearance", "Police clearance", "police.pdf")]
    r = client.post("/api/records/wo", json={"data": {"title": "Bad paper", "building": ids["b1"]}, "attachments": [{"document_id": permit["document_id"], "kind": "visa"}]})
    assert r.status_code == 422 and "kind" in r.json()["errors"]
    assert not find(boot(), "wos", title="Bad paper"), "nothing is saved when a paper is wrong"
    undo(client, out)
    assert not find(boot(), "wos", id=w["id"]) and not sql("SELECT 1 FROM plenum_cafm.work_order_attachments WHERE work_order_id = %s", w["id"])


# ---------------------------------------------------------------- asset documents
def test_asset_documents_by_kind(client, boot, ids):
    a = client.post("/api/records/asset", json={"data": {"name": "PV-1 Pressure vessel", "building": ids["b2"], "tag": "PV-1"}}).json()["result"]
    cert_doc, warranty_doc, sheet = upload(client, "PV-1-scheme.pdf"), upload(client, "PV-1-warranty.pdf"), upload(client, "PV-1-spec.pdf")
    assert act(client, "attach-asset-doc", id=a["id"], document_id=sheet["document_id"], kind="Brochure").json()["errors"]["kind"]
    assert act(client, "attach-asset-doc", id=a["id"], document_id=sheet["document_id"], kind="Certificate", certType="Made up").json()["errors"]["certType"]

    out_c = act(client, "attach-asset-doc", id=a["id"], document_id=cert_doc["document_id"], kind="Certificate", description="Written scheme of examination",
                expires="2027-05-01").json()
    c = out_c["result"]["cert"]
    assert (c["type"], c["holder"], c["building"], c["asset"], c["expires"], c["file"]) == \
        ("WSE", "Building", ids["b2"], a["id"], "2027-05-01", "PV-1-scheme.pdf")
    row = sql("SELECT document_id::text AS d, cert_scope FROM plenum_cafm.compliance_certificates WHERE id = %s", c["id"])[0]
    assert row == {"d": cert_doc["document_id"], "cert_scope": "Building"}
    out_w = act(client, "attach-asset-doc", id=a["id"], document_id=warranty_doc["document_id"], kind="Warranty document", expires="2028-01-31").json()
    assert sql("SELECT warranty_expiry::text AS w FROM plenum_cafm.assets WHERE id = %s", a["id"])[0]["w"] == "2028-01-31"
    out_s = act(client, "attach-asset-doc", id=a["id"], document_id=sheet["document_id"], kind="Spec sheet").json()

    D = boot()
    rec = find(D, "assets", id=a["id"])
    assert rec["warranty"] == "2028-01-31"
    assert [(d["kind"], d["title"], d["expires"], d["n"]) for d in rec["docs"]] == [
        ("Certificate", "Written scheme of examination", "2027-05-01", "PV-1-scheme.pdf"),
        ("Warranty document", "Warranty document", "2028-01-31", "PV-1-warranty.pdf"),
        ("Spec sheet", "Spec sheet", "", "PV-1-spec.pdf")]
    assert rec["docs"][0]["url"] == cert_doc["url"] and rec["docs"][0]["docId"] == cert_doc["document_id"]
    assert find(D, "certs", id=c["id"])["asset"] == a["id"], "the certificate is in Compliance"
    assert sql("SELECT doc_type, title FROM plenum_cafm.documents WHERE document_id = %s", cert_doc["document_id"])[0] == \
        {"doc_type": "asset:Certificate", "title": "Written scheme of examination"}

    assert client.delete(f"/api/records/asset/{a['id']}").status_code == 409, "its certificate still links to it"
    undo(client, out_c)
    assert not sql("SELECT 1 FROM plenum_cafm.compliance_certificates WHERE id = %s", c["id"])
    assert len(find(boot(), "assets", id=a["id"])["docs"]) == 2
    undo(client, out_s)
    undo(client, out_w)
    assert sql("SELECT warranty_expiry FROM plenum_cafm.assets WHERE id = %s", a["id"])[0]["warranty_expiry"] is None
    out_w = act(client, "attach-asset-doc", id=a["id"], document_id=warranty_doc["document_id"], kind="Warranty document", expires="2028-01-31").json()
    r = client.delete(f"/api/records/asset/{a['id']}")
    assert r.status_code == 200, "its documents go with it"
    assert not sql("SELECT 1 FROM plenum_cafm.asset_documents WHERE asset_id = %s", a["id"])
    undo(client, r.json())
    assert len(find(boot(), "assets", id=a["id"])["docs"]) == 1


# ---------------------------------------------------------------- vendor documents
def test_vendor_contracts_and_documents(client, boot, ids):
    v = client.post("/api/records/vendor", json={"data": {"name": "Riverside Plumbing", "trade": "Plumbing"}}).json()["result"]
    assert act(client, "add-vendor-contract", id=v["id"]).json()["errors"]["name"]
    assert act(client, "add-vendor-contract", id=v["id"], name="PPM", start="2026-12-01", end="2026-01-01").json()["errors"]["end"]
    assert act(client, "add-vendor-contract", id=v["id"], name="PPM", value="lots").json()["errors"]["value"]
    pdf = upload(client, "plumbing-contract.pdf")
    out_c = act(client, "add-vendor-contract", id=v["id"], name="Plumbing PPM 2027", start="2027-01-01", end="2027-12-31", value="12,000.50",
                document_id=pdf["document_id"]).json()
    rec = out_c["result"]["vendor"]
    assert rec["contracts"] == [{"id": rec["contracts"][0]["id"], "name": "Plumbing PPM 2027", "start": "2027-01-01", "end": "2027-12-31", "value": 12000.5, "country": "",
                                 "url": pdf["url"], "status": "active"}]
    row = sql("SELECT organization_id::text AS o, vendor_id::text AS v, contract_name, contract_value::text AS val, contract_document, status "
              "FROM plenum_cafm.vendor_contracts WHERE vendor_id = %s", v["id"])[0]
    assert row == {"o": ids["org"], "v": v["id"], "contract_name": "Plumbing PPM 2027", "val": "12000.50", "contract_document": pdf["url"], "status": "active"}

    other = upload(client, "insurance-schedule.pdf")
    out_d = act(client, "add-vendor-doc", id=v["id"], document_id=other["document_id"], name="Insurance schedule").json()
    d = find(boot(), "vendors", id=v["id"])["docs"]
    assert [(x["docId"], x["n"], x["name"], x["url"]) for x in d] == [(other["document_id"], "insurance-schedule.pdf", "Insurance schedule", other["url"])]
    row = sql("SELECT document_kind, relationship, blob_url, linked_by::text AS by, linked_at IS NOT NULL AS at FROM plenum_cafm.contract_documents WHERE vendor_id = %s", v["id"])[0]
    assert row == {"document_kind": "other", "relationship": "vendor_document", "blob_url": other["url"], "by": ids["admin"], "at": True}

    r = client.delete(f"/api/records/vendor/{v['id']}")
    assert r.status_code == 409 and "vendor contracts" in r.json()["message"], "a vendor with contracts is not deleted"
    undo(client, out_c)
    assert not sql("SELECT 1 FROM plenum_cafm.vendor_contracts WHERE vendor_id = %s", v["id"])
    r = client.delete(f"/api/records/vendor/{v['id']}")
    assert r.status_code == 200, "a document the CMMS linked goes with the vendor"
    assert not sql("SELECT 1 FROM plenum_cafm.contract_documents WHERE vendor_id = %s", v["id"])
    undo(client, r.json())
    undo(client, out_d)
    assert find(boot(), "vendors", id=v["id"])["docs"] == []
