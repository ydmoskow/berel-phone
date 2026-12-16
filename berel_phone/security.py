"""X-Twilio-Signature validation.

Algorithm (https://www.twilio.com/docs/usage/webhooks/webhooks-security): take the full request URL
(including any query string), append each POST parameter name+value sorted alphabetically by name,
HMAC-SHA1 the result with the account Auth Token, base64-encode, compare to the header.

Conversation Relay sends the same header on the WebSocket handshake, signed over the WebSocket URL
(https://www.twilio.com/docs/voice/conversationrelay/onboarding#websocket-security-with-signature-validation).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit


def compute_signature(auth_token: str, url: str, params: Iterable[tuple[str, str]] = ()) -> str:
    data = url + "".join(k + v for k, v in sorted(params, key=lambda kv: kv[0]))
    digest = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _port_variants(url: str) -> list[str]:
    """Twilio's SDKs accept the URL with and without the default port; do the same."""
    parts = urlsplit(url)
    out = [url]
    default = {"https": 443, "wss": 443, "http": 80, "ws": 80}.get(parts.scheme)
    host = parts.hostname or ""
    if parts.port is None and default:
        out.append(urlunsplit((parts.scheme, f"{host}:{default}", parts.path, parts.query, parts.fragment)))
    elif parts.port is not None and parts.port == default:
        out.append(urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment)))
    return out


def validate_signature(
    auth_token: str,
    signature: str | None,
    urls: Iterable[str],
    params: Iterable[tuple[str, str]] = (),
) -> bool:
    if not auth_token or not signature:
        return False
    params = list(params)
    for url in urls:
        for candidate in _port_variants(url):
            expected = compute_signature(auth_token, candidate, params)
            if hmac.compare_digest(expected, signature):
                return True
    return False
