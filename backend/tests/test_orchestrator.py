"""Ask Hoistra: what the CMMS sends to Hoistra's orchestrator, and what it passes on to the screen. A stand-in plays Hoistra."""
import json
import threading
from http import HTTPStatus
from types import SimpleNamespace

import pytest
from websockets.sync.server import serve

from app import main, orchestrator

SID = "cmms-0123456789"
ANSWER = "Two certificates have **expired**.\n\n| Certificate | Building |\n|---|---|\n| EICR | Bishopsgate Tower |"


@pytest.fixture
def hoistra(monkeypatch):
    got = {"events": [], "seen": [], "refuse": False}

    def talk(ws):
        got["seen"].append({"path": ws.request.path, "offered": ws.request.headers.get("Sec-WebSocket-Protocol"), "said": json.loads(ws.recv())})
        for e in got["events"]:
            ws.send(json.dumps(e))

    def gate(conn, request):
        return conn.respond(HTTPStatus.FORBIDDEN, "") if got["refuse"] else None

    server = serve(talk, "127.0.0.1", 0, subprotocols=[orchestrator.PROTOCOL], process_request=gate)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(orchestrator, "URL", f"http://127.0.0.1:{server.socket.getsockname()[1]}")
    yield got
    server.shutdown()


def ask(client, text="Which certificates have expired?", **kw):
    headers = kw.pop("headers", {})
    r = client.post("/api/orchestrator/ask", json={"message": text, "session_id": SID} | kw, headers=headers)
    if r.status_code != 200:
        return r
    assert r.headers["content-type"].startswith("text/event-stream")
    return [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: ")]


def test_a_question_goes_to_hoistra_as_the_person_asking_and_comes_back_as_an_answer(client, hoistra):
    hoistra["events"] = [{"type": "reasoning", "label": "Domain routing", "text": "Read the question -> compliance"}, {"type": "tool_started", "tool": "x", "domain": "udr", "input": {"secret": 1}},
                         {"type": "answer_delta", "text": "Two certificates have expired, both at Bishopsgate Tower."},
                         {"type": "workflow_completed", "answer": ANSWER, "session_id": SID, "tool_calls": [{"tool": "answer_from_records"}], "citations": [{"title": "EICR 2021.pdf"}, {"title": "EICR 2021.pdf"}]},
                         {"type": "reasoning", "label": "Layout", "text": "Laying the answer out for the chat."}, {"type": "answer_view", "view": {"v": 1}}]
    out = ask(client, context="On the Compliance page.", headers={"X-Scope-Country": "uk", "X-Scope-Building": "not-an-id"})
    assert [x["type"] for x in out] == ["step", "step", "draft", "answer", "end"]
    assert out[1]["text"] == "Reading the records" and "secret" not in json.dumps(out)
    assert out[3]["text"] == ANSWER and out[3]["sources"] == ["EICR 2021.pdf"] and out[3]["changed"] is False
    sent = hoistra["seen"][0]
    token = client.headers["Authorization"][7:]
    assert sent["offered"].replace(" ", "") == f"{orchestrator.PROTOCOL},{token}"
    assert sent["path"] == f"/api/workflow/ws/{SID}?scope_country=UK"
    assert sent["said"] == {"message": "Which certificates have expired?", "context": "On the Compliance page."}, "an ordinary account never names a company"


def test_only_a_super_admin_names_the_company_in_view(client, hoistra, monkeypatch):
    hoistra["events"] = [{"type": "workflow_completed", "answer": "ok", "session_id": SID}]
    real = main.principal
    monkeypatch.setattr(main, "principal", lambda req: SimpleNamespace(**(vars(real(req)) | {"org_id": "c0", "is_superadmin": True})))
    ask(client)
    assert hoistra["seen"][0]["said"]["organization_id"] == "c0"


def test_a_layout_is_not_shown_as_words_and_a_change_is_reported(client, hoistra):
    hoistra["events"] = [{"type": "answer_delta", "text": 'root = Answer([h, t])\nh = Headline("Two certificates have expired")'},
                         {"type": "workflow_completed", "answer": "Done.", "tool_calls": [{"tool": "confirm_intelligent_work_order_creation"}]}]
    out = ask(client)
    assert [x["type"] for x in out] == ["answer", "end"] and out[0]["changed"] is True and out[0]["session_id"] == SID


def test_what_goes_wrong_is_said_plainly(client, hoistra, monkeypatch):
    hoistra["events"] = [{"type": "reasoning", "text": "Reading"}]
    assert "closed before the answer" in ask(client)[-2]["text"]
    hoistra["events"] = [{"type": "error", "error": "The model provider did not answer."}]
    assert ask(client)[0] == {"type": "error", "text": "The model provider did not answer."}
    hoistra["events"] = [{"type": "gate_interrupt", "payload": {"question": "Map these columns?"}, "session_id": SID}]
    assert ask(client)[0]["type"] == "gate"
    hoistra["refuse"] = True
    assert ask(client)[0]["fresh"] is True
    monkeypatch.setattr(orchestrator, "URL", "http://127.0.0.1:9")
    out = ask(client)
    assert out[0]["offline"] is True and out[0]["text"] == orchestrator.NOT_RUNNING
    assert client.get("/api/orchestrator").json() == {"connected": False, "reason": orchestrator.NOT_RUNNING}


def test_it_is_refused_when_signed_out_unconnected_read_only_or_malformed(client, hoistra, monkeypatch):
    assert client.post("/api/orchestrator/ask", json={"message": "x", "session_id": SID}, headers={"Authorization": ""}).status_code == 401
    assert ask(client, text="  ").status_code == 422 and ask(client, session_id="../x").status_code == 422
    monkeypatch.setattr(main, "settings", SimpleNamespace(**(vars(main.settings) | {"read_only": True})))
    assert ask(client).status_code == 409 and "read-only" in client.get("/api/orchestrator").json()["reason"]
    monkeypatch.undo()
    monkeypatch.setattr(orchestrator, "URL", "")
    assert ask(client).status_code == 409 and client.get("/api/orchestrator").json()["connected"] is False
    assert not hoistra["seen"], "nothing reached Hoistra"
