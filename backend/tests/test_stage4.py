"""Home numbers and presence, and people profiles with private documents."""
import datetime

import psycopg
from psycopg.rows import dict_row

from conftest import TEST_URL, find
from test_roles import sign_in

ORG = "00000000-0000-4000-8000-000000000001"


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def sql_write(q, *a):
    with psycopg.connect(TEST_URL) as c:
        c.execute(q, a)


def upload(client, name, data, ctype, headers=None, private=False):
    r = client.post("/api/files", files={"file": (name, data, ctype)}, data={"private": "1"} if private else {}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()["result"]["document_id"]


PDF = b"%PDF-1.4\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


# ------------------------------------------------------------------ Home
def test_home_numbers_come_from_the_records(client, boot):
    h = client.get("/api/home")
    assert h.status_code == 200, h.text
    H = h.json()
    assert set(H["wo"]["byStatus"]) == {"Awaiting approval", "Approved", "In progress", "Completed", "Rejected"}
    assert len(H["wo"]["weeks"]) == 8 and all(set(w) == {"week", "raised", "completed"} for w in H["wo"]["weeks"])
    D = boot()
    active = [w for w in D["records"]["wos"] if w["status"] in ("Awaiting approval", "Approved", "In progress")]
    assert sum(H["wo"]["byStatus"][k] for k in ("Awaiting approval", "Approved", "In progress")) == len(active)
    assert H["tickets"]["pending"] == sum(1 for r in D["records"]["requests"] if r["decision"] == "Pending")
    assert set(H["certs"]) == {"valid", "attention", "expiredOrFailed"} and H["spend"]["month"] == "2026-12-01"


def test_presence_reads_shifts_and_availability(client, ids):
    from app import db, home
    from app.store import Store
    emp = []
    for i, n in enumerate(("Ana Reyes", "Ben Cole", "Cy Dunn")):
        with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
            emp.append(c.execute("INSERT INTO plenum_cafm.employees (organization_id, building_id, employee_code, full_name, job_title, staff_category, employment_status) "
                                 "VALUES (%s, %s, %s, %s, 'Concierge', 'front_of_house', 'active') RETURNING id::text AS id", (ORG, ids["b1"], f"E-{i}", n)).fetchone()["id"])
    with psycopg.connect(TEST_URL) as c:
        for e, a, b in ((emp[0], "07:00", "15:00"), (emp[1], "15:00", "23:00")):
            c.execute("INSERT INTO plenum_cafm.staff_shifts (organization_id, building_id, employee_id, shift_date, start_time, end_time, scheduled_hours) "
                      "VALUES (%s, %s, %s, '2026-12-01', %s, %s, 8)", (ORG, ids["b1"], e, a, b))
        c.execute("UPDATE plenum_cafm.employees SET building_id = %s WHERE id = %s", (ids["b1"], emp[2]))
    with db.connection(read_only=True) as conn:
        st = Store(conn, ORG, datetime.date(2026, 12, 1)).load()
        P = home.presence(st, datetime.datetime(2026, 12, 1, 10, 30))
    assert [x["name"] for x in P["shifts"]["now"]] == ["Ana Reyes"] and [x["name"] for x in P["shifts"]["later"]] == ["Ben Cole"]
    assert "Cy Dunn" in [x["name"] for x in P["offToday"]] and P["hasShiftData"] is True
    assert P["shifts"]["now"][0]["from"] == "07:00"


# ------------------------------------------------------------------ people
def test_availability_is_set_by_the_person_or_a_manager(client, boot):
    D = boot()
    lee, sam = find(D, "people", email="lee.morgan@example.com")["id"], find(D, "people", email="sam.okafor@example.com")["id"]
    tech = sign_in(client, "lee.morgan@example.com")
    r = client.post(f"/api/people/{lee}/availability", json={"status": "On leave"}, headers=tech)
    assert r.status_code == 200, r.text
    assert sql("SELECT availability_status FROM plenum_cafm.technicians WHERE user_id = %s", lee)[0]["availability_status"] == "on_leave"
    assert client.post(f"/api/people/{sam}/availability", json={"status": "Busy"}, headers=tech).status_code == 409
    assert client.post(f"/api/people/{sam}/availability", json={"status": "Away"}).status_code == 422
    assert client.post(f"/api/people/{sam}/availability", json={"status": "Busy"}).status_code == 200
    prof = client.get(f"/api/people/{lee}").json()
    assert prof["technician"]["availability"] == "On leave" and prof["cmmsRole"] == "Technician"
    pres = client.get("/api/home").json()["presence"]
    assert {"On leave", "Busy"} <= set(pres["technicianCounts"])
    client.post(f"/api/people/{lee}/availability", json={"status": "Available"}, headers=tech)


def test_personal_papers_are_seen_only_by_the_person_and_an_administrator(client, boot):
    lee = find(boot(), "people", email="lee.morgan@example.com")["id"]
    lee_h, sam_h = sign_in(client, "lee.morgan@example.com"), sign_in(client, "sam.okafor@example.com")

    assert client.post(f"/api/people/{lee}/documents", json={"kind": "passport", "name": "Passport"}, headers=lee_h).json()["errors"]["file"]
    scan = upload(client, "passport.pdf", PDF, "application/pdf", headers=lee_h, private=True)
    assert client.get(f"/api/files/{scan}", headers=sam_h).status_code == 404, "not linked yet, and private from the start"
    bad = client.post(f"/api/people/{lee}/documents", json={"kind": "passport", "document_id": scan, "issued": "2025-01-01", "expires": "2024-01-01"}, headers=lee_h)
    assert bad.status_code == 422 and "before the issue date" in bad.json()["errors"]["expires"]
    r = client.post(f"/api/people/{lee}/documents", json={"kind": "passport", "document_id": scan, "issued": "2022-03-01", "expires": "2032-03-01"}, headers=lee_h)
    assert r.status_code == 200, r.text
    assert client.post(f"/api/people/{lee}/documents", json={"kind": "passport", "document_id": scan}, headers=sam_h).status_code == 409, "not Sam's to file"
    q = client.post(f"/api/people/{lee}/documents", json={"kind": "qualification", "name": "F-Gas Category 1", "issuedBy": "City & Guilds", "expires": "2026-12-20"})
    assert q.status_code == 200, q.text

    mine = client.get(f"/api/people/{lee}", headers=lee_h).json()["documents"]
    assert [(d["name"], d["private"]) for d in mine] == [("F-Gas Category 1", False), ("Passport", True)]
    assert mine[0]["state"] == "Expires in 19 d" and mine[0]["tone"] == "warn"
    assert [d["name"] for d in client.get(f"/api/people/{lee}", headers=sam_h).json()["documents"]] == ["F-Gas Category 1"], "Sam does not learn the passport exists"
    assert [d["name"] for d in client.get(f"/api/people/{lee}").json()["documents"]] == ["F-Gas Category 1", "Passport"], "an administrator sees both"
    assert client.get(f"/api/files/{scan}", headers=sam_h).status_code == 404
    assert client.get(f"/api/files/{scan}", headers=lee_h).status_code == 200 and client.get(f"/api/files/{scan}").status_code == 200
    row = sql("SELECT doc_type, sensitivity, building_id FROM plenum_cafm.documents WHERE document_id = %s", scan)[0]
    assert row == {"doc_type": "person:passport", "sensitivity": "personal", "building_id": None}

    gone = client.delete(f"/api/people/{lee}/documents/{mine[1]['id']}", headers=lee_h)
    assert gone.status_code == 200, gone.text
    assert not sql("SELECT 1 FROM plenum_cafm.documents WHERE document_id = %s", scan)
    assert client.post(f"/api/undo/{gone.json()['undo']}", headers=lee_h).status_code == 200
    assert [d["name"] for d in client.get(f"/api/people/{lee}", headers=lee_h).json()["documents"]] == ["F-Gas Category 1", "Passport"]


def test_a_photo_is_an_image_and_colleagues_see_it(client, boot):
    sam = find(boot(), "people", email="sam.okafor@example.com")["id"]
    sam_h = sign_in(client, "sam.okafor@example.com")
    pdf = upload(client, "me.pdf", PDF, "application/pdf", headers=sam_h)
    assert client.post(f"/api/people/{sam}/photo", json={"document_id": pdf}, headers=sam_h).status_code == 422
    img = upload(client, "me.png", PNG, "image/png", headers=sam_h)
    assert client.post(f"/api/people/{sam}/photo", json={"document_id": img}, headers=sam_h).status_code == 200
    assert client.get(f"/api/people/{sam}").json()["photo"] == img
    assert client.get(f"/api/files/{img}").status_code == 200
