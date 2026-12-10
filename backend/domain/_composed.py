"""What every backend/domain mixin relies on SceneDocument to provide.

BranchOps, GroupOps, LayoutOps and CommandOps are mixins, not standalone
types: each is composed exactly once, by
`class SceneDocument(BranchOps, GroupOps, LayoutOps, CommandOps)` in
backend/domain/graph.py. They freely use `self.nodes`, `self.edges`,
`self.command_log` and a handful of SceneDocument's own methods - correct at
runtime, and invisible to a type checker looking at one mixin in isolation.

Without a declared contract between a mixin and its composing class, type
checkers cannot verify shared attributes in isolation. This declaration
makes the contract explicit without affecting runtime behaviour.

Same shape, and same fix, as settings_store/_composed.py's
SettingsManagerParts. See that module's docstring for the full reasoning.

EVERYTHING HERE IS TYPE_CHECKING-ONLY. At runtime this class is empty, so
inheriting it adds no attributes, no methods and no `__init__` - the real
implementations still come from SceneDocument's own body and from the
mixins themselves. It declares what the composed object has; it is never a
second source of it.
"""

from __future__ import annotations

import itertools
from collections import deque
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.domain.model import SceneEdge, SceneNode
    from backend.domain.investigation import InvestigationState


class SceneDocumentParts:
    """Type-only declaration of the composed SceneDocument's shared surface.

    Every mixin in this package inherits it. CommandOps supplies
    command_log/redo_stack itself and consumes the rest, exactly as
    PersistenceOps does in settings_store - a mixin both providing and
    consuming is normal here.
    """

    if TYPE_CHECKING:
        investigation: InvestigationState | None
        # Core graph state, held on SceneDocument itself.
        nodes: dict[str, SceneNode]
        edges: dict[str, SceneEdge]
        image_assets: dict[str, Any]
        measured_sizes: dict[str, Any]
        pins: Any
        _counter: itertools.count

        # Scalars held on SceneDocument that the mixins both read and
        # write. Without these BranchOps infers `str` from its own first
        # assignment and then rejects the `= None` two lines later, which
        # is how a field declared `str | None` on SceneDocument itself
        # produced an error on SceneDocument's own declaration. CommandOps
        # snapshots and restores the two chat pointers through this same
        # declaration (commands.py's ChatPointers).
        last_chat_node_id: str | None
        final_deliverable_node_id: str | None
        current_chat_id: int | None

        # The undo/redo command layer (CommandOps' own, consumed by siblings).
        command_log: deque
        redo_stack: list
        _composite_depth: int
        _composite_buffer: list

        # SceneDocument methods the mixins call across the composition.
        def connect(self, source: str, target: str) -> SceneEdge: ...

        def set_edge_role(self, edge_id: str, role: str) -> None: ...

        def _branch_parent_edge(self, node_id: str) -> SceneEdge | None: ...

        def remove_nodes(self, node_ids: list[str]) -> None: ...

        # ConversationalOps' own, consumed by VisualOps' generated-image
        # reply. Declared with the real signature, not a *args hedge: the
        # implementation is now a sibling mixin the checker can read, so an
        # inexact declaration here would be an incompatible-override error
        # rather than the useful fiction it was while the body lived in
        # SceneDocument itself.
        def add_note(self, x: float, y: float, *, is_system_prompt: bool = False, is_summary_note: bool = False) -> SceneNode: ...

        def add_chart_node(
            self, x: float, y: float, parent_id: str | None, chart_type: str, chart_data: dict[str, Any], *, chart_error: str = "",
        ) -> SceneNode: ...

        def add_artifact_node(self, x: float, y: float, parent_id: str | None) -> SceneNode: ...

        def add_chat_node(
            self, x: float, y: float, content: str, is_user: bool,
            parent_id: str | None = None,
            content_parts: list[dict[str, Any]] | None = None,
        ) -> SceneNode: ...

        def adopt_pending_system_prompt(self, root_id: str) -> SceneEdge | None: ...

        def node_footprint(self, node: SceneNode) -> tuple[float, float]: ...

        def organize_layout(self) -> None: ...

        def _organize_groups(self) -> None: ...

        def place_root(self, kind: str) -> tuple[float, float]: ...

        def place_child(
            self, parent_id: str | None, kind: str, *, prefer: str = "below",
        ) -> tuple[float, float]: ...

        def _recompute_group_bounds(self, node_id: str) -> None: ...

        def _recompute_affected_group_bounds(
            self, touched_ids: set[str], *, include_touched_groups: bool = False,
        ) -> bool: ...

        def _bbox_of_members(
            self, item_ids: list[str],
        ) -> tuple[float, float, float, float]: ...

        def _reaches(self, start: str, goal: str) -> bool: ...

        def _detach_node_from_membership(self, node_id: str) -> None: ...
