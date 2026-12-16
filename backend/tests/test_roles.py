"""CMMS roles, worked out from what Hoistra holds (platform_role, access_role, job title). The CMMS never writes them."""
import psycopg
from psycopg.rows import dict_row

from conftest import PASSWORD, TEST_URL, find

ORG = "00000000-0000-4000-8000-000000000001"


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def sign_in(client, email, access_role=None):
    from app import auth
    with psycopg.connect(TEST_URL) as c:
        c.execute("UPDATE plenum_cafm.users SET password_hash = %s, access_role = %s WHERE email = %s", (auth.hash_password(PASSWORD), access_role, email))
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["tokens"]["access_token"]}


def test_roles_come_from_hoistras_fields():
    from app import auth, rbac
    P = lambda **k: auth.Principal(user_id="u", email="e", name="n", org_id="o", **k)  # noqa: E731
    assert rbac.role_of(P(platform_role="admin")) == "admin"
    assert rbac.role_of(P(platform_role="user", access_role="property_manager")) == "facility_manager"
    assert rbac.role_of(P(platform_role="user", access_role="consultant")) == "viewer"
    assert rbac.role_of(P(platform_role="user", job_title="Senior HVAC engineer")) == "technician"
    assert rbac.role_of(P(platform_role="user", access_role="compliance_officer", job_title="Engineer")) == "staff", "an access role wins over a job title"
    assert rbac.role_of(P(platform_role="user")) == "staff"


def test_technician_works_only_their_own_jobs(client, boot, ids):
    tech = sign_in(client, "lee.morgan@example.com")
    D = client.get("/api/bootstrap", headers=tech).json()
    assert D["role"] == {"role": "technician", "label": "Technician", "canDecide": False, "canDelete": False, "readOnly": False, "worksOwnJobsOnly": True}
    no = client.post("/api/records/wo", json={"data": {"title": "x", "building": ids["b1"]}}, headers=tech)
    assert no.status_code == 403 and "raises tickets" in no.text
    t = client.post("/api/records/request", json={"data": {"title": "Leak under sink, L3 kitchen", "building": ids["b1"]}}, headers=tech)
    assert t.status_code == 200, t.text

    lee = find(boot(), "people", email="lee.morgan@example.com")["id"]
    w = client.post("/api/records/wo", json={"data": {"title": "Replace tap washer", "building": ids["b1"], "assignee": lee}}).json()["result"]
    other = client.post("/api/records/wo", json={"data": {"title": "Someone else's job", "building": ids["b1"], "vendor": ids["v5"]}}).json()["result"]
    assert client.post("/api/actions/approve-wo", json={"id": w["id"]}, headers=tech).status_code == 403, "a technician does not approve"
    for x in (w, other):
        assert client.post("/api/actions/approve-wo", json={"id": x["id"]}).status_code == 200
    assert client.post("/api/actions/start-wo", json={"id": w["id"]}, headers=tech).status_code == 200
    r = client.post("/api/actions/log-time", json={"id": w["id"], "hours": 1.5}, headers=tech)
    assert r.status_code == 200, r.text
    nope = client.post("/api/actions/start-wo", json={"id": other["id"]}, headers=tech)
    assert nope.status_code == 403 and "not assigned to you" in nope.text
    assert client.delete(f"/api/records/request/{t.json()['result']['id']}", headers=tech).status_code == 403


def test_viewer_reads_only_and_manager_decides_but_does_not_delete(client, ids):
    viewer = sign_in(client, "sam.okafor@example.com", "consultant")
    assert client.get("/api/bootstrap", headers=viewer).json()["role"]["readOnly"] is True
    assert client.post("/api/records/request", json={"data": {"title": "x", "building": ids["b1"]}}, headers=viewer).status_code == 403
    pdf = b"%PDF-1.4\n%%EOF\n"
    assert client.post("/api/files", files={"file": ("a.pdf", pdf, "application/pdf")}, headers=viewer).status_code == 403

    fm = sign_in(client, "tom.reilly@example.com", "property_manager")
    w = client.post("/api/records/wo", json={"data": {"title": "Repaint stair core", "building": ids["b1"], "vendor": ids["v5"]}}, headers=fm)
    assert w.status_code == 200, w.text
    assert client.post("/api/actions/approve-wo", json={"id": w.json()["result"]["id"]}, headers=fm).status_code == 200
    assert client.delete(f"/api/records/wo/{w.json()['result']['id']}", headers=fm).status_code == 403

    staff = sign_in(client, "tom.reilly@example.com", None)
    w2 = client.post("/api/records/wo", json={"data": {"title": "Check roof drains", "building": ids["b1"], "vendor": ids["v5"]}}, headers=staff).json()["result"]
    assert client.post("/api/actions/approve-wo", json={"id": w2["id"]}, headers=staff).status_code == 403, "staff raise jobs, managers approve them"
