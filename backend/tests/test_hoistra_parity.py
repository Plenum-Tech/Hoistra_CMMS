"""A record added in the CMMS has to read complete in Hoistra. Each test saves through the API, then looks at the row the way Hoistra's own
screens and scoring do (the queries and word lists are from svc-operations-intelligence and svc-work-order-management, 16 Dec 2026)."""
import datetime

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


def one(table, pk, id_):
    return sql(f"SELECT * FROM plenum_cafm.{table} WHERE {pk}::text = %s", str(id_))[0]


def add(client, e, **data):
    r = client.post(f"/api/records/{e}", json={"data": data})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def change(client, e, id_, **data):
    r = client.patch(f"/api/records/{e}/{id_}", json={"data": data})
    assert r.status_code == 200, r.text
    return r.json()["result"]


# ------------------------------------------------------------------ certificates
def test_certificate_types_are_hoistras_own(client, boot):
    T = boot()["spec"]["certTypes"]
    codes = {t["code"] for t in T}
    assert {"EICR", "CP17", "LOLER", "L8_RISK", "GAS_SAFE", "CONTRACTOR_PL_INSURANCE", "US_ELEVATOR_A17", "FIRE_ALARM_TEST"} <= codes and len(T) >= 118
    assert all(c["type"] in codes for c in boot()["records"]["certs"]), "nothing the CMMS writes is a code Hoistra cannot name"


@pytest.mark.parametrize("said,code", [("Gas safety", "CP17"), ("LOLER thorough examination", "LOLER"), ("Public liability insurance", "CONTRACTOR_PL_INSURANCE"), ("BAFE SP203", "BAFE_SP203_1"),
                                       ("Gas Safety Certificate — Commercial (CP17)", "CP17"), ("eicr", "EICR"), ("Something else", "Something else")])
def test_every_way_of_saying_a_type_finds_its_code(client, said, code):
    from app import catalog
    assert catalog.CertTypes(catalog._packaged()).code(said) == code


def test_a_certificate_has_what_hoistras_register_reads(client, ids):
    c = add(client, "cert", type="Gas safety", holder="Building", building=ids["b1"], certNo="CP17-9001", issued="2026-11-20", expires="2027-11-20", result="Fail", state="London")
    r = one("compliance_certificates", "id", c["id"])
    assert (r["cert_type"], r["certificate_type_code"], r["cert_scope"], r["country_code"]) == ("CP17", "CP17", "Building", "UK")
    assert (r["building_name"], r["building_reference"], r["site_ref"]) == ("Bishopsgate Tower", "BG-110", "BG-110")
    assert r["next_due_date"] == r["expiry_date"] and r["certificate_ref"] == "CP17-9001" and r["status"] == "Current"
    assert r["remedial_status"] == "Open", "Hoistra opens a remedial on a failed certificate"
    newer = add(client, "cert", type="CP17", holder="Building", building=ids["b1"], certNo="CP17-9002", issued="2026-11-30", expires="2028-11-30")
    old = one("compliance_certificates", "id", c["id"])
    assert old["raw_metadata"]["superseded_by"] == newer["id"] and old["raw_metadata"]["superseded_duplicate"] is True, "the mark Hoistra hides a replaced certificate by"


def test_a_certificate_of_the_wrong_kind_or_country_is_refused(client, ids):
    post = lambda **d: client.post("/api/records/cert", json={"data": {"certNo": "X", "expires": "2027-11-20"} | d}).json()["errors"]  # noqa: E731
    assert "vendor certificate" in post(type="GAS_SAFE", holder="Building", building=ids["b1"])["type"]
    assert "Hoistra's own" in post(type="Lucky dip", holder="Building", building=ids["b1"])["type"]
    sql_write("UPDATE plenum_cafm.buildings SET country_code = 'US' WHERE building_id = %s", ids["b2"])
    try:
        assert "UK" in post(type="EICR", holder="Building", building=ids["b2"])["type"] and "US" in post(type="EICR", holder="Building", building=ids["b2"])["type"]
        c = add(client, "cert", type="US_ELEVATOR_A17", holder="Building", building=ids["b2"], certNo="ELV-1", expires="2027-11-20")
        assert one("compliance_certificates", "id", c["id"])["country_code"] == "US", "scored against the US pack, not the UK one"
    finally:
        sql_write("UPDATE plenum_cafm.buildings SET country_code = NULL WHERE building_id = %s", ids["b2"])


# ------------------------------------------------------------------ vendors
def test_a_vendor_carries_the_buildings_it_serves(client, boot, ids):
    v = add(client, "vendor", name="Kestrel Water", trade="Water hygiene", email="ops@kestrel.example", phone="020 7946 0000", accreditation="LCA", country="UK", buildings=[ids["b1"], ids["b2"]])
    r = one("vendors", "id", v["id"])
    assert (r["trade"], r["accreditation"], r["country"], r["status"], r["block_state"]) == ("Water hygiene", "LCA", "UK", "active", "Clear"), "the trade is kept in the words Hoistra compares"
    served = lambda: {str(x["building_id"]) for x in sql("SELECT building_id FROM plenum_cafm.vendor_buildings WHERE vendor_id = %s AND removed_at IS NULL", v["id"])}  # noqa: E731
    assert served() == {ids["b1"], ids["b2"]}
    out = client.patch(f"/api/records/vendor/{v['id']}", json={"data": {"buildings": [ids["b1"]]}}).json()
    assert served() == {ids["b1"]} and len(sql("SELECT 1 FROM plenum_cafm.vendor_buildings WHERE vendor_id = %s", v["id"])) == 2, "ended, not deleted"
    assert find(boot(), "vendors", id=v["id"])["buildings"] == [ids["b1"]]
    assert client.post(f"/api/undo/{out['undo']}").status_code == 200 and served() == {ids["b1"], ids["b2"]}


# ------------------------------------------------------------------ assets
def test_an_asset_has_what_value_at_risk_needs(client, ids):
    a = add(client, "asset", name="Chiller 4", building=ids["b1"], tag="CH-4", criticality="Critical", installed="2015-06-01", replacement=84000, life=20, condition=3, model="30XA")
    r = one("assets", "id", a["id"])
    assert (r["criticality"], float(r["replacement_value"]), r["replacement_currency"], float(r["design_life_years"]), r["condition_score"]) == ("critical", 84000.0, "GBP", 20.0, 3)
    assert r["condition_updated_at"] and r["model_number"] == r["model"] == "30XA"
    assert client.patch(f"/api/records/asset/{a['id']}", json={"data": {"condition": 7}}).json()["errors"]["condition"]


# ------------------------------------------------------------------ work orders
def test_a_work_order_is_counted_as_what_it_is(client, ids):
    w = add(client, "wo", title="Chiller 4 tripping", building=ids["b1"], asset=ids["a1"], priority="Critical", maintType="Reactive", estimate=450, description="Trips on high head pressure",
            kind="Repair", requester="Dana Reyes", requesterEmail="dana@example.com", scheduled="2026-12-03")
    r = one("work_orders", "id", w["id"])
    assert (r["wo_type"], r["maintenance_type"], r["priority"], r["request_type"]) == ("Reactive", "reactive", "critical", "repair")
    assert r["asset"] == "AHU-3 Air handling unit" and float(r["estimated_cost"]) == 450 and r["issue_description"] == "Trips on high head pressure", "the Maintenance grid reads these"
    assert (r["requester_name"], r["requester_email"], str(r["scheduled_date"])) == ("Dana Reyes", "dana@example.com", "2026-12-03")
    for a, body in (("approve-wo", {"why": ""}), ("start-wo", {})):
        change(client, "wo", w["id"], vendor=ids["v5"]) if a == "approve-wo" else None
        assert client.post(f"/api/actions/{a}", json={"id": w["id"]} | body).status_code == 200
    assert one("work_orders", "id", w["id"])["attended_at"], "response time is scored from here"
    doc = client.post("/api/files", files={"file": ("r.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")}).json()["result"]["document_id"]
    r = client.post("/api/actions/complete-wo", json={"id": w["id"], "firstFix": "Yes", "proof": [{"document_id": doc, "kind": "inspection_report", "reviewedBy": "Vendor"}]})
    assert r.status_code == 200, r.text
    r = one("work_orders", "id", w["id"])
    assert r["first_fix"] is True and r["recall"] is False and r["closed_at"] and r["completed_at"]


def test_editing_a_hoistra_record_leaves_the_rest_of_it_alone(client, boot, ids):
    """Records that came from Hoistra use its own words. Changing a title must not turn P2 into high, or a criticality of 3 into nothing."""
    w = add(client, "wo", title="Imported job", building=ids["b1"])
    sql_write("UPDATE plenum_cafm.work_orders SET priority = 'P2', wo_type = 'Statutory PPM', maintenance_type = NULL, request_type = 'bespoke' WHERE id = %s", w["id"])
    rec = find(boot(), "wos", id=w["id"])
    assert (rec["priority"], rec["maintType"]) == ("High", "Statutory"), "read as Hoistra reads them: P1 critical, P2 high, P3 medium, P4 low"
    change(client, "wo", w["id"], title="Imported job, renamed")
    r = one("work_orders", "id", w["id"])
    assert (r["title"], r["priority"], r["wo_type"], r["maintenance_type"], r["request_type"]) == ("Imported job, renamed", "P2", "Statutory PPM", None, "bespoke")

    a = add(client, "asset", name="Old pump", building=ids["b1"])
    sql_write("UPDATE plenum_cafm.assets SET criticality = '3', status = 'standby', model_number = 'ZX' WHERE id = %s", a["id"])
    change(client, "asset", a["id"], notes="Serviced")
    r = one("assets", "id", a["id"])
    assert (r["criticality"], r["status"], r["model_number"], r["notes"]) == ("3", "standby", "ZX", "Serviced")

    v = add(client, "vendor", name="Gone Away Ltd")
    sql_write("UPDATE plenum_cafm.vendors SET status = 'deleted' WHERE id = %s", v["id"])
    assert find(boot(), "vendors", id=v["id"])["retired"] is True
    change(client, "vendor", v["id"], phone="1")
    assert one("vendors", "id", v["id"])["status"] == "deleted", "an edit does not bring a retired vendor back"


# ------------------------------------------------------------------ parts and meters
def test_a_part_names_its_supplier_in_words(client, ids):
    p = add(client, "part", name="Run capacitor", partNo="CAP-40", quantity=3, minQuantity=2, maxQuantity=10, vendor=ids["v5"], warrantyMonths=12)
    r = one("spare_parts", "id", p["id"])
    name = one("vendors", "id", ids["v5"])["vendor_name"]
    assert (r["supplier"], r["vendor_name"], r["max_quantity"], r["warranty_months"]) == (name, name, 10, 12), "the reorder job reads the supplier as text"


def test_gas_is_kept_in_kwh_and_priced_as_gas(client, ids):
    r = client.post("/api/records/meter", json={"data": {"name": "Gas intake", "building": ids["b1"], "utility": "Gas"}})
    assert r.status_code == 422 and "priced" not in r.text and "Enter the gas price" in r.json()["errors"]["tariff"]
    assert "Water" in client.post("/api/records/meter", json={"data": {"name": "W", "building": ids["b1"], "utility": "Water"}}).json()["errors"]["utility"]
    m = add(client, "meter", name="Gas intake", building=ids["b1"], utility="Gas", tariff=0.062, mpan="123", serial="G4-778", readIn="m³")
    row = one("energy_meters", "id", m["id"])
    assert (row["meter_type"], row["mprn"], row["mpan"], float(row["tariff_gbp_per_kwh"]), row["dcc_device_id"]) == ("gas", "123", None, 0.062, "G4-778")
    assert client.post("/api/actions/add-reading", json={"id": m["id"], "value": 100}).status_code == 200
    x = sql("SELECT consumption_kwh, unit, value FROM plenum_cafm.meter_readings WHERE meter_id = %s", m["id"])[0]
    assert float(x["consumption_kwh"]) == 1122.06 and (x["unit"], x["value"]) == ("m³", "100.0"), "100 m³ x 1.02264 x 39.5 / 3.6, with what was typed kept beside it"


# ------------------------------------------------------------------ PPM
def test_a_ppm_appears_in_hoistras_visits_and_completing_it_scores_it(client, boot, ids):
    p = add(client, "ppm", title="AHU-3 six-monthly service", asset=ids["a1"], frequency="6-monthly", nextDue="2026-11-25", vendor=ids["v5"], hours=3)
    r = one("maintenance_plans", "id", p["id"])
    assert (r["frequency_type"], r["frequency_value"], r["maintenance_type"], r["building_code"]) == ("months", 6, "preventive", "BG-110") and r["sm_code"].startswith("PPM-")
    visits = lambda: sql("SELECT * FROM plenum_cafm.ppm_visits WHERE raw_metadata->>'maintenance_plan_id' = %s ORDER BY scheduled_date", p["id"])  # noqa: E731
    v = visits()
    assert [(str(x["scheduled_date"]), x["status"], x["frequency"], str(x["vendor_id"]), x["tolerance_days"]) for x in v] == [("2026-11-25", "Scheduled", "Six-monthly", ids["v5"], 14)]
    change(client, "ppm", p["id"], nextDue="2026-11-27")
    assert [str(x["scheduled_date"]) for x in visits()] == ["2026-11-27"], "moved, not doubled"
    w = client.post("/api/actions/raise-ppm", json={"id": p["id"]}).json()["result"]["wo"]
    assert one("work_orders", "id", w["id"])["wo_type"] == "PPM"
    assert client.post("/api/actions/approve-wo", json={"id": w["id"]}).status_code == 200
    doc = client.post("/api/files", files={"file": ("r.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")}).json()["result"]["document_id"]
    done = client.post("/api/actions/complete-wo", json={"id": w["id"], "proof": [{"document_id": doc, "kind": "inspection_report", "reviewedBy": "Vendor"}]})
    assert done.status_code == 200, done.text
    a, b = visits()
    assert (a["status"], a["completed_date"], a["variance_days"], a["within_tolerance"], str(a["work_order_id"])) == ("Completed", datetime.date(2026, 12, 1), 4, True, w["id"])
    assert (b["status"], str(b["scheduled_date"])) == ("Scheduled", "2027-05-27")
    assert client.post(f"/api/undo/{done.json()['undo']}").status_code == 200 and len(visits()) == 1


def test_a_plan_from_hoistra_uses_the_visit_already_scheduled(client, boot, ids):
    p = add(client, "ppm", title="Quarterly check", asset=ids["a1"], frequency="Quarterly", nextDue="2026-12-10", vendor=ids["v5"], code="SM-77")
    sql_write("UPDATE plenum_cafm.ppm_visits SET source = 'migration', raw_metadata = '{}' WHERE ppm_ref = 'SM-77'")  # as a migrated plan's visit looks
    change(client, "ppm", p["id"], nextDue="2026-12-12")
    v = sql("SELECT scheduled_date, source FROM plenum_cafm.ppm_visits WHERE ppm_ref = 'SM-77'")
    assert [(str(x["scheduled_date"]), x["source"]) for x in v] == [("2026-12-12", "migration")]
