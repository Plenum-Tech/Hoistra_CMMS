"""Files in Hoistra's Azure storage account, so a file added here opens in Hoistra, and the other way round.

Off unless CMMS_BLOB_CONNECTION is set. The CMMS keeps its files in a container of its own (CMMS_BLOB_CONTAINER), created
private: Hoistra reads a stored file with the account's key, so it opens there without the file being public. A person's
private papers are never sent. Azure's REST API is called directly; it is three small requests.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from email.utils import formatdate
from urllib.parse import quote, unquote, urlparse

import httpx

log = logging.getLogger("cmms.share")
VERSION = "2021-08-06"


class Store:
    def __init__(self, connection: str, container: str):
        p = dict(x.split("=", 1) for x in connection.strip().strip('"').split(";") if "=" in x)
        self.account, self.key, self.container = p["AccountName"], base64.b64decode(p["AccountKey"]), container
        self.base = (p.get("BlobEndpoint") or f"https://{self.account}.blob.{p.get('EndpointSuffix', 'core.windows.net')}").rstrip("/")

    def _call(self, method: str, path: str, data: bytes = b"", headers: dict | None = None, query: dict | None = None) -> httpx.Response:
        h = {"x-ms-date": formatdate(usegmt=True), "x-ms-version": VERSION} | (headers or {})
        ms = "".join(f"{k}:{h[k]}\n" for k in sorted(h) if k.startswith("x-ms-"))
        res = f"/{self.account}{urlparse(self.base).path}{path}" + "".join(f"\n{k}:{v}" for k, v in sorted((query or {}).items()))
        text = "\n".join([method, "", "", str(len(data)) if data else "", "", h.get("Content-Type", ""), "", "", "", "", "", ""]) + "\n" + ms + res
        h["Authorization"] = f"SharedKey {self.account}:" + base64.b64encode(hmac.new(self.key, text.encode(), hashlib.sha256).digest()).decode()
        return httpx.request(method, self.base + path, params=query, content=data if method == "PUT" else None, headers=h, timeout=60)

    def put(self, name: str, data: bytes, ctype: str) -> str | None:
        """The stored file's address, or None: a file that could not be shared is still kept here."""
        path = f"/{self.container}/{quote(name)}"
        try:
            for attempt in (1, 2):
                r = self._call("PUT", path, data, {"Content-Type": ctype, "x-ms-blob-type": "BlockBlob"})
                if r.status_code == 404 and attempt == 1 and "ContainerNotFound" in r.text:
                    self._call("PUT", f"/{self.container}", query={"restype": "container"})  # no public access asked for: private
                    continue
                if r.status_code == 201:
                    return self.base + path
                log.warning("file not shared: storage answered %s", r.status_code)
                return None
        except httpx.HTTPError as e:
            log.warning("file not shared: %s", type(e).__name__)
        return None

    def holds(self, url: str) -> bool:
        return url.startswith(self.base + "/")

    def get(self, url: str) -> tuple[bytes, str] | None:
        """A file of this account only: an address anywhere else is never fetched."""
        if not self.holds(url):
            return None
        try:
            r = self._call("GET", quote(unquote(urlparse(url).path[len(urlparse(self.base).path):])))
        except httpx.HTTPError:
            return None
        return (r.content, r.headers.get("content-type", "application/octet-stream")) if r.status_code == 200 else None


def store(settings) -> Store | None:
    return Store(settings.blob_connection, settings.blob_container) if settings.blob_connection else None
