"""ADR-014 stage 14.1: the Plugin SDK - manifest format, discovery, and the
host API v1 (`HostContext`) a third-party plugin's `register()` call
receives.

Two context objects, mirroring ADR-007's `ToolRegistry.register()` (trusted
caller, once) vs. `RunContext` (per-invocation) split (backend/tools.py):

- `HostContext` is constructed fresh per plugin, once, at DISCOVERY time -
  before any `SceneDocument`/bus/notifications exist for a real session, so
  it deliberately holds none of those. A plugin's `register()` call uses it
  only to declare capabilities (register_node_kind/register_picker_entry/
  register_intent).
- `PluginRunContext` is handed to a `NodeFactory`/intent handler at CALL
  time, per invocation - the SDK's analog of `RunContext`.

Discovery is LAZY + MEMOIZED (by resolved plugins_root path), first
triggered from inside `backend/plugins.py`'s `register_plugins()` - never
from `create_app()`/`backend/app.py` directly, since that constructor runs
"dozens of times per pytest run" (its own comment) and eager discovery
there would re-glob/re-import/re-run every plugin's `register()` on every
test's app construction.

Node kinds are namespaced automatically as `f"{plugin_id}.{kind}"` - no
built-in kind string contains ".", so a namespaced kind can never literally
collide with one; no reserved-kind blocklist is needed. `requires_parent`
is v1-only-True: `PluginPicker.tsx`'s `executePlugin(name, parentId)` wire
call carries no x/y for a parentless node to spawn at.

DEVIATION from the design's own sketch, recorded here (RESOLVED at stage
14.4, see below): the design's own text said a plugin's `HostContext.
register_intent()`-declared custom intent would be "wired at
SESSION-ACTIVATION time" onto the bus, one live registration per declared
intent. That collided with a real, pre-existing, deliberately hard-locked
invariant - tests/test_undo_classification_gate.py (ADR-010 close-out)
requires every `bus.register_intent()` call under backend/ to use a
source-literal `(topic, intent)` pair, so every mutating action can be
enumerated in one static, hand-reviewed undo A/B table. A plugin-declared
intent name is inherently dynamic (unknown until a third-party plugin -
living outside backend/, invisible to that gate's own scan regardless - is
discovered at runtime), so it can never be a fixed table entry by
construction. Stage 14.1 left this activation step deliberately undone,
scoped to stage 14.4 (plugin scope/consent) as the natural adjacent-
governance decision rather than made unilaterally here.

Stage 14.4 resolved it with ONE new static (topic, intent) pair instead of
one-per-declared-intent: `("app-plugins", "invokePluginIntent")`
(backend/plugins.py) looks up the real target DYNAMICALLY at call time from
`PluginRegistry.intents` and grant-checks (SettingsManager.
get_plugin_grants) before dispatch - see
`_invoke_discovered_plugin_intent`'s own docstring for the full mechanism.
`HostContext.register_intent()`/`PluginIntentSpec`/`PluginRegistry.intents`
are unchanged by this - still populated exactly as stage 14.1 built them.

ADR-014 STAGE 14.5 STATUS NOTES (out-of-process third-party execution):

- DEVIATION from the design's own sketch: the design described an
  out-of-process NodeKindSpec's `factory` wrapper closure as doing
  `asyncio.to_thread(worker_client.call, ...)`. The real, already-landed
  `_execute_discovered_plugin` (backend/plugins.py) calls `kind_spec.
  factory(...)` SYNCHRONOUSLY, inside a plain zero-arg `_mutator` closure
  passed to `SceneDocument.record_command` - never awaited, never inside
  `asyncio.to_thread` itself. Wrapping the RPC call in `asyncio.to_thread`
  would require `_mutator`/`record_command` to become async too, which
  the design's own "ZERO changes needed to _execute_discovered_plugin"
  requirement forbids. `PluginWorkerClient.call()` is therefore a plain
  synchronous, blocking method (mirroring McpStdioClient's own private
  `_call`, not its `async def _handler` wrapper) - see PluginWorkerClient's
  own class-level comment block for the full reasoning and the accepted
  consequence (an out-of-process factory call blocks the event loop for its
  RPC round-trip, exactly as an in-process third-party factory already can
  today via the same synchronous call site).
- Confirmed TRUE, not just assumed: `_execute_discovered_plugin` needed
  ZERO changes for out-of-process plugins to work - `kind_spec.factory` is
  called with the exact same 3-argument signature regardless of whether it
  is a direct Python function or an RPC-backed wrapper closure
  (_make_worker_factory below), and the stage-14.4 grant gate
  (SettingsManager.get_plugin_grants(), checked BEFORE `kind_spec.factory`
  ever runs) applies identically either way - see backend/tests/
  test_plugin_worker.py's own "D" section for the empirical proof.
- Out-of-process v1 simplification versus the in-process serialize/
  deserialize hook contract: an out-of-process plugin's own NodeState
  subclass, if any, needs NO explicit serialize/deserialize hook - the
  worker (backend/plugin_worker.py) auto-serializes it via
  `dataclasses.asdict()`, and the host wraps the resulting plain dict in a
  single generic `GenericPluginState` (below) with generic serialize/
  deserialize hooks wired onto EVERY out-of-process NodeKindSpec uniformly
  - there is no unserializable callable to avoid shipping across the RPC
  boundary the way an in-process factory function itself is unserializable,
  so requiring one here would be pure ceremony.
- What is NOT enforced, stated plainly (matching stage 14.4's own honesty
  about its grant gate): this is a process boundary against the WORKER
  reading the HOST's secrets/state (proven empirically - a planted
  GRAPHLINK_OPENAI_API_KEY is genuinely absent from the worker's own
  os.environ). It is NOT a general-purpose security sandbox - a plugin's
  own code, once running inside its worker, can still make outbound network
  calls, write files, or do anything else a plain Python process can do on
  this machine, bounded only by graphlink_execution_guard's resource caps
  (memory, active-process count), never by capability. See ADR-014 stage
  14.5's own "what 14.5 does NOT do" scope note for the full boundary.

See doc/adr/ADR-014 stage 14.1's design for the full rationale (private,
not part of this repo)."""

from __future__ import annotations

import asyncio
import collections
import importlib.util
import json
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

# Python 3.12+ is the documented and package-declared floor; tomllib is
# available from the standard library on every supported interpreter.
import tomllib

from backend.canvas import SceneDocument, SceneNode
from backend.domain.node_states import NodeState
from backend.notifications import NotificationState
from backend.packaging_resources import resolve_plugins_dir
# ADR-014 stage 14.4: reused, never re-declared - a plugin manifest's
# [scopes].grants entries are validated against the SAME closed vocabulary
# backend/tools.py's ToolRegistry already gates real tool calls with, so
# "graph.mutate" means the same thing whether it is a plugin's self-reported
# manifest checklist or a tool-call's enforced scope set.
from backend.tools import KNOWN_SCOPES
# ADR-014 stage 14.5: the SAME resource-cap/env-allowlist primitives
# PythonREPL/VirtualEnvSandbox already wrap their own subprocesses with
# (graphlink_execution_guard.py, graphlink_process_env.py) - reused exactly,
# never reinvented, for the out-of-process plugin worker's own Popen call.
# See PluginWorkerClient.connect's own docstring for the full call-order
# contract these two enforce together.
from graphlink_execution_guard import spawn_guarded_subprocess, assign_guarded_subprocess, ExecutionResourceGuard, create_execution_guard
# ADR-021 stage 21.4: a plugin intent's declared args_schema is a
# dataclass, described and validated with the SAME ADR-003 machinery
# every wire payload already uses - not a second, plugin-only scheme.
from graphlink_wire_schema import json_schema_for, validate_payload
from graphlink_process_env import safe_subprocess_env

logger = logging.getLogger(__name__)

SDK_API_VERSION = 1
MAX_PLUGIN_STATE_BYTES = 1024 * 1024
MIN_COMPATIBLE_SDK_API_VERSION = 1
MANIFEST_FILENAME = "plugin.toml"
DEFAULT_PLUGINS_ROOT = resolve_plugins_dir()
# ADR-014 stage 14.5: the repo root - one level above backend/, the SAME
# base DEFAULT_PLUGINS_ROOT above is itself derived from. Passed as `cwd=`
# to the worker subprocess's own Popen call so `python -m backend.
# plugin_worker` resolves the `backend` package via cwd-insertion into
# sys.path (Python's own documented -m behavior), regardless of whatever
# directory the HOST process itself happens to be running from (a pytest
# run's cwd is not guaranteed to be the repo root) or whether this package
# is pip-installed at all.
_REPO_ROOT = Path(__file__).resolve().parent.parent

# ADR-014 stage 14.5: the [runtime].isolation closed vocabulary - "in-process"
# (the default, and the ONLY value every plugin shipped before this stage
# implicitly had) or "out-of-process" (this stage's new opt-in). Anything
# else is a discovery-time PluginRegistrationError, same fail-soft
# per-plugin-skip posture as every other malformed-manifest case.
KNOWN_RUNTIME_ISOLATION = frozenset({"in-process", "out-of-process"})

_ID_PATTERN = re.compile(r"[a-z0-9_]+")

# Both halves of an entry_point ("<module>:<callable>"). The module half is
# interpolated straight into a filesystem path - `plugin_dir / f"{module}.py"`
# in _import_entry_module - and that file is then EXECUTED, so it has to be a
# bare module name and nothing else. Validating only the ":" split (all this
# used to do) let a manifest say `entry_point = "../../../evil:register"`,
# which resolves and executes a .py file OUTSIDE the plugin's own directory,
# in the host process. A single path separator, drive letter, or ".." is the
# whole exploit, so the allowlist is deliberately narrow: a leading letter or
# underscore followed by word characters, which is what every real plugin
# already uses ("plugin"). The callable half must likewise be a plain Python
# identifier - it is fed to getattr on the imported module.
_ENTRY_POINT_PART_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class PluginRegistrationError(Exception):
    """Raised for one plugin's own malformed manifest, bad register() call,
    or a picker-name collision. Always raised at DISCOVERY time, never at
    request-handling time. discover_plugins() catches this (and any other
    exception a plugin's own register() raises) PER PLUGIN and skips just
    that one - a bad plugin.toml must never take down every other plugin
    or the app itself."""


@dataclass(frozen=True)
class PluginManifest:
    """The parsed, validated shape of one plugin's plugin.toml [plugin]
    (+ optional [frontend]) table."""

    id: str
    name: str
    version: str
    sdk_api_version: int
    entry_point: str
    description: str
    view: str  # always "generic" in this stage; validated at load
    source_dir: Path
    # ADR-014 stage 14.4: the plugin's SELF-REPORTED declared-scope checklist
    # from an optional [scopes] table - a subset of backend.tools.KNOWN_SCOPES
    # (reused, never re-declared), validated at discovery time so an unknown
    # scope string fails this ONE plugin's load, same fail-soft per-plugin
    # skip as every other manifest error. Omitting [scopes] entirely yields
    # frozenset() here - NOT the same as "trusted": this stage has no way to
    # verify a plugin's code actually stays within what it declares (real
    # capability sandboxing is stage 14.5's job, out-of-process execution);
    # this field only feeds the Settings grants list's read-only "scopes"
    # column and the discovery-time validation above. The separate, actually
    # enforced gate - "has the user granted this plugin at all" - lives in
    # SettingsManager.get_plugin_grants()/set_plugin_grant(), consulted by
    # backend/plugins.py's _execute_discovered_plugin BEFORE any factory
    # call, not here.
    scopes_grants: frozenset[str] = frozenset()
    # ADR-014 stage 14.5: "in-process" (the default - discover_plugins()
    # imports the plugin's own module directly into the HOST process, byte-
    # identical to every plugin's behavior before this stage) or
    # "out-of-process" (discover_plugins() instead spawns a resident worker
    # subprocess - backend/plugin_worker.py - and never imports this
    # plugin's code into the host at all). See KNOWN_RUNTIME_ISOLATION's own
    # comment and _discover_out_of_process_plugin's docstring for the full
    # mechanism this opts into.
    runtime_isolation: str = "in-process"
    passive_node_kinds: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PluginNodeSeed:
    """What a plugin's NodeFactory returns - the kind-specific slice of a
    new node. Position, id, kind, and the parent edge are ALL host-decided
    (SceneDocument.add_plugin_node) so a v1 factory cannot get positioning
    or id-minting wrong; only title/content/state are its job.

    'state' IS the real ADR-002 seam: a plugin MAY define its own dataclass
    subclassing NodeState in its own module and pass an instance here,
    exactly like the built-in per-kind dataclasses attach to
    SceneNode.state. This works TODAY for the live session: WS updates and
    undo/redo both operate on the live/deepcopied SceneNode object, which
    is kind-agnostic (record_command's snapshot is
    copy.deepcopy(self.nodes[nid]) - no isinstance check anywhere).

    ADR-014 stage 14.2 closed the two gaps this docstring used to name here
    (live-wire visibility beyond title/content, and save/reload dropping the
    node entirely): a plugin that wants either now passes `serialize`/
    `deserialize` to `HostContext.register_node_kind` - see that method's own
    docstring and NodeKindSpec's own fields."""

    title: str
    content: str = ""
    state: NodeState | None = None


@dataclass
class GenericPluginState(NodeState):
    """ADR-014 stage 14.5: the host-side stand-in for an OUT-OF-PROCESS
    plugin's PluginNodeSeed.state. An out-of-process plugin's own NodeState
    subclass (if it declares one, e.g. counter_node's real CounterState) is
    defined inside the WORKER subprocess and can never be imported by the
    host - the host importing third-party code at all, for an
    out-of-process plugin, is exactly the thing this stage's isolation
    property forbids. So instead of a typed subclass, the host wraps
    whatever plain, JSON-safe dict the worker's invoke_factory response
    carried under "state" (backend/plugin_worker.py auto-serializes a
    dataclass instance via dataclasses.asdict() on the worker side - no
    explicit serialize/deserialize hook is required of an out-of-process
    plugin author, unlike the in-process contract, since there is no
    unserializable callable to avoid shipping across the RPC boundary here).

    _out_of_process_state_serialize/_out_of_process_state_deserialize below
    are the two generic (never per-plugin) hooks wired onto EVERY
    out-of-process NodeKindSpec by _discover_out_of_process_plugin - so this
    class's own `data` dict IS both the live-wire pluginState payload and
    the persisted save-file plugin_state payload, unchanged, exactly
    mirroring NodeSerializeHook's existing dual call-site contract."""

    data: dict = field(default_factory=dict)


def _out_of_process_state_serialize(node: SceneNode) -> dict:
    if isinstance(node.state, GenericPluginState):
        return dict(node.state.data)
    return {}


def _out_of_process_state_deserialize(data: dict) -> "NodeState | None":
    return GenericPluginState(data=dict(data)) if data else None


NodeFactory = Callable[[SceneDocument, "PluginRunContext", str], PluginNodeSeed]
PluginIntentHandler = Callable[..., Any]  # (document, run_ctx, *args) -> Any; sync or async
# ADR-014 stage 14.2: the generic persistence/wire seam. `NodeSerializeHook`
# is reused for BOTH the live WS wire's pluginState field (backend/domain/
# graph.py's _node_wire, via SceneDocument.plugin_node_serializers - see that
# field's own comment for why the domain layer consults a plain dict of
# callables rather than importing this module) AND the persisted save file's
# "plugin_state" key (backend/session_save.py) - one function a plugin author
# writes once, read from two different call sites for two different
# purposes. `NodeDeserializeHook` is the save-side-only mirror (there is no
# live-wire equivalent to deserialize INTO - the wire is write-only from the
# backend's perspective).
NodeSerializeHook = Callable[[SceneNode], "dict[str, Any]"]
NodeDeserializeHook = Callable[["dict[str, Any]"], "NodeState | None"]


@dataclass(frozen=True)
class PluginRunContext:
    """Per-invocation services. The dispatcher checks consent before entry.

    Async handlers can check it again immediately before committing a result
    or using data from another plugin.
    """

    plugin_id: str
    notifications: NotificationState
    # Where a PARENTLESS node should be created, in scene coordinates. The
    # picker sends the viewport's own center with every executePlugin call,
    # so a plugin registered with requires_parent=False has a real,
    # host-decided place to spawn - the gap that made requires_parent=False
    # unrepresentable in v1 and, with it, forced every plugin (System Prompt
    # included) to demand a pre-existing selected node before it could run.
    # None only when a host constructs a context outside the picker path;
    # parentless creation falls back to the origin in that case.
    spawn_x: float | None = None
    spawn_y: float | None = None
    is_plugin_granted: Callable[[str], bool] | None = None
    # Trusted in-process jobs settle on the event loop and publish a scene update
    # even when the requesting socket disconnects before completion.
    run_background_scene_job: Callable[[Awaitable[None]], None] | None = None


@dataclass(frozen=True)
class NodeKindSpec:
    plugin_id: str
    kind: str  # ALREADY namespaced: f"{plugin_id}.{local_kind}"
    factory: NodeFactory
    # False = creatable with nothing selected, spawned at the picker's
    # reported viewport center (PluginRunContext.spawn_x/spawn_y).
    requires_parent: bool
    # ADR-014 stage 14.2: OPTIONAL persistence/wire hooks - see
    # HostContext.register_node_kind's own docstring for the full contract.
    # A plugin that passes neither still gets its node's universal title/
    # content/is_collapsed fields persisted and reloaded (session_save.py's
    # own generic fallback default) - these two are strictly for a plugin's
    # OWN NodeState subclass fields, beyond that baseline.
    serialize: NodeSerializeHook | None = None
    deserialize: NodeDeserializeHook | None = None
    # In-process plugins may present a richer wire schema than they persist.
    serialize_saved: NodeSerializeHook | None = None
    externalize_state: bool = False


@dataclass(frozen=True)
class SciencePickerOperation:
    id: str
    title: str
    description: str
    input_kinds: tuple[str, ...]


@dataclass(frozen=True)
class PickerEntrySpec:
    plugin_id: str
    name: str  # the picker label AND executePlugin's dispatch key - same
    # name-doubles-as-key contract every built-in already uses
    description: str
    category: str
    node_kind: str  # references a NodeKindSpec.kind, same plugin
    science_operations: tuple[SciencePickerOperation, ...] = ()


@dataclass(frozen=True)
class PluginIntentSpec:
    plugin_id: str
    name: str  # local name; namespaced at session-wiring time as
    # f"plugin:{plugin_id}:{name}"
    handler: PluginIntentHandler
    args_schema: "type | None" = None
    # ADR-021 stage 21.4: the JSON Schema for args_schema, when the dataclass
    # TYPE itself is not available in this process. That is exactly the
    # out-of-process case: the host never imports a sandboxed plugin's
    # module, so it cannot hold its dataclass - but it still needs the schema
    # to describe the tool to the model. The worker sends the schema up at
    # get_registrations time and validates/constructs on its own side, where
    # the real type does live. In-process specs leave this None and derive
    # the schema from args_schema directly (see intent_input_schema).
    args_json_schema: "dict | None" = None
    expose_to_builder: bool = True


@dataclass(frozen=True)
class PluginSceneUpdate:
    """A successful synchronous scene edit that needs publishing to subscribers."""

    result: dict


@dataclass(frozen=True)
class OpenPluginPanel:
    """A built-in picker action can open an existing panel without editing the graph."""

    panel: Literal["graph-runner"]


# A picker handler returns a node ID, a panel to open, or None after a notification.
BuiltinActionHandler = Callable[
    [SceneDocument, PluginRunContext, "str | None"], "str | OpenPluginPanel | None"
]


def make_simple_child_node_handler(
    *, command_type: str, warning_suffix: str, create: Callable[[SceneDocument, str], SceneNode],
    create_standalone: "Callable[[SceneDocument, float, float], SceneNode] | None" = None,
) -> BuiltinActionHandler:
    """Factory for the one BuiltinActionHandler shape shared, byte-for-byte
    apart from three call-site-specific values, by 6 of the 7 register_
    builtin_plugin migrations (plugins/artifact, code_sandbox,
    conversation_node, gitlink, html_renderer, web_research - every one
    EXCEPT plugins/system_prompt, whose branch-root-walk/dedup/reversed-edge
    shape is genuinely its own, per that plugin's own docstring): validate
    parent_node_id against document.nodes, show a warning and return None if
    it's missing/stale, otherwise run 'create' inside one record_command
    call and return the created node's id.

    'command_type' is the record_command command_type string (e.g.
    "pluginArtifact"). 'warning_suffix' completes "Please select a valid
    node to branch from before adding {warning_suffix}." - each call site's
    original wording (e.g. "an Artifact node", "a Web Node") is preserved
    verbatim, not derived from 'name', since at least one (Web Research's
    "a Web Node") intentionally does not match its picker label. 'create' is
    called as create(document, parent_node_id) INSIDE record_command's
    zero-arg closure and must return the created SceneNode - callers close
    over document.place_child(...)'s own kind string and any extra
    positional args their add_*_node factory needs (e.g. html_renderer's
    empty initial html_content).

    'create_standalone' opts a plugin into being creatable with NOTHING
    selected. Five of the six kinds using this factory never read the
    parent's content at all - parent_node_id is only a place_child anchor
    and an edge - so requiring a selection was a positional convenience
    dressed up as a dependency, and it made the whole picker a dead end on
    an empty canvas. When it is provided and no valid parent is selected,
    it is called as create_standalone(document, x, y) with the viewport
    centre the picker reported (PluginRunContext.spawn_x/spawn_y) and the
    created node is left unconnected. Omit it and the parent stays
    genuinely required - html_renderer does, because it really does seed
    its content from document.nodes[parent_node_id].content."""

    def _execute(
        document: SceneDocument, run_ctx: PluginRunContext, parent_node_id: "str | None",
    ) -> "str | None":
        if not parent_node_id or parent_node_id not in document.nodes:
            if create_standalone is None:
                run_ctx.notifications.show(
                    f"Please select a valid node to branch from before adding {warning_suffix}.",
                    "warning",
                )
                return None
            x = float(run_ctx.spawn_x or 0.0)
            y = float(run_ctx.spawn_y or 0.0)
            node, _command = document.record_command(
                command_type, "user",
                lambda: create_standalone(document, x, y),
                node_ids=[],
            )
            return node.id
        node, _command = document.record_command(
            command_type, "user",
            lambda: create(document, parent_node_id),
            node_ids=[parent_node_id],
        )
        return node.id

    return _execute


@dataclass(frozen=True)
class BuiltinActionSpec:
    plugin_id: str
    name: str  # the picker label AND executePlugin's dispatch key - same
    # name-doubles-as-key contract PickerEntrySpec already uses
    description: str
    category: str
    handler: BuiltinActionHandler
    # Mirrors PluginNodeKindSpec.requires_parent: False lets the picker run
    # this action with nothing selected. The handler still owns its own
    # validation - the host only stops gating the call on a parent id.
    requires_parent: bool = True


# SECURITY-FIX: register_builtin_plugin (below) attaches a picker action that
# _execute_discovered_plugin runs UN-gated by any install-time grant and that
# is INVISIBLE in Settings > Plugins - deliberately, because the docstring's
# stated purpose is migrating the 7 pre-SDK first-party built-ins without
# renaming their shipped kind strings (PLAN-2026-08-24 H5 retired the 8th,
# Py-Coder - see backend/plugins.py's own _BUILTIN_PICKER_ORDER comment).
# But the method is public on the same HostContext every plugin's register()
# receives, and nothing restricted it to first-party callers: a third-party
# plugin could call it and thereby run its handler with the live
# SceneDocument on every picker click, with no consent prompt and no row in
# the consent UI. The hatch is now restricted to exactly the first-party
# plugin ids that legitimately use it (grep-confirmed: these are the only
# plugins/ packages that call register_builtin_plugin); any other plugin_id
# calling it is a discovery-time PluginRegistrationError, which is caught and
# surfaced as a load error rather than run. Review Lens ("review_lens") is
# the one post-migration addition: a first-party kind (code_review) with
# hand-written domain/wire/persistence code, so the generic auto-namespaced
# path would mint a second-class kind for zero benefit - the same rationale
# as the original 7.
_BUILTIN_HATCH_ALLOWED_PLUGIN_IDS = frozenset({
    "artifact", "code_sandbox", "conversation_node", "gitlink",
    "html_renderer", "system_prompt", "web_research", "review_lens", "fal_media", "graph_runner",
    "browser_agent",
})


class HostContext:
    """Constructed fresh per plugin, once, at discovery time - NEVER shared
    across plugins, so plugin_id provenance is free on every call and one
    plugin can never see or mutate another's declarations. Holds no
    bus/document/notifications: those don't exist yet at discovery time."""

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self._node_kinds: dict[str, NodeKindSpec] = {}  # namespaced kind -> spec
        self._picker_entries: dict[str, PickerEntrySpec] = {}  # display name -> entry
        self._builtin_actions: dict[str, BuiltinActionSpec] = {}  # display name -> spec
        self._intents: list[PluginIntentSpec] = []

    def register_node_kind(
        self,
        kind: str,
        factory: NodeFactory,
        *,
        requires_parent: bool = True,
        serialize: NodeSerializeHook | None = None,
        deserialize: NodeDeserializeHook | None = None,
        serialize_saved: NodeSerializeHook | None = None,
        externalize_state: bool = False,
    ) -> None:
        """Registers 'factory' as this plugin's creation primitive for
        'kind'. The kind actually stored (and later stamped onto
        SceneNode.kind) is namespaced as f"{plugin_id}.{kind}" - a
        structural guarantee, not just convention: no built-in kind string
        contains ".", so a namespaced kind can never literally collide with
        one, and no separate reserved-kind blocklist is needed.

        `requires_parent=False` registers a kind that can be created on an
        empty canvas with nothing selected. It was rejected outright in v1
        because executePlugin's wire call carried no x/y, leaving a
        parentless node with no host-decided place to spawn; the call now
        carries the viewport center, surfaced to the factory as
        PluginRunContext.spawn_x/spawn_y, so the position exists and the
        restriction is gone. The factory is invoked with parent_node_id=None
        in that case, and the created node is left unconnected.

        ADR-014 stage 14.2: 'serialize'/'deserialize' are the OPTIONAL
        generic persistence/wire seam for a plugin's own NodeState subclass
        (the "'state' IS the real ADR-002 seam" seam PluginNodeSeed's own
        docstring names). Neither is required - a plugin with no state
        (like plugins/hello_node/, which fits its one string in `content`)
        passes neither and its node's title/content/is_collapsed still
        round-trips through save/reload via session_save.py's generic
        fallback default; a plugin WITH real state opts in to round-trip it
        too:
          - serialize(node) -> dict: called with the live SceneNode both by
            backend/domain/graph.py's _node_wire (the live WS wire's
            pluginState field - see SceneDocument.plugin_node_serializers'
            own comment for why THAT call site is wired separately, from
            outside this class, to keep the domain layer import-free of
            this module) and by backend/session_save.py (the persisted
            "plugin_state" key). Must return a plain, JSON-serializable
            dict - session_save.py drops (never crashes on) a dict that
            isn't; the live-wire path coerces every value through str()
            regardless (SceneNodeRow.pluginState is dict[str, str], the
            same "narrowest accurate supertype under a closed schema
            generator" precedent already established by ResearchResultRow.
            providerSnapshot - see contracts/graphlink_scene_payload.py).
          - deserialize(data) -> NodeState | None: the save-side-only
            mirror, called by backend/session_load.py with whatever dict
            serialize(node) most recently produced, to reconstruct the
            plugin's own NodeState subclass instance. A raised exception
            here is caught by the caller - the node still restores with
            its title/content, just without its extra state - never a
            failed load.

        In-process plugins can supply serialize_saved(node) for compact disk
        state and externalize_state=True for content-addressed JSON above the
        inline threshold. PersistedPluginState carries this compact data
        through grant revocation without invoking either serializer. If the
        asset is unavailable at load, its reference is retained on this state.
        """
        if not kind or not all(c.isalnum() or c == "_" for c in kind):
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": invalid node kind "{kind}" '
                f'(must be non-empty, letters/digits/underscore only)'
            )
        namespaced = f"{self.plugin_id}.{kind}"
        if namespaced in self._node_kinds:
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": node kind "{kind}" already registered'
            )
        self._node_kinds[namespaced] = NodeKindSpec(
            plugin_id=self.plugin_id, kind=namespaced, factory=factory,
            requires_parent=requires_parent,
            serialize=serialize, deserialize=deserialize,
            serialize_saved=serialize_saved, externalize_state=externalize_state,
        )

    def register_picker_entry(
        self, *, node_kind: str, name: str, description: str, category: str = "More Plugins",
        science_operations: tuple[SciencePickerOperation, ...] = (),
    ) -> None:
        """Adds one row to the Plugins picker. PluginPicker.tsx already
        renders whatever the "app-plugins" topic sends (fully data-driven,
        zero frontend change needed). 'node_kind' is the LOCAL kind string
        passed to register_node_kind - must already be registered BY THIS
        SAME plugin. 'category' matching one of backend/plugins.py's fixed
        _CATEGORY_META names joins that existing flyout; any other string
        (including the default "More Plugins") falls into the existing
        synthetic catch-all."""
        namespaced = f"{self.plugin_id}.{node_kind}"
        if namespaced not in self._node_kinds:
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": register_picker_entry references node_kind '
                f'"{node_kind}" but register_node_kind("{node_kind}", ...) was not called first'
            )
        if name in self._picker_entries:
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": picker entry "{name}" already registered by '
                f'this plugin'
            )
        self._picker_entries[name] = PickerEntrySpec(
            plugin_id=self.plugin_id, name=name, description=description,
            category=category, node_kind=namespaced, science_operations=science_operations,
        )

    def register_builtin_plugin(
        self, *, name: str, description: str, category: str, handler: BuiltinActionHandler,
        requires_parent: bool = True,
    ) -> None:
        """ADR-014 stage 14.3: the first-party migration escape hatch - lets
        a plugin's register() call attach a picker entry directly to an
        existing, already-rich SceneDocument mutator (e.g.
        add_web_research_node) rather than going through register_node_kind/
        PluginNodeSeed/add_plugin_node's generic, auto-namespaced wire
        format. Exists ONLY to migrate the 7 pre-SDK built-in picker actions
        onto real plugin packages under plugins/ without renaming their
        already-shipped, already-persisted kind strings (web_research,
        gitlink, code_sandbox, html, artifact, conversation, note) -
        renaming any of those would be an invasive, unnecessary breaking
        change across the frontend's NODE_TYPES map, the wire contract, and
        session_save.py/session_load.py's hand-written per-kind
        serializers, for zero benefit. A third-party plugin should almost
        always use register_node_kind/register_picker_entry instead; this
        method is NOT namespaced and performs NO validation of any kind
        (node existence, parent liveness, ...) - 'handler' is trusted to do
        exactly what it needs, including its own record_command call
        (with whatever command_type string it chooses), its own
        parent-validation notification text, and its own
        choice of result. Node actions return a node ID on success. Panel
        actions return OpenPluginPanel. A handler can also return None
        after showing a notification.

        'handler' is SYNC, not async - every one of the 7 branches this
        method replaces has a fully synchronous body (record_command's
        mutator is always a plain zero-arg closure); wrapping it in an
        async def would be needless ceremony this call path has no use for.
        The caller (backend/plugins.py's _execute_discovered_plugin) applies
        one uniform post-handler rule around every registered handler:
        publish "scene" if the handler returned a real id, else publish
        "notification" - matching every one of the 7 migrated branches'
        own "show warning, return None" vs "create/resolve, return id"
        shape, including System Prompt's dedup path (resolves an EXISTING
        note's id, creates nothing new, still publishes "scene").

        'name' is the picker label AND executePlugin's dispatch key - same
        name-doubles-as-key contract PickerEntrySpec already uses. Same-
        plugin name reuse (two register_builtin_plugin calls with equal
        'name' from ONE plugin) is an error, raised here; cross-plugin
        collisions (against every other plugin's register_picker_entry AND
        register_builtin_plugin names) are checked once, globally, by
        _merge_into_registry - not here, since a single HostContext never
        sees another plugin's declarations."""
        if self.plugin_id not in _BUILTIN_HATCH_ALLOWED_PLUGIN_IDS:
            # SECURITY-FIX: see _BUILTIN_HATCH_ALLOWED_PLUGIN_IDS above. A
            # third-party plugin must use register_node_kind /
            # register_picker_entry (both grant-gated and visible in
            # Settings), never this un-gated, consent-invisible first-party
            # migration hatch.
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": register_builtin_plugin is reserved for '
                f"first-party built-ins; use register_node_kind or "
                f"register_picker_entry instead."
            )
        if name in self._builtin_actions:
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": builtin action "{name}" already registered by '
                f"this plugin"
            )
        self._builtin_actions[name] = BuiltinActionSpec(
            plugin_id=self.plugin_id, name=name, description=description,
            category=category, handler=handler, requires_parent=requires_parent,
        )

    def register_intent(
        self, name: str, handler: PluginIntentHandler, *,
        args_schema: "type | None" = None,
        args_json_schema: "dict | None" = None,
        expose_to_builder: bool = True,
    ) -> None:
        """Declares one custom action beyond node creation. NOT used by the
        trivial demo plugin (node creation alone proves the loop) - included
        because ADR-014's own stage description names "node kind/intent/
        picker" as the three registration surfaces this stage's host API
        must offer. Stored in PluginRegistry.intents, namespaced at the
        REGISTRY layer as f"plugin:{plugin_id}:{name}" so two plugins each
        naming their own intent "run" can never collide. 'handler' is
        called as handler(document, run_ctx, *args) and may be sync or
        async.

        DEVIATION from the design's own sketch: live SessionBus wiring
        (actually dispatching this over the wire) is deliberately NOT done
        in stage 14.1 - see this module's own docstring for why (collides
        with tests/test_undo_classification_gate.py's hard-locked
        literal-(topic,intent) invariant). This method's registration-time
        behavior is fully real and tested regardless.

        ADR-014 review-fix: rejects a same-name duplicate from THIS SAME
        plugin, mirroring register_picker_entry/register_builtin_plugin's
        own duplicate-name guards immediately above - self._intents is a
        list (not a dict keyed by name) purely because two DIFFERENT
        plugins may legitimately each declare an intent named "run" (the
        registry namespaces by plugin_id, not this class), but a single
        plugin declaring "run" twice is always an authoring mistake, never
        legitimate. Left unguarded, a duplicate here would resolve
        (silently, to whichever entry happened first) at TWO downstream
        chokepoints: _invoke_discovered_plugin_intent's own next(...)
        lookup, and register_plugin_tools' ToolRegistry.register(), where
        it previously raised "Tool ... is already registered" and aborted
        registration for every plugin enumerated after the offender -
        see register_plugin_tools' own docstring (backend/plugins.py) for
        the belt-and-suspenders per-item isolation added there too."""
        if any(spec.name == name for spec in self._intents):
            raise PluginRegistrationError(
                f'plugin "{self.plugin_id}": intent "{name}" already registered by '
                f"this plugin"
            )
        self._intents.append(PluginIntentSpec(
            plugin_id=self.plugin_id, name=name, handler=handler,
            args_schema=args_schema, args_json_schema=args_json_schema, expose_to_builder=expose_to_builder,
        ))


_NO_ARGS_SCHEMA = {"type": "object", "properties": {}}


def intent_input_schema(spec: PluginIntentSpec) -> dict:
    """ADR-021 stage 21.4: the JSON Schema describing one intent's arguments,
    for the Builder tool spec that exposes it.

    Before 21.4 this was hardcoded to the empty object at the one call site
    (backend/plugins.py's register_plugin_tools) and `args_schema` was stored
    but read by nothing at all - so a plugin's action was invocable by the
    model but never parameterizable, which made a plugin tool close to
    useless as a tool.

    Three cases, in priority order: a pre-generated schema (out-of-process,
    where this process has no access to the plugin's own dataclass), a
    dataclass type (in-process, generated with the SAME ADR-003 machinery
    every wire payload uses), or no declared arguments at all - which stays
    exactly the empty object it always was, so an intent that never declared
    a schema behaves identically to before this stage."""
    if spec.args_json_schema is not None:
        return spec.args_json_schema
    if spec.args_schema is not None:
        return json_schema_for(spec.args_schema)
    return dict(_NO_ARGS_SCHEMA)


def build_intent_arguments(spec: PluginIntentSpec, arguments: dict) -> "tuple[tuple, list[str]]":
    """Validate a caller's raw argument dict against `spec` and turn it into
    the positional tail its handler is called with.

    Returns (args_tuple, errors). On success with a declared schema the tail
    is a single constructed dataclass instance, so a plugin author works with
    their own typed object rather than a bare dict. An intent with NO
    declared schema gets an empty tail - handler(document, run_ctx), byte-
    identical to the pre-21.4 call - and any arguments a model invented for
    it are rejected rather than silently dropped, since accepting them would
    teach the model that a call it got wrong had worked.

    Validation is only ever performed where the real dataclass lives: this
    function is called host-side for in-process specs and worker-side for
    out-of-process ones. It deliberately does NOT try to validate against a
    bare args_json_schema - a host holding only the schema forwards the raw
    dict to the worker, which owns the type and validates there."""
    if spec.args_schema is None:
        if arguments:
            return (), [
                f'intent "{spec.name}" takes no arguments, got '
                f"{sorted(arguments)}"
            ]
        return (), []
    errors = validate_payload(arguments, spec.args_schema)
    if errors:
        return (), errors
    return (spec.args_schema(**arguments),), []


def resolve_intent_call_args(
    spec: PluginIntentSpec, arguments: dict,
) -> "tuple[tuple, list[str]]":
    """The one place the in-process/out-of-process split is decided, so no
    caller has to re-derive it (and get the ORDER wrong: an out-of-process
    spec has args_schema=None, which build_intent_arguments would otherwise
    read as "declares no arguments" and reject every real call).

    Out-of-process: the host holds only the JSON schema, so the caller's raw
    dict is forwarded and the worker validates it against the real dataclass
    on its own side. In-process: validated and constructed here."""
    if spec.args_schema is None and spec.args_json_schema is not None:
        return (dict(arguments),), []
    return build_intent_arguments(spec, arguments)


@dataclass
class PluginLoadError:
    plugin_dir: str
    message: str


class _PendingWorkerReservation:
    """Revocation handle published BEFORE a consented worker can spawn.

    The launch thread owns connect()/registration, but the revoke thread may
    asynchronously request shutdown of the same client. The reservation
    prevents a late startup from spawning after revocation even if the
    asyncio.to_thread call has not yet reached the plugin's first instruction.
    Its own lock is never held through process IO.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._client: "PluginWorkerClient | None" = None

    def register(self, client: "PluginWorkerClient") -> bool:
        with self._lock:
            if self._cancelled:
                return False
            self._client = client
            return True

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def cancel(self) -> "PluginWorkerClient | None":
        """Set the cancellation bit without performing any blocking OS I/O.

        Called while holding the SDK registry lock to make unregister and
        revocation linearizable with the async task's publish step.
        """
        with self._lock:
            self._cancelled = True
            return self._client

    def revoke(self) -> None:
        client = self.cancel()
        if client is not None:
            # Close may wait for Popen/assign, outside both registry locks.
            client.close()


class PluginRegistry:
    def __init__(self) -> None:
        self.node_kinds: dict[str, NodeKindSpec] = {}  # namespaced kind -> spec
        self.picker_entries: dict[str, PickerEntrySpec] = {}  # display name -> entry
        self.builtin_actions: dict[str, BuiltinActionSpec] = {}  # display name -> spec
        self.intents: list[PluginIntentSpec] = []
        self.load_errors: list[PluginLoadError] = []
        # ADR-014 stage 14.4: plugin_id -> its own parsed manifest, populated
        # ONLY for a plugin that finished loading successfully (same
        # all-or-nothing posture as every other registry dict here - a
        # plugin whose merge collided never gets an entry either). The
        # Settings grants payload (backend/plugins.py's plugins_payload)
        # reads this for each non-built-in plugin's display name and
        # declared scopes list - the registry held no manifest at all before
        # this stage, since nothing needed one past discovery time.
        self.manifests: dict[str, PluginManifest] = {}
        # Metadata discovery is inert for third-party packages. Only bundled
        # first-party plugins and explicitly approved third-party plugins may
        # reach Python imports or worker startup. Track actual activation
        # separately from parsed manifests (which the grants UI must show).
        self.loaded_plugin_ids: set[str] = set()
        self.failed_plugin_ids: set[str] = set()
        # ADR-014 stage 14.5: plugin_id -> its RESIDENT worker subprocess
        # client, populated ONLY for a successfully-discovered
        # out-of-process plugin (see _discover_out_of_process_plugin's own
        # docstring for the spawn-once-at-discovery,
        # kept-alive-for-process-lifetime v1 lifecycle choice - a crashed
        # worker's plugin fails until the app restarts, not a live-reload
        # story). Empty for every registry whose plugins are all in-process
        # (the overwhelming common case, including every built-in and both
        # original demo plugins - neither hello_node nor counter_node opts
        # in). A caller that wants to release these subprocesses explicitly
        # (tests; a future app-shutdown hook) iterates this dict and calls
        # .close() on each - production code today has no such caller,
        # matching how backend/agents.py's own self._mcp_clients are never
        # explicitly closed either (both rely on OS process-exit cleanup, an
        # accepted gap ADR-007 stage 8.5 already ships with, not new here).
        self.worker_clients: dict[str, "PluginWorkerClient"] = {}
        # The session may be created on an active WebSocket event loop.
        # Third-party worker registration is staged off-thread, then
        # published into this registry on the loop. Retain tasks by id so
        # concurrent sessions/grant changes never start two workers.
        self.pending_worker_activations: dict[str, asyncio.Task[None]] = {}
        # A handle is registered by the launch thread before connect/Popen.
        # A revoke can terminate even a worker still awaiting registration.
        self.pending_worker_reservations: dict[str, _PendingWorkerReservation] = {}
        # Reserve a revoked plugin while the old worker shuts down, without
        # holding the global discovery lock through OS waits/pipe closures.
        self.draining_worker_ids: set[str] = set()
        # Cross-session re-grants wait outside the SDK lock for *all* revoke
        # callers to finish OS teardown. Concurrent revokes share one event.
        self.draining_worker_events: dict[str, threading.Event] = {}
        self.draining_worker_counts: dict[str, int] = {}

    def resolve_picker_name(self, name: str) -> "tuple[NodeKindSpec, PickerEntrySpec] | None":
        entry = self.picker_entries.get(name)
        if entry is None:
            return None
        return self.node_kinds[entry.node_kind], entry

    def resolve_builtin_action(self, name: str) -> "BuiltinActionSpec | None":
        """ADR-014 stage 14.3's lookup mirror of resolve_picker_name above -
        None for any name that isn't a registered builtin action (including
        one that IS a real picker_entries name; the two dicts are checked
        by the caller in whichever order it prefers, since _merge_into_
        registry already guarantees no name is ever in both)."""
        return self.builtin_actions.get(name)


# ---------------------------------------------------------------------------
# ADR-014 stage 14.5: out-of-process plugin worker client.
#
# PluginWorkerClient is the HOST side of a plugin worker subprocess - one
# instance per out-of-process plugin, spawned once at discovery time and
# kept resident for the process's lifetime (see PluginRegistry.
# worker_clients' own comment). It closely mirrors backend/mcp_client.py's
# McpStdioClient: newline-delimited JSON-RPC 2.0 over stdio, a reader thread
# pushing parsed dicts onto a queue.Queue, auto-incrementing integer id
# correlation, a _READER_CLOSED sentinel for "the worker's stdout closed
# unexpectedly." Reused as a direct template, not reinvented - the ONE real
# difference is that `call()` is a synchronous, blocking method (matching
# McpStdioClient's own private `_call`), never wrapped in `async def` here:
# the caller this stage actually has (an out-of-process NodeKindSpec's
# `factory` field, invoked synchronously inside backend/plugins.py's
# `_execute_discovered_plugin` -> `record_command` -> a plain zero-arg
# `_mutator` closure, never awaited) is itself fully synchronous by
# construction (NodeFactory = Callable[[SceneDocument, PluginRunContext,
# str], PluginNodeSeed], no `async` in that signature) - wrapping `call()`
# in `asyncio.to_thread` the way backend/mcp_client.py's own
# `_make_mcp_handler` does would require also making the wrapper factory
# `async def` and awaiting it, which would in turn require making
# `_mutator`/`record_command` async too. That is a real, deliberate
# DEVIATION from this stage's own design sketch (which described the
# wrapper closure as doing `asyncio.to_thread(...)`) - see this module's own
# stage-14.5 status notes for why the sketch's assumption did not match the
# real, already-landed `record_command` contract. The practical consequence:
# an out-of-process plugin's node-creation RPC round-trip blocks the event
# loop for its duration, exactly like an IN-PROCESS third-party plugin's
# factory already can today (that call is ALSO synchronous, ALSO inside the
# same `_mutator`) - this is not a new regression, just the same
# already-accepted architecture extended to a second call mechanism.
# ---------------------------------------------------------------------------

# A reader-thread sentinel distinct from any real JSON-RPC payload (a plain
# dict) - see McpStdioClient's own _READER_CLOSED for the identical
# reasoning; a fresh instance here rather than importing backend/
# mcp_client.py's, so this module has no import-time dependency on that one.
_WORKER_READER_CLOSED = object()

_DEFAULT_WORKER_TIMEOUT = 30.0

# Resident plugin output is untrusted, even for a user-approved plugin.
# The worker's Job Object limits do not cap allocations in the host's
# stdout reader, JSON decoder, stderr tail, or response queue.
_MAX_WORKER_FRAME_CHARS = 1_048_576
_MAX_WORKER_STDERR_CHUNK_CHARS = 4_096
_MAX_WORKER_PENDING_RESPONSES = 4


class PluginWorkerError(RuntimeError):
    """Raised for any plugin-worker-level failure: the subprocess failed to
    start, closed its output unexpectedly (crashed, or exited before
    responding), returned a JSON-RPC error response, or didn't respond
    within the configured timeout. Callers (discover_plugins() at discovery
    time, an RPC-backed factory/intent wrapper at call time) let this
    propagate as a plain exception - discover_plugins()'s existing per-
    plugin `except Exception` catches it at discovery time exactly like any
    other PluginRegistrationError; backend/app.py's existing WS intent
    dispatch catch-all (`except Exception` around `session.dispatch_intent`)
    catches it at call time exactly like any other handler bug - NEITHER
    needed a single new line of exception-handling code to cover this,
    since both were already generic, pre-existing infrastructure."""


class PluginWorkerClient:
    """One resident worker subprocess for ONE out-of-process plugin -
    construct, connect() once, then call() as needed, close() when done
    (app shutdown; a test's own teardown). Not reentrant across concurrent
    callers beyond the one in-flight-request-at-a-time serialization
    `_call_lock` already provides internally - matching McpStdioClient's own
    concurrency contract exactly."""

    def __init__(self, *, plugin_id: str, source_dir: Path, timeout: float = _DEFAULT_WORKER_TIMEOUT):
        self.plugin_id = plugin_id
        self.source_dir = source_dir
        self.timeout = timeout
        self._process: subprocess.Popen | None = None
        self._guard: ExecutionResourceGuard | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        # A bounded tail of the worker's stderr, drained continuously by its
        # own thread. Without a dedicated drainer, a worker that writes more
        # than the OS pipe buffer (~4 KiB on Windows, measured) to stderr
        # before we read it blocks on its own stderr write - and since stderr
        # is only ever read after stdout already closed, its stdout response
        # never arrives and call() hangs until the timeout on every request.
        # A traceback from an uncaught exception in plugin code is easily
        # that large. Mirrors McpStdioClient's own stderr drainer.
        self._stderr_tail: "collections.deque[str]" = collections.deque(maxlen=32)
        self._responses: "queue.Queue[Any]" = queue.Queue(maxsize=_MAX_WORKER_PENDING_RESPONSES)
        self._next_id = 0
        self._pending_id: int | None = None
        self._reader_error: str | None = None
        self._write_failed = False
        self._write_lock = threading.Lock()
        self._call_lock = threading.Lock()
        # close() is allowed from the revoke thread while connect() is
        # still constructing Popen/assigning its guard. Serialize the
        # handoff, then make the request visible before entering the lock.
        self._lifecycle_lock = threading.RLock()
        self._stop_requested = threading.Event()

    @property
    def is_connected(self) -> bool:
        return (
            self._process is not None
            and self._process.poll() is None
            and self._reader_error is None
            and not self._write_failed
        )

    def connect(self) -> None:
        with self._lifecycle_lock:
            if self._stop_requested.is_set():
                raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" startup was revoked.')
            self._connect_unlocked()
            if self._stop_requested.is_set():
                self.close()
                raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" startup was revoked.')

    def _connect_unlocked(self) -> None:
        """Spawns the worker subprocess. Call order, matching
        graphlink_execution_guard.create_execution_guard's own documented
        contract exactly: (1) create the guard, (2) use
        spawn_guarded_subprocess with guard.popen_kwargs() - Windows assigns
        Job Object membership *during* CreateProcess, and POSIX applies
        its process group/rlimits before exec, (3) invoke
        assign_guarded_subprocess (no-op for native Windows). `env=
        safe_subprocess_env()` (graphlink_process_env.py's allowlist, NOT a
        blocklist of secret names) is the load-bearing containment
        primitive for this whole stage - the worker never inherits the
        host's GRAPHLINK_*_API_KEY/etc. environment variables, so a plugin's
        own os.environ.get(...) call structurally cannot recover them. `cwd=
        _REPO_ROOT` makes `-m backend.plugin_worker` resolve regardless of
        the host process's own current directory - see _REPO_ROOT's own
        comment."""
        if self._process is not None:
            return
        if self._stop_requested.is_set():
            raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" startup was revoked.')
        self._guard = create_execution_guard()
        try:
            # close() can set this bit while the guard is being created.
            # Refuse to spawn rather than briefly executing with revoked
            # approval; guard cleanup below still runs on this path.
            if self._stop_requested.is_set():
                raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" startup was revoked.')
            worker_env = safe_subprocess_env()
            if sys.platform.startswith("linux"):
                # Linux counts threads across the user's processes against
                # RLIMIT_NPROC. Importing the SDK loads NumPy before the
                # first RPC, so OpenBLAS can exhaust the worker's allowance
                # even during discovery. Never inherit a host override.
                worker_env["OPENBLAS_NUM_THREADS"] = "1"
            self._process = spawn_guarded_subprocess(self._guard,
                [sys.executable, "-m", "backend.plugin_worker", self.plugin_id, str(self.source_dir)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=worker_env,
                cwd=str(_REPO_ROOT),
                text=True,
                bufsize=1,
                **self._guard.popen_kwargs(),
            )
        except (OSError, PluginWorkerError) as exc:
            guard, self._guard = self._guard, None
            if guard is not None:
                guard.close()
            if isinstance(exc, PluginWorkerError):
                raise
            raise PluginWorkerError(
                f'Failed to start plugin worker for "{self.plugin_id}": {exc}'
            ) from exc
        try:
            assign_guarded_subprocess(self._guard, self._process)
        except BaseException:
            # Refuse activation if the worker started but Windows could
            # not attach its required memory/process-count limits. Closing
            # the client terminates a child that was never in the Job Object.
            self.close()
            raise
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        # Drain stderr continuously (see _stderr_tail's own comment): a
        # worker that fills the stderr pipe buffer would otherwise block on
        # its own stderr write and never send its stdout response.
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def close(self) -> None:
        self._stop_requested.set()
        with self._lifecycle_lock:
            self._close_unlocked()

    def _close_unlocked(self) -> None:
        # Terminate the entire guarded child tree BEFORE closing stdin:
        # a concurrent writer may be blocked on the pipe's IO lock, and
        # TextIOWrapper.close() would wait forever for that lock unless
        # the child is killed first. This path is used for consent revoke,
        # failed activation and normal cleanup.
        process, self._process = self._process, None
        guard, self._guard = self._guard, None
        if guard is not None:
            try:
                guard.close()
            except Exception:
                # A failed Job Object/process-group teardown must never
                # prevent the direct child from being terminated too.
                logger.exception("plugin worker guard close failed for %s", self.plugin_id)
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    process.terminate()
                except (OSError, ProcessLookupError):
                    pass  # closing the guard may already have killed it
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except (OSError, ProcessLookupError):
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            for thread in (self._reader_thread, self._stderr_thread):
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=1)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass

    def call(self, method: str, params: dict) -> dict:
        """Synchronous, blocking - see this section's own module-level
        comment for why. Returns the JSON-RPC response's "result" object
        (or {} if absent), matching McpStdioClient._call's own return
        contract exactly.

        ADR-014 review-fix: an explicit is_connected check up front, so a
        call on an already-dead worker (crashed since a PRIOR call - the
        reader thread already pushed _WORKER_READER_CLOSED and self._process
        has exited, but the attribute itself is only cleared by close(),
        which nothing calls automatically here) fails immediately with the
        documented PluginWorkerError rather than reaching _write() and
        racing whatever raw OSError the dead pipe happens to produce (empirically
        confirmed: `OSError: [Errno 22] Invalid argument` writing to a dead
        process's stdin on Windows - not a BrokenPipeError, so it silently
        escaped _write()'s prior narrower except clause). _write() itself
        also now catches OSError as defense in depth for the remaining race
        (the process dying between this check and the actual write)."""
        if self._stop_requested.is_set() or not self.is_connected:
            raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" is not connected.')
        with self._call_lock:
            self._next_id += 1
            request_id = self._next_id
            # The reader only accepts the current call's id. Notifications
            # and late replies must not accumulate during long idle periods.
            self._pending_id = request_id
            try:
                self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
                deadline = time.monotonic() + self.timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise PluginWorkerError(
                            f'Plugin worker "{self.plugin_id}" timed out after {self.timeout}s '
                            f"calling {method!r}."
                        )
                    try:
                        payload = self._responses.get(timeout=remaining)
                    except queue.Empty:
                        raise PluginWorkerError(
                            f'Plugin worker "{self.plugin_id}" timed out after {self.timeout}s '
                            f"calling {method!r}."
                        )
                    if payload is _WORKER_READER_CLOSED:
                        stderr_tail = self._stderr_tail_text()
                        read_error = f" {self._reader_error}" if self._reader_error else ""
                        raise PluginWorkerError(
                            f'Plugin worker "{self.plugin_id}" closed its output unexpectedly '
                            f"while calling {method!r}.{read_error}"
                            + (f" stderr: {stderr_tail}" if stderr_tail.strip() else "")
                        )
                    if not isinstance(payload, dict) or payload.get("id") != request_id:
                        continue
                    if "error" in payload:
                        error = payload["error"]
                        message_text = error.get("message", error) if isinstance(error, dict) else error
                        raise PluginWorkerError(f'plugin worker "{self.plugin_id}" {method} failed: {message_text}')
                    return payload.get("result", {}) or {}
            finally:
                self._pending_id = None

    # -- JSON-RPC framing (mirrors McpStdioClient's own private methods) ----

    def _read_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            # Raised, not asserted: `python -O` strips an assert, and the
            # AttributeError that follows on a None pipe is a far worse
            # message than this - it surfaces deep inside a reader thread
            # with no hint that the process simply was not connected.
            raise RuntimeError("read loop started before the process was connected")
        try:
            while True:
                # TextIOWrapper's unbounded iteration/readline can allocate
                # arbitrarily large newline-free output in the HOST process.
                raw = process.stdout.readline(_MAX_WORKER_FRAME_CHARS)
                if not raw:
                    self._reader_error = "Worker stdout reached EOF."
                    break
                if len(raw) >= _MAX_WORKER_FRAME_CHARS and not raw.endswith("\n"):
                    # A partial JSON-RPC frame cannot be parsed or safely
                    # resynchronized. Refuse this worker rather than trying
                    # to drain an arbitrarily long or never-ending line.
                    self._reader_error = "Worker output exceeded the IPC frame size limit."
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue  # unrelated log output is not a JSON-RPC response
                pending_id = self._pending_id
                if (pending_id is not None and isinstance(payload, dict)
                        and type(payload.get("id")) is int and payload["id"] == pending_id):
                    try:
                        # Even a malicious worker repeatedly answering the
                        # current id cannot grow a host-side queue unbounded.
                        self._responses.put_nowait(payload)
                    except queue.Full:
                        pass
        except (OSError, ValueError):
            self._reader_error = "Worker stdout stream failed."
        finally:
            # Never block the reader thread behind an undrained queue. Make
            # room for the close sentinel when a worker flooded responses.
            try:
                self._responses.put_nowait(_WORKER_READER_CLOSED)
            except queue.Full:
                try:
                    self._responses.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._responses.put_nowait(_WORKER_READER_CLOSED)
                except queue.Full:
                    pass

    def _drain_stderr(self) -> None:
        """Continuously read the worker's stderr into a bounded ring buffer,
        so a worker writing a large traceback to stderr can't fill the pipe
        and block its own stdout response - see _stderr_tail's own comment.
        Runs for the life of the process; ends at stderr EOF."""
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            while True:
                # A bounded deque does NOT bound a single huge/no-newline
                # entry; size-limit each read before storing it.
                line = process.stderr.readline(_MAX_WORKER_STDERR_CHUNK_CHARS)
                if not line:
                    break
                self._stderr_tail.append(line)
        except (ValueError, OSError):
            # stderr closed out from under us (close() race) - nothing left
            # to drain.
            pass

    def _stderr_tail_text(self, limit: int = 2000) -> str:
        """The most recent stderr output, bounded to `limit` chars, for the
        unexpected-close diagnostic. Reads the ring buffer the drainer
        thread fills, never the raw pipe (which the drainer owns)."""
        return "".join(self._stderr_tail)[-limit:]

    def _write(self, message: dict) -> None:
        process = self._process
        if process is None:
            raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" is not connected.')
        stdin_stream = process.stdin
        if stdin_stream is None:
            raise PluginWorkerError(f'Plugin worker "{self.plugin_id}" has no input stream.')
        # A resident plugin may stop draining stdin. A direct write/flush
        # can then block forever BEFORE call() starts its response timeout,
        # freezing the FastAPI thread invoking the synchronous plugin factory.
        # The writer is daemonized but is not *abandoned* on timeout: killing
        # the worker breaks the OS pipe and lets the writer unwind.
        payload = json.dumps(message) + "\n"
        write_timeout = min(max(0.1, self.timeout), 5.0)
        with self._write_lock:
            failures: list[BaseException] = []

            def _send() -> None:
                try:
                    stdin_stream.write(payload)
                    stdin_stream.flush()
                except BaseException as exc:
                    failures.append(exc)

            writer = threading.Thread(
                target=_send, name=f"graphlink-plugin-{self.plugin_id}-stdin", daemon=True,
            )
            writer.start()
            writer.join(timeout=write_timeout)
            if writer.is_alive():
                self._write_failed = True
                # No safe future reuse: a partial JSON frame may be stuck
                # in the OS pipe. Terminate the child *before* anyone tries
                # to close stdin (which can otherwise wait for its IO lock).
                guard = self._guard
                if guard is not None:
                    guard.close()
                try:
                    process.kill()
                except OSError:
                    pass  # guard.close() may already have killed the child
                writer.join(timeout=1.0)
                raise PluginWorkerError(
                    f'Plugin worker "{self.plugin_id}" stdin write timed out '
                    f"after {write_timeout:g}s; worker terminated."
                )
            if failures:
                exc = failures[0]
                raise PluginWorkerError(
                    f'Plugin worker "{self.plugin_id}" is not accepting input: {exc}'
                ) from exc


def _worker_parent_snapshot(document: SceneDocument, parent_id: str) -> dict:
    """The data-in half of the "data-in/data-out only" factory contract an
    out-of-process plugin's factory gets, instead of a live SceneDocument -
    see this module's own stage-14.5 status notes ("Why host-initiated-only
    RPC is sufficient") for the full reasoning. Exactly the parent node's
    public fields (id/title/content/kind) - NOT the whole graph."""
    parent = document.nodes[parent_id]
    return {"id": parent.id, "title": parent.title, "content": parent.content, "kind": parent.kind}


def _make_worker_factory(worker_client: PluginWorkerClient, local_kind: str) -> NodeFactory:
    """One RPC-backed wrapper closure per out-of-process node kind - the
    SAME NodeFactory shape (Callable[[SceneDocument, PluginRunContext, str],
    PluginNodeSeed]) an in-process plugin's own factory function has, so it
    slots into backend/plugins.py's `_execute_discovered_plugin` dispatch
    with ZERO changes needed there (verified against the real landed code,
    not just asserted - see this module's own stage-14.5 status notes)."""

    def _factory(document: SceneDocument, run_ctx: "PluginRunContext", parent_id: str) -> PluginNodeSeed:
        result = worker_client.call(
            "invoke_factory",
            {"kind": local_kind, "parent_snapshot": _worker_parent_snapshot(document, parent_id)},
        )
        raw_state = result.get("state")
        state = GenericPluginState(data=dict(raw_state)) if isinstance(raw_state, dict) else None
        return PluginNodeSeed(
            title=str(result.get("title", "")), content=str(result.get("content", "")), state=state,
        )

    return _factory


def _make_worker_intent_handler(worker_client: PluginWorkerClient, name: str) -> PluginIntentHandler:
    """One RPC-backed wrapper closure per out-of-process custom intent - a
    plain sync callable, the same shape HostContext.register_intent already
    accepts for an in-process handler. `document`/`run_ctx` are accepted
    (matching PluginIntentHandler's own signature) but deliberately not
    forwarded across the RPC boundary - handing a sandboxed plugin the live
    document would defeat the isolation the worker exists for.

    ADR-021 stage 21.4: arguments ARE now forwarded, as a plain JSON dict.
    The host cannot construct the plugin's own dataclass (it never imports
    the plugin's module - that is the whole point of out-of-process), so the
    raw dict crosses the boundary and the WORKER validates and constructs it
    against the real type on its own side. `arguments` is the caller's dict
    rather than a built dataclass instance for exactly that reason."""

    def _handler(document: SceneDocument, run_ctx: "PluginRunContext", arguments: dict | None = None):
        result = worker_client.call(
            "invoke_intent", {"name": name, "args": dict(arguments or {})},
        )
        return result.get("result")

    return _handler


def _discover_out_of_process_plugin(
    manifest: PluginManifest, plugin_dir: Path,
    *, on_client_created: "Callable[[PluginWorkerClient], bool] | None" = None,
) -> "tuple[HostContext, PluginWorkerClient]":
    """The out-of-process counterpart of discover_plugins()'s existing
    in-process branch (import module, construct HostContext, call
    register(host) directly) - spawns a resident PluginWorkerClient, asks it
    for its plugin's own registrations via "get_registrations", and
    reconstructs them into a REAL HostContext using HostContext's OWN
    PUBLIC register_node_kind/register_picker_entry/register_intent methods
    (never hand-built dataclass instances) - so namespacing/validation is
    byte-identical to the in-process path, and _merge_into_registry (the
    caller) needs no special-casing at all for an out-of-process host's
    declarations.

    The worker's "get_registrations" response reports each node kind's
    LOCAL (non-namespaced) name - re-namespacing it here via
    host.register_node_kind(local_kind, ...) mints the exact same
    f"{manifest.id}.{local_kind}" string the worker's own HostContext
    already minted internally, since manifest.id == the worker's own
    plugin_id by construction (_load_manifest already enforces
    plugin_id == plugin_dir.name on both sides of the RPC boundary
    independently).

    On ANY failure (connect failure, a malformed/erroring RPC response, a
    registration collision inside the reconstructed HostContext itself) the
    worker subprocess is closed here and the exception re-raised - the
    caller's own per-plugin `except Exception` records one load_errors entry
    and moves on to the next plugin, and no half-alive worker is left
    resident for a plugin that never actually finished loading.

    Returns `(host, worker_client)` rather than registering the worker into
    a PluginRegistry itself - the CALLER (discover_plugins()) is what adds
    it to `registry.worker_clients`, and only AFTER `_merge_into_registry`
    has ALSO succeeded, so a plugin that spawns a working worker but then
    loses a picker-name collision against a sibling plugin does not leave
    an orphaned resident subprocess behind for a plugin that never actually
    finished loading."""
    worker_client = PluginWorkerClient(plugin_id=manifest.id, source_dir=plugin_dir)
    try:
        # Notify the revoke path BEFORE any subprocess can be started. This
        # callback is intentionally inside the exception/cleanup boundary.
        if on_client_created is not None and not on_client_created(worker_client):
            raise PluginWorkerError(f'Plugin worker "{manifest.id}" approval was revoked.')
        worker_client.connect()
        response = worker_client.call("get_registrations", {})
        host = HostContext(manifest.id)
        for entry in response.get("node_kinds", []):
            host.register_node_kind(
                str(entry["local_kind"]),
                _make_worker_factory(worker_client, str(entry["local_kind"])),
                requires_parent=True,
                serialize=_out_of_process_state_serialize,
                deserialize=_out_of_process_state_deserialize,
            )
        for entry in response.get("picker_entries", []):
            host.register_picker_entry(
                node_kind=str(entry["local_kind"]),
                name=str(entry["name"]),
                description=str(entry.get("description", "")),
                category=str(entry.get("category", "More Plugins")),
            )
        for entry in response.get("intents", []):
            name = str(entry["name"])
            host.register_intent(
                name, _make_worker_intent_handler(worker_client, name),
                # stage 21.4: the worker generated this from its own
                # dataclass; the host stores it purely to describe the tool.
                args_json_schema=entry.get("args_schema"),
                expose_to_builder=entry.get("expose_to_builder", True) is True,
            )
    except Exception:
        worker_client.close()
        raise
    return host, worker_client


_REGISTRY_CACHE: dict[tuple[Path, bool], PluginRegistry] = {}
# ADR-014 review-fix: guards the whole check-then-scan-then-set sequence
# below against a concurrent-first-caller race. discover_plugins() is
# UNREACHABLE via any real production call path today with more than one OS
# thread in play (backend/agents.py:519, backend/plugins.py:499, backend/
# session_load.py, backend/session_save.py all call it from plain
# synchronous code on the event-loop thread, never inside asyncio.to_thread
# or a second thread) - this lock is prevention against a future regression,
# not a fix for an active leak. Without it, two threads racing a
# never-before-seen plugins_root could both miss the cache, both scan, and
# (for an out-of-process plugin) both spawn a REAL resident worker
# subprocess - the loser's PluginRegistry (and its live PluginWorkerClient)
# is then simply discarded by whichever thread's `_REGISTRY_CACHE[resolved]
# = registry` assignment runs last, orphaning the winner's subprocess with
# no reference anywhere ever able to close() it. Held across the ENTIRE
# scan (not just the get/set), which also serializes two genuinely
# DIFFERENT plugins_root paths against each other - an accepted, harmless
# cost (discovery is a rare, one-time-per-path operation) for the simplest
# correct fix.
_REGISTRY_CACHE_LOCK = threading.Lock()


def _load_manifest(manifest_path: Path, plugin_dir: Path) -> PluginManifest:
    try:
        with manifest_path.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise PluginRegistrationError(f"malformed TOML in {manifest_path}: {exc}") from exc

    plugin_table = raw.get("plugin")
    if not isinstance(plugin_table, dict):
        raise PluginRegistrationError(f"{manifest_path}: missing required [plugin] table")

    required = ("id", "name", "version", "sdk_api_version", "entry_point")
    missing = [key for key in required if key not in plugin_table]
    if missing:
        raise PluginRegistrationError(
            f"{manifest_path}: [plugin] table missing required field(s): {', '.join(missing)}"
        )

    plugin_id = plugin_table["id"]
    if not isinstance(plugin_id, str) or not _ID_PATTERN.fullmatch(plugin_id):
        raise PluginRegistrationError(
            f"{manifest_path}: [plugin].id must match [a-z0-9_]+, got {plugin_id!r}"
        )
    if plugin_id != plugin_dir.name:
        raise PluginRegistrationError(
            f'{manifest_path}: [plugin].id "{plugin_id}" must equal this plugin\'s own '
            f'directory name "{plugin_dir.name}"'
        )

    sdk_api_version = plugin_table["sdk_api_version"]
    if not isinstance(sdk_api_version, int) or isinstance(sdk_api_version, bool):
        raise PluginRegistrationError(
            f"{manifest_path}: [plugin].sdk_api_version must be an integer"
        )

    entry_point = plugin_table["entry_point"]
    if not isinstance(entry_point, str) or entry_point.count(":") != 1:
        raise PluginRegistrationError(
            f'{manifest_path}: [plugin].entry_point must be "<module>:<callable>", got '
            f"{entry_point!r}"
        )
    module_name, _, fn_name = entry_point.partition(":")
    if not module_name or not fn_name:
        raise PluginRegistrationError(
            f'{manifest_path}: [plugin].entry_point must be "<module>:<callable>", got '
            f"{entry_point!r}"
        )
    # Both halves must be plain identifiers - see _ENTRY_POINT_PART_PATTERN's
    # own comment for the path-traversal-into-code-execution this blocks.
    if not _ENTRY_POINT_PART_PATTERN.fullmatch(module_name):
        raise PluginRegistrationError(
            f"{manifest_path}: [plugin].entry_point module {module_name!r} must be a plain "
            "module name (letters, digits and underscores) - it names a file inside this "
            "plugin's own directory, never a path"
        )
    if not _ENTRY_POINT_PART_PATTERN.fullmatch(fn_name):
        raise PluginRegistrationError(
            f"{manifest_path}: [plugin].entry_point callable {fn_name!r} must be a plain "
            "Python identifier"
        )

    frontend_table = raw.get("frontend", {})
    view = "generic"
    if isinstance(frontend_table, dict) and "view" in frontend_table:
        view = frontend_table["view"]
        if view != "generic":
            raise PluginRegistrationError(
                f'{manifest_path}: [frontend].view "{view}" is not supported before stage '
                f'14.5 - "generic" is the only legal value'
            )

    # ADR-014 stage 14.5: optional [runtime] table - see PluginManifest.
    # runtime_isolation's own field comment. Absent entirely -> "in-process",
    # byte-identical to every plugin's discovery-time behavior before this
    # stage existed.
    runtime_table = raw.get("runtime", {})
    runtime_isolation = "in-process"
    if isinstance(runtime_table, dict) and "isolation" in runtime_table:
        runtime_isolation = str(runtime_table["isolation"])
        if runtime_isolation not in KNOWN_RUNTIME_ISOLATION:
            raise PluginRegistrationError(
                f'{manifest_path}: [runtime].isolation "{runtime_isolation}" is not a known '
                f"isolation mode - must be one of {sorted(KNOWN_RUNTIME_ISOLATION)}"
            )

    # ADR-014 stage 14.4: optional [scopes] table - see PluginManifest.
    # scopes_grants' own field comment for the full "self-reported checklist,
    # not an enforced boundary" contract. Absent entirely -> frozenset()
    # (still requires an explicit Settings grant to run at all - that gate
    # is independent of what a plugin declares here).
    scopes_table = raw.get("scopes", {})
    scopes_grants: frozenset[str] = frozenset()
    if isinstance(scopes_table, dict) and "grants" in scopes_table:
        raw_grants = scopes_table["grants"]
        if not isinstance(raw_grants, list) or not all(isinstance(g, str) for g in raw_grants):
            raise PluginRegistrationError(
                f"{manifest_path}: [scopes].grants must be a list of strings"
            )
        scopes_grants = frozenset(raw_grants)
        unknown_scopes = scopes_grants - KNOWN_SCOPES
        if unknown_scopes:
            raise PluginRegistrationError(
                f"{manifest_path}: [scopes].grants contains unknown scope(s) "
                f"{sorted(unknown_scopes)} - must be a subset of {sorted(KNOWN_SCOPES)}"
            )

    # These local kinds can be restored as inert, host-owned JSON when the
    # pack is disabled. Discovery only reads TOML, even on a cold restart.
    persistence = raw.get("persistence", {})
    passive = persistence.get("passive_node_kinds", []) if isinstance(persistence, dict) else None
    if not isinstance(passive, list) or any(not isinstance(k, str) or not _ID_PATTERN.fullmatch(k) for k in passive):
        raise PluginRegistrationError(f"{manifest_path}: passive_node_kinds requires a list of local kind names.")

    return PluginManifest(
        id=plugin_id,
        name=str(plugin_table["name"]),
        version=str(plugin_table["version"]),
        sdk_api_version=int(sdk_api_version),
        entry_point=entry_point,
        description=str(plugin_table.get("description", "")),
        view=view,
        source_dir=plugin_dir,
        scopes_grants=scopes_grants,
        runtime_isolation=runtime_isolation,
        passive_node_kinds=frozenset(passive),
    )


def _check_sdk_api_version(manifest: PluginManifest) -> None:
    if not (MIN_COMPATIBLE_SDK_API_VERSION <= manifest.sdk_api_version <= SDK_API_VERSION):
        raise PluginRegistrationError(
            f'plugin "{manifest.id}": sdk_api_version {manifest.sdk_api_version} is outside '
            f"the supported range [{MIN_COMPATIBLE_SDK_API_VERSION}, {SDK_API_VERSION}]"
        )


def _import_entry_module(manifest: PluginManifest, plugin_dir: Path):
    """Imports the entry_point's module via a SYNTHETIC unique module name
    registered in sys.modules - never a bare sys.path insert - so two
    plugins each shipping their own "plugin.py" can never collide or shadow
    each other."""
    module_name, _, fn_name = manifest.entry_point.partition(":")
    module_path = plugin_dir / f"{module_name}.py"
    if not module_path.is_file():
        raise PluginRegistrationError(
            f'plugin "{manifest.id}": entry_point module not found: {module_path}'
        )
    synthetic_name = f"_graphlink_plugin__{manifest.id}__{module_name}"
    spec = importlib.util.spec_from_file_location(synthetic_name, module_path)
    if spec is None or spec.loader is None:
        raise PluginRegistrationError(
            f'plugin "{manifest.id}": could not load entry_point module {module_path}'
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[synthetic_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(synthetic_name, None)
        raise
    if not hasattr(module, fn_name):
        raise PluginRegistrationError(
            f'plugin "{manifest.id}": entry_point callable "{fn_name}" not found in {module_path}'
        )
    return module


def _merge_into_registry(
    registry: PluginRegistry, host: HostContext, builtin_names: frozenset[str]
) -> None:
    """Folds one plugin's HostContext declarations into the shared registry.
    Node-kind collisions are structurally impossible (namespaced per
    plugin_id, checked already within HostContext itself) so need no check
    here. Picker NAME collisions - against 'builtin_names' AND against
    every already-merged plugin's picker_entries/builtin_actions - ARE
    checked here, raising rather than silently overwriting.

    ADR-014 stage 14.3: 'builtin_names' has no real caller-supplied argument
    left in this repo (the 7 pre-SDK built-ins are now real discovered
    plugins themselves, checked against every other plugin the same way any
    two plugins are), but stays a real, generic, tested SDK mechanism - any
    host embedding this SDK can still reserve a name that has no registry
    entry of its own yet. 'builtin_actions' is the ADR-014 stage 14.3 sibling
    of 'picker_entries' - a name must be globally unique across BOTH dicts,
    checked below, so the picker's displayed/dispatched name space is one
    flat namespace regardless of which registration mechanism produced an
    entry."""
    for name in host._picker_entries:
        if name in builtin_names:
            raise PluginRegistrationError(
                f'plugin "{host.plugin_id}": picker entry "{name}" collides with a '
                f"built-in plugin name"
            )
        existing = registry.picker_entries.get(name) or registry.builtin_actions.get(name)
        if existing is not None:
            raise PluginRegistrationError(
                f'plugin "{host.plugin_id}": picker entry "{name}" collides with the same '
                f'entry already registered by plugin "{existing.plugin_id}"'
            )
    for name in host._builtin_actions:
        if name in builtin_names:
            raise PluginRegistrationError(
                f'plugin "{host.plugin_id}": builtin action "{name}" collides with a '
                f"built-in plugin name"
            )
        existing = registry.picker_entries.get(name) or registry.builtin_actions.get(name)
        if existing is not None:
            raise PluginRegistrationError(
                f'plugin "{host.plugin_id}": builtin action "{name}" collides with the same '
                f'entry already registered by plugin "{existing.plugin_id}"'
            )
    # Two passes (validate-all-then-merge-all) so a collision on the SECOND
    # picker entry/builtin action a plugin declares doesn't leave the FIRST
    # one partially merged into the shared registry.
    for kind, spec in host._node_kinds.items():
        registry.node_kinds[kind] = spec
    for name, entry in host._picker_entries.items():
        registry.picker_entries[name] = entry
    for name, action_spec in host._builtin_actions.items():
        registry.builtin_actions[name] = action_spec
    registry.intents.extend(host._intents)


def _load_declared_plugin(
    registry: PluginRegistry, manifest: PluginManifest, builtin_names: frozenset[str],
) -> None:
    """Execute registration only for trusted bundled code or a consented plugin.

    Importing a Python module executes its top-level code; starting an
    out-of-process worker does the same inside that worker. Neither operation
    belongs in the metadata-only phase for an unapproved extension.
    """
    worker_client = None
    try:
        if manifest.runtime_isolation == "out-of-process":
            host, worker_client = _discover_out_of_process_plugin(manifest, manifest.source_dir)
        else:
            module = _import_entry_module(manifest, manifest.source_dir)
            _module_name, _, fn_name = manifest.entry_point.partition(":")
            register_fn = getattr(module, fn_name)
            host = HostContext(manifest.id)
            register_fn(host)
        _merge_into_registry(registry, host, builtin_names)
    except Exception:
        if worker_client is not None:
            worker_client.close()
        raise
    registry.loaded_plugin_ids.add(manifest.id)
    if worker_client is not None:
        registry.worker_clients[manifest.id] = worker_client


def discover_plugins(
    plugins_root: Path = DEFAULT_PLUGINS_ROOT, *, builtin_names: frozenset[str] = frozenset(),
    load_unapproved_for_tests: bool = False,
) -> PluginRegistry:
    """Discover manifests without running unapproved third-party Python.

    The eight bundled first-party integrations are trusted application code
    and retain their existing registration behavior. Every other manifest is
    *data only* until activate_granted_plugins checks the persisted consent.
    This keeps a row in Settings > Plugins without importing plugin.py or
    starting a worker merely to enumerate it.

    load_unapproved_for_tests is an explicit, unsafe opt-in for isolated
    SDK test fixtures exercising the historical eager-registration contract.
    Production callers must never enable it. Secure and fixture registries
    have separate cache entries so an eager test cannot contaminate the
    secure registry for the same root.
    """
    resolved = plugins_root.resolve()
    cache_key = (resolved, load_unapproved_for_tests)
    with _REGISTRY_CACHE_LOCK:
        cached = _REGISTRY_CACHE.get(cache_key)
        if cached is not None:
            return cached

        registry = PluginRegistry()
        if resolved.is_dir():
            for manifest_path in sorted(resolved.glob(f"*/{MANIFEST_FILENAME}")):
                plugin_dir = manifest_path.parent
                try:
                    manifest = _load_manifest(manifest_path, plugin_dir)
                    _check_sdk_api_version(manifest)
                    is_bundled = (
                        resolved == DEFAULT_PLUGINS_ROOT.resolve()
                        and manifest.id in _BUILTIN_HATCH_ALLOWED_PLUGIN_IDS
                    )
                    if is_bundled or load_unapproved_for_tests:
                        _load_declared_plugin(registry, manifest, builtin_names)
                    registry.manifests[manifest.id] = manifest
                except Exception as exc:
                    registry.load_errors.append(
                        PluginLoadError(plugin_dir.name, f"{type(exc).__name__}: {exc}")
                    )
                    logger.warning("plugin discovery: skipping %s (%s)", plugin_dir.name, exc)
        _REGISTRY_CACHE[cache_key] = registry
        return registry




def deactivate_plugin_worker(registry: PluginRegistry, plugin_id: str) -> tuple[str, ...]:
    """Retire live and still-starting workers before reporting consent revoked.

    The SDK lock guards only the registry mutation/reservation snapshot;
    OS process shutdown (including a slow Popen) occurs OUTSIDE that lock.
    A provisional reservation is registered before connect() can spawn, so
    a concurrent revocation either kills the existing process or prevents
    any future spawn after the revocation request.
    """
    with _REGISTRY_CACHE_LOCK:
        pending = registry.pending_worker_activations.get(plugin_id)
        reservation = registry.pending_worker_reservations.get(plugin_id)
        # The pending activation publishes under this SAME global lock.
        # Cancel atomically with the registry snapshot, otherwise it could
        # publish a worker in the gap before its cancel flag was set and
        # leave a closed-but-registered worker behind after revoke.
        provisional = reservation.cancel() if reservation is not None else None
        worker = registry.worker_clients.pop(plugin_id, None)
        retired_kinds: tuple[str, ...] = ()
        owns_drain = worker is not None or reservation is not None or pending is not None
        if owns_drain:
            registry.draining_worker_ids.add(plugin_id)
            registry.draining_worker_counts[plugin_id] = (
                registry.draining_worker_counts.get(plugin_id, 0) + 1
            )
            registry.draining_worker_events.setdefault(plugin_id, threading.Event()).clear()
        if worker is not None:
            retired_kinds = tuple(
                kind for kind, spec in registry.node_kinds.items()
                if spec.plugin_id == plugin_id
            )
            registry.loaded_plugin_ids.discard(plugin_id)
            registry.failed_plugin_ids.discard(plugin_id)
            for kind in retired_kinds:
                del registry.node_kinds[kind]
            for name, entry in list(registry.picker_entries.items()):
                if entry.plugin_id == plugin_id:
                    del registry.picker_entries[name]
            for name, action in list(registry.builtin_actions.items()):
                if action.plugin_id == plugin_id:
                    del registry.builtin_actions[name]
            registry.intents[:] = [
                spec for spec in registry.intents if spec.plugin_id != plugin_id
            ]

    try:
        # Set the cancel bit and close the provisional client first. A
        # worker stuck in a slow registration RPC is killed immediately,
        # not only once its asyncio.to_thread operation returns.
        if provisional is not None and provisional is not worker:
            provisional.close()
        if pending is not None and not pending.done():
            try:
                pending.get_loop().call_soon_threadsafe(pending.cancel)
            except RuntimeError:
                pass  # session event loop already closed
        if worker is not None:
            worker.close()
    finally:
        with _REGISTRY_CACHE_LOCK:
            if owns_drain:
                remaining = registry.draining_worker_counts[plugin_id] - 1
                if remaining > 0:
                    registry.draining_worker_counts[plugin_id] = remaining
                else:
                    registry.draining_worker_counts.pop(plugin_id, None)
                    registry.draining_worker_ids.discard(plugin_id)
                    event = registry.draining_worker_events.pop(plugin_id, None)
                    if event is not None:
                        event.set()
    return retired_kinds


async def _activate_granted_worker_task(
    registry: PluginRegistry, settings_manager, manifest: PluginManifest,
    builtin_names: frozenset[str], reservation: _PendingWorkerReservation,
) -> None:
    """Prepare a granted worker off-thread; publish its registrations on the loop.

    Import/worker startup is the untrusted, potentially blocking part. The
    worker gets a JSON-only parent snapshot and runs with safe_subprocess_env,
    exactly as before. Do not mutate the shared registry off-thread:
    registration collisions and the complete registry update happen in
    this coroutine, synchronously, under the existing discovery lock.
    """
    plugin_id = manifest.id
    client: PluginWorkerClient | None = None
    preparation = asyncio.create_task(
        asyncio.to_thread(
            _discover_out_of_process_plugin, manifest, manifest.source_dir,
            on_client_created=reservation.register,
        )
    )
    try:
        try:
            host, client = await asyncio.shield(preparation)
        except asyncio.CancelledError:
            # Cancelling a to_thread await does NOT cancel the OS process
            # startup. Arrange cleanup of its eventual returned client,
            # rather than losing the only handle to a resident worker.
            def _cleanup_if_preparation_finishes(done: asyncio.Task) -> None:
                try:
                    _host, orphan = done.result()
                except BaseException:
                    return
                threading.Thread(target=orphan.close, daemon=True).start()

            preparation.add_done_callback(_cleanup_if_preparation_finishes)
            raise

        # Approval may have been revoked while the worker booted. A
        # late result must never install a handler after revocation.
        if reservation.cancelled or not settings_manager.get_plugin_grants().get(plugin_id, False):
            return
        with _REGISTRY_CACHE_LOCK:
            if (reservation.cancelled
                    or plugin_id in registry.loaded_plugin_ids
                    or plugin_id in registry.failed_plugin_ids
                    or plugin_id in registry.draining_worker_ids
                    or plugin_id not in registry.manifests):
                return
            if client is None:
                raise PluginWorkerError("Worker startup completed without a process client.")
            _merge_into_registry(registry, host, builtin_names)
            registry.loaded_plugin_ids.add(plugin_id)
            registry.worker_clients[plugin_id] = client
            client = None  # the registry now owns the process
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        with _REGISTRY_CACHE_LOCK:
            registry.failed_plugin_ids.add(plugin_id)
            registry.load_errors.append(
                PluginLoadError(plugin_id, f"{type(exc).__name__}: {exc}")
            )
        logger.warning("approved plugin activation failed: %s (%s)", plugin_id, exc)
    finally:
        if client is not None:
            # A rejected or duplicate registration must not retain a
            # worker, but its close()/wait() can itself block briefly.
            await asyncio.shield(asyncio.to_thread(client.close))
        with _REGISTRY_CACHE_LOCK:
            # An older, cancelled task must not erase a newer reservation
            # created by a re-grant racing its async cleanup.
            if registry.pending_worker_activations.get(plugin_id) is asyncio.current_task():
                registry.pending_worker_activations.pop(plugin_id, None)
            if registry.pending_worker_reservations.get(plugin_id) is reservation:
                registry.pending_worker_reservations.pop(plugin_id, None)


def activate_granted_plugins(
    registry: PluginRegistry, settings_manager,
    *, builtin_names: frozenset[str] = frozenset(),
) -> tuple[asyncio.Task[None], ...]:
    """Activate consented extensions without blocking a running event loop.

    In ordinary synchronous tests/offline save/load, preserve the existing
    eager behavior. On a live ASGI event loop, third-party out-of-process
    plugin startup/registration is scheduled as a task instead of blocking
    session creation, Builder registration or Settings grant changes.

    One pending task per plugin is reserved under _REGISTRY_CACHE_LOCK,
    preventing duplicate workers; the async task publishes the completed
    registrations on the event-loop thread after rechecking consent.
    Callers that must publish UI changes after activation may await the
    returned tasks. In-process plugins intentionally retain their existing
    synchronous registration behavior (they are already approved Python
    executed inside the host and cannot be made safe by offloading RPC).
    """
    grants = settings_manager.get_plugin_grants()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    pending: list[asyncio.Task[None]] = []
    with _REGISTRY_CACHE_LOCK:
        for plugin_id, granted in grants.items():
            if (not granted
                    or plugin_id in registry.loaded_plugin_ids
                    or plugin_id in registry.failed_plugin_ids
                    or plugin_id in registry.draining_worker_ids):
                continue
            manifest = registry.manifests.get(plugin_id)
            if manifest is None:
                continue

            existing = registry.pending_worker_activations.get(plugin_id)
            if existing is not None and not existing.done():
                if loop is not None and existing.get_loop() is loop:
                    pending.append(existing)
                continue

            if loop is not None and manifest.runtime_isolation == "out-of-process":
                reservation = _PendingWorkerReservation()
                task = loop.create_task(
                    _activate_granted_worker_task(
                        registry, settings_manager, manifest, builtin_names, reservation,
                    )
                )
                registry.pending_worker_reservations[plugin_id] = reservation
                registry.pending_worker_activations[plugin_id] = task
                pending.append(task)
                continue

            try:
                _load_declared_plugin(registry, manifest, builtin_names)
            except Exception as exc:
                registry.failed_plugin_ids.add(plugin_id)
                registry.load_errors.append(
                    PluginLoadError(plugin_id, f"{type(exc).__name__}: {exc}")
                )
                logger.warning("approved plugin activation failed: %s (%s)", plugin_id, exc)
    return tuple(pending)
