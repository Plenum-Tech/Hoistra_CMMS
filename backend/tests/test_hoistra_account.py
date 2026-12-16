"""What the CMMS takes from Hoistra's /api/auth/me. The answer below has the shape Hoistra sends (svc-operations-intelligence
src/api/routes/auth.py me()): {"ok", "user": {...}, "session_id"}, with every limit inside "user". Run through the HTTP routes."""
import httpx
import pytest

ORG = "00000000-0000-4000-8000-000000000001"


def account(**kw):
    u = {"id": "00000000-0000-4000-8000-0000000000a1", "email": "someone@example.com", "full_name": "Some One", "organization_id": ORG, "organization_name": "Example Estates",
         "status": "active", "email_verified": True, "role": "user", "role_label": "User", "can_ingest": False, "building_ids": None, "all_buildings": True,
         "access_role": None, "access_role_label": None, "pages": None, "screens": None, "access_narrowed_at": None, "selected_building_id": None,
         "scope_building_ids": None, "scope_organization_id": ORG, "buildings": []} | kw
    return {"ok": True, "user": u, "session_id": "s1"}


@pytest.fixture
def hoistra(client, monkeypatch):
    """Sign in through Hoistra, with Hoistra's answer given by the test. Returns a caller that also records the headers forwarded."""
    from app import auth
    state = {"me": account(), "sent": {}}

    def fake_get(url, headers=None, timeout=None, **kw):
        assert url.endswith("/api/auth/me")
        state["sent"] = headers
        return httpx.Response(200, json=state["me"])
    monkeypatch.setattr(auth, "MODE", "hoistra")
    monkeypatch.setattr(httpx, "get", fake_get)

    def call(method, path, me=None, headers=None, **kw):
        auth._cache.clear()
        if me is not None:
            state["me"] = me
        return client.request(method, path, headers={"Authorization": "Bearer hoistra-token"} | (headers or {}), **kw)
    call.state = state
    yield call
    auth._cache.clear()


def test_an_administrator_is_one(hoistra):
    D = hoistra("GET", "/api/bootstrap", account(role="admin")).json()
    assert D["role"]["role"] == "admin" and D["me"]["isAdmin"] is True and D["company"]["id"] == ORG
    assert len(D["records"]["buildings"]) >= 2 and D["companies"] == [], "only a superadmin switches company"


def test_a_person_limited_to_one_building_cannot_read_or_change_another(hoistra, ids):
    me = account(building_ids=[ids["b1"]], all_buildings=False, scope_building_ids=[ids["b1"]])
    D = hoistra("GET", "/api/bootstrap", me).json()
    assert [b["id"] for b in D["records"]["buildings"]] == [ids["b1"]] and D["me"]["buildingIds"] == [ids["b1"]]
    assert hoistra("GET", f"/api/bootstrap?building={ids['b2']}", me).status_code == 403
    r = hoistra("POST", "/api/records/request", me, json={"data": {"title": "x", "building": ids["b2"]}})
    assert r.status_code == 422 and "building" in r.json()["errors"], "a save is held to the same buildings as a read"
    none = hoistra("GET", "/api/bootstrap", account(building_ids=[], all_buildings=False, scope_building_ids=[])).json()
    assert none["records"]["buildings"] == [] and none["records"]["wos"] == [] and none["records"]["assets"] == []


def test_a_person_limited_to_certain_pages_gets_only_those_records(hoistra, ids):
    me = account(access_role="compliance_officer", pages=["compliance"])
    D = hoistra("GET", "/api/bootstrap", me).json()["records"]
    assert D["certs"] and D["buildings"], "buildings are named on every page"
    assert [k for k in ("wos", "requests", "ppm", "assets", "parts", "pos", "meters", "vendors") if D[k]] == []
    H = hoistra("GET", "/api/home", me).json()
    assert H["certs"] and all(H[k] is None for k in ("wo", "spend", "ppm", "tickets", "meters", "presence")), "unknown, not zero"
    assert hoistra("POST", "/api/records/wo", me, json={"data": {"title": "x", "building": ids["b1"]}}).status_code == 403


def test_a_consultant_only_reads(hoistra, ids):
    me = account(access_role="consultant")
    assert hoistra("GET", "/api/bootstrap", me).json()["role"]["readOnly"] is True
    assert hoistra("POST", "/api/records/request", me, json={"data": {"title": "x", "building": ids["b1"]}}).status_code == 403


def test_a_superadmin_works_in_the_company_hoistra_says_is_in_view(hoistra):
    other = "00000000-0000-4000-8000-00000000beef"
    me = account(role="superadmin", organization_id=other, organization_name="Platform", scope_organization_id=ORG)
    D = hoistra("GET", "/api/bootstrap", me, headers={"X-Acting-Organization-Id": ORG}).json()
    assert hoistra.state["sent"]["x-acting-organization-id"] == ORG, "Hoistra decides whether the switch is allowed"
    assert D["company"]["id"] == ORG and len(D["records"]["buildings"]) >= 2 and D["role"]["role"] == "admin"
    assert next(c for c in D["companies"] if c["id"] == ORG)["buildings"] >= 2
    # Hoistra ignores the header for anyone else, so their own company stays in view.
    mine = hoistra("GET", "/api/bootstrap", account(role="admin"), headers={"X-Acting-Organization-Id": other}).json()
    assert mine["company"]["id"] == ORG


def test_a_limit_missing_from_the_answer_is_no_access_not_full_access(hoistra):
    me = account()
    del me["user"]["building_ids"], me["user"]["pages"], me["user"]["scope_building_ids"]
    D = hoistra("GET", "/api/bootstrap", me).json()
    assert D["records"]["buildings"] == [] and D["records"]["wos"] == [] and D["me"]["pages"] == []


def test_the_browser_always_checks_for_newer_screens(client):
    for path in ("/", "/js/ui.js", "/css/app.css"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
        assert client.get(path, headers={"If-None-Match": r.headers["etag"]}).headers["cache-control"] == "no-cache"
