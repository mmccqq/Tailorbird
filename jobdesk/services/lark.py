"""Read-only sync from a Lark Wiki space.

Setup (once, in the Lark Developer Console at open.larksuite.com):
1. Create a custom ("self-built") app and copy its App ID and App Secret.
2. Give it read permissions for Wiki and Docs (wiki:wiki:readonly, docx:document:readonly).
3. Add the app to your wiki space (or share the pages with it); otherwise the API
   returns permission errors even with the right scopes.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import httpx

from .. import db, tasks
from . import library


class LarkError(Exception):
    pass


class LarkClient:
    def __init__(self, domain: str, app_id: str, app_secret: str, http: httpx.Client | None = None) -> None:
        if not app_id or not app_secret:
            raise LarkError("Add your Lark App ID and App Secret in Settings first.")
        self.domain = domain.rstrip("/")
        self.app_id = app_id
        self.app_secret = app_secret
        self.http = http or httpx.Client(timeout=30)
        self._token: str | None = None

    def _check(self, resp: httpx.Response) -> dict[str, Any]:
        try:
            body = resp.json()
        except ValueError as exc:
            raise LarkError(f"Lark returned HTTP {resp.status_code} without JSON.") from exc
        if body.get("code", 0) != 0:
            raise LarkError(f"Lark error {body.get('code')}: {body.get('msg', 'unknown error')}")
        return body

    def token(self) -> str:
        if self._token is None:
            resp = self.http.post(
                f"{self.domain}/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": self.app_id, "app_secret": self.app_secret},
            )
            self._token = self._check(resp)["tenant_access_token"]
        return self._token

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self.http.get(
            f"{self.domain}{path}", params=params, headers={"Authorization": f"Bearer {self.token()}"}
        )
        return self._check(resp).get("data", {})

    def space_id_from(self, value: str) -> str:
        """Accept a space ID or a wiki page URL (the space is looked up from the page)."""
        value = value.strip()
        match = re.search(r"/wiki/([A-Za-z0-9]+)", value)
        if not match:
            if not value:
                raise LarkError("Add your wiki space ID or a wiki page link in Settings.")
            return value
        data = self.get("/open-apis/wiki/v2/spaces/get_node", {"token": match.group(1)})
        return data["node"]["space_id"]

    def list_nodes(self, space_id: str, parent: str | None = None) -> Iterator[dict[str, Any]]:
        page_token = None
        while True:
            params: dict[str, Any] = {"page_size": 50}
            if parent:
                params["parent_node_token"] = parent
            if page_token:
                params["page_token"] = page_token
            data = self.get(f"/open-apis/wiki/v2/spaces/{space_id}/nodes", params)
            yield from data.get("items", [])
            if not data.get("has_more"):
                return
            page_token = data.get("page_token")

    def walk(self, space_id: str, parent: str | None = None) -> Iterator[dict[str, Any]]:
        for node in self.list_nodes(space_id, parent):
            yield node
            if node.get("has_child"):
                yield from self.walk(space_id, node["node_token"])

    def doc_text(self, document_id: str) -> str:
        return self.get(f"/open-apis/docx/v1/documents/{document_id}/raw_content").get("content", "")


def client_from_settings(http: httpx.Client | None = None) -> LarkClient:
    return LarkClient(
        db.get_setting("lark_domain") or "https://open.larksuite.com",
        db.get_setting("lark_app_id"),
        db.get_setting("lark_app_secret"),
        http=http,
    )


def is_configured() -> bool:
    return bool(db.get_setting("lark_app_id") and db.get_setting("lark_app_secret") and db.get_setting("lark_space"))


def sync(client: LarkClient, task_id: int | None = None) -> dict[str, int]:
    """Download every docx page in the space; queue AI organizing only for changed pages."""
    space_id = client.space_id_from(db.get_setting("lark_space"))
    wiki_url = db.get_setting("lark_wiki_url").rstrip("/")
    seen = changed = 0
    for node in client.walk(space_id):
        if node.get("obj_type") != "docx":
            continue
        seen += 1
        if task_id:
            tasks.set_progress(task_id, f"Reading page {seen}: {node.get('title', '')}")
        text = client.doc_text(node["obj_token"])
        url = f"{wiki_url}/{node['node_token']}" if wiki_url else ""
        doc_id, is_changed = library.upsert_doc(
            "lark", f"lark:{node['node_token']}", node.get("title") or "Untitled page", text, url
        )
        if is_changed and text.strip():
            library.queue_processing(doc_id)
            changed += 1
    return {"pages": seen, "changed": changed}


@tasks.register("lark_sync")
def _lark_sync(task: dict[str, Any]) -> None:
    result = sync(client_from_settings(), task["id"])
    tasks.set_progress(task["id"], f"{result['pages']} pages read, {result['changed']} changed")
