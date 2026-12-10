"""Bounded, additive investigation persistence with stable evidence identities."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, replace
from typing import Any

from backend.domain.graph_run_inspector import _timestamp
from backend.secret_scrub import REDACTED, REDACTED_PATH
from backend.domain.investigation import (
    MAX_ITEMS, MAX_LINKS, MAX_REVIEWS, MAX_REVIEW_CHARS, MAX_SNAPSHOT_CHARS, RELATIONS, ROLES,
    InputSnapshot, InvestigationItem, InvestigationLink, InvestigationReview, InvestigationState, ReviewedLink, valid_source_url,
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


def _review_chars(review: InvestigationReview) -> int:
    # Count immutable identities too. Hundreds of thousands of tiny inputs
    # could otherwise fit under the text cap. Reminted IDs do not affect cost.
    return (len(review.content) + len(review.note) + len(review.reviewed_at)
            + len(review.fingerprint) + len(review.own_fingerprint)
            + len(review.question) + len(review.success_criteria) + len(review.role)
            + len(review.source_label) + len(review.source_url) + len(review.source_excerpt)
            + sum(len(edge.source_key) + len(edge.target_key) + len(edge.relation) for edge in review.relationships or ())
            + sum(len(row.content) + len(row.source_excerpt) + len(row.title) + len(row.role)
                  + len(row.source_label) + len(row.source_url) + len(row.key) + len(row.fingerprint)
                  for row in review.inputs))


def captured_chars(state: InvestigationState) -> int:
    return sum(_review_chars(review) for item in state.items for review in item.reviews)


def _string(raw: dict, key: str, limit: int) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("Invalid investigation text")
    value.encode("utf-8")  # Reject unpaired surrogates before publishing or exporting the scene.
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
    label = _string(raw, "source_label", 300)
    url = _string(raw, "source_url", 2_048)
    excerpt = _string(raw, "source_excerpt", MAX_SNAPSHOT_CHARS)
    if not valid_source_url(url):
        # Workspace scrubbing can replace a URL path including its
        # leading slash (e.g. '/home/...'), leaving a malformed host.
        # Keep the evidence and its history but never open that address.
        if url.lower().startswith(("http://", "https://")) and (REDACTED_PATH in url or REDACTED in url):
            return label or "Redacted source URL", "", excerpt
        raise ValueError("Invalid source reference")
    return label, url, excerpt


def _capture(raw: dict) -> tuple[str, bool]:
    if type(raw.get("truncated")) is not bool or "content" not in raw:
        raise ValueError("Invalid investigation snapshot")
    return _string(raw, "content", MAX_SNAPSHOT_CHARS), raw["truncated"]


def _restore_review(raw: dict, owner_key: str, saved_ids: dict[str, str], mappings: dict[str, str]) -> InvestigationReview:
    # The report interpolates this field into a Markdown heading.
    timestamp = _timestamp(raw.get("reviewed_at"))
    if not timestamp or "inputs" not in raw:
        raise ValueError("Incomplete investigation review")
    content, truncated = _capture(raw)
    # The earliest v1 receipts predate finding attribution. Never backfill
    # their historical fields from the current investigation.
    question = _string(raw, "question", 4_000)
    criteria = _string(raw, "success_criteria", 8_000)
    role = _string(raw, "role", 32)
    source = _source(raw)
    if any((question, criteria, role, *source)) and (not question.strip() or role not in ROLES):
        raise ValueError("Incomplete investigation review context")
    remaining = MAX_REVIEW_CHARS - len(content) - len(source[2])
    relationships = None
    if raw.get("relationships") is not None:
        captured = []
        for edge in _records(raw, "relationships", MAX_LINKS):
            relation = _string(edge, "relation", 32)
            if relation not in RELATIONS:
                raise ValueError("Invalid review relationship")
            captured.append(ReviewedLink(_identity(edge, "source_key"), _identity(edge, "target_key"), relation))
        relationships = tuple(sorted(captured))
    inputs = []
    seen = {owner_key}
    for snapshot in _records(raw, "inputs", MAX_ITEMS - 1):
        key = _identity(snapshot, "key")
        saved_id = _string(snapshot, "node_id", 160)
        if not saved_id or key in seen or (key in saved_ids and saved_ids[key] != saved_id):
            raise ValueError("Invalid review input identity")
        seen.add(key)
        # Removing then re-annotating the same node creates a new item. Its
        # new annotation must never inherit an old snapshot's identity.
        node_id = mappings[saved_id] if key in saved_ids else f"missing:{key}"
        input_role = _string(snapshot, "role", 32)
        if (relationships is not None or input_role) and input_role not in ROLES:
            raise ValueError("Invalid review input role")
        row = InputSnapshot(
            node_id, key, _string(snapshot, "title", 300), _identity(snapshot, "fingerprint", fingerprint=True),
            *_capture(snapshot), *_source(snapshot), input_role,
        )
        remaining -= len(row.content) + len(row.source_excerpt)
        if remaining < 0:
            raise ValueError("Oversized investigation review")
        inputs.append(row)
    return InvestigationReview(
        timestamp, _string(raw, "note", 8_000), _identity(raw, "fingerprint", fingerprint=True),
        content, _identity(raw, "own_fingerprint", fingerprint=True), tuple(inputs), truncated,
        question, criteria, role, *source, relationships,
    )


def restore_investigation(raw: Any, ids: dict[str, str], *, protect_history: bool = False) -> InvestigationState | None:
    """Unknown versions stay absent; malformed baselines never become current.

    Missing saved nodes get a reserved tombstone ID derived from the item's
    durable key. They cannot accidentally point at a different reminted n1.
    Valid cyclic/missing links are retained for the inspector to block review.
    Editable sessions must refuse a wholesale history loss. Standalone
    recovery callers can still extract the bounded graph without its history.
    """
    if not isinstance(raw, dict) or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        return None
    try:
        question = _string(raw, "question", 4_000)
        if not question.strip():
            return None
        state = InvestigationState(question, _string(raw, "success_criteria", 8_000))
        mappings: dict[str, str] = {}
        saved_ids: dict[str, str] = {}
        items = []
        pending = _records(raw, "items", MAX_ITEMS)
        for row in pending:
            key = _identity(row, "key")
            node_id = _string(row, "node_id", 160)
            role = row.get("role")
            if not node_id or key in saved_ids or node_id in mappings or role not in ROLES:
                raise ValueError("Invalid investigation item")
            saved_ids[key] = node_id
            mapped_id = ids.get(node_id) if not node_id.startswith("missing:") else None
            mappings[node_id] = mapped_id or f"missing:{key}"
            items.append(InvestigationItem(mappings[node_id], role, key, _string(row, "title", 300), *_source(row)))
        if len(set(mappings.values())) != len(mappings):
            raise ValueError("Ambiguous investigation item")

        def remap(node_id: str) -> str:
            if node_id in mappings:
                return mappings[node_id]
            if re.fullmatch(r"missing:[a-f0-9]{32}", node_id):
                return node_id
            return "missing:" + hashlib.sha256(node_id.encode()).hexdigest()[:32]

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
        remaining = MAX_CAPTURED_CHARS
        for index, row in enumerate(pending):
            reviews = []
            latest_invalid = row.get("latest_review_invalid", False) is not False
            history = row.get("reviews", [])
            if not isinstance(history, (list, tuple)) or len(history) > MAX_REVIEWS:
                if protect_history:
                    return None
                continue
            for position, review in enumerate(history):
                try:
                    if not isinstance(review, dict):
                        raise ValueError("Invalid investigation review")
                    receipt = _restore_review(review, items[index].key, saved_ids, mappings)
                except (TypeError, ValueError):
                    # Keep valid history without promoting an older receipt
                    # to current, including on the next save and reopen.
                    if position == len(history) - 1:
                        latest_invalid = True
                    continue
                remaining -= _review_chars(receipt)
                if remaining < 0:
                    return None if protect_history else state
                reviews.append(receipt)
            items[index] = replace(items[index], reviews=tuple(reviews), latest_review_invalid=latest_invalid)
        return replace(state, items=tuple(items))
    except (TypeError, ValueError, RecursionError):
        return None
