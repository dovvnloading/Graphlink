"""Real registry gates and undo for model-authored investigation proposals."""

import asyncio
import json

import pytest

from backend.domain.graph import SceneDocument
from backend.domain.investigation import (
    add_investigation_note,
    investigation_payload,
    review_investigation_item,
    start_investigation,
)
from backend.providers.base import ToolCall
from backend.tools import GRAPH_MUTATE, GRAPH_READ, RunContext, ToolRegistry
from backend.tools_investigation import register_investigation_tools


def setup(*, scopes=frozenset({GRAPH_READ, GRAPH_MUTATE}), approve=True):
    document = SceneDocument()
    start_investigation(document, "Why did latency increase?", "Find a reproducible cause.")
    registry = ToolRegistry()
    register_investigation_tools(registry, document)
    approvals = []

    async def request_approval(call):
        approvals.append(call.name)
        return approve

    context = RunContext(scopes, request_approval)
    context.run_id = "investigation-test-run"
    return document, registry, context, approvals


def invoke(registry, context, name, **arguments):
    return asyncio.run(registry.invoke(ToolCall("test-call", name, arguments), context))


def create(registry, context, role="hypothesis", title="A testable explanation", content="The cache is cold."):
    result = invoke(registry, context, "investigation.create_item", role=role, title=title, content=content)
    assert not result.is_error, result.content
    return json.loads(result.content)["node_id"]


def test_scope_denial_precedes_approval_and_cannot_mutate():
    document, registry, context, approvals = setup(scopes=frozenset({GRAPH_READ}))
    result = invoke(registry, context, "investigation.create_item", role="claim", title="Claim", content="Unproven")
    assert result.is_error
    assert not approvals and not document.nodes and not document.command_log
    assert not investigation_payload(document)["items"]


def test_human_denial_leaves_no_partial_nodes_or_metadata():
    document, registry, context, approvals = setup(approve=False)
    result = invoke(registry, context, "investigation.create_item", role="claim", title="Claim", content="Unproven")
    assert result.is_error
    assert approvals == ["investigation.create_item"]
    assert not document.nodes and not document.command_log


def test_ai_proposals_are_linked_attributed_undoable_and_never_reviewed():
    document, registry, context, approvals = setup()
    evidence = create(registry, context, "evidence", "Observed trace", "Cache misses increased from 1% to 20%.")
    claim = create(registry, context, "claim", "Cache hypothesis", "Cache misses may explain the latency increase.")
    annotated = invoke(
        registry, context, "investigation.annotate", node_id=evidence, role="evidence",
        source_label="Local trace excerpt", source_url="https://example.org/trace",
        source_excerpt="cache_miss_rate: 20%",
    )
    assert not annotated.is_error
    linked = invoke(registry, context, "investigation.link", source_id=evidence, target_id=claim, relation="supports")
    assert not linked.is_error
    state = investigation_payload(document)
    assert len(state["links"]) == 1
    assert state["links"][0]["sourceId"] == evidence
    assert all(item["reviewStatus"] == "unreviewed" for item in state["items"])
    assert all(not item["reviewHistory"] for item in state["items"])
    assert all(command.run_id == "investigation-test-run" for command in document.command_log)
    assert "investigation.link" in approvals
    assert "investigation.review" not in {spec.name for spec in registry.specs()}
    assert invoke(registry, context, "investigation.review", node_id=claim).is_error
    document.undo_run("investigation-test-run")
    assert not document.nodes and not investigation_payload(document)["items"]
    assert not investigation_payload(document)["links"]


def test_bad_role_and_invalid_source_url_leave_existing_evidence_unchanged():
    document, registry, context, _ = setup()
    evidence = create(registry, context, "evidence", "Trace", "Measured latency: 100ms.")
    before = document.investigation
    for values in ({"role": "verified_truth"}, {"role": "evidence", "source_url": "javascript:alert(1)"},
                   {"role": "evidence", "source_url": "https://name:secret@example.org"}):
        result = invoke(registry, context, "investigation.annotate", node_id=evidence, **values)
        assert result.is_error
        assert document.investigation == before


def test_changing_role_preserves_attribution_unless_explicitly_cleared():
    document, registry, context, _ = setup()
    node_id = create(registry, context, "evidence", "Trace", "Observed latency: 100ms.")
    assert not invoke(registry, context, "investigation.annotate", node_id=node_id, role="evidence",
                      source_label="Local trace", source_url="https://example.org/trace", source_excerpt="latency=100").is_error
    assert not invoke(registry, context, "investigation.annotate", node_id=node_id, role="experiment").is_error
    tracked = investigation_payload(document)["items"][0]
    assert tracked["sourceLabel"] == "Local trace"
    assert tracked["sourceUrl"] == "https://example.org/trace"
    assert tracked["sourceExcerpt"] == "latency=100"
    assert not invoke(registry, context, "investigation.annotate", node_id=node_id, role="experiment", source_url="").is_error
    assert investigation_payload(document)["items"][0]["sourceUrl"] == ""


def test_real_copilot_loop_builds_an_investigation_with_approval_gates(monkeypatch):
    import api_provider
    from backend.tests.test_builder import call, drive_build, make_harness, seed_plan

    document, dispatcher, registry, bus = make_harness()
    start_investigation(document, "Why did latency increase?", "Trace the cause without inventing observations.")
    register_investigation_tools(registry, document)
    plan = seed_plan(document, ["Record competing explanations and a distinguishing test"])
    turns = 0

    def scripted_turn(_task, _messages, tools=(), **_kwargs):
        nonlocal turns
        turns += 1
        if turns == 1:
            proposed = [call("read", "investigation.read")]
        elif turns == 2:
            proposed = [call("hypothesis", "investigation.create_item", role="hypothesis", title="Cold cache", content="Hypothesis: cache misses increased. This is not yet measured."),
                        call("experiment", "investigation.create_item", role="experiment", title="Measure misses", content="Compare cache miss rate and p95 latency across otherwise identical runs. Result unknown.")]
        elif turns == 3:
            hypothesis = next(node for node in document.nodes.values() if node.title == "Cold cache")
            experiment = next(node for node in document.nodes.values() if node.title == "Measure misses")
            proposed = [call("link", "investigation.link", source_id=experiment.id, target_id=hypothesis.id, relation="tests")]
        elif turns == 4:
            proposed = [call("complete", "builder.complete_step", summary="Recorded an untested hypothesis and a concrete measurement plan.")]
        else:
            raise AssertionError("The bounded script should already be complete.")
        return {"message": {"role": "assistant", "content": ""}, "tool_calls": proposed, "usage": None}

    monkeypatch.setattr(api_provider, "chat_turn_with_tools", scripted_turn)
    approvals, _ = asyncio.run(drive_build(document, dispatcher, registry, bus, plan))
    assert plan.state.builder_status == "done"
    assert approvals == ["investigation.create_item", "investigation.create_item", "investigation.link"]
    state = investigation_payload(document)
    assert {row["role"] for row in state["items"]} == {"hypothesis", "experiment"}
    assert state["links"][0]["relation"] == "tests"
    assert all(row["reviewStatus"] == "unreviewed" for row in state["items"])
    assert all(command.run_id == plan.state.builder_run_id for command in document.command_log)
    document.undo_run(plan.state.builder_run_id)
    assert not investigation_payload(document)["items"]
    assert not investigation_payload(document)["links"]


def test_semantic_cycles_are_rejected_and_duplicate_links_are_noops():
    document, registry, context, _ = setup()
    source = create(registry, context, "assumption", "Load", "500 concurrent users.")
    target = create(registry, context, "conclusion", "Capacity", "Capacity remains unknown.")
    result = invoke(registry, context, "investigation.link", source_id=source, target_id=target, relation="depends_on")
    assert not result.is_error
    before = len(document.command_log)
    assert not invoke(registry, context, "investigation.link", source_id=source, target_id=target, relation="depends_on").is_error
    assert len(document.command_log) == before
    assert invoke(registry, context, "investigation.link", source_id=target, target_id=source, relation="supports").is_error
    assert len(investigation_payload(document)["links"]) == 1
    assert not document.edges, "semantic links must never change chat ancestry or executable wiring"


def test_read_is_bounded_paginated_and_does_not_reveal_review_history():
    document, registry, context, approvals = setup()
    for number in range(23):
        add_investigation_note(document, "assumption", f"Assumption {number}", "A" * 5000)
    first = investigation_payload(document)["items"][0]
    review_investigation_item(document, first["nodeId"], first["currentFingerprint"], "Private reviewer working note")
    result = invoke(registry, context, "investigation.read")
    assert not result.is_error
    page = json.loads(result.content)
    assert len(page["items"]) == 20 and page["next_offset"] == 20
    assert all(len(item["content"]) == 1200 and item["content_truncated"] for item in page["items"])
    assert "Private reviewer working note" not in result.content
    assert not approvals
    last = json.loads(invoke(registry, context, "investigation.read", offset=20).content)
    assert len(last["items"]) == 3 and last["next_offset"] is None
    assert not {item["node_id"] for item in page["items"]} & {item["node_id"] for item in last["items"]}


@pytest.mark.parametrize("offset", [-1, True, "0", 1.5])
def test_bad_read_offsets_fail_closed(offset):
    _, registry, context, _ = setup()
    assert invoke(registry, context, "investigation.read", offset=offset).is_error


def test_tools_require_an_explicitly_started_investigation():
    document = SceneDocument()
    registry = ToolRegistry()
    register_investigation_tools(registry, document)

    async def approve(_call):
        return True

    context = RunContext(frozenset({GRAPH_READ, GRAPH_MUTATE}), approve)
    assert invoke(registry, context, "investigation.read").is_error
    assert invoke(registry, context, "investigation.create_item", role="claim", title="Unasked", content="A claim").is_error
    assert document.investigation is None and not document.nodes
