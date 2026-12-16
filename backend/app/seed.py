"""Example data for a LOCAL database: one company, two buildings and the linked records the screens show.

Refuses to run against anything but a local database, and refuses to run twice. Dates are written relative
to today, so the example stays meaningful whenever it is loaded.

    CMMS_DATABASE_URL=postgresql://cmms:cmms-local-only@127.0.0.1:55432/cmms uv run python -m app.seed
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from . import auth, config, db, rules
from .changes import ChangeSet
from .store import Store

ORG = "00000000-0000-4000-8000-000000000001"
ADMIN = "00000000-0000-4000-8000-0000000000a1"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "db", "::1"}


def _check_local(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host not in LOCAL_HOSTS:
        sys.exit(f"Refusing to seed {host}: example data only goes into a local database.")


def seed(conn, today: date, admin_password: str) -> dict:
    """Write the example company. Returns the ids tests refer to."""
    S = db._schema
    if conn.execute(f"SELECT 1 FROM {S}.organizations WHERE id = %s", (ORG,)).fetchone():
        raise RuntimeError("The example company is already in this database.")
    D = lambda n: (today + timedelta(days=n)).isoformat()  # noqa: E731
    conn.execute(f"INSERT INTO {S}.organizations (id, name, status) VALUES (%s, %s, 'active')", (ORG, "Example Estates (example data)"))
    people = [(ADMIN, "Asha Patel", "asha.patel@example.com", "admin", "Estates manager"),
              (str(uuid.uuid4()), "Priya Nair", "priya.nair@example.com", "admin", "Estates coordinator"),
              (str(uuid.uuid4()), "Lee Morgan", "lee.morgan@example.com", "user", "Technician"),
              (str(uuid.uuid4()), "Sam Okafor", "sam.okafor@example.com", "user", "Technician"),
              (str(uuid.uuid4()), "Tom Reilly", "tom.reilly@example.com", "user", "Requester")]
    pw = auth.hash_password(admin_password)
    for i, (uid, name, email, prole, job) in enumerate(people):
        conn.execute(f"INSERT INTO {S}.users (id, organization_id, full_name, email, password_hash, platform_role, role, status, email_verified, is_group) "
                     f"VALUES (%s, %s, %s, %s, %s, %s, %s, 'active', true, false)", (uid, ORG, name, email, pw if i == 0 else "!example-no-login", prole, job))
        if job == "Technician":  # in Hoistra a technician is a user with a technicians row
            conn.execute(f"INSERT INTO {S}.technicians (id, organization_id, user_id, full_name, user_full_name, availability_status) "
                         f"VALUES (%s, %s, %s, %s, %s, 'available')", (str(uuid.uuid4()), ORG, uid, name, name))

    cs = ChangeSet(conn, org_id=ORG, actor="seed", user_id=ADMIN, action="seed")
    st = Store(conn, ORG, today).load()
    st.cs = cs
    a = rules.Actor(ADMIN, "Asha Patel", "admin")
    src = {"k": "import", "label": "Example data"}

    def save(e, d, **kw):
        return rules.save(st, a, e, d, source=kw.pop("source", src), skip_validation=True, **kw)

    b1 = save("building", {"name": "Bishopsgate Tower", "code": "BG-110", "primaryUse": "Commercial", "floors": 32, "gfa": 482000})
    b2 = save("building", {"name": "Aire Mill Court", "code": "AMC-02", "primaryUse": "Commercial", "floors": 8, "gfa": 64500})
    v1 = save("vendor", {"name": "Apex Mechanical", "code": "APX-001", "trade": "HVAC", "contact": "R. Okafor", "email": "service@apex-mech.example", "phone": "020 7946 0101"})
    v2 = save("vendor", {"name": "Northline Lifts", "trade": "Lifts", "contact": "J. Price", "email": "ops@northline.example"})
    v3 = save("vendor", {"name": "Sentinel Fire", "trade": "Fire safety", "contact": "A. Shah", "email": "desk@sentinelfire.example"})
    v4 = save("vendor", {"name": "Coolflow Chillers", "trade": "Chillers", "contact": "M. Duarte", "email": "help@coolflow.example"})
    v5 = save("vendor", {"name": "Thamesside Air", "trade": "HVAC", "contact": "L. Brandt", "email": "jobs@thamesside-air.example"})
    a1 = save("asset", {"name": "AHU-3 Air handling unit", "tag": "AHU-3", "building": b1["id"], "location": "Plant room, Level B2", "category": "HVAC", "vendor": v1["id"],
                        "status": "Active", "criticality": "High", "manufacturer": "Daikin", "model": "D-AHU Pro 60", "serial": "DK60-88213", "installed": "2019-04-11"})
    a2 = save("asset", {"name": "CH-1 Chiller", "tag": "CH-1", "building": b1["id"], "location": "Roof plant, Level 33", "category": "Cooling", "vendor": v4["id"], "status": "Active"})
    a3 = save("asset", {"name": "Lift L2 Passenger lift", "tag": "L2", "building": b1["id"], "location": "Core B", "category": "Lifts", "vendor": v2["id"], "status": "Active", "criticality": "High"})
    save("asset", {"name": "FAP-1 Fire alarm panel", "tag": "FAP-1", "building": b1["id"], "location": "Security office", "category": "Fire safety", "vendor": v3["id"], "status": "Active"})
    a5 = save("asset", {"name": "BLR-1 Gas boiler", "tag": "BLR-1", "building": b2["id"], "location": "Basement plant room", "category": "Heating", "vendor": v1["id"], "status": "Active"})
    # vendor certificates: Apex's CHAS has lapsed, so Apex is blocked; Coolflow and Thamesside hold SafeContractor
    for vid, typ, no, exp in [(v1["id"], "CHAS", "CHAS-88120", D(-17)), (v1["id"], "Public liability insurance", "PL-55-9921", D(120)),
                              (v2["id"], "SafeContractor", "SC-20931", D(70)), (v3["id"], "BAFE SP203", "BAFE-0412", D(35)),
                              (v4["id"], "SafeContractor", "SC-27410", D(107)), (v5["id"], "SafeContractor", "SC-31877", D(162))]:
        c = save("cert", {"type": typ, "holder": "Vendor", "vendor": vid, "certNo": no, "issued": D(-300), "expires": exp})
        raw = {"verification": {"status": "human_verified", "verified": True, "channel": "human", "checked_by": ADMIN, "checked_at": D(-10)}, "cmms_source": src}
        cs.update("compliance_certificates", c["id"], {"raw_metadata": raw})
    c41 = save("cert", {"type": "EICR", "holder": "Building", "building": b1["id"], "vendor": v3["id"], "certNo": "EICR-301-2021", "issued": "2021-12-20", "expires": D(19)})
    c43 = save("cert", {"type": "LOLER thorough examination", "holder": "Building", "building": b1["id"], "asset": a3["id"], "vendor": v2["id"], "certNo": "LOL-L2-0626", "issued": D(-166), "expires": D(17)})
    c44 = save("cert", {"type": "Gas safety", "holder": "Building", "building": b2["id"], "asset": a5["id"], "vendor": v1["id"], "certNo": "GS-304-1125", "issued": D(-376), "expires": D(-11)})
    p11 = save("part", {"name": "Fan belt SPA-1250", "partNo": "SPA-1250", "asset": a1["id"], "quantity": 1, "minQuantity": 2, "unitCost": 38, "vendor": v1["id"], "store": "B2-4"})
    save("part", {"name": "G4 panel filter 592x592", "partNo": "G4-592", "asset": a1["id"], "quantity": 14, "minQuantity": 12, "unitCost": 22, "vendor": v1["id"], "store": "B2-5"})
    p14 = save("part", {"name": "Door edge light curtain", "partNo": "LC-DE2", "asset": a3["id"], "quantity": 0, "minQuantity": 1, "unitCost": 610, "vendor": v2["id"]})
    m21 = save("meter", {"name": "AHU-3 electricity sub-meter", "building": b1["id"], "asset": a1["id"], "utility": "Electricity", "unit": "kWh", "mpan": "SUB-B2-AHU3"})
    m22 = save("meter", {"name": "Main incomer", "building": b1["id"], "utility": "Electricity", "unit": "kWh", "mpan": "1200051234567"})
    m24 = save("meter", {"name": "Boiler gas meter", "building": b2["id"], "asset": a5["id"], "utility": "Gas", "unit": "m³", "mpan": "7451208"})
    base = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
    for m, start, spike in [(m21, 1180, True), (m22, 48600, False), (m24, 2350, False)]:
        for i in range(12):
            v = start * (1 + 0.03 * ((i % 4) - 1.5) / 1.5) + (start * 0.42 if spike and i >= 9 else 0)
            conn.execute(f"INSERT INTO {S}.meter_readings (id, organization_id, meter_id, asset_id, reading_at, consumption_kwh, source, unit) "
                         f"VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'manual', %s)", (ORG, m["id"], m.get("asset") or None, base - timedelta(days=7 * (11 - i)), round(v), m["unit"]))
    ppm31 = save("ppm", {"title": "AHU-3 quarterly service", "asset": a1["id"], "frequency": "Quarterly", "nextDue": D(7), "vendor": v1["id"], "statutory": "No"})
    save("ppm", {"title": "L2 six-monthly thorough examination", "asset": a3["id"], "frequency": "6-monthly", "nextDue": D(18), "vendor": v2["id"],
                 "statutory": "Yes", "certType": "LOLER thorough examination"})
    # Work orders start Awaiting approval. The fan belt waits (its vendor, Apex, is blocked, so approving it needs a reason);
    # the CH-1 oil top-up is approved; the L2 light curtain is approved and in progress, waiting for its part.
    w1 = save("wo", {"title": "Replace AHU-3 supply fan belt", "building": b1["id"], "asset": a1["id"], "ppm": ppm31["id"], "priority": "High", "due": D(3), "vendor": v1["id"]})
    rules.add_tasks(st, w1["id"], rules.suggested_tasks(st, a1["id"]))
    w2 = save("wo", {"title": "Top up CH-1 compressor oil", "building": b1["id"], "asset": a2["id"], "priority": "Medium", "due": D(9), "vendor": v4["id"]})
    rules.approve_wo(st, a, w2["id"])
    w3 = save("wo", {"title": "Fix L2 door light curtain", "building": b1["id"], "asset": a3["id"], "priority": "High", "due": D(1), "vendor": v2["id"]})
    rules.approve_wo(st, a, w3["id"])
    rules.start_wo(st, a, w3["id"])
    rules.issue_part(st, a, w3["id"], p14["id"], 1)
    save("request", {"title": "Plant room B2 unusually warm, AHU-3 noisy", "building": b1["id"], "asset": a1["id"], "raisedBy": "Security, Level B2", "priority": "Medium",
                     "raised": datetime.combine(today - timedelta(days=1), datetime.min.time().replace(hour=9, minute=30), tzinfo=timezone.utc).isoformat()})
    save("po", {"part": p14["id"], "quantity": 2, "vendor": v2["id"], "status": "Awaiting approval"})
    team = save("team", {"name": "Site technicians", "description": "In-house mechanical and electrical"})
    cs.finish("Example data loaded")
    return {"org": ORG, "admin": ADMIN, "b1": b1["id"], "b2": b2["id"], "v1": v1["id"], "v5": v5["id"], "a1": a1["id"], "a3": a3["id"], "a5": a5["id"],
            "c41": c41["id"], "c43": c43["id"], "c44": c44["id"], "p11": p11["id"], "p14": p14["id"], "m21": m21["id"], "w1": w1["id"], "w2": w2["id"], "w3": w3["id"], "team": team["id"]}


if __name__ == "__main__":
    s = config.load()
    _check_local(s.database_url)
    pw = os.environ.get("CMMS_SEED_ADMIN_PASSWORD") or ""
    if len(pw) < 12:
        sys.exit("Set CMMS_SEED_ADMIN_PASSWORD (12+ characters) for the example admin account asha.patel@example.com.")
    db.init(s)
    with db.connection() as conn:
        ids = seed(conn, s.today, pw)
    print("Example data loaded. Sign in as asha.patel@example.com.")
