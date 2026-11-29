"""Cycle validation for explicit executable canvas inputs, not visual edges."""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.domain.model import SceneError, SceneNode
from backend.domain.node_states import ModelState, NoteState

if TYPE_CHECKING:
    from backend.domain.graph import SceneDocument


def dependencies(document: SceneDocument, node: SceneNode) -> tuple[str, ...]:
    """Enumerate the typed inputs used by text, workflow, MCP and table outputs.

    Import adapters lazily: each adapter also uses the shared cycle validator.
    MCP's accessor still validates its saved bindings and incoming edges.
    """
    if node.kind == "graph_runner.workflow":
        from backend.workflow.canvas import dependencies as workflow_dependencies
        return workflow_dependencies(node)
    if node.kind == "mcp_connect.tool":
        from graphlink_plugins.mcp_connect import core
        return core.dependencies(document, node) if core.configured(node) else ()
    if isinstance(node.state, ModelState):
        return (node.state.model_binding.source_id,)
    if isinstance(node.state, NoteState):
        if node.state.model_text_input is not None:
            return (node.state.model_text_input.source_id,)
        if node.state.text_input_source_id:
            return (node.state.text_input_source_id,)
    from backend.domain.table_workflows import table_output
    output = table_output(node)
    return (output.source_id,) if output is not None else ()


def assert_acyclic(
    document: SceneDocument, node_id: str, *,
    proposed_sources: tuple[str, ...] | None = None,
    cycle_message: str = "The source graph contains a dependency cycle.",
    max_depth: int | None = None,
    require_sources: bool = False,
) -> None:
    """Check the reachable typed graph without evaluating or changing any node.

    The optional root inputs represent an uncommitted binding edit. An active
    path detects back edges; completed nodes may be shared by multiple inputs.
    An explicit stack avoids Python recursion on long chains. Missing upstream
    references remain the responsibility of the relevant input validator unless
    the caller requires them here.
    """
    active: set[str] = set()
    visited: set[str] = set()
    pending = [(node_id, False, 0)]
    while pending:
        current, exiting, depth = pending.pop()
        if exiting:
            active.remove(current)
            visited.add(current)
            continue
        if current in active:
            raise SceneError(cycle_message)
        if not current or current in visited:
            continue
        node = document.nodes.get(current)
        if node is None:
            if require_sources:
                raise SceneError("The input source no longer exists.")
            continue
        if max_depth is not None and depth > max_depth:
            raise SceneError("The MCP input chain exceeds the supported depth.")
        active.add(current)
        pending.append((current, True, depth))
        parents = proposed_sources if current == node_id and proposed_sources is not None else dependencies(document, node)
        pending.extend((parent, False, depth + 1) for parent in reversed(parents))
