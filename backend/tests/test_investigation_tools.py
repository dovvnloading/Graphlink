"""Real registry gates and undo for model-authored investigation proposals."""

import asyncio
import json

import pytest

from backend.api.intents_investigation import register_investigation_intents
from backend.domain.graph import SceneDocument
from backend.domain.investigation import (
    add_investigation_link,
    add_investigation_note,
    investigation_payload,
    review_investigation_item,
    set_investigation_item,
    start_investigation,
)
from backend.events import IntentValidationError, SessionBus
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


def test_invalid_edits_fail_before_approval_even_with_an_unconstrained_provider():
    document, registry, context, approvals = setup()
    node_id = add_investigation_note(document, "evidence", "Trace", "Observed")
    before = document.investigation
    proposal = {"role": "claim", "title": "Finding", "content": "Unknown"}
    for invalid in ({"title": " "}, {"content": "x" * 20_001}, {"title": "x" * 241},
                    {"content": "\ud800"}, {"role": ["claim"]}, {"reviewed": True}):
        assert invoke(registry, context, "investigation.create_item", **(proposal | invalid)).is_error
    for invalid in ({"source_excerpt": "x" * 12_001}, {"source_url": "https://example.org:bad"},
                    {"source_label": None}, {"review_status": "current"}):
        assert invoke(registry, context, "investigation.annotate", node_id=node_id, role="evidence", **invalid).is_error
    assert invoke(registry, context, "investigation.link", source_id=node_id, target_id=node_id, relation="tests").is_error
    assert not approvals and not document.command_log
    assert document.investigation is before and list(document.nodes) == [node_id]


def test_approval_discloses_complete_attribution_and_cannot_be_reused():
    from backend.builder import _approval_summary as builder_summary
    from backend.harness.loop import _approval_summary as harness_summary

    document, registry, context, approvals = setup()
    node_id = add_investigation_note(document, "evidence", "Trace", "Observed")
    args = {"node_id": node_id, "role": "evidence", "source_excerpt": "x" * 1000, "source_url": ""}
    call = ToolCall("proposal", "investigation.annotate", args)
    for summary in (builder_summary(call, document), harness_summary(call)):
        assert json.loads(summary.removeprefix("investigation.annotate ")) == args
    context.session_grants = {call.name}
    assert registry.approval_for(call.name) == "always"
    for _ in range(2):
        assert not invoke(registry, context, call.name, **args).is_error
    assert approvals == [call.name, call.name]


@pytest.mark.parametrize("change", ["proposal", "disclosure", "target", "deleted", "investigation"])
def test_pending_approval_does_not_apply_to_a_changed_proposal_or_target(change):
    document, registry, context, _ = setup()
    node_id = add_investigation_note(document, "evidence", "Trace", "Observed")
    args = {"node_id": node_id, "role": "claim", "source_label": "Reviewed"}
    proposal = ToolCall("same-id", "investigation.annotate", args)

    async def approve(call):
        if change == "proposal":
            args["source_label"] = "Never disclosed"
            assert call.arguments["source_label"] == "Reviewed"
        elif change == "disclosure":
            call.arguments["source_label"] = "Different disclosure"
            assert args["source_label"] == "Reviewed"
        elif change == "target":
            document.set_note_content(node_id, "Updated while approval was pending")
        elif change == "deleted":
            document.nodes.pop(node_id)
        else:
            start_investigation(document, "A different question?")
        return True

    context.request_approval = approve
    result = asyncio.run(registry.invoke(proposal, context))
    assert result.is_error and "changed while approval" in result.content
    assert not document.command_log and not context._approved_fingerprints
    assert document.investigation.items[0].role == "evidence"
    assert not document.investigation.items[0].source_label


def test_all_incoming_relationships_are_reachable_within_an_item_page():
    document, registry, context, approvals = setup()
    ids = [add_investigation_note(document, "claim", f"Finding {i}", "Draft") for i in range(14)]
    for index, target in enumerate(ids):
        for source in ids[:index]:
            add_investigation_link(document, source, target, "supports")
    page = json.loads(invoke(registry, context, "investigation.read").content)
    assert len(page["links"]) == 80 and page["next_link_offset"] == 80
    assert page["next_offset"] is None and page["links_truncated"]
    rest = json.loads(invoke(registry, context, "investigation.read", link_offset=80).content)
    assert rest["next_link_offset"] is None and not rest["links_truncated"]
    assert page["links"] + rest["links"] == investigation_payload(document)["links"]
    assert invoke(registry, context, "investigation.read", link_offset=True).is_error
    assert invoke(registry, context, "investigation.read", unexpected="input").is_error
    assert not approvals


def test_read_redacts_sensitive_fields_before_excerpt_limits_without_changing_saved_sources():
    document, registry, context, _ = setup()
    token = "sk-" + "s" * 30
    source_url = "https://example.org/log?token=shortsecret&run=12"
    start_investigation(document, f"Check {token}", "Inspect /home/someone/private.csv")
    content = "x" * 1187 + token
    node_id = add_investigation_note(document, "evidence", f"Trace {token}", content)
    set_investigation_item(document, node_id, "evidence", f"Source {token}", source_url, content)

    result = invoke(registry, context, "investigation.read")
    assert not result.is_error
    assert all(value not in result.content for value in ("sk-sss", "shortsecret", "private.csv"))
    row = json.loads(result.content)["items"][0]
    assert row["source_url"] == "https://example.org/log?token=[redacted]&run=12"
    assert row["content"] == row["source_excerpt"] == "x" * 1187 + "[redacted]"
    assert document.investigation.items[0].source_url == source_url
    assert document.nodes[node_id].content == content


def test_generated_investigation_goal_is_scrubbed_before_storage_and_planning(monkeypatch):
    from backend import builder
    from backend.tests.test_canvas import drain_runs, make_bus_with_dispatcher

    async def scenario():
        bus, document, _recorder, dispatcher = make_bus_with_dispatcher()
        seen = []

        def plan(goal, **_kwargs):
            seen.append(goal)
            return [{"id": "s1", "title": "Inspect the evidence", "status": "pending", "detail": ""}]

        monkeypatch.setattr(builder, "plan_steps_for_goal", plan)
        goal = 'Check {"question": "https://example.org/log?token=shortsecret", "successCriteria": "/home/me/file"}'
        node_id = await bus.dispatch_intent("builder", "start", [goal, "copilot", 12, 150_000, 900, None, True])
        await drain_runs(dispatcher, "builder")
        node = document.nodes[node_id]
        assert seen == [node.content] == [node.state.plan_goal]
        assert "shortsecret" not in node.content and "/home/me" not in node.content
        assert "?token=[redacted]" in node.content and "[redacted-path]" in node.content
        ordinary = await bus.dispatch_intent("builder", "start", ["Summarize /home/me/report.txt"])
        await drain_runs(dispatcher, "builder")
        assert seen[-1] == document.nodes[ordinary].content == "Summarize /home/me/report.txt"

    asyncio.run(scenario())


def test_intents_refuse_concurrent_question_edits_duplicate_attachment_and_stale_removal():
    async def scenario():
        document = SceneDocument()
        bus = SessionBus("concurrent-edits")
        bus.register_topic("scene", document.scene_payload)
        register_investigation_intents(bus, document)

        async def send(name, *args):
            return await bus.dispatch_intent("scene", name, list(args))

        await send("startInvestigation", "Why?", "A", "blank", "")
        await send("startInvestigation", "Why?", "B", "blank", "Why?", "A")
        for expected in ([""], ["Why?", "A"], ["Other?", "B"]):
            with pytest.raises(IntentValidationError, match="changed"):
                await send("startInvestigation", "Stale", "C", "blank", *expected)
        assert document.investigation.success_criteria == "B"
        node = document.add_note(0, 0)
        document.set_note_content(node.id, "Observed")
        state = await send("setInvestigationItem", node.id, "evidence", "Original source")
        fingerprint = state["items"][0]["currentFingerprint"]
        with pytest.raises(IntentValidationError, match="already added"):
            await send("setInvestigationItem", node.id, "claim")
        reviewed = await send("reviewInvestigationItem", node.id, fingerprint, "New review")
        reviewed_at = reviewed["items"][0]["reviewedAt"]
        before = len(document.command_log)
        for expected in (["older", reviewed_at], [fingerprint, ""]):
            with pytest.raises(IntentValidationError, match="changed"):
                await send("removeInvestigationItem", node.id, *expected)
        assert len(document.command_log) == before
        assert document.investigation.items[0].source_label == "Original source"
        assert document.investigation.items[0].reviews[-1].note == "New review"
        await send("removeInvestigationItem", node.id, fingerprint, reviewed_at)
        assert not document.investigation.items and node.id in document.nodes

    asyncio.run(scenario())
