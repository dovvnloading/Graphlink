"""Qt-free session LOAD (Qt-removal plan R6.4).

Reimplements graphlink_session/deserializers.py's SceneDeserializer.
restore_chat() algorithm against backend/canvas.py's SceneDocument - NOT an
import, matching this project's established "reimplement, don't import"
precedent (backend/chat_library.py, backend/composer.py, backend/plugins.py):
deserializers.py itself does `from PySide6.QtCore import QPointF, QRectF` at
module scope, and every `deserialize_*` method body constructs real
QGraphicsItem-family objects (scene.addItem, node.setPos,
node.prompt_input.setPlainText, ...) with no backend analog at all - unlike
graphlink_session/content_codec.py (already 100% Qt-free, loaded directly via
importlib in backend/canvas.py), there is no leaf module here worth loading
as-is. The file's actual VALUE is its ID/index-resolution ALGORITHM, ported
faithfully below; none of its executable Qt-widget code is reused.

Ground truth for every field/key name below was pulled directly from the
CURRENT (still on disk, still Qt-tainted, never imported) deserializers.py/
serializers.py for the 7 surviving node kinds, and from
`git show af72ffd~1:graphlink_app/graphlink_session/{de,}serializers.py` +
`graphlink_app/graphlink_web.py` (the commit immediately before R5-closeout
deleted the Web/Artifact/Gitlink/PyCoder/CodeSandbox branches) for the 5
plugin kinds - never from paraphrase or memory.

THE ALGORITHM (ported from deserializers.py's restore_chat):
1. Every node in the payload's node list is restored in a SINGLE pass, in
   payload order - NOT nodes-then-edges in two separate phases. This matters:
   every kind except "chat" REQUIRES an already-resolved parent to be
   restored at all.
     - chat: no parent, always restored, never connected to anything by this
       step (legacy passes parent_node=None unconditionally).
     - code/document/image/thinking: `parent_content_node_index` (a payload
       LIST POSITION, not persistent_id - no id-fallback exists for this
       specific reference), resolved against all_nodes_map AS BUILT SO FAR
       (i.e. only positions strictly earlier in the list can resolve, since
       later ones haven't been added yet - this exactly matches legacy's own
       single forward pass). If it doesn't resolve, legacy's own
       `if parent_node:` guard means the node is not created at all - ported
       verbatim: no id/edge is registered for that payload index.
     - conversation/html/pycoder/code_sandbox/web/artifact/gitlink:
       `parent_node_index`, same resolution/skip-if-missing rule, different
       key name (this split was verified directly against both the current
       file and the pre-deletion recovery, not assumed).
   Whenever a parent DOES resolve, the freshly-restored node is connected to
   it immediately (document.connect(parent_id, node_id)) - this is the exact
   structural edge legacy's own `scene.add_code_node(..., parent_node)`-style
   constructors create as a side effect of construction; there is no separate
   "basic connection" payload entry for it (those 7+5 connection lists below
   are visual/branch connections between UNRELATED nodes, never the
   node<->its own required parent link).
   Two lookup maps are built as this happens: `all_nodes_map` (payload list
   POSITION -> new backend node id) and `nodes_by_id` (payload persistent
   "id" -> new backend node id, for every kind, used later by connections/
   frames/containers that DO support id-preferred resolution). A third,
   `chat_nodes_map`, is keyed by an ordinal counted ONLY across "chat"-type
   payload entries (not their position in the full node list) - bug #47's own
   fix: system-prompt/group-summary connections reference chat nodes by this
   save-side ordinal specifically, so a skipped node elsewhere can never
   shift it.
2. _restore_children: children_indices/children_ids (id-preferred + index-
   fallback per position) are restored next, but only for kinds the CURRENT
   (post-R5-closeout) CHILD_LINK_NODE_TYPES actually still covers - see
   _CHILD_LINK_KINDS below. Some now-deleted kinds (pycoder/web/artifact/
   gitlink/code_sandbox) also once wrote children_indices, but there is no
   live concept left to restore it into, so they're correctly excluded.
3. Notes, then charts (each in its own try/except - one bad chart must never
   abort the whole load, matching deserializers.py's own per-chart catch),
   are restored next, each building a position -> new-id map of their own.
4. Frames are restored against a "frame source map" = all_nodes_map PLUS
   charts placed at offset node_slot_count+chart_index (frames may reference
   charts as members, never notes). Frame membership is PURE POSITIONAL
   (payload key "items", legacy fallback "nodes") - despite frames also
   carrying an "item_ids" list in the payload, deserialize_frame never reads
   it; only the index list is ever consulted.
5. Containers are restored against a "full item map" = all_nodes_map PLUS
   notes at node_slot_count+note_index, PLUS charts at
   node_slot_count+note_slot_count+chart_index, PLUS frames at
   node_slot_count+note_slot_count+chart_slot_count+frame_index. Also PURE
   POSITIONAL (payload key "items" - required in legacy, tolerated-missing
   here).
   CRITICAL: every one of these offsets is computed from the ORIGINAL
   PAYLOAD COUNTS (node_slot_count = len(node_payloads), etc.), never from
   how many nodes/notes/charts actually survived restoration - using
   survivor counts would shift every later slot whenever anything was
   skipped, silently misattributing frame/container membership. This is
   deserializers.py's own bug #47 fix, re-confirmed by direct reading - the
   single most important invariant in this file.
6. The basic connection lists (the 7 shared by every era:
   connections/content_connections/document_connections/image_connections/
   thinking_connections/conversation_connections/html_connections, PLUS 5
   that existed only before R5-closeout deleted their node kinds:
   pycoder_connections/code_sandbox_connections/web_connections/
   artifact_connections/gitlink_connections - restoring these 5 from an OLD
   save is still meaningful even though the node kinds they usually joined
   are gone, since a connection can link any two nodes) share IDENTICAL
   shape (start/end_node_index + start/end_node_id) and are all resolved the
   same way, against all_nodes_map/nodes_by_id only (never notes/charts/
   frames/containers) - one generic helper handles all 12.
7. system_prompt_connections (note -> chat node) and group_summary_connections
   (chat node -> note) resolve their NODE side id-preferred against the
   GENERAL nodes_by_id map (a node's payload id is unique across every kind)
   and index-fallback against chat_nodes_map specifically (verified directly
   against the call sites in restore_chat: both pass chat_nodes_map, not
   all_nodes_map, as the "nodes_map" positional argument) - the note side is
   always plain positional against notes_map.
8. Pins, view state, and total_session_tokens are restored last.

CONFIRMED, DOCUMENTED GAPS (fields with no backend/canvas.py destination at
all - silently dropped on load, never a crash):
- Note: size (width/height - Notes have no manual-size concept in this
  backend, sized purely from content like legacy itself),
  role/source_ids/operation_id/source_revisions/provider_snapshot (summary-
  note provenance - dead weight even in legacy's own persisted format, since
  no SQL column for these ever existed, so real saved chats never actually
  carry them).
- Web: include_branch_context, warnings, the free-text `status` string (no
  destination distinct from the enum-like `research_stage`).
- Artifact: `local_history` (a second, separate history list from
  conversation_history), `chat_html_cache` (a rendered-HTML cache, not
  source data).
- Code sandbox: the free-text `status` string (backend only has an
  awaiting_approval bool + an error string, a coarser model).
- Chart: `source_node_id` when it legitimately differs from parent_node_id -
  add_chart_node has no parameter for a distinct source id at all (always
  derives it from parent_id); already documented as an accepted
  simplification on chart_source_node_id's own field comment in canvas.py.
- Connections: per-connection waypoint/bend-point pins (legacy's
  serialize_connection alone, of the 12, carries a `pins` list - SceneEdge
  has no field for this at all). A chart's rarer chart-as-parent-of-another-
  chart id-reference (_resolve_chart_ref's own _charts_by_id fallback) - only
  index-based chart-parent resolution is ported here, matching every other
  reference's own "index is the common case, id is the safety net" posture,
  but for this one narrow id-shaped edge case falling back to charts_by_id
  was judged not worth a second parameter on the shared _resolve_ref helper.
- Pycoder/code_sandbox/web/artifact live in-flight-request markers: never
  restored - a loaded node always starts settled (not awaiting approval, not
  mid-run), matching that these are in-memory-only concepts even in legacy.

DELIBERATE RESILIENCE IMPROVEMENT OVER LEGACY (not a gap - a fix): legacy's
own restore_chat has exactly ONE outer try/except around the ENTIRE method
(bar the per-chart loop) - a single malformed node payload (a missing
required key, e.g. `data["code"]`) raises all the way out and aborts the
WHOLE chat load via _handle_load_error, discarding every other node that
would otherwise have restored fine. Every per-node/per-frame/per-container
restore step here is wrapped in its own try/except instead, so one corrupted
entry is skipped rather than sinking the entire session - matches this
increment's already-established "never let one bad item abort everything"
posture (charts already had this in legacy itself; this extends the same
posture everywhere else).

TRANSLATIONS APPLIED (not gaps - legacy and backend just use different
literal values for the same concept):
- node_type "web" -> kind "web_research".
- pycoder `mode` is the persisted enum MEMBER NAME (`node.mode.name`, e.g.
  "AI_DRIVEN"/"MANUAL", uppercase) -> backend `pycoder_mode` wants
  "ai_driven"/"manual" (lowercase).
- gitlink's flat `repo_state` dict (repo/branch/scope_mode/local_root/
  imported_root) -> the 5 discrete gitlink_repo/branch/scope_mode/
  local_root/imported_root fields, a direct 1:1 unpack.
- gitlink's `proposal_data["files"]` -> gitlink_pending_changes, direct copy.
  gitlink_proposal_markdown is DERIVED in legacy (a method on the deleted
  GitlinkNode class, not recoverable as a pure display string with no
  functional role - Apply/regenerate act on gitlink_pending_changes, never on
  the markdown) - synthesized here as a simple, honest list of changed file
  paths instead. Documented simplification, not a silent gap.
- gitlink's `_approved_fingerprint`/change_state are never persisted in
  legacy either (always reset to None / recomputed as
  previewed-if-pending-else-draft on restore there too) - matches backend's
  own complete_gitlink_run contract exactly, so this recomputes the same way
  rather than reading any (nonexistent) payload key.
- research_result: legacy persists `WebNode.research_result_payload`, a
  snake_case dict produced by `ResearchResult.to_dict()`-equivalent
  construction (confirmed directly:
  `graphlink_web.py`'s own `restore_research_result` reads
  request_id/original_query/effective_query/answer_markdown/sources/
  citations/warnings/provider_snapshot - all snake_case), while backend's own
  `research_result` field is CAMEL-CASE (`_research_result_wire`'s own output
  shape, canvas.py - requestId/originalQuery/sources[...]/etc). A generic,
  reversible snake_case -> camelCase key transform (_snake_to_camel_deep
  below) is applied on load.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import re
import uuid
from collections import Counter
from typing import Any, TypedDict, cast

from backend.canvas import (
    ArtifactState,
    ChatState,
    CodeReviewState,
    CodeSandboxState,
    CodeState,
    DocumentState,
    GitlinkState,
    HarnessState,
    HtmlState,
    ImageState,
    PlanState,
    SceneDocument,
    SceneNode,
    SUPPORTED_CHART_TYPES,
    WebResearchState,
    _content_codec,
    _placeholder_chart_data,
)
from backend.domain.model import EDGE_ROLES, EdgeRole, SceneError
from backend.domain.node_access import with_state
from backend.harness.shell_selection import normalize_shell
from backend.harness.shell_isolation import normalize_execution_profile
# Not re-exported by backend.canvas, unlike the kinds above - imported
# from the domain package directly, as session_save.py does.
from backend.domain.table_workflows import restore_table_data
from backend.domain.graph_run_history import restore_graph_runs
from backend.domain.investigation_storage import restore_investigation
from backend.domain.node_states import (
    ARTIFACT_MAX_CHARS, ChartState, FrameState, NoteState, FalMediaState, ModelState, ModelTextBinding,
    NodeState, PersistedPluginState, PluginStateSnapshot, science_reference_or_none,
    ChatVersion, MAX_CHAT_VERSIONS,
)
from backend.plugin_sdk import MAX_PLUGIN_STATE_BYTES, NodeKindSpec, PluginRegistry, discover_plugins
from graphlink_chart_data import ChartDataError, canonicalize_chart_data
from graphlink_navigation_pins import NavigationPinRecord
from graphlink_settings_store import SettingsManager

logger = logging.getLogger(__name__)

# ADR-009 stage 9.5: the asset store in effect for the CURRENT restore.
#
# Threaded as a contextvar rather than as a parameter because the per-kind
# restorer dispatch table below is ~20 lambdas all sharing the signature
# (payload, document); widening every one of them to carry a store only
# _restore_image_payload reads would be churn for no gain. A contextvar,
# not a bare module global, so the value can never leak between concurrently
# restoring sessions - restore_chat_into_document sets it, and resets it in
# a finally, around a fully synchronous call (no awaits inside), so the
# window is atomic with respect to the event loop.
_ACTIVE_ASSET_STORE: contextvars.ContextVar = contextvars.ContextVar(
    "graphlink_active_asset_store", default=None
)


# -- small, generic helpers --------------------------------------------------

_SNAKE_RE = re.compile(r"_([a-z0-9])")


def _snake_to_camel(key: str) -> str:
    return _SNAKE_RE.sub(lambda m: m.group(1).upper(), key)


def _snake_to_camel_deep(value: Any) -> Any:
    """Recursively re-keys dicts from snake_case to camelCase. Used only for
    `research_result` - see this module's own docstring for why. A pure,
    side-effect-free mapping function, not a SceneDocument method (same
    posture as canvas.py's own _research_result_wire/_content_parts_wire
    helpers)."""
    if isinstance(value, dict):
        return {_snake_to_camel(str(k)): _snake_to_camel_deep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_snake_to_camel_deep(item) for item in value]
    return value


def _flatten_multimodal_text(parts: list[dict[str, Any]]) -> str:
    """Derives the plain-text mirror every existing piece of code expects in
    SceneNode.content, from a decoded multimodal parts list - joins text-type
    parts, and stands in a plain placeholder for any non-text part, matching
    content_parts's own field comment on SceneNode ("a placeholder like
    '[Image]' for non-text parts")."""
    pieces: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            pieces.append(part["text"])
        elif part.get("type") == "image_bytes":
            pieces.append("[Image]")
    return "\n".join(pieces)


def _restore_history(raw_history: Any) -> list[dict[str, Any]]:
    """SceneNode.history is typed list[dict[str, str]] - a PLAIN-TEXT mirror,
    unlike content_parts (which has its own dedicated wire-side base64 re-
    encoder, _content_parts_wire in canvas.py). A legacy conversation_history
    entry's "content" can legitimately be a multimodal parts list too (an
    old pasted-image turn) - calling content_codec.deserialize_history on it
    would decode that into raw Python bytes, which then has nowhere safe to
    go: history has no equivalent wire re-encoder, so those bytes would hit
    json.dumps() directly and crash the ENTIRE scene publish (found via a
    live drive against a real ~/.graphlink/chats.db entry - "TypeError:
    Object of type bytes is not JSON serializable", not a hypothetical).
    Flattening multimodal entries to the same "[Image]"-placeholder text
    mirror _flatten_multimodal_text already uses for the node's own content
    field keeps this field's own str contract intact instead."""
    if not isinstance(raw_history, list):
        return []
    restored: list[dict[str, Any]] = []
    for message in raw_history:
        if not isinstance(message, dict):
            continue
        new_message = dict(message)
        content = new_message.get("content")
        if isinstance(content, list):
            # _flatten_multimodal_text only ever reads a part's "type"/"text"
            # keys, never "data" - flattening straight from the still-
            # base64-encoded parts (no need to decode_image_bytes first just
            # to immediately discard the bytes).
            new_message["content"] = _flatten_multimodal_text(content)
        restored.append(new_message)
    return restored


def _resolve_node_payload_list(chat_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Ports restore_chat's own 3-level fallback: current shape
    (`chat_data["nodes"]`), legacy shape (`chat_data["items"]`), or a
    double-nested legacy shape (`chat_data["data"]["nodes"/"items"]`) -
    tolerating every shape a real saved chat could actually be in, not just
    the current one. Always returns a list (empty if nothing resolves)."""
    for key in ("nodes", "items"):
        candidate = chat_data.get(key)
        if isinstance(candidate, list):
            return candidate
    nested = chat_data.get("data")
    if isinstance(nested, dict):
        for key in ("nodes", "items"):
            candidate = nested.get(key)
            if isinstance(candidate, list):
                return candidate
    return []


def _resolve_ref(
    payload: dict[str, Any],
    id_key: str,
    index_key: str,
    nodes_by_id: dict[str, str],
    position_map: dict[int, str],
) -> str | None:
    """Ports _resolve_node_ref: ID-preferred, index-fallback. Both a missing
    id AND a missing/unresolved index legitimately return None (caller drops
    the reference silently, matching legacy's own tolerance for a
    partially-resolvable payload)."""
    ref_id = payload.get(id_key)
    # REVIEW-FIX: ref_id comes straight from untrusted payload JSON and can
    # legitimately be a list/dict (valid JSON, wrong shape) in a hand-edited
    # or legacy save file - `x in dict`/`dict[x]` raise TypeError for an
    # unhashable key, which would abort the ENTIRE chat load instead of just
    # dropping this one reference. nodes_by_id is itself always populated
    # with str(payload_id) keys (see the node-restore loop above), so
    # str()-casting the lookup here is both crash-safe (str() is always
    # hashable) and consistent with every other nodes_by_id lookup in this
    # module (e.g. final_deliverable_node_id's identical str(...) guard).
    if ref_id and str(ref_id) in nodes_by_id:
        return nodes_by_id[str(ref_id)]
    ref_index = payload.get(index_key)
    if isinstance(ref_index, int) and ref_index in position_map:
        return position_map[ref_index]
    return None


def _finite_float(value: Any, default: float = 0.0) -> float:
    """SECURITY-FIX: float() accepts the non-standard JSON literals NaN,
    Infinity and -Infinity (json.loads parses them by default), and a
    saved chat row or imported archive is hostile-data-on-disk. A
    non-finite coordinate/size/zoom restored into the live SceneDocument
    then rides scene_payload() into starlette's send_json (allow_nan=True),
    which emits literal `NaN`/`Infinity` tokens - invalid JSON the SPA's
    JSON.parse rejects, so it silently DROPS every scene frame from then
    on: the canvas freezes for the whole session (the "bricks the scene
    channel" DoS). Coercing any non-finite value to a safe default here
    lets the chat still load, just with the poisoned number replaced,
    instead of either crashing or wedging the wire."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _non_negative_int(value: Any, default: int = 0) -> int:
    """_finite_float's integer sibling, and for the same reason: a saved
    chat row is hostile-data-on-disk, so a bare `int(value)` on anything
    read out of one is a crash waiting for a corrupt row.

    It matters more here than the raw exception suggests. _restore_node
    wraps every restorer in `except Exception: return None, None`, so a
    restorer that raises does not surface an error - the node is dropped
    from the canvas entirely. One non-numeric value in a saved payload
    used to take the whole node with it.

    `or 0` is not a substitute: it guards None and "" but passes "n/a"
    straight into int(), which is exactly the shape that raises."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _positive_int(value: Any, default: int) -> int:
    """_non_negative_int's sibling for BUDGET CAPS, where zero is not a value.

    A counter may legitimately be 0; a cap may not. `max_steps=0`,
    `max_tokens=0` or `max_wall_seconds=0` restores a plan that
    builder._spend_breach rejects on its first tick - the plan is on the
    canvas and can never run again.

    _non_negative_int is the wrong helper for these and was used for them
    anyway. It only falls back when `int()` RAISES, so every numeric route to
    zero got through it:

        max_steps=-5     -> 0     max_steps='0'   -> 0
        max_steps='-5'   -> 0     max_steps=0.5   -> 0

    and the outer `or default` at the call site only catches Python-falsy
    values, so the string "0" and "-5" sail past that too. Anything that does
    not resolve to a usable positive cap falls back to the documented
    default here."""
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if parsed > 0 else default


def _position(payload: dict[str, Any]) -> tuple[float, float]:
    position = payload.get("position")
    if isinstance(position, dict):
        return _finite_float(position.get("x", 0.0)), _finite_float(position.get("y", 0.0))
    return 0.0, 0.0


# -- per-kind node restoration ------------------------------------------------
# Each function takes ONE payload dict (already known to be `node_type`-
# appropriate) and returns a plain SceneNode with every field this backend
# can represent set - NO id (register_restored_node assigns a fresh one).
# Parent resolution/skip-if-missing/connect is handled uniformly by
# _restore_node below, NOT by these functions - clean separation between
# "build this node's own fields" and "does it have a valid parent".

def _valid_reply_fingerprint(value: Any) -> str | None:
    """Reject malformed saved proofs without inventing legacy staleness."""
    if (isinstance(value, str) and len(value) == 67 and value.startswith(("v1:", "v2:"))
            and all(ch in "0123456789abcdef" for ch in value[3:])):
        return value
    return None


def _valid_artifacts(raw) -> list[dict[str, str]] | None:
    """Saved version artifacts, or None if absent or malformed."""
    if not isinstance(raw, list) or len(raw) > 64:
        return None
    artifacts = []
    for item in raw:
        if not isinstance(item, dict) or item.get("type") not in ("code", "thinking"):
            return None
        if not isinstance(item.get("content"), str):
            return None
        entry = {"type": item["type"], "content": item["content"]}
        if item["type"] == "code":
            if not isinstance(item.get("language", ""), str):
                return None
            entry["language"] = item.get("language", "")
        artifacts.append(entry)
    return artifacts


def _migrate_chat_versions(
    payload: dict[str, Any], current_content: str,
) -> tuple[list[ChatVersion], int]:
    """Saved-graph v1 -> v2 migration for chat nodes.

    A v1/legacy node had one raw_content/provenance pair and no version
    history. Wrap exactly that selected answer in one version. Historical
    creation time is unknown (empty string), not fabricated at load time.
    Modern saves are parsed defensively and bounded even if hand-edited.
    """
    raw = payload.get("versions")
    if not isinstance(raw, list) or not raw:
        # Legacy graph: preserve its existing selected answer and metadata.
        return [ChatVersion(
            content=current_content,
            provider_name=payload.get("provider") if isinstance(payload.get("provider"), str) else None,
            model_name=payload.get("model") if isinstance(payload.get("model"), str) else None,
            model_reason=payload.get("model_reason") if isinstance(payload.get("model_reason"), str) else None,
            created_at=str(payload.get("created_at") or "") if isinstance(payload.get("created_at"), str) else "",
            incomplete=bool(payload.get("response_incomplete", False)),
            input_tokens=payload.get("prompt_tokens"),
            output_tokens=payload.get("completion_tokens"),
            cost_usd=payload.get("estimated_cost_usd"),
            calls=[dict(call) for call in (payload.get("tool_invocations") or [])
                   if isinstance(call, dict)],
            history_fingerprint=_valid_reply_fingerprint(payload.get("reply_history_fingerprint")),
            knowledge_enabled=(payload.get("reply_knowledge_enabled")
                                     if isinstance(payload.get("reply_knowledge_enabled"), bool) else None),
        )], 0

    saved_index = payload.get("version_index")
    if type(saved_index) is not int or not 0 <= saved_index < len(raw):
        saved_index = len(raw) - 1
    start = max(0, len(raw) - MAX_CHAT_VERSIONS)
    if saved_index < start:
        # The selected alternative is older than the newest 20. Keep it
        # instead of silently projecting raw_content onto the wrong version.
        kept = [raw[saved_index], *raw[-(MAX_CHAT_VERSIONS - 1):]]
        selected_index = 0
    else:
        kept = raw[start:]
        selected_index = saved_index - start
    if not all(isinstance(row, dict) and isinstance(row.get("content"), str) for row in kept):
        # A broken versions field must never erase the older raw_content.
        return _migrate_chat_versions({k: v for k, v in payload.items() if k != "versions"}, current_content)

    versions = [
        ChatVersion(
            content=row["content"],
            provider_name=row.get("provider") if isinstance(row.get("provider"), str) else None,
            model_name=row.get("model") if isinstance(row.get("model"), str) else None,
            model_reason=row.get("model_reason") if isinstance(row.get("model_reason"), str) else None,
            created_at=row.get("created_at") if isinstance(row.get("created_at"), str) else "",
            incomplete=bool(row.get("incomplete", False)),
            input_tokens=row.get("prompt_tokens"),
            output_tokens=row.get("completion_tokens"),
            cost_usd=row.get("estimated_cost_usd"),
            calls=[dict(call) for call in row.get("tool_invocations", [])
                   if isinstance(call, dict)] if isinstance(row.get("tool_invocations", []), list) else [],
            parts=_content_codec.process_content_for_deserialization(row["parts"])
                  if isinstance(row.get("parts"), list) else None,
            history_fingerprint=_valid_reply_fingerprint(row.get("reply_history_fingerprint")),
            knowledge_enabled=(row.get("reply_knowledge_enabled")
                                     if isinstance(row.get("reply_knowledge_enabled"), bool) else None),
            model_content=row["model_content"] if isinstance(row.get("model_content"), str) else None,
            artifacts=_valid_artifacts(row.get("artifacts")),
        )
        for row in kept
    ]
    return versions, selected_index


def _restore_chat_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    raw_content = payload.get("raw_content", payload.get("text", ""))
    content_parts: list[dict[str, Any]] | None = None
    content_text = ""
    if isinstance(raw_content, list):
        content_parts = _content_codec.process_content_for_deserialization(raw_content)
        content_text = _flatten_multimodal_text(content_parts)
    else:
        content_text = str(raw_content or "")
    versions, version_index = _migrate_chat_versions(payload, content_text)
    selected = versions[version_index]
    # Compatibility with saves that have a top-level proof but no per-version
    # proof, including saves written before the two features were combined.
    if selected.history_fingerprint is None:
        selected.history_fingerprint = _valid_reply_fingerprint(
            payload.get("reply_history_fingerprint"),
        )
        if isinstance(payload.get("reply_knowledge_enabled"), bool):
            selected.knowledge_enabled = payload["reply_knowledge_enabled"]
    # raw_content is the live projection in both save formats. Honor it even
    # if a legacy import has updated it but retained an older versions array.
    if "raw_content" in payload or "text" in payload:
        if selected.content != content_text:
            # An edited live mirror no longer matches the saved answer.
            selected.model_content = None
        selected.content = content_text
        # When the legacy live mirror exists, it remains authoritative for
        # media too. Without it, retain the selected version's saved parts.
        selected.parts = content_parts
    return SceneNode(
        id="", x=x, y=y, title="Chat", kind="chat",
        content=selected.content,
        is_collapsed=bool(payload.get("is_collapsed", False)),
        history=_restore_history(payload.get("conversation_history")),
        # ADR-002 Workstream 1 ("Branch status and lifecycle") - confirmed,
        # pre-existing gap fixed inline: provider/model/is_branch_synthesis/
        # synthesis_instructions (Synthesize Branches) already synced live
        # to the frontend via scene_payload() but were silently dropped on
        # load (session_save.py's own docstring at the matching fix has the
        # full story). item_ids (also part of a synthesis node's real
        # shape) is deliberately NOT set here - it references OTHER nodes
        # by their original id, which isn't resolvable until every node has
        # a new id; see _restore_branch_provenance_item_ids's own second-
        # pass restoration below. branch_status is this same pass's own
        # new field; an unrecognized/future value downgrades to "active"
        # rather than crashing the load, the same defensive posture this
        # function already uses for every other field.
        state=ChatState(
            content_parts=selected.parts,
            # Legacy's own restore-time default is True (data.get("is_user",
            # True)) - deliberately NOT False, unlike every other bool field
            # on this dataclass. Getting this backwards would silently
            # relabel every AI response in an old save as if the user had
            # typed it.
            is_user=bool(payload.get("is_user", True)),
            versions=versions,
            version_index=version_index,
            model_content=selected.model_content,
            artifacts=selected.artifacts,
            chat_scroll_value=_finite_float(payload.get("scroll_value", 0.0) or 0.0),
            provider=selected.provider_name,
            model=selected.model_name,
            model_reason=selected.model_reason,
            is_branch_synthesis=bool(payload.get("is_branch_synthesis", False)),
            synthesis_instructions=str(payload.get("synthesis_instructions", "") or ""),
            branch_status=(
                str(payload.get("branch_status"))
                if payload.get("branch_status") in SceneDocument.BRANCH_STATUS_VALUES
                else "active"
            ),
            # ADR-006 stage 6.4: absent in every pre-6.4 save -> False,
            # matching the dataclass default.
            response_incomplete=selected.incomplete,
            # ADR-006 stage 6.8: absent in every pre-6.8 save -> None,
            # matching the dataclass default ("not reported").
            prompt_tokens=selected.input_tokens,
            completion_tokens=selected.output_tokens,
            # ADR-016 stage 16.2: absent in every pre-16.2 save -> None,
            # matching the dataclass default.
            estimated_cost_usd=selected.cost_usd,
            # ADR-007 stage 7.4: absent in every pre-7.4 save -> [], matching
            # the dataclass default. Each item is validated only loosely
            # (dict(...) below tolerates hand-edited/legacy entries missing a
            # key - scene_payload()'s own .get()-based wire projection is
            # what actually protects the frontend from a malformed one).
            tool_invocations=[dict(call) for call in selected.calls],
            # Saved metadata is untrusted even when all fields are strings.
            # Attach only after edges and source receipts have been restored.
            science_reference=None,
            # ADR-018 stage 18.3: absent in every pre-18.3 save -> "",
            # matching the dataclass default ("no pin").
            override_provider=str(payload.get("override_provider", "") or ""),
            override_model_id=str(payload.get("override_model_id", "") or ""),
            # Older saves have no override; reject malformed values instead
            # of coercing e.g. a string "false" to True.
            use_knowledge=(
                payload.get("use_knowledge") if isinstance(payload.get("use_knowledge"), bool) else None
            ),
            # No data in a pre-feature save may fabricate a fingerprint.
            # Malformed/tampered proofs also degrade to unknown rather than
            # incorrectly labeling a legacy response as out of date.
            reply_history_fingerprint=selected.history_fingerprint,
            reply_knowledge_enabled=selected.knowledge_enabled,
        ),
    )


def _restore_code_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="Code", kind="code",
        state=CodeState(
            code=str(payload.get("code", "")),
            language=str(payload.get("language", "")),
        ),
    )


def _restore_document_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title=str(payload.get("title", "") or "Document"), kind="document",
        content=str(payload.get("content", "")),
        state=DocumentState(
            attachment_kind=str(payload.get("attachment_kind", "document")),
            file_path=str(payload.get("file_path", "")),
            mime_type=str(payload.get("mime_type", "")),
            duration_seconds=payload.get("duration_seconds"),
            byte_size=payload.get("byte_size"),
            preview_label=str(payload.get("preview_label", "") or ""),
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
        is_docked=bool(payload.get("is_docked", False)),
    )


def _restore_image_payload(payload: dict[str, Any], document: SceneDocument) -> SceneNode:
    """Unlike every other kind, an image node's bytes live in
    document.image_assets (R3.21's existing pattern), addressed by an opaque
    image_asset_id - not a field the payload has a 1:1 name for (legacy
    stores raw base64 `image_bytes` directly on the node payload). Decode
    once here and mint a fresh asset id, mirroring add_image_node's own
    asset-registration shape."""
    import uuid as _uuid

    x, y = _position(payload)
    node = with_state(
        SceneNode(id="", x=x, y=y, title="Image", kind="image", state=ImageState()),
        ImageState,
    )
    asset_store = _ACTIVE_ASSET_STORE.get()

    # ADR-009 stage 9.5: READ BOTH SHAPES. A chat saved with an asset store
    # in play carries only `asset_ref`; every chat saved before that (and
    # any saved without a store) still carries inline base64 `image_bytes`.
    # Both are read here so no stored row ever has to be rewritten - which
    # is what lets the externalization roll out without a destructive
    # migration over real user data.
    image_bytes = b""
    # Both inline images and external references contribute the MIME type
    # to reviewed evidence. Older inline payloads implicitly used PNG.
    mime_type = str(payload.get("mime_type") or "image/png")
    asset_ref = payload.get("asset_ref")
    if asset_store is not None and isinstance(asset_ref, str) and asset_ref:
        stored = asset_store.get(asset_ref)
        if stored is not None:
            image_bytes = stored
        else:
            # A ref the store has never seen degrades to "this image does not
            # render", never to "this chat will not load" - the conversation is
            # worth far more than one of its pictures. But the ref itself is
            # REMEMBERED (see ImageState.unresolved_asset_ref): the read may
            # have failed transiently while the asset file is still perfectly
            # present, and dropping the ref here is what used to let the very
            # next save overwrite it with an empty inline payload and lose the
            # picture for good.
            node.state.unresolved_asset_ref = asset_ref
            node.state.unresolved_asset_mime_type = mime_type

    if not image_bytes:
        raw_b64 = payload.get("image_bytes")
        if isinstance(raw_b64, str) and raw_b64:
            try:
                image_bytes = _content_codec.decode_image_bytes(raw_b64)
            except Exception:
                image_bytes = b""

    if image_bytes:
        asset_id = f"img{_uuid.uuid4().hex}"
        document.image_assets[asset_id] = (image_bytes, mime_type)
        node.state.image_asset_id = asset_id
    node.content = str(payload.get("prompt", ""))
    return node


def _restore_thinking_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="Thinking", kind="thinking",
        content=str(payload.get("thinking_text", "")),
        is_docked=bool(payload.get("is_docked", False)),
    )


def _restore_conversation_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="Conversation", kind="conversation",
        history=_restore_history(payload.get("conversation_history")),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_html_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="HTML", kind="html",
        content=str(payload.get("html_content", "")),
        state=HtmlState(html_splitter_state=payload.get("splitter_state")),
        history=_restore_history(payload.get("conversation_history")),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_web_payload(payload: dict[str, Any]) -> SceneNode:
    # R6.4 translation: legacy node_type "web" -> backend kind
    # "web_research" (confirmed distinct strings, not a typo).
    x, y = _position(payload)
    node = with_state(
        SceneNode(
            id="", x=x, y=y, title="Web Research", kind="web_research",
            content=str(payload.get("query", "")),
            history=_restore_history(payload.get("conversation_history")),
            is_collapsed=bool(payload.get("is_collapsed", False)),
            state=WebResearchState(
                # ADR-021 stage 21.5: absent in every pre-21.5 row, which is
                # exactly the False default Web Research has always behaved as.
                research_retain_to_knowledge=bool(payload.get("retain_to_knowledge", False)),
            ),
        ),
        WebResearchState,
    )
    # A failed refresh retains the prior answer. Never infer success from
    # that answer after a reload. Restore a local banner, not raw diagnostics.
    outcome = payload.get("incomplete_run")
    if outcome in ("failed", "cancelled", "interrupted"):
        node.state.research_stage = "failed" if outcome == "failed" else "cancelled"
        detail = "failed" if outcome == "failed" else f"was {outcome}"
        node.state.research_error = f"The last research run {detail}. Run it again to refresh the result."
    research_result = payload.get("research_result")
    if isinstance(research_result, dict) and research_result:
        node.state.research_result = _snake_to_camel_deep(research_result)
    else:
        summary = payload.get("summary")
        sources = payload.get("sources")
        if isinstance(summary, str) and summary:
            # Mirrors WebNode.restore_research_result's own else-branch
            # (`elif summary: node.set_result(summary, sources)`) - an
            # older-shape session predating the research_result field
            # entirely. Synthesized as a minimal, best-effort
            # ResearchResult-shaped dict from the flat summary/sources pair
            # that IS present.
            node.state.research_result = _snake_to_camel_deep({
                "request_id": "legacy",
                "original_query": payload.get("query", ""),
                "effective_query": payload.get("query", ""),
                "answer_markdown": summary,
                "sources": sources if isinstance(sources, list) else [],
                "citations": [],
                "warnings": payload.get("warnings") if isinstance(payload.get("warnings"), list) else [],
                "provider_snapshot": {},
            })
    return node


class _ArtifactProposal(TypedDict, total=False):
    artifact_proposal_id: str
    artifact_proposal_content: str
    artifact_proposal_base_sha256: str
    artifact_proposal_summary: str


def _artifact_proposal_from_payload(payload: dict[str, Any]) -> _ArtifactProposal:
    """Load only a bounded, structurally valid, pending review candidate."""
    proposal_id = payload.get("proposal_id")
    content = payload.get("proposal_content")
    base = payload.get("proposal_base_sha256")
    summary = payload.get("proposal_summary", "")
    if not (
        isinstance(proposal_id, str) and re.fullmatch(r"[0-9a-f]{32}", proposal_id)
        and isinstance(content, str) and len(content) <= ARTIFACT_MAX_CHARS
        and isinstance(base, str) and re.fullmatch(r"[0-9a-f]{64}", base)
    ):
        return {}
    return {
        "artifact_proposal_id": proposal_id,
        "artifact_proposal_content": content,
        "artifact_proposal_base_sha256": base,
        "artifact_proposal_summary": summary[:500] if isinstance(summary, str) else "",
    }


def _restore_artifact_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="Artifact", kind="artifact",
        # R6.4 judgment call: legacy's "instruction" field has no dedicated
        # backend destination distinct from the generic `content` field,
        # which every other kind already reuses for "the node's primary
        # editable text" - reused the same way here, not left to drop.
        content=str(payload.get("instruction", "")),
        state=ArtifactState(
            artifact_content=str(payload.get("content", "")),
            # Legacy saves have no proposal fields. Reject malformed or
            # oversized externally supplied snapshots rather than allowing
            # an imported chat to inject unbounded proposal data onto wire.
            **_artifact_proposal_from_payload(payload),
        ),
        history=_restore_history(payload.get("conversation_history")),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _build_simple_proposal_markdown(pending_changes: list) -> str:
    if not pending_changes:
        return ""
    lines = ["**Proposed changes:**", ""]
    for change in pending_changes:
        if isinstance(change, dict):
            path = change.get("path") or change.get("file_path") or "unknown file"
        else:
            path = str(change)
        lines.append(f"- `{path}`")
    return "\n".join(lines)


def _restore_gitlink_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    repo_state = payload.get("repo_state")
    repo_state = repo_state if isinstance(repo_state, dict) else {}
    proposal_data = payload.get("proposal_data")
    proposal_data = proposal_data if isinstance(proposal_data, dict) else {}
    pending_changes = proposal_data.get("files")
    pending_changes = pending_changes if isinstance(pending_changes, list) else []
    context_stats = payload.get("context_stats")
    context_stats = context_stats if isinstance(context_stats, dict) else {}

    return SceneNode(
        id="", x=x, y=y, title="Gitlink", kind="gitlink",
        state=GitlinkState(
            gitlink_task_prompt=str(payload.get("task_prompt", "")),
            gitlink_repo=str(repo_state.get("repo", "")),
            gitlink_branch=str(repo_state.get("branch", "")),
            gitlink_scope_mode=str(repo_state.get("scope_mode", "selected")),
            gitlink_local_root=str(repo_state.get("local_root", "")),
            gitlink_imported_root=str(repo_state.get("imported_root", "")),
            gitlink_repo_file_paths=list(payload.get("repo_file_paths") or []),
            gitlink_selected_paths=list(payload.get("selected_paths") or []),
            gitlink_context_xml=str(payload.get("context_xml", "")),
            gitlink_context_stats={str(k): str(v) for k, v in context_stats.items()},
            gitlink_pending_changes=pending_changes,
            # Derived, not persisted - see this module's own docstring for
            # why the exact legacy rendering can't be recovered, and why a
            # simple honest summary is the documented substitute.
            gitlink_proposal_markdown=_build_simple_proposal_markdown(pending_changes),
            gitlink_preview_text=str(payload.get("preview_text", "")),
            # Never persisted in legacy either - always reset on restore
            # there too, matching backend's own complete_gitlink_run
            # contract.
            gitlink_change_fingerprint=None,
            gitlink_change_local_root=None,
            gitlink_change_state="previewed" if pending_changes else "draft",
        ),
        history=_restore_history(payload.get("conversation_history")),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


# The caps CodeReviewOps enforces on every write it owns
# (backend/domain/nodes_code_review.py). Restated here rather than imported
# because that module states them as literals too - the pair is pinned by
# test_review_lens_backend.py so they cannot drift apart silently.
_CODE_REVIEW_MAX_FILES = 100
_CODE_REVIEW_MAX_WALKTHROUGH = 8
_CODE_REVIEW_MAX_FINDINGS = 12
_CODE_REVIEW_MAX_ERRORS = 10
_CODE_REVIEW_MAX_QA = 20


def _restore_code_review_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    pr_state = payload.get("pr_state")
    pr_state = pr_state if isinstance(pr_state, dict) else {}
    review = payload.get("review")
    review = review if isinstance(review, dict) else {}

    def _dict_list(value, limit=None):
        # `limit` mirrors the caps complete_code_review_run/
        # append_code_review_qa enforce on every OTHER write to these
        # fields. Restore had none, so a save file (hand-edited, or written
        # by a future build with different caps) could put an unbounded
        # walkthrough/findings/errors/qa list straight into node state and
        # from there onto every scene republish - the one entry point that
        # bypassed the bound the domain layer claims to guarantee.
        # Non-dict entries are dropped for the same reason the domain drops
        # them.
        if not isinstance(value, list):
            return []
        rows = [dict(item) for item in value if isinstance(item, dict)]
        return rows[:limit] if limit is not None else rows

    scores = review.get("scores")
    scores = {str(k): _non_negative_int(v) for k, v in scores.items()} if isinstance(scores, dict) else {}
    pr_number = _non_negative_int(pr_state.get("number"))
    dismissed = review.get("dismissed_ids")
    dismissed_ids = (
        [str(item) for item in dismissed if str(item)] if isinstance(dismissed, list) else []
    )

    return SceneNode(
        id="", x=x, y=y, title="Review Lens", kind="code_review",
        state=CodeReviewState(
            code_review_pr_url=str(payload.get("pr_url", "")),
            code_review_repo=str(pr_state.get("repo", "")),
            code_review_pr_number=pr_number,
            code_review_pr_title=str(pr_state.get("title", "")),
            code_review_pr_state=str(pr_state.get("state", "")),
            code_review_pr_html_url=str(pr_state.get("html_url", "")),
            code_review_base_ref=str(pr_state.get("base_ref", "")),
            code_review_head_ref=str(pr_state.get("head_ref", "")),
            code_review_additions=_non_negative_int(payload.get("additions")),
            code_review_deletions=_non_negative_int(payload.get("deletions")),
            code_review_changed_files=_non_negative_int(payload.get("changed_files")),
            code_review_files=_dict_list(payload.get("files"), _CODE_REVIEW_MAX_FILES),
            code_review_files_truncated=bool(payload.get("files_truncated", False)),
            code_review_diff_text=str(payload.get("diff_text", "")),
            code_review_diff_truncated=bool(payload.get("diff_truncated", False)),
            code_review_diff_chars=_non_negative_int(payload.get("diff_chars")),
            code_review_diff_version=_non_negative_int(payload.get("diff_version")),
            code_review_walkthrough=_dict_list(review.get("walkthrough"), _CODE_REVIEW_MAX_WALKTHROUGH),
            code_review_findings=_dict_list(review.get("findings"), _CODE_REVIEW_MAX_FINDINGS),
            code_review_errors=_dict_list(review.get("errors"), _CODE_REVIEW_MAX_ERRORS),
            code_review_dismissed_ids=dismissed_ids,
            code_review_title=str(review.get("title", "")),
            code_review_overview=str(review.get("overview", "")),
            code_review_confidence=str(review.get("confidence", "")),
            code_review_scores=scores,
            code_review_quality_score=_non_negative_int(review.get("quality_score")),
            code_review_verdict=str(review.get("verdict", "none") or "none"),
            code_review_risk=str(review.get("risk", "")),
            code_review_quality_summary=str(review.get("quality_summary", "")),
            # Tail, not head: append_code_review_qa keeps the MOST RECENT
            # entries, so restoring the first 20 of a longer list would
            # silently reverse which turns survive a reload.
            code_review_qa=_dict_list(payload.get("qa"))[-_CODE_REVIEW_MAX_QA:],
            # A persisted review is static data (findings/scorecard), never
            # a live run handle - restoring the recorded state verbatim is
            # safe, unlike run-handle-bearing kinds that must normalize to
            # "interrupted".
            code_review_state=str(payload.get("review_state", "draft") or "draft"),
            code_review_error=str(payload.get("error", "")),
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _migrate_legacy_pycoder_payload(payload: dict[str, Any]) -> SceneNode:
    """PLAN-2026-08-24 H5: Py-Coder is retired - a saved "pycoder" payload
    (this backend's own R5.4 shape, or the truly-legacy Qt app's) can no
    longer restore as a PycoderState node at all, since nothing can create,
    run, or render one any more. Converting it into an ordinary "chat" node
    (this app's most universally-supported, forever-safe fallback) would
    silently throw away the one thing a saved pycoder node actually carries
    - its prompt/code and, if it ever ran, its output/analysis.

    Instead it becomes a harness node, seeded as a single completed
    exchange: the old prompt (ai_driven) or hand-typed code (manual) as the
    goal, the old analysis/output as the reply, landed at a terminal status
    so nothing renders a stale spinner. This is DELIBERATELY a static
    snapshot, not a resumed conversation: unlike every other restorer in
    this file, seeding a harness node's REAL history would mean writing
    into its workspace transcript.jsonl (backend/harness/transcript.py) -
    a filesystem side effect no other restore function has or should
    need. A user who sends a follow-up message here starts a genuine new
    transcript from scratch, same as any other fresh harness node; the
    migrated goal/reply are what they see until then."""
    x, y = _position(payload)
    prompt = str(payload.get("prompt", "") or "")
    code = str(payload.get("code", "") or "")
    analysis = str(payload.get("analysis", "") or "")
    output = str(payload.get("output", "") or "")
    if prompt:
        goal = prompt
    elif code:
        goal = f"(Migrated from a Py-Coder node in manual mode.)\n\nCode:\n{code}"
    else:
        goal = ""
    reply = analysis or output
    status = "done" if reply else "idle"
    return SceneNode(
        id="", x=x, y=y,
        title=f"Agent: {goal[:40]}" if goal else "Agent",
        kind="harness",
        content=goal,
        state=HarnessState(
            harness_goal=goal,
            harness_reply=reply,
            harness_status=status,
            harness_status_detail="Migrated from a retired Py-Coder node.",
            harness_workspace_id=uuid.uuid4().hex[:12],
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_code_sandbox_payload(payload: dict[str, Any]) -> SceneNode:
    x, y = _position(payload)
    return SceneNode(
        id="", x=x, y=y, title="Virtual Environment Runner", kind="code_sandbox",
        state=CodeSandboxState(
            code_sandbox_requirements=str(payload.get("requirements", "")),
            code_sandbox_prompt=str(payload.get("prompt", "")),
            code_sandbox_code=str(payload.get("code", "")),
            code_sandbox_output=str(payload.get("output", "")),
            code_sandbox_analysis=str(payload.get("analysis", "")),
            code_sandbox_error=("The last run did not complete. Run the script again to refresh the result."
                                if payload.get("incomplete_run") is True else ""),
            # ADR-005 stage 5.3 (review-fix): self-healing - a blank/missing
            # sandbox_id used to fall back to "" (routing to the shared
            # "default" bucket); minting a fresh id here instead means two
            # nodes can no longer collide on load, even from a malformed
            # payload.
            code_sandbox_sandbox_id=str(payload.get("sandbox_id") or uuid.uuid4().hex[:12]),
        ),
        history=_restore_history(payload.get("conversation_history")),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


_BUILDER_TERMINAL_STATUSES = ("done", "failed", "stopped", "interrupted")


def _restore_plan_payload(payload: dict[str, Any]) -> SceneNode:
    """ADR-008 stage 8.3. The one load-time normalization: a NON-terminal
    builder_status ("running"/"awaiting_approval"/...) describes a
    RunHandle that cannot survive a restart - restoring it verbatim would
    render a spinner/approval panel no run backs. It lands as
    "interrupted": terminal, honest, and resumable (the plan node is the
    resume point - PlanState's own docstring)."""
    x, y = _position(payload)
    goal = str(payload.get("goal", ""))
    raw_status = str(payload.get("builder_status", "draft") or "draft")
    status = raw_status if raw_status in _BUILDER_TERMINAL_STATUSES + ("draft",) else "interrupted"
    steps: list[dict[str, Any]] = []
    for raw in payload.get("steps") or []:
        if isinstance(raw, dict) and raw.get("title"):
            steps.append({
                "id": str(raw.get("id", f"s{len(steps) + 1}")),
                "title": str(raw.get("title", "")),
                # A step caught mid-flight ("running") is normalized the
                # same way the whole build is - it did not finish.
                "status": (
                    str(raw.get("status", "pending"))
                    if str(raw.get("status", "pending")) != "running" else "failed"
                ),
                "detail": str(raw.get("detail", "")),
            })
    mode = str(payload.get("builder_mode", "copilot") or "copilot")
    activity = []
    for raw in payload.get("activity") or []:
        if isinstance(raw, dict) and raw.get("tool"):
            # review-fix: elapsedMs is untrusted input from a saved file
            # (hand-edited, or written by an older/different format) - a
            # non-numeric value must degrade to 0, the same tolerance every
            # other field on this row already gets via str(), not crash the
            # whole session load the way a bare int() would.
            try:
                elapsed_ms = int(raw.get("elapsedMs", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                elapsed_ms = 0
            activity.append({
                "tool": str(raw.get("tool", "")),
                "summary": str(raw.get("summary", "")),
                "outcome": str(raw.get("outcome", "ok")),
                "stepId": str(raw.get("stepId", "")),
                "elapsedMs": elapsed_ms,
            })
    return SceneNode(
        id="", x=x, y=y,
        title=f"Build: {goal[:40]}" if goal else "Build",
        kind="plan",
        content=goal,
        state=PlanState(
            plan_goal=goal,
            plan_steps=steps,
            builder_activity=activity,
            builder_status=status,
            builder_mode=mode if mode in ("copilot", "autopilot") else "copilot",
            builder_run_id=str(payload.get("builder_run_id", "")),
            builder_max_steps=_positive_int(payload.get("max_steps"), 12),
            builder_max_tokens=_positive_int(payload.get("max_tokens"), 150_000),
            builder_max_wall_seconds=_positive_int(payload.get("max_wall_seconds"), 900),
            builder_spent_steps=_non_negative_int(payload.get("spent_steps")),
            builder_spent_tokens=_non_negative_int(payload.get("spent_tokens")),
            builder_spent_wall_seconds=_non_negative_int(payload.get("spent_wall_seconds")),
            builder_status_detail=(
                str(payload.get("status_detail", ""))
                if raw_status == status
                else "Interrupted by an app restart - resume to continue from the plan."
            ),
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


_HARNESS_TERMINAL_STATUSES = ("done", "failed", "stopped", "interrupted")


def _restore_harness_shell_allow_rules(raw: object) -> list[str]:
    """Keep only valid v2 scoped grants. Old unscoped prefixes are unsafe."""
    from backend.harness.shell_policy import valid_shell_allow_rule

    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        if valid_shell_allow_rule(item) and item not in result:
            result.append(item)
        if len(result) >= 100:
            break
    return result


def _restore_harness_payload(payload: dict[str, Any]) -> SceneNode:
    """PLAN-2026-08-24 H1. Same load-time normalization as the plan node: a
    non-terminal harness_status describes a RunHandle that cannot survive a
    restart, so it lands as "interrupted" (a follow-up message resumes
    against the workspace transcript). A missing/blank workspace_id is
    self-healed with a fresh mint - the same code_sandbox_sandbox_id
    precedent above, closing the shared-"default"-bucket collision the
    scratch GC refuses to delete through."""
    x, y = _position(payload)
    goal = str(payload.get("goal", ""))
    from backend.harness.permission_modes import ASK, normalize_permission_mode
    from backend.harness.hooks import validated_hooks

    raw_status = str(payload.get("harness_status", "idle") or "idle")
    status = raw_status if raw_status in _HARNESS_TERMINAL_STATUSES + ("idle",) else "interrupted"
    activity = []
    for raw in payload.get("activity") or []:
        if isinstance(raw, dict) and raw.get("tool"):
            try:
                elapsed_ms = int(raw.get("elapsedMs", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                elapsed_ms = 0
            activity.append({
                "tool": str(raw.get("tool", "")),
                "summary": str(raw.get("summary", "")),
                "outcome": str(raw.get("outcome", "ok")),
                "elapsedMs": elapsed_ms,
            })

    return SceneNode(
        id="", x=x, y=y,
        title=f"Agent: {goal[:40]}" if goal else "Agent",
        kind="harness",
        content=goal,
        state=HarnessState(
            harness_goal=goal,
            harness_reply=str(payload.get("reply", "")),
            harness_status=status,
            harness_status_detail=(
                str(payload.get("status_detail", ""))
                if raw_status == status
                else "Interrupted by an app restart - send a follow-up to continue."
            ),
            harness_run_id=str(payload.get("harness_run_id", "")),
            harness_workspace_id=str(payload.get("workspace_id") or uuid.uuid4().hex[:12]),
            harness_workspace_path=str(payload.get("workspace_path", "")),
            harness_shell=normalize_shell(payload.get("shell", "auto")),
            # Saved and imported session JSON is untrusted data, not
            # authorization. A reopened Agent starts with no active grants.
            harness_shell_allow_rules=[],
            harness_hooks=validated_hooks(payload.get("hooks", [])),
            harness_execution_profile=normalize_execution_profile(payload.get("execution_profile", "host")),
            harness_permission_mode=ASK,
            harness_task_permission_mode=normalize_permission_mode(payload.get("task_permission_mode", "ask")),
            harness_network_always=False,
            harness_activity=activity,
            harness_max_turns=_positive_int(payload.get("max_turns"), 16),
            harness_spent_turns=_non_negative_int(payload.get("spent_turns")),
            harness_spent_tokens=_non_negative_int(payload.get("spent_tokens")),
            harness_context_tokens=_non_negative_int(payload.get("context_tokens")),
            harness_max_context_tokens=_positive_int(payload.get("max_context_tokens"), 48_000),
            harness_compactions=_non_negative_int(payload.get("compactions")),
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_plugin_payload(
    payload: dict[str, Any],
    kind_spec: "NodeKindSpec | None",
    settings_manager: "SettingsManager | None" = None,
) -> SceneNode:
    """Restore live state, or inert JSON for a manifest-declared passive kind."""
    x, y = _position(payload)
    kind = str(payload.get("node_type", "") or "")
    title = str(payload.get("title", "") or kind)
    content = str(payload.get("content", "") or "")
    state: NodeState | None = None
    plugin_state = payload.get("plugin_state")
    externalize = kind_spec is None or kind_spec.externalize_state
    descriptor = payload.get("plugin_state_asset")
    if externalize and "plugin_state_asset" in payload:
        ref = descriptor.get("asset_ref") if isinstance(descriptor, dict) else None
        if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{64}", ref):
            state = PersistedPluginState(data={"plugin_state_asset": descriptor}, invalid_asset_descriptor=True)
            plugin_state = None
        else:
            asset_store = _ACTIVE_ASSET_STORE.get()
            raw = asset_store.get(ref, max_bytes=MAX_PLUGIN_STATE_BYTES) if asset_store is not None else None
            try:
                decoded = json.loads(raw) if raw is not None else None
            except (ValueError, RecursionError):
                decoded = None
            if isinstance(decoded, dict):
                plugin_state = decoded
            else:
                # Preserve even a temporarily unreadable or corrupt ref. A
                # later load from a repaired store recovers the original state.
                state = PersistedPluginState(unresolved_asset_ref=ref)
                plugin_state = None
    if isinstance(plugin_state, dict):
        if kind_spec is None:
            state = PluginStateSnapshot.from_data(plugin_state)
        elif externalize:
            state = PersistedPluginState(data=plugin_state)
        if (kind_spec is not None and kind_spec.deserialize is not None
                and (settings_manager is None or settings_manager.get_plugin_grants().get(kind_spec.plugin_id, False))):
            try:
                restored = kind_spec.deserialize(plugin_state)
                if restored is not None:
                    state = restored
            except Exception:
                logger.warning("plugin node %s: deserialize hook raised", kind, exc_info=True)
    return SceneNode(
        id="", x=x, y=y, title=title, kind=kind, content=content, state=state,
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_fal_media_payload(payload: dict[str, Any]) -> SceneNode:
    """Restore in-flight queue IDs so progress resumes after an app restart.
    A run still at `submitting` has no confirmed ID, so never retry
    automatically: the Fal server might have received and charged the job.
    """
    import json
    from backend.fal_media_domain import fresh_media, MAX_HISTORY
    x, y = _position(payload)
    media = fresh_media()
    raw = payload.get("media", {})
    if isinstance(raw, dict):
        media.update({key: value for key, value in raw.items() if key in media})
    media["quote"] = None
    if not isinstance(media.get("history"), list):
        media["history"] = []
    media["history"] = media["history"][:MAX_HISTORY]
    if media.get("status") == "submitting":
        media["status"] = "unconfirmed"
        media["error"] = (
            "Submission interrupted before a request ID was received. "
            "Fal may still have charged this job. Check your Fal dashboard "
            "and acknowledge the outcome before trying again."
        )
    return SceneNode(
        id="", x=x, y=y,
        title=str(payload.get("title") or "Fal Media Studio")[:120],
        kind="fal_media", state=FalMediaState(
            media_json=json.dumps(media, ensure_ascii=False, default=str),
        ),
        is_collapsed=bool(payload.get("is_collapsed", False)),
    )


def _restore_model_payload(payload: dict[str, Any]) -> SceneNode:
    """Restore the Model card as data; source IDs are remapped in a second pass."""
    x, y = _position(payload)
    raw = payload.get("input")
    raw = raw if isinstance(raw, dict) else {}
    # Reject unknown versions/identifiers without losing the card's last
    # committed output. An invalid import must never become executable.
    raw_source, raw_provider, raw_model, raw_id = (
        raw.get("source"), raw.get("provider"), raw.get("model"), raw.get("binding_id"),
    )
    source = raw_source if isinstance(raw_source, str) else ""
    provider = raw_provider if isinstance(raw_provider, str) else ""
    model = raw_model if isinstance(raw_model, str) else ""
    binding_id = raw_id if isinstance(raw_id, str) else ""
    try:
        from backend.domain.graph_model_binding import validate_local_model_identity
        if (type(raw.get("version")) is not int or raw["version"] != 1 or
                not source or not binding_id or
                re.fullmatch(r"[a-f0-9]{32}", binding_id) is None):
            raise SceneError("Invalid saved Model port.")
        validate_local_model_identity(provider, model)
    except SceneError:
        source, provider, model, binding_id = "", "Ollama", "unconfigured", ""
    last_input, last_output = raw.get("last_input_hash"), raw.get("last_output_hash")
    valid_input = (last_input if isinstance(last_input, str)
                   and re.fullmatch(r"[a-f0-9]{64}", last_input) else "")
    valid_output = (last_output if isinstance(last_output, str)
                    and re.fullmatch(r"[a-f0-9]{64}", last_output) else "")
    if not valid_input or not valid_output:
        valid_input = valid_output = ""
    return SceneNode(
        id="", x=x, y=y,
        title=str(payload.get("title") or f"Model · {model}")[:120],
        kind="model", content=str(payload.get("content") or "")[:200000],
        state=ModelState(ModelTextBinding(
            source_id=source, provider_name=provider, model_id=model,
            binding_id=binding_id, version=1,
            last_input_hash=valid_input,
            last_output_hash=valid_output,
        )), is_collapsed=bool(payload.get("is_collapsed", False)),
    )


_NODE_RESTORERS = {
    "chat": lambda payload, document: _restore_chat_payload(payload),
    "code": lambda payload, document: _restore_code_payload(payload),
    "document": lambda payload, document: _restore_document_payload(payload),
    "image": lambda payload, document: _restore_image_payload(payload, document),
    "fal_media": lambda payload, document: _restore_fal_media_payload(payload),
    "thinking": lambda payload, document: _restore_thinking_payload(payload),
    "conversation": lambda payload, document: _restore_conversation_payload(payload),
    "html": lambda payload, document: _restore_html_payload(payload),
    "web": lambda payload, document: _restore_web_payload(payload),
    "artifact": lambda payload, document: _restore_artifact_payload(payload),
    "gitlink": lambda payload, document: _restore_gitlink_payload(payload),
    "code_review": lambda payload, document: _restore_code_review_payload(payload),
    "pycoder": lambda payload, document: _migrate_legacy_pycoder_payload(payload),
    "code_sandbox": lambda payload, document: _restore_code_sandbox_payload(payload),
    "plan": lambda payload, document: _restore_plan_payload(payload),
    "harness": lambda payload, document: _restore_harness_payload(payload),
    "model": lambda payload, document: _restore_model_payload(payload),
}

# Verified directly against both serializers.py (which field each isinstance
# branch writes) and deserializers.py (which field each elif branch reads):
# "chat" needs no parent at all (absent from this map); every other kind
# requires ONE of these two positional (index-only, no id-fallback) parent
# references, and is skipped entirely - no node created - when it fails to
# resolve, exactly matching legacy's own `if parent_node:` guard.
_PARENT_CONTENT_INDEX_KINDS = {"code", "document", "image", "thinking"}
_PARENT_NODE_INDEX_KINDS = {
    "conversation", "html", "pycoder", "code_sandbox", "web", "artifact", "gitlink",
    "code_review",
}

# Kinds whose live children_indices/children_ids relationship the CURRENT
# backend model actually tracks anything for - mirrors
# graphlink_session/scene_index.py's own CHILD_LINK_NODE_TYPES (currently
# (ChatNode, ConversationNode, HtmlViewNode) post-R5-closeout, confirmed by
# direct reading). Some now-deleted kinds (pycoder/web/artifact/gitlink/
# code_sandbox) once wrote children_indices too, but there is no live class
# left to restore that relationship into, so they are correctly excluded
# here rather than silently mishandled.
_CHILD_LINK_KINDS = {"chat", "conversation", "html"}


def _restore_node(
    document: SceneDocument,
    node_type: str,
    payload: dict[str, Any],
    all_nodes_map: dict[int, str],
    plugin_registry: "PluginRegistry | None" = None,
    settings_manager: "SettingsManager | None" = None,
) -> tuple[SceneNode | None, str | None]:
    """Ports deserialize_node's own dispatch: default to "chat" for an
    untagged payload (old-old sessions predating the node_type tag), and
    silently skip - never raise - for anything unrecognized OR whose
    required parent doesn't resolve, exactly matching legacy's own graceful
    fall-through / `if parent_node:` guard. Returns (node_or_None,
    resolved_parent_new_id_or_None) - the caller connects the edge itself
    once the node is registered, since register_restored_node needs to run
    first to mint the child's own id.

    ADR-014 stage 14.2: a node_type not in _NODE_RESTORERS at all is no
    longer AUTOMATICALLY unrecognized - it now ALSO falls back to
    `plugin_registry.node_kinds`, generic against whatever discover_
    plugins() found (never a per-plugin branch here). This path returns
    parent_new_id=None unconditionally (a plugin kind is never in
    _PARENT_CONTENT_INDEX_KINDS/_PARENT_NODE_INDEX_KINDS - it has no legacy
    index-based parent field to read at all) - its parent edge is restored
    separately, generically, by _restore_flat_edges below (session_save.py
    ALWAYS writes the authoritative flat `edges` list for any file this
    project's own build produces, so this is not a gap for a plugin kind,
    which only this project's own build could ever have written in the
    first place)."""
    restorer = _NODE_RESTORERS.get(node_type or "chat")
    if restorer is None:
        if plugin_registry is not None:
            kind_spec = plugin_registry.node_kinds.get(node_type)
            plugin_id, _, local_kind = node_type.partition(".")
            manifest = plugin_registry.manifests.get(plugin_id)
            if kind_spec is not None or (manifest is not None and local_kind in manifest.passive_node_kinds):
                try:
                    plugin_node = _restore_plugin_payload(payload, kind_spec, settings_manager)
                except Exception:
                    logger.exception(
                        "session load: plugin node of kind %r failed to restore - skipping it", node_type,
                    )
                    document.unrestored_node_count += 1
                    return None, None
                return document.register_restored_node(plugin_node), None
        # A saved node whose kind nothing currently registers. It is left out
        # of the restored document (rendering an unknown kind is a frontend
        # decision this layer cannot make), but it is NOT silently forgotten:
        # the row on disk still holds it - session_save._is_plugin_kind keeps
        # writing any plugin-namespaced node back out - so fixing or
        # reinstalling the plugin and reloading brings it back. Logged
        # because, before this, a plugin that failed discovery made its
        # nodes disappear from the canvas with zero signal anywhere.
        if node_type:
            document.unrestored_node_count += 1
            logger.warning(
                "session load: no restorer registered for node kind %r - the node stays in the "
                "saved row but is not on this canvas (a plugin that failed to load?)", node_type,
            )
        return None, None

    parent_new_id: str | None = None
    if node_type in _PARENT_CONTENT_INDEX_KINDS or node_type in _PARENT_NODE_INDEX_KINDS:
        parent_key = "parent_content_node_index" if node_type in _PARENT_CONTENT_INDEX_KINDS else "parent_node_index"
        parent_index = payload.get(parent_key)
        parent_new_id = all_nodes_map.get(parent_index) if isinstance(parent_index, int) else None
        # A directly generated table report has no conversation ancestor.
        table_report = node_type == "artifact" and payload.get("table_generated") is True
        # Detached cards in new saves have explicit opt-in. Keep rejecting
        # dangling parent indexes in legacy files that lack this marker.
        if parent_new_id is None and not table_report and payload.get("restore_without_parent") is not True:
            return None, None

    try:
        node = restorer(payload, document)
    except Exception:
        # Same reasoning as the "no restorer registered" warning above, for
        # the other way a node can vanish: swallowing the exception keeps one
        # bad row from failing the whole session load, which is right - but
        # doing it silently meant a restorer bug erased the node from the
        # canvas with no trace anywhere. The row on disk is untouched, so a
        # fixed restorer brings the node back; this log is what makes that
        # diagnosable instead of a mystery.
        logger.exception(
            "session load: restorer for node kind %r raised - the node stays in the saved "
            "row but is not on this canvas", node_type,
        )
        return None, None
    return document.register_restored_node(node), parent_new_id


def _restore_children(
    node_payloads: list[dict[str, Any]],
    all_nodes_map: dict[int, str],
    nodes_by_id: dict[str, str],
    kind_by_new_id: dict[str, str],
    document: SceneDocument,
) -> None:
    """Ports deserializers.py's _restore_children: only meaningful for kinds
    in _CHILD_LINK_KINDS. children_indices/children_ids are parallel lists
    (same position in both = the same original child) - id-preferred,
    index-fallback per position. The CURRENT backend model has no explicit
    "children" field on SceneNode at all (branch structure lives entirely in
    edges) - so a restored child relationship here becomes a real
    document.connect(parent, child) edge, the same structural relationship
    the "connections" lists also establish elsewhere; this is deliberately
    idempotent (document.connect is itself idempotent for a duplicate pair),
    so restoring the same edge from two different legacy sources is
    harmless, not a double-edge bug."""
    for index, payload in enumerate(node_payloads):
        new_id = all_nodes_map.get(index)
        if new_id is None or kind_by_new_id.get(new_id) not in _CHILD_LINK_KINDS:
            continue
        child_ids = payload.get("children_ids")
        child_ids = child_ids if isinstance(child_ids, list) else []
        child_indices = payload.get("children_indices")
        child_indices = child_indices if isinstance(child_indices, list) else []
        if not child_ids and not child_indices:
            continue
        for position in range(max(len(child_ids), len(child_indices))):
            child_new_id = None
            # REVIEW-FIX: child_ids[position]/child_indices[position] come
            # straight from untrusted payload JSON and can legitimately be a
            # list/dict (valid JSON, wrong shape) instead of the expected
            # scalar id/index - `x in dict`/`dict.get(x)` raise TypeError for
            # an unhashable x, which would abort the entire chat load instead
            # of skipping just this one child. nodes_by_id is always keyed by
            # str(payload_id) (see _resolve_ref's identical str(...) guard),
            # so str()-cast the id lookup; all_nodes_map is int-keyed, so
            # isinstance-guard the index lookup the same way _resolve_ref
            # guards its own index fallback.
            if position < len(child_ids) and str(child_ids[position]) in nodes_by_id:
                child_new_id = nodes_by_id[str(child_ids[position])]
            elif position < len(child_indices) and isinstance(child_indices[position], int):
                child_new_id = all_nodes_map.get(child_indices[position])
            if child_new_id is not None:
                try:
                    document.connect(new_id, child_new_id)
                except Exception:
                    continue


def _legacy_default_to_none(color):
    """Deferred import: backend/chat_library.py owns the sentinel and the
    rule, and importing it at module scope here would be circular."""
    from backend.chat_library import _legacy_default_to_none as impl

    return impl(color)


def _restore_notes(document: SceneDocument, notes_data: list) -> dict[int, str]:
    notes_map: dict[int, str] = {}
    if not isinstance(notes_data, list):
        return notes_map
    for index, note_payload in enumerate(notes_data):
        if not isinstance(note_payload, dict):
            continue
        try:
            x, y = _position(note_payload)
            note = with_state(
                document.add_note(
                    x, y,
                    is_system_prompt=bool(note_payload.get("is_system_prompt", False)),
                    is_summary_note=bool(note_payload.get("is_summary_note", False)),
                ),
                NoteState,
            )
            document.set_note_content(note.id, str(note_payload.get("content", "")))
            # Rows saved before the forced-default fix carry
            # LEGACY_NOTE_DEFAULT_COLOR whether or not the user ever chose a
            # colour; normalising on read means they render neutral without
            # a destructive migration over anyone's saved database.
            document.set_group_color(
                note.id,
                _legacy_default_to_none(note_payload.get("color")),
                note_payload.get("header_color"),
            )
            # ADR-002 Workstream 1 ("Branch status and lifecycle") -
            # confirmed, pre-existing gap fixed inline: is_branch_comparison
            # (Compare Branches) already synced live to the frontend via
            # scene_payload() but was silently dropped on load. A plain
            # scalar poke, not a document method call, matching this
            # function's own established posture for fields that don't
            # need a dedicated setter (_restore_web_payload/_restore_image_
            # payload already assign SceneNode fields directly the same
            # way). item_ids is deliberately NOT set here - same
            # not-yet-resolvable-reference reasoning as the chat-kind case;
            # see _restore_branch_provenance_item_ids below.
            note.state.is_branch_comparison = bool(note_payload.get("is_branch_comparison", False))
        except Exception:
            continue
        notes_map[index] = note.id
    return notes_map


def _saved_chart_type(raw_data: dict) -> str:
    """Recover PR 586/590 chart types whose *saved* data omitted "type".

    The on-disk chart record has no separate chartType field, so identify only
    the three unambiguous new shapes. Other historical chart types always
    carried their nested type. Keep explicit unknown types unknown, and never
    guess for an empty or conflicting shape.
    """
    declared = str(raw_data.get("type") or "").strip().lower()
    if declared:
        return declared
    matches = [
        name for name, present in (
            ("scatter", "xValues" in raw_data),
            ("boxplot", "groups" in raw_data),
            ("heatmap", any(key in raw_data for key in ("matrix", "rowLabels", "columnLabels"))),
        ) if present
    ]
    return matches[0] if len(matches) == 1 else ""


def _restore_charts(
    document: SceneDocument, charts_data: list, all_nodes_map: dict[int, str], nodes_by_id: dict[str, str],
) -> tuple[dict[int, str], dict[str, str]]:
    """Each chart restored in its own try/except - one bad chart must never
    abort the whole load (deserializers.py's own posture, ported exactly)."""
    charts_map: dict[int, str] = {}
    charts_by_id: dict[str, str] = {}
    if not isinstance(charts_data, list):
        return charts_map, charts_by_id
    for index, chart_payload in enumerate(charts_data):
        if not isinstance(chart_payload, dict):
            continue
        try:
            raw_data = chart_payload.get("data")
            raw_data = raw_data if isinstance(raw_data, dict) else {}
            chart_type = _saved_chart_type(raw_data)
            if chart_type not in SUPPORTED_CHART_TYPES:
                continue
            try:
                # Mirrors generate_chart's own _on_success contract exactly:
                # persisted chart data is NOT trusted to already be
                # canonical (an old save could predate a
                # canonicalize_chart_data shape change), so this runs it
                # through the same canonicalizer a live generation would,
                # falling back to the same placeholder-with-chart_error
                # shape on failure rather than dropping the chart.
                chart_data = canonicalize_chart_data(raw_data, chart_type)
                chart_error = ""
            except ChartDataError as exc:
                # The shared legacy placeholder covers only categorical charts,
                # histograms and Sankey. Keep restored scientific/matrix charts
                # renderable even when their saved values fail validation.
                if chart_type == "scatter":
                    chart_data = canonicalize_chart_data(
                        {"xValues": [1, 2], "values": [1, 1]}, "scatter",
                    )
                elif chart_type == "boxplot":
                    chart_data = canonicalize_chart_data(
                        {"groups": [{"label": "No valid data", "values": [0, 0]}]}, "boxplot",
                    )
                elif chart_type == "heatmap":
                    chart_data = canonicalize_chart_data(
                        {"rowLabels": ["No valid data"], "columnLabels": ["Value"],
                         "matrix": [[0]]}, "heatmap",
                    )
                elif chart_type == "composite":
                    chart_data = canonicalize_chart_data({
                        "type": "composite", "version": 2,
                        "composite": {"numbers": {"x": [0, 1], "y": [0, 0]},
                                      "layers": [{"mark": "point", "x": "x", "y": "y"}]},
                    }, "composite")
                else:
                    chart_data = _placeholder_chart_data(chart_type)
                chart_error = f"This chart's saved data could not be validated: {exc}"
            # A chart can be the parent of a derived chart. Previous
            # saves only resolved chart parents among ordinary scene nodes,
            # dropping the edge/source lineage on reload. Earlier charts
            # have already been reminted in this loop; include their saved
            # ids alongside ordinary node ids without guessing forward refs.
            parent_id = _resolve_ref(
                chart_payload, "parent_node_id", "parent_node_index",
                {**nodes_by_id, **charts_by_id}, all_nodes_map,
            )
            x, y = _position(chart_payload)
            chart = with_state(
                document.add_chart_node(
                    x, y, parent_id, chart_type, chart_data, chart_error=chart_error,
                ),
                ChartState,
            )
            # Aspect-lock MUST be applied before any resize: resize_chart's
            # own aspect-preserving re-derivation reads chart_aspect_locked
            # at call time, and a freshly-created chart always starts locked
            # (the dataclass default) - toggling it afterward would be too
            # late, since the requested (width, height) would already have
            # been silently overridden to preserve the default 680x500 ratio.
            aspect_locked = bool(chart_payload.get("aspect_ratio_locked", True))
            if aspect_locked != chart.state.chart_aspect_locked:
                document.toggle_chart_aspect_lock(chart.id)
            size = chart_payload.get("size")
            if isinstance(size, dict) and "width" in size and "height" in size:
                document.resize_chart(chart.id, _finite_float(size["width"]), _finite_float(size["height"]))
        except Exception:
            continue
        charts_map[index] = chart.id
        chart_payload_id = chart_payload.get("id")
        if chart_payload_id:
            charts_by_id[str(chart_payload_id)] = chart.id
    return charts_map, charts_by_id


def _restore_frames(
    document: SceneDocument, frames_data: list, frame_source_map: dict[int, str],
) -> dict[int, str]:
    frames_map: dict[int, str] = {}
    if not isinstance(frames_data, list):
        return frames_map
    for index, frame_payload in enumerate(frames_data):
        if not isinstance(frame_payload, dict):
            continue
        try:
            # Pure positional membership - despite frames also carrying an
            # "item_ids" list, deserialize_frame never reads it; "nodes" is
            # an older fallback key name for the same list.
            item_indices = frame_payload.get("items", frame_payload.get("nodes", []))
            item_indices = item_indices if isinstance(item_indices, list) else []
            member_ids = [frame_source_map[i] for i in item_indices if i in frame_source_map]
            if not member_ids:
                continue
            frame = with_state(document.create_frame(member_ids), FrameState)
            document.set_group_label(frame.id, str(frame_payload.get("note", "") or ""))
            document.set_group_color(frame.id, frame_payload.get("color"), frame_payload.get("header_color"))
            if bool(frame_payload.get("is_locked", True)) != frame.state.is_locked:
                document.toggle_frame_lock(frame.id)
            # R6.4 translation, NOT a gap: deserialize_frame sets
            # frame._user_resized = True whenever the payload's "rect" key
            # is truthy, and serialize_frame ALWAYS writes a fully-populated
            # "rect" dict - so every legacy load marks every frame as
            # manually-sized, regardless of whether the user ever actually
            # dragged a resize handle. The backend's analogous mechanism is
            # group_manual_width/height being non-None. Getting this wrong
            # (leaving them None "because it wasn't manually resized") would
            # make a freshly-loaded frame silently auto-resnap to its
            # content bbox the moment any member moves - so this ALWAYS
            # populates them from the saved size when present, matching
            # legacy's own unconditional behavior. "size" (width/height
            # only, no x/y) is the older fallback shape.
            rect = frame_payload.get("rect")
            size = frame_payload.get("size")
            width_height = None
            if isinstance(rect, dict) and "width" in rect and "height" in rect:
                width_height = (_finite_float(rect["width"]), _finite_float(rect["height"]))
            elif isinstance(size, dict) and "width" in size and "height" in size:
                width_height = (_finite_float(size["width"]), _finite_float(size["height"]))
            if width_height is not None:
                document.resize_frame(frame.id, width_height[0], width_height[1])
            # The POSITION half of that same override, and for the identical
            # reason. create_frame above placed this frame at its live
            # bbox-of-members position, which _bbox_of_members derives from
            # GROUP_MEMBER_DEFAULT_WIDTH/HEIGHT ESTIMATES (220x120,
            # backend/domain/model.py) - no real rendered node is that size,
            # so that placement is never where the user actually left the
            # frame. Restoring the saved x/y through move_node (rather than
            # assigning node.x/y directly) is what makes it STICK: move_node
            # is the same call a live frame drag commits, and pinning
            # group_manual_x/y is the only thing _recompute_group_bounds
            # honors - a bare x/y assignment would be silently recomputed
            # away by the very next member move. Union-with-live-content
            # still applies exactly as it does for a drag, so a restored
            # anchor can no more clip a member than a dragged one can.
            # Ordered AFTER resize_frame (whose own trailing recompute
            # re-centers on the member bbox) and BEFORE the collapse toggle
            # below, so a collapsed frame's pill lands on the saved
            # position too - that branch snaps the size and leaves x/y
            # untouched.
            position_xy = None
            if isinstance(rect, dict) and "x" in rect and "y" in rect:
                position_xy = (_finite_float(rect["x"]), _finite_float(rect["y"]))
            elif isinstance(frame_payload.get("position"), dict):
                position_xy = _position(frame_payload)
            if position_xy is not None:
                document.move_node(frame.id, position_xy[0], position_xy[1])
            if bool(frame_payload.get("is_collapsed", False)):
                document.toggle_group_collapsed(frame.id)
        except Exception:
            continue
        frames_map[index] = frame.id
    return frames_map


def _restore_containers(
    document: SceneDocument,
    containers_data: list,
    all_items_map: dict[int, str],
    container_base_index: int,
) -> dict[int, str]:
    if not isinstance(containers_data, list):
        return {}

    # Containers occupy the tail of the serialized all-items index and may
    # themselves be container members. Restore dependency-ready payloads
    # first and add each new id to the same map immediately, so an outer
    # container can resolve the inner container created earlier in this pass.
    # The deferred loop also tolerates hand-edited/legacy payloads whose
    # container order is not dependency-first. A cycle cannot be represented
    # by the live model; if no pass makes progress, the unresolved payloads
    # are left out instead of creating silently incomplete groups.
    container_slots = set(range(container_base_index, container_base_index + len(containers_data)))
    pending = [
        (index, payload)
        for index, payload in enumerate(containers_data)
        if isinstance(payload, dict)
    ]
    containers_map: dict[int, str] = {}

    while pending:
        deferred: list[tuple[int, dict[str, Any]]] = []
        made_progress = False
        for index, container_payload in pending:
            item_indices = container_payload.get("items", [])
            item_indices = item_indices if isinstance(item_indices, list) else []
            try:
                if any(i in container_slots and i not in all_items_map for i in item_indices):
                    deferred.append((index, container_payload))
                    continue
            except (TypeError, ValueError):
                # Preserve the loader's tolerant posture for malformed item
                # lists: the creation block below will skip this payload.
                pass

            container = None
            try:
                member_ids = [all_items_map[i] for i in item_indices if i in all_items_map]
                if not member_ids:
                    continue
                container = document.create_container(member_ids)
                # "Container" matches deserialize_container's own restore-time
                # default (data.get("title", "Container")) - NOT
                # create_container's own fresh-creation default ("New
                # Container"), a different code path with a different default.
                document.set_group_label(container.id, str(container_payload.get("title", "") or "Container"))
                document.set_group_color(
                    container.id,
                    container_payload.get("color"),
                    container_payload.get("header_color"),
                )
                if bool(container_payload.get("is_collapsed", False)):
                    document.toggle_group_collapsed(container.id)
            except Exception:
                continue

            serialized_index = container_base_index + index
            containers_map[index] = container.id
            all_items_map[serialized_index] = container.id
            made_progress = True

        if not made_progress:
            break
        pending = deferred

    return containers_map


# The 7 kinds every era has always had, plus 5 that only existed before
# R5-closeout deleted their node kinds - restoring THESE 5 from an old save
# is still meaningful even though the node kinds they usually joined are
# gone, since a connection can link any two still-restorable nodes.
_BASIC_CONNECTION_KEYS = (
    "connections", "content_connections", "document_connections",
    "image_connections", "thinking_connections", "conversation_connections", "html_connections",
    "pycoder_connections", "code_sandbox_connections", "web_connections",
    "artifact_connections", "gitlink_connections",
)


def _restore_basic_connections(
    document: SceneDocument, chat_data: dict[str, Any],
    all_nodes_map: dict[int, str], nodes_by_id: dict[str, str],
) -> None:
    """All 12 lists share IDENTICAL shape (_serialize_basic_connection:
    start/end_node_index + start/end_node_id) - one generic pass handles all
    of them; the specific node KIND at either end is irrelevant to edge
    creation."""
    for key in _BASIC_CONNECTION_KEYS:
        entries = chat_data.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source_id = _resolve_ref(entry, "start_node_id", "start_node_index", nodes_by_id, all_nodes_map)
            target_id = _resolve_ref(entry, "end_node_id", "end_node_index", nodes_by_id, all_nodes_map)
            if source_id is None or target_id is None or source_id == target_id:
                continue
            try:
                # connect_unchecked, not connect(): this is the pre-stage-9.6
                # per-kind bucket restore, where two connections between the
                # same node pair in opposite directions (e.g. one from
                # pycoder_connections, another from gitlink_connections)
                # legitimately encoded two DIFFERENT semantic relationship
                # kinds under the old classification scheme, not a mistake -
                # connect()'s own cycle rejection (correct for a live edit)
                # would silently drop real historical data here. See
                # SceneDocument.connect_unchecked's own docstring.
                document.connect_unchecked(source_id, target_id)
            except Exception:
                continue


def _restore_system_prompt_and_summary_connections(
    document: SceneDocument, chat_data: dict[str, Any],
    notes_map: dict[int, str], chat_nodes_map: dict[int, str], nodes_by_id: dict[str, str],
) -> None:
    """The chat-node-side reference resolves id-preferred against the
    GENERAL nodes_by_id map (a node's payload id is unique across every
    kind) and index-fallback against chat_nodes_map specifically (verified
    directly against restore_chat's own call sites: both
    deserialize_system_prompt_connection and deserialize_group_summary_
    connection are called with chat_nodes_map bound to the "nodes_map"
    parameter, not all_nodes_map) - the save-side ordinal counted only
    across chat-type payload entries (bug #47's own fix)."""
    sp_entries = chat_data.get("system_prompt_connections")
    if isinstance(sp_entries, list):
        for entry in sp_entries:
            if not isinstance(entry, dict):
                continue
            # REVIEW-FIX: start_note_index is an untrusted payload value and
            # can legitimately be a list/dict instead of the expected int -
            # notes_map.get(x) raises TypeError for an unhashable x, which
            # would abort the entire chat load. notes_map is int-keyed, so
            # guard with the same isinstance(..., int) check _resolve_ref
            # above already uses for its own index fallback.
            start_note_index = entry.get("start_note_index")
            note_id = notes_map.get(start_note_index) if isinstance(start_note_index, int) else None
            target_id = _resolve_ref(entry, "end_node_id", "end_node_index", nodes_by_id, chat_nodes_map)
            if note_id is not None and target_id is not None:
                try:
                    # connect_unchecked - see _restore_basic_connections' own
                    # comment just above for why this legacy bucket restore
                    # must not go through connect()'s cycle rejection.
                    document.connect_unchecked(note_id, target_id)
                except Exception:
                    continue

    gs_entries = chat_data.get("group_summary_connections")
    if isinstance(gs_entries, list):
        for entry in gs_entries:
            if not isinstance(entry, dict):
                continue
            source_id = _resolve_ref(entry, "start_node_id", "start_node_index", nodes_by_id, chat_nodes_map)
            # REVIEW-FIX: same unhashable-JSON-value risk as start_note_index
            # above - guard end_note_index the same way before using it as a
            # notes_map key.
            end_note_index = entry.get("end_note_index")
            note_id = notes_map.get(end_note_index) if isinstance(end_note_index, int) else None
            if source_id is not None and note_id is not None:
                try:
                    # connect_unchecked - same reasoning as the two restore
                    # sites above.
                    document.connect_unchecked(source_id, note_id)
                except Exception:
                    continue


def _restore_flat_edges(
    document: SceneDocument,
    chat_data: dict[str, Any],
    by_payload_id: dict[str, str],
) -> bool:
    """ADR-009 stage 9.6: restore edges from the flat `edges` list.

    Returns True if that list was present and used, False to tell the
    caller to fall back to the legacy bucket reconstruction below.

    Why this exists at all: the 12 legacy connection lists plus the
    system-prompt/group-summary pair lists are a *classification* of edges
    invented by an app that had 14 separate visual edge types. This backend
    has exactly one - document.connect() - so save-side classification is a
    guess (see session_save._classify_edges' own comments) and load-side
    reconstruction has to unpick that guess through index-vs-id fallbacks
    that differ per bucket. A flat list of (source, target) by persistent
    id is what the document actually holds, so it round-trips exactly and
    needs no reconstruction.

    Endpoints resolve against a map spanning nodes, notes AND charts,
    because an edge in this document may legitimately end on any of them -
    the legacy path needed three different maps for the same reason. An
    endpoint that no longer resolves (hand-edited file, a node dropped by
    an earlier restore step) skips that one edge; same tolerant posture as
    every other reference restored here, since a missing line must never
    cost the user the whole conversation."""
    entries = chat_data.get("edges")
    if not isinstance(entries, list):
        return False

    saved_order: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        source_id = by_payload_id.get(str(entry.get("source")))
        target_id = by_payload_id.get(str(entry.get("target")))
        if source_id is None or target_id is None or source_id == target_id:
            continue
        try:
            edge = document.connect(source_id, target_id)
            role = entry.get("role", "legacy")
            if isinstance(role, str) and role in EDGE_ROLES:
                # Nodes can already have been connected by their legacy
                # branch restorer; the authoritative flat list still wins
                # for edge semantics. Unknown roles degrade to legacy.
                edge.role = cast(EdgeRole, role)
            saved_order.append(edge.id)
        except Exception:
            continue
    # Order is semantic too: the first legacy incoming edge is a node's
    # canonical parent. The legacy child restorer pre-creates edges in node
    # order, so put the saved list's edges first, in saved order (#1092).
    ordered = {edge_id: document.edges[edge_id] for edge_id in saved_order if edge_id in document.edges}
    ordered.update((edge_id, edge) for edge_id, edge in document.edges.items() if edge_id not in ordered)
    if list(ordered) != list(document.edges):
        document.edges.clear()
        document.edges.update(ordered)
    return True


def _remap_model_sources(document: SceneDocument, ids: dict[str, str]) -> None:
    """Remap Model port references after all node IDs have been minted."""
    for node in document.nodes.values():
        if not isinstance(node.state, ModelState):
            continue
        saved_id = node.state.model_binding.source_id
        source_id = ids.get(saved_id, "")
        try:
            document._text_output(source_id)
        except SceneError:
            source_id = ""
        node.state.model_binding.source_id = source_id
        node.item_ids = [source_id] if source_id else []
        if not source_id:
            node.state.model_binding.last_input_hash = ""
            node.state.model_binding.last_output_hash = ""


def _validate_restored_model_graph(document: SceneDocument) -> None:
    """Drop corrupt cyclic Model ports without discarding prior outputs."""
    for node in document.nodes.values():
        if not isinstance(node.state, ModelState) or not node.state.model_binding.source_id:
            continue
        binding = node.state.model_binding
        try:
            document.configure_model_node(node.id, binding.source_id, binding.provider_name, binding.model_id)
        except SceneError:
            binding.source_id = ""
            binding.last_input_hash = ""
            binding.last_output_hash = ""
            node.item_ids = []


def _restore_note_text_inputs(document: SceneDocument, bindings: Any, ids: dict[str, str]) -> None:
    """Remap saved IDs and restore each binding once, without evaluating notes."""
    if not isinstance(bindings, dict):
        return
    pending: dict[str, tuple[str, str, str]] = {}
    for old_target, entry in bindings.items():
        if old_target not in ids or not isinstance(entry, dict):
            continue
        old_source = entry.get("source")
        operation = entry.get("operation", "copy")
        if isinstance(old_source, str) and old_source in ids and isinstance(operation, str):
            digest = entry.get("last_source_sha256", "")
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                digest = ""
            pending[ids[old_target]] = (ids[old_source], operation, digest)

    # Start at the leaves. Each valid source is still unbound when its readers
    # connect, so even a long chain loads in linear time. A ring has no leaf:
    # its bindings are dropped, and its notes keep their saved content.
    readers = Counter(source for source, _, _ in pending.values())
    leaves = [target for target in pending if not readers[target]]
    while leaves:
        target = leaves.pop()
        source, operation, digest = pending[target]
        try:
            document.bind_note_text_input(source, target, operation)
            with_state(document.nodes[target], NoteState).state.text_input_last_source_sha256 = digest
        except SceneError:
            pass  # An unsupported port or operation must not abort the graph load.
        readers[source] -= 1
        if not readers[source] and source in pending:
            leaves.append(source)


def _restore_note_model_inputs(document: SceneDocument, bindings: Any, ids: dict[str, str]) -> None:
    """Restore saved text-model port references without running any provider.

    The loader must fail closed for corrupted/unknown versions and must never
    allow malformed saved configuration to turn into an executable binding.
    """
    if not isinstance(bindings, dict):
        return
    for old_target, row in bindings.items():
        if old_target not in ids or not isinstance(row, dict):
            continue
        source = row.get("source")
        provider, model = row.get("provider"), row.get("model")
        binding_id = row.get("binding_id")
        if (not isinstance(source, str) or source not in ids or
                not isinstance(provider, str) or not isinstance(model, str) or
                type(row.get("version")) is not int or row["version"] != 1 or
                not isinstance(binding_id, str) or not re.fullmatch(r"[a-f0-9]{32}", binding_id)):
            continue
        try:
            document.bind_note_model_input(ids[source], ids[old_target], provider, model)
        except SceneError:
            continue  # Invalid, non-text, overlapping or cyclic bindings are discarded.
        binding = with_state(document.nodes[ids[old_target]], NoteState).state.model_text_input
        if binding is None:
            continue
        binding.binding_id = binding_id
        last_input, last_output = row.get("last_input_hash"), row.get("last_output_hash")
        if (isinstance(last_input, str) and isinstance(last_output, str) and
                re.fullmatch(r"[a-f0-9]{64}", last_input) and re.fullmatch(r"[a-f0-9]{64}", last_output)):
            binding.last_input_hash = last_input
            binding.last_output_hash = last_output


def _restore_branch_provenance_item_ids(
    document: SceneDocument,
    node_payloads: list,
    all_nodes_map: dict[int, str],
    nodes_by_id: dict[str, str],
    notes_data: list,
    notes_map: dict[int, str],
) -> None:
    """ADR-002 Workstream 1 ("Branch status and lifecycle") - confirmed,
    pre-existing gap fixed inline: a Synthesize Branches chat node's or a
    Compare Branches note's own item_ids (the source branch node ids - see
    SceneNode.item_ids's own comment on backend/canvas.py) reference OTHER
    nodes by their ORIGINAL saved id, which is re-minted on load - the same
    "translate through nodes_by_id, once every node has a resolved new id"
    idiom _restore_system_prompt_and_summary_connections above already
    uses. Runs as its own pass AFTER both the main node-restore loop and
    _restore_notes have already completed (not inline inside
    _restore_chat_payload/_restore_notes themselves, which run too early -
    a synthesis/comparison result's own sources may not have a resolved new
    id yet at that point). An id no longer present in nodes_by_id (a source
    deleted before save, or a genuinely stale/corrupt reference) is
    silently dropped from the restored list rather than aborting the load -
    matching this file's own established defensive posture elsewhere."""
    for index, node_payload in enumerate(node_payloads):
        if not isinstance(node_payload, dict) or not node_payload.get("is_branch_synthesis"):
            continue
        new_id = all_nodes_map.get(index)
        if new_id is None or new_id not in document.nodes:
            continue
        raw_item_ids = node_payload.get("item_ids")
        if isinstance(raw_item_ids, list):
            document.nodes[new_id].item_ids = [
                nodes_by_id[str(i)] for i in raw_item_ids if str(i) in nodes_by_id
            ]

    if not isinstance(notes_data, list):
        return
    for index, note_payload in enumerate(notes_data):
        if not isinstance(note_payload, dict) or not note_payload.get("is_branch_comparison"):
            continue
        new_id = notes_map.get(index)
        if new_id is None or new_id not in document.nodes:
            continue
        raw_item_ids = note_payload.get("item_ids")
        if isinstance(raw_item_ids, list):
            document.nodes[new_id].item_ids = [
                nodes_by_id[str(i)] for i in raw_item_ids if str(i) in nodes_by_id
            ]


def _restore_pins(document: SceneDocument, pins_data: list) -> None:
    if not isinstance(pins_data, list) or not pins_data:
        return
    records: list[NavigationPinRecord] = []
    for pin_payload in pins_data:
        if not isinstance(pin_payload, dict):
            continue
        try:
            records.append(NavigationPinRecord.from_mapping(pin_payload, fallback_order=len(records)))
        except Exception:
            continue
    if records:
        try:
            document.pins.reset(records)
        except Exception:
            pass


def _restore_view_state(document: SceneDocument, chat_data: dict[str, Any]) -> None:
    view_state = chat_data.get("view_state")
    if not isinstance(view_state, dict):
        return
    zoom = view_state.get("zoom_factor", document.zoom_factor)
    scroll = view_state.get("scroll_position")
    scroll_x = document.scroll_x
    scroll_y = document.scroll_y
    if isinstance(scroll, dict):
        scroll_x = scroll.get("x", scroll_x)
        scroll_y = scroll.get("y", scroll_y)
    try:
        document.set_view_state(_finite_float(zoom), _finite_float(scroll_x), _finite_float(scroll_y))
    except Exception:
        pass


def _restore_verified_science_references(
    document: SceneDocument, node_payloads: list, all_nodes_map: dict[int, str],
) -> None:
    """Rebuild imported cards from verified snapshots, never imported labels.

    Run only AFTER edge remapping: a saved metadata dict with valid string
    types is not evidence that its headline, receipt or source is genuine.
    A missing source, corrupt receipt, changed excerpt or forged card degrades
    to the model-visible raw snapshot without preventing scene loading.
    """
    from backend.api.intents_nodes import _science_discussion_context, _science_reference
    from graphlink_plugins.scientific.catalog import PACKS
    from graphlink_plugins.scientific.core import readable_result

    heading = "Scientific Workbench result — verified saved snapshot"
    historical = "Source node at capture (historical ID, may differ after reload): "
    by_chat: dict[str, list[str]] = {}
    for edge in document.edges.values():
        if edge.role == "reference":
            by_chat.setdefault(edge.target, []).append(edge.source)

    for index, payload in enumerate(node_payloads):
        if not isinstance(payload, dict):
            continue
        chat_id = all_nodes_map.get(index)
        chat = document.nodes.get(chat_id) if chat_id is not None else None
        if chat is None or chat.kind != "chat":
            continue

        # Older snapshots have a bare nN pointer that may now identify
        # another node (even this chat). Change ONLY the provenance label,
        # never the verified result JSON/excerpts, so the model cannot mistake
        # a capture-time ID for a live node after renumbering.
        lines = chat.content.split("\n", 2)
        if len(lines) == 3 and lines[0] == heading and lines[1].startswith("Source node: "):
            old_id = lines[1].removeprefix("Source node: ")
            if re.fullmatch(r"n[0-9]+", old_id):
                chat.content = "\n".join((heading, historical + old_id, lines[2]))
                # The migrated display text must also survive version
                # selection and a subsequent save/reload.
                chat.state.versions[chat.state.version_index].content = chat.content
                lines = chat.content.split("\n", 2)

        candidate = payload.get("science_reference")
        if (not isinstance(candidate, dict) or not chat.state.is_user
                or chat.state.content_parts is not None or len(lines) != 3
                or lines[0] != heading):
            continue
        source_ids = by_chat.get(chat.id, [])
        if len(source_ids) != 1:
            continue
        source = document.nodes.get(source_ids[0])
        match = re.fullmatch(r"science_([a-z0-9_]+)\.workbench", source.kind) if source else None
        if match is None or match.group(1) not in PACKS:
            continue
        pack = match.group(1)
        data = getattr(source.state, "data", None)
        if not isinstance(data, dict) or not readable_result(data, pack):
            continue

        source_key, historical_id = "", ""
        if lines[1].startswith("Source key: "):
            source_key = lines[1].removeprefix("Source key: ")
            if not re.fullmatch(r"[0-9a-f]{32}", source_key) or source_key != data.get("nodeKey"):
                continue
        elif lines[1].startswith(historical):
            historical_id = lines[1].removeprefix(historical)
            if not re.fullmatch(r"n[0-9]+", historical_id):
                continue
        else:
            continue

        try:
            if "\nResult JSON:\n" in chat.content:
                # The immutable full snapshot carries its own verifiable
                # result receipt, even if the Workbench has since rerun.
                result = json.loads(chat.content.split("\nResult JSON:\n", 1)[1])
                if not isinstance(result, dict) or not readable_result({"version": 1, "latest": result}, pack):
                    continue
            else:
                # An excerpt is not a complete receipt. It can only be
                # checked against the source's CURRENT validated snapshot.
                result = data.get("latest")
                if not isinstance(result, dict):
                    continue
            expected_content = _science_discussion_context(historical_id, result, source_key=source_key)
            if chat.content != expected_content:
                continue
            expected_reference = _science_reference(pack, result)
            verified = science_reference_or_none(candidate, expected=expected_reference)
            if verified is not None:
                chat.state.science_reference = verified
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            # Bad imported cards are never allowed to take down the scene.
            continue


def restore_chat_into_document(
    document: SceneDocument,
    chat: dict[str, Any],
    notes_data: list,
    pins_data: list,
    asset_store: Any | None = None,
    plugin_registry: "PluginRegistry | None" = None,
    settings_manager: "SettingsManager | None" = None,
) -> None:
    """ADR-009 stage 9.5 entry point. Publishes `asset_store` for the
    duration of this restore (see _ACTIVE_ASSET_STORE's own comment for why
    a contextvar and not a parameter), then delegates. The reset is in a
    finally so a failed restore can never leave a stale store visible to
    the next one.

    ADR-014 stage 14.2: `plugin_registry` mirrors backend/session_save.py's
    build_chat_data(..., plugin_registry=None) precedent exactly - None
    (every real call site: backend/chat_library.py) triggers a real
    discover_plugins() call, memoized by resolved path; tests inject a
    specific registry for isolation.

    ADR-014 review-fix: `settings_manager`, when given, is threaded down to
    _restore_plugin_payload so a plugin's own deserialize hook is gated on
    its current Settings > Plugins grant - the load-side mirror of
    build_chat_data's own new `settings_manager` parameter. `None` (this
    parameter's own default) preserves the exact prior ungated behavior."""
    token = _ACTIVE_ASSET_STORE.set(asset_store)
    # Saved graph edges are attached during this call. Do not manufacture a
    # "creation time" dependency baseline for any of those older nodes.
    document._restoring_staleness = True
    try:
        _restore_chat_into_document(document, chat, notes_data, pins_data, plugin_registry, settings_manager)
    finally:
        document.__dict__.pop("_restoring_staleness", None)
        _ACTIVE_ASSET_STORE.reset(token)


def _restore_chat_into_document(
    document: SceneDocument,
    chat: dict[str, Any],
    notes_data: list,
    pins_data: list,
    plugin_registry: "PluginRegistry | None" = None,
    settings_manager: "SettingsManager | None" = None,
) -> None:
    """The top-level orchestrator - ports SceneDeserializer.restore_chat()'s
    own exact ordering, reimplemented against SceneDocument. See this
    module's own docstring for the full algorithm and every confirmed gap/
    translation. Raises only for a genuinely unusable `chat` argument (not a
    mapping at all) - every per-item failure inside is already swallowed
    locally; the caller (backend/chat_library.py's loadChat intent) is
    responsible for the OUTER safety net matching legacy's own
    _handle_load_error (a notification, not a crash) for anything that still
    escapes."""
    if not isinstance(chat, dict):
        raise ValueError("chat payload must be a mapping")

    if plugin_registry is None:
        plugin_registry = discover_plugins()
    if settings_manager is not None:
        from backend.plugin_sdk import activate_granted_plugins
        activate_granted_plugins(plugin_registry, settings_manager)

    document.clear_for_load()

    chat_data = chat.get("data")
    chat_data = chat_data if isinstance(chat_data, dict) else {}

    node_payloads = _resolve_node_payload_list(chat_data)

    all_nodes_map: dict[int, str] = {}
    nodes_by_id: dict[str, str] = {}
    kind_by_new_id: dict[str, str] = {}
    chat_nodes_map: dict[int, str] = {}
    chat_payload_position = 0

    for index, node_payload in enumerate(node_payloads):
        if not isinstance(node_payload, dict):
            continue
        # SECURITY-FIX: node_type feeds _NODE_RESTORERS.get(node_type) - a
        # dict-key lookup that raises TypeError('unhashable type') uncaught
        # for a non-hashable JSON value (a list or dict), aborting the
        # ENTIRE chat load over one malformed node in a hostile or
        # hand-corrupted saved chat, the same class of bug already fixed
        # elsewhere in this file for other unhashable-lookup sites. A
        # non-string node_type is simply unrecognized, exactly like any
        # other unknown kind string - str() coercion keeps it hashable so
        # the existing "skip, don't raise" fallback in _restore_node
        # actually runs instead of crashing before it's reached.
        raw_node_type = node_payload.get("node_type", "chat")
        node_type = raw_node_type if isinstance(raw_node_type, str) else str(raw_node_type)
        node, parent_new_id = _restore_node(
            document, node_type, node_payload, all_nodes_map, plugin_registry, settings_manager,
        )
        if node is not None:
            all_nodes_map[index] = node.id
            kind_by_new_id[node.id] = node.kind
            payload_id = node_payload.get("id")
            if payload_id:
                nodes_by_id[str(payload_id)] = node.id
            if parent_new_id is not None:
                document.connect(parent_new_id, node.id)
        if node_type == "chat":
            if node is not None:
                chat_nodes_map[chat_payload_position] = node.id
            chat_payload_position += 1

    _restore_children(node_payloads, all_nodes_map, nodes_by_id, kind_by_new_id, document)

    # A branch's durable source key is independent of its scene node id.
    # Remap persisted ids through the SAME nodes_by_id table used by edges.
    raw_branch_sources = chat_data.get("branch_index_sources")
    if isinstance(raw_branch_sources, dict):
        for old_id, source_key in raw_branch_sources.items():
            if (isinstance(old_id, str) and isinstance(source_key, str)
                    and re.fullmatch(r"[0-9a-f]{32}", source_key)):
                restored_id = nodes_by_id.get(old_id)
                if restored_id is not None and kind_by_new_id.get(restored_id) == "chat":
                    document.branch_index_sources[restored_id] = source_key

    # SQL note rows preserve note IDs but omit comparison metadata. Rejoin
    # it before restoring notes so the existing badge and member-ID restore
    # paths also cover graphs reopened from SQLite and workspace archives.
    comparisons = chat_data.get("comparison_notes")
    if isinstance(comparisons, dict) and comparisons and isinstance(notes_data, list):
        notes_data = list(notes_data)
        for index, row in enumerate(notes_data):
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            members = comparisons.get(row["id"])
            if isinstance(members, list):
                notes_data[index] = {**row, "is_branch_comparison": True, "item_ids": members}
    notes_map = _restore_notes(document, notes_data)

    # ADR-002 Workstream 1 ("Branch status and lifecycle") - confirmed,
    # pre-existing gap fixed inline: must run AFTER both the main
    # node-restore loop and _restore_notes above, since it translates
    # cross-node references (a synthesis/comparison result's own source
    # ids) that aren't resolvable until every node it might reference has
    # its own new id - see that function's own docstring.
    _restore_branch_provenance_item_ids(document, node_payloads, all_nodes_map, nodes_by_id, notes_data, notes_map)

    charts_map, charts_by_id = _restore_charts(document, chat_data.get("charts", []), all_nodes_map, nodes_by_id)

    node_slot_count = len(node_payloads)
    note_slot_count = len(notes_data) if isinstance(notes_data, list) else 0
    chart_slot_count = len(chat_data.get("charts", [])) if isinstance(chat_data.get("charts"), list) else 0
    frame_slot_count = len(chat_data.get("frames", [])) if isinstance(chat_data.get("frames"), list) else 0

    frame_source_map = dict(all_nodes_map)
    for chart_index, chart_new_id in charts_map.items():
        frame_source_map[node_slot_count + chart_index] = chart_new_id
    frames_map = _restore_frames(document, chat_data.get("frames", []), frame_source_map)

    all_items_map = dict(all_nodes_map)
    for note_index, note_new_id in notes_map.items():
        all_items_map[node_slot_count + note_index] = note_new_id
    for chart_index, chart_new_id in charts_map.items():
        all_items_map[node_slot_count + note_slot_count + chart_index] = chart_new_id
    for frame_index, frame_new_id in frames_map.items():
        all_items_map[node_slot_count + note_slot_count + chart_slot_count + frame_index] = frame_new_id
    container_base_index = node_slot_count + note_slot_count + chart_slot_count + frame_slot_count
    containers_map = _restore_containers(
        document,
        chat_data.get("containers", []),
        all_items_map,
        container_base_index,
    )

    # ADR-009 stage 9.6. A file written by this build carries a flat
    # `edges` list and it is authoritative; the legacy buckets are only
    # consulted for files written before this stage. Structural parent and
    # child edges have already been created by the restore loops above -
    # re-asserting them here is harmless because SceneDocument.connect() is
    # idempotent on (source, target), which is also what makes it safe for
    # the flat list to simply contain EVERY edge rather than only the ones
    # no earlier step covered.
    by_payload_id = dict(nodes_by_id)
    if isinstance(notes_data, list):
        for note_index, note_payload in enumerate(notes_data):
            # Not `note_new_id`: that name is bound as a plain str by the
            # loop over notes_map.items() earlier in this function.
            mapped_note_id = notes_map.get(note_index)
            if not isinstance(note_payload, dict) or mapped_note_id is None:
                continue
            note_payload_id = note_payload.get("id")
            if note_payload_id:
                by_payload_id[str(note_payload_id)] = mapped_note_id
    by_payload_id.update(charts_by_id)
    # The generic scene can connect to frames/containers too. Remap their
    # saved IDs alongside ordinary nodes, notes and charts for provenance.
    for collection, mapping in (("frames", frames_map), ("containers", containers_map)):
        payloads = chat_data.get(collection)
        if isinstance(payloads, list):
            for index, restored_id in mapping.items():
                if index < len(payloads) and isinstance(payloads[index], dict):
                    saved_id = payloads[index].get("id")
                    if isinstance(saved_id, str) and saved_id:
                        by_payload_id[saved_id] = restored_id
    document.graph_runs = restore_graph_runs(chat_data.get("graph_runs"), by_payload_id)
    if chat_data.get("investigation") is not None:
        # The generic map is last-write-wins. Never let a duplicate ID in
        # an imported graph attach evidence or a review to the wrong node.
        counts = Counter(
            row["id"] for rows in (node_payloads, notes_data, chat_data.get("charts"),
                                   chat_data.get("frames"), chat_data.get("containers"))
            if isinstance(rows, list) for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
        )
        unique_ids = {old: new for old, new in by_payload_id.items() if counts[old] == 1}
        document.investigation = restore_investigation(chat_data["investigation"], unique_ids, protect_history=True)
        document.unrestored_investigation = document.investigation is None

    from graphlink_plugins.mcp_connect.core import remap_sources as remap_mcp_sources
    remap_mcp_sources(document, by_payload_id)
    from backend.workflow.canvas import remap_sources as remap_workflow_sources
    remap_workflow_sources(document, by_payload_id)
    restore_table_data(document.nodes, by_payload_id, chat_data.get("table_sources"), chat_data.get("table_outputs"))
    if document.investigation is not None:
        # SQL notes have no title column. Apply their saved labels after
        # table restoration assigns its generic Table / Grouped table names.
        # Preserve full titles already persisted by document/plugin nodes.
        titled = {new for index, new in all_nodes_map.items() if node_payloads[index].get("title")}
        for item in document.investigation.items:
            if item.title and item.node_id in document.nodes and item.node_id not in titled:
                document.nodes[item.node_id].title = item.title
    _remap_model_sources(document, by_payload_id)
    _restore_note_text_inputs(document, chat_data.get("note_text_inputs"), by_payload_id)
    _restore_note_model_inputs(document, chat_data.get("note_model_inputs"), by_payload_id)
    _validate_restored_model_graph(document)

    if not _restore_flat_edges(document, chat_data, by_payload_id):
        _restore_basic_connections(document, chat_data, all_nodes_map, nodes_by_id)
        _restore_system_prompt_and_summary_connections(
            document, chat_data, notes_map, chat_nodes_map, nodes_by_id
        )

    # Restore ONLY explicit, well-shaped baselines. Old saves (no mapping)
    # never acquire any out-of-date status merely from being loaded.
    saved_baselines = chat_data.get("nonchat_upstream_fingerprints")
    if isinstance(saved_baselines, dict):
        for saved_id, value in saved_baselines.items():
            if not isinstance(saved_id, str) or not isinstance(value, str):
                continue
            if (len(value) != 67 or not value.startswith(("v1:", "v2:"))
                    or any(ch not in "0123456789abcdef" for ch in value[3:])):
                continue
            new_id = by_payload_id.get(saved_id)
            if new_id in document.nodes and document.nodes[new_id].kind != "chat":
                document.nonchat_upstream_fingerprints[new_id] = value

    _restore_verified_science_references(document, node_payloads, all_nodes_map)
    _restore_pins(document, pins_data)
    _restore_view_state(document, chat_data)

    total_tokens = chat_data.get("total_session_tokens", 0)
    try:
        document.total_session_tokens = int(total_tokens)
    except (TypeError, ValueError, OverflowError):
        document.total_session_tokens = 0

    # ADR-002 Workstream 1 ("Branch status and lifecycle"): translated
    # through nodes_by_id, same as every other cross-node reference above -
    # a missing/stale/deleted-before-save reference is silently treated as
    # "no deliverable marked" rather than aborting the load. The kind_by_
    # new_id check (found by adversarial review) mirrors SceneDocument.
    # set_final_deliverable's own chat-kind-only validation - without it, a
    # malformed/hand-edited save file pointing this at a non-chat node would
    # load successfully and violate that invariant for the rest of the
    # session, since this path (unlike the live setter) has no SceneError
    # to raise against.
    raw_final_id = chat_data.get("final_deliverable_node_id")
    if raw_final_id and str(raw_final_id) in nodes_by_id:
        final_new_id = nodes_by_id[str(raw_final_id)]
        if kind_by_new_id.get(final_new_id) == "chat":
            document.final_deliverable_node_id = final_new_id

    # The Composer's continuation point, translated and validated exactly
    # like final_deliverable_node_id above: a save written before this key
    # existed, or one naming a missing/non-chat node, leaves it at
    # clear_for_load's None - the next Send starts a fresh root, which is
    # all any load did before - rather than pointing the Composer at a node
    # that is not a chat message.
    raw_last_chat_id = chat_data.get("last_chat_node_id")
    if raw_last_chat_id and str(raw_last_chat_id) in nodes_by_id:
        last_chat_new_id = nodes_by_id[str(raw_last_chat_id)]
        if kind_by_new_id.get(last_chat_new_id) == "chat":
            document.last_chat_node_id = last_chat_new_id
