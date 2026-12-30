"""Git credential protocol for the single HTTPS GitCode origin."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO

if __name__ == "__main__" and not __package__:
    # -I excludes user site packages too. Load the installation that set up Git.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gitcode_cli.config import LEGACY, Accounts, load_config
from gitcode_cli.errors import ConfigError

_KEY = "credential.https://gitcode.com.helper"


def install_helper() -> None:
    # Git executes ! helpers in a shell. Pin the interpreter and exclude the
    # caller's repository and PYTHONPATH from Python's module search path.
    python = Path(sys.executable).as_posix()
    if not Path(sys.executable).is_absolute() or not python.isprintable():
        raise ConfigError("Unable to locate a safe Python executable.")
    script = Path(__file__).resolve().as_posix()
    if not script.isprintable():
        raise ConfigError("Unable to locate the credential helper.")
    helper = f"!{shlex.quote(python)} -I {shlex.quote(script)}"
    env = {key: value for key, value in os.environ.items() if key != "GC_TOKEN"}

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "config", "--global", *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )

    try:
        existing = git("--null", "--get-all", _KEY)
        if existing.returncode not in (0, 1):
            raise ConfigError("Cannot read global Git configuration.")
        previous = existing.stdout.split(b"\0")[:-1]
        if previous[-2:] == [b"", helper.encode()]:
            return
        # Reset earlier helpers for this host without deleting user settings.
        if previous[-1:] != [b""]:
            git("--add", _KEY, "").check_returncode()
        git("--add", _KEY, helper).check_returncode()
    except (OSError, subprocess.SubprocessError):
        raise ConfigError("Cannot configure Git credentials. Check global Git configuration.") from None


def credential(stream: BinaryIO) -> str:
    request: dict[bytes, bytes] = {}
    for raw in stream:
        line = raw.removesuffix(b"\n")
        if not line:
            break
        key, sep, value = line.partition(b"=")
        if not sep or b"\r" in line or b"\0" in line or key in {b"url", b"password"}:
            return ""
        if key in {b"protocol", b"host", b"username"}:
            if key in request:
                return ""
            request[key] = value
    if request.get(b"protocol") != b"https" or request.get(b"host", b"").lower() != b"gitcode.com":
        return ""

    token = os.getenv("GC_TOKEN")
    login = None
    if not token:
        accounts = Accounts.from_config(load_config())
        login = accounts.active
        token = accounts.require(login)
    if not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        return ""
    if login in (None, LEGACY):
        # Named accounts need no HTTP client or CLI imports.
        from gitcode_cli.commands.auth import _verified_login  # noqa: PLC0415

        login = _verified_login(token)
    if b"username" in request and request[b"username"] != login.encode():
        return ""
    return f"username={login}\npassword={token}\n\n"


if __name__ == "__main__":
    if sys.argv[1:] == ["get"]:
        try:
            sys.stdout.buffer.write(credential(sys.stdin.buffer).encode())
        except Exception:
            # Never send upstream errors, config contents or tracebacks to Git.
            sys.exit(1)
