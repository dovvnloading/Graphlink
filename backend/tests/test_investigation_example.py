"""A changed assumption drives real calculations without rewriting a conclusion."""

import pytest

from backend.domain.graph import SceneDocument
from backend.domain.graph_runner import execute_graph_step, plan_graph_run
from backend.domain.investigation import (
    export_investigation,
    investigation_payload,
    review_investigation_item,
    start_investigation,
)
from backend.domain.investigation_example import EXAMPLE_CRITERIA, EXAMPLE_QUESTION
from backend.domain.model import SceneError
from backend.domain.node_states import ArtifactState
from backend.session_load import restore_chat_into_document
from backend.session_save import build_chat_data


def item(document, title):
    return next(row for row in investigation_payload(document)["items"] if row["title"] == title)


def review(document, title, note="Reviewed the illustrative scenario and its limits."):
    row = item(document, title)
    review_investigation_item(document, row["nodeId"], row["currentFingerprint"], note)


def example():
    document = SceneDocument()
    # Real saves remint IDs. A hole ensures round-trip tests cannot pass by accident.
    orphan = document.add_note(0, 0)
    document.remove_nodes([orphan.id])
    start_investigation(document, EXAMPLE_QUESTION, EXAMPLE_CRITERIA, "example")
    return document


def test_failed_example_leaves_existing_canvas_and_undo_history_alone(monkeypatch):
    document = SceneDocument()
    original, _ = document.record_command("addNote", "user", lambda: document.add_note(0, 0))
    before = document.scene_payload()

    def interrupted(*args):
        raise SceneError("Could not calculate the example")

    monkeypatch.setattr(SceneDocument, "create_table_output", interrupted)
    with pytest.raises(SceneError, match="Could not calculate"):
        document.record_command("startInvestigation", "user", lambda: start_investigation(
            document, EXAMPLE_QUESTION, EXAMPLE_CRITERIA, "example"))
    assert document.scene_payload() == before
    assert document.investigation is None
    assert document.nodes == {original.id: original}
    document.undo()
    assert not document.nodes


def test_example_is_honest_reproducible_and_has_no_automatic_human_review():
    document = example()
    state = investigation_payload(document)
    assert len(state["items"]) == 8
    assert all(row["reviewStatus"] == "unreviewed" and not row["reviewHistory"] for row in state["items"])
    totals = document.nodes[item(document, "Monthly totals by option")["nodeId"]]
    report = document.nodes[item(document, "Calculated cost comparison")["nodeId"]]
    assert "Keep current,160" in totals.content and "Migrate,130" in totals.content
    assert isinstance(report.state, ArtifactState)
    assert "| ` Migrate ` | 130 |" in report.state.artifact_content
    assert "illustrative" in item(document, "Illustrative monthly costs")["sourceExcerpt"].lower()
    assert not document.graph_runs


def test_change_flags_only_affected_review_preserves_old_finding_and_reruns_real_outputs():
    document = example()
    review(document, "Provisional recommendation")
    review(document, "Monthly budget")
    conclusion = item(document, "Provisional recommendation")
    old_text = document.nodes[conclusion["nodeId"]].content
    old_review = conclusion["reviewHistory"][0]
    source = document.nodes[item(document, "Illustrative monthly costs")["nodeId"]]
    document.set_table_source(source.id, source.content.replace("Migrate,Hosting,90", "Migrate,Hosting,190"), source.content)

    changed = item(document, "Provisional recommendation")
    assert changed["reviewStatus"] == "needs_review"
    assert source.id in changed["changedNodeIds"]
    assert item(document, "Monthly budget")["reviewStatus"] == "current"
    assert document.nodes[conclusion["nodeId"]].content == old_text
    assert changed["reviewHistory"][0] == old_review
    with pytest.raises(SceneError, match="changed"):
        review_investigation_item(document, changed["nodeId"], conclusion["currentFingerprint"])

    state = investigation_payload(document)
    totals_id = item(document, "Monthly totals by option")["nodeId"]
    report_id = item(document, "Calculated cost comparison")["nodeId"]
    assert set(state["runnableNodeIds"]) == {totals_id, report_id}
    report = document.nodes[report_id]
    before_report = report.state.artifact_content
    steps = plan_graph_run(document, state["runnableNodeIds"], scope="through")
    assert report.state.artifact_content == before_report, "preview must not mutate outputs"
    for step in steps:
        execute_graph_step(document, step)
    assert "| ` Migrate ` | 230 |" in report.state.artifact_content
    assert "Migrate,230" in document.nodes[totals_id].content
    assert document.nodes[conclusion["nodeId"]].content == old_text
    assert item(document, "Provisional recommendation")["reviewStatus"] == "needs_review"

    document.set_note_content(conclusion["nodeId"], "With the revised assumptions, Keep current is $160 and Migrate is $230. Keep current fits the $200 budget.")
    review(document, "Provisional recommendation", "Revised the conclusion after recomputing both outputs.")
    updated = item(document, "Provisional recommendation")
    assert updated["reviewStatus"] == "current"
    assert len(updated["reviewHistory"]) == 2
    assert updated["reviewHistory"][1]["contentSnapshot"] == old_text
    report_text = export_investigation(document)
    assert "Migrate is $230" in report_text and "$130/month" in report_text
    assert "not independently verified citations" in report_text


def test_example_and_review_snapshots_survive_save_load_id_remapping():
    document = example()
    review(document, "Provisional recommendation")
    before = item(document, "Provisional recommendation")
    saved = build_chat_data(document)
    notes, pins = saved.pop("notes_data"), saved.pop("pins_data")
    restored = SceneDocument()
    restore_chat_into_document(restored, {"data": saved}, notes, pins)
    after = item(restored, "Provisional recommendation")
    assert [row["title"] for row in investigation_payload(restored)["items"]] == [
        row["title"] for row in investigation_payload(document)["items"]
    ]
    assert after["nodeId"] != before["nodeId"]
    assert after["reviewStatus"] == "current"
    assert after["currentFingerprint"] == before["currentFingerprint"]
    assert len(investigation_payload(restored)["links"]) == 8
    assert after["reviewHistory"][0]["contentSnapshot"] == before["reviewHistory"][0]["contentSnapshot"]
    assert all(snapshot["nodeId"] in restored.nodes for snapshot in after["reviewHistory"][0]["inputSnapshots"])
