from __future__ import annotations

from starlette.requests import Request

from app.config import settings
from app.services import rate_limit


def _request(remote: str, forwarded_for: str = "") -> Request:
    headers = [(b"host", b"testserver")]
    if forwarded_for:
        headers.append((b"x-forwarded-for", forwarded_for.encode()))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": headers,
        "client": (remote, 12345),
        "server": ("testserver", 80),
    }
    return Request(scope)


def test_client_key_ignores_spoofed_forwarded_for_by_default(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "")
    request = _request("203.0.113.7", "198.51.100.9")
    assert rate_limit.client_key(request, "auth") == "auth:203.0.113.7"


def test_client_key_uses_forwarded_for_only_from_trusted_proxy(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    request = _request("10.1.2.3", "198.51.100.9, 10.1.2.3")
    assert rate_limit.client_key(request, "auth") == "auth:198.51.100.9"
