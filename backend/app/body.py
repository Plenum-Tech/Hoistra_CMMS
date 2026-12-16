"""The JSON a request carries, read before its endpoint runs.

Endpoints that touch the database are plain `def`, so FastAPI runs them on a worker thread: a save takes a few seconds
on the shared database, and on the main loop it would hold up everyone else, streamed answers included. Reading the
body is the one part that has to wait on the main loop, so it happens here."""
from __future__ import annotations

from fastapi import Request

from .rules import ValidationError


async def json_body(req: Request) -> dict:
    try:
        b = await req.json()
    except ValueError:
        b = None
    if not isinstance(b, dict):
        raise ValidationError({"data": "Send a JSON object."})
    return b


async def maybe_body(req: Request) -> dict:
    """For calls that may come with nothing, such as signing out."""
    try:
        b = await req.json()
    except ValueError:
        b = None
    return b if isinstance(b, dict) else {}
