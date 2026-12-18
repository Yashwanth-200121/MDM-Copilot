"""Source connectors: where SOP documents come from. Each connector only answers two questions, "what documents are
there?" (list_items) and "give me this one" (fetch). Everything after that (parse, check, chunk, embed, index) is the
same pipeline for every source, so adding a source system means adding one class here, nothing else.

  upload      files the MDM team adds in the app (SOP library page); the file is kept in Postgres
  folder      a local or network folder (data/sop_sources is registered as "sop-folder")
  sharepoint  a SharePoint document library, through Microsoft Graph (app registration, client credentials)
  confluence  pages of a Confluence space (REST API, page body as HTML)
  azure_blob  a container in Azure Blob Storage (SAS URL)

Connectors beyond upload and sop-folder are declared in SOURCE_CONNECTORS (JSON list), e.g.
  [{"id": "sp-mdm", "kind": "sharepoint", "name": "MDM SharePoint",
    "config": {"tenant_id": "...", "client_id": "...", "client_secret_env": "SP_CLIENT_SECRET",
               "site": "contoso.sharepoint.com:/sites/MDM", "drive": "Documents", "folder": "SOPs",
               "audience": "all", "sync_minutes": 60}}]
Secrets are never in that list: config names the environment variable that holds them (*_env).

A sync lists the source, compares each item's fingerprint (hash, or version / modified time) with the registry
(source_document) and queues only what is new or changed; items that disappeared from the source are queued for
removal. SharePoint, Confluence and Azure Blob follow their documented REST APIs but have not been run against a live
tenant here: treat them as the proposed integration until they are tested with real credentials.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from app.config import REPO_ROOT, get_settings
from app.rag.ingest.parse_generic import SUPPORTED


@dataclass
class Item:
    external_id: str                 # stable id in the source system
    file_name: str
    fingerprint: str                 # changes whenever the content changes (hash, eTag, version number)
    size: int | None = None
    modified: str | None = None
    meta: dict = field(default_factory=dict)   # doc_id / version / title / audience the source already knows


class Connector:
    kind = ""
    label = ""
    summary = ""
    can_sync = True
    proposed = False                 # written against the API docs, not yet run against a live system
    needs: tuple[str, ...] = ()      # config keys that must be present

    def __init__(self, id: str, name: str, config: dict | None = None):
        self.id, self.name, self.config = id, name, dict(config or {})

    def secret(self, key: str) -> str:
        env = self.config.get(f"{key}_env")
        return os.environ.get(env, "") if env else ""

    def problem(self) -> str | None:
        """None when the connector can run; otherwise what is missing, in plain words."""
        missing = [k for k in self.needs if not (self.config.get(k) or self.secret(k.removesuffix("_env")))]
        return f"Not configured: set {', '.join(missing)} in SOURCE_CONNECTORS." if missing else None

    def list_items(self) -> list[Item]:
        raise NotImplementedError

    def fetch(self, item: Item) -> bytes:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "label": self.label, "summary": self.summary,
                "can_sync": self.can_sync, "proposed": self.proposed, "problem": self.problem(),
                "location": self.location(), "sync_minutes": self.config.get("sync_minutes")}

    def location(self) -> str:
        return ""


def _supported(name: str) -> bool:
    return Path(name).suffix.lower() in SUPPORTED


# --------------------------------------------------------------------------------------------------------- upload
class UploadConnector(Connector):
    kind, label = "upload", "Upload in the app"
    summary = "Files the MDM team adds on the SOP library page. The file itself is stored with the request."
    can_sync = False

    def location(self) -> str:
        return "SOP library page"


# --------------------------------------------------------------------------------------------------------- folder
class FolderConnector(Connector):
    kind, label = "folder", "Shared folder"
    summary = "A local or network folder. Sync picks up new, changed and deleted files."
    needs = ("path",)

    def root(self) -> Path:
        p = Path(self.config.get("path", ""))
        return p if p.is_absolute() else REPO_ROOT / p

    def problem(self) -> str | None:
        if not self.config.get("path"):
            return "Not configured: set path."
        return None if self.root().is_dir() else f"Folder not found: {self.root()}"

    def location(self) -> str:
        return str(self.root())

    def list_items(self) -> list[Item]:
        out = []
        for f in sorted(self.root().glob(self.config.get("pattern", "*.*"))):
            if f.is_file() and _supported(f.name):
                data = f.read_bytes()
                out.append(Item(str(f.relative_to(self.root())).replace("\\", "/"), f.name,
                                hashlib.sha256(data).hexdigest(), len(data)))
        return out

    def fetch(self, item: Item) -> bytes:
        p = (self.root() / item.external_id).resolve()
        if self.root().resolve() not in p.parents:
            raise PermissionError("path outside the connector's folder")
        return p.read_bytes()


# ----------------------------------------------------------------------------------------------------- sharepoint
class SharePointConnector(Connector):
    kind, label = "sharepoint", "SharePoint"
    summary = ("A SharePoint document library through Microsoft Graph (Entra app with Sites.Read.All). In production: "
               "Graph delta queries + change webhooks instead of full listings, and the item's permissions mapped to "
               "the document's audience.")
    proposed = True
    needs = ("tenant_id", "client_id", "client_secret_env", "site")
    GRAPH = "https://graph.microsoft.com/v1.0"

    def location(self) -> str:
        return f"{self.config.get('site', '?')} › {self.config.get('drive', 'Documents')} › {self.config.get('folder', '')}"

    def _token(self) -> str:
        import httpx
        r = httpx.post(f"https://login.microsoftonline.com/{self.config['tenant_id']}/oauth2/v2.0/token", timeout=20,
                       data={"client_id": self.config["client_id"], "client_secret": self.secret("client_secret"),
                             "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"})
        r.raise_for_status()
        return r.json()["access_token"]

    def _get(self, url: str, token: str, raw: bool = False):
        import httpx
        r = httpx.get(url if url.startswith("http") else self.GRAPH + url, headers={"authorization": f"Bearer {token}"},
                      timeout=60, follow_redirects=True)
        r.raise_for_status()
        return r.content if raw else r.json()

    def _drive(self, token: str) -> str:
        site = self._get(f"/sites/{self.config['site']}", token)["id"]
        drives = self._get(f"/sites/{site}/drives", token)["value"]
        want = self.config.get("drive", "Documents")
        for d in drives:
            if d["name"] == want:
                return d["id"]
        raise LookupError(f"Document library {want!r} not found on the site")

    def list_items(self) -> list[Item]:
        token = self._token()
        drive = self._drive(token)
        folder = self.config.get("folder", "").strip("/")
        url = f"/drives/{drive}/root:/{quote(folder)}:/children" if folder else f"/drives/{drive}/root/children"
        out = []
        while url:
            page = self._get(url, token)
            for it in page.get("value", []):
                if "file" in it and _supported(it["name"]):
                    hashes = it["file"].get("hashes", {})
                    out.append(Item(f"{drive}/{it['id']}", it["name"],
                                    hashes.get("sha256Hash") or hashes.get("quickXorHash") or it.get("eTag", ""),
                                    it.get("size"), it.get("lastModifiedDateTime"),
                                    {"audience": self.config.get("audience", "all"), "url": it.get("webUrl")}))
            url = page.get("@odata.nextLink")
        return out

    def fetch(self, item: Item) -> bytes:
        drive, iid = item.external_id.split("/", 1)
        return self._get(f"/drives/{drive}/items/{iid}/content", self._token(), raw=True)


# ----------------------------------------------------------------------------------------------------- confluence
class ConfluenceConnector(Connector):
    kind, label = "confluence", "Confluence"
    summary = ("Pages of a Confluence space (optionally only those with a label), read as HTML. The page version is "
               "the change fingerprint, so an edited page is re-indexed on the next sync.")
    proposed = True
    needs = ("base_url", "space", "email", "token_env")

    def location(self) -> str:
        return f"{self.config.get('base_url', '?')} › space {self.config.get('space', '?')}"

    def _get(self, path: str, params: dict):
        import httpx
        r = httpx.get(self.config["base_url"].rstrip("/") + path, params=params, timeout=60,
                      auth=(self.config["email"], self.secret("token")))
        r.raise_for_status()
        return r.json()

    def list_items(self) -> list[Item]:
        out, start = [], 0
        cql = f'space="{self.config["space"]}" and type=page'
        if self.config.get("label"):
            cql += f' and label="{self.config["label"]}"'
        while True:
            page = self._get("/wiki/rest/api/content/search", {"cql": cql, "limit": 50, "start": start,
                                                                "expand": "version"})
            for p in page.get("results", []):
                safe = re.sub(r"[^\w .-]+", "_", p["title"])[:120]
                out.append(Item(p["id"], f"{safe}.html", str(p["version"]["number"]),
                                None, p["version"].get("when"),
                                {"title": p["title"], "audience": self.config.get("audience", "all")}))
            if page.get("size", 0) < 50:
                return out
            start += 50

    def fetch(self, item: Item) -> bytes:
        p = self._get(f"/wiki/rest/api/content/{item.external_id}", {"expand": "body.storage"})
        return f"<html><head><title>{p['title']}</title></head><body>{p['body']['storage']['value']}</body></html>".encode()


# ----------------------------------------------------------------------------------------------------- azure blob
class AzureBlobConnector(Connector):
    kind, label = "azure_blob", "Azure Blob Storage"
    summary = "Files in a blob container (read with a SAS URL). Event Grid can trigger a sync when a blob changes."
    proposed = True
    needs = ("container_sas_url_env",)

    def location(self) -> str:
        url = self.secret("container_sas_url")
        return url.split("?")[0] if url else "?"

    def list_items(self) -> list[Item]:
        import httpx
        base = self.secret("container_sas_url")
        url, sep = base.split("?", 1)[0], "&"
        sas = base.split("?", 1)[1] if "?" in base else ""
        prefix = self.config.get("prefix", "")
        out, marker = [], ""
        while True:
            r = httpx.get(f"{url}?restype=container&comp=list&prefix={quote(prefix)}&marker={quote(marker)}{sep}{sas}",
                          timeout=60)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for b in root.iter("Blob"):
                name = b.findtext("Name") or ""
                props = b.find("Properties")
                if _supported(name):
                    out.append(Item(name, name.rsplit("/", 1)[-1], (props.findtext("Content-MD5") or props.findtext("Etag") or ""),
                                    int(props.findtext("Content-Length") or 0), props.findtext("Last-Modified"),
                                    {"audience": self.config.get("audience", "all")}))
            marker = root.findtext("NextMarker") or ""
            if not marker:
                return out

    def fetch(self, item: Item) -> bytes:
        import httpx
        base = self.secret("container_sas_url")
        url, _, sas = base.partition("?")
        r = httpx.get(f"{url}/{quote(item.external_id)}?{sas}", timeout=120)
        r.raise_for_status()
        return r.content


TYPES: dict[str, type[Connector]] = {c.kind: c for c in (UploadConnector, FolderConnector, SharePointConnector,
                                                          ConfluenceConnector, AzureBlobConnector)}
BUILT_IN = [("upload", "upload", "Uploaded in the app", {}),
            ("sop-folder", "folder", "SOP source folder", {"path": "data/sop_sources", "pattern": "*.*"})]


def configured() -> list[Connector]:
    """Built-in connectors plus those declared in SOURCE_CONNECTORS."""
    out = [TYPES[kind](cid, name, cfg) for cid, kind, name, cfg in BUILT_IN]
    raw = get_settings().source_connectors.strip()
    if raw:
        for c in json.loads(raw):
            if c.get("kind") not in TYPES:
                raise ValueError(f"SOURCE_CONNECTORS: unknown kind {c.get('kind')!r} (known: {', '.join(TYPES)})")
            out.append(TYPES[c["kind"]](c["id"], c.get("name") or c["id"], c.get("config") or {}))
    return out


def get(connector_id: str) -> Connector:
    for c in configured():
        if c.id == connector_id:
            return c
    raise KeyError(connector_id)


def types() -> list[dict]:
    return [{"kind": k, "label": c.label, "summary": c.summary, "proposed": c.proposed, "needs": list(c.needs)}
            for k, c in TYPES.items()]
