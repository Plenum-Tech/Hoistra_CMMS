"""Ask Hoistra: the CMMS's line to Hoistra's orchestrator (svc-deepagents), the same one behind Hoistra's own chat.

A question goes there with the caller's own Hoistra token, the company in view and the scope bar, so the answer
covers exactly what that person may see in Hoistra. The conversation is kept by Hoistra and shows up in its
sessions too. The CMMS adds nothing of its own to the answer and never sends anybody else's credential.

Hoistra streams over a WebSocket that takes the token in the handshake. That stays on the server side here: the
browser gets one server-sent event stream from the CMMS, trimmed to what the screen shows.

  step    {text, domain}        what it is doing now
  draft   {text}                the answer's words as they are written; replaced by the answer
  answer  {text, session_id, sources, changed}
  gate    {text, session_id}    Hoistra needs a decision that is made in Hoistra
  error   {text}
  end     {}

After the answer Hoistra lays it out for its own chat, so the line is kept open until Hoistra closes it. The
browser has its answer by then.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, AsyncIterator
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from . import auth

log = logging.getLogger("cmms.orchestrator")

URL = (os.environ.get("CMMS_ORCHESTRATOR_URL") or os.environ.get("DEEP_AGENTS_BASE_URL") or ("" if auth.MODE == "local" else "http://127.0.0.1:8008")).rstrip("/")
PROTOCOL = "hoistra.auth.bearer"  # Hoistra's marker for a token carried in a socket's handshake
MAX_MESSAGE = 8000
QUIET = 15  # seconds without news before a keep-alive, so no proxy closes the line
LONGEST = 300  # seconds one question may take
SESSION = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
NOT_RUNNING = "Hoistra’s orchestrator is not answering right now."

# What each part of Hoistra is doing, in the words the CMMS uses for it.
READING = {"udr": "Reading the records", "wo_engine": "Reading work orders", "compliance": "Reading certificates", "contract_performance": "Reading vendor performance",
           "energy_intelligence": "Reading energy and meters", "doc_rag": "Reading documents", "migration": "Reading imports"}
# Tools that change a record. After one of these the screens read their records again.
WRITES = re.compile(r"(^|_)(create|update|delete|approve|confirm|assign|close|send)_")
# Hoistra's chat answers can be drafted in its layout language. The finished answer is always plain Markdown.
LAYOUT = re.compile(r"^\s*(```|[A-Za-z_]\w*\s*=\s*[A-Z\[])", re.M)


def enabled() -> bool:
    return bool(URL)


def connected() -> bool:
    if not URL:
        return False
    try:
        return httpx.get(URL + "/health", timeout=4).status_code == 200
    except httpx.HTTPError:
        return False


def _token(header: str | None) -> str:
    h = header or ""
    return h[7:].strip() if h.lower().startswith("bearer ") else ""


def _company(p: auth.Principal) -> str | None:
    """Named only for a superadmin looking at a chosen company: Hoistra refuses anyone else who names one."""
    return p.org_id if p.is_superadmin else None


def thread(p: auth.Principal, authorization: str, session_id: str) -> dict | None:
    """A conversation as Hoistra keeps it, or None when it is not this person's."""
    if not URL or not SESSION.match(session_id):
        return None
    org = _company(p)
    try:
        r = httpx.get(f"{URL}/api/threads/{session_id}", params={"organization_id": org} if org else None, headers={"Authorization": authorization}, timeout=12)
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    t = r.json().get("thread") or {}
    return {"id": t.get("id") or session_id, "title": t.get("title") or "", "turns": [
        {"question": x.get("question") or "", "answer": x.get("answer") or "", "at": x.get("answered_at") or x.get("created_at")} for x in t.get("turns") or []]}


def _line(kind: str, **data: Any) -> str:
    return "data: " + json.dumps({"type": kind, **data}, ensure_ascii=False, default=str) + "\n\n"


def _plain(v: Any, limit: int = 220) -> str:
    t = re.sub(r"\s+", " ", str(v or "")).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _sources(event: dict) -> list[str]:
    out: list[str] = []
    for c in event.get("citations") or []:
        if isinstance(c, dict):
            name = _plain(c.get("title") or c.get("file_name") or c.get("filename") or c.get("source") or c.get("document"), 90)
            if name and name not in out:
                out.append(name)
    return out[:6]


def _changed(event: dict) -> bool:
    return any(WRITES.search(str(c.get("tool") or "")) for c in event.get("tool_calls") or [] if isinstance(c, dict))


def _gate_text(payload: Any) -> str:
    p = payload if isinstance(payload, dict) else {}
    return _plain(p.get("question") or p.get("message") or p.get("reason") or "", 400)


class _Draft:
    """The words of an answer as they arrive. Held back when they turn out to be a layout, not words."""

    def __init__(self) -> None:
        self.text, self.off = "", False

    def add(self, piece: Any) -> str:
        self.text += str(piece or "")
        self.off = self.off or bool(LAYOUT.search(self.text[:400]))
        return "" if self.off or len(self.text) < 40 else self.text


def _read(event: dict, session_id: str, draft: _Draft) -> str:
    """One of Hoistra's events as the line the screen needs, or '' for nothing to show."""
    kind = event.get("type")
    if kind == "reasoning":
        text = _plain(event.get("text"))
        return _line("step", text=text, domain=event.get("domain") or "") if text else ""
    if kind == "tool_started":
        return _line("step", text=READING.get(str(event.get("domain") or ""), "Looking it up"), domain=event.get("domain") or "")
    if kind in ("compliance_step", "processing_step"):
        s = event.get("step") if isinstance(event.get("step"), dict) else event
        text = _plain(s.get("label") or s.get("detail") or s.get("text"))
        return _line("step", text=text, domain="compliance") if text else ""
    if kind == "answer_delta":
        text = draft.add(event.get("text"))
        return _line("draft", text=text) if text else ""
    if kind == "workflow_completed":
        return _line("answer", text=str(event.get("answer") or "").strip(), session_id=event.get("session_id") or session_id, sources=_sources(event), changed=_changed(event))
    if kind == "gate_interrupt":
        return _line("gate", text=_gate_text(event.get("payload")), session_id=event.get("session_id") or session_id)
    if kind == "error":
        return _line("error", text=_plain(event.get("error"), 400) or "Hoistra could not finish this answer.")
    return ""


def _url(session_id: str, sc: dict) -> str:
    base = re.sub(r"^http", "ws", URL) + "/api/workflow/ws/" + session_id
    q = {k: v for k, v in (("scope_country", sc.get("country")), ("scope_portfolio", sc.get("portfolio")), ("scope_building", sc.get("building"))) if v}
    return base + ("?" + urlencode(q) if q else "")


async def ask(p: auth.Principal, authorization: str, sc: dict, message: str, session_id: str, context: str | None) -> AsyncIterator[str]:
    token, draft, settled = _token(authorization), _Draft(), False
    body = {"message": message, "context": context or None} | ({"organization_id": _company(p)} if _company(p) else {})
    try:
        async with asyncio.timeout(LONGEST):
            async with connect(_url(session_id, sc), subprotocols=[PROTOCOL, token], open_timeout=12, close_timeout=2, max_size=32 * 1024 * 1024, proxy=None) as ws:
                await ws.send(json.dumps(body))
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), QUIET)
                    except TimeoutError:
                        yield ": waiting\n\n"
                        continue
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if settled or not isinstance(event, dict):
                        continue  # Hoistra is laying the answer out for its own chat; the line is held open for it
                    out = _read(event, session_id, draft)
                    if out:
                        yield out
                    settled = event.get("type") in ("workflow_completed", "gate_interrupt", "error")
    except ConnectionClosed:
        if not settled:
            yield _line("error", text="The connection to Hoistra closed before the answer was finished. Ask again.")
    except InvalidStatus as e:  # refused before it opened: the conversation is not this person's, or Hoistra could not check who is asking
        log.info("orchestrator refused the socket: %s", e.response.status_code)
        yield _line("error", text="Hoistra did not accept this conversation. Start a new one and ask again.", fresh=True)
    except TimeoutError:
        if not settled:
            yield _line("error", text="Hoistra took too long to answer. Try a narrower question, for example one building.")
    except (OSError, InvalidHandshake) as e:
        log.warning("orchestrator not reachable: %s", type(e).__name__)
        yield _line("error", text=NOT_RUNNING, offline=True)
    yield _line("end")
