"""ADR-002 stage 2.5 (backend-only): typed per-kind SceneNode state.

SceneNode used to carry all ~95 fields for every one of its 16 kinds
regardless of which kind actually used them. This module holds one
dataclass per kind - only the fields that kind actually uses - attached to
SceneNode.state. Migration proceeds kind-by-kind (see each state class's
own relocation note); a kind not yet migrated still keeps its fields
directly on SceneNode.

Wire-compatibility constraint: the client must keep reading the exact same
flat per-node shape. This module introduces no wire-layer change by itself -
it only relocates where a field lives in memory. The row itself is built by
backend/domain/node_wire.py from one field table per state class here (sent
sparse, restored to the flat shape client-side - see that module), so a
field added to a state class that should reach the frontend needs its entry
in that table too.

kind values with no state class (no kind-specific fields at all, so
node.state stays None for them permanently): placeholder, thinking,
conversation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelTextBinding:
    """Versioned text-to-text configuration; never grants permission to call a model.

    The UUID changes on reconfiguration, so an in-flight answer cannot be
    applied to a newly bound output even if the node's text did not change.
    Provenance is recorded only after the answer and receipt commit together.
    """

    source_id: str
    provider_name: str
    model_id: str
    binding_id: str
    version: int = 1
    last_input_hash: str = ""
    last_output_hash: str = ""


class NodeState:
    """Marker base for all per-kind node state payloads."""


@dataclass
class PersistedPluginState(NodeState):
    """Host-owned compact JSON state that remains saveable after grant revocation.

    Keep the saved representation current when committing a plugin operation.
    The host carries an unreadable reference intact for recovery on a later load.
    """

    data: dict = field(default_factory=dict)
    unresolved_asset_ref: str = ""
    invalid_asset_descriptor: bool = False


@dataclass(frozen=True, eq=False)
class PluginStateSnapshot(NodeState):
    """Immutable compact JSON shared by undo snapshots and repeated scene renders."""

    json_text: str

    @classmethod
    def from_data(cls, data: dict) -> PluginStateSnapshot:
        return cls(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False))

    @property
    def data(self) -> dict:
        # Consumers may freely edit their copy; only replacing the node's
        # snapshot commits a change to the graph.
        return json.loads(self.json_text)

    def __deepcopy__(self, memo):
        return self

    def __eq__(self, other):
        if type(other) is not PluginStateSnapshot:
            return NotImplemented
        return self.json_text == other.json_text

    def __hash__(self):
        return hash(self.json_text)


@dataclass
class ModelState(NodeState):
    """Executable text Model card; one named text input and one text output.

    The binding's UUID and version pin the configuration independently of the
    canvas's legacy structural edges. SceneNode.content holds the last actual
    result; editing an input never launches inference or erases the result.
    """

    model_binding: ModelTextBinding


@dataclass
class ImageState(NodeState):
    """Relocated verbatim from SceneNode.image_asset_id (former
    backend/domain/model.py field, R3.21) - the opaque reference key into
    SceneDocument.image_assets. See that dict's own docstring for the
    transport-decision reasoning (image bytes never live on the node
    itself)."""

    image_asset_id: str = ""
    # The content-addressed asset_ref this node was SAVED with, kept only
    # when its bytes could not be read back at load time (the file is
    # missing, or the read raised - an antivirus lock on Windows is enough).
    #
    # Without it that ref was gone the moment the load finished: the node
    # restored with no image_asset_id, so the next save saw no bytes, took
    # the inline branch and wrote `image_bytes: ""`, erasing the only
    # pointer to an asset file that is still sitting on disk. A transient,
    # fully recoverable read failure became permanent picture loss on the
    # next autosave tick. Carrying the ref lets the save write it straight
    # back out, so the row keeps pointing at the asset and a later load -
    # once whatever held the file lets go - resolves it normally.
    #
    # Never surfaced on the wire (SceneDocument's node payload publishes
    # imageAssetId only); this is save/load bookkeeping, not UI state.
    unresolved_asset_ref: str = ""
    unresolved_asset_mime_type: str = ""


@dataclass
class FalMediaState(NodeState):
    """Persistent workspace state + transient catalog/schema, kept off the
    shared SceneNode fields. The browser sees only bounded JSON strings;
    large media bytes and API keys never enter the scene wire."""

    media_json: str = ""
    catalog_json: str = ""
    schema_json: str = ""


@dataclass
class HtmlState(NodeState):
    """Relocated verbatim from SceneNode.html_splitter_state (former
    backend/domain/model.py field, R6.3) - an HtmlViewNode's persisted
    draggable code/preview splitter position. None means "use the
    frontend's own default", not "0" - a real 0.0 position (fully
    collapsed to one side) must round-trip distinctly from "never set"."""

    html_splitter_state: float | None = None


# Bound model-authored and manually edited draft size before persisting it.
# Full-document generation cannot reliably reproduce arbitrarily large input.
ARTIFACT_MAX_CHARS = 256_000


@dataclass
class TableVersion:
    version: int
    source_hash: str
    result: str | dict[str, Any]


@dataclass
class TableOutput:
    source_id: str
    label_column: str
    value_column: str
    current: TableVersion
    previous: TableVersion | None = None


@dataclass
class ArtifactState(NodeState):
    """Relocated verbatim from SceneNode.artifact_content (former
    backend/domain/model.py field, R5.2) - the Artifact/Drafter node's
    whole-document text. The model returns the WHOLE document every turn
    (never a diff/patch - see complete_artifact_generation), so this
    field is bounded by the model's own per-turn output ceiling, not by
    session length. The turn-by-turn conversation reuses SceneNode's own
    generic `history` list field (already used by ConversationNode)
    rather than a second list-typed field here - only this one scalar is
    needed."""

    artifact_content: str = ""
    table_output: TableOutput | None = None
    # Why a field at all: an artifact generation that fails used to report
    # only through a session-wide notification toast, so with two artifact
    # nodes on the canvas there was no way to tell WHICH one failed. Every
    # other async node kind already carries its failure on the node itself
    # (WebResearchState.research_error, and gitlink/code_sandbox's own
    # in-card banners). Live-wire only, deliberately: research_error is
    # absent from session_save.py/session_load.py too, so a failure is not
    # something a reloaded session resurrects.
    artifact_error: str = ""

    # Only the opaque identifier appears on the scene wire. The candidate
    # body is lazily fetched through an explicit intent, avoiding an extra
    # 256K characters on every canvas snapshot or patch.
    #
    # Unlike a running-job status, an awaiting-review proposal is user
    # content: all four fields are saved so reconnect/restart cannot silently
    # discard generated work before a human accepts or rejects it.
    artifact_proposal_id: str = ""
    artifact_proposal_content: str = ""
    artifact_proposal_base_sha256: str = ""
    artifact_proposal_summary: str = ""


@dataclass
class CodeState(NodeState):
    """Relocated verbatim from SceneNode.code/SceneNode.language (former
    backend/domain/model.py fields, R3.5) - a code-block node's raw text
    and its declared language label (used for both the title's language
    prefix and the frontend's syntax-highlighting choice)."""

    code: str = ""
    language: str = ""


@dataclass
class NoteState(NodeState):
    """Relocated verbatim from SceneNode.is_system_prompt/is_summary_note/
    is_branch_comparison (former backend/domain/model.py fields) - a
    note's three mutually-independent badge flags. is_system_prompt/
    is_summary_note are the legacy system-prompt/summary-note badges;
    is_branch_comparison (ADR-002 Workstream 1, "Compare Branches") marks
    a note as the output of the Compare Branches agent - deliberately a
    separate flag from is_summary_note rather than reusing it, since that
    flag is legacy's own unrelated "Group Summary" concept."""

    is_system_prompt: bool = False
    is_summary_note: bool = False
    is_branch_comparison: bool = False
    is_table_source: bool = False
    table_output: TableOutput | None = None

    # A manually run text input. Its source is independent of canvas ancestry.
    text_input_source_id: str = ""
    text_input_operation: str = "copy"
    text_input_last_source_sha256: str = ""
    model_text_input: ModelTextBinding | None = None

    def clear_text_input(self) -> None:
        self.text_input_source_id = ""
        self.text_input_operation = "copy"
        self.text_input_last_source_sha256 = ""


@dataclass
class DocumentState(NodeState):
    """Relocated verbatim from SceneNode's six document-attachment fields
    (former backend/domain/model.py fields, R3.9) - graphlink_scene.py's
    add_document_node()/graphlink_node_document.py's DocumentNode.__init__
    attachment metadata (title/content live on SceneNode's own core).
    Stored VERBATIM, exactly as passed in - none of the legacy view-layer
    formatting below happens here; reproducing it is the frontend's job
    (same as the paint()/menu code it replaces). Formatting rules
    extracted from graphlink_nodes/graphlink_node_document.py +
    graphlink_audio.py, for the frontend to reproduce exactly in
    TypeScript:

    - Byte-size formatting (DocumentNode._format_byte_size): if byte_size
      is falsy (None or 0) -> "Unknown". Else repeatedly divide by 1024.0
      walking units ("B","KB","MB","GB","TB"), stopping at the first unit
      where size < 1024.0 (or unit == "TB"); "B" formats as a bare integer
      ("512 B"), every other unit formats with exactly one decimal place
      ("1.5 MB").
    - Duration formatting (graphlink_audio.format_duration): None ->
      "Unknown". Else round(seconds) to the nearest whole second, clamp
      negative to 0, divmod into hours/minutes/seconds; if hours > 0 format
      "H:MM:SS" (hours unpadded, minutes/seconds zero-padded to 2 digits),
      else "M:SS" (minutes unpadded, seconds zero-padded).
    - Metadata rows (DocumentNode._build_metadata_rows), in this exact
      order, each omitted entirely when its value is empty/None: Type
      ("Audio file" if attachment_kind=="audio" else "Document", always
      present) / Duration (formatted, only if duration_seconds is not
      None) / Format (mime_type, only if truthy) / Size (formatted byte
      size, only if byte_size is truthy) / Path (file_path, only if
      truthy).
    - preview_label auto-fill (DocumentNode._build_preview_label), used
      only when the caller didn't supply one: for attachment_kind=="audio"
      -> "Audio | {duration formatted, or 'Audio' if duration_seconds is
      None}"; otherwise derived from title's file extension via
      os.path.splitext: ".pdf" -> "PDF", ".docx" -> "DOCX", any other
      extension -> that extension uppercased without its dot, no extension
      -> "Document".
    - Audio-preview-suppression heuristic
      (DocumentNode._should_show_audio_preview): normalize both `content`
      and the auto-built `audio_details` block the same way (join
      right-stripped lines with "\\n", strip the whole string, lowercase).
      Hide the content-preview panel (show only the metadata table) when:
      normalized content is empty; OR normalized content == normalized
      audio_details (content is nothing but the auto-generated metadata
      block); OR normalized content startswith "audio attachment" AND
      contains "duration:" (catches legacy-saved sessions whose persisted
      content is an older/differently-valued metadata block). Otherwise
      show the preview. `audio_details` itself is the joined lines: "Audio
      attachment", then "Duration: {formatted}" if duration_seconds is not
      None, "Format: {mime_type}" if truthy, "Size: {formatted byte size}"
      if byte_size truthy, "Path: {file_path}" if truthy - same
      presence/order rules as the metadata rows above."""

    attachment_kind: str = ""
    file_path: str = ""
    mime_type: str = ""
    duration_seconds: float | None = None
    byte_size: int | None = None
    preview_label: str = ""


@dataclass
class WebResearchState(NodeState):
    """Relocated verbatim from SceneNode's six web-research fields (former
    backend/domain/model.py fields, R5.1) - one research run's live
    progress/outcome. SceneNode's own `content` field (reused, same
    pattern as code/thinking/html) holds the query text - not duplicated
    here. research_stage is one of the empty-string sentinel ("" - never
    run) or the 9 ResearchStage enum values from
    graphlink_plugins/web_research/domain.py's own .value strings:
    "preparing" | "searching" | "fetching" | "extracting" | "validating" |
    "synthesizing" | "completed" | "cancelled" | "failed".
    research_result is the wire-shaped (camelCase) ResearchResult, or None
    before the first run ever completes - deliberate stale-while-
    revalidate (a NEW run does not clear this on start; see
    start_web_research_run's own docstring)."""

    research_stage: str = ""
    research_completed: int = 0
    research_total: int = 0
    research_active_source_id: str | None = None
    research_error: str = ""
    research_result: dict | None = None
    # ADR-021 stage 21.5: opt in to keeping this node's fetched sources in
    # the local knowledge store instead of discarding them after the run.
    # WebResearchRequest.retain_to_knowledge and the whole retention path
    # under graphlink_plugins/web_research/service.py shipped complete and
    # tested at ADR-017, but NO production caller ever set the flag - the
    # capability was unreachable from the app. This per-node preference is
    # what finally sets it, and it persists (unlike code_sandbox's own
    # allow_source_builds, which is a single run's approval and deliberately
    # ephemeral): a node the user has told to remember its sources should
    # still do so after a reload. Default False keeps Web Research's
    # long-standing "fetches, summarizes, and discards" behavior for every
    # node that has not opted in.
    research_retain_to_knowledge: bool = False


@dataclass
class ChartState(NodeState):
    """Relocated verbatim from SceneNode's nine chart fields (former
    backend/domain/model.py fields, R6.2) - graphlink_canvas_chart_item.py's
    ChartItem, ported to a backend-rendered PNG (see
    graphlink_chart_rendering.py's own module docstring for why -
    matplotlib+FigureCanvasAgg was already Qt-free upstream; only the
    QImage-wrapping step needed replacing).

    - chart_type: one of SUPPORTED_CHART_TYPES (graphlink_chart_data.py):
      "bar" | "line" | "pie" | "histogram" | "sankey".
    - chart_data: ALREADY-canonicalized (canonicalize_chart_data's own
      output shape) - add_chart_node does NOT call canonicalize_chart_data
      itself; the caller (backend/agents.py's generateChart intent, via
      AgentDispatcher.start_chart_generation) is responsible for that, so
      it can catch ChartDataError itself and still create a placeholder
      chart with chart_error set on failure, matching legacy's never-
      hard-fail contract, rather than add_chart_node raising and aborting
      node creation entirely.
    - chart_error: non-empty if generation/canonicalization degraded to a
      placeholder - the chart still has real (if minimal) chart_data and
      renders SOMETHING client-side, never a blank/broken state (the intent
      layer's own never-hard-fail contract - ADR-013 stage 13.3's
      respond_json raises StructuredOutputError rather than silently
      degrading through several fallback tiers the way the retired
      ChartDataAgent used to; catching that and showing a placeholder is
      this layer's job, not generation's).
    - ADR-013 stage 13.4 retired chart_asset_id/chart_asset_version: the
      backend-rendered display PNG they addressed (add_chart_node's initial
      render, resize_chart's re-render) went dead the moment stage 13.2
      shipped the client-side interactive renderer - the frontend has drawn
      every chart straight from chart_data ever since, never fetching that
      PNG. Matplotlib now renders ONLY for the export/copy endpoint
      (backend/assets.py), which re-renders fresh on every request rather
      than reading anything cached on this state.
    - chart_width/chart_height: default to legacy ChartItem.DEFAULT_WIDTH/
      DEFAULT_HEIGHT - add_chart_node reads these dataclass defaults
      directly off a freshly-constructed node's state (not a second
      literal) when rendering a freshly-created chart's first PNG, so the
      two can never drift apart. resize_chart clamps any later change into
      [CHART_MIN_WIDTH, CHART_MAX_WIDTH] / [CHART_MIN_HEIGHT,
      CHART_MAX_HEIGHT] (backend/domain/model.py).
    - chart_aspect_locked: legacy ChartItem.aspect_ratio_locked's own
      default (True, unlike most bool fields in this module which default
      False) - resize_chart consults this to decide whether to re-derive a
      dimension after clamping; toggle_chart_aspect_lock flips it without
      touching size or re-rendering.
    - chart_source_node_id: provenance - which node's content the chart
      data was generated from, always the parent branch-point edge's
      source in this implementation (legacy's rarer "different node" case
      is a known, accepted simplification, not replicated)."""

    chart_type: str = ""
    table_output: TableOutput | None = None
    chart_data: dict = field(default_factory=dict)
    chart_error: str = ""
    chart_width: float = 480.0
    chart_height: float = 340.0
    chart_aspect_locked: bool = True
    chart_source_node_id: str = ""


@dataclass
class GroupSizedState(NodeState):
    """The two fields frame and container genuinely share.

    FrameState's docstring explains why those two kinds are NOT one class:
    is_locked and the group_manual_* quartet are meaningless for a
    container, and forcing them onto a shared base would resurrect the
    "every kind carries fields it never uses" problem the migration exists
    to remove. That reasoning is about those five fields. It was never
    about group_width/group_height, which the wire contract names for both
    kinds and which every piece of group geometry reads for both.

    Naming that overlap in one place is what lets the group-geometry code
    be type-checked: `_recompute_group_bounds` and its callers look a node
    up, confirm it is a frame or a container, and then read
    `.state.group_width` - which no single per-kind class could describe.
    Nothing about the wire payload, the persisted shape or either kind's
    field set changes; the fields are declared one level up.
    """

    group_width: float | None = None
    group_height: float | None = None


@dataclass
class FrameState(GroupSizedState):
    """Relocated verbatim from SceneNode's frame-only fields (former
    backend/domain/model.py fields, R6.1).

    - is_locked: legacy default is LOCKED (True), unlike every other bool
      field in this module (which all default False). Containers have no
      lock concept at all - see create_container's own docstring for why
      no lock toggle is exposed for them.
    - group_manual_width/group_manual_height: the MANUAL resize override
      recorded by resize_frame, cleared back to None by
      fit_frame_to_content. This pair (unlike group_width/group_height
      below) is the single, stable source of truth for "is this frame
      currently manually sized": it is NEVER auto-populated by
      _recompute_group_bounds's own auto-fit branch, only ever written by
      resize_frame/fit_frame_to_content, so its None-ness survives a
      collapse/expand round-trip untouched (unlike group_width/
      group_height, which DO get temporarily overwritten with the fixed
      collapsed-pill size while is_collapsed - see toggle_group_collapsed).
      Deliberately excluded from scene_payload()/the wire - pure internal
      bookkeeping, mirrors gitlink_imported_root's own "server-side only"
      precedent.
    - group_manual_x/group_manual_y: the position counterpart to
      group_manual_width/height above - set by move_node whenever a frame
      is dragged directly (locked whole-group drag OR an independently-
      dragged unlocked frame), cleared back to None by
      fit_frame_to_content. Exists so an unlocked frame's own drag
      actually sticks - without an explicit anchor, the very next member
      move would recompute the frame straight back to bbox-of-members-
      centered, silently undoing the drag (legacy let an unlocked frame's
      outline be repositioned independently of its members; this is that
      same capability, ported). See _recompute_group_bounds for
      how this anchor is unioned with the live bbox so it still can never
      clip a member, matching legacy's own rect.united() guarantee. Same
      wire/kind-scoping posture as group_manual_width/height above
      (server-side only).
    - group_width/group_height: the frame's current effective on-canvas
      size, kept live by _recompute_group_bounds - the fixed
      GROUP_COLLAPSED_WIDTH/HEIGHT pill while is_collapsed, else
      group_manual_width/height verbatim while a manual override is
      active, else the padded bbox-of-members auto-fit size. THIS is the
      pair the wire contract names group_width/group_height and exposes as
      groupWidth/groupHeight - group_manual_width/height above exist
      purely so a frame's manual override survives a collapse/expand
      round-trip without the collapsed-pill overwrite (this pair)
      destroying it.

    NOT the same class as ContainerState: is_locked/group_manual_* are
    explicitly meaningless for containers (no lock concept, no
    manual-resize capability - no resize_container method exists), so
    forcing them onto a shared base would resurrect the exact "every kind
    carries fields it never uses" problem this migration exists to remove.
    group_width/group_height ARE common to both, and are declared on the
    GroupSizedState base both inherit - see its own docstring."""

    is_locked: bool = True
    group_manual_width: float | None = None
    group_manual_height: float | None = None
    group_manual_x: float | None = None
    group_manual_y: float | None = None


@dataclass
class ContainerState(GroupSizedState):
    """Relocated verbatim from SceneNode's group_width/group_height fields
    (former backend/domain/model.py fields, R6.1), as they apply to
    container kind specifically - see FrameState's own docstring for why
    this is a separate class from FrameState rather than the same one,
    despite the field-name overlap. The two fields themselves are declared
    on GroupSizedState, which both inherit."""


@dataclass
class GitlinkState(NodeState):
    """Relocated verbatim from SceneNode's nineteen gitlink fields (former
    backend/domain/model.py fields, R5.3) - the Gitlink node's real
    persisted shape: reads a GitHub repo (or a local checkout) into
    structured XML context, proposes an LLM change set, and only writes to
    disk after an explicit, fingerprint-verified approval.

    - gitlink_repo/gitlink_branch/gitlink_scope_mode/gitlink_local_root:
      the node's live repo/branch/scope-mode/local-checkout-path
      selection, set by store_gitlink_repo_tree, store_gitlink_snapshot_
      root, set_gitlink_local_root and store_gitlink_context (backend/
      domain/graph.py).
    - gitlink_imported_root: mirrors legacy repo_state["imported_root"] -
      remembers which local path a prior Import Repo Snapshot produced, so
      a later run can reuse it without re-downloading. Server-side
      bookkeeping ONLY: deliberately absent from scene_payload()/
      SceneNodeRow - there is no wire field for it, nothing on the
      frontend ever needs to read it directly (gitlink_local_root is
      what's shown/edited).
    - gitlink_repo_file_paths/gitlink_selected_paths: the scanned
      text-file path list and the user's Build-Context selection out of
      it.
    - gitlink_task_prompt: the natural-language ask for the current
      Generate Change Set run.
    - gitlink_context_xml: DESIGNED ceiling of 180,000 chars (repository.
      py's MAX_CONTEXT_CHARS) - an order of magnitude above this state's
      other fields' implicit ceilings. scene_payload() resends every node
      on roughly 20 undebounced triggers (see SceneDocument.image_assets'
      own comment) - inlining a 180KB text blob there would reproduce
      that exact cost on every unrelated mutation for the rest of the
      session. EXCLUDED from scene_payload() on purpose; served on demand
      via the read-only fetchGitlinkContext intent instead (see
      fetch_gitlink_context_xml, backend/domain/graph.py). Deleted
      automatically when the node is deleted - no separate eviction
      bookkeeping needed (unlike image_assets, this never leaves this
      dataclass instance).
    - gitlink_context_stats: repository.py's build_context_bundle returns
      a mixed int/str dict (scanned_files/loaded_files/included_files/
      load_errors/context_omissions are ints; source_root/summary are
      strings) - store_gitlink_context stringifies every value before
      assigning here so the wire field this feeds (scene_payload()'s
      "gitlinkContextStats") stays honestly dict[str, str] end to end,
      matching how graphlink_scene_payload.py's SceneNodeRow types it for
      codegen. DEVIATION from a literal-verbatim forward: unlike R5.1's
      providerSnapshot (typed dict[str, str] but always populated as {}
      at runtime, so the type is never really exercised),
      gitlink_context_stats IS genuinely populated with int values at
      runtime - forwarding it unmodified would make the generated
      validateSceneState() reject every real context-build result. The
      str-coercion in store_gitlink_context is load-bearing, not a
      defensive formality.
    - gitlink_context_summary: built purely from aggregate file counts
      (repository.py's build_context_bundle), never from paths/content -
      two different Build Context results (e.g. selecting a different
      single file each time) can produce an IDENTICAL summary string.
    - gitlink_context_version: R5.3 post-review FIX 6 - a genuine
      MONOTONIC per-node counter, incremented unconditionally every time
      store_gitlink_context lands a successful Build Context result -
      unlike gitlink_context_summary above, this can never collide.
      Without this field, two DIFFERENT Build Context results could
      produce an identical summary string, tricking the frontend's
      lazy-fetch-once guard (keyed on data.gitlinkContextSummary) into
      skipping a real refetch and showing stale XML. UNLIKE
      gitlink_context_xml/gitlink_change_local_root, this DOES need to be
      on the wire (see scene_payload()) - the frontend reads it to detect
      "a new build landed" even when the summary text happens to repeat.
    - gitlink_proposal_markdown/gitlink_pending_changes/
      gitlink_preview_text: landed by complete_gitlink_run - the
      human-readable proposal, the structured change list Apply actually
      acts on, and the diff-style preview text.
    - gitlink_change_fingerprint: a fingerprint (see
      graphlink_plugins.gitlink.agent's _fingerprint_changes) of the
      currently-previewed gitlink_pending_changes, checked by
      start_gitlink_apply (backend/agents.py) immediately before writing,
      so a stale/superseded approval can never be replayed.
    - gitlink_change_local_root: R5.3 post-review FIX 2 - the local_root
      the approved change set's WRITE DESTINATION was bound to at Run
      time (see complete_gitlink_run). _fingerprint_changes only hashes
      file content/paths/operations, never local_root - this field is
      deliberately NOT hashed itself, since it is reused verbatim from
      gitlink/agent.py, shared with the legacy Qt app. Without this
      separate binding, a still-valid fingerprint would let previously-
      reviewed content be written into a directory that was never diffed
      or shown to the user, if gitlink_local_root changes between Run and
      Apply (see start_gitlink_apply's fourth check in backend/agents.py).
      Plain internal bookkeeping field, like gitlink_context_xml: NEVER
      added to scene_payload()/the codegen dataclass source - the
      frontend never reads this directly, only the backend enforces it.
    - gitlink_change_state: draft | previewed | applying | applied - see
      complete_gitlink_run/fail_gitlink_apply (backend/domain/graph.py)
      for the transitions.
    - gitlink_error: the current run/apply's error banner text, cleared
      on the next attempt."""

    gitlink_repo: str = ""
    gitlink_branch: str = ""
    gitlink_scope_mode: str = "selected"
    gitlink_local_root: str = ""
    gitlink_imported_root: str = ""
    gitlink_repo_file_paths: list[str] = field(default_factory=list)
    gitlink_selected_paths: list[str] = field(default_factory=list)
    gitlink_task_prompt: str = ""
    gitlink_context_xml: str = ""
    gitlink_context_stats: dict[str, str] = field(default_factory=dict)
    gitlink_context_summary: str = ""
    gitlink_context_version: int = 0
    gitlink_proposal_markdown: str = ""
    gitlink_pending_changes: list[dict[str, Any]] = field(default_factory=list)
    gitlink_preview_text: str = ""
    gitlink_change_fingerprint: str | None = None
    gitlink_change_local_root: str | None = None
    gitlink_change_state: str = "draft"
    gitlink_error: str = ""



# User-authored and model-produced Python is approved before execution,
# but must also be bounded before entering live node state and saved scenes.
# A venv isolates Python dependencies, NOT the host's user permissions.
CODE_SANDBOX_MAX_CODE_CHARS = 100_000
CODE_SANDBOX_MAX_REQUIREMENTS_CHARS = 16_384
CODE_SANDBOX_MAX_PROMPT_CHARS = 12_000


@dataclass
class CodeSandboxState(NodeState):
    """Relocated verbatim from SceneNode's ten code_sandbox fields (former
    backend/domain/model.py fields, R5.4) - the Execution Sandbox node's
    real persisted shape: runs Python inside an isolated per-node
    virtualenv (VirtualEnvSandbox, keyed by code_sandbox_sandbox_id) with
    a per-node requirements.txt manifest. There is no mode field/toggle
    here (unlike Py-Coder) - the real branch is "prompt blank AND code
    already exists -> re-run existing code as-is; else -> generate from
    prompt", resolved by the dispatch method checking code_sandbox_code
    at call time (see AgentDispatcher.start_code_sandbox_run in
    backend/agents.py).

    - code_sandbox_sandbox_id: minted ONCE, at node-creation time (see
      add_code_sandbox_node), and is a pure internal directory-naming
      key - never shown or edited by the user, never even read by the
      frontend. EXCLUDED from scene_payload() and from the codegen
      SceneNodeRow source, mirroring gitlink_imported_root's own
      "server-side bookkeeping only" precedent exactly.
    - code_sandbox_requirements/code_sandbox_prompt/code_sandbox_code/
      code_sandbox_output/code_sandbox_analysis: the user's live,
      still-editable requirements manifest and prompt/code draft, and
      the last run's stdout/analysis.
    - code_sandbox_approval_requirements: R5.4 CODESANDBOX FIX (closing
      the requirements-disclosure staleness race) - a display-only
      SNAPSHOT of the EXACT requirements manifest string this specific
      pending approval refers to - distinct from code_sandbox_
      requirements (the user's still-live, still-editable draft for the
      NEXT run). The real race this closes: AgentDispatcher.
      start_code_sandbox_run (backend/agents.py) reads requirements_
      manifest synchronously, at the very top of its own _run(), into a
      local `manifest` variable - BEFORE the one real await in that
      function (the asyncio.to_thread call to the generation agent). A
      user can send a new setCodeSandboxRequirements intent during that
      await window (it is ungated by any busy check), changing
      code_sandbox_requirements to something different before the
      approval panel is ever shown. Since the old approval panel
      displayed the LIVE code_sandbox_requirements field, the disclosed
      package list could differ from the manifest the backend actually
      installs a moment later - showing the WRONG list is worse than
      showing none for a security disclosure. This field is instead
      populated from that SAME already-frozen local `manifest` variable,
      at the exact moment code_sandbox_awaiting_approval flips True -
      exposing a value already correctly frozen, not re-reading
      anything live, so this introduces no new race. Cleared (empty
      string) everywhere code_sandbox_awaiting_approval itself is
      cleared: inline in start_code_sandbox_run immediately after the
      approval future resolves, and in complete_code_sandbox_run/
      fail_code_sandbox_run.
    - code_sandbox_approved_fingerprint: ADR-002 P0 - fingerprints exactly
      what the open gate is asking about ({"code": code_sandbox_code,
      "manifest": code_sandbox_approval_requirements}), frozen at the same
      already-correct moment as code_sandbox_approval_requirements above,
      for the identical staleness-avoidance reason: approve_code_execution
      must confirm the human approved THIS disclosed code/manifest pair,
      not whatever is live on the node when the approval lands. Internal
      bookkeeping only, EXCLUDED from scene_payload().
    - code_sandbox_approval_allow_source_builds: ADR-005 stage 5.5's
      "source-build escalation" - the user's live opt-in, made WHILE this
      specific approval is pending, to let this one run's dependency
      install build a source-only package instead of the
      --only-binary :all: default (VirtualEnvSandbox.sync_requirements,
      graphlink_plugins/code_sandbox/domain.py). Deliberately NOT part of
      code_sandbox_approved_fingerprint above: that fingerprint pins
      CONTENT identity (the code/manifest actually being approved must
      not silently change before it runs); this field is a permission
      granted alongside approving that content, decided by the user
      during the same approval window rather than frozen at gate-open.
      Reset to False every time a gate opens (both the initial gate AND
      each repair-loop re-gate in AgentDispatcher.start_code_sandbox_run,
      backend/agents.py - a review-fix: an earlier version of this stage
      only reset it at the initial gate, leaving a stale True able to
      render a repair round's checkbox as checked despite no user action
      that round) so a source-build opt-in never silently carries over to
      code the user has not yet seen.

      ADR-005 stage 5.5 review-fix (real race found by a 4-lens
      adversarial review): AgentDispatcher does NOT read this field again
      after the approval future resolves. `future.set_result()`
      (AgentDispatcher._resolve_approval) only SCHEDULES the waiting
      coroutine's resumption rather than running it inline, so a second
      WS connection's setCodeSandboxAllowSourceBuilds could land in that
      scheduling gap and change what an already-decided approval installs.
      Instead, _resolve_approval snapshots this field into
      RunHandle.approval_snapshot (backend/run_lifecycle.py) SYNCHRONOUSLY,
      in the same uninterruptible stretch as future.set_result() itself -
      see that field's own doc for the full mechanism - and
      start_code_sandbox_run reads the handle's snapshot, never this field
      directly, once approval resolves.

      Cleared back to False alongside code_sandbox_approval_requirements
      at every point that field is cleared.
    - code_sandbox_approval_is_repair: ADR-005 stage 5.5 review-fix -
      distinguishes the INITIAL approval gate (False) from any repair-loop
      re-gate (True). VirtualEnvSandbox.sync_requirements is only ever
      called once per run, before the repair loop starts, so the source-
      build checkbox has no dependency install left to affect on any
      repair round - CodeExecutionApprovalPanel.tsx uses this field to
      hide that otherwise-genuinely-inert control on repair rounds, rather
      than let a user take an action that silently does nothing. Reset at
      every gate-open (False at the initial gate, True at each repair
      re-gate) alongside the other gate-open fields.
    - code_sandbox_error: the current run's error banner text, cleared
      on the next attempt."""

    code_sandbox_sandbox_id: str = ""
    code_sandbox_requirements: str = ""
    code_sandbox_prompt: str = ""
    code_sandbox_code: str = ""
    code_sandbox_output: str = ""
    code_sandbox_analysis: str = ""
    code_sandbox_awaiting_approval: bool = False
    code_sandbox_approval_requirements: str = ""
    code_sandbox_approved_fingerprint: str | None = None
    code_sandbox_approval_allow_source_builds: bool = False
    code_sandbox_approval_is_repair: bool = False
    code_sandbox_error: str = ""


@dataclass
class CodeReviewState(NodeState):
    """The Review Lens node's persisted shape: a guided pull-request
    review - fetch a PR's unified diff, walk through it in
    logically-grouped order, and surface severity-tiered findings plus a
    deterministic weighted scorecard.

    - code_review_pr_url: the pasted PR link (user input, verbatim).
    - code_review_repo/pr_number/pr_title/pr_state/pr_html_url/base_ref/
      head_ref/additions/deletions/changed_files: the fetched PR identity,
      landed by store_code_review_diff (backend/domain/
      nodes_code_review.py - it moved out of graph.py with the rest of
      CodeReviewOps).
    - code_review_files: per-file rows {path, status, additions,
      deletions, patch, patch_truncated, previous_path?}. Patches are
      capped at fetch time (review_lens/diff_fetch.py's
      MAX_FILE_PATCH_CHARS) so this stays bounded.
    - code_review_diff_text: the FULL unified diff (up to MAX_DIFF_CHARS).
      Same ceiling reasoning as GitlinkState.gitlink_context_xml: the
      scene topic republishes on ~20 undebounced triggers, so a 60KB blob
      riding every snapshot would tax every unrelated mutation for the
      rest of the session. EXCLUDED from scene_payload() on purpose;
      served on demand via the read-only fetchCodeReviewDiffText intent.
    - code_review_diff_version: monotonic per-node counter bumped by every
      successful fetch (the R5.3 post-review FIX 6 precedent) - the
      frontend keys its lazy-diff cache on this, never on a summary
      string that two different fetches could share.
    - code_review_walkthrough/findings/errors: landed by
      complete_code_review_run. Findings/errors carry stable f1../e1..
      ids (assigned by the engine at normalization time) so
      code_review_dismissed_ids survives re-reviews and snapshots.
    - code_review_scores: per-category ints in memory; the wire field
      (scene_payload()'s "codeReviewScores") is honestly dict[str, str]
      - coerced at the wire builder, mirroring store_gitlink_context's
      own str-coercion precedent for gitlinkContextStats. A fallback
      (pre-screen) review populates ONLY the categories a heuristic
      actually lowered, so an empty or partial dict here is expected and
      means "not graded", never "graded 0".
    - code_review_qa: the 20 most recent {question, answer} follow-ups
      answered over the stored diff. The cap is a literal in
      append_code_review_qa (and matched by session_load's own restore
      cap); there is no MAX_QA_ENTRIES constant, despite what this comment
      claimed for as long as the field has existed.
    - code_review_state: draft (no diff yet) | fetched (diff ready) |
      reviewed (a review landed).
    - code_review_error: the current fetch/run/ask error banner text,
      cleared on the next attempt."""

    code_review_pr_url: str = ""
    code_review_repo: str = ""
    code_review_pr_number: int = 0
    code_review_pr_title: str = ""
    code_review_pr_state: str = ""
    code_review_pr_html_url: str = ""
    code_review_base_ref: str = ""
    code_review_head_ref: str = ""
    code_review_additions: int = 0
    code_review_deletions: int = 0
    code_review_changed_files: int = 0
    code_review_files: list[dict[str, Any]] = field(default_factory=list)
    code_review_files_truncated: bool = False
    code_review_diff_text: str = ""
    code_review_diff_truncated: bool = False
    code_review_diff_chars: int = 0
    code_review_diff_version: int = 0
    code_review_walkthrough: list[dict[str, Any]] = field(default_factory=list)
    code_review_findings: list[dict[str, Any]] = field(default_factory=list)
    code_review_errors: list[dict[str, Any]] = field(default_factory=list)
    code_review_dismissed_ids: list[str] = field(default_factory=list)
    code_review_title: str = ""
    code_review_overview: str = ""
    code_review_confidence: str = ""
    code_review_scores: dict[str, int] = field(default_factory=dict)
    code_review_quality_score: int = 0
    code_review_verdict: str = "none"
    code_review_risk: str = ""
    code_review_quality_summary: str = ""
    code_review_qa: list[dict[str, str]] = field(default_factory=list)
    code_review_state: str = "draft"
    code_review_error: str = ""


# The card's wire fields. Older sessions lack headlineContextJson; they can
# only be upgraded after matching an independently verified source snapshot.
SCIENCE_REFERENCE_LEGACY_KEYS = (
    "packId", "packTitle", "operationId", "operationTitle",
    "summary", "headlineKey", "headlineValueJson", "resultHash", "receiptHash",
)
SCIENCE_REFERENCE_KEYS = (
    "packId", "packTitle", "operationId", "operationTitle",
    "summary", "headlineKey", "headlineValueJson", "headlineContextJson",
    "resultHash", "receiptHash",
)


def science_reference_or_none(
    value: Any, *, expected: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Accept a saved card only if it equals an independently reconstructed
    receipt-verified reference. Shape alone is NOT proof of provenance.

    An old nine-field card may be upgraded once verified; tampering or an
    absent source fails closed to plain chat content without breaking load.
    """
    if not isinstance(value, dict) or expected is None:
        return None
    if set(value) not in (set(SCIENCE_REFERENCE_KEYS), set(SCIENCE_REFERENCE_LEGACY_KEYS)):
        return None
    if (set(expected) != set(SCIENCE_REFERENCE_KEYS)
            or not all(isinstance(value[key], str) for key in value)
            or any(value[key] != expected[key] for key in value)):
        return None
    return dict(expected)


@dataclass
class ChatVersion:
    """A durable alternative for one chat bubble.

    The public projection is SceneNode.content and ChatState.provider/model.
    Reply badges are also snapshotted so selecting an older answer never
    displays another attempt's cost, interrupted flag, or tool-call ledger.
    """

    content: str
    provider_name: str | None = None
    model_name: str | None = None
    model_reason: str | None = None
    created_at: str = ""
    incomplete: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    # A message can include image/audio parts. Keep the selected version's
    # original media when alternatives are created, not only its text mirror.
    parts: list[dict[str, Any]] | None = None
    # Provenance belongs to each alternative, not to the entire node.
    history_fingerprint: str | None = None
    knowledge_enabled: bool | None = None
    # The answer the model actually gave, minus private reasoning, when the
    # canvas shows it differently (fenced code moved into Code cards). None
    # means `content` already is the model-visible text (#1099).
    model_content: str | None = None
    # Code and thinking cards this version generated, as
    # {"type", "content"[, "language"]} in creation order. None means not
    # recorded (older saves, partial replies, re-runs), and version switches
    # then leave the canvas cards alone (#1100).
    artifacts: list[dict[str, str]] | None = None


MAX_CHAT_VERSIONS = 20


@dataclass
class ChatState(NodeState):
    """Relocated verbatim from SceneNode's eight chat-only fields (former
    backend/domain/model.py fields). SceneNode's own `content` field
    (core, not duplicated here) holds the chat message text - is_user/
    content_parts describe HOW that text should render, never a second
    copy of it.

    - is_user: True for a user-authored message, False for an assistant
      reply - graphlink_session/serializers.py's own raw_content/is_user/
      is_collapsed shape, minus everything Qt-only (paint state, scroll
      position, docked-child widgets).
    - chat_scroll_value: persisted scroll position within this node's own
      content area (legacy's own scroll_value field). Unlike HtmlState's
      own html_splitter_state, 0.0 (scrolled to the top) IS the genuine
      default for a node that has never been scrolled, so this is a plain
      float, not an Optional - there is no "unset" state worth
      distinguishing here.
    - content_parts: the RAW (already-decoded - "data" holds real Python
      bytes, never base64 text) multimodal parts list for a chat node
      whose legacy raw_content was a list of typed parts (e.g. an inline
      pasted image) rather than a plain string - see content_codec.py's
      own process_content_for_serialization/_for_deserialization, which
      this class does not call directly (see scene_payload()'s own
      comment for the wire-side base64 encoding step this field feeds).
      None for the overwhelmingly common plain-text case, where `content`
      is the only source of truth. ADDITIVE, not a replacement for
      `content`: even when this is populated, `content` continues to hold
      a flattened-text mirror (join of the text-type parts, or a
      placeholder like "[Image]" for non-text parts) so every existing
      piece of code that already reads `content` as a plain string keeps
      working unchanged.
    - provider/model: the provider/model that produced this node's
      content, e.g. "Anthropic Claude" / "claude-sonnet-5" - resolved from
      ComposerDocument.route() at creation time. Not literally restricted
      to synthesize_branches specifically, even though today only that one
      flow populates it - any future agent-authored chat node could
      reasonably want the same provenance recorded. None means "not
      recorded" (every node created before this field existed, and every
      ordinary chat reply, which already shows its route live in the
      Composer rather than per-message).
    - is_branch_synthesis: ADR-002 Workstream 1 ("Synthesize Branches") -
      marks this node as the output of the Synthesize Branches agent (as
      opposed to an ordinary user/assistant message) - the chat-node
      equivalent of NoteState's own is_branch_comparison, which does the
      same job for note-kind nodes. A distinct flag rather than reusing
      is_branch_comparison: that flag's own kind-check
      (mark_branch_comparison_note raises for a non-note node) would need
      loosening for no benefit, and the two features render completely
      different UI (a badge on a note vs. a badge + the instructions/
      provider/model fields on a chat node).
    - synthesis_instructions: the free-text instructions the user typed to
      steer the synthesis (e.g. "merge the best parts of each"), recorded
      on the result node so its provenance is fully inspectable later -
      the ADR's own acceptance criterion for this feature.
    - branch_status: ADR-002 Workstream 1 ("Branch status and lifecycle") -
      the final, sequenced item after fork/compare/synthesize. One of
      exactly "active" (the default - every existing and newly-created
      chat node starts here), "accepted", "rejected", "superseded".
      Chat-kind only, mirroring is_branch_synthesis's own chat-only
      scoping - "a branch" is fundamentally a chain of chat nodes in this
      data model (see chat_branch_history/get_branch_root, both of which
      only ever walk chat-kind edges). Deliberately PER-NODE with NO
      write-time inheritance/cascade to ancestors or descendants - there
      is no materialized "Branch" object anywhere to cascade through even
      if inheritance were wanted (a branch is discovered by walking
      _branch_parent_edge upward on demand, never stored as a set).
      "Reduce a graph to its accepted paths" is delivered by a separate,
      frontend-only, read-time subtree derivation over this field
      (SceneCanvas.tsx's own computeNonAcceptedNodeIds) - the same posture
      "Hide Other Branches" already uses for a different subtree question,
      not by inventing write-time cascade bookkeeping here."""

    is_user: bool = False
    # A bounded chronological history, including the currently selected
    # alternative. version_index is zero-based; the wire sends only count and
    # index so scene snapshots do not duplicate up to 20 full message bodies.
    versions: list[ChatVersion] = field(default_factory=list)
    version_index: int = 0
    # Selected version's model-visible answer; see ChatVersion.model_content.
    model_content: str | None = None
    # Selected version's generated cards; see ChatVersion.artifacts.
    artifacts: list[dict[str, str]] | None = None
    chat_scroll_value: float = 0.0
    content_parts: list[dict[str, Any]] | None = None
    provider: str | None = None
    model: str | None = None
    # Recorded at dispatch, never re-resolved against later routing settings.
    # None is intentional for messages saved before this field existed.
    model_reason: str | None = None
    is_branch_synthesis: bool = False
    synthesis_instructions: str = ""
    branch_status: str = "active"
    # ADR-006 stage 6.4 (H5, partial-output preservation): True when this
    # node's content is a PARTIAL reply committed after its stream died
    # (failure/cancel/timeout mid-generation) rather than a completed one.
    # The frontend renders an "interrupted - Regenerate to retry" banner on
    # it; a successful regenerate (update_chat_node_content) clears it.
    response_incomplete: bool = False
    # ADR-006 stage 6.8: the provider-reported token counts for the reply
    # this node holds (normalized in backend/providers/base.py's
    # normalize_usage). None means "not reported" - every node created
    # before this field existed, every user message, and every provider
    # path that reports no usage (llama.cpp streams). Rides the same
    # provenance posture as provider/model above, which ordinary chat
    # replies also stamp as of 6.8.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    # The saved cost is the estimate stamped at response time. The scene
    # wire projects a fresh value from unchanged token counts and current
    # overrides when canvas has a live estimator, without altering saved
    # usage or generating undo history. Unknown models are unpriced, and
    # local model prices are genuinely zero.
    estimated_cost_usd: float | None = None
    # ADR-007 stage 7.4: this turn's tool calls + their results, in call
    # order - empty for the overwhelming majority of chat nodes (no tool-use
    # loop exists yet to populate this; ADR-008 is the first real writer).
    # Each item: {"id", "name", "arguments" (a real dict - only JSON-encoded
    # at the wire boundary, see graph.py's scene_payload()), "result",
    # "is_error"} - directly ToolCall's own three fields plus ToolResult's
    # two (backend/providers/base.py, backend/tools.py), not a new shape.
    # Rendered as a collapsible section in ChatNodeView.tsx (the ADR's own
    # "an assistant turn that calls tools renders the calls and their
    # results (collapsible)").
    tool_invocations: list[dict[str, Any]] = field(default_factory=list)
    # The verified Scientific Workbench result a "Discuss in chat" user node
    # was started from (backend/api/intents_nodes.py's
    # _create_scientific_discussion): string-valued keys named exactly as
    # contracts/graphlink_scene_payload.py's ScienceReferenceRow. A display
    # summary only - `content` keeps the exact context the model reads: full
    # JSON for small results, explicitly truncated excerpts for large ones.
    # None for every other chat node.
    science_reference: dict[str, str] | None = None
    # ADR-018 stage 18.2: an explicit model PIN, the opposite direction from
    # provider/model above - those record what a completed reply's content
    # was actually generated by (output provenance); these two decide what
    # the NEXT reply from this node (or, when this node is a branch root,
    # every node in the branch that doesn't pin its own) will be generated
    # by (input routing). Both empty means "no pin here" - resolution falls
    # through to the branch root's own pin, then the workspace task
    # default, then auto (see graphlink_model_catalog.resolve_model_ref).
    # A pin is a real (provider, model_id) pair or nothing - there is no
    # partial-pin state; set_model_override always writes both together and
    # clear_model_override always clears both together.
    override_provider: str = ""
    override_model_id: str = ""
    # ADR-017 stage 17.5: "a branch can be indexed so later branches can
    # retrieve from it" (ADR-017 doc's own Decision #2, "Sources"
    # paragraph) - True after the user has opted THIS node's branch
    # history (chat_branch_history(this node's id): root down to this
    # node) into knowledge indexing. Per-node, not cascaded to ancestors/
    # descendants - the same no-write-time-inheritance posture
    # branch_status's own comment documents; toggling it on a leaf node
    # indexes that leaf's own root-to-here history, toggling it on an
    # earlier node in the same chain indexes a shorter prefix, and neither
    # write touches the other node's own flag. Setting this to True is
    # also the TRIGGER for a one-time indexing pass over that history as
    # of right now (backend/api/intents_knowledge.py's own
    # set_chat_index_into_knowledge intent runs the ingest BEFORE flipping
    # this flag). Clearing it removes the branch's indexed source;
    # undo/redo also synchronize the external document. New turns are not
    # indexed automatically - re-add the branch to capture a new snapshot.
    index_into_knowledge: bool = False
    # None follows the workspace's document-presence default. A boolean is a
    # deliberate per-branch preference, resolved along chat ancestry by
    # BranchesOps so sibling forks can choose independently. Unlike the
    # one-time indexing flag above, this controls retrieval on every send.
    use_knowledge: bool | None = None
    # Generation-time context proof. None for user messages, manual replies
    # and every graph saved before this feature. The fingerprint covers the
    # complete canonical ancestor-message path, route and knowledge setting.
    reply_history_fingerprint: str | None = None
    # The request-time effective retrieval setting (workspace default or
    # explicit override). Never inferred retrospectively on reload.
    reply_knowledge_enabled: bool | None = None


@dataclass
class PlanState(NodeState):
    """ADR-008 stage 8.3: the Builder's plan node - the single source of
    truth for a build. The ADR's own decision #2: "Planning is explicit
    and visible: the plan is itself a node (a checklist the user sees and
    can edit before execution proceeds)."

    THE PLAN NODE IS THE RESUME POINT, not any in-memory loop state: a
    paused/interrupted build resumes by claiming a NEW run and rebuilding
    executor context from goal + steps (+ the built nodes' own content via
    graph.read_subgraph) - never from a held transcript. That is what
    makes pause survive app restarts for free (design doc D6), and why
    every field the loop needs to continue lives HERE.

    `steps` items are plain dicts {"id": str, "title": str, "status": str,
    "detail": str} - status one of pending|running|done|failed|skipped.
    Kept as dicts (not a nested dataclass) matching tool_invocations'
    own precedent directly above: the wire layer owns the typed row
    (PlanStepRow in contracts/), the domain keeps the flexible shape.

    `activity` (stage 8.7) items are plain dicts {"tool": str, "summary":
    str, "outcome": "ok"|"error", "stepId": str, "elapsedMs": int} - one
    row per tool the loop invoked, in call order, written by builder.py's
    _log_activity at its single registry.invoke() choke point. This is the
    build's own visible record of WHAT IT DID - distinct from undo (undo_run
    reverts document MUTATIONS; a build's activity log is run telemetry and
    is deliberately left untouched by an undo, so the record of what
    happened survives reverting what happened) and distinct from a chat
    node's tool_invocations (that field holds one TURN's calls for a
    completed reply; this holds a whole BUILD's calls across every turn and
    every step). A capped ring buffer (see builder.py's _ACTIVITY_CAP) -
    a build is bounded at 50 steps x 8 turns, so nothing else bounds this
    list's growth.

    `builder_status` is the loop's own state machine:
      draft -> planning -> awaiting_start -> running <-> awaiting_approval
      running -> paused (budget breach; resumable)
      running -> done | failed | stopped   (terminal)
      any non-terminal on session load -> "interrupted" (terminal,
      resumable - a load-time normalization in session_load, since a
      RunHandle never survives a restart and a stale "running" would
      render a spinner no run backs).

    `run_id` is the LIVE (or most recent) run's RunHandle.request_id -
    what undo_run keys on for "Undo this build", re-stamped on every
    resume (each resume is its own run; undo of a resumed build reverts
    per-run segments, newest first - consistent with undo_run's own
    stop-at-first-non-matching contract).

    Budgets are per-BUILD (not per-run): spent_* accumulate across
    pauses/resumes, so resuming is never a budget reset. Hard ceilings,
    checked before every model turn and every tool invocation - a breach
    pauses with state intact, never silently truncates (the ADR's own
    "Budgets are hard" decision)."""

    plan_goal: str = ""
    plan_steps: list[dict[str, Any]] = field(default_factory=list)
    builder_activity: list[dict[str, Any]] = field(default_factory=list)
    builder_status: str = "draft"
    builder_mode: str = "copilot"  # "copilot" | "autopilot"
    builder_run_id: str = ""
    builder_max_steps: int = 12
    builder_max_tokens: int = 150_000
    builder_max_wall_seconds: int = 900
    builder_spent_steps: int = 0
    builder_spent_tokens: int = 0
    builder_spent_wall_seconds: int = 0
    # Live approval surface (copilot): mirrors code_sandbox's own
    # *AwaitingApproval + frozen-requirements pattern - the panel renders
    # from these; approve/deny resolve the run's approval_future.
    builder_awaiting_tool_approval: bool = False
    builder_approval_tool_name: str = ""
    builder_approval_summary: str = ""
    builder_approval_id: str = ""
    # Pause reason / failure text / final summary - one field, keyed by
    # builder_status, mirroring how research_error/research_stage share a
    # single narrative surface per state.
    builder_status_detail: str = ""


@dataclass
class HarnessState(NodeState):
    """PLAN-2026-08-24 H1: the agent-harness node - a conversational,
    tool-using agent bound to a per-node scratch workspace.

    THE TRANSCRIPT IS THE RESUME POINT, not this state: conversation
    history lives append-only in the workspace's transcript.jsonl
    (backend/harness/transcript.py) and a follow-up task rebuilds context
    by reloading its tail. This state carries only the render surface -
    deliberately NOT the Py-Coder serializer-branch shape where run
    content bloats session.dat.

    `harness_workspace_id` is minted once at node creation (uuid hex, the
    same posture code_sandbox_sandbox_id already established) - node ids are reassigned by array
    position on session reload, so the on-disk workspace needs its own
    durable identity.

    `harness_activity` rows are plain dicts {"tool","summary","outcome",
    "elapsedMs"} - one per invoked tool call across the node's lifetime, a
    capped ring buffer (loop.py's _ACTIVITY_CAP), same telemetry-not-undo
    posture as PlanState.builder_activity.

    `harness_status` state machine:
      idle -> running -> done | failed | stopped
      any non-terminal on session load -> "interrupted" (the PlanState
      load-time normalization: a RunHandle never survives a restart).
    done/failed/stopped/interrupted/idle all accept a new task (a
    follow-up message starts a new run against the same transcript).

    Spent counters are cumulative across the node's lifetime (display
    surface); the hard per-task bound is harness_max_turns, checked
    before every model turn."""

    harness_goal: str = ""
    harness_reply: str = ""
    harness_status: str = "idle"
    harness_status_detail: str = ""
    harness_run_id: str = ""
    harness_workspace_id: str = ""
    # The user directory this node is bound to work in, or "" for the
    # managed scratch workspace (the default). A REQUEST, not a grant: it
    # is honored at run time only if it is in the settings trust list (see
    # backend/harness/workspace.bound_root); otherwise the run silently
    # uses scratch. harness_workspace_active is the RESULT the last run
    # actually bound - the resolved root itself, whether that is the
    # requested user dir or the scratch dir it fell back to - so the UI can
    # tell "the grant did not apply here" apart from "no run has bound this
    # node yet", which is the ONLY reading of a "" active. Rebinding the
    # node (pick a folder / use scratch) clears it back to "" for exactly
    # that reason: a stale result must never be read as a verdict on a
    # binding it predates.
    harness_workspace_path: str = ""
    harness_workspace_active: str = ""
    # Durable node preference; each task snapshots it before executing tools.
    harness_shell: str = "auto"
    # Durable, node-local grants: entries are "effective-shell<TAB>prefix".
    # They are created only by explicit shell approval and may be revoked.
    harness_shell_allow_rules: list[str] = field(default_factory=list)
    # Explicit, opt-in per-workspace commands; never execution grants.
    # Snapshotted by each task and still require the shell approval gate.
    harness_hooks: list[dict[str, Any]] = field(default_factory=list)
    harness_execution_profile: str = "host"
    # User preference (persisted) and mode captured at the latest task claim.
    harness_permission_mode: str = "ask"
    harness_task_permission_mode: str = "ask"
    # Explicit node preference; Isolated remains offline by default.
    harness_network_always: bool = False
    harness_activity: list[dict[str, Any]] = field(default_factory=list)
    harness_max_turns: int = 16
    harness_spent_turns: int = 0
    harness_spent_tokens: int = 0
    # H2's live approval surface: mirrors the plan node's own
    # builder_awaiting_* trio exactly - the panel renders from these,
    # approve/deny resolve the run's approval_future, and (like the plan
    # node's) they are deliberately NOT persisted: they describe a
    # RunHandle that cannot survive a restart.
    harness_awaiting_approval: bool = False
    harness_approval_tool_name: str = ""
    harness_approval_summary: str = ""
    harness_approval_id: str = ""
    # §2.4's graded consent: whether the panel may offer "approve for this
    # session" alongside once/deny. False for Python/executable shell, which is
    # only ever once-or-deny - see backend/harness/shell_policy.py.
    harness_approval_session_offered: bool = False
    # Live per-command network question; never persisted with the graph.
    harness_approval_network_offered: bool = False
    # H3 context accounting. `context_tokens` is the live estimate of the
    # reloaded history the NEXT model call would carry (not a cumulative
    # spend counter - spent_tokens above is that); it drives the node's
    # own context meter and the compaction trigger. `compactions` counts
    # how many times this node's history has been summarized down, so a
    # long-lived agent's history collapses visibly rather than silently.
    harness_context_tokens: int = 0
    harness_max_context_tokens: int = 48_000
    # Live, non-persisted effective ceiling: the smaller of the configured
    # budget above and the selected model's actual served context window.
    # The wire meter uses this, but a follow-up on a larger model can still
    # use the original configured budget.
    harness_effective_context_tokens: int = 48_000
    harness_compactions: int = 0
    # PLAN-2026-08-24 §2.3's todo/plan surface, written by the `plan.update`
    # tool. Rows are {"text", "status"} where status is pending|active|done;
    # this is the model's OWN externalized checklist for a long task, not a
    # Builder-style approved plan it must execute step by step - nothing
    # gates on it, it exists so a person watching a 15-turn run can see the
    # shape of the work rather than a wall of tool calls.
    harness_plan: list[dict[str, Any]] = field(default_factory=list)
    # §2.3's ask-user surface. The mirror of the approval trio above: a
    # parked question the run is blocked on, resolved by the harness/answer
    # intent. Also deliberately NOT persisted - it describes a live future.
    harness_awaiting_question: bool = False
    harness_question: str = ""
