"""Explicit evidence relationships and human review, independent of execution.

An investigation annotates ordinary canvas nodes. Its edges describe which
inputs a conclusion relies on; they never wire executable ports or run tools.
Immutable state makes edits cheap to snapshot for the existing undo stack.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from copy import copy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from backend.domain.model import SceneError
from backend.domain.node_access import model_message_content
from backend.domain.node_states import (
    ArtifactState, ChartState, ChatState, CodeState, CodeSandboxState, FalMediaState,
    HarnessState, ImageState, NoteState, WebResearchState,
)
from backend.secret_scrub import scrub_text

if TYPE_CHECKING:
    from backend.domain.graph import SceneDocument

ROLES = frozenset({"question", "hypothesis", "assumption", "evidence", "experiment", "claim", "conclusion"})
RELATIONS = frozenset({"supports", "contradicts", "depends_on", "tests"})
MAX_ITEMS = 200
MAX_LINKS = 800
MAX_REVIEWS = 20
MAX_SNAPSHOT_CHARS = 16_000
MAX_REVIEW_CHARS = 64_000
_TRACKED_KINDS = frozenset({
    "note", "chat", "code", "code_sandbox", "document", "artifact", "model", "chart", "web_research",
    "conversation", "html", "thinking", "harness", "image", "graph_runner.workflow", "mcp_connect.tool",
})


@dataclass(frozen=True)
class InputSnapshot:
    node_id: str
    key: str
    title: str
    fingerprint: str
    content: str
    truncated: bool = False
    source_label: str = ""
    source_url: str = ""
    source_excerpt: str = ""


@dataclass(frozen=True)
class InvestigationReview:
    reviewed_at: str
    note: str
    fingerprint: str
    content: str
    own_fingerprint: str
    inputs: tuple[InputSnapshot, ...] = ()
    truncated: bool = False
    question: str = ""
    success_criteria: str = ""
    role: str = ""
    source_label: str = ""
    source_url: str = ""
    source_excerpt: str = ""


@dataclass(frozen=True)
class InvestigationItem:
    node_id: str
    role: str
    key: str
    title: str
    source_label: str = ""
    source_url: str = ""
    source_excerpt: str = ""
    reviews: tuple[InvestigationReview, ...] = ()
    latest_review_invalid: bool = False


@dataclass(frozen=True)
class InvestigationLink:
    id: str
    source_id: str
    target_id: str
    relation: str


@dataclass(frozen=True)
class InvestigationState:
    question: str
    success_criteria: str
    items: tuple[InvestigationItem, ...] = ()
    links: tuple[InvestigationLink, ...] = ()


def valid_source_url(value: str) -> bool:
    """Reject ambiguous browser destinations on both edit and restore."""
    if not value:
        return True
    if any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        # urlsplit defers validating a non-numeric or out-of-range port.
        _ = parsed.port
        return (parsed.scheme in {"https", "http"} and bool(parsed.hostname)
                and "@" not in parsed.netloc and "%" not in parsed.netloc)
    except ValueError:
        return False


def _text(value: Any, label: str, limit: int, *, required: bool = False) -> str:
    if (not isinstance(value, str) or len(value) > limit or "\x00" in value
            or re.search(r"[\ud800-\udfff]", value)):
        raise SceneError(f"{label} must be text of at most {limit:,} characters.")
    if required and not value.strip():
        raise SceneError(f"Add {label.lower()} before continuing.")
    return value


def _state(document: SceneDocument) -> InvestigationState:
    if document.investigation is None:
        raise SceneError("Start an investigation before adding its evidence or conclusions.")
    return document.investigation


def _item(document: SceneDocument, node_id: str) -> InvestigationItem:
    return next((item for item in _state(document).items if item.node_id == node_id), None) or _missing_item()


def _missing_item():
    raise SceneError("This item is no longer in the investigation. Refresh the investigation and try again.")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _bytes_manifest(value: Any, cache: dict[int, tuple[bytes, str]]) -> dict[str, Any]:
    if not isinstance(value, (bytes, bytearray)):
        raise TypeError("The attachment is not saved as bytes.")
    cached = cache.get(id(value)) if isinstance(value, bytes) else None
    if cached is not None and cached[0] is value:
        digest = cached[1]
    else:
        digest = hashlib.sha256(value).hexdigest()
        if isinstance(value, bytes):
            cache[id(value)] = (value, digest)
    return {"bytesSha256": digest, "byteCount": len(value)}


def _message_text(selected: Any, cache: dict) -> str:
    """Keep attachment paths, opaque metadata and raw bytes out of previews and reports."""
    if isinstance(selected, str):
        return selected
    if not isinstance(selected, list):
        raise TypeError("Invalid saved message")
    parts = []
    for part in selected:
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            parts.append({"type": "text", "text": part["text"]})
        elif (isinstance(part, dict) and part.get("type") == "image_bytes"
              and isinstance(part.get("data"), (bytes, bytearray)) and part["data"]):
            parts.append({"type": "image_bytes", "data": _bytes_manifest(part["data"], cache)})
        else:
            raise SceneError("A message attachment is not stored as tracked bytes. Capture it in an evidence note or saved image.")
    return json.dumps(parts, ensure_ascii=False, sort_keys=True)


def node_text(document: SceneDocument, node_id: str, *, media_cache: dict | None = None) -> str:
    """The saved, displayed result only; never private transcripts or tool secrets."""
    node = document.nodes.get(node_id)
    if node is None:
        return ""
    cache = media_cache if media_cache is not None else {}
    if isinstance(node.state, ImageState):
        asset = document.image_assets.get(node.state.image_asset_id)
        if not asset or not asset[0]:
            raise SceneError("The image bytes are unavailable.")
        manifest = {"mimeType": asset[1], **_bytes_manifest(asset[0], cache)}
        return node.content + "\n\nSaved image: " + json.dumps(manifest, sort_keys=True)
    if isinstance(node.state, ChatState):
        return _message_text(model_message_content(node), cache)
    if isinstance(node.state, CodeSandboxState):
        return json.dumps({
            "code": node.state.code_sandbox_code, "requirements": node.state.code_sandbox_requirements,
            "prompt": node.state.code_sandbox_prompt, "output": node.state.code_sandbox_output,
            "analysis": node.state.code_sandbox_analysis, "error": node.state.code_sandbox_error,
        }, ensure_ascii=False, sort_keys=True)
    if isinstance(node.state, CodeState):
        return node.state.code
    if isinstance(node.state, ArtifactState):
        return node.state.artifact_content
    if isinstance(node.state, ChartState):
        return json.dumps(node.state.chart_data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    if isinstance(node.state, WebResearchState):
        return json.dumps(node.state.research_result, ensure_ascii=False, sort_keys=True, indent=2) if node.state.research_result else ""
    if isinstance(node.state, HarnessState):
        return node.state.harness_reply
    if node.kind == "graph_runner.workflow":
        from backend.workflow.canvas import text_output
        return text_output(node)
    if node.kind == "mcp_connect.tool":
        from graphlink_plugins.mcp_connect.core import saved_text
        return saved_text(node)
    if node.kind == "conversation":
        return "\n\n".join(f"{row.get('role', '')}: {_message_text(row.get('content', ''), cache)}"
                            for row in node.history)
    return node.content


def start_investigation(
    document: SceneDocument, question: str, success_criteria: str = "", template: str = "blank",
) -> None:
    question = _text(question, "Question", 4_000, required=True).strip()
    success_criteria = _text(success_criteria, "Success criteria", 8_000)
    if template not in {"blank", "starter", "example"}:
        raise SceneError("Choose a blank investigation, starter, or worked example.")
    if document.investigation is not None:
        if template != "blank":
            raise SceneError("A starter can only be added to a new investigation. Your existing work is kept.")
        # Notes still containing the prior root question follow its edit.
        # A manually diverged question is a subquestion and stays untouched.
        # Callers recording an edit must watch question_note_ids(document).
        for node_id in question_note_ids(document):
            document.set_note_content(node_id, question)
        document.investigation = replace(document.investigation, question=question, success_criteria=success_criteria)
        return
    state = InvestigationState(question, success_criteria)
    if template == "blank":
        document.investigation = state
        return
    # Templates only add nodes and semantic links. Stage those additions
    # before the undo recorder sees them so a failed calculation or layout
    # cannot strand part of an example in the user's existing graph.
    staged = copy(document)
    staged.nodes = document.nodes.copy()
    staged.investigation = state
    if template == "example":
        from backend.domain.investigation_example import build_investigation_example
        build_investigation_example(staged)
    else:
        question_id = add_investigation_note(staged, "question", "Question", question)
        assumption = add_investigation_note(staged, "assumption", "What are we assuming?", "")
        hypothesis = add_investigation_note(staged, "hypothesis", "A possible explanation", "")
        evidence = add_investigation_note(staged, "evidence", "What evidence do we have?", "")
        experiment = add_investigation_note(staged, "experiment", "How could we test this?", "")
        conclusion = add_investigation_note(staged, "conclusion", "What can we conclude?", "")
        for source, target, relation in (
            (question_id, hypothesis, "depends_on"), (assumption, hypothesis, "depends_on"),
            (evidence, hypothesis, "supports"), (experiment, hypothesis, "tests"),
            (hypothesis, conclusion, "supports"),
        ):
            add_investigation_link(staged, source, target, relation)
    document.nodes.update(staged.nodes)
    document.investigation = staged.investigation


def question_note_ids(document: SceneDocument) -> tuple[str, ...]:
    """Root-question note edits are one atomic command with the question itself."""
    state = document.investigation
    if state is None:
        return ()
    result = []
    for item in state.items:
        node = document.nodes.get(item.node_id)
        if (item.role == "question" and node is not None and node.kind == "note"
                and isinstance(node.state, NoteState) and node.content == state.question
                and not (node.state.is_table_source or node.state.table_output or node.state.text_input_source_id
                         or node.state.model_text_input or node.state.is_system_prompt or node.state.is_summary_note
                         or node.state.is_branch_comparison)):
            result.append(node.id)
    return tuple(result)


def set_investigation_item(
    document: SceneDocument, node_id: str, role: str, source_label: str = "", source_url: str = "",
    source_excerpt: str = "", expected_fingerprint: str = "",
) -> None:
    state = _state(document)
    node = document.nodes.get(node_id)
    if node is None:
        raise SceneError("The canvas item is missing. Restore it with Undo or attach a surviving item.")
    if role not in ROLES:
        raise SceneError("Choose a supported investigation role.")
    source_label = _text(source_label, "Source label", 300)
    source_url = _text(source_url, "Source URL", 2_048).strip()
    source_excerpt = _text(source_excerpt, "Source excerpt", MAX_SNAPSHOT_CHARS)
    if not valid_source_url(source_url):
        raise SceneError("Use a complete HTTP or HTTPS source URL without credentials.")
    existing = next((item for item in state.items if item.node_id == node_id), None)
    if expected_fingerprint:
        rows, _, _ = _analysis(document)
        current = next((row["currentFingerprint"] for row in rows if row["nodeId"] == node_id), None)
        if current != expected_fingerprint:
            raise SceneError("This investigation item changed while you were editing. Your draft is kept; review the latest source details before saving.")
    if existing is None and len(state.items) >= MAX_ITEMS:
        raise SceneError(f"An investigation supports up to {MAX_ITEMS} items. Split this investigation to add more.")
    item = InvestigationItem(node_id, role, existing.key if existing else uuid4().hex, node.title[:300],
                             source_label, source_url, source_excerpt, existing.reviews if existing else (),
                             latest_review_invalid=existing.latest_review_invalid if existing else False)
    document.investigation = replace(state, items=tuple(item if row.node_id == node_id else row for row in state.items)
                                    if existing else (*state.items, item))


def add_investigation_note(document: SceneDocument, role: str, title: str, content: str) -> str:
    state = _state(document)
    if role not in ROLES:
        raise SceneError("Choose a supported investigation role.")
    title = _text(title, "Item title", 300, required=True).strip()
    content = _text(content, "Item content", 256_000)
    if len(state.items) >= MAX_ITEMS:
        raise SceneError(f"An investigation supports up to {MAX_ITEMS} items. Split this investigation to add more.")
    x, y = document.place_root("note")
    node = document.add_note(x, y)
    node.title = title
    document.set_note_content(node.id, content)
    set_investigation_item(document, node.id, role)
    return node.id


def remove_investigation_item(document: SceneDocument, node_id: str) -> None:
    state = _state(document)
    _item(document, node_id)
    # Deliberate removal changes downstream review fingerprints. Historical
    # snapshots survive; removing a canvas node instead leaves a missing item.
    document.investigation = replace(state, items=tuple(i for i in state.items if i.node_id != node_id),
                                    links=tuple(e for e in state.links if node_id not in (e.source_id, e.target_id)))


def _upstream(state: InvestigationState, node_id: str) -> tuple[set[str], bool]:
    parents: dict[str, list[str]] = defaultdict(list)
    for edge in state.links:
        parents[edge.target_id].append(edge.source_id)
    active: set[str] = set()
    visited: set[str] = set()
    pending = [(node_id, False)]
    cycle = False
    while pending:
        current, exiting = pending.pop()
        if exiting:
            active.discard(current)
            visited.add(current)
        elif current in active:
            cycle = True
        elif current not in visited:
            active.add(current)
            pending.append((current, True))
            pending.extend((parent, False) for parent in parents.get(current, ()))
    return visited - {node_id}, cycle


def _ancestry(state: InvestigationState) -> dict[str, tuple[set[str], bool]]:
    """Share already computed input sets across a scene publication."""
    parents = {item.node_id: set() for item in state.items}
    for edge in state.links:
        parents.setdefault(edge.target_id, set()).add(edge.source_id)
    result: dict[str, tuple[set[str], bool]] = {}
    try:
        for nid in TopologicalSorter(parents).static_order():
            direct = parents.get(nid, set())
            result[nid] = (direct.union(*(result[parent][0] for parent in direct)), False)
    except CycleError:
        # Imported cycles must only block the items they actually affect.
        return {item.node_id: _upstream(state, item.node_id) for item in state.items}
    return result


def add_investigation_link(document: SceneDocument, source_id: str, target_id: str, relation: str) -> str:
    state = _state(document)
    _item(document, source_id)
    _item(document, target_id)
    if source_id not in document.nodes or target_id not in document.nodes:
        raise SceneError("Restore the missing canvas item before connecting it.")
    if relation not in RELATIONS:
        raise SceneError("Choose supports, contradicts, is required by, or tests.")
    if source_id == target_id or target_id in _upstream(state, source_id)[0]:
        raise SceneError("This relationship would create a circular explanation. Keep the investigation acyclic.")
    duplicate = next((edge for edge in state.links if (edge.source_id, edge.target_id, edge.relation)
                      == (source_id, target_id, relation)), None)
    if duplicate:
        return duplicate.id
    if len(state.links) >= MAX_LINKS:
        raise SceneError(f"An investigation supports up to {MAX_LINKS} relationships.")
    link = InvestigationLink(uuid4().hex, source_id, target_id, relation)
    document.investigation = replace(state, links=(*state.links, link))
    return link.id


def remove_investigation_link(document: SceneDocument, link_id: str) -> None:
    state = _state(document)
    document.investigation = replace(state, links=tuple(link for link in state.links if link.id != link_id))


def _content_state(document: SceneDocument, item: InvestigationItem, media_cache: dict) -> tuple[str, str, str]:
    node = document.nodes.get(item.node_id)
    if node is None:
        return "missing", "", "The canvas item is missing. Restore it or remove its relationship."
    reason = ""
    if node.kind not in _TRACKED_KINDS or isinstance(node.state, FalMediaState):
        reason = "This node's result is not tracked for review. Capture the specific result in an evidence note or a saved local image."
    if isinstance(node.state, ImageState) and node.state.image_asset_id not in document.image_assets:
        return "unavailable", node.content, "The image bytes are unavailable. Restore the saved image before reviewing."
    try:
        content = node_text(document, item.node_id, media_cache=media_cache)
        if not isinstance(content, str) or "\x00" in content or re.search(r"[\ud800-\udfff]", content):
            raise ValueError("Invalid saved text")
        # Typed plugins may have structured results not represented by their
        # text projection. Hash the existing adapter's saved output as well.
        output_digest = ""
        if node.kind in {"graph_runner.workflow", "mcp_connect.tool"}:
            from backend.workflow.graph_steps import _output_digest
            output_digest = _output_digest(node)
        elif isinstance(node.state, FalMediaState):
            output_digest = hashlib.sha256(node.state.media_json.encode("utf-8")).hexdigest()
        elif isinstance(node.state, ChartState):
            output_digest = node.state.chart_type
            if node.state.chart_error or not node.state.chart_data:
                reason = "The chart has no valid result. Resolve the chart error before reviewing."
        elif isinstance(node.state, WebResearchState):
            if (node.state.research_stage not in {"", "completed"} or node.state.research_error
                    or not node.state.research_result):
                reason = "Research has no completed result for this run. Check the research node before reviewing."
        elif isinstance(node.state, ChatState) and node.state.response_incomplete:
            reason = "The reply was interrupted. Complete it or capture the partial response in an evidence note."
        elif node.kind == "conversation" and any(row.get("incomplete") for row in node.history):
            reason = "The conversation contains an interrupted reply. Capture the relevant text in an evidence note."
        elif isinstance(node.state, CodeSandboxState) and not any((
            node.state.code_sandbox_code.strip(), node.state.code_sandbox_output.strip(),
            node.state.code_sandbox_analysis.strip(), node.state.code_sandbox_error.strip(),
        )):
            reason = "This sandbox is an empty draft. Add code or a result before reviewing."
    except SceneError as exc:
        if node.kind in {"chat", "conversation", "image"}:
            return "unavailable", "", str(exc)
        return "unavailable", "", "The saved result cannot be read. Open the canvas item and resolve its error."
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
        return "unavailable", "", "The saved result cannot be read. Open the canvas item and resolve its error."
    fingerprint = _digest([node.kind, content, node.content, output_digest, item.role,
                           item.source_label, item.source_url, item.source_excerpt])
    if not reason and node.pending_request_id:
        reason = "This item is still running. Wait for its result before reviewing."
    elif (not reason and not item.source_excerpt.strip()
          and (not content.strip() or (isinstance(node.state, NoteState) and content == "Add note..."))):
        reason = "This item is an empty draft. Add evidence or a finding before reviewing."
    return fingerprint, content, reason


def _capture_inputs(
    state: InvestigationState, upstream: set[str], contents: dict[str, tuple[str, str, str]],
    remaining: int, titles: dict[str, str],
) -> tuple[InputSnapshot, ...]:
    snapshots = []
    for item in state.items:
        if item.node_id not in upstream:
            continue
        fingerprint, text, _ = contents[item.node_id]
        captured = text[:min(MAX_SNAPSHOT_CHARS, remaining)]
        remaining -= len(captured)
        excerpt = item.source_excerpt[:remaining]
        remaining -= len(excerpt)
        snapshots.append(InputSnapshot(
            item.node_id, item.key, titles[item.node_id][:300], fingerprint, captured,
            len(captured) < len(text) or len(excerpt) < len(item.source_excerpt),
            item.source_label, item.source_url, excerpt,
        ))
    return tuple(snapshots)


def _receipt_matches(
    state: InvestigationState, item: InvestigationItem, review: InvestigationReview,
    upstream: set[str], contents: dict[str, tuple[str, str, str]],
) -> bool:
    """An intact outer fingerprint alone cannot validate a damaged snapshot."""
    text = contents[item.node_id][1]
    if review.content != text[:MAX_SNAPSHOT_CHARS] or review.truncated != (len(text) > MAX_SNAPSHOT_CHARS):
        return False
    # Older reviews predate these fields. Their fingerprint still includes
    # the question, criteria, role and attribution.
    if review.question and (
        review.question, review.success_criteria, review.role, review.source_label, review.source_url, review.source_excerpt
    ) != (state.question, state.success_criteria, item.role, item.source_label, item.source_url, item.source_excerpt):
        return False
    # Titles are presentation, so retain the historical ones across renames.
    titles = {saved.node_id: saved.title for saved in review.inputs}
    if titles.keys() != upstream or len(review.inputs) != len(upstream):
        return False
    remaining = MAX_REVIEW_CHARS - len(review.content) - len(review.source_excerpt)
    return review.inputs == _capture_inputs(state, upstream, contents, remaining, titles)


def _analysis(document: SceneDocument) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str, str]], set[str]]:
    state = _state(document)
    items = {item.node_id: item for item in state.items}
    # Shared only during this analysis: identical immutable image bytes are
    # hashed once, without retaining large assets after the scene is cleared.
    media_cache: dict[int, tuple[bytes, str]] = {}
    contents = {node_id: _content_state(document, item, media_cache) for node_id, item in items.items()}
    runnable = _check_typed_inputs(document, contents)
    ancestry = _ancestry(state)
    keys = {nid: item.key for nid, item in items.items()}
    for edge in state.links:
        keys.setdefault(edge.source_id, f"missing:{edge.source_id}")
        keys.setdefault(edge.target_id, f"missing:{edge.target_id}")
    # Canonical order is independent of the investigated item. Sort once,
    # preserving byte-for-byte v1 fingerprints when filtering to its inputs.
    ordered_items = sorted(keys, key=keys.__getitem__)
    identities = {nid: (keys[nid], contents[nid][0] if nid in contents else "missing") for nid in keys}
    links = sorted(((keys[e.source_id], keys[e.target_id], e.relation), e.target_id) for e in state.links)
    rows = []
    for item in state.items:
        upstream, cycle = ancestry[item.node_id]
        included = upstream | {item.node_id}
        missing = sorted(nid for nid in included if nid not in document.nodes or nid not in items)
        current = _digest([
            "investigation-v1", state.question, state.success_criteria,
            [identities[nid] for nid in ordered_items if nid in included],
            [identity for identity, target_id in links if target_id in included],
        ])
        latest = item.reviews[-1] if item.reviews and not item.latest_review_invalid else None
        changed = set()
        if latest:
            captured = {snapshot.key: snapshot for snapshot in latest.inputs}
            live = {items[nid].key: nid for nid in upstream if nid in items}
            for key in set(captured) | set(live):
                if key not in live:
                    changed.add(captured[key].node_id)
                elif key not in captured or captured[key].fingerprint != contents[live[key]][0]:
                    changed.add(live[key])
            if latest.own_fingerprint != contents[item.node_id][0]:
                changed.add(item.node_id)
        blocked = []
        if missing:
            blocked.append("An input is missing. Restore it or explicitly revise the relationships before reviewing.")
        if cycle:
            blocked.append("The saved investigation has a circular relationship. Remove the cycle before reviewing.")
        for nid in sorted(included):
            reason = contents.get(nid, ("", "", ""))[2]
            if reason and nid in document.nodes:
                label = document.nodes[nid].title or "Untitled item"
                blocked.append(f"{label[:100]}: {reason}")
        status = "unreviewed"
        if latest:
            intact = (latest.fingerprint == current and not blocked and not changed
                      and _receipt_matches(state, item, latest, upstream, contents))
            status = "current" if intact else "needs_review"
        rows.append({
            "nodeId": item.node_id, "role": item.role,
            "title": document.nodes[item.node_id].title if item.node_id in document.nodes else item.title,
            "contentPreview": contents[item.node_id][1][:MAX_SNAPSHOT_CHARS],
            "sourceLabel": item.source_label, "sourceUrl": item.source_url, "sourceExcerpt": item.source_excerpt,
            "reviewStatus": status, "changedNodeIds": sorted(changed), "missingNodeIds": missing,
            "reviewedAt": latest.reviewed_at if latest else "", "reviewNote": latest.note if latest else "",
            "currentFingerprint": current, "blockedReasons": blocked,
            "reviewHistory": [_review_wire(review) for review in reversed(item.reviews)],
        })
    return rows, contents, runnable


def _check_typed_inputs(document: SceneDocument, contents: dict[str, tuple[str, str, str]]) -> set[str]:
    """A human review cannot bless a saved computation with stale operands.

    Protect every step during planning: a non-current prerequisite blocks,
    and no deterministic projection, model, science calculation, or tool runs.
    Semantic relations still never create executable bindings.
    """
    from backend.domain.graph_runner import is_bound_node, plan_graph_run

    selected = []
    runnable = set()
    for nid in contents:
        node = document.nodes.get(nid)
        if node is None or not is_bound_node(node):
            continue
        # A legacy note with a model port has a dedicated preview. Including
        # it in a "through" plan rejects the entire plan, even for other items.
        if isinstance(node.state, NoteState) and node.state.model_text_input is not None:
            digest, content, reason = contents[nid]
            binding = node.state.model_text_input
            digest = _digest([digest, binding.provider_name, binding.model_id, binding.binding_id,
                              binding.last_input_hash])
            try:
                current = document.model_input_status(nid) == "current"
            except SceneError:
                current = False
            contents[nid] = (digest, content, reason or ("" if current else
                "Open Graph Runner and preview the saved model connection before reviewing this output."))
        else:
            selected.append(nid)
    if not selected:
        return runnable
    try:
        plan = plan_graph_run(document, selected, scope="through", protected_ids=frozenset(document.nodes))
    except SceneError:
        # A damaged binding must not prevent the scene (including the tools
        # needed to fix it) from being published or accidentally pass review.
        for nid in selected:
            digest, content, reason = contents[nid]
            contents[nid] = (digest, content, reason or "Check the saved inputs in Graph Runner before reviewing.")
        return runnable
    for step in plan:
        nid = step["nodeId"]
        if nid not in contents:
            continue
        digest, content, reason = contents[nid]
        if step["status"] != "current":
            runnable.add(nid)
        contents[nid] = (_digest([digest, step["configHash"], step["inputHash"]]), content,
                         reason or ("The saved computation needs a fresh result. Preview affected steps, then run them before reviewing."
                                    if step["status"] != "current" else ""))
    return runnable


def _review_wire(review: InvestigationReview) -> dict[str, Any]:
    return {
        "reviewedAt": review.reviewed_at, "note": review.note, "fingerprint": review.fingerprint,
        "contentSnapshot": review.content, "contentTruncated": review.truncated,
        "question": review.question, "successCriteria": review.success_criteria, "role": review.role,
        "sourceLabel": review.source_label, "sourceUrl": review.source_url, "sourceExcerpt": review.source_excerpt,
        "inputSnapshots": [{"nodeId": s.node_id, "title": s.title, "fingerprint": s.fingerprint,
                            "contentSnapshot": s.content, "contentTruncated": s.truncated,
                            "sourceLabel": s.source_label, "sourceUrl": s.source_url,
                            "sourceExcerpt": s.source_excerpt} for s in review.inputs],
    }


def investigation_payload(document: SceneDocument) -> dict[str, Any] | None:
    if document.investigation is None:
        return None
    state = document.investigation
    rows, _, runnable = _analysis(document)
    affected = {row["nodeId"] for row in rows if row["reviewStatus"] == "needs_review"}
    return {"question": state.question, "successCriteria": state.success_criteria, "items": rows,
            "links": [{"id": edge.id, "sourceId": edge.source_id, "targetId": edge.target_id,
                       "relation": edge.relation} for edge in state.links],
            "affectedNodeIds": sorted(affected), "runnableNodeIds": sorted(runnable)}


def review_investigation_item(document: SceneDocument, node_id: str, expected_fingerprint: str, note: str = "") -> None:
    state = _state(document)
    item = _item(document, node_id)
    note = _text(note, "Review note", 8_000)
    rows, contents, _ = _analysis(document)
    row = next(row for row in rows if row["nodeId"] == node_id)
    if not isinstance(expected_fingerprint, str) or expected_fingerprint != row["currentFingerprint"]:
        raise SceneError("The investigation changed while you were reviewing. Read the latest inputs, then review again.")
    if row["blockedReasons"]:
        raise SceneError(row["blockedReasons"][0])
    upstream, _cycle = _upstream(state, node_id)
    text = contents[node_id][1]
    remaining = MAX_REVIEW_CHARS - min(len(text), MAX_SNAPSHOT_CHARS) - len(item.source_excerpt)
    snapshots = _capture_inputs(state, upstream, contents, remaining, {nid: document.nodes[nid].title for nid in upstream})
    review = InvestigationReview(datetime.now(timezone.utc).isoformat(), note, row["currentFingerprint"],
                                 text[:MAX_SNAPSHOT_CHARS], contents[node_id][0], snapshots,
                                 len(text) > MAX_SNAPSHOT_CHARS, state.question, state.success_criteria,
                                 item.role, item.source_label, item.source_url, item.source_excerpt)
    updated = replace(item, reviews=(*item.reviews, review)[-MAX_REVIEWS:], latest_review_invalid=False)
    proposed = replace(state, items=tuple(updated if i.node_id == node_id else i for i in state.items))
    from backend.domain.investigation_storage import MAX_CAPTURED_CHARS, captured_chars
    if captured_chars(proposed) > MAX_CAPTURED_CHARS:
        raise SceneError("This investigation's review history is full. Export a report and remove obsolete items before adding a review.")
    document.investigation = proposed


def export_investigation(document: SceneDocument) -> str:
    """Return a portable report; text stays literal and source labels remain claims."""
    state = _state(document)
    rows, contents, _ = _analysis(document)

    def literal(value: str) -> str:
        # A user may paste fenced code or Markdown. Long fences preserve it
        # literally, without letting the pasted text rewrite report sections.
        value = scrub_text(value)
        longest = max((match.end() - match.start() for match in re.finditer(r"`+", value)), default=0)
        fence = "`" * max(3, longest + 1)
        return f"{fence}text\n{value}\n{fence}"

    output = ["# Graphlink investigation", "## Question", literal(state.question), "## Success criteria",
              literal(state.success_criteria or "Not specified"),
              "Review status records a human review against saved inputs. It does not establish factual truth. "
              "Source labels, URLs, and excerpts are user-supplied references, not independently verified citations. "
              "Recognized credentials and private paths are redacted. Check for sensitive information before sharing."]
    for row in rows:
        output.extend([f"## {row['role'].capitalize()}: {row['nodeId']}", literal(row["title"]),
                       f"Status: {row['reviewStatus']}", "### Current saved content", literal(contents[row["nodeId"]][1])])
        if row["sourceLabel"] or row["sourceUrl"] or row["sourceExcerpt"]:
            output.extend(["### Source reference", literal("\n".join([row["sourceLabel"], row["sourceUrl"], row["sourceExcerpt"]]))])
        if row["blockedReasons"]:
            output.extend(["### Review blockers", literal("\n".join(row["blockedReasons"]))])
        for review in row["reviewHistory"]:
            output.extend([f"### Review at {review['reviewedAt']}", f"Fingerprint: {review['fingerprint']}",
                           literal(review["note"]), "Captured finding:" + (" (truncated)" if review["contentTruncated"] else ""),
                           literal(review["contentSnapshot"])])
            if review["question"]:
                output.extend(["Question and criteria at review", literal(review["question"]),
                               literal(review["successCriteria"] or "Not specified"), f"Role at review: {review['role']}"])
            if review["sourceLabel"] or review["sourceUrl"] or review["sourceExcerpt"]:
                output.extend(["Source at review", literal("\n".join([
                    review["sourceLabel"], review["sourceUrl"], review["sourceExcerpt"],
                ]))])
            for captured in review["inputSnapshots"]:
                output.extend([f"Input {captured['nodeId']} — {captured['fingerprint']}", literal(captured["title"]),
                               "Captured input:" + (" (truncated)" if captured["contentTruncated"] else ""),
                               literal(captured["contentSnapshot"]),
                               literal("\n".join([captured["sourceLabel"], captured["sourceUrl"], captured["sourceExcerpt"]]))])
    output.extend(["## Explicit relationships", *[f"- {e.source_id} {e.relation} {e.target_id}" for e in state.links],
                   "All relationship arrows run from an input to the item it informs. Relationships do not execute tools."])
    return "\n\n".join(output) + "\n"
