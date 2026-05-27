"""Lightweight token-based authentication for LAN use."""

import secrets
from collections.abc import Mapping

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings

_bearer = HTTPBearer(auto_error=False)


def _host_is_localhost(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


def _client_is_localhost(request: Request) -> bool:
    return _host_is_localhost(request.client.host if request.client else "")


def _bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() == "bearer" and token:
        return token
    return None


def _extract_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> str | None:
    if credentials and credentials.scheme.lower() == "bearer":
        return credentials.credentials
    return extract_token_from_parts(request.headers, request.cookies)


def extract_token_from_parts(
    headers: Mapping[str, str],
    cookies: Mapping[str, str],
) -> str | None:
    """Extract a token from HTTP-ish headers/cookies, including WebSocket handshakes."""
    token = _bearer_token(headers.get("Authorization") or headers.get("authorization"))
    if token:
        return token
    custom = headers.get("X-Bluezard-Token") or headers.get("x-bluezard-token")
    if custom:
        return custom
    return cookies.get("bluezard_token")


def auth_allowed(
    client_host: str,
    headers: Mapping[str, str],
    cookies: Mapping[str, str],
) -> bool:
    """Return whether a request/WebSocket from this client is authorized."""
    if settings.token is None:
        return True
    if _host_is_localhost(client_host) and not settings.require_token:
        return True
    token = extract_token_from_parts(headers, cookies)
    return token is not None and secrets.compare_digest(token, settings.token)


async def require_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    """FastAPI dependency — raises 401 if auth fails."""
    if settings.token is None:
        return  # Auth disabled globally

    # Localhost is exempt unless require_token explicitly forces auth everywhere
    if _client_is_localhost(request) and not settings.require_token:
        return

    token = _extract_token(request, credentials)
    if token is None or not secrets.compare_digest(token, settings.token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid auth token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
