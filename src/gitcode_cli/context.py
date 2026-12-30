from __future__ import annotations

from dataclasses import dataclass, field

from .client import GitCodeClient


@dataclass
class AppContext:
    token: str = field(repr=False)
    repo: str | None

    def client(self) -> GitCodeClient:
        return GitCodeClient(token=self.token)
