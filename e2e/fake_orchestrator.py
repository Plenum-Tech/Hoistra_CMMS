"""A stand-in for Hoistra's orchestrator, for the browser checks only: the same addresses and events, canned answers.
   python e2e/fake_orchestrator.py <port>"""
import json
import sys
import time
from http import HTTPStatus

from websockets.datastructures import Headers
from websockets.http11 import Response
from websockets.sync.server import serve

THREADS: dict[str, list[dict]] = {}
ANSWER = """## Expired certificates

**Aire Mill Court** has one certificate that has lapsed. Asset BLR-1 depends on it.

| Certificate | Building | Days over |
|---|---|---:|
| GS-304-1125 | Aire Mill Court | 11 |
| <script>alert(1)</script> | Nowhere | 0 |

1. Book the renewal.
2. Keep BLR-1 off until it is done.
   - Tell *Apex Mechanical*.

See [the HSE page](https://www.hse.gov.uk/gas/) or [the register](?page=compliance)."""


def http(conn, request):
    path = request.path.split("?")[0]
    if path.startswith("/api/workflow/ws/"):
        return None
    body, status = {"status": "ok"}, HTTPStatus.OK
    if path.startswith("/api/threads/"):
        turns = THREADS.get(path.rsplit("/", 1)[1])
        body, status = ({"ok": True, "thread": {"id": path.rsplit("/", 1)[1], "title": "t", "turns": turns}}, HTTPStatus.OK) if turns else ({"detail": "no"}, HTTPStatus.NOT_FOUND)
    data = json.dumps(body).encode()
    return Response(status.value, status.phrase, Headers({"Content-Type": "application/json", "Content-Length": str(len(data)), "Connection": "close"}), data)


def talk(ws):
    said = json.loads(ws.recv())
    q, sid = said["message"], ws.request.path.split("?")[0].rsplit("/", 1)[1]
    send = lambda **e: ws.send(json.dumps(e))  # noqa: E731
    send(type="reasoning", label="Query understanding", text="Read the question, it needs compliance", domain="orchestrator")
    time.sleep(0.3)
    send(type="tool_started", tool="answer_from_records", domain="compliance", input={})
    if "slow" in q:
        time.sleep(20)
    time.sleep(0.4)
    answer = ("I was told: " + (said.get("context") or "nothing")) if "context" in q else ANSWER
    for i in range(0, 120, 30):
        send(type="answer_delta", text=answer[i:i + 30])
        time.sleep(0.05)
    THREADS.setdefault(sid, []).append({"question": q, "answer": answer, "answered_at": "2026-12-16T12:00:00+00:00"})
    send(type="workflow_completed", answer=answer, session_id=sid, tool_calls=[], citations=[{"title": "Gas_safety_2025.pdf"}])
    send(type="answer_view", session_id=sid, view=None)


if __name__ == "__main__":
    with serve(talk, "127.0.0.1", int(sys.argv[1]), subprotocols=["hoistra.auth.bearer"], process_request=http) as s:
        s.serve_forever()
