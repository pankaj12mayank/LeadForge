"""Lead export helpers: spreadsheet-formula sanitization and chunked streaming."""
from __future__ import annotations

import csv
import io
import re
from typing import Any, Iterable, Iterator

from openpyxl import Workbook

FORMULA_PREFIXES = ("=", "+", "-", "@")
_LEADING_UNSAFE = re.compile(r"^[\s\x00-\x1f]+")
_CHUNK_SIZE = 64 * 1024

EXPORT_COLUMNS = [
    "name", "title", "company", "domain", "email", "email_status", "phone",
    "linkedin_url", "location", "source", "score", "tier", "pain_point",
    "reason", "opener", "status", "created_at",
]


def sanitize_value(v: Any) -> Any:
    """Neutralize spreadsheet formula injection without changing the source value."""
    if not isinstance(v, str):
        return v
    stripped = _LEADING_UNSAFE.sub("", v)
    if stripped.startswith(FORMULA_PREFIXES):
        return "'" + v
    return v


# Older callers imported the private helper directly.
_sanitize = sanitize_value


def _export_row(lead: dict[str, Any]) -> dict[str, Any]:
    return {col: sanitize_value(lead.get(col)) for col in EXPORT_COLUMNS}


def export_csv(leads: list[dict[str, Any]]) -> bytes:
    """Backwards-compatible one-shot API; routes use `iter_csv` for streaming."""
    return b"".join(iter_csv(leads))


def iter_csv(leads: Iterable[dict[str, Any]]) -> Iterator[bytes]:
    """Yield CSV in small chunks so large exports do not build a single buffer."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    yield buf.getvalue().encode("utf-8")
    buf.seek(0)
    buf.truncate(0)
    for lead in leads:
        writer.writerow(_export_row(lead))
        chunk = buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)
        yield chunk


def export_xlsx(leads: list[dict[str, Any]]) -> bytes:
    """Backwards-compatible one-shot API; routes use `iter_xlsx` for streaming."""
    return b"".join(iter_xlsx(leads))


def iter_xlsx(leads: Iterable[dict[str, Any]]) -> Iterator[bytes]:
    """Build a write-only workbook, then stream the archive in bounded chunks."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Leads")
    ws.append(EXPORT_COLUMNS)
    for lead in leads:
        ws.append([sanitize_value(lead.get(col)) for col in EXPORT_COLUMNS])
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    for start in range(0, len(data), _CHUNK_SIZE):
        yield data[start:start + _CHUNK_SIZE]
