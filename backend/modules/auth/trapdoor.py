"""Trapdoor authentication -- the real check behind the "Secret Rooms" API.

SECURITY NOTE (fixed 2026-11-25): every module (sonic/ghost/pandora) defined
its own `verify_auth()` that only checked whether the
`x-secret-room-passcode` header was PRESENT, never what it contained:

    def verify_auth(x_secret_room_passcode=Header(None)):
        if not x_secret_room_passcode:
            raise HTTPException(401, "Trapdoor authentication required")
        return True

Any non-empty value passed on every protected endpoint across all three
routers. This module replaces that with a real shared-secret check.

The passcode is never hardcoded. On first run it is generated with
`secrets.token_urlsafe` and written to a local, owner-only file (mirroring
the pattern already used for the Ghostwire lab secret). You can also set
REFORGE_TRAPDOOR_PASSCODE in the environment to pin it yourself (e.g. for
a shared/managed deployment).
"""
from __future__ import annotations

import hmac
import os
import secrets
import stat

from fastapi import Header, HTTPException
from typing import Optional

PASSCODE_ENV = "REFORGE_TRAPDOOR_PASSCODE"
DEFAULT_PASSCODE_PATH = os.path.expanduser("~/.reforge-os/trapdoor_passcode")
MIN_PASSCODE_LENGTH = 16


def _generate_and_store(path: str) -> str:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    passcode = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(passcode)
    print(
        f"[trapdoor] generated a new passcode and saved it to {path} "
        "(owner-only). Set the x-secret-room-passcode header to this value, "
        f"or override via the {PASSCODE_ENV} environment variable."
    )
    return passcode


def load_trapdoor_passcode(path: str = DEFAULT_PASSCODE_PATH) -> str:
    """Return the shared Trapdoor passcode, generating one on first run.

    REFORGE_TRAPDOOR_PASSCODE in the environment takes precedence. Otherwise
    the passcode is read from (or created in) an owner-only file -- never
    hardcoded in source, unlike the old "PHOENIX_RISES_2025" default.
    """
    env_value = os.environ.get(PASSCODE_ENV)
    if env_value:
        if len(env_value) < MIN_PASSCODE_LENGTH:
            raise RuntimeError(
                f"{PASSCODE_ENV} must be at least {MIN_PASSCODE_LENGTH} characters"
            )
        return env_value

    if not os.path.exists(path):
        return _generate_and_store(path)

    mode = os.stat(path).st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise RuntimeError(
            f"{path} is readable by other users; run: chmod 600 {path}"
        )
    with open(path, "r", encoding="utf-8") as handle:
        passcode = handle.read().strip()
    if len(passcode) < MIN_PASSCODE_LENGTH:
        raise RuntimeError(f"passcode in {path} is too short/weak")
    return passcode


_cached_passcode: Optional[str] = None


def _passcode() -> str:
    global _cached_passcode
    if _cached_passcode is None:
        _cached_passcode = load_trapdoor_passcode()
    return _cached_passcode


def verify_auth(x_secret_room_passcode: Optional[str] = Header(None)) -> bool:
    """Real Trapdoor authentication: constant-time compare against the
    configured passcode. Replaces the old presence-only check."""
    if not check_passcode(x_secret_room_passcode):
        raise HTTPException(status_code=401, detail="Trapdoor authentication required")
    return True


def check_passcode(value: Optional[str]) -> bool:
    """Non-raising constant-time passcode check, for callers that aren't a
    plain HTTP request header dependency -- e.g. a WebSocket's query string,
    since browser WebSocket clients cannot set custom request headers."""
    if not value:
        return False
    return hmac.compare_digest(value, _passcode())
