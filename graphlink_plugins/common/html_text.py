"""Structural HTML text shared by local knowledge and Web Research extraction."""

from __future__ import annotations

import re


def readable_html_text(soup, *, include_h4: bool = False) -> str:
    """Extract readable blocks from a parsed soup, stripping it in place.

    Keep the caller's parsing, provenance and size-limit policies separate.
    Render each outer table row once, with explicit cell boundaries; text
    in a nested table belongs to its containing cell and is flattened there.
    Split enclosing prose around tables to preserve document order without
    emitting overlapping ancestor/descendant text.
    """
    from bs4 import CData, NavigableString

    for element in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript", "template"]):
        element.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    readable: list[str] = []
    prose_tags = ("h1", "h2", "h3", "p", "li", "blockquote", "pre")
    if include_h4:
        prose_tags += ("h4",)

    def normalized(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    def append_table(table) -> None:
        start = len(readable)
        for element in table.find_all(["caption", "tr"]):
            if element.find_parent("table") is not table:
                continue
            if element.name == "caption":
                caption = normalized(element.get_text(" ", strip=True))
                if caption:
                    readable.append(caption)
                continue
            cells = [
                normalized(cell.get_text(" ", strip=True))
                for cell in element.find_all(["th", "td"], recursive=False)
            ]
            if any(cells):
                readable.append(" | ".join(cells))
        if len(readable) == start:
            # Malformed/table-only markup can contain readable text without
            # a conventional row. Do not discard it just because prose exists.
            content = normalized(table.get_text(" ", strip=True))
            if content:
                readable.append(content)

    def append_prose(parts: list[str]) -> None:
        content = normalized(" ".join(parts))
        if content:
            readable.append(content)

    for element in main.find_all([*prose_tags, "table"]):
        if element.find_parent("table") is not None:
            continue
        if element.name == "table":
            if element.find_parent(prose_tags) is None:
                append_table(element)
            continue
        if element.find_parent(prose_tags) is not None:
            continue
        parts: list[str] = []
        for descendant in element.descendants:
            if descendant.name == "table" and descendant.find_parent("table") is None:
                append_prose(parts)
                parts.clear()
                append_table(descendant)
            elif type(descendant) in (NavigableString, CData) and descendant.find_parent("table") is None:
                # Comments and other non-visible string subclasses are not
                # document text, matching BeautifulSoup's get_text default.
                parts.append(str(descendant))
        append_prose(parts)
    return "\n".join(readable) or normalized(main.get_text(" ", strip=True))
