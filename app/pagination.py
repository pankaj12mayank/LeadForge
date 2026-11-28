"""Small, theme-agnostic helpers shared by every paginated table.

Routes should call `paginate()` with an ordered SQLAlchemy query and pass the
resulting values to the shared `pagination()` Jinja macro. This keeps page
clamping, per-page validation and range labels consistent across the app.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping
from urllib.parse import urlencode

from sqlalchemy.orm import Query

DEFAULT_PER_PAGE = 10
# One consistent page size for every table in the product.
PER_PAGE_CHOICES = (10,)


def normalize_page(page: Any, per_page: Any, total: int) -> tuple[int, int, int, int]:
    """Return a safe (page, per_page, offset, total_pages) tuple."""
    try:
        page_int = int(page)
    except (TypeError, ValueError):
        page_int = 1
    try:
        per_page_int = int(per_page)
    except (TypeError, ValueError):
        per_page_int = DEFAULT_PER_PAGE
    if per_page_int not in PER_PAGE_CHOICES:
        per_page_int = DEFAULT_PER_PAGE
    page_int = max(1, page_int)
    if int(total) <= 0:
        return 1, per_page_int, 0, 1
    offset = (page_int - 1) * per_page_int
    total_pages = max(1, (int(total) + per_page_int - 1) // per_page_int)
    if offset >= int(total):
        page_int = total_pages
        offset = (page_int - 1) * per_page_int
    return page_int, per_page_int, offset, total_pages


def paginate(query: Query, page: Any = 1, per_page: Any = DEFAULT_PER_PAGE) -> dict[str, Any]:
    """Paginate an ordered SQLAlchemy query into template-ready values."""
    total = query.count()
    safe_page, safe_per_page, offset, total_pages = normalize_page(page, per_page, total)
    rows = query.offset(offset).limit(safe_per_page).all()
    start = offset + 1 if total else 0
    end = min(offset + safe_per_page, total)
    return {
        "rows": rows,
        "total": total,
        "page": safe_page,
        "per_page": safe_per_page,
        "offset": offset,
        "total_pages": total_pages,
        "range_text": f"Showing {start}-{end} of {total}",
    }


def page_url(path: str, params: Mapping[str, Any] | None = None, **extra: Any) -> str:
    """Build a GET URL with clean query parameters and no duplicate page keys."""
    values: dict[str, Any] = {}
    for key, value in (params or {}).items():
        if value is None or value == "":
            continue
        if key in {"page", "per_page"}:
            continue
        values[key] = value
    for key, value in extra.items():
        if value is None or value == "":
            continue
        if key in {"page", "per_page"}:
            continue
        values[key] = value
    query = urlencode(values, doseq=True)
    return f"{path}?{query}" if query else path


def pagination_url(path: str, page: int, per_page: int, params: Mapping[str, Any] | None = None) -> str:
    """Build a URL for a specific page, preserving filters and per-page size."""
    values: dict[str, Any] = {}
    for key, value in (params or {}).items():
        if value is None or value == "" or key in {"page", "per_page"}:
            continue
        values[key] = value
    values.update({"page": page, "per_page": per_page})
    return f"{path}?{urlencode(values, doseq=True)}"


def iter_page(values: Iterable[Any], page: Any = 1, per_page: Any = DEFAULT_PER_PAGE) -> dict[str, Any]:
    """Paginate an in-memory sequence using the same shape as `paginate()`."""
    items = list(values)
    total = len(items)
    safe_page, safe_per_page, offset, total_pages = normalize_page(page, per_page, total)
    rows = items[offset : offset + safe_per_page]
    start = offset + 1 if total else 0
    end = min(offset + safe_per_page, total)
    return {
        "rows": rows,
        "total": total,
        "page": safe_page,
        "per_page": safe_per_page,
        "offset": offset,
        "total_pages": total_pages,
        "range_text": f"Showing {start}-{end} of {total}",
    }
