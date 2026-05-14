from __future__ import annotations

import hmac
import os
from email.message import Message


API_KEY_ENV = "AISTAR_AI_API_KEY"
ALLOWED_ORIGINS_ENV = "AISTAR_AI_ALLOWED_ORIGINS"


def configured_api_key() -> str:
    return os.environ.get(API_KEY_ENV, "").strip()


def api_auth_headers() -> dict[str, str]:
    api_key = configured_api_key()
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}


def request_is_authorized(headers: Message) -> bool:
    api_key = configured_api_key()
    if not api_key:
        return True

    auth_header = headers.get("Authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.strip(), api_key)


def allowed_cors_origin(headers: Message) -> str | None:
    configured = [
        origin.strip()
        for origin in os.environ.get(ALLOWED_ORIGINS_ENV, "").split(",")
        if origin.strip()
    ]
    if not configured:
        return "*"
    if "*" in configured:
        return "*"

    request_origin = headers.get("Origin")
    if request_origin in configured:
        return request_origin
    return None
