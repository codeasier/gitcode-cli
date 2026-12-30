"""Authenticated user's SSH public keys (GitCode API v5)."""

from __future__ import annotations

from typing import Any

from ..client import GitCodeClient


class SSHKeyService:
    def __init__(self, client: GitCodeClient):
        self.client = client

    def list_page(self, page: int, per_page: int) -> Any:
        return self.client.get("/user/keys", params={"page": page, "per_page": per_page})

    def add(self, title: str, key: str) -> Any:
        return self.client.post("/user/keys", json={"title": title, "key": key})

    def delete(self, key_id: int) -> Any:
        if type(key_id) is not int or key_id <= 0:
            raise ValueError("Expected a positive SSH key ID")
        return self.client.delete(f"/user/keys/{key_id}")
