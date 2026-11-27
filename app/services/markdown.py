"""Tiny, safe Markdown subset for CMS blog posts (no extra dependency).

Supports headings (##, ###), bullet lists, blockquotes, paragraphs, links,
inline code and bold. Raw HTML is escaped, so admin content cannot inject
scripts into public pages.
"""

from __future__ import annotations

import html
import re

_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_CODE = re.compile(r"`([^`]+)`")


def _inline(text: str) -> str:
    escaped = html.escape(text)
    escaped = _LINK.sub(lambda m: f'<a href="{html.escape(m.group(2), quote=True)}" rel="noopener noreferrer" target="_blank" class="lf-link">{m.group(1)}</a>', escaped)
    escaped = _CODE.sub(lambda m: f"<code>{m.group(1)}</code>", escaped)
    escaped = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", escaped)
    return escaped


def render_markdown(text: str | None) -> str:
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    paragraph: list[str] = []
    bullets: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p>" + _inline(" ".join(paragraph)) + "</p>")
            paragraph.clear()

    def flush_bullets() -> None:
        if bullets:
            out.append("<ul>" + "".join(f"<li>{_inline(item)}</li>" for item in bullets) + "</ul>")
            bullets.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            flush_paragraph()
            flush_bullets()
            continue
        if line.startswith("### "):
            flush_paragraph(); flush_bullets()
            out.append(f"<h3>{_inline(line[4:])}</h3>")
        elif line.startswith("## "):
            flush_paragraph(); flush_bullets()
            out.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line.startswith("- "):
            flush_paragraph()
            bullets.append(line[2:])
        elif line.startswith("> "):
            flush_paragraph(); flush_bullets()
            out.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
        else:
            flush_bullets()
            paragraph.append(line)

    flush_paragraph()
    flush_bullets()
    return "\n".join(out)
