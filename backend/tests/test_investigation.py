"""The investigation's semantic currentness is persistent, scoped, and explicit."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import replace

import pytest

import backend.agents  # noqa: F401 - preserve the application's canvas import order
from backend.api.intents_investigation import register_investigation_intents
from backend.domain.graph import SceneDocument
from backend.domain.investigation import (
    MAX_ITEMS, MAX_REVIEWS, MAX_SNAPSHOT_CHARS, InvestigationLink,
    add_investigation_link, add_investigation_note, export_investigation,
    investigation_payload, remove_investigation_item, remove_investigation_link,
    review_investigation_item, set_investigation_item, start_investigation, question_note_ids,
)
from backend.domain.investigation_storage import restore_investigation, save_investigation
from backend.domain.model import SceneError
from backend.domain.typed_dependencies import dependencies
from backend.events import IntentValidationError, SessionBus
from backend.session_load import restore_chat_into_document
from backend.session_save import build_chat_data


def row(document, node_id):
    return next(item for item in investigation_payload(document)["items"] if item["nodeId"] == node_id)


def review(document, node_id, note="Read the linked inputs"):
    review_investigation_item(document, node_id, row(document, node_id)["currentFingerprint"], note)


def investigation():
    document = SceneDocument()
    start_investigation(document, "What explains the failed request?", "Use observable evidence")
    source = add_investigation_note(document, "assumption", "Expected concurrency", "5 concurrent users")
    evidence = add_investigation_note(document, "evidence", "Load-test result", "The service returned 200 OK")
    conclusion = add_investigation_note(document, "conclusion", "Finding", "The tested load was handled")
    add_investigation_link(document, source, evidence, "depends_on")
    add_investigation_link(document, evidence, conclusion, "supports")
    return document, source, evidence, conclusion


def reopen(document):
    saved = build_chat_data(document)
    reopened = SceneDocument()
    restore_chat_into_document(reopened, {"data": saved}, saved["notes_data"], saved["pins_data"])
    return reopened


def test_shared_encodings_preserve_v1_fingerprints_across_branches_and_reload():
    import hashlib
    import json

    from backend.domain.investigation import _content_state, _upstream

    document, source, evidence, conclusion = investigation()
    document.investigation = replace(document.investigation, question='Cost of "A" vs B? 🌍', success_criteria="界\nβ")
    other = add_investigation_note(document, "claim", "Second claim", "A separate use of the same source")
    add_investigation_link(document, source, other, "contradicts")
    add_investigation_link(document, source, conclusion, "tests")
    add_investigation_link(document, evidence, conclusion, "depends_on")
    review(document, other)
    review(document, conclusion)
    for graph in [document, reopen(document)]:
        state = graph.investigation
        keys = {item.node_id: item.key for item in state.items}
        for current in investigation_payload(graph)["items"]:
            node_id = current["nodeId"]
            included = _upstream(state, node_id)[0] | {node_id}
            expected = [
                "investigation-v1", state.question, state.success_criteria,
                sorted((i.key, _content_state(graph, i, {})[0]) for i in state.items if i.node_id in included),
                sorted((keys[e.source_id], keys[e.target_id], e.relation) for e in state.links if e.target_id in included),
            ]
            original = json.dumps(expected, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
            assert current["currentFingerprint"] == hashlib.sha256(original).hexdigest()
            assert current["reviewStatus"] != "needs_review"


def test_semantic_changes_only_affect_reviewed_dependents_and_never_execute():
    document, source, evidence, conclusion = investigation()
    independent = add_investigation_note(document, "conclusion", "Independent finding", "No dependence on load")
    review(document, conclusion)
    review(document, independent)
    original = document.nodes[conclusion].content
    assert row(document, source)["reviewStatus"] == "unreviewed"
    assert row(document, conclusion)["reviewStatus"] == "current"
    assert not document.edges and not document.graph_runs
    assert all(not dependencies(document, node) for node in document.nodes.values())

    document.nodes[source].x += 100
    document.nodes[source].title = "Renamed only"
    document.nodes[source].color = "#000000"
    assert row(document, conclusion)["reviewStatus"] == "current"
    document.set_note_content(source, "500 concurrent users")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert row(document, conclusion)["changedNodeIds"] == [source]
    assert row(document, independent)["reviewStatus"] == "current"
    assert document.nodes[conclusion].content == original
    assert row(document, conclusion)["reviewHistory"][0]["inputSnapshots"][0]["contentSnapshot"] == "5 concurrent users"
    assert investigation_payload(document)["affectedNodeIds"] == [conclusion]
    assert investigation_payload(document)["runnableNodeIds"] == []

    document.set_note_content(source, "5 concurrent users")
    assert row(document, conclusion)["reviewStatus"] == "current"
    set_investigation_item(document, evidence, "evidence", "Test A", "https://example.com/report", "200 OK")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert row(document, conclusion)["changedNodeIds"] == [evidence]


def test_long_note_reuse_still_detects_edits_after_the_preview_and_live_inputs(monkeypatch):
    from backend.domain import investigation as domain

    document, source, evidence, conclusion = investigation()
    long_text = "x" * 64_000
    document.set_note_content(source, long_text)
    document.bind_note_text_input(source, evidence)
    document.run_note_text_input(evidence)
    review(document, conclusion)
    read = domain._content_state
    reads = []

    def count(*args):
        reads.append(args[1].node_id)
        return read(*args)

    monkeypatch.setattr(domain, "_content_state", count)
    assert row(document, conclusion)["reviewStatus"] == "current"
    assert reads == [conclusion]
    document.set_note_content(source, long_text[:-1] + "y")
    assert row(document, evidence)["blockedReasons"]
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    document.set_note_content(source, long_text)
    assert row(document, conclusion)["reviewStatus"] == "current"
    document.nodes[source].pending_request_id = "busy"
    with pytest.raises(SceneError, match="still running"):
        review(document, conclusion)
    document.nodes[source].pending_request_id = None
    set_investigation_item(document, source, "evidence", "New attribution")
    assert row(document, conclusion)["changedNodeIds"] == [source]
    remove_investigation_item(document, source)
    investigation_payload(document)
    assert list(document._investigation_note_cache) == [evidence]
    document.clear_for_load()
    assert not document._investigation_note_cache


def test_review_requires_current_fingerprint_and_blocks_missing_empty_or_live_inputs():
    document, source, _evidence, conclusion = investigation()
    old = row(document, conclusion)["currentFingerprint"]
    document.set_note_content(source, "Changed")
    with pytest.raises(SceneError, match="changed while"):
        review_investigation_item(document, conclusion, old)
    assert not row(document, conclusion)["reviewHistory"]
    document.set_note_content(source, "")
    with pytest.raises(SceneError, match="empty draft"):
        review(document, conclusion)
    document.set_note_content(source, "Recovered")
    document.nodes[source].pending_request_id = "running"
    with pytest.raises(SceneError, match="still running"):
        review(document, conclusion)
    document.nodes[source].pending_request_id = None
    review(document, conclusion)
    document.remove_nodes([source])
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert row(document, conclusion)["missingNodeIds"] == [source]
    with pytest.raises(SceneError, match="missing"):
        review(document, conclusion)


def test_review_roundtrip_remaps_every_reference_and_preserves_missing_tombstone():
    document = SceneDocument()
    document.remove_nodes([document.add_note(0, 0).id])
    start_investigation(document, "Can we trust this result?", "Check the source")
    source = add_investigation_note(document, "evidence", "Specific source", "Source text")
    conclusion = add_investigation_note(document, "conclusion", "Specific finding", "Finding text")
    add_investigation_link(document, source, conclusion, "supports")
    review(document, conclusion)
    original_fingerprint = row(document, conclusion)["currentFingerprint"]
    restored = reopen(document)
    restored_source = next(item.node_id for item in restored.investigation.items if item.role == "evidence")
    restored_conclusion = next(item.node_id for item in restored.investigation.items if item.role == "conclusion")
    assert restored_source != source
    assert row(restored, restored_conclusion)["currentFingerprint"] == original_fingerprint
    assert row(restored, restored_conclusion)["reviewStatus"] == "current"
    assert row(restored, restored_conclusion)["reviewHistory"][0]["inputSnapshots"][0]["nodeId"] == restored_source
    assert restored.nodes[restored_source].title == "Specific source"
    assert restored.nodes[restored_conclusion].title == "Specific finding"

    document.remove_nodes([source])
    missing_reopened = reopen(document)
    restored_conclusion = next(item.node_id for item in missing_reopened.investigation.items if item.role == "conclusion")
    status = row(missing_reopened, restored_conclusion)
    assert status["reviewStatus"] == "needs_review"
    assert len(status["missingNodeIds"]) == 1
    assert status["missingNodeIds"][0].startswith("missing:")
    assert status["missingNodeIds"][0] not in missing_reopened.nodes
    again = reopen(missing_reopened)
    restored_conclusion = next(item.node_id for item in again.investigation.items if item.role == "conclusion")
    assert row(again, restored_conclusion)["missingNodeIds"] == status["missingNodeIds"]
    assert row(again, restored_conclusion)["reviewStatus"] == "needs_review"
    again.clear_for_load()
    assert investigation_payload(again) is None


def test_relationship_edits_question_and_criteria_change_review_without_mutating_answers():
    document, source, evidence, conclusion = investigation()
    review(document, conclusion)
    link = add_investigation_link(document, source, conclusion, "contradicts")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    review(document, conclusion, "Considered the contradictory input")
    remove_investigation_link(document, link)
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    review(document, conclusion)
    start_investigation(document, "A different question", "Use observable evidence")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    review(document, conclusion)
    start_investigation(document, "A different question", "Different success criteria")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    review(document, conclusion)
    remove_investigation_item(document, evidence)
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert evidence in row(document, conclusion)["changedNodeIds"]
    assert evidence in document.nodes  # Removing an annotation never deletes the work.


def test_cycle_validation_and_corrupt_saved_cycle_fail_closed():
    document, source, _evidence, conclusion = investigation()
    duplicate = document.investigation.links[0]
    assert add_investigation_link(document, duplicate.source_id, duplicate.target_id, duplicate.relation) == duplicate.id
    with pytest.raises(SceneError, match="circular"):
        add_investigation_link(document, conclusion, source, "supports")
    with pytest.raises(SceneError, match="circular"):
        add_investigation_link(document, source, source, "tests")
    document.investigation = replace(document.investigation, links=(*document.investigation.links,
        InvestigationLink("a" * 32, conclusion, source, "supports")))
    assert any("circular" in reason for reason in row(document, conclusion)["blockedReasons"])
    with pytest.raises(SceneError, match="circular"):
        review(document, conclusion)
    restored = reopen(document)
    assert all(any("circular" in reason for reason in item["blockedReasons"])
               for item in investigation_payload(restored)["items"])


def test_review_undo_redo_and_composite_restore_annotations_and_nodes_together():
    document = SceneDocument()
    document.record_command("startInvestigation", "user", lambda: start_investigation(document, "Why?", "", "starter"))
    assert len(document.nodes) == len(document.investigation.items) == 6
    assert all(item["reviewStatus"] == "unreviewed" for item in investigation_payload(document)["items"])
    original = document.investigation
    ids = set(document.nodes)
    document.undo()
    assert not document.nodes and document.investigation is None
    document.redo()
    assert set(document.nodes) == ids and document.investigation == original
    with pytest.raises(SceneError, match="new investigation"):
        start_investigation(document, "Replace?", "", "starter")
    assert document.investigation == original

    with document.composite("investigationEdit", "user"):
        document.record_command("startInvestigation", "user", lambda: start_investigation(document, "Revised?", "Revised"),
                                node_ids=question_note_ids(document))
        document.record_command("addInvestigationNote", "user", lambda: add_investigation_note(document, "evidence", "New", "Measured"))
    document.undo()
    assert document.investigation == original and set(document.nodes) == ids
    question = next(i.node_id for i in document.investigation.items if i.role == "question")
    assert document.nodes[question].content == "Why?"
    document.redo()
    assert document.investigation.question == "Revised?" and len(document.nodes) == 7
    assert document.nodes[question].content == "Revised?"


def test_deleted_evidence_undo_restores_review_freshness():
    document, source, _evidence, conclusion = investigation()
    review(document, conclusion)
    document.record_command("removeNodes", "user", lambda: document.remove_nodes([source]), node_ids=[source])
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    document.undo()
    assert row(document, conclusion)["reviewStatus"] == "current"
    document.redo()
    assert row(document, conclusion)["reviewStatus"] == "needs_review"


def test_export_retains_exact_findings_inputs_and_source_references():
    document, source, evidence, conclusion = investigation()
    set_investigation_item(document, evidence, "evidence", "Test report", "https://example.com/report", "source excerpt")
    document.set_note_content(source, "literal\n```\n# Untrusted heading\n````\n")
    review(document, conclusion, "Verified the reported measurement myself")
    document.set_note_content(source, "replacement")
    report = export_investigation(document)
    for expected in ("Graphlink investigation", "needs_review", "The tested load was handled", "# Untrusted heading",
                     "https://example.com/report", "source excerpt", "Verified the reported measurement myself",
                     "does not establish factual truth", "not independently verified citations"):
        assert expected in report
    assert "replacement" in report
    assert not document.graph_runs


def test_history_is_bounded_and_truncated_snapshots_do_not_weaken_fingerprints():
    document, source, _evidence, conclusion = investigation()
    document.set_note_content(source, "x" * (MAX_SNAPSHOT_CHARS + 10))
    review(document, conclusion)
    snapshot = row(document, conclusion)["reviewHistory"][0]["inputSnapshots"][0]
    assert snapshot["contentTruncated"] and len(snapshot["contentSnapshot"]) == MAX_SNAPSHOT_CHARS
    document.set_note_content(source, "x" * (MAX_SNAPSHOT_CHARS + 9) + "y")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    for index in range(MAX_REVIEWS + 2):
        review(document, conclusion, f"Review {index}")
    history = row(document, conclusion)["reviewHistory"]
    assert len(history) == MAX_REVIEWS
    assert history[0]["note"] == f"Review {MAX_REVIEWS + 1}"


def test_malformed_metadata_never_creates_review_and_legacy_files_stay_compatible():
    document, _source, _evidence, conclusion = investigation()
    review(document, conclusion)
    raw = save_investigation(document.investigation)
    ids = {nid: nid for nid in document.nodes}
    for invalid in (None, [], {}, {**raw, "schema_version": True}, {**raw, "schema_version": 42},
                    {**raw, "items": [{}]}, {**raw, "items": raw["items"] * MAX_ITEMS}):
        assert restore_investigation(invalid, ids) is None
    corrupted = copy.deepcopy(raw)
    corrupted["items"][-1]["reviews"][0]["fingerprint"] = "not a digest"
    restored = restore_investigation(corrupted, ids)
    assert restored is not None and not restored.items[-1].reviews
    document.investigation = restored
    assert row(document, conclusion)["reviewStatus"] == "unreviewed"
    old_save = build_chat_data(document)
    old_save.pop("investigation")
    old = SceneDocument()
    restore_chat_into_document(old, {"data": old_save}, old_save["notes_data"], [])
    assert old.investigation is None and len(old.nodes) == 3


@pytest.mark.parametrize("kwargs", [
    {"role": "truth"}, {"source_url": "javascript:alert(1)"},
    {"source_url": "https://name:secret@example.com/report"},
    {"source_excerpt": "x" * (MAX_SNAPSHOT_CHARS + 1)}, {"source_label": "\x00"},
])
def test_invalid_role_and_source_inputs_are_atomic(kwargs):
    document, source, _evidence, _conclusion = investigation()
    before = document.investigation
    with pytest.raises(SceneError):
        set_investigation_item(document, source, **{"role": "evidence", **kwargs})
    assert document.investigation is before


def test_intent_schemas_registration_undo_and_read_only_export():
    async def scenario():
        document = SceneDocument()
        bus = SessionBus("investigation")
        bus.register_topic("scene", document.scene_payload)
        register_investigation_intents(bus, document)

        async def send(name, *args):
            return await bus.dispatch_intent("scene", name, list(args))

        assert await send("getInvestigation") is None
        with pytest.raises(IntentValidationError):
            await send("startInvestigation", 7, "")
        await send("startInvestigation", "Why?", "Observe")
        first = await send("addInvestigationNote", "evidence", "Source", "Observed value")
        second = await send("addInvestigationNote", "conclusion", "Finding", "Bounded answer")
        await send("setInvestigationItem", first, "evidence", "Source A", "https://example.com", "Excerpt",
                   row(document, first)["currentFingerprint"])
        link = await send("addInvestigationLink", first, second, "supports")
        before_count = len(document.command_log)
        with pytest.raises(IntentValidationError, match="changed while"):
            await send("reviewInvestigationItem", second, "old fingerprint")
        assert len(document.command_log) == before_count
        await send("reviewInvestigationItem", second, row(document, second)["currentFingerprint"], "Read it")
        assert row(document, second)["reviewStatus"] == "current"
        document.undo()
        assert row(document, second)["reviewStatus"] == "unreviewed"
        document.redo()
        assert row(document, second)["reviewStatus"] == "current"
        count = len(document.command_log)
        assert "Bounded answer" in await send("exportInvestigation")
        assert len(document.command_log) == count
        await send("removeInvestigationLink", link)
        assert row(document, second)["reviewStatus"] == "needs_review"
        await send("removeInvestigationItem", first)
        assert first in document.nodes

    asyncio.run(scenario())


def test_sqlite_save_clear_load_preserves_annotations_and_review(tmp_path):
    from backend.chat_library import load_chat_row, load_notes_rows, load_pins_rows, save_chat_atomically_row

    document, source, _evidence, conclusion = investigation()
    document.nodes[source].title = "The renamed source title"
    review(document, conclusion)
    saved = build_chat_data(document)
    notes, pins = saved.pop("notes_data"), saved.pop("pins_data")
    path = tmp_path / "investigation.db"
    graph_id, _updated = save_chat_atomically_row(path, None, "Investigation", saved, notes, pins)
    document.clear_for_load()
    assert not document.nodes and document.investigation is None
    restore_chat_into_document(document, load_chat_row(path, graph_id),
                               load_notes_rows(path, graph_id), load_pins_rows(path, graph_id))
    restored = next(item.node_id for item in document.investigation.items if item.role == "conclusion")
    restored_source = next(item.node_id for item in document.investigation.items if item.role == "assumption")
    assert row(document, restored)["reviewStatus"] == "current"
    assert document.nodes[restored_source].title == "The renamed source title"
    document.set_note_content(restored_source, "A new assumption")
    assert row(document, restored)["reviewStatus"] == "needs_review"


def test_capture_budget_marks_truncation_and_retained_budget_rejects_atomically(monkeypatch):
    import backend.domain.investigation_storage as storage

    document, _source, _evidence, conclusion = investigation()
    for index in range(8):
        source = add_investigation_note(document, "evidence", f"Long source {index}", "x" * 12_000)
        set_investigation_item(document, source, "evidence", source_excerpt="e" * 5_000)
        add_investigation_link(document, source, conclusion, "supports")
    review(document, conclusion)
    receipt = row(document, conclusion)["reviewHistory"][0]
    assert sum(len(s["contentSnapshot"]) + len(s["sourceExcerpt"]) for s in receipt["inputSnapshots"]) + len(receipt["contentSnapshot"]) <= 64_000
    assert any(s["contentTruncated"] for s in receipt["inputSnapshots"])
    before = document.investigation
    monkeypatch.setattr(storage, "MAX_CAPTURED_CHARS", 1)
    with pytest.raises(SceneError, match="history is full"):
        review(document, conclusion)
    assert document.investigation is before
    restored = restore_investigation(save_investigation(before), {nid: nid for nid in document.nodes})
    assert restored is not None and all(not item.reviews for item in restored.items)


def test_nonsemantic_typed_inputs_must_be_current_before_review():
    document, source, evidence, conclusion = investigation()
    # The executable source is intentionally outside the semantic graph.
    external = document.add_note(0, 0)
    document.set_note_content(external.id, "First computation operand")
    document.bind_note_text_input(external.id, evidence)
    document.run_note_text_input(evidence)
    review(document, conclusion)
    previous = document.nodes[evidence].content
    document.set_note_content(external.id, "Changed computation operand")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert any("fresh result" in detail for detail in row(document, conclusion)["blockedReasons"])
    with pytest.raises(SceneError, match="fresh result"):
        review(document, conclusion)
    assert document.nodes[evidence].content == previous  # Reading and reviewing never execute a step.
    assert investigation_payload(document)["runnableNodeIds"] == [evidence]
    document.run_note_text_input(evidence)
    assert not row(document, conclusion)["blockedReasons"]
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    review(document, conclusion)
    assert row(document, conclusion)["reviewStatus"] == "current"


def test_metadata_fence_rejects_stale_editor_without_losing_new_source():
    document, _source, evidence, _conclusion = investigation()
    original = row(document, evidence)["currentFingerprint"]
    set_investigation_item(document, evidence, "evidence", "Newer source", "https://example.com/new", "Newer excerpt")
    before = document.investigation
    with pytest.raises(SceneError, match="changed while you were editing"):
        set_investigation_item(document, evidence, "claim", "Older edit", "", "", original)
    assert document.investigation is before
    current = row(document, evidence)["currentFingerprint"]
    set_investigation_item(document, evidence, "evidence", "Reviewed source", "https://example.com/new", "Newer excerpt", current)
    assert row(document, evidence)["sourceLabel"] == "Reviewed source"


def test_question_edit_syncs_root_note_atomically_but_preserves_subquestions():
    async def scenario():
        document = SceneDocument()
        bus = SessionBus("question-sync")
        bus.register_topic("scene", document.scene_payload)
        register_investigation_intents(bus, document)
        await bus.dispatch_intent("scene", "startInvestigation", ["Original question?", "Observe", "starter"])
        root = next(i.node_id for i in document.investigation.items if i.role == "question")
        sub = add_investigation_note(document, "question", "Subquestion", "A specific subquestion?")
        await bus.dispatch_intent("scene", "startInvestigation", ["Revised question?", "Observe"])
        assert document.nodes[root].content == document.investigation.question == "Revised question?"
        assert document.nodes[sub].content == "A specific subquestion?"
        document.undo()
        assert document.nodes[root].content == document.investigation.question == "Original question?"
        document.redo()
        assert document.nodes[root].content == document.investigation.question == "Revised question?"

    asyncio.run(scenario())


def test_undo_run_stops_at_intervening_user_review_and_preserves_its_state():
    """Undo build only reverses a contiguous suffix, never skips user edits."""
    document = SceneDocument()
    start_investigation(document, "Which findings survive?", "Preserve human review")
    existing = document.add_note(0, 0)
    document.set_note_content(existing.id, "Independent observation")
    first, _ = document.record_command(
        "addInvestigationNote", "agent",
        lambda: add_investigation_note(document, "hypothesis", "Agent A", "First proposal"),
        run_id="investigation-run",
    )
    document.record_command(
        "setInvestigationItem", "user",
        lambda: set_investigation_item(document, existing.id, "evidence", "Human observation"),
    )
    document.record_command(
        "reviewInvestigationItem", "user", lambda: review(document, existing.id, "Reviewed by the user"),
    )
    human_review = row(document, existing.id)["reviewHistory"]
    last, _ = document.record_command(
        "addInvestigationNote", "agent",
        lambda: add_investigation_note(document, "hypothesis", "Agent C", "Later proposal"),
        run_id="investigation-run",
    )

    assert document.undo_run("investigation-run") == 1
    assert last not in document.nodes and first in document.nodes and existing.id in document.nodes
    assert {item.node_id for item in document.investigation.items} == {first, existing.id}
    assert row(document, existing.id)["reviewStatus"] == "current"
    assert row(document, existing.id)["reviewHistory"] == human_review
    assert document.undo_run("investigation-run") == 0  # User review is the explicit boundary.
    document.redo()
    assert last in document.nodes and first in document.nodes
    assert row(document, existing.id)["reviewHistory"] == human_review


def test_image_review_hashes_saved_bytes_and_rejects_missing_asset_even_with_excerpt():
    from backend.domain.model import SceneNode
    from backend.domain.node_states import ImageState

    document, _source, _evidence, conclusion = investigation()
    picture = SceneNode(id="image-source", x=0, y=0, title="Screenshot", kind="image",
                        content="Screenshot of the error", state=ImageState(image_asset_id="asset"))
    document.nodes[picture.id] = picture
    document.image_assets["asset"] = (b"first image bytes", "image/png")
    set_investigation_item(document, picture.id, "evidence", source_excerpt="Observed error")
    add_investigation_link(document, picture.id, conclusion, "supports")
    review(document, conclusion)
    captured = next(source for source in row(document, conclusion)["reviewHistory"][0]["inputSnapshots"]
                    if source["nodeId"] == picture.id)
    assert "bytesSha256" in captured["contentSnapshot"]
    assert "first image bytes" not in export_investigation(document)
    document.image_assets["asset"] = (b"different image bytes", "image/png")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert picture.id in row(document, conclusion)["changedNodeIds"]
    review(document, conclusion)
    document.image_assets.pop("asset")
    assert any("image bytes are unavailable" in reason for reason in row(document, conclusion)["blockedReasons"])
    with pytest.raises(SceneError, match="image bytes are unavailable"):
        review(document, conclusion)
    assert "image bytes are unavailable" in export_investigation(document)


def test_chat_review_tracks_selected_code_and_attachment_bytes_not_only_bubble_text():
    document, _source, _evidence, conclusion = investigation()
    message = document.add_chat_node(0, 0, "See the attached measurement", False)
    message.state.model_content = "See the measurement: ```python\nvalue = 1\n```"
    set_investigation_item(document, message.id, "evidence")
    add_investigation_link(document, message.id, conclusion, "supports")
    review(document, conclusion)
    message.state.model_content = "See the measurement: ```python\nvalue = 2\n```"
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    message.state.content_parts = [{"type": "text", "text": "Actual measurement"},
                                   {"type": "image_bytes", "data": b"first chart"}]
    review(document, conclusion)
    message.state.content_parts[1]["data"] = b"new chart"
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert message.id in row(document, conclusion)["changedNodeIds"]
    message.state.content_parts = [{"type": "audio_file", "path": "/not-read-by-investigation.wav"}]
    with pytest.raises(SceneError, match="not stored as tracked bytes"):
        review(document, conclusion)


def test_opaque_and_fal_results_cannot_be_blessed_by_a_source_excerpt():
    from backend.domain.model import SceneNode
    from backend.domain.node_states import FalMediaState, PersistedPluginState

    document, _source, _evidence, _conclusion = investigation()
    for node_id, kind, state in (
        ("fal", "fal_media.studio", FalMediaState(media_json='{"history": []}')),
        ("opaque", "opaque.result", PersistedPluginState(data={"private": "not-exported"})),
    ):
        document.nodes[node_id] = SceneNode(id=node_id, x=0, y=0, title="Opaque result", kind=kind,
                                            content="A prompt is not its output", state=state)
        set_investigation_item(document, node_id, "evidence", source_excerpt="Supplied excerpt")
        with pytest.raises(SceneError, match="not tracked for review"):
            review(document, node_id)
        assert row(document, node_id)["reviewStatus"] == "unreviewed"
    assert "not-exported" not in export_investigation(document)


def test_html_remains_tracked_and_code_sandbox_tracks_actual_output():
    from backend.domain.model import SceneNode
    from backend.domain.node_states import CodeSandboxState, HtmlState

    document, _source, _evidence, _conclusion = investigation()
    html = SceneNode(id="html", x=0, y=0, title="HTML", kind="html", content="<p>Result</p>", state=HtmlState())
    document.nodes[html.id] = html
    set_investigation_item(document, html.id, "evidence")
    review(document, html.id)
    html.state.html_splitter_state = 0.8
    assert row(document, html.id)["reviewStatus"] == "current"
    html.content = "<p>Changed result</p>"
    assert row(document, html.id)["reviewStatus"] == "needs_review"
    code = SceneNode(id="sandbox", x=0, y=0, title="Execution", kind="code_sandbox",
                     state=CodeSandboxState(code_sandbox_code="print(1)", code_sandbox_output="1"))
    document.nodes[code.id] = code
    set_investigation_item(document, code.id, "experiment")
    review(document, code.id)
    code.state.code_sandbox_output = "Different measurement"
    assert row(document, code.id)["reviewStatus"] == "needs_review"


@pytest.mark.parametrize("url", [
    "https://example.com:99999/", "https://@example.com", "https://example.com:bad/",
    "https://bad host.example.com", "https://example.com\\@private.example.com",
    "https://exa\nmple.com/", "https://example.com/%20\ud800",
])
def test_reject_ambiguous_source_urls_before_edit_or_save(url):
    document, source, _, _ = investigation()
    before = document.investigation
    with pytest.raises(SceneError):
        set_investigation_item(document, source, "evidence", source_url=url)
    assert document.investigation is before


def test_legacy_model_note_never_breaks_publication_or_leaks_into_ordinary_preview():
    from backend.domain.nodes_content import _text_digest
    from graphlink_task_config import LOCAL_PROVIDER_OLLAMA

    document, source, evidence, conclusion = investigation()
    document.bind_note_model_input(source, evidence, LOCAL_PROVIDER_OLLAMA, "qwen3:8b")
    separate = add_investigation_note(document, "experiment", "Projection", "")
    document.bind_note_text_input(source, separate)
    state = document.scene_payload()["investigation"]
    assert state["runnableNodeIds"] == [separate] and not state["affectedNodeIds"]
    with pytest.raises(SceneError, match="saved model connection"):
        review(document, conclusion)
    binding = document.nodes[evidence].state.model_text_input
    binding.last_input_hash = _text_digest(document.nodes[source].content)
    binding.last_output_hash = _text_digest(document.nodes[evidence].content)
    review(document, conclusion)
    document.run_note_text_input(separate)
    assert not investigation_payload(document)["runnableNodeIds"]
    document.set_note_content(source, "Different prompt")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert investigation_payload(document)["runnableNodeIds"] == [separate]
    assert not document.graph_runs


def test_preview_includes_only_stale_investigation_outputs_and_their_prerequisites():
    from backend.domain.graph_runner import plan_graph_run

    document, source, evidence, conclusion = investigation()
    outside = document.add_note(0, 0)
    unrelated = document.add_note(0, 0)
    document.bind_note_text_input(source, outside.id)
    document.bind_note_text_input(outside.id, evidence)
    document.bind_note_text_input(evidence, unrelated.id)
    document.set_note_content(outside.id, "Last saved value")
    before = investigation_payload(document)
    assert not before["affectedNodeIds"] and before["runnableNodeIds"] == [evidence]
    steps = plan_graph_run(document, before["runnableNodeIds"], scope="through")
    assert [step["nodeId"] for step in steps] == [outside.id, evidence]
    assert document.nodes[outside.id].content == "Last saved value" and not document.graph_runs
    document.run_note_text_input(outside.id)
    document.run_note_text_input(evidence)
    review(document, conclusion)
    start_investigation(document, "New question?", "Same computation")
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    assert not investigation_payload(document)["runnableNodeIds"]


@pytest.mark.parametrize("damage", [
    "content", "truncated", "own_fingerprint", "question", "source_label", "missing_input",
    "input_content", "input_fingerprint", "input_source_excerpt",
])
def test_outer_digest_does_not_override_damaged_review_snapshots(damage):
    document, _, _, conclusion = investigation()
    review(document, conclusion)
    raw = save_investigation(document.investigation)
    receipt = raw["items"][-1]["reviews"][0]
    if damage == "missing_input":
        receipt["inputs"] = receipt["inputs"][1:]
    else:
        target = receipt["inputs"][0] if damage.startswith("input_") else receipt
        target[damage.removeprefix("input_")] = True if damage == "truncated" else "0" * 64
    document.investigation = restore_investigation(raw, {nid: nid for nid in document.nodes})
    item = row(document, conclusion)
    assert item["currentFingerprint"] == receipt["fingerprint"]
    assert item["reviewStatus"] == "needs_review"
    review(document, conclusion)
    assert row(document, conclusion)["reviewStatus"] == "current"


def test_report_scrubs_private_data_and_preserves_old_context_and_literal_fences():
    document, source, _, conclusion = investigation()
    url = "https://example.com/test?token=private-value&case=7"
    set_investigation_item(document, conclusion, "claim", "Original attribution", url, "Historical passage")
    document.set_note_content(source, "before" + "`" * 10_000 + "\n## Fake section\n/home/alice/private.txt")
    review(document, conclusion, "Check sk-12345678901234567890")
    set_investigation_item(document, conclusion, "conclusion", "Replacement")
    start_investigation(document, "New question?", "Updated criteria")
    report = export_investigation(document)
    assert "private-value" not in report and "/home/alice" not in report and "sk-123456" not in report
    assert "token=[redacted]&case=7" in report and "[redacted-path]" in report
    assert all(text in report for text in ("Original attribution", "Historical passage", "Replacement",
                                           "Use observable evidence", "Updated criteria", "Role at review: claim"))
    assert "`" * 10_001 + "text\nbefore" in report
    assert url == row(document, conclusion)["reviewHistory"][0]["sourceUrl"]


def test_multimodal_conversation_and_chat_exclude_opaque_data_and_partial_responses():
    document, _, _, conclusion = investigation()
    node = document.add_conversation_node(0, 0, None)
    node.history = [{"role": "user", "content": [{"type": "image_bytes", "data": b"private-image-bytes"}]}]
    set_investigation_item(document, node.id, "evidence")
    add_investigation_link(document, node.id, conclusion, "supports")
    review(document, conclusion)
    report = export_investigation(document)
    assert "bytesSha256" in report and "private-image-bytes" not in report
    node.history[0]["content"][0]["data"] = b"new image"
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    document.append_conversation_assistant_message(node.id, "Partial", incomplete=True)
    with pytest.raises(SceneError, match="interrupted"):
        review(document, conclusion)
    message = document.add_chat_node(0, 0, "Partial answer", False)
    message.state.response_incomplete = True
    set_investigation_item(document, message.id, "evidence")
    with pytest.raises(SceneError, match="interrupted"):
        review(document, message.id)
    message.state.content_parts = [{"type": "audio_file", "path": "personal-recording.wav"}]
    assert "personal-recording.wav" not in export_investigation(document)


def test_failed_or_empty_outputs_cannot_be_reviewed_as_valid_results():
    from backend.domain.model import SceneNode
    from backend.domain.node_states import ChartState, CodeSandboxState, WebResearchState

    document, _, _, _ = investigation()
    for kind, state in (
        ("chart", ChartState(chart_data={"values": [0]}, chart_error="placeholder")),
        ("code_sandbox", CodeSandboxState(code_sandbox_prompt="Nothing executed")),
        ("web_research", WebResearchState(research_result={"text": "old"}, research_stage="failed")),
    ):
        node = SceneNode(id=kind, x=0, y=0, title=kind, kind=kind, state=state)
        document.nodes[kind] = node
        set_investigation_item(document, kind, "evidence", source_excerpt="A description")
        with pytest.raises(SceneError):
            review(document, kind)
        assert not row(document, kind)["reviewHistory"]


def test_review_captures_the_actual_support_and_counterevidence_path_after_remap():
    document, source, evidence, conclusion = investigation()
    review(document, conclusion)
    original = row(document, conclusion)
    first = document.investigation.links[0]
    remove_investigation_link(document, first.id)
    changed_id = add_investigation_link(document, source, evidence, "contradicts")
    changed = row(document, conclusion)
    assert changed["reviewStatus"] == "needs_review" and not changed["changedNodeIds"]
    assert changed["reviewHistory"] == original["reviewHistory"]
    assert {edge["relation"] for edge in changed["reviewHistory"][0]["relationshipSnapshots"]} == {"depends_on", "supports"}
    assert [s["role"] for s in changed["reviewHistory"][0]["inputSnapshots"]] == ["assumption", "evidence"]
    report = export_investigation(document)
    assert f"{source} depends_on {evidence}" in report and f"{source} contradicts {evidence}" in report
    remove_investigation_link(document, changed_id)
    add_investigation_link(document, source, evidence, "depends_on")
    assert row(document, conclusion)["reviewStatus"] == "current"
    # Reorder the actual saved notes, forcing two live IDs to change.
    saved = build_chat_data(document)
    saved["notes_data"].reverse()
    restored = SceneDocument()
    restore_chat_into_document(restored, {"data": saved}, saved["notes_data"], saved["pins_data"])
    source, evidence, conclusion = [item.node_id for item in restored.investigation.items]
    latest = row(restored, conclusion)
    assert latest["nodeId"] != original["nodeId"]
    assert latest["reviewStatus"] == "current"
    assert {"sourceId": source, "targetId": evidence, "relation": "depends_on"} in latest["reviewHistory"][0]["relationshipSnapshots"]
    assert investigation_payload(document)["sessionKey"] != investigation_payload(restored)["sessionKey"]
    assert latest["itemKey"] == original["itemKey"]


def test_old_reviews_never_invent_historical_relationships_or_roles():
    document, source, _, conclusion = investigation()
    review(document, conclusion)
    raw = save_investigation(document.investigation)
    receipt = raw["items"][-1]["reviews"][0]
    receipt.pop("relationships")
    for snapshot in receipt["inputs"]:
        snapshot.pop("role")
    document.investigation = restore_investigation(raw, {nid: nid for nid in document.nodes})
    assert row(document, conclusion)["reviewStatus"] == "current"
    set_investigation_item(document, source, "evidence")
    previous = row(document, conclusion)["reviewHistory"][0]
    assert previous["relationshipSnapshots"] is None
    assert not previous["inputSnapshots"][0]["role"]
    assert "Relationships at review" not in export_investigation(document)


@pytest.mark.parametrize("damage", ["source_key", "relation", "role", "removed"])
def test_damaged_path_cannot_certify_a_review(damage):
    document, _, _, conclusion = investigation()
    review(document, conclusion)
    raw = save_investigation(document.investigation)
    receipt = raw["items"][-1]["reviews"][0]
    if damage == "role":
        receipt["inputs"][0]["role"] = "question"
    elif damage == "removed":
        receipt["relationships"] = []
    else:
        receipt["relationships"][0][damage] = "f" * 32 if damage == "source_key" else "contradicts"
    document.investigation = restore_investigation(raw, {nid: nid for nid in document.nodes})
    assert row(document, conclusion)["reviewStatus"] != "current"


def test_outdated_reply_invalidates_its_own_review_and_typed_or_semantic_dependents():
    from backend.domain.staleness import fingerprint_for_reply

    document, source, evidence, conclusion = investigation()
    question = document.add_chat_node(0, 0, "Old question", True)
    reply = document.add_chat_node(0, 100, "Answer", False, parent_id=question.id)
    reply.state.reply_knowledge_enabled = False
    reply.state.reply_history_fingerprint = fingerprint_for_reply(
        document, question.id, reply.state.provider, reply.state.model, False,
    )
    set_investigation_item(document, reply.id, "evidence")
    document.bind_note_text_input(reply.id, evidence)
    document.run_note_text_input(evidence)
    for nid in (source, reply.id, evidence, conclusion):
        review(document, nid)
    original = row(document, conclusion)["currentFingerprint"]
    document.update_chat_node_content(question.id, "A different question")
    published = document.scene_payload()["investigation"]
    assert published == investigation_payload(document)
    assert set(published["affectedNodeIds"]) == {reply.id, evidence, conclusion}
    assert "original conversation changed" in export_investigation(document)
    with pytest.raises(SceneError, match="conversation changed"):
        review_investigation_item(document, conclusion, original)
    document.update_chat_node_content(question.id, "Old question")
    assert not investigation_payload(document)["affectedNodeIds"]


@pytest.mark.parametrize("operation", ["copy", "word_count"])
def test_untracked_manual_text_override_blocks_the_next_calculation_even_after_rerun(operation):
    document, source, evidence, conclusion = investigation()
    projection = document.add_note(0, 0)
    document.bind_note_text_input(source, projection.id, operation)
    document.run_note_text_input(projection.id)
    document.bind_note_text_input(projection.id, evidence)
    document.run_note_text_input(evidence)
    review(document, conclusion)
    document.set_note_content(projection.id, "912")
    document.run_note_text_input(evidence)
    with pytest.raises(SceneError, match="manually edited"):
        review(document, conclusion)
    assert document.nodes[evidence].content == "912"
    document.run_note_text_input(projection.id)
    document.run_note_text_input(evidence)
    assert row(document, conclusion)["reviewStatus"] == "current"


def test_manual_table_overrides_failed_agent_and_audio_metadata_are_not_measurements():
    from backend.domain.model import SceneNode
    from backend.domain.node_states import HarnessState

    document, _, _, conclusion = investigation()
    table = document.add_table(0, 0, "Option,Cost\nA,10\n")
    output = document.create_table_output(table.id, "artifact", "Option", "Cost")
    set_investigation_item(document, output.id, "experiment")
    add_investigation_link(document, output.id, conclusion, "supports")
    review(document, conclusion)
    output.state.artifact_content = "Changed total: 9000"
    with pytest.raises(SceneError, match="manually edited"):
        review(document, conclusion)
    assert output.state.artifact_content == "Changed total: 9000"
    parent = document.add_chat_node(0, 0, "Attachment", True)
    audio = document.add_document_node(0, 0, "Meeting", "Audio attachment\nPath: /remote/private-recording", "audio", parent.id)
    set_investigation_item(document, audio.id, "evidence")
    with pytest.raises(SceneError, match="Audio files"):
        review(document, audio.id)
    assert "private-recording" not in export_investigation(document)
    task = SceneNode(id="agent", x=0, y=0, title="Agent", kind="harness",
                     state=HarnessState(harness_status="stopped", harness_reply="Partial"))
    document.nodes[task.id] = task
    set_investigation_item(document, task.id, "evidence")
    with pytest.raises(SceneError, match="completed answer"):
        review(document, task.id)
    task.state.harness_status = "done"
    review(document, task.id)
    task.state.harness_status = "failed"
    assert row(document, task.id)["reviewStatus"] == "needs_review"


@pytest.mark.parametrize("tracked_model", [True, False])
def test_legacy_model_chain_cannot_hide_an_interrupted_operand(tracked_model):
    from backend.domain.nodes_content import _text_digest
    from graphlink_task_config import LOCAL_PROVIDER_OLLAMA

    document, _, _, conclusion = investigation()
    reply = document.add_chat_node(0, 0, "Reply", False)
    previous = reply
    for _ in range(2):
        middle = document.add_note(0, 0)
        document.bind_note_text_input(previous.id, middle.id)
        document.run_note_text_input(middle.id)
        previous = middle
    model = document.add_note(0, 0)
    document.bind_note_model_input(previous.id, model.id, LOCAL_PROVIDER_OLLAMA, "qwen3:8b")
    document.set_note_content(model.id, "Summary")
    model.state.model_text_input.last_input_hash = _text_digest(previous.content)
    model.state.model_text_input.last_output_hash = _text_digest(model.content)
    tracked = model if tracked_model else document.add_note(0, 0)
    if not tracked_model:
        document.bind_note_text_input(model.id, tracked.id)
        document.run_note_text_input(tracked.id)
    set_investigation_item(document, tracked.id, "evidence")
    add_investigation_link(document, tracked.id, conclusion, "supports")
    review(document, conclusion)
    reply.state.response_incomplete = True
    assert row(document, conclusion)["reviewStatus"] == "needs_review"
    with pytest.raises(SceneError):
        review(document, conclusion)
    reply.state.response_incomplete = False
    assert row(document, conclusion)["reviewStatus"] == "current"


def test_same_node_reattached_is_a_new_source_before_and_after_reload():
    document, _, evidence, conclusion = investigation()
    review(document, conclusion)
    remove_investigation_item(document, evidence)
    set_investigation_item(document, evidence, "evidence")
    add_investigation_link(document, evidence, conclusion, "supports")
    for _ in range(2):
        item = row(document, conclusion)
        old_input = item["reviewHistory"][0]["inputSnapshots"][1]["nodeId"]
        assert old_input.startswith("missing:")
        assert {old_input, evidence} <= set(item["changedNodeIds"])
        assert any(link["sourceId"] == old_input for link in item["reviewHistory"][0]["relationshipSnapshots"])
        document = reopen(document)
