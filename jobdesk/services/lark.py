"""Read-only access to Lark pages.

Setup (once, in the Lark Developer Console at open.larksuite.com):
1. Create a custom ("self-built") app and copy its App ID and App Secret.
2. Give it read permissions for Wiki and Docs (wiki:wiki:readonly, docx:document:readonly).
3. Add the app to your wiki space (or share the pages with it); otherwise the API
   returns permission errors even with the right scopes.
"""

from __future__ import annotations

from typing import Any

import httpx

from .. import db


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
