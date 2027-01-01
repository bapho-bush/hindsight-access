"""Verify the Control Plane v1.4.1 session without issuing our own cookie."""

import base64
import hmac
import re
import time

from fastapi import HTTPException, Request


def valid_session(token: str, key: bytes, now: int) -> bool:
    # Matches hindsight-control-plane/src/lib/auth/session.ts.
    match = re.fullmatch(r"([0-9]{1,12})\.([A-Za-z0-9_-]{43})", token)
    if not match:
        return False
    issued, signature = match.groups()
    if not (0 < int(issued) <= now + 60 and now - int(issued) <= 86400):
        return False
    digest = hmac.digest(key, issued.encode(), "sha256")
    return hmac.compare_digest(
        base64.urlsafe_b64encode(digest).rstrip(b"="), signature.encode()
    )


def require_admin(request: Request, key: bytes, origin: str) -> None:
    cookie = request.cookies.get("hindsight_cp_access", "")
    if not valid_session(cookie, key, int(time.time())):
        raise HTTPException(401, "Sign in to the Hindsight Control Plane")

    # A cross-site form can send a cookie. Require a same-origin API request.
    headers = request.headers
    origins = headers.getlist("origin")
    if (
        headers.getlist("x-hindsight-access") != ["1"]
        or headers.get("sec-fetch-site", "same-origin") != "same-origin"
        or ((origins or request.method != "GET") and origins != [origin])
    ):
        raise HTTPException(403, "Expected a same-origin dashboard request")
