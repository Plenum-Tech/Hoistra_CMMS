"""The parts that were half done: files Hoistra can search and open, a new building's portfolio, money in the right
currency, a vendor's link to one job, and who is in today."""
import base64
import io
import json
import time

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from conftest import TEST_URL, find
from doc_helpers import pdf_with, sql
from test_status_and_documents import act, new_wo, technician_headers, undo


def send(client, name, data, ctype="application/pdf", **form):
    r = client.post("/api/files", files={"file": (name, data, ctype)}, data=form)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ a file's text, where Hoistra searches
def test_a_documents_text_is_searchable_in_hoistra_and_goes_with_undo(client, ids):
    out = send(client, "chiller-agreement.pdf", pdf_with("The vendor attends within four hours of a chiller failure."), building=ids["b1"], kind="contract", note="Chiller cover")
    did = out["result"]["document_id"]
    assert out["result"]["searchable"] is True
    # Hoistra's own search: the register's file name joined to the text (engines/document_search.py)
    rows = sql("SELECT k.chunk_text, k.page_start, i.status, i.id::text AS iid FROM plenum_cafm.documents d JOIN plenum_cafm.ingestion_documents i ON i.original_filename = d.file_name "
               "JOIN plenum_cafm.document_chunks k ON k.ingestion_id = i.id WHERE d.document_id = %s AND to_tsvector('english', k.chunk_text) @@ plainto_tsquery('english', 'chiller failure')", did)
    assert len(rows) == 1 and "four hours" in rows[0]["chunk_text"] and (rows[0]["page_start"], rows[0]["status"], rows[0]["iid"]) == (1, "indexed", did)
    log = sql("SELECT detail::text AS d FROM plenum_cafm.ops_audit_log WHERE id = %s", out["undo"])[0]["d"]
    assert "four hours" not in log, "the text is not copied into the change log"
    undo(client, out)
    assert not sql("SELECT 1 FROM plenum_cafm.document_chunks WHERE ingestion_id = %s", did) and not sql("SELECT 1 FROM plenum_cafm.ingestion_documents WHERE id = %s", did)


def test_a_second_file_of_the_same_name_is_never_answered_from_the_firsts_text(client, ids):
    with psycopg.connect(TEST_URL, autocommit=True) as c:  # another company's file, as Hoistra keeps it
        c.execute("INSERT INTO plenum_cafm.ingestion_documents (original_filename, status) VALUES ('lease.pdf', 'indexed')")
    a = send(client, "lease.pdf", pdf_with("Break clause on page twelve."), building=ids["b1"], kind="contract")["result"]
    b = send(client, "lease.pdf", pdf_with("A different lease."), building=ids["b1"], kind="contract")["result"]
    assert (a["file_name"], b["file_name"]) == ("lease (2).pdf", "lease (3).pdf")


def test_no_text_is_read_from_private_papers_scans_or_broken_files(client):
    secret = send(client, "passport.pdf", pdf_with("Passport number 123456789"), private="1")["result"]
    assert not secret["searchable"] and not sql("SELECT 1 FROM plenum_cafm.ingestion_documents WHERE id = %s", secret["document_id"])
    assert not send(client, "broken.pdf", b"%PDF-1.4\nnot really")["result"]["searchable"], "a damaged file is kept, without text"
    from app import doctext
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Isolate </w:t></w:r><w:r><w:t>first</w:t></w:r></w:p></w:body></w:document>')
    assert doctext.read("m.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buf.getvalue()) == [(None, "Isolate first")]
    parts = doctext.chunks([(3, "One sentence here. " * 200)])
    assert len(parts) > 2 and all(len(x["text"]) <= 1200 and x["page"] == 3 for x in parts)


# ------------------------------------------------------------------ the file itself, in Hoistra's storage
def test_files_go_to_a_private_container_and_only_that_account_is_read(monkeypatch):
    from app import share
    calls, made = [], []

    def fake(method, url, params=None, content=None, headers=None, timeout=None):
        calls.append((method, url, params, headers))
        if params == {"restype": "container"}:
            made.append(headers)
            return httpx.Response(201)
        if method == "PUT" and not made:
            return httpx.Response(404, text="<Code>ContainerNotFound</Code>")
        return httpx.Response(201 if method == "PUT" else 200, content=b"%PDF", headers={"content-type": "application/pdf"})

    monkeypatch.setattr(httpx, "request", fake)
    box = share.Store("DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=" + base64.b64encode(b"k" * 32).decode() + ";EndpointSuffix=core.windows.net", "cmms-files")
    url = box.put("org-1/a b.pdf", b"%PDF", "application/pdf")
    assert url == "https://acct.blob.core.windows.net/cmms-files/org-1/a%20b.pdf" and [c[0] for c in calls] == ["PUT", "PUT", "PUT"]
    assert "x-ms-blob-public-access" not in made[0], "the container is private"
    assert box.get(url) == (b"%PDF", "application/pdf")
    n = len(calls)
    assert box.get("https://acct.blob.core.windows.net.evil.example/x.pdf") is None and box.get("http://169.254.169.254/") is None and len(calls) == n, "never fetched"


# ------------------------------------------------------------------ a new building takes the chosen portfolio
def test_a_new_building_joins_the_portfolio(client, monkeypatch):
    from test_stage3 import GOOD
    org = "00000000-0000-4000-8000-000000000001"
    with psycopg.connect(TEST_URL, autocommit=True, row_factory=dict_row) as c:
        pid = str(c.execute("INSERT INTO plenum_cafm.portfolios (portfolio_id, name, organization_id) VALUES (gen_random_uuid(), 'North', %s) RETURNING portfolio_id", (org,)).fetchone()["portfolio_id"])
    assert {"id": pid, "name": "North"} in client.get("/api/buildings/options").json()["portfolios"]
    r = client.post("/api/buildings", json={"data": GOOD | {"name": "North One", "portfolio_id": pid}})
    assert r.status_code == 200, r.text
    assert sql("SELECT portfolio_id::text AS p FROM plenum_cafm.buildings WHERE building_id = %s", r.json()["result"]["id"])[0]["p"] == pid
    assert client.post("/api/buildings", json={"data": GOOD | {"portfolio_id": "00000000-0000-4000-8000-00000000beef"}}).json()["errors"] == {"portfolio_id": "That portfolio is not on record."}
    undo(client, r.json())
    from app import buildings
    seen = []

    def fake(method, url, headers=None, timeout=None, **kw):
        if method == "GET":
            return httpx.Response(200, json={"building_code": "B-50"})
        seen.append((method, url.split("/api/")[1], kw.get("json"), kw.get("params")))
        return httpx.Response(201, json={"ok": True, "building_id": "b-9"}) if method == "POST" else httpx.Response(500 if "fails" in url else 200, json={})

    monkeypatch.setattr(httpx, "request", fake)
    assert buildings.hoistra_create("t", {}, GOOD, "x", "org-1", ("p-1", ["b-1", "b-2"]))["warnings"] == []
    assert seen[1] == ("PUT", "portfolios/p-1/buildings", {"building_ids": ["b-1", "b-2", "b-9"]}, {"organization_id": "org-1"}), "the ones it had stay in it"
    assert "add it there in Hoistra" in buildings.hoistra_create("t", {}, GOOD, "x", "org-1", ("fails", []))["warnings"][0]


def test_a_contracts_value_keeps_its_country(client, boot, ids):
    v = find(boot(), "vendors", name="Coolflow Chillers")["id"]
    r = act(client, "add-vendor-contract", id=v, name="US cover", value=1200, country="US")
    assert r.status_code == 200 and next(c for c in r.json()["result"]["vendor"]["contracts"] if c["name"] == "US cover")["country"] == "US"
    undo(client, r.json())


# ------------------------------------------------------------------ the vendor's link
def test_a_vendors_link_opens_one_job_and_lets_them_choose_or_write_its_sop(client, boot, ids):
    v = find(boot(), "vendors", name="Coolflow Chillers")["id"]
    w = new_wo(client, ids, title="Service chiller 1", vendor=v)
    link = lambda: client.post(f"/api/work-orders/{w['id']}/vendor-link")  # noqa: E731
    assert link().status_code == 409, "not before it is approved"
    r = act(client, "approve-wo", id=w["id"], why="The test vendor")
    assert r.status_code == 200, r.text
    assert client.post(f"/api/work-orders/{w['id']}/vendor-link", headers=technician_headers(boot)).status_code == 403
    path = link().json()["result"]["path"]
    token = path.split("#")[1]
    V = {"Authorization": "", "X-Vendor-Link": token}
    job = client.get("/api/vendor-job", headers=V).json()
    assert (job["title"], job["vendor"], job["steps"]) == ("Service chiller 1", "Coolflow Chillers", []) and "email" not in json.dumps(job)
    made = client.post("/api/vendor-job/sop", headers=V, json={"new": {"name": "Chiller service (Coolflow)", "steps": [{"text": "Isolate"}, {"text": "Clean the condenser"}]}})
    assert made.status_code == 200 and [s["t"] for s in made.json()["steps"]] == ["Isolate", "Clean the condenser"], made.text
    assert any(s["name"] == "Chiller service (Coolflow)" for s in client.get("/api/sops").json()["sops"]), "it is in the library first"
    assert client.post("/api/vendor-job/step", headers=V, json={"index": 0, "done": True}).json()["steps"][0]["done"] is True
    assert client.post("/api/vendor-job/step", headers=V, json={"index": 99, "done": True}).status_code == 409
    for bad in (token[:-1] + ("0" if token[-1] != "0" else "1"), "", "x.y", token.split(".")[0] + "."):
        assert client.get("/api/vendor-job", headers={"Authorization": "", "X-Vendor-Link": bad}).status_code == 403
    assert client.get("/api/bootstrap", headers=V).status_code == 401, "the link signs nobody in"
    other = next(x["id"] for x in boot()["records"]["vendors"] if x["id"] != v)
    assert act(client, "assign-wo", id=w["id"], vendor=other, why="Changed our mind").status_code == 200
    assert client.get("/api/vendor-job", headers=V).status_code == 403, "given to someone else: the link stops"


def test_a_vendors_link_runs_out(tmp_path, monkeypatch):
    from app import auth, vendor_link
    token, _ = vendor_link.make(str(tmp_path), "o", {"id": "w", "vendor": "v"})
    assert vendor_link.read(str(tmp_path), token)["w"] == "w", "the key outlives a restart"
    assert oct((tmp_path / ".link-key").stat().st_mode & 0o777) == "0o600"
    now = time.time()
    monkeypatch.setattr(vendor_link.time, "time", lambda: now + 15 * 86400)
    with pytest.raises(auth.AuthError):
        vendor_link.read(str(tmp_path), token)


# ------------------------------------------------------------------ who is in today
def test_people_are_marked_present_or_absent_for_the_day(client, boot):
    people = {x["name"]: x for x in client.get("/api/home").json()["presence"]["roll"]}
    lee = people["Lee Morgan"]
    assert lee["state"] == ""
    mark = lambda who, state, **kw: client.post("/api/home/presence", json={"who": who, "state": state}, **kw)  # noqa: E731
    state = lambda: next(x["state"] for x in client.get("/api/home").json()["presence"]["roll"] if x["who"] == lee["who"])  # noqa: E731
    assert mark(lee["who"], "present").status_code == 200 and state() == "present"
    assert mark(lee["who"], "absent").status_code == 200 and state() == "absent", "the last mark counts"
    assert mark(lee["who"], "").status_code == 200 and state() == ""
    tech = technician_headers(boot)
    assert mark(lee["who"], "present", headers=tech).status_code == 200, "they mark themselves"
    assert mark(people["Asha Patel"]["who"], "absent", headers=tech).status_code == 409, "and nobody else"
    assert mark(lee["who"], "asleep").status_code == 422 and mark("user:nobody", "present").status_code == 409
