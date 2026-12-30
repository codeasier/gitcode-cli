from __future__ import annotations

from typing import Any

from ..client import GitCodeClient
from .repos import _repository_path


class RulesetService:
    """GitCode v5 repository branch protection rules."""

    def __init__(self, client: GitCodeClient):
        self.client = client

    def list_rules(self, owner: str, repo: str) -> Any:
        return self.client.get(f"{_repository_path(owner, repo)}/protect_branches")
