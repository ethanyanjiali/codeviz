"""Sending exports to Atlas (D-048).

Atlas is a local knowledge app. Codeviz talks to its *local app intake* API (proposed to Atlas;
see docs/integrations/EXPORT.md), which puts each item in the chosen graph's Inbox for review.

Contract:
- Discovery: `~/Library/Application Support/Atlas/intake.json` (override: CODEVIZ_ATLAS_DISCOVERY)
  = `{"url": "http://127.0.0.1:<port>", "token_file": "<path>", "api": 1}`. The token file is
  re-read on every request (the user can rotate it in Atlas).
- `GET  <url>/v1/health` → `{ok, api, graphs: [{id, name, readOnly?}], default_graph?, max_bytes?}`
- `POST <url>/v1/items` (Bearer token) `{graph?, title, filename, mimeType, text? | contentBase64?,
  kind, source: {app, url?, ...}, eventDate?, documentMetadata?, exportedAt?, idempotencyKey}`
  → `{id, graph, status, duplicate?}` (dates: see `dates()`, D-051)

`AtlasClient` raises `AtlasError(kind, title, hint)`; kinds: not_installed, not_running,
no_intake (an Atlas without this API), unauthorized, rejected, too_large.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

MAX_BYTES = 25 * 1024 * 1024


class AtlasError(Exception):
    def __init__(self, kind: str, title: str, hint: str = ""):
        super().__init__(title)
        self.kind, self.title, self.hint = kind, title, hint

    def to_dict(self) -> dict:
        return {"kind": self.kind, "title": self.title, "hint": self.hint}


def discovery_file() -> Path:
    p = os.environ.get("CODEVIZ_ATLAS_DISCOVERY")
    return Path(p).expanduser() if p else Path.home() / "Library" / "Application Support" / "Atlas" / "intake.json"


class AtlasClient:
    def __init__(self, discovery: Path | None = None, opener=urllib.request.urlopen):
        self.discovery, self._open = discovery or discovery_file(), opener

    def _info(self) -> tuple[str, str]:
        try:
            info = json.loads(self.discovery.read_text())
        except FileNotFoundError:
            raise AtlasError("not_installed", "Atlas isn't set up to receive items from Codeviz",
                             "Update Atlas to a version with local app intake, open it once, then try again. "
                             "Until then, use Save file and drop the file into Atlas.") from None
        except (OSError, ValueError):
            raise AtlasError("not_installed", "Atlas's connection file is unreadable", str(self.discovery)) from None
        try:
            token = Path(info["token_file"]).expanduser().read_text().strip()
            return str(info["url"]).rstrip("/"), token
        except (KeyError, OSError):
            raise AtlasError("not_installed", "Atlas's connection file is incomplete", str(self.discovery)) from None

    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        url, token = self._info()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with self._open(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                j = json.loads(e.read() or b"{}")
            except ValueError:
                j = {}
            msg = j.get("error") or j.get("detail") or j.get("message") or ""
            if e.code == 404:
                raise AtlasError("no_intake", "This Atlas version can't receive items from Codeviz",
                                 "Update Atlas, or use Save file and drop the file into Atlas.") from None
            if e.code in (401, 403):
                raise AtlasError("unauthorized", "Atlas refused the request",
                                 msg or "Check Atlas → Settings → Integrations (local app intake), then try again.") from None
            if e.code == 413:
                raise AtlasError("too_large", "Atlas says the item is too large", msg) from None
            raise AtlasError("rejected", f"Atlas couldn't save it ({e.code})", msg) from None
        except (urllib.error.URLError, OSError) as e:
            raise AtlasError("not_running", "Atlas isn't running", f"Open Atlas, then try again. ({e})") from None

    def status(self) -> dict:
        h = self._req("GET", "/v1/health", timeout=5)
        graphs = [g for g in h.get("graphs") or [] if isinstance(g, dict) and g.get("id")]
        return {"available": True, "graphs": graphs, "default_graph": h.get("default_graph") or (graphs[0]["id"] if graphs else None),
                "max_bytes": h.get("max_bytes") or MAX_BYTES}

    def send(self, item: dict) -> dict:
        """`item` = {graph?, title, filename, mime, text? | data (bytes)?, kind, meta}."""
        raw = item["data"] if item.get("data") is not None else (item.get("text") or "").encode()
        if len(raw) > MAX_BYTES:
            raise AtlasError("too_large", "This export is too large to send", f"Limit {MAX_BYTES // (1024 * 1024)} MB.")
        meta = item.get("meta") or {}
        body = {"title": item["title"][:300], "filename": item["filename"][:200], "mimeType": item["mime"],
                "kind": f"codeviz-{item.get('kind') or meta.get('kind') or 'export'}",
                "source": {"app": "codeviz", **{k: v for k, v in meta.items() if k != "app"}},
                "idempotencyKey": idempotency_key(raw, item.get("kind"), meta.get("codeviz_url"))}
        body.update(dates(meta))
        if item.get("graph"):
            body["graph"] = item["graph"]
        if item.get("data") is not None:
            body["contentBase64"] = base64.b64encode(raw).decode()
        else:
            body["text"] = item.get("text") or ""
        return self._req("POST", "/v1/items", body, timeout=60)


_WHAT = {"conversation": "conversation started", "comparison": "comparison conversation started",
         "walkthrough": "walkthrough traced", "diagram": "diagram drawn"}


def dates(meta: dict) -> dict:
    """D-051: the item's own times so Atlas doesn't have to estimate them. `eventDate` is when the
    content came about (conversation start — or its last activity when the start isn't known —,
    walkthrough trace, diagram drawing); `documentMetadata` carries created/modified; `exportedAt`
    is only when it was sent. All ISO 8601 with a UTC offset."""
    created, updated, exported = meta.get("created_at"), meta.get("updated_at"), meta.get("exported_at")
    out: dict = {}
    when = created or updated
    if when:
        what = _WHAT.get(meta.get("kind") or "", "created")
        if not created and meta.get("kind") in ("conversation", "comparison"):
            what = "conversation last active (start time not recorded)"
        out["eventDate"] = {"value": when, "basis": "event", "evidence": f"Codeviz: {what} at {when}"}
    doc = {k: v for k, v in (("createdAt", created), ("modifiedAt", updated)) if v}
    if doc:
        out["documentMetadata"] = doc
    if exported:
        out["exportedAt"] = exported
    return out


_EXPORT_LINE = re.compile(rb"^> Exported from Codeviz:[^\n]*\n?", re.M)


def idempotency_key(raw: bytes, kind: str | None, url: str | None) -> str:
    """Same content from the same place = same key, so a double click doesn't make two items.
    The "Exported from Codeviz: <time>" line is left out: re-sending unchanged content matches."""
    raw = _EXPORT_LINE.sub(b"", raw)
    h = hashlib.sha256()
    for part in (kind or "", url or ""):
        h.update(part.encode() + b"\0")
    h.update(raw)
    return h.hexdigest()
