"""SOP library (task_groups + scheduled_tasks) and adding a building, through the HTTP API on the local copy of the UDR."""
import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from conftest import TEST_URL, find


def sql(q, *a):
    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        return c.execute(q, a).fetchall()


def sql_write(q, *a):
    with psycopg.connect(TEST_URL) as c:
        c.execute(q, a)


def sop_by_name(client, name):
    r = client.get("/api/sops")
    assert r.status_code == 200, r.text
    return next((s for s in r.json()["sops"] if s["name"] == name), None)


def new_sop(client, name, steps):
    r = client.post("/api/sops", json={"data": {"name": name, "steps": steps}})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ SOP library
def test_sop_is_checked_saved_and_listed(client):
    r = client.post("/api/sops", json={"data": {"name": "  ", "steps": ["", "  "]}})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"name", "steps"}
    assert client.post("/api/sops", json={"data": {"name": "X", "steps": [{"text": "a", "hours": -1}]}}).json()["errors"]["steps"] == "Step 1: hours cannot be negative."

    out = new_sop(client, "Chiller quarterly", ["Isolate and lock off", "", {"text": "Check refrigerant pressures", "hours": 1.5}, "Return to service"])
    s = out["result"]
    assert s["ref"].startswith("SOP-") and [x["text"] for x in s["steps"]] == ["Isolate and lock off", "Check refrigerant pressures", "Return to service"]
    assert s["steps"][1]["hours"] == 1.5 and (s["plans"], s["wos"]) == (0, 0) and out["undo"]
    rows = sql("SELECT description, sort_order, maintenance_plan_id FROM plenum_cafm.scheduled_tasks WHERE task_group_id = %s ORDER BY sort_order", s["id"])
    assert [(r["description"], r["sort_order"], r["maintenance_plan_id"]) for r in rows] == [
        ("Isolate and lock off", 0, None), ("Check refrigerant pressures", 1, None), ("Return to service", 2, None)]
    assert sql("SELECT organization_id::text AS o FROM plenum_cafm.task_groups WHERE id = %s", s["id"])[0]["o"] == "00000000-0000-4000-8000-000000000001"

    dup = client.post("/api/sops", json={"data": {"name": "chiller QUARTERLY", "steps": ["x"]}})
    assert dup.status_code == 422 and "already has an SOP" in dup.json()["errors"]["name"]
    listing = client.get("/api/sops").json()
    assert any(t["category"] == "HVAC" and t["steps"] for t in listing["templates"]), "templates are offered, not written"
    assert sql("SELECT count(*) AS n FROM plenum_cafm.task_groups")[0]["n"] == 1


def test_editing_an_sop_replaces_its_steps_and_undo_brings_them_back(client):
    s = new_sop(client, "Boiler annual", ["Flue check", "Gas tightness"])["result"]
    r = client.patch(f"/api/sops/{s['id']}", json={"data": {"name": "Boiler annual service", "steps": ["Flue check", "Combustion analysis", "Issue record"]}})
    assert r.status_code == 200, r.text
    assert [x["text"] for x in r.json()["result"]["steps"]] == ["Flue check", "Combustion analysis", "Issue record"]
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    back = sop_by_name(client, "Boiler annual")
    assert back and [x["text"] for x in back["steps"]] == ["Flue check", "Gas tightness"]


def test_applying_an_sop_adds_its_steps_to_a_work_order(client, boot, ids):
    s = new_sop(client, "AHU filter change", ["Isolate fan", {"text": "Swap filters, record pressure drop", "hours": 0.5}])["result"]
    before = len(find(boot(), "wos", id=ids["w2"])["tasks"])
    r = client.post(f"/api/sops/{s['id']}/apply", json={"wo": ids["w2"]})
    assert r.status_code == 200, r.text
    tasks = r.json()["result"]["wo"]["tasks"]
    assert [t["t"] for t in tasks[before:]] == ["Isolate fan", "Swap filters, record pressure drop"]
    rows = sql("SELECT title, task_group_id::text AS g, estimated_hours, sort_order FROM plenum_cafm.work_order_tasks WHERE work_order_id = %s AND task_group_id IS NOT NULL ORDER BY sort_order", ids["w2"])
    assert [(x["title"], x["g"]) for x in rows] == [("Isolate fan", s["id"]), ("Swap filters, record pressure drop", s["id"])] and float(rows[1]["estimated_hours"]) == 0.5
    assert sql("SELECT task_group_id::text AS g FROM plenum_cafm.work_orders WHERE id = %s", ids["w2"])[0]["g"] == s["id"]
    assert sop_by_name(client, "AHU filter change")["wos"] == 1
    assert find(boot(), "wos", id=ids["w2"])["sop"] == s["id"], "the work order record names its SOP"

    again = client.post(f"/api/sops/{s['id']}/apply", json={"wo": ids["w2"]})
    assert again.status_code == 409 and "already follows" in again.json()["error" if "error" in again.json() else "message"]

    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert len(find(boot(), "wos", id=ids["w2"])["tasks"]) == before
    assert sql("SELECT task_group_id FROM plenum_cafm.work_orders WHERE id = %s", ids["w2"])[0]["task_group_id"] is None


def test_an_sop_in_use_cannot_be_deleted(client, boot):
    s = new_sop(client, "Lift monthly", ["Check doors", "Brake test"])["result"]
    ppm = boot()["records"]["ppm"][0]
    r = client.post(f"/api/ppm/{ppm['id']}/sop", json={"sop": s["id"]})
    assert r.status_code == 200, r.text
    assert sql("SELECT task_group_id::text AS g FROM plenum_cafm.maintenance_plans WHERE id = %s", ppm["id"])[0]["g"] == s["id"]
    assert find(boot(), "ppm", id=ppm["id"])["sop"] == s["id"]

    refused = client.delete(f"/api/sops/{s['id']}")
    assert refused.status_code == 409 and "1 PPM" in refused.text

    assert client.post(f"/api/ppm/{ppm['id']}/sop", json={"sop": None}).status_code == 200
    gone = client.delete(f"/api/sops/{s['id']}")
    assert gone.status_code == 200, gone.text
    assert not sql("SELECT 1 FROM plenum_cafm.task_groups WHERE id = %s", s["id"]) and not sql("SELECT 1 FROM plenum_cafm.scheduled_tasks WHERE task_group_id = %s", s["id"])
    assert client.post(f"/api/undo/{gone.json()['undo']}").status_code == 200
    assert [x["text"] for x in sop_by_name(client, "Lift monthly")["steps"]] == ["Check doors", "Brake test"]


def test_a_ppm_with_an_sop_starts_its_work_orders_with_it(client, boot):
    s = new_sop(client, "Fire alarm weekly", ["Operate one call point", "Log the test"])["result"]
    for ppm in boot()["records"]["ppm"]:
        set_ = client.post(f"/api/ppm/{ppm['id']}/sop", json={"sop": s["id"]})
        assert set_.status_code == 200, set_.text
        r = client.post("/api/actions/raise-ppm", json={"id": ppm["id"]})
        assert r.status_code == 200, r.text
        if r.json()["result"].get("existed"):  # this PPM already has an open work order; try the next
            client.post(f"/api/undo/{set_.json()['undo']}")
            continue
        w = r.json()["result"]["wo"]
        assert [t["t"] for t in w["tasks"]] == ["Operate one call point", "Log the test"], "the PPM's SOP, not the asset's checklist"
        assert sql("SELECT task_group_id::text AS g FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]["g"] == s["id"]
        assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
        assert client.post(f"/api/undo/{set_.json()['undo']}").status_code == 200
        return
    pytest.fail("every PPM already has an open work order")


# ------------------------------------------------------------------ adding a building
GOOD = {"name": "Canal Wharf", "country_code": "UK", "state": "Greater Manchester", "floors": 6, "gfa_sqm": 1000,
        "use_type": "Mall", "use_mix": [{"use": "Retail", "pct": 70}, {"use": "Office", "pct": 30}], "metering_granularity": "building-level"}


def test_building_form_follows_hoistras_rules(client):
    opts = client.get("/api/buildings/options").json()
    assert opts["countries"] == ["AE", "SG", "UK", "US"] and opts["areaUnit"] == "m²" and opts["via"] == "local"
    r = client.post("/api/buildings", json={"data": GOOD | {"country_code": "FR", "use_mix": [{"use": "Retail", "pct": 90}], "floors": 0, "gfa_sqm": -2}})
    assert r.status_code == 422
    e = r.json()["errors"]
    assert e["country_code"] == "Required. One of AE, SG, UK, US." and e["use_mix"] == "Percentages must sum to 100 — these sum to 90.0."
    assert e["floors"] == "Must be between 1 and 300." and e["gfa_sqm"] == "Must be greater than zero."


def test_adding_a_building_locally_and_undoing_it(client, boot):
    code = client.get("/api/buildings/next-code", params={"country_code": "UK", "state": "Greater Manchester", "use_type": "Mall"}).json()["code"]
    taken = [r["building_code"] for r in sql("SELECT building_code FROM plenum_cafm.buildings WHERE building_code ~ '^B-[0-9]+$'")]
    assert code == f"B-{max([int(c[2:]) for c in taken] or [0]) + 1:02d}", "no organisation code locally, so Hoistra's flat B-NN scheme"

    r = client.post("/api/buildings", json={"data": GOOD})
    assert r.status_code == 200, r.text
    out = r.json()["result"]
    assert (out["code"], out["storedAs"], out["via"]) == (code, "Retail", "local") and "Stored as Retail" in out["warnings"][0]
    row = sql("SELECT name, primary_use::text AS u, floors, gross_area_sqft, organization_id::text AS o, raw_metadata FROM plenum_cafm.buildings WHERE building_id = %s", out["id"])[0]
    assert (row["name"], row["u"], row["floors"]) == ("Canal Wharf", "Retail", 6)
    assert float(row["gross_area_sqft"]) == 10763.91, "square metres in the form, square feet in the column"
    assert row["o"] == "00000000-0000-4000-8000-000000000001" and row["raw_metadata"]["use_mix"][0] == {"use": "Retail", "pct": 70.0}
    assert row["raw_metadata"]["source"] == "hoistra-cmms"
    assert find(boot(), "buildings", id=out["id"])["code"] == code

    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert not sql("SELECT 1 FROM plenum_cafm.buildings WHERE building_id = %s", out["id"])


def test_through_hoistra_the_cmms_sends_hoistras_fields(monkeypatch):
    from app import buildings, rules
    seen = {}

    def fake(method, url, headers=None, timeout=None, **kw):
        if method == "GET":
            return httpx.Response(200, json={"building_code": "B-41"})
        seen.update(method=method, url=url, headers=headers, json=kw.get("json"))
        if kw["json"]["site_name"] == "Clash":
            return httpx.Response(409, json={"detail": {"errors": {"building_code": "B-07 already exists."}}})
        return httpx.Response(201, json={"ok": True, "building_id": "b-1", "building_code": "PT-UK-01-GRE-RET", "stored_as": "Retail", "warnings": []})

    monkeypatch.setattr(httpx, "request", fake)
    out = buildings.hoistra_create("tok", {"x-scope-country": "UK"}, GOOD, "asha.patel@example.com", "org-1")
    assert out == {"id": "b-1", "code": "PT-UK-01-GRE-RET", "storedAs": "Retail", "warnings": [], "via": "hoistra"}
    assert seen["method"] == "POST" and seen["url"].endswith("/api/energy/buildings")
    assert seen["headers"] == {"Authorization": "Bearer tok", "x-scope-country": "UK"}
    assert seen["json"] | {} == {"site_name": "Canal Wharf", "country_code": "UK", "state": "Greater Manchester", "floors": 6, "use_type": "Mall",
                                 "use_mix": [{"use": "Retail", "pct": 70.0}, {"use": "Office", "pct": 30.0}], "metering_granularity": "building-level",
                                 "source": "hoistra-cmms", "created_by": "asha.patel@example.com", "gfa_sqm": 1000.0, "organization_id": "org-1",
                                 "building_code": "B-41"}, "the code shown is sent: Hoistra can fail when it has to make one up while saving"
    with pytest.raises(rules.ValidationError) as e:
        buildings.hoistra_create("tok", {}, GOOD | {"name": "Clash"}, "x", "org-1")
    assert e.value.errors == {"building_code": "B-07 already exists."}


# ------------------------------------------------------------------ floors, spaces and units
def test_places_are_picked_from_the_building(client, boot, ids):
    r = client.post("/api/places/floor", json={"building": ids["b1"], "name": "Level B2", "level": -2})
    assert r.status_code == 200, r.text
    f = r.json()["result"]["floor"]
    assert client.post("/api/places/floor", json={"building": ids["b1"], "name": "level b2"}).json()["errors"]["name"] == "Bishopsgate Tower already has level b2."
    assert "level" in client.post("/api/places/floor", json={"building": ids["b1"], "name": "Roof", "level": "top"}).json()["errors"]
    f2 = client.post("/api/places/floor", json={"building": ids["b1"], "name": "Level 1", "level": 1}).json()["result"]["floor"]
    sp = client.post("/api/places/space", json={"building": ids["b1"], "floor": f["id"], "name": "Plant room B2", "type": "Plant"}).json()["result"]["space"]
    assert sp["floor"] == f["id"]
    assert client.post("/api/places/space", json={"building": ids["b1"], "floor": f["id"], "name": "plant room b2"}).status_code == 422
    assert sql("SELECT floor_id::text AS f, organization_id AS o FROM plenum_cafm.spaces WHERE space_id = %s", sp["id"])[0] == {"f": f["id"], "o": "00000000-0000-4000-8000-000000000001"}
    sql_write("INSERT INTO plenum_cafm.units (organization_id, building_id, unit_code, unit_name, unit_type, area_sqft, status) "
              "VALUES ('00000000-0000-4000-8000-000000000001', %s, '4B', 'Flat 4B', 'apartment', 700, 'occupied')", ids["b1"])

    P = boot()["places"]
    assert [x["name"] for x in P[ids["b1"]]["floors"]] == ["Level B2", "Level 1"], "floors in level order"
    assert any(x["id"] == sp["id"] for x in P[ids["b1"]]["spaces"]) and [u["code"] for u in P[ids["b1"]]["units"]] == ["4B"]
    unit = P[ids["b1"]]["units"][0]
    other = P[ids["b2"]]["spaces"][0]  # the example boiler room in Aire Mill Court

    r = client.post("/api/records/asset", json={"data": {"name": "Condensate pump", "building": ids["b1"], "space": sp["id"]}})
    assert r.status_code == 200, r.text
    a = r.json()["result"]
    assert (a["space"], a["floor"], a["location"]) == (sp["id"], f["id"], "Plant room B2")
    assert sql("SELECT space_id::text AS s FROM plenum_cafm.assets WHERE id = %s", a["id"])[0]["s"] == sp["id"]
    bad = client.post("/api/records/asset", json={"data": {"name": "Wrong place", "building": ids["b1"], "space": other["id"]}})
    assert bad.status_code == 422 and bad.json()["errors"]["space"] == "Choose a space in this building."

    r = client.post("/api/records/wo", json={"data": {"title": "Pump seal weeping", "building": ids["b1"], "floor": f["id"], "space": sp["id"], "unit": unit["id"]}})
    assert r.status_code == 200, r.text
    w = r.json()["result"]
    assert (w["floor"], w["space"], w["unit"], w["location"]) == (f["id"], sp["id"], unit["id"], "Plant room B2")
    row = sql("SELECT floor_id, location, unit FROM plenum_cafm.work_orders WHERE id = %s", w["id"])[0]
    assert row == {"floor_id": f["id"], "location": "Plant room B2", "unit": "4B"}, "Hoistra's own work order columns"
    wrong = client.post("/api/records/wo", json={"data": {"title": "x", "building": ids["b1"], "floor": f2["id"], "space": sp["id"]}})
    assert wrong.status_code == 422 and wrong.json()["errors"]["space"] == "That space is on another floor."
    assert client.post("/api/records/wo", json={"data": {"title": "x", "building": ids["b2"], "floor": f["id"]}}).json()["errors"]["floor"] == "Choose a floor in this building."


# ------------------------------------------------------------------ scope bar
def test_scope_bar_narrows_reads_like_hoistra(client, boot, ids):
    before = sql("SELECT building_id::text AS id, country_code, portfolio_id FROM plenum_cafm.buildings WHERE building_id IN (%s, %s)", ids["b1"], ids["b2"])
    pid = "11111111-1111-4111-8111-111111111111"
    sql_write("INSERT INTO plenum_cafm.portfolios (portfolio_id, name, organization_id) VALUES (%s, 'City core', '00000000-0000-4000-8000-000000000001')", pid)
    sql_write("UPDATE plenum_cafm.buildings SET country_code = 'GB', portfolio_id = %s WHERE building_id = %s", pid, ids["b1"])
    sql_write("UPDATE plenum_cafm.buildings SET country_code = 'US' WHERE building_id = %s", ids["b2"])
    try:
        def names(**h):
            r = client.get("/api/bootstrap", headers={"X-Scope-" + k.capitalize(): v for k, v in h.items()})
            assert r.status_code == 200, r.text
            return r.json()
        D = names(country="UK")
        assert {b["id"] for b in D["records"]["buildings"]} == {ids["b1"]}, "UK on the bar matches a building stored as GB"
        assert D["scope"] == {"country": "UK", "portfolio": None, "building": None}
        assert all(a["building"] == ids["b1"] for a in D["records"]["assets"])
        assert names(country="SG")["records"]["buildings"] == [], "a country with no buildings narrows to nothing, never to everything"
        assert {b["id"] for b in names(country="all")["records"]["buildings"]} >= {ids["b1"], ids["b2"]}
        assert {b["id"] for b in names(portfolio=pid)["records"]["buildings"]} == {ids["b1"]}
        assert names(country="US", portfolio=pid)["records"]["buildings"] == [], "they intersect"
        assert {b["id"] for b in names(building=ids["b2"])["records"]["buildings"]} == {ids["b2"]}
        opts = names()["scopeOptions"]
        assert {"code": "UK", "buildings": 1} in opts["countries"] and {"code": "US", "buildings": 1} in opts["countries"]
        assert opts["portfolios"] == [{"id": pid, "name": "City core", "buildings": 1, "countries": ["UK"]}]
    finally:
        for r in before:
            sql_write("UPDATE plenum_cafm.buildings SET country_code = %s, portfolio_id = %s WHERE building_id = %s", r["country_code"], r["portfolio_id"], r["id"])
        sql_write("DELETE FROM plenum_cafm.portfolios WHERE portfolio_id = %s", pid)


def test_signed_in_through_hoistra_the_scope_comes_from_me():
    from app import auth
    p = auth._principal_from_me({"user": {"id": "u1", "email": "a@b.c", "organization_id": "o1", "building_ids": None, "scope_building_ids": ["b9"]}})
    assert (p.building_ids, p.scope_building_ids, p.has_scope) == (None, ["b9"], True)
    q = auth._principal_from_me({"user": {"id": "u1", "email": "a@b.c", "organization_id": "o1", "building_ids": ["b1", "b2"]}})
    assert (q.scope_building_ids, q.has_scope) == (None, False) and q.building_ids == ["b1", "b2"]


# ------------------------------------------------------------------ import: incomplete rows come back to finish
def test_import_holds_rows_that_break_a_rule(client, boot):
    headers = ["Meter name", "Building", "Meter type", "Tariff"]
    rows = [["Boiler house gas", "Aire Mill Court", "Gas", "0.062"], ["Sub-meter L2", "", "Electricity", ""]]
    r = client.post("/api/imports", json={"name": "meters.csv", "entity": "meter", "headers": headers, "rows": rows})
    assert r.status_code == 200, r.text
    out = r.json()["result"]
    assert len(out["added"]) == 1
    assert out["held"] == [{"row": 2, "data": {"name": "Sub-meter L2", "utility": "Electricity"}, "errors": {"building": "Choose the building."}}]
    assert not find(boot(), "meters", name="Sub-meter L2"), "a held row is not saved"
    log = client.get("/api/imports").json()[0]
    assert log["summary"] == "Imported meters.csv: 1 added, 0 updated, 1 to finish"
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert not find(boot(), "meters", name="Boiler house gas")


# ------------------------------------------------------------------ purchase orders: approval by role above a limit
def test_po_above_the_limit_waits_for_an_administrator(client, boot, ids, monkeypatch):
    import dataclasses
    from app import auth, main
    from conftest import PASSWORD
    org = "00000000-0000-4000-8000-000000000001"
    u = sql("SELECT id::text AS id, email FROM plenum_cafm.users WHERE email = 'tom.reilly@example.com' AND organization_id = %s", org)[0]  # staff, not a technician
    sql_write("UPDATE plenum_cafm.users SET password_hash = %s, access_role = NULL WHERE id = %s", auth.hash_password(PASSWORD), u["id"])
    r = client.post("/api/auth/login", json={"email": u["email"], "password": PASSWORD})
    assert r.status_code == 200, r.text
    as_user = {"Authorization": "Bearer " + r.json()["tokens"]["access_token"]}
    cost = float(find(boot(), "parts", id=ids["p14"])["unitCost"])
    assert cost > 0
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, po_approval_limit=cost * 3))
    assert boot()["poApprovalLimit"] == cost * 3

    bad = client.post("/api/records/po", json={"data": {"part": ids["p14"], "vendor": ids["v5"], "quantity": 1, "status": "Approved"}})
    assert bad.status_code == 422 and "Use Approve or Reject" in bad.json()["errors"]["status"]

    small = client.post("/api/records/po", json={"data": {"part": ids["p14"], "vendor": ids["v5"], "quantity": 2}}, headers=as_user).json()["result"]
    assert (small["status"], small["overLimit"]) == ("Awaiting approval", False)
    assert client.post("/api/actions/po-status", json={"id": small["id"], "status": "Approved"}, headers=as_user).status_code == 200, "under the limit, anyone who orders parts approves"

    r = client.post("/api/records/po", json={"data": {"part": ids["p14"], "vendor": ids["v5"], "quantity": 5}}, headers=as_user)
    big, made = r.json()["result"], r.json()["undo"]
    assert big["overLimit"] is True and big["total"] == cost * 5
    q = sql("SELECT source_feature, item_type, status, summary, payload FROM plenum_cafm.approvals_queue_items WHERE related_entity_id = %s", big["id"])
    assert len(q) == 1 and (q[0]["source_feature"], q[0]["item_type"], q[0]["status"]) == ("M", "cmms_purchase_order", "pending")
    assert "over the approval limit" in q[0]["summary"] and q[0]["payload"]["ref"] == big["ref"]

    no = client.post("/api/actions/po-status", json={"id": big["id"], "status": "Approved"}, headers=as_user)
    assert no.status_code == 409 and "an administrator decides it" in no.text
    yes = client.post("/api/actions/po-status", json={"id": big["id"], "status": "Approved", "why": "Spare for the lift"})
    assert yes.status_code == 200, yes.text
    q = sql("SELECT status, decided_by::text AS who, pm_notes FROM plenum_cafm.approvals_queue_items WHERE related_entity_id = %s", big["id"])[0]
    assert q == {"status": "approved", "who": ids["admin"], "pm_notes": "Spare for the lift"}

    third = client.post("/api/records/po", json={"data": {"part": ids["p14"], "vendor": ids["v5"], "quantity": 6}}).json()["result"]
    client.patch(f"/api/records/po/{third['id']}", json={"data": {"part": ids["p14"], "vendor": ids["v5"], "quantity": 1, "status": "Awaiting approval"}})
    assert sql("SELECT status FROM plenum_cafm.approvals_queue_items WHERE related_entity_id = %s", third["id"])[0]["status"] == "withdrawn", "no longer over the limit"

    assert client.post(f"/api/undo/{yes.json()['undo']}").status_code == 200
    assert client.post(f"/api/undo/{made}").status_code == 200
    assert not sql("SELECT 1 FROM plenum_cafm.approvals_queue_items WHERE related_entity_id = %s", big["id"]), "Undo takes the queue item back with the order"


def test_sop_saved_with_the_record_is_one_undo(client, boot, ids):
    s = new_sop(client, "Gutter clear", ["Access roof", "Clear outlets"])["result"]
    r = client.post("/api/records/wo", json={"data": {"title": "Clear gutters", "building": ids["b1"], "asset": ids["a1"]}, "sop": s["id"], "checklist": True})
    assert r.status_code == 200, r.text
    w = r.json()["result"]
    assert [t["t"] for t in w["tasks"]] == ["Access roof", "Clear outlets"] and w["sop"] == s["id"], "the SOP, not the asset's checklist"
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert not find(boot(), "wos", id=w["id"]) and not sql("SELECT 1 FROM plenum_cafm.work_order_tasks WHERE work_order_id = %s", w["id"])

    ppm = boot()["records"]["ppm"][0]
    data = {k: ppm[k] for k in ("title", "asset", "frequency", "nextDue") if ppm.get(k)}
    r = client.patch(f"/api/records/ppm/{ppm['id']}", json={"data": data, "sop": s["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["sop"] == s["id"] and find(boot(), "ppm", id=ppm["id"])["sop"] == s["id"]
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert find(boot(), "ppm", id=ppm["id"])["sop"] == ""
