"""Pinned pure Workflow revisions survive editable workspace round trips."""
from __future__ import annotations

import asyncio
import json
import zipfile
from contextlib import closing
from copy import deepcopy

import pytest

from backend import chat_library, workflow_library_store as store, workspace_archive
from backend.asset_store import store_for
from backend.domain.graph import SceneDocument
from backend.domain.graph_runner import plan_graph_run
from backend.session_load import restore_chat_into_document
from backend.session_save import build_chat_data
from backend.tests.test_workflow_library import example
from backend.workflow import canvas
from backend.workflow.graph_execution import GraphRunExecution
from backend.workflow.graph_steps import adapter_for_step


def _save_pin(path, *, previous=None, name="Pinned copy"):
    with closing(chat_library._connect(path)) as conn, conn:
        kwargs = {} if previous is None else {
            "workflow_id": previous["workflow_id"], "expected_revision": previous["revision"],
        }
        pin = store.save(conn, example(), name=name, **kwargs)
        return pin, store.get(conn, pin["workflow_id"], pin["revision"])


def _run(path, document, node):
    steps = plan_graph_run(document, [node.id])
    assert len(steps) == 1 and steps[0]["status"] == "ready"

    async def resolve(wid, revision):
        with closing(chat_library._connect(path)) as conn:
            return store.get(conn, wid, revision)

    def record(operation, node_ids):
        return document.record_command("runGraphStep", "user", operation,
                                       node_ids=node_ids, run_id="archive-test")

    async def checkpoint():
        return True

    step = steps[0]
    execution = GraphRunExecution(document, None, None, checkpoint, {"runId": "archive-test"},
                                  {node.id: step}, record, 0, workflow_resolver=resolve)
    asyncio.run(adapter_for_step(step).run(execution, step))
    assert step["status"] == "completed", step.get("detail")
    assert step["childRun"]["status"] == "completed"
    assert step["childRun"]["revision"] == canvas.data(node)["document"]["spec"]["revision"]
    assert canvas.data(node)["childRunId"] == step["childRun"]["runId"]
    assert len(step["childRun"]["steps"]) == 1


def _chat(frozen, version):
    return {"title": "Pinned graph", "data": {"nodes": [{
        "node_type": canvas.KIND, "id": "saved-workflow",
        "position": {"x": 0, "y": 0}, "title": "Pinned copy",
        "plugin_state": canvas.new_state(frozen, version),
    }]}}


def _legacy_zip(path, chats):
    """A v1 file written before export checked pins; intentionally bypass writer."""
    index = [{"member": f"chats/{i}.json", "title": chat["title"]} for i, chat in enumerate(chats)]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"formatVersion": 1, "chats": index, "chatCount": len(index)}))
        for entry, chat in zip(index, chats):
            archive.writestr(entry["member"], json.dumps(chat))


def _rows(path):
    with closing(chat_library._connect(path)) as conn:
        return (conn.execute("SELECT * FROM workflow_library ORDER BY workflow_id").fetchall(),
                conn.execute("SELECT * FROM workflow_library_versions ORDER BY workflow_id, version").fetchall())


@pytest.mark.parametrize("externalized", [False, True])
def test_workspace_restores_exact_pins_and_runs_on_a_fresh_installation(tmp_path, externalized):
    source = tmp_path / "source" / "chats.db"
    target = tmp_path / "target" / "chats.db"
    first, frozen = _save_pin(source)
    second, newer = _save_pin(source, previous=first, name="Second")
    unused, _ = _save_pin(source, previous=second, name="Unreferenced")
    _save_pin(source, name="Unrelated")
    target_other, target_frozen = _save_pin(target, name="Destination only")
    with closing(chat_library._connect(source)) as conn, conn:
        store.delete(conn, first["workflow_id"])

    document = SceneDocument()
    for index, (pin, definition) in enumerate(((first, frozen), (first, frozen), (second, newer))):
        node = document.nodes[canvas.insert(document, definition, pin["version"], index * 500, 0)]
        text = ("word " * 2000) if externalized else "original input"
        canvas.configure(document, node, {"input": text}, {}, {})
        if index == 0:
            _run(source, document, node)
    payload = build_chat_data(document, asset_store=store_for(source))
    nodes = [item for item in payload["nodes"] if item["node_type"] == canvas.KIND]
    assert len(nodes) == 3
    assert all(("plugin_state_asset" in item) == externalized for item in nodes)

    archive = tmp_path / "workspace.graphlink"
    workspace_archive.export_archive(archive, [{"title": "Portable", "data": payload}],
                                     live_assets=store_for(source))
    workspace_id = chat_library.get_default_workspace_id(target)
    imported = chat_library.import_workspace_rows_atomically(target, archive, workspace_id)
    before = _rows(target)
    with closing(chat_library._connect(target)) as conn:
        assert store.get(conn, first["workflow_id"], first["revision"]) == frozen
        assert store.get(conn, second["workflow_id"], second["revision"]) == newer
        assert [row["version"] for row in store.history(conn, first["workflow_id"])] == [2, 1]
        with pytest.raises(ValueError, match="not in the library"):
            store.get(conn, unused["workflow_id"], unused["revision"])
        assert store.get(conn, target_other["workflow_id"], target_other["revision"]) == target_frozen
        assert [row["workflow_id"] for row in store.list_library(conn)] == [target_other["workflow_id"]]
        assert conn.execute("SELECT COUNT(*) FROM workflow_presets").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM detached_workflow_runs").fetchone()[0] == 0

    # Repeated imports create graphs, not duplicate or altered revisions.
    again = chat_library.import_workspace_rows_atomically(target, archive, workspace_id)
    assert again != imported and _rows(target) == before
    row, notes, pins = chat_library.load_chat_snapshot(target, imported[0])
    reopened = SceneDocument()
    restore_chat_into_document(reopened, row, notes, pins, asset_store=store_for(target))
    workflow_nodes = [node for node in reopened.nodes.values() if node.kind == canvas.KIND]
    assert len(workflow_nodes) == 3
    assert sorted(canvas.data(node)["version"] for node in workflow_nodes) == [1, 1, 2]
    previously_run = next(node for node in workflow_nodes if canvas.data(node)["lastInputHash"])
    assert canvas.data(previously_run)["document"] == frozen
    canvas.configure(reopened, previously_run, {"input": "fresh destination text"}, {}, {})
    _run(target, reopened, previously_run)
    assert canvas.data(previously_run)["outputs"]["output"]["text"] == "fresh destination text"
    assert plan_graph_run(reopened, [previously_run.id])[0]["status"] == "current"

    # Same-installation control: the original archived family and unused
    # revisions are still byte-for-byte identical after importing.
    source_before = _rows(source)
    chat_library.import_workspace_rows_atomically(source, archive, chat_library.get_default_workspace_id(source))
    assert _rows(source) == source_before


def test_legacy_archive_restores_inline_pin_and_reuses_visible_library_entry(tmp_path):
    source, target = tmp_path / "source" / "chats.db", tmp_path / "target" / "chats.db"
    pin, frozen = _save_pin(source)
    archive = tmp_path / "legacy.graphlink"
    chat = _chat(frozen, pin["version"])
    # The archive loader accepts older nested node lists, too.
    chat["data"] = {"data": {"items": chat["data"]["nodes"]}}
    _legacy_zip(archive, [chat])
    workspace_id = chat_library.get_default_workspace_id(target)
    chat_library.import_workspace_rows_atomically(target, archive, workspace_id)
    with closing(chat_library._connect(target)) as conn:
        assert store.get(conn, pin["workflow_id"], pin["revision"]) == frozen
        assert not store.list_library(conn)
    # On the source installation, an identical visible revision is reused,
    # not archived or renamed as a side effect of the import.
    before = _rows(source)
    chat_library.import_workspace_rows_atomically(source, archive, chat_library.get_default_workspace_id(source))
    assert _rows(source) == before
    with closing(chat_library._connect(source)) as conn:
        assert store.list_library(conn)[0]["workflow_id"] == pin["workflow_id"]


@pytest.mark.parametrize("conflict", ["document", "revision", "newer_visible"])
def test_workspace_refuses_conflicting_library_versions_without_overwriting(tmp_path, conflict):
    path = tmp_path / "chats.db"
    pin, frozen = _save_pin(path)
    incoming = deepcopy(frozen)
    version = pin["version"]
    if conflict == "document":
        incoming["spec"]["name"] = "Different definition"
    else:
        incoming["spec"]["revision"] = "f" * 32
        if conflict == "newer_visible":
            version += 1
    archive = tmp_path / "conflict.graphlink"
    # Include a different missing pin before the conflict: both it and the
    # graph rows must roll back if the destination library disagrees.
    missing, definition = _save_pin(tmp_path / "other" / "chats.db")
    _legacy_zip(archive, [_chat(definition, missing["version"]), _chat(incoming, version)])
    before = _rows(path)
    workspace = chat_library.get_default_workspace_id(path)
    with pytest.raises(ValueError, match="conflicts|latest version"):
        chat_library.import_workspace_rows_atomically(path, archive, workspace)
    assert _rows(path) == before
    assert not chat_library.get_all_chats(path)


@pytest.mark.parametrize("invalid", ["missing_asset", "nonpure", "version", "conflicting_pins"])
def test_invalid_workflow_pin_refuses_export_and_legacy_import(tmp_path, invalid):
    source = tmp_path / "source" / "chats.db"
    target = tmp_path / "target" / "chats.db"
    pin, frozen = _save_pin(source)
    chat = _chat(frozen, pin["version"])
    node = chat["data"]["nodes"][0]
    chats = [chat]
    if invalid == "missing_asset":
        node.pop("plugin_state")
        node["plugin_state_asset"] = {"asset_ref": "a" * 64, "mime_type": "application/json"}
    elif invalid == "nonpure":
        node["plugin_state"]["document"]["spec"]["steps"][0]["adapter"]["side_effect_class"] = "writes"
    elif invalid == "version":
        node["plugin_state"]["version"] = True
    else:
        other = deepcopy(chat)
        other["data"]["nodes"][0]["plugin_state"]["document"]["spec"]["name"] = "Different"
        chats.append(other)
    archive = tmp_path / "invalid.graphlink"
    with pytest.raises(workspace_archive.ArchiveError, match="Workflow"):
        workspace_archive.export_archive(archive, chats, live_assets=store_for(source))
    assert not archive.exists()
    _legacy_zip(archive, chats)
    workspace_id = chat_library.get_default_workspace_id(target)
    with pytest.raises(workspace_archive.ArchiveError, match="Workflow"):
        chat_library.import_workspace_rows_atomically(target, archive, workspace_id)
    assert _rows(target) == ([], [])
    assert not chat_library.get_all_chats(target)


def test_restored_revisions_rollback_with_graph_rows(tmp_path, monkeypatch):
    source, target = tmp_path / "source" / "chats.db", tmp_path / "target" / "chats.db"
    pin, frozen = _save_pin(source)
    archive = tmp_path / "rollback.graphlink"
    workspace_archive.export_archive(archive, [_chat(frozen, pin["version"]), _chat(frozen, pin["version"])])
    workspace_id = chat_library.get_default_workspace_id(target)
    real = chat_library._extract_preview_and_message_count
    count = 0

    def fail_second(data):
        nonlocal count
        count += 1
        if count == 2:
            raise ValueError("synthetic later graph failure")
        return real(data)

    monkeypatch.setattr(chat_library, "_extract_preview_and_message_count", fail_second)
    with pytest.raises(ValueError, match="synthetic"):
        chat_library.import_workspace_rows_atomically(target, archive, workspace_id)
    assert _rows(target) == ([], [])
    assert not chat_library.get_all_chats(target)
