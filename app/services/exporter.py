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
    "linkedin_url", "location", "score", "tier", "pain_point",
    "reason", "opener", "status", "created_at",
    # Internal capture/verification facts are safe; origin keys are not.
    "captured_at",
    "verified_fields", "signal_label", "signal_age_days",
]

# Defense in depth: even if an upstream caller supplies these keys, they must
# never appear in a member/admin/public export.
FORBIDDEN_EXPORT_KEYS = frozenset({
    "source", "source_key", "source_type", "source_url", "query_hash",
    "raw", "source_families", "ready_names", "discovery_names",
    "enrichment_names", "available_sources",
})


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
    # Preserve extra keys (signal add-on is plan-gated) while keeping a stable base.
    columns = list(EXPORT_COLUMNS)
    for key in lead:
        if key in FORBIDDEN_EXPORT_KEYS:
            continue
        if key not in columns:
            columns.append(key)
    return {col: sanitize_value(lead.get(col)) for col in columns}


def export_csv(leads: list[dict[str, Any]]) -> bytes:
    """Backwards-compatible one-shot API; routes use `iter_csv` for streaming."""
    return b"".join(iter_csv(leads))


def iter_csv(leads: Iterable[dict[str, Any]]) -> Iterator[bytes]:
    """Yield CSV in small chunks so large exports do not build a single buffer."""
    iterator = iter(leads)
    try:
        first = next(iterator)
    except StopIteration:
        yield (",".join(EXPORT_COLUMNS) + "\r\n").encode("utf-8")
        return

    fieldnames = list(_export_row(first).keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerow(_export_row(first))
    yield buf.getvalue().encode("utf-8")
    buf.seek(0)
    buf.truncate(0)
    for lead in iterator:
        row = _export_row(lead)
        for key in row:
            if key in FORBIDDEN_EXPORT_KEYS:
                continue
            if key not in fieldnames:
                # Late keys are rare; keep the stream correct by widening in-place.
                fieldnames.append(key)
                writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
        writer.writerow(row)
        chunk = buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)
        yield chunk


def export_xlsx(leads: list[dict[str, Any]]) -> bytes:
    """Backwards-compatible one-shot API; routes use `iter_xlsx` for streaming."""
    return b"".join(iter_xlsx(leads))


def iter_xlsx(leads: Iterable[dict[str, Any]]) -> Iterator[bytes]:
    """Build a write-only workbook, then stream the archive in bounded chunks."""
    rows = list(leads)
    fieldnames = list(EXPORT_COLUMNS)
    for row in rows:
        for key in row:
            if key in FORBIDDEN_EXPORT_KEYS:
                continue
            if key not in fieldnames:
                fieldnames.append(key)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Leads")
    ws.append(fieldnames)
    for lead in rows:
        ws.append([sanitize_value(lead.get(col)) for col in fieldnames])
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    for start in range(0, len(data), _CHUNK_SIZE):
        yield data[start:start + _CHUNK_SIZE]
