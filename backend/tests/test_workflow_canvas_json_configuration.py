"""Typed canvas configuration changes must not lose user edits (#1193)."""
from __future__ import annotations

import asyncio

import pytest

from backend.api.intents_workflow_library import register_workflow_library
from backend.domain.graph import SceneDocument
from backend.domain.graph_runner import plan_graph_run
from backend.events import IntentValidationError
from backend.workflow import canvas
from backend.workflow.contracts import (
    InputBinding, PortSpec, StepOutputSource, WorkflowInputSource, WorkflowOutput,
    WorkflowSpec, WorkflowStepSpec, freeze_config,
)
from backend.workflow.graph_execution import GraphRunExecution
from backend.workflow.graph_steps import adapter_for_step
from backend.workflow.library import canonical, export_document, import_document, library_registry, make_document

CHANGES = [
    pytest.param("json", True, 1, id="true-to-one"),
    pytest.param("json", 1, True, id="one-to-true"),
    pytest.param("json", False, 0, id="false-to-zero"),
    pytest.param("json", 0, False, id="zero-to-false"),
    pytest.param("json", {"flag": [True, {"value": 0}]},
                 {"flag": [1, {"value": False}]}, id="nested"),
    pytest.param("table", {"columns": ["flag"], "rows": [[True], [0]]},
                 {"columns": ["flag"], "rows": [[1], [False]]}, id="table-cells"),
]


def identity_workflow(kind):
    if kind == "table":
        operation, config, port, output = "table_select", {"columns": ["flag"]}, "table", "table"
    else:
        operation, config, port, output = "json_path", {"path": "$"}, "json", "value"
    cfg = freeze_config(config)
    adapter = library_registry().describe(f"transform.{operation}", "1", cfg)
    step = WorkflowStepSpec("identity", adapter, cfg, (InputBinding(port, WorkflowInputSource("input")),))
    spec = WorkflowSpec(1, "workflow", "revision", "Identity", (PortSpec("input", kind, True),), (step,),
                        (WorkflowOutput(PortSpec("result", kind, True), StepOutputSource("identity", output)),))
    return import_document(export_document(make_document(spec, [])))


def run_node(doc, node_id, frozen):
    step = plan_graph_run(doc, [node_id])[0]
    assert step["status"] == "ready"

    async def resolve(wid, rev):
        assert (wid, rev) == (frozen["spec"]["workflow_id"], frozen["spec"]["revision"])
        return frozen

    def record(operation, node_ids):
        return doc.record_command("runGraphStep", "user", operation, node_ids=node_ids, run_id="test-run")

    async def checkpoint():
        return True

    execution = GraphRunExecution(doc, None, None, checkpoint, {"runId": "test-run"},
                                  {node_id: step}, record, 0, workflow_resolver=resolve)
    asyncio.run(adapter_for_step(step).run(execution, step))
    assert step["status"] == "completed", step
    assert plan_graph_run(doc, [node_id])[0]["status"] == "current"
    return canvas.data(doc.nodes[node_id])


def assert_result(state, kind, value):
    expected = {"kind": "table", **value} if kind == "table" else {"kind": "json", "value": value}
    # Canonical strings are an independent, type-sensitive oracle.
    assert canonical(state["inputs"]) == canonical({"input": value})
    assert canonical(state["outputs"]["result"]) == canonical(expected)
    assert state["lastInputHash"] and state["childRunId"]


@pytest.mark.parametrize("kind, before, after", CHANGES)
def test_typed_edit_invalidates_and_reexecutes_pinned_workflow(kind, before, after):
    doc = SceneDocument()
    frozen = identity_workflow(kind)
    node_id = canvas.insert(doc, frozen, 1, 0, 0)
    node = doc.nodes[node_id]
    canvas.configure(doc, node, {"input": before}, {}, {})
    old = run_node(doc, node_id, frozen)
    assert_result(old, kind, before)

    canvas.configure(doc, doc.nodes[node_id], {"input": after}, {}, {})
    edited = canvas.data(doc.nodes[node_id])
    assert canonical(edited["inputs"]) == canonical({"input": after})
    assert edited["outputs"] == {}
    assert edited["lastInputHash"] == edited["childRunId"] == ""
    new = run_node(doc, node_id, frozen)
    assert_result(new, kind, after)
    assert new["lastInputHash"] != old["lastInputHash"]
    assert new["childRunId"] != old["childRunId"]


@pytest.mark.parametrize("kind, before, after", CHANGES)
def test_typed_stale_baseline_is_rejected_and_edit_is_undoable(kind, before, after):
    class Bus:
        def __init__(self):
            self.handlers = {}

        def register_intent(self, topic, intent, handler, **_kwargs):
            self.handlers[topic, intent] = handler

        async def publish(self, *_args, **_kwargs):
            return None

    doc = SceneDocument()
    frozen = identity_workflow(kind)
    node_id = canvas.insert(doc, frozen, 1, 0, 0)
    bus = Bus()
    register_workflow_library(bus, doc, lambda: pytest.fail("Unexpected database access"), lambda fn: fn)
    edit = bus.handlers["scene", "mutateWorkflowNode"]
    revision = frozen["spec"]["revision"]

    def configuration(value):
        return {"inputs": {"input": value}, "parameters": {}, "sources": {}}

    async def configure(value, baseline=None):
        return await edit("configure", {"node_id": node_id, "expected_revision": revision,
                                        "expected_configuration": baseline, **configuration(value)})

    async def scenario():
        await configure(before)
        await configure(after, configuration(before))
        authoritative = doc.nodes[node_id].state
        assert canonical(canvas.data(doc.nodes[node_id])["inputs"]) == canonical({"input": after})
        commands = len(doc.command_log)
        with pytest.raises(IntentValidationError, match="changed since you started editing"):
            await configure(before, configuration(before))
        assert doc.nodes[node_id].state is authoritative
        assert len(doc.command_log) == commands

        # A matching baseline accepts the save and identical edits are no-ops.
        assert await configure(after, configuration(after)) is True
        assert doc.nodes[node_id].state is authoritative
        assert len(doc.command_log) == commands
        doc.undo()
        assert canonical(canvas.data(doc.nodes[node_id])["inputs"]) == canonical({"input": before})
        doc.redo()
        assert canonical(canvas.data(doc.nodes[node_id])["inputs"]) == canonical({"input": after})

    asyncio.run(scenario())


def test_equivalent_json_configuration_preserves_saved_results_and_fingerprint():
    doc = SceneDocument()
    frozen = identity_workflow("json")
    node_id = canvas.insert(doc, frozen, 1, 0, 0)
    first = {"a": 1.0, "b": [True, -0.0, None]}
    reordered = {"b": [True, 0, None], "a": 1}
    canvas.configure(doc, doc.nodes[node_id], {"input": first}, {}, {})
    completed = run_node(doc, node_id, frozen)
    original_state = doc.nodes[node_id].state
    # Browser JSON serialization loses integral float and negative-zero spellings.
    baseline = {"inputs": {"input": reordered}, "parameters": {}}
    assert canvas.configuration_matches(completed, baseline)
    assert canvas.configuration_matches(completed, {**baseline, "sources": None})
    assert not canvas.configuration_matches(completed, {**baseline, "sources": False})
    assert not canvas.configuration_matches(completed, {"inputs": baseline["inputs"]})
    canvas.configure(doc, doc.nodes[node_id], {"input": reordered}, {}, {})
    assert doc.nodes[node_id].state is original_state
    assert_result(canvas.data(doc.nodes[node_id]), "json", first)
    assert plan_graph_run(doc, [node_id])[0]["status"] == "current"
