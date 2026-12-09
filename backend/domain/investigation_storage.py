"""Bounded, additive investigation persistence with stable evidence identities."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, replace
from typing import Any

from backend.domain.investigation import (
    MAX_ITEMS, MAX_LINKS, MAX_REVIEWS, MAX_SNAPSHOT_CHARS, RELATIONS, ROLES,
    InputSnapshot, InvestigationItem, InvestigationLink, InvestigationReview, InvestigationState,
)

MAX_CAPTURED_CHARS = 2_000_000
_KEY = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


def save_investigation(state: InvestigationState | None, nodes: dict | None = None) -> dict[str, Any] | None:
    if state is None:
        return None
    if nodes is not None:
        # The legacy notes table has no title column. Keep annotated item
        # titles here, alongside their stable identities, across every save.
        state = replace(state, items=tuple(replace(item, title=nodes[item.node_id].title[:300])
                                          if item.node_id in nodes else item for item in state.items))
    return {"schema_version": 1, **asdict(state)}


def captured_chars(state: InvestigationState) -> int:
    return sum(len(review.content) + len(review.note)
               + sum(len(row.content) + len(row.source_excerpt) + len(row.title)
                     + len(row.source_label) + len(row.source_url) for row in review.inputs)
               for item in state.items for review in item.reviews)


def _string(raw: dict, key: str, limit: int, default: str = "") -> str:
    value = raw.get(key, default)
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("Invalid investigation text")
    return value


def _identity(raw: dict, key: str, *, fingerprint: bool = False) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not (_HASH if fingerprint else _KEY).fullmatch(value):
        raise ValueError("Invalid investigation identity")
    return value


def _records(raw: dict, key: str, limit: int) -> list | tuple:
    value = raw.get(key, [])
    if not isinstance(value, (list, tuple)) or len(value) > limit or not all(isinstance(row, dict) for row in value):
        raise ValueError("Invalid investigation records")
    return value


def _source(raw: dict) -> tuple[str, str, str]:
    from urllib.parse import urlsplit

    label = _string(raw, "source_label", 300)
    url = _string(raw, "source_url", 2_048)
    excerpt = _string(raw, "source_excerpt", MAX_SNAPSHOT_CHARS)
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Invalid source reference")
    return label, url, excerpt


def restore_investigation(raw: Any, ids: dict[str, str]) -> InvestigationState | None:
    """Unknown versions stay absent; malformed baselines never become current.

    Missing saved nodes get a reserved tombstone ID derived from the item's
    durable key. They cannot accidentally point at a different reminted n1.
    Valid cyclic/missing links are retained for the inspector to block review.
    """
    if not isinstance(raw, dict) or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        return None
    try:
        question = _string(raw, "question", 4_000)
        if not question.strip():
            return None
        state = InvestigationState(question, _string(raw, "success_criteria", 8_000))
        mappings = dict(ids)
        seen_keys: set[str] = set()
        seen_nodes: set[str] = set()
        items = []
        pending = []
        for row in _records(raw, "items", MAX_ITEMS):
            key = _identity(row, "key")
            node_id = _string(row, "node_id", 160)
            role = row.get("role")
            if not node_id or key in seen_keys or node_id in seen_nodes or role not in ROLES:
                raise ValueError("Invalid investigation item")
            seen_keys.add(key)
            seen_nodes.add(node_id)
            mapped_id = ids.get(node_id, f"missing:{key}")
            mappings[node_id] = mapped_id
            item = InvestigationItem(mapped_id, role, key, _string(row, "title", 300), *_source(row))
            items.append(item)
            pending.append(row)

        def remap(node_id: str) -> str:
            return mappings.get(node_id, "missing:" + hashlib.sha256(node_id.encode()).hexdigest()[:32])

        for index, row in enumerate(pending):
            reviews = []
            for review in _records(row, "reviews", MAX_REVIEWS):
                try:
                    inputs = []
                    for snapshot in _records(review, "inputs", MAX_ITEMS):
                        truncated = snapshot.get("truncated", False)
                        if type(truncated) is not bool:
                            raise ValueError("Invalid truncation flag")
                        inputs.append(InputSnapshot(
                            remap(_string(snapshot, "node_id", 160)), _identity(snapshot, "key"),
                            _string(snapshot, "title", 300), _identity(snapshot, "fingerprint", fingerprint=True),
                            _string(snapshot, "content", MAX_SNAPSHOT_CHARS), truncated, *_source(snapshot),
                        ))
                    truncated = review.get("truncated", False)
                    if type(truncated) is not bool:
                        raise ValueError("Invalid truncation flag")
                    reviews.append(InvestigationReview(
                        _string(review, "reviewed_at", 64), _string(review, "note", 8_000),
                        _identity(review, "fingerprint", fingerprint=True),
                        _string(review, "content", MAX_SNAPSHOT_CHARS),
                        _identity(review, "own_fingerprint", fingerprint=True), tuple(inputs), truncated,
                    ))
                except (TypeError, ValueError):
                    # A corrupt historical receipt is never an implicit review.
                    continue
            items[index] = replace(items[index], reviews=tuple(reviews))
        links = []
        seen_links: set[str] = set()
        for row in _records(raw, "links", MAX_LINKS):
            link_id = _identity(row, "id")
            relation = row.get("relation")
            if relation not in RELATIONS or link_id in seen_links:
                raise ValueError("Invalid investigation relationship")
            seen_links.add(link_id)
            links.append(InvestigationLink(link_id, remap(_string(row, "source_id", 160)),
                                           remap(_string(row, "target_id", 160)), relation))
        state = replace(state, items=tuple(items), links=tuple(links))
        if captured_chars(state) > MAX_CAPTURED_CHARS:
            # Retain the investigation, but do not accept oversized review
            # history from an archive as trustworthy currentness metadata.
            state = replace(state, items=tuple(replace(item, reviews=()) for item in items))
        return state
    except (TypeError, ValueError, RecursionError):
        return None
