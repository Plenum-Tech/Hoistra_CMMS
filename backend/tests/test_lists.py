"""Long lists: the list read stays light, and an opened work order is complete."""
from app import store
from conftest import find


def test_the_list_and_the_opened_record_agree(client, boot, ids):
    client.post("/api/actions/add-update", json={"id": ids["w2"], "text": "Called the vendor"})
    for w in boot()["records"]["wos"]:
        full = client.get(f"/api/records/wo/{w['id']}")
        assert full.status_code == 200, full.text
        assert w["light"] is True and "light" not in full.json()
        skip = {"light", "updates", "attachments", "sent"}
        assert {k: v for k, v in w.items() if k not in skip} == {k: v for k, v in full.json().items() if k not in skip}
    assert [u["t"] for u in client.get(f"/api/records/wo/{ids['w2']}").json()["updates"]][-1] == "Called the vendor"
    assert find(boot(), "wos", id=ids["w2"])["updates"] == [], "updates come with the opened record"


def test_every_column_a_record_reads_is_in_the_list_query():
    """The list names its columns; a field read from a column left out would silently be empty."""
    class Row(dict):
        seen: set = set()

        def get(self, k, d=None):
            Row.seen.add(k)
            return d

        def __getitem__(self, k):
            Row.seen.add(k)
            return "00000000-0000-4000-8000-000000000001"
    st = store.Store(None, "o", None)
    st.wo_rec(Row(), {})
    st.request_rec(Row())
    assert Row.seen - set(store.WO_COLUMNS) == set()


def test_a_work_order_outside_the_company_is_not_found(client):
    assert client.get("/api/records/wo/11111111-1111-4111-8111-111111111111").status_code == 404
    assert client.get("/api/records/wo/not-an-id").status_code == 404


def test_big_answers_are_compressed(client):
    r = client.get("/api/bootstrap", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
