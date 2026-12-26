"""Read-only access to Lark pages.

Setup (once, in the Lark Developer Console at open.larksuite.com):
1. Create a custom ("self-built") app and copy its App ID and App Secret.
2. Give it read permissions for Wiki and Docs (wiki:wiki:readonly, docx:document:readonly).
3. Add the app to your wiki space (or share the pages with it); otherwise the API
   returns permission errors even with the right scopes.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from .. import db


PAGE = re.compile(r"https?://(?:[\w-]+\.)+(?:larksuite\.com|feishu\.cn|larkoffice\.com)/(wiki|docx)/(\w+)", re.I)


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

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return self.http.request(method, f"{self.domain}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise LarkError("Lark didn’t answer. Check your internet connection, then try again.") from exc

    def token(self) -> str:
        if self._token is None:
            resp = self._send("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                              json={"app_id": self.app_id, "app_secret": self.app_secret})
            self._token = self._check(resp)["tenant_access_token"]
        return self._token

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self._send("GET", path, params=params, headers={"Authorization": f"Bearer {self.token()}"})
        return self._check(resp).get("data", {})

    def page(self, url: str) -> tuple[str, str]:
        """The title and text of one page, from its link."""
        kind, token = PAGE.match(url).groups()
        if kind == "wiki":  # a wiki link names the place in the wiki, not the document
            node = self.get("/open-apis/wiki/v2/spaces/get_node", {"token": token}).get("node", {})
            if node.get("obj_type") != "docx":
                raise LarkError("This Lark page isn’t a document, such as a sheet or a board, so the app can’t read it.")
            token, title = node["obj_token"], node.get("title")
        else:
            title = self.get(f"/open-apis/docx/v1/documents/{token}").get("document", {}).get("title")
        return title or "Untitled page", self.doc_text(token)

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
    return bool(db.get_setting("lark_app_id") and db.get_setting("lark_app_secret"))
