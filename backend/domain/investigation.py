"""Explicit evidence relationships and human review, independent of execution.

An investigation annotates ordinary canvas nodes. Its edges describe which
inputs a conclusion relies on; they never wire executable ports or run tools.
Immutable state makes edits cheap to snapshot for the existing undo stack.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from backend.domain.model import SceneError
from backend.domain.node_access import model_message_content
from backend.domain.node_states import (
    ArtifactState, ChartState, ChatState, CodeState, CodeSandboxState, FalMediaState,
    HarnessState, ImageState, NoteState, WebResearchState,
)

if TYPE_CHECKING:
    from backend.domain.graph import SceneDocument

ROLES = frozenset({"question", "hypothesis", "assumption", "evidence", "experiment", "claim", "conclusion"})
RELATIONS = frozenset({"supports", "contradicts", "depends_on", "tests"})
MAX_ITEMS = 200
MAX_LINKS = 800
MAX_REVIEWS = 20
MAX_SNAPSHOT_CHARS = 16_000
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


def _text(value: Any, label: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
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


def node_text(document: SceneDocument, node_id: str, *, media_cache: dict | None = None) -> str:
    """The saved, displayed result only; never private transcripts or tool secrets."""
    node = document.nodes.get(node_id)
    if node is None:
        return ""
    cache = media_cache if media_cache is not None else {}
    if isinstance(node.state, ImageState):
        asset = document.image_assets.get(node.state.image_asset_id)
        if asset is None:
            raise SceneError("The image bytes are unavailable.")
        manifest = {"mimeType": asset[1], **_bytes_manifest(asset[0], cache)}
        return node.content + "\n\nSaved image: " + json.dumps(manifest, sort_keys=True)
    if isinstance(node.state, ChatState):
        selected = model_message_content(node)
        if isinstance(selected, str):
            return selected
        return json.dumps(selected, ensure_ascii=False, sort_keys=True,
                          default=lambda value: _bytes_manifest(value, cache), allow_nan=False)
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
        return json.dumps(node.state.chart_data, ensure_ascii=False, sort_keys=True, indent=2)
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
        return "\n\n".join(f"{row.get('role', '')}: {row.get('content', '')}" for row in node.history)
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
    document.investigation = InvestigationState(question, success_criteria)
    if template == "example":
        from backend.domain.investigation_example import build_investigation_example
        build_investigation_example(document)
    elif template == "starter":
        question_id = add_investigation_note(document, "question", "Question", question)
        assumption = add_investigation_note(document, "assumption", "What are we assuming?", "")
        hypothesis = add_investigation_note(document, "hypothesis", "A possible explanation", "")
        evidence = add_investigation_note(document, "evidence", "What evidence do we have?", "")
        experiment = add_investigation_note(document, "experiment", "How could we test this?", "")
        conclusion = add_investigation_note(document, "conclusion", "What can we conclude?", "")
        for source, target, relation in (
            (question_id, hypothesis, "depends_on"), (assumption, hypothesis, "depends_on"),
            (evidence, hypothesis, "supports"), (experiment, hypothesis, "tests"),
            (hypothesis, conclusion, "supports"),
        ):
            add_investigation_link(document, source, target, relation)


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
                         or node.state.model_text_input or node.state.is_system_prompt or node.state.is_summary_note)):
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
    if source_url:
        try:
            parsed = urlsplit(source_url)
            valid_url = parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not (parsed.username or parsed.password)
        except ValueError:
            valid_url = False
        if not valid_url:
            raise SceneError("Use a complete HTTP or HTTPS source URL without credentials.")
    existing = next((item for item in state.items if item.node_id == node_id), None)
    if expected_fingerprint:
        rows, _contents = _analysis(document)
        current = next((row["currentFingerprint"] for row in rows if row["nodeId"] == node_id), None)
        if current != expected_fingerprint:
            raise SceneError("This investigation item changed while you were editing. Your draft is kept; review the latest source details before saving.")
    if existing is None and len(state.items) >= MAX_ITEMS:
        raise SceneError(f"An investigation supports up to {MAX_ITEMS} items. Split this investigation to add more.")
    item = InvestigationItem(node_id, role, existing.key if existing else uuid4().hex, node.title[:300],
                             source_label, source_url, source_excerpt, existing.reviews if existing else ())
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
    if isinstance(node.state, ChatState):
        selected = model_message_content(node)
        if isinstance(selected, list) and any(
            not isinstance(part, dict) or not (
                part.get("type") == "text" and isinstance(part.get("text"), str)
                or part.get("type") == "image_bytes" and isinstance(part.get("data"), (bytes, bytearray))
            ) for part in selected
        ):
            reason = "A message attachment is not stored as tracked bytes. Capture its contents in an evidence note or a saved local image before reviewing."
    try:
        content = node_text(document, item.node_id, media_cache=media_cache)
        # Typed plugins may have structured results not represented by their
        # text projection. Hash the existing adapter's saved output as well.
        output_digest = ""
        if node.kind in {"graph_runner.workflow", "mcp_connect.tool"}:
            from backend.workflow.graph_steps import _output_digest
            output_digest = _output_digest(node)
        elif isinstance(node.state, FalMediaState):
            output_digest = hashlib.sha256(node.state.media_json.encode("utf-8")).hexdigest()
    except (SceneError, ValueError, TypeError):
        return "unavailable", "", "The saved result cannot be read. Open the canvas item and resolve its error."
    fingerprint = _digest([node.kind, content, node.content, output_digest, item.role,
                           item.source_label, item.source_url, item.source_excerpt])
    if not reason and node.pending_request_id:
        reason = "This item is still running. Wait for its result before reviewing."
    elif not reason and not content.strip() and not item.source_excerpt.strip():
        reason = "This item is an empty draft. Add evidence or a finding before reviewing."
    return fingerprint, content, reason


def _analysis(document: SceneDocument) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str, str]]]:
    state = _state(document)
    items = {item.node_id: item for item in state.items}
    # Shared only during this analysis: identical immutable image bytes are
    # hashed once, without retaining large assets after the scene is cleared.
    media_cache: dict[int, tuple[bytes, str]] = {}
    contents = {node_id: _content_state(document, item, media_cache) for node_id, item in items.items()}
    _check_typed_inputs(document, contents)
    rows = []
    for item in state.items:
        upstream, cycle = _upstream(state, item.node_id)
        included = upstream | {item.node_id}
        missing = sorted(nid for nid in included if nid not in document.nodes or nid not in items)
        keys = lambda nid: items[nid].key if nid in items else f"missing:{nid}"
        current = _digest([
            "investigation-v1", state.question, state.success_criteria,
            sorted((keys(nid), contents.get(nid, ("missing", "", ""))[0]) for nid in included),
            sorted((keys(edge.source_id), keys(edge.target_id), edge.relation)
                   for edge in state.links if edge.target_id in included and edge.source_id in included),
        ])
        latest = item.reviews[-1] if item.reviews else None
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
        status = "unreviewed" if latest is None else "current" if latest.fingerprint == current and not blocked else "needs_review"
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
    return rows, contents


def _check_typed_inputs(document: SceneDocument, contents: dict[str, tuple[str, str, str]]) -> None:
    """A human review cannot bless a saved computation with stale operands.

    Protect every step during planning: a non-current prerequisite blocks,
    and no deterministic projection, model, science calculation, or tool runs.
    Semantic relations still never create executable bindings.
    """
    from backend.domain.graph_runner import is_bound_node, plan_graph_run

    selected = [nid for nid in contents if nid in document.nodes and is_bound_node(document.nodes[nid])]
    if not selected:
        return
    plan = plan_graph_run(document, selected, scope="through", protected_ids=frozenset(document.nodes))
    for step in plan:
        nid = step["nodeId"]
        if nid not in contents:
            continue
        digest, content, reason = contents[nid]
        contents[nid] = (_digest([digest, step["configHash"], step["inputHash"]]), content,
                         reason or ("The saved computation needs a fresh result. Preview affected steps, then run them before reviewing."
                                    if step["status"] != "current" else ""))
    # Legacy note-model bindings use their dedicated model preview and do not
    # appear in the ordinary graph planner's step list.
    for nid in selected:
        node = document.nodes[nid]
        if isinstance(node.state, NoteState) and node.state.model_text_input is not None:
            digest, content, reason = contents[nid]
            binding = node.state.model_text_input
            digest = _digest([digest, binding.provider_name, binding.model_id, binding.binding_id,
                              binding.last_input_hash])
            try:
                current = document.model_input_status(nid) == "current"
            except SceneError:
                current = False
            contents[nid] = (digest, content, reason or ("The saved model output needs a fresh result before review."
                                                        if not current else ""))


def _review_wire(review: InvestigationReview) -> dict[str, Any]:
    return {
        "reviewedAt": review.reviewed_at, "note": review.note, "fingerprint": review.fingerprint,
        "contentSnapshot": review.content, "contentTruncated": review.truncated,
        "inputSnapshots": [{"nodeId": s.node_id, "title": s.title, "fingerprint": s.fingerprint,
                            "contentSnapshot": s.content, "contentTruncated": s.truncated,
                            "sourceLabel": s.source_label, "sourceUrl": s.source_url,
                            "sourceExcerpt": s.source_excerpt} for s in review.inputs],
    }


def investigation_payload(document: SceneDocument) -> dict[str, Any] | None:
    if document.investigation is None:
        return None
    state = document.investigation
    rows, _contents = _analysis(document)
    affected = {row["nodeId"] for row in rows if row["reviewStatus"] == "needs_review"}
    changed = {nid for row in rows for nid in row["changedNodeIds"]} | affected
    runnable = set()
    if changed:
        from backend.domain.graph_runner import bound_dependents, is_bound_node
        runnable.update(bound_dependents(document, changed))
        runnable.update(nid for nid in changed if nid in document.nodes and is_bound_node(document.nodes[nid]))
    return {"question": state.question, "successCriteria": state.success_criteria, "items": rows,
            "links": [{"id": edge.id, "sourceId": edge.source_id, "targetId": edge.target_id,
                       "relation": edge.relation} for edge in state.links],
            "affectedNodeIds": sorted(affected), "runnableNodeIds": sorted(runnable)}


def review_investigation_item(document: SceneDocument, node_id: str, expected_fingerprint: str, note: str = "") -> None:
    state = _state(document)
    item = _item(document, node_id)
    note = _text(note, "Review note", 8_000)
    rows, contents = _analysis(document)
    row = next(row for row in rows if row["nodeId"] == node_id)
    if not isinstance(expected_fingerprint, str) or expected_fingerprint != row["currentFingerprint"]:
        raise SceneError("The investigation changed while you were reviewing. Read the latest inputs, then review again.")
    if row["blockedReasons"]:
        raise SceneError(row["blockedReasons"][0])
    upstream, _cycle = _upstream(state, node_id)
    text = contents[node_id][1]
    remaining = 64_000 - min(len(text), MAX_SNAPSHOT_CHARS)
    snapshots = []
    for i in state.items:
        if i.node_id not in upstream:
            continue
        captured = contents[i.node_id][1][:min(MAX_SNAPSHOT_CHARS, remaining)]
        remaining -= len(captured)
        excerpt = i.source_excerpt[:remaining]
        remaining -= len(excerpt)
        snapshots.append(InputSnapshot(i.node_id, i.key, document.nodes[i.node_id].title,
                                       contents[i.node_id][0], captured,
                                       len(captured) < len(contents[i.node_id][1]) or len(excerpt) < len(i.source_excerpt),
                                       i.source_label, i.source_url, excerpt))
    review = InvestigationReview(datetime.now(timezone.utc).isoformat(), note, row["currentFingerprint"],
                                 text[:MAX_SNAPSHOT_CHARS], contents[node_id][0], tuple(snapshots),
                                 len(text) > MAX_SNAPSHOT_CHARS)
    updated = replace(item, reviews=(*item.reviews, review)[-MAX_REVIEWS:])
    proposed = replace(state, items=tuple(updated if i.node_id == node_id else i for i in state.items))
    from backend.domain.investigation_storage import MAX_CAPTURED_CHARS, captured_chars
    if captured_chars(proposed) > MAX_CAPTURED_CHARS:
        raise SceneError("This investigation's review history is full. Export a report and remove obsolete items before adding a review.")
    document.investigation = proposed


def export_investigation(document: SceneDocument) -> str:
    """Return a portable report; text stays literal and source labels remain claims."""
    state = _state(document)
    rows, contents = _analysis(document)

    def literal(value: str) -> str:
        # A user may paste fenced code or Markdown. Long fences preserve it
        # literally, without letting the pasted text rewrite report sections.
        fence = "`" * max(3, max((len(run) for run in value.split() if set(run) == {"`"}), default=0) + 1)
        while fence in value:
            fence += "`"
        return f"{fence}text\n{value}\n{fence}"

    output = ["# Graphlink investigation", "## Question", literal(state.question), "## Success criteria",
              literal(state.success_criteria or "Not specified"),
              "Review status records a human review against saved inputs. It does not establish factual truth. "
              "Source labels, URLs, and excerpts are user-supplied references, not independently verified citations."]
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
            for captured in review["inputSnapshots"]:
                output.extend([f"Input {captured['nodeId']} — {captured['fingerprint']}", literal(captured["title"]),
                               "Captured input:" + (" (truncated)" if captured["contentTruncated"] else ""),
                               literal(captured["contentSnapshot"]),
                               literal("\n".join([captured["sourceLabel"], captured["sourceUrl"], captured["sourceExcerpt"]]))])
    output.extend(["## Explicit relationships", *[f"- {e.source_id} {e.relation} {e.target_id}" for e in state.links],
                   "All relationship arrows run from an input to the item it informs. Relationships do not execute tools."])
    return "\n\n".join(output) + "\n"
