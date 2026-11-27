"""Response helpers that route all user-facing feedback through toasts."""

from __future__ import annotations

import json
from urllib.parse import urlencode, urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse


def _toast_header(kind: str, msg: str, title: str) -> dict[str, str]:
    return {
        "HX-Trigger": json.dumps(
            {"toast": {"kind": kind, "title": title, "msg": msg}}
        )
    }


def toast_payload(kind: str, msg: str, title: str) -> dict[str, dict[str, str]]:
    """Structured toast for JSON endpoints that front-end fetch handlers read."""
    return {"toast": {"kind": kind, "title": title, "msg": msg}}


def toast_url(url: str, kind: str = "ok", msg: str = "", title: str = "") -> str:
    """Append toast payload to a redirect target; base.html renders and clears it."""
    separator = "&" if "?" in url else "?"
    return url + separator + urlencode(
        {"toast_kind": kind, "toast_title": title, "toast_msg": msg}
    )


def redirect_with_toast(
    url: str,
    msg: str = "",
    kind: str = "ok",
    title: str = "",
    status_code: int = 303,
) -> RedirectResponse:
    """Redirect carrying a toast for both normal navigation and HTMX swaps."""
    return RedirectResponse(
        url=toast_url(url, kind, msg, title),
        status_code=status_code,
        headers=_toast_header(kind, msg, title),
    )


def hx_toast(
    msg: str,
    kind: str = "ok",
    title: str = "",
    status_code: int = 200,
    **headers: str,
) -> HTMLResponse:
    """Empty HTMX response carrying a themed toast trigger."""
    merged = {**headers, **_toast_header(kind, msg, title)}
    return HTMLResponse("", status_code=status_code, headers=merged)


def not_found(request: Request, msg: str = "Not found") -> HTMLResponse | RedirectResponse:
    """Friendlier 404 that never shows a bare inline text message."""
    if request.headers.get("hx-request"):
        return hx_toast(msg, "bad", "Not found", status_code=404)
    target = request.headers.get("referer") or "/"
    parsed = urlparse(target)
    if parsed.netloc and parsed.netloc != request.url.netloc:
        target = "/"
    elif parsed.path == request.url.path:
        target = "/"
    else:
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
    return redirect_with_toast(target, msg, "bad", "Not found")
