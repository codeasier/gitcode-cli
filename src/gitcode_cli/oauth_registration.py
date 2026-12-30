"""Public CLI registration shared by the proxy and the native login flow."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Registration:
    client_id: str
    port: int
    scopes: frozenset[str]


# Set only after verifying loopback registration, grants and rotation with the dedicated CLI app.
REGISTRATION: Registration | None = None
