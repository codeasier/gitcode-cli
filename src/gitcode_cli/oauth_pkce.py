"""Native GitCode authorization. No environment or user-configured OAuth endpoints."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import socket
import time
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

import httpx

from .errors import AuthError
from .oauth_credential_store import _check_token
from .oauth_identity import _FILTER, _PRIVATE, OAuthIdentity, _json, verify_oauth_identity
from .oauth_login import _open_browser
from .oauth_registration import Registration


@dataclass(frozen=True, repr=False)
class Grant:
    identity: OAuthIdentity
    access: str
    refresh: str
    expires: float
    scopes: frozenset[str]


def _callback(raw: bytes, host: str, state: str) -> str | None:
    """None rejects a request, empty string means the user denied access."""
    try:
        line, *headers = raw.decode("ascii").split("\r\n")
        method, target, version = line.split(" ")
        path, sep, query = target.partition("?")
        if method != "GET" or version != "HTTP/1.1" or path != "/callback" or not sep:
            return None
        hosts = []
        for header in headers:
            key, value = header.split(":", 1)
            if not re.fullmatch(r"[\w-]+", key, re.ASCII) or not value.isprintable():
                raise ValueError
            if key.lower() == "host":
                hosts.append(value.strip())
        if hosts != [host] or "#" in query or re.search(r"%(?![\da-fA-F]{2})", query):
            return None
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=2)
        data = dict(pairs)
        if len(data) != 2 or not secrets.compare_digest(data.get("state", "").encode(), state.encode()):
            return None
        if data.get("error"):
            return ""
        code = data.get("code", "")
        return code if re.fullmatch(r"[!-~]{1,4096}", code) else None
    except ValueError:
        return None


def _listen(listener: socket.socket, host: str, state: str, deadline: float) -> str:
    while time.monotonic() < deadline:
        listener.settimeout(max(0.001, deadline - time.monotonic()))
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            break
        with conn:
            raw = bytearray()
            try:
                while b"\r\n\r\n" not in raw and len(raw) < 16384:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    conn.settimeout(min(remaining, 2))
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
            except OSError:
                continue
            head, end, extra = bytes(raw).partition(b"\r\n\r\n")
            code = _callback(head, host, state) if end and not extra and time.monotonic() < deadline else None
            status = b"400 Bad Request" if code is None else b"200 OK"
            with suppress(OSError):
                conn.sendall(
                    b"HTTP/1.1 " + status + b"\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                    b"Content-Type: text/plain\r\nConnection: close\r\n\r\nReturn to the terminal."
                )
            if code == "":
                raise AuthError("GitCode authorization denied.")
            if code:
                return code
    raise AuthError("GitCode authorization timed out.")


def exchange(form: dict[str, str], scopes: frozenset[str], expected: OAuthIdentity | None) -> Grant:
    for name in ("httpx", "httpcore", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy"):
        logging.getLogger(name).addFilter(_FILTER)
    guard = _PRIVATE.set(True)
    try:
        start = time.time()
        with (
            httpx.Client(
                trust_env=False, follow_redirects=False, timeout=10, headers={"Accept-Encoding": "identity"}
            ) as client,
            client.stream("POST", "https://gitcode.com/oauth/token", data=form) as response,
        ):
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError
            body = bytearray()
            for chunk in response.iter_raw():
                body.extend(chunk)
                if len(body) > 65536:
                    raise ValueError
        data = _json(body)
        if not isinstance(data, dict) or "error" in data or frozenset(data["scope"].split()) != scopes:
            raise ValueError
        ttl = data["expires_in"]
        if type(ttl) is not int or not 0 < ttl <= 2**31:
            raise ValueError
        access, refresh = data["access_token"], data["refresh_token"]
        who = verify_oauth_identity(access)
        _check_token(access, who)
        _check_token(refresh, who)
        if any(
            secret in who.login or secret in who.subject
            for key, secret in form.items()
            if key in {"code", "code_verifier", "refresh_token"}
        ):
            raise ValueError
        if (expected is not None and who != expected) or time.time() >= start + ttl:
            raise ValueError
        return Grant(who, access, refresh, start + ttl, scopes)
    except Exception:
        pass
    finally:
        _PRIVATE.reset(guard)
    raise AuthError("GitCode OAuth grant could not be verified. Run `gc auth login --web` again.")


def authorize(app: Registration, scopes: frozenset[str], expected: OAuthIdentity | None = None) -> Grant:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", app.port))
            listener.listen(4)
        except OSError:
            raise AuthError(f"Cannot listen on 127.0.0.1:{app.port}. Check whether the port is in use.") from None
        host = f"127.0.0.1:{listener.getsockname()[1]}"
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        fields = {
            "client_id": app.client_id,
            "redirect_uri": f"http://{host}/callback",
            "response_type": "code",
            "scope": " ".join(sorted(scopes)),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if expected:
            fields["prompt"] = "consent"
        try:
            _open_browser("https://gitcode.com/oauth/authorize?" + urlencode(fields))
            code = _listen(listener, host, state, time.monotonic() + 180)
        except OSError:
            raise AuthError("Cannot complete local browser authorization.") from None
    return exchange(
        {"grant_type": "authorization_code", "client_id": app.client_id, "code": code, "code_verifier": verifier},
        scopes,
        expected,
    )
