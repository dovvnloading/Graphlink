"""Review identities and authored work must survive real saves and untrusted imports."""

import asyncio

import pytest

import backend.agents  # noqa: F401 - use the application's canvas import order
from backend.chat_library import get_all_chats, register_chat_library
from backend.domain.graph import SceneDocument
from backend.domain.investigation import (
    add_investigation_link, add_investigation_note, export_investigation, investigation_payload,
    remove_investigation_item, review_investigation_item, set_investigation_item, start_investigation,
)
from backend.domain.investigation_storage import restore_investigation, save_investigation
from backend.events import SessionBus
from backend.session_load import restore_chat_into_document
from backend.session_save import build_chat_data


def test_question_only_investigation_survives_navigation_and_manual_save(tmp_path):
    path = tmp_path / "chats.db"
    document = SceneDocument()
    bus = SessionBus("question-only")
    bus.register_topic("scene", document.scene_payload)
    register_chat_library(bus, path, document, autosave_interval_seconds=None)

    async def scenario():
        document.record_command("startInvestigation", "user",
                                lambda: start_investigation(document, "What failed?", "Reproduce the failure"))
        original = document.investigation
        assert not document.nodes and document.has_authored_content()
        document.undo()
        assert not document.has_authored_content()
        document.redo()
        await bus.dispatch_intent("app-chat-library", "newChat", [])
        assert not document.has_authored_content()
        [row] = get_all_chats(path)
        assert row["title"] == "What failed"
        await bus.dispatch_intent("app-chat-library", "loadChat", [row["id"]])
        assert not document.nodes and document.investigation == original
        start_investigation(document, "What failed?", "Compare logs")
        assert await bus.dispatch_intent("app-chat-library", "saveChat", []) is True
        await bus.dispatch_intent("app-chat-library", "newChat", [])
        await bus.dispatch_intent("app-chat-library", "loadChat", [row["id"]])
        assert document.investigation.success_criteria == "Compare logs"

    asyncio.run(scenario())


def _review(document, node_id):
    item = next(row for row in investigation_payload(document)["items"] if row["nodeId"] == node_id)
    review_investigation_item(document, node_id, item["currentFingerprint"], "Checked")


def _reviewed():
    document = SceneDocument()
    start_investigation(document, "What changed?", "Compare versions")
    source = add_investigation_note(document, "evidence", "Source", "Version A")
    finding = add_investigation_note(document, "claim", "Finding", "Different")
    set_investigation_item(document, finding, "claim", "Report", "https://example.com/report", "Details")
    add_investigation_link(document, source, finding, "supports")
    _review(document, source)
    _review(document, finding)
    return document, source, finding


def _reopen(saved):
    reopened = SceneDocument()
    restore_chat_into_document(reopened, {"data": saved}, saved["notes_data"], saved["pins_data"])
    return reopened


def test_review_context_survives_edits_and_legacy_receipts_do_not_invent_attribution():
    document, _, finding = _reviewed()
    start_investigation(document, "What next?", "Compare risks")
    set_investigation_item(document, finding, "conclusion", "Current source")
    restored = _reopen(build_chat_data(document))
    [review] = restored.investigation.items[-1].reviews
    assert (review.question, review.success_criteria, review.role) == ("What changed?", "Compare versions", "claim")
    assert (review.source_label, review.source_url, review.source_excerpt) == (
        "Report", "https://example.com/report", "Details",
    )
    raw = save_investigation(document.investigation)
    for key in ("question", "success_criteria", "role", "source_label", "source_url", "source_excerpt"):
        raw["items"][-1]["reviews"][0].pop(key)
    legacy = restore_investigation(raw, {nid: nid for nid in document.nodes})
    [old] = legacy.items[-1].reviews
    assert old.content == "Different"
    assert old.question == old.success_criteria == old.role == old.source_label == old.source_url == old.source_excerpt == ""


def test_workspace_archive_redaction_invalidates_only_affected_reviews(tmp_path):
    from backend.chat_library import (
        get_default_workspace_id, import_workspace_rows_atomically, load_chat_row, load_notes_rows,
    )
    from backend.workspace_archive import export_archive

    document, source, finding = _reviewed()
    set_investigation_item(document, source, "evidence", "Test", "https://example.com/?token=private-value")
    _review(document, source)
    _review(document, finding)
    control = add_investigation_note(document, "claim", "Independent", "Unaffected")
    _review(document, control)
    saved = build_chat_data(document)
    notes, pins = saved.pop("notes_data"), saved.pop("pins_data")
    archive, db = tmp_path / "case.graphlink", tmp_path / "restore.db"
    export_archive(archive, [{"title": "Test", "data": saved, "notes": notes, "pins": pins}])
    [graph_id] = import_workspace_rows_atomically(db, archive, get_default_workspace_id(db))
    restored = SceneDocument()
    chat = load_chat_row(db, graph_id)
    assert "private-value" not in str(chat["data"]["investigation"])
    restore_chat_into_document(restored, chat, load_notes_rows(db, graph_id), [])
    rows = investigation_payload(restored)["items"]
    assert [row["reviewStatus"] for row in rows] == ["needs_review", "needs_review", "current"]
    assert rows[1]["reviewHistory"][0]["inputSnapshots"][0]["sourceUrl"] == "https://example.com/?token=[redacted]"


@pytest.mark.parametrize("fault", ["heading", "duplicate", "mismatch", "source", "role", "surrogate", "missing", "budget"])
def test_corrupt_latest_review_never_silently_promotes_older_review(fault):
    document, source, finding = _reviewed()
    _review(document, finding)
    saved = build_chat_data(document)
    review = saved["investigation"]["items"][-1]["reviews"][-1]
    snapshot = review["inputs"][0]
    if fault == "heading":
        review["reviewed_at"] = "2026-01-01\n## Fake section"
    elif fault == "duplicate":
        review["inputs"] *= 2
    elif fault == "mismatch":
        snapshot["node_id"] = finding
    elif fault == "source":
        review["source_url"] = "https://example.com:invalid/"
    elif fault == "role":
        review["role"] = "unrecognized"
    elif fault == "surrogate":
        review["note"] = "\ud800"
    elif fault == "missing":
        review.pop("inputs")
    else:
        review["content"] = review["source_excerpt"] = "x" * 16_000
        snapshot["content"] = snapshot["source_excerpt"] = "x" * 16_000
        review["inputs"] += ({**snapshot, "node_id": "removed", "key": "a" * 32},)
    restored = _reopen(saved)
    rows = investigation_payload(restored)["items"]
    assert rows[0]["nodeId"] == source and rows[0]["reviewStatus"] == "current"
    assert rows[1]["reviewStatus"] == "unreviewed"
    assert len(rows[1]["reviewHistory"]) == 1
    assert "Fake section" not in export_investigation(restored)
    set_investigation_item(restored, finding, "claim", "Report", "https://example.com/report", "Details")
    again = _reopen(build_chat_data(restored))
    assert investigation_payload(again)["items"][1]["reviewStatus"] == "unreviewed"
    _review(again, finding)
    rereviewed = investigation_payload(_reopen(build_chat_data(again)))["items"][1]
    assert rereviewed["reviewStatus"] == "current" and len(rereviewed["reviewHistory"]) == 2


def test_duplicate_ids_never_attach_reviews_to_an_arbitrary_live_note():
    document, _, _ = _reviewed()
    saved = build_chat_data(document)
    saved["notes_data"].append(dict(saved["notes_data"][0]))
    restored = _reopen(saved)
    source, finding = investigation_payload(restored)["items"]
    assert len(restored.nodes) == 3 and source["nodeId"] not in restored.nodes
    assert finding["reviewStatus"] == "needs_review"
    assert finding["missingNodeIds"] == [source["nodeId"]]
    assert finding["reviewHistory"][0]["inputSnapshots"][0]["nodeId"] == source["nodeId"]


def test_removed_annotation_keeps_distinct_stable_snapshot_after_reattachment():
    document, source, finding = _reviewed()
    remove_investigation_item(document, source)
    set_investigation_item(document, source, "assumption")
    add_investigation_link(document, source, finding, "tests")
    restored = _reopen(build_chat_data(document))
    snapshot = restored.investigation.items[0].reviews[0].inputs[0]
    assert snapshot.node_id == f"missing:{snapshot.key}"
    assert snapshot.node_id not in restored.nodes
    assert _reopen(build_chat_data(restored)).investigation.items[0].reviews[0].inputs[0] == snapshot


def test_document_title_and_review_survive_bounded_snapshot():
    document, _, finding = _reviewed()
    title = "Long filename " * 30
    parent = document.add_chat_node(0, 0, "Attachment", is_user=True)
    attachment = document.add_document_node(0, 0, title, "Content", "document", parent.id)
    set_investigation_item(document, attachment.id, "evidence")
    add_investigation_link(document, attachment.id, finding, "supports")
    _review(document, finding)
    restored = _reopen(build_chat_data(document))
    assert next(node for node in restored.nodes.values() if node.kind == "document").title == title
    row = investigation_payload(restored)["items"][1]
    assert row["reviewStatus"] == "current"
    assert len(row["reviewHistory"]) == 2
    assert row["reviewHistory"][0]["inputSnapshots"][-1]["title"] == title[:300]


@pytest.mark.parametrize("mime", ["image/png", "image/jpeg", "image/webp"])
def test_inline_image_review_does_not_go_stale_on_reopen(mime):
    document, _, finding = _reviewed()
    parent = document.add_chat_node(0, 0, "Image", is_user=True)
    image = document.add_image_node(0, 0, b"image bytes", "Measurement", parent.id, mime_type=mime)
    set_investigation_item(document, image.id, "evidence")
    add_investigation_link(document, image.id, finding, "supports")
    _review(document, finding)
    restored = _reopen(build_chat_data(document))
    assert list(restored.image_assets.values()) == [(b"image bytes", mime)]
    assert investigation_payload(restored)["items"][1]["reviewStatus"] == "current"


@pytest.mark.parametrize("raw", [
    {"schema_version": 2, "question": "Future version", "new_fields": [1, 2]},
    {"schema_version": 1, "question": "Damaged metadata", "items": [{}]},
    ["invalid overlay"],
])
def test_unreadable_investigation_prevents_overwrite_but_allows_safe_navigation(tmp_path, raw):
    from backend.autosave import autosave_tick
    from backend.chat_library import (
        flush_dirty_session_before_teardown, load_chat_row, save_chat_atomically_row,
    )
    from backend.notifications import NotificationState

    db = tmp_path / "saved.db"
    data = {"investigation": raw, "nodes": [{"node_type": "chat", "id": "n0", "raw_content": "Keep this"}]}
    original_id, _ = save_chat_atomically_row(db, None, "Original", data, [], [])
    original = load_chat_row(db, original_id)
    bus, document, notice = SessionBus("partial"), SceneDocument(), NotificationState()
    bus.register_topic("scene", document.scene_payload)
    bus.register_topic("notification", notice.payload)
    register_chat_library(bus, db, document, notice, autosave_interval_seconds=None)

    async def scenario():
        await bus.dispatch_intent("app-chat-library", "loadChat", [original_id])
        assert document.unrestored_investigation and not document.unrestored_node_count
        assert "investigation" in notice.message and "Saving is disabled" in notice.message
        assert next(iter(document.nodes.values())).content == "Keep this"
        document.add_note(1, 1)
        await autosave_tick(bus, db, document, notice, bus.chat_save_state)
        assert await bus.dispatch_intent("app-chat-library", "saveChat", []) is False
        flush_dirty_session_before_teardown(db, document, bus.chat_save_state)
        assert await bus.dispatch_intent("app-chat-library", "newChat", []) == "discard-required"
        assert document.current_chat_id == original_id
        await bus.dispatch_intent("app-chat-library", "newChat", [None, True])
        assert not document.has_incomplete_restore()
        assert load_chat_row(db, original_id) == original
        start_investigation(document, "Safe to save?")
        assert await bus.dispatch_intent("app-chat-library", "saveChat", []) is True
        assert document.current_chat_id != original_id

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", ["history", "characters"])
def test_oversized_history_cannot_be_silently_overwritten(monkeypatch, limit):
    import backend.domain.investigation_storage as storage

    document, _, _ = _reviewed()
    saved = build_chat_data(document)
    if limit == "history":
        saved["investigation"]["items"][0]["reviews"] *= storage.MAX_REVIEWS + 1
    else:
        monkeypatch.setattr(storage, "MAX_CAPTURED_CHARS", 1)
    restored = _reopen(saved)
    assert restored.has_incomplete_restore()
    with pytest.raises(RuntimeError, match="Cannot overwrite"):
        build_chat_data(restored)


def test_private_path_scrubbing_cannot_drop_an_entire_investigation(tmp_path):
    from backend.workspace_archive import export_archive, read_archive

    document, source, finding = _reviewed()
    url = "https://example.com/home/private/report"
    set_investigation_item(document, source, "evidence", "Lab notebook", url, "First observation")
    _review(document, source)
    _review(document, finding)
    saved = build_chat_data(document)
    archive = export_archive(tmp_path / "case.graphlink", [{"data": saved, "title": "Findings"}])
    chats = read_archive(archive)["chats"]
    assert "private/report" not in str(chats)
    restored = _reopen(chats[0]["data"])
    assert not restored.has_incomplete_restore()
    origin, dependent = investigation_payload(restored)["items"]
    assert origin["sourceLabel"] == "Lab notebook" and origin["sourceUrl"] == ""
    assert origin["sourceExcerpt"] == "First observation"
    assert origin["reviewStatus"] == dependent["reviewStatus"] == "needs_review"
    assert len(dependent["reviewHistory"]) == 2
    assert dependent["reviewHistory"][0]["inputSnapshots"][0]["sourceUrl"] == ""
    assert document.investigation.items[0].source_url == url
    assert _reopen(build_chat_data(restored)).investigation == restored.investigation


@pytest.mark.parametrize("kind, outcome", [
    ("web_research", "failed"), ("web_research", "cancelled"), ("web_research", "searching"),
    ("web_research", "pending"), ("code_sandbox", "failed"), ("code_sandbox", "pending"),
])
def test_failed_refresh_cannot_revive_a_previous_review_on_reload(kind, outcome):
    from backend.domain.model import SceneError

    document, _, finding = _reviewed()
    parent = document.add_chat_node(0, 0, "Context", True)
    research = kind == "web_research"

    def finish(doc, nid):
        if research:
            doc.complete_web_research_run(nid, {"answerMarkdown": "A"})
        else:
            doc.complete_code_sandbox_run(nid, "1 + 1", "2", "Result")

    node = (document.add_web_research_node if research else document.add_code_sandbox_node)(0, 0, parent.id)
    finish(document, node.id)
    set_investigation_item(document, node.id, "evidence")
    add_investigation_link(document, node.id, finding, "supports")
    _review(document, node.id)
    _review(document, finding)
    if outcome == "pending":
        node.pending_request_id = "private-run-token"
    elif outcome == "searching":
        node.state.research_stage = "searching"
    elif research:
        document.fail_web_research_run(node.id, cancelled=outcome == "cancelled", message="private-run-error")
    else:
        document.fail_code_sandbox_run(node.id, "private-run-error")
    saved = build_chat_data(document)
    assert "private-run-" not in str(saved)
    restored = _reopen(saved)
    for _ in range(2):
        unchanged, conclusion, evidence = investigation_payload(restored)["items"]
        assert unchanged["reviewStatus"] == "current"
        assert evidence["reviewStatus"] == conclusion["reviewStatus"] == "needs_review"
        assert not restored.nodes[evidence["nodeId"]].pending_request_id
        with pytest.raises(SceneError):
            _review(restored, conclusion["nodeId"])
        restored = _reopen(build_chat_data(restored))
    finish(restored, next(item.id for item in restored.nodes.values() if item.kind == kind))
    assert all(row["reviewStatus"] == "current" for row in investigation_payload(_reopen(build_chat_data(restored)))["items"])


@pytest.mark.parametrize("connection", ["none", "note", "later", "undo"])
def test_detached_evidence_survives_save_and_remapping_without_spurious_parent(connection):
    document, source, finding = _reviewed()
    parent = document.add_chat_node(0, 0, "Original", True)
    image = document.add_image_node(0, 0, b"evidence", "Observation", parent.id)
    set_investigation_item(document, image.id, "evidence")
    add_investigation_link(document, image.id, finding, "supports")
    _review(document, image.id)
    _review(document, finding)
    if connection == "undo":
        document.record_command("removeNodes", "user", lambda: document.remove_nodes([parent.id]),
                                node_ids=[parent.id], edge_ids=list(document.edges))
        document.undo()  # Its original parent now comes later in the serialized node list.
    else:
        document.remove_edges(list(document.edges))
        if connection == "note":
            document.connect(source, image.id)
        elif connection == "later":
            document.connect(document.add_chat_node(0, 0, "Other", True).id, image.id)
    for _ in range(2):
        document = _reopen(build_chat_data(document))
        assert all(item["reviewStatus"] == "current" for item in investigation_payload(document)["items"])
        assert list(document.image_assets.values()) == [(b"evidence", "image/png")]
        actual = [(document.nodes[e.source].content, document.nodes[e.target].kind) for e in document.edges.values()]
        expected = {"note": "Version A", "later": "Other", "undo": "Original"}.get(connection)
        assert actual == ([] if expected is None else [(expected, "image")])


def test_detached_ancestor_does_not_break_a_tracked_child_or_duplicate_edges():
    document, _, _ = _reviewed()
    parent = document.add_chat_node(0, 0, "Original", True)
    conversation = document.add_conversation_node(0, 0, parent.id)
    image = document.add_image_node(0, 0, b"photo", "Observation", conversation.id)
    set_investigation_item(document, image.id, "evidence")
    _review(document, image.id)
    document.remove_nodes([parent.id])
    restored = _reopen(build_chat_data(document))
    [edge] = restored.edges.values()
    assert restored.nodes[edge.source].kind == "conversation"
    assert restored.nodes[edge.target].kind == "image"
    assert investigation_payload(restored)["items"][-1]["reviewStatus"] == "current"
