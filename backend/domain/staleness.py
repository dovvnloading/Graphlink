"""Generation-context fingerprints and publish-time downstream staleness.

Only replies with an explicitly captured fingerprint can be out of date.
V2 includes the selected model-visible assistant text, including fenced code.
V1 proofs are compared against the corrected history with their original
digest domain: unchanged prose-only histories keep their hashes, while a
selected answer whose omitted code changes the digest is conservatively
stale. We cannot recover omitted historical code from a v1 digest and never
re-stamp a saved proof. Pre-feature saves with no proof remain unbadged. Both the full snapshot and dirty-patch path compute this once per
publish using a linear parent-map/lineage traversal, not one graph walk per
node. Secondary, reference and association edges do not change ancestry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from backend.domain.node_access import model_message_content
from backend.domain.node_states import ChatState
from backend.domain.structure import is_structural_edge

if TYPE_CHECKING:
    from backend.domain.graph import SceneDocument

_ROOT = hashlib.sha256(b"graphlink/branch-history/v1").digest()


def _bytes_as_json(value: Any) -> dict[str, str]:
    if isinstance(value, (bytes, bytearray)):
        # Hash raw bytes rather than base64-encoding large images on every
        # publish. This is stable across save/load and keeps event-loop
        # work/memory bounded by SHA-256's streaming C implementation.
        return {"bytes_sha256": hashlib.sha256(value).hexdigest()}
    raise TypeError(f"unsupported branch content: {type(value).__name__}")


def _message_input(node) -> bytes:
    """Only model-visible content and branch settings, never layout or IDs."""
    if isinstance(node.state, ChatState):
        # Hash only the selected model-visible projection, not saved
        # alternatives, version indices, or editable generated Code cards.
        content = model_message_content(node)
        fields = (
            "user" if node.state.is_user else "assistant", content,
            node.state.override_provider, node.state.override_model_id, node.state.use_knowledge,
        )
    else:
        # Stray non-chat ancestors appear as assistant messages in
        # chat_branch_history. Preserve the same role/content semantics.
        fields = ("assistant", node.content)
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), default=_bytes_as_json).encode("utf-8")


def _parents(document: SceneDocument) -> dict[str, str]:
    """Explicit primary first, then the first eligible legacy edge.

    This matches preferred_parent_edge for valid graphs but indexes incoming
    edges once instead of scanning every edge for every ancestor, avoiding an
    O(nodes * edges) publish regression.
    """
    chosen: dict[str, str] = {}
    for role in ("primary", "legacy"):
        for edge in document.edges.values():
            if (
                edge.role == role and edge.target not in chosen
                and is_structural_edge(document.nodes, edge)
            ):
                chosen[edge.target] = edge.source
    return chosen


def _reply_digest(
    history_digest: bytes, provider: str | None, model: str | None, knowledge: bool | None,
    *, version: str = "v2",
) -> str:
    route = json.dumps((provider or "", model or "", knowledge), separators=(",", ":")).encode("utf-8")
    domain = b"graphlink/reply/v1\0" if version == "v1" else b"graphlink/reply/v2\0"
    return version + ":" + hashlib.sha256(domain + history_digest + route).hexdigest()


def _immutable_message_signature(node) -> tuple[Any, ...] | None:
    """Cheap key for the inputs _message_input actually reads.

    Plain-text messages use immutable strings and scalar routing settings, so
    their lineage digest can be reused until one of those values (or their
    structural parent digest) changes. Multimodal parts can be edited *inside*
    their list/dicts without a mutator call; never cache those messages.
    This also keeps directly edited/restored nodes correct without relying on
    a perfect dirty-id marking discipline.
    """
    if type(node.content) is not str:
        return None
    if isinstance(node.state, ChatState):
        if type(node.state) is not ChatState:
            return None
        parts = node.state.content_parts
        if parts is not None and (type(parts) is not list or parts):
            return None
        settings = (
            node.state.is_user, node.state.override_provider,
            node.state.override_model_id, node.state.use_knowledge,
        )
        if any(type(value) not in (str, bool, type(None)) for value in settings):
            return None
        content = model_message_content(node)
        if type(content) is not str:
            return None
        return (True, content, *settings)
    return (False, node.content)


def _lineage(
    document: SceneDocument, starts: Iterable[str] | None = None,
) -> tuple[dict[str, bytes], dict[str, str]]:
    parents = _parents(document)
    hashes: dict[str, bytes] = {}
    statuses: dict[str, str] = {}
    affected: dict[str, bool] = {}

    # Iterative parent-first resolution handles very deep chains without
    # recursion limits. Each visited node is hashed at most once per pass.
    # Fingerprint callers need every hash; publishing only needs the paths
    # ending at nodes that can display a staleness badge.
    for node_id in document.nodes if starts is None else starts:
        if node_id in hashes:
            continue
        trail: list[str] = []
        seen: set[str] = set()
        cursor: str | None = node_id
        while cursor in document.nodes and cursor not in hashes and cursor not in seen:
            seen.add(cursor)
            trail.append(cursor)
            cursor = parents.get(cursor)
        if cursor in seen:
            if starts is not None:
                # A malformed cycle's handling depends on the full traversal's
                # original insertion order. Preserve that legacy behavior.
                return _lineage(document)
            # Old malformed saved graphs may contain cycles. Do not invent
            # provenance or loop forever: such a chain stays unbadged.
            for item in trail:
                hashes[item] = _ROOT
                affected[item] = False
            continue

        prior = hashes.get(cursor, _ROOT) if cursor is not None else _ROOT
        upstream_changed = affected.get(cursor, False) if cursor is not None else False
        for item in reversed(trail):
            node = document.nodes[item]
            if (
                isinstance(node.state, ChatState) and not node.state.is_user
                and node.state.reply_history_fingerprint
            ):
                version = "v1" if node.state.reply_history_fingerprint.startswith("v1:") else "v2"
                expected = _reply_digest(
                    prior, node.state.provider, node.state.model, node.state.reply_knowledge_enabled,
                    version=version,
                )
                if expected != node.state.reply_history_fingerprint:
                    statuses[item] = "out_of_date"
                    upstream_changed = True
            elif node.kind != "chat":
                # A derived non-chat node can hang directly off an edited
                # user/assistant message, with no intervening generated
                # reply. Its own creation-time parent history captures that
                # dependency. Existing sessions without a snapshot do not
                # acquire one just because they are published.
                baseline = document.nonchat_upstream_fingerprints.get(item)
                # With its structural parent removed, this node has no
                # live upstream history. A stored baseline alone must not
                # mark an otherwise unchanged orphan as stale.
                if (
                    node.kind != "thinking"
                    and baseline is not None and item in parents
                    and baseline not in ("v1:" + prior.hex(), "v2:" + prior.hex())
                ):
                    upstream_changed = True
                # Thinking is passive content belonging to a reply. A
                # changed input invalidates the reply, not its reasoning card
                # as a separate action requiring manual re-execution.
                if upstream_changed and node.kind != "thinking":
                    statuses[item] = "upstream_changed"

            # A full snapshot and the patch differ both traverse this lineage.
            # Rehash only changed message inputs or descendants of a changed
            # ancestor. The digest itself is unchanged (same SHA-256 inputs).
            # Cache on the node, not on node-id: removing/reloading/replacing a
            # node can never accidentally inherit an old node's hash.
            signature = _immutable_message_signature(node)
            cache = getattr(node, "_staleness_digest_cache", None)
            parent_id = parents.get(item)
            if signature is not None and cache is not None and cache[:3] == (parent_id, prior, signature):
                digest = cache[3]
            else:
                digest = hashlib.sha256(prior + _message_input(node)).digest()
                if signature is not None:
                    node._staleness_digest_cache = (parent_id, prior, signature, digest)
                else:
                    # In-place edits to content_parts must always be visible.
                    node.__dict__.pop("_staleness_digest_cache", None)
            hashes[item] = digest
            affected[item] = upstream_changed
            prior = digest
    return hashes, statuses


def fingerprint_for_reply(
    document: SceneDocument, context_node_id: str,
    provider: str | None, model: str | None, knowledge_enabled: bool,
) -> str:
    """Snapshot the branch ending at the request's last input message.

    This is called at dispatch time (not completion): subsequent edits,
    reparenting, model-pin changes and knowledge-preference changes cannot
    silently rewrite the context that the model actually received.
    """
    return fingerprint_from_history_hashes(
        history_hashes(document), context_node_id, provider, model, knowledge_enabled,
    )


def history_hashes(document: SceneDocument) -> dict[str, bytes]:
    """One parent-first pass for a batch preview; never rehash per reply."""
    hashes, _ = _lineage(document)
    return hashes


def fingerprint_from_history_hashes(
    hashes: dict[str, bytes], context_node_id: str,
    provider: str | None, model: str | None, knowledge_enabled: bool,
) -> str:
    """Stamp a reply from the same once-computed lineage used by single replies."""
    return _reply_digest(hashes.get(context_node_id, _ROOT), provider, model, knowledge_enabled)


def scene_staleness(document: SceneDocument) -> dict[str, str]:
    """Sparse per-node publish statuses; all pre-feature graphs return {}."""
    if not document.nonchat_upstream_fingerprints and not any(
        isinstance(node.state, ChatState) and node.state.reply_history_fingerprint
        for node in document.nodes.values()
    ):
        return {}
    # Only a stamped reply or a non-passive non-chat node can emit a
    # badge. Resolve their ancestry (including unstamped chats and Thinking
    # intermediates), but don't visit unrelated, untracked chat branches.
    # All non-chat badge candidates are included even without their own
    # baseline: an upstream stale reply can invalidate them as well.
    targets = (
        node_id for node_id, node in document.nodes.items()
        if node.kind not in ("chat", "thinking") or (
            isinstance(node.state, ChatState) and not node.state.is_user
            and node.state.reply_history_fingerprint
        )
    )
    _, statuses = _lineage(document, targets)
    return statuses


def capture_nonchat_context(document: SceneDocument, node_id: str) -> None:
    """Record a NEW non-chat node's current structural-parent history once.

    Called when its first structural edge attaches. A saved non-chat node
    restored from before this feature never gets a retroactive baseline.
    New downstream nodes attached after an edit capture the *new* context,
    so they do not inherit a spurious direct-context mismatch.
    """
    node = document.nodes.get(node_id)
    if (
        node is None or node.kind == "chat"
        or node_id in document.nonchat_upstream_fingerprints
    ):
        return
    parents = _parents(document)
    current = parents.get(node_id)
    if current is None:
        return
    seen: set[str] = set()
    path: list[str] = []
    while current in document.nodes and current not in seen:
        seen.add(current)
        path.append(current)
        current = parents.get(current)
    if current in seen:
        return
    digest = _ROOT
    for ancestor_id in reversed(path):
        digest = hashlib.sha256(digest + _message_input(document.nodes[ancestor_id])).digest()
    document.nonchat_upstream_fingerprints[node_id] = "v2:" + digest.hex()
