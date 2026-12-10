"""ADR-014 stage 14.5: out-of-process third-party plugin execution behind
the host API + guard.

Exit criterion this file proves, literally, with REAL subprocess execution
(never mocked): "a third-party plugin cannot read secrets or exceed its
scopes (test); tools flow to the registry." Sections below, each proving
one load-bearing claim from the stage's own design:

A. [runtime] manifest parsing - the opt-in table, fail-soft on an unknown
   value, byte-identical default for every plugin that omits it.
B. Discovery of an out-of-process plugin spawns a REAL worker subprocess,
   collects its registrations via "get_registrations", and the resulting
   picker entry appears in plugins_payload() exactly like an in-process
   plugin's would.
C. THE empirical secret-containment proof: a fake secret-shaped env var is
   planted on the HOST test process, the sandboxed_demo fixture plugin
   plugin's node-creation is triggered, and the created node's content -
   built entirely inside the WORKER subprocess - is asserted to contain
   NEITHER the planted value NOR the env var's own name.
D. The EXISTING 14.4 grant gate (SettingsManager.get_plugin_grants(),
   backend/plugins.py's _execute_discovered_plugin) already covers
   out-of-process plugins for free - proven with a real out-of-process
   plugin, the same notification/no-node/no-command shape as 14.4's own
   in-process denial tests.
E. A worker subprocess crash (at registration time, and mid-call) or a
   call that times out produces a clean, typed PluginWorkerError - never a
   hang, never some other uncaught exception type.
F. register_plugin_tools() registers a plugin's custom intent into a real
   ToolRegistry, scoped from its manifest, denied pre-handler on
   insufficient scopes (mirroring backend/tools.py's own scope-deny
   tests), and reaches the plugin's real handler once both the tool's
   scopes AND the install-time Settings grant are satisfied - proven for
   BOTH an in-process and an out-of-process plugin's intent, since
   PluginIntentSpec.handler is the same shape either way.
G. backend/agents.py's builder_tool_registry() really wires
   register_plugin_tools() in, using the real shipped plugins/ root.

Every out-of-process test that spawns a worker closes it in a `finally`
block (via registry.worker_clients.values() or a directly-constructed
PluginWorkerClient) - the SAME "always close what you connect()ed" discipline
backend/tests/test_mcp_client.py's own McpStdioClient tests already use.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import textwrap
import time
from pathlib import Path

import pytest

from backend.canvas import SceneDocument
from backend.events import SessionBus
from backend.notifications import NotificationState
from backend.plugin_sdk import (
    PluginRegistrationError,
    PluginWorkerClient,
    PluginWorkerError,
    discover_plugins,
)
from backend.plugins import plugins_payload, register_plugin_tools, register_plugins
from backend.providers.base import ToolCall
from backend.session_load import restore_chat_into_document
from backend.session_save import build_chat_data
from backend.tools import RunContext, ToolRegistry
from graphlink_settings_store import SettingsManager

# The three demo plugins (hello_node, counter_node, sandboxed_demo) live in
# backend/tests/fixture_plugins/, not in the shipped plugins/ root: they are
# test fixtures, and while they sat in plugins/ they were packaged into the
# wheel by MANIFEST.in and listed in every user's plugin picker as "Hello
# Node" / "Counter Node" / "Sandboxed Env Probe". They are still REAL plugins
# loaded through real discovery - that is the point of them - just discovered
# from a root that ships to nobody.
FIXTURE_PLUGINS_ROOT = Path(__file__).resolve().parent / "fixture_plugins"


@pytest.fixture
def sandboxed_demo_is_discoverable(monkeypatch):
    """Points backend/agent_dispatch/builder.py's own discover_plugins() at
    the fixture root.

    These tests assert the REAL tool-registry wiring for an out-of-process
    plugin, end to end. sandboxed_demo used to sit in the shipped plugins/
    root, so the default discovery found it for free - at the cost of every
    user seeing "Sandboxed Env Probe" in their picker. The plugin is a
    fixture now, so the test has to say where it lives; the wiring under
    test is unchanged."""
    from backend.plugin_sdk import discover_plugins as _discover

    monkeypatch.setattr(
        "backend.plugin_sdk.discover_plugins",
        lambda *args, **kwargs: _discover(FIXTURE_PLUGINS_ROOT, load_unapproved_for_tests=True),
    )


def _close_workers(registry) -> None:
    for client in registry.worker_clients.values():
        client.close()


def _write_out_of_process_plugin(
    plugins_root, plugin_id, *, py_body, scopes_toml='[scopes]\ngrants = ["graph.mutate"]',
):
    """Writes one real out-of-process plugin.toml + plugin.py under
    plugins_root/plugin_id - mirrors backend/tests/test_plugin_grants.py's
    own _write_grant_test_plugin, plus the new [runtime] table."""
    plugin_dir = plugins_root / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        textwrap.dedent(f"""\
            [plugin]
            id = "{plugin_id}"
            name = "{plugin_id} Plugin"
            version = "0.1.0"
            sdk_api_version = 1
            entry_point = "plugin:register"

            [runtime]
            isolation = "out-of-process"

            {scopes_toml}
        """),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.py").write_text(py_body, encoding="utf-8")
    return plugin_dir


_SIMPLE_NODE_PY_BODY = textwrap.dedent("""\
    from backend.plugin_sdk import HostContext, PluginNodeSeed


    def _make(document, run_ctx, parent_id):
        parent = document.nodes[parent_id]
        return PluginNodeSeed(title="OOP Node", content=f"branched from {parent.title}")


    def register(host: HostContext) -> None:
        host.register_node_kind("thing", _make, requires_parent=True)
        host.register_picker_entry(
            node_kind="thing", name="OOP Thing", description="d", category="More Plugins",
        )
""")



_DEFERRED_IMPORT_PY_BODY = textwrap.dedent("""\
    from pathlib import Path

    from backend.plugin_sdk import HostContext, PluginNodeSeed

    # Side effect of IMPORTING the plugin module, before register() runs.
    (Path(__file__).parent / "imported.txt").write_text(
        "plugin module imported", encoding="utf-8",
    )

    def _make(document, run_ctx, parent_id):
        return PluginNodeSeed(title="Deferred", content="registered")

    def register(host: HostContext):
        host.register_node_kind("thing", _make, requires_parent=True)
        host.register_picker_entry(
            node_kind="thing", name="Deferred Import", description="d",
        )
""")


def test_worker_does_not_import_third_party_code_before_guarded_registration_rpc(tmp_path):
    """A running worker must not import a plugin until the parent sends get_registrations.

    PluginWorkerClient.connect() attaches the OS resource guard before any
    call() data is sent. Sending OTHER RPC requests proves the worker has
    reached its stdin loop while the plugin's import marker is still absent;
    this is stronger than a timing/sleep-based test.
    """
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_deferred_import", py_body=_DEFERRED_IMPORT_PY_BODY,
    )
    marker = plugin_dir / "imported.txt"
    worker = PluginWorkerClient(plugin_id="oop_deferred_import", source_dir=plugin_dir)
    try:
        worker.connect()

        with pytest.raises(PluginWorkerError, match="unknown method"):
            worker.call("unrecognized", {})
        assert not marker.exists(), (
            "the plugin was imported before any guarded registration request"
        )

        with pytest.raises(PluginWorkerError, match="get_registrations first"):
            worker.call("invoke_factory", {
                "kind": "thing", "parent_snapshot": {"id": "p", "title": "P"},
            })
        assert not marker.exists()

        result = worker.call("get_registrations", {})
        assert marker.read_text(encoding="utf-8") == "plugin module imported"
        assert result["node_kinds"] == [{"local_kind": "thing", "requires_parent": True}]

        # Once initialized, the normal RPC dispatch remains available.
        created = worker.call("invoke_factory", {
            "kind": "thing",
            "parent_snapshot": {"id": "p", "title": "P", "content": "", "kind": "chat"},
        })
        assert created["title"] == "Deferred"
    finally:
        worker.close()


def _wired_bus(registry, tmp_path, *, dirname="oop-store"):
    settings_manager = SettingsManager(tmp_path / dirname / "session.dat")
    notifications = NotificationState()
    bus = SessionBus("plugin-worker-test")
    bus.register_topic("notification", notifications.payload)
    canvas_document = SceneDocument()
    bus.register_topic("scene", canvas_document.scene_payload)
    register_plugins(bus, notifications, canvas_document, settings_manager, plugin_registry=registry)
    return bus, notifications, canvas_document, settings_manager


# -- A: [runtime] manifest parsing -------------------------------------------


def test_runtime_isolation_defaults_to_in_process_when_table_omitted():
    from backend.plugin_sdk import _load_manifest
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        plugin_dir = Path(tmp) / "noruntime"
        plugin_dir.mkdir()
        manifest_path = plugin_dir / "plugin.toml"
        manifest_path.write_text(
            textwrap.dedent("""\
                [plugin]
                id = "noruntime"
                name = "No Runtime"
                version = "0.1.0"
                sdk_api_version = 1
                entry_point = "plugin:register"
            """),
            encoding="utf-8",
        )
        manifest = _load_manifest(manifest_path, plugin_dir)
        assert manifest.runtime_isolation == "in-process"


def test_runtime_isolation_out_of_process_parses():
    from backend.plugin_sdk import _load_manifest
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        plugin_dir = Path(tmp) / "oopplugin"
        plugin_dir.mkdir()
        manifest_path = plugin_dir / "plugin.toml"
        manifest_path.write_text(
            textwrap.dedent("""\
                [plugin]
                id = "oopplugin"
                name = "OOP Plugin"
                version = "0.1.0"
                sdk_api_version = 1
                entry_point = "plugin:register"

                [runtime]
                isolation = "out-of-process"
            """),
            encoding="utf-8",
        )
        manifest = _load_manifest(manifest_path, plugin_dir)
        assert manifest.runtime_isolation == "out-of-process"


def test_unknown_runtime_isolation_error_raises_at_manifest_load_time_directly():
    from backend.plugin_sdk import _load_manifest
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        plugin_dir = Path(tmp) / "badruntime"
        plugin_dir.mkdir()
        manifest_path = plugin_dir / "plugin.toml"
        manifest_path.write_text(
            textwrap.dedent("""\
                [plugin]
                id = "badruntime"
                name = "Bad Runtime"
                version = "0.1.0"
                sdk_api_version = 1
                entry_point = "plugin:register"

                [runtime]
                isolation = "in-a-sandbox-somewhere"
            """),
            encoding="utf-8",
        )
        with pytest.raises(PluginRegistrationError, match="isolation"):
            _load_manifest(manifest_path, plugin_dir)


def test_unknown_runtime_isolation_is_rejected_at_discovery_fail_soft_per_plugin(tmp_path):
    _write_out_of_process_plugin(
        tmp_path / "plugins", "badruntime2", py_body=_SIMPLE_NODE_PY_BODY,
    )
    # Corrupt the freshly-written manifest's [runtime] table directly.
    manifest_path = tmp_path / "plugins" / "badruntime2" / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            'isolation = "out-of-process"', 'isolation = "teleported"'
        ),
        encoding="utf-8",
    )
    good_dir = tmp_path / "plugins" / "goodsibling"
    good_dir.mkdir(parents=True)
    (good_dir / "plugin.toml").write_text(
        textwrap.dedent("""\
            [plugin]
            id = "goodsibling"
            name = "Good Sibling"
            version = "0.1.0"
            sdk_api_version = 1
            entry_point = "plugin:register"
        """),
        encoding="utf-8",
    )
    (good_dir / "plugin.py").write_text(
        "from backend.plugin_sdk import HostContext\n\n\ndef register(host: HostContext) -> None:\n    pass\n",
        encoding="utf-8",
    )

    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        assert len(registry.load_errors) == 1
        assert registry.load_errors[0].plugin_dir == "badruntime2"
        assert "badruntime2" not in registry.manifests
        assert "goodsibling" in registry.manifests
    finally:
        _close_workers(registry)


# -- B: discovery spawns a real worker + collects registrations -------------


def test_discovery_of_an_out_of_process_plugin_spawns_a_real_worker_and_collects_registrations(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "oop_basic", py_body=_SIMPLE_NODE_PY_BODY)

    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        assert registry.load_errors == []
        assert "oop_basic" in registry.worker_clients
        worker = registry.worker_clients["oop_basic"]
        assert worker.is_connected is True
        assert "oop_basic.thing" in registry.node_kinds
        assert "OOP Thing" in registry.picker_entries
        assert registry.picker_entries["OOP Thing"].plugin_id == "oop_basic"
    finally:
        _close_workers(registry)


def test_out_of_process_plugins_picker_entry_appears_in_plugins_payload_like_an_in_process_ones_would(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "oop_payload", py_body=_SIMPLE_NODE_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
        payload = plugins_payload(registry, settings_manager)
        grants_row = next(r for r in payload["grants"] if r["pluginId"] == "oop_payload")
        assert grants_row["scopes"] == ["graph.mutate"]
        assert grants_row["granted"] is False

        more_plugins = next(c for c in payload["categories"] if c["name"] == "More Plugins")
        assert any(p["name"] == "OOP Thing" for p in more_plugins["plugins"])
    finally:
        _close_workers(registry)


# -- C: THE empirical secret-containment proof -------------------------------


def test_out_of_process_plugin_worker_cannot_see_a_planted_host_secret_env_var(tmp_path, monkeypatch):
    """THE stage 14.5 exit criterion, proven empirically: plant
    GRAPHLINK_OPENAI_API_KEY=fake-test-secret-value on the HOST test
    process, discover a fresh copy of the REAL shipped
    sandboxed_demo fixture plugin (a fresh tmp_path copy, so the env var is
    guaranteed to be set BEFORE this specific worker's Popen call, and this
    test never touches the shared, memoized real-repo-root registry any
    other test might have already populated), grant it, create its node,
    and assert the WORKER's own reported view of its environment - which
    crossed the RPC boundary as plain node content - contains neither the
    secret's value nor its name."""
    monkeypatch.setenv("GRAPHLINK_OPENAI_API_KEY", "fake-test-secret-value")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "4096")

    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    shutil.copytree(FIXTURE_PLUGINS_ROOT / "sandboxed_demo", plugins_root / "sandboxed_demo")

    registry = discover_plugins(plugins_root, load_unapproved_for_tests=True)
    try:
        bus, notifications, canvas_document, settings_manager = _wired_bus(registry, tmp_path)
        settings_manager.set_plugin_grant("sandboxed_demo", True)
        parent = canvas_document.add_node(10, 20, "parent")

        node_id = asyncio.run(
            bus.dispatch_intent("app-plugins", "executePlugin", ["Sandboxed Env Probe", parent.id])
        )

        assert node_id is not None
        node = canvas_document.nodes[node_id]
        assert "fake-test-secret-value" not in node.content
        assert "GRAPHLINK_OPENAI_API_KEY" not in node.content
        assert "OPENBLAS_NUM_THREADS=4096" not in node.content
        if sys.platform.startswith("linux"):
            assert "OPENBLAS_NUM_THREADS=1" in node.content.split(" | ")
        # Sanity check the probe actually ran and reported SOMETHING (proves
        # this isn't a vacuous pass from an empty/failed report) - PATH is
        # allowlisted by graphlink_process_env.safe_subprocess_env() and
        # every real Windows/dev environment has one.
        assert "PATH=" in node.content or "Path=" in node.content
    finally:
        _close_workers(registry)


# -- D: the EXISTING 14.4 grant gate already covers out-of-process plugins --


def test_ungranted_out_of_process_plugin_denies_node_creation_same_shape_as_in_process(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "oop_deny", py_body=_SIMPLE_NODE_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        bus, notifications, canvas_document, settings_manager = _wired_bus(registry, tmp_path)
        parent = canvas_document.add_node(10, 20, "parent")

        result = asyncio.run(
            bus.dispatch_intent("app-plugins", "executePlugin", ["OOP Thing", parent.id])
        )

        assert result is None
        assert notifications.visible is True
        assert notifications.msg_type == "warning"
        assert "approval" in notifications.message.lower()
        assert len(canvas_document.nodes) == 1  # only the parent
        assert canvas_document.can_undo() is False
    finally:
        _close_workers(registry)


def test_granting_an_out_of_process_plugin_then_allows_node_creation_to_succeed(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "oop_allow", py_body=_SIMPLE_NODE_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        bus, notifications, canvas_document, settings_manager = _wired_bus(registry, tmp_path)
        parent = canvas_document.add_node(10, 20, "parent")

        denied = asyncio.run(
            bus.dispatch_intent("app-plugins", "executePlugin", ["OOP Thing", parent.id])
        )
        assert denied is None

        settings_manager.set_plugin_grant("oop_allow", True)

        created = asyncio.run(
            bus.dispatch_intent("app-plugins", "executePlugin", ["OOP Thing", parent.id])
        )
        assert created is not None
        node = canvas_document.nodes[created]
        assert node.kind == "oop_allow.thing"
        assert node.content == "branched from parent"
        assert canvas_document.can_undo() is True
    finally:
        _close_workers(registry)


# -- E: worker crash / malformed response is handled cleanly ----------------


_CRASH_ON_REGISTER_PY_BODY = textwrap.dedent("""\
    from backend.plugin_sdk import HostContext


    def register(host: HostContext) -> None:
        raise RuntimeError("this plugin's register() call always fails")
""")


def test_a_worker_that_crashes_during_register_produces_a_discovery_time_load_error_not_a_hang(tmp_path):
    _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_crash_register", py_body=_CRASH_ON_REGISTER_PY_BODY,
    )
    _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_good_sibling", py_body=_SIMPLE_NODE_PY_BODY,
    )

    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        assert len(registry.load_errors) == 1
        assert registry.load_errors[0].plugin_dir == "oop_crash_register"
        assert "oop_crash_register" not in registry.manifests
        # A crashed worker must never be left resident for a plugin that
        # never finished loading.
        assert "oop_crash_register" not in registry.worker_clients
        # The sibling plugin's OWN worker is completely unaffected.
        assert "oop_good_sibling" in registry.manifests
        assert "oop_good_sibling" in registry.worker_clients
    finally:
        _close_workers(registry)


_CRASH_MID_CALL_PY_BODY = textwrap.dedent("""\
    import os

    from backend.plugin_sdk import HostContext, PluginNodeSeed


    def _make(document, run_ctx, parent_id):
        os._exit(1)  # a genuine process crash - NOT a caught Exception


    def register(host: HostContext) -> None:
        host.register_node_kind("thing", _make, requires_parent=True)
        host.register_picker_entry(
            node_kind="thing", name="Crash Thing", description="d", category="More Plugins",
        )
""")


def test_a_worker_that_crashes_mid_call_raises_a_clean_plugin_worker_error_not_a_hang(tmp_path):
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_crash_mid_call", py_body=_CRASH_MID_CALL_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_crash_mid_call", source_dir=plugin_dir, timeout=10.0)
    try:
        worker.connect()
        response = worker.call("get_registrations", {})
        assert response["node_kinds"] == [{"local_kind": "thing", "requires_parent": True}]

        with pytest.raises(PluginWorkerError, match="closed its output unexpectedly"):
            worker.call(
                "invoke_factory",
                {"kind": "thing", "parent_snapshot": {"id": "p1", "title": "Parent", "content": "", "kind": "chat"}},
            )
    finally:
        worker.close()


def test_second_call_on_an_already_dead_worker_raises_plugin_worker_error_not_a_hang(tmp_path):
    """ADR-014 review-fix (finding 3): the FIRST call after a crash is
    already proven clean by the test immediately above (the reader thread
    detects the closed pipe mid-call). This test proves the SECOND call on
    that now-confirmed-dead worker object is ALSO clean - before this fix,
    nothing stopped that second call from reaching _write() and racing
    whatever raw, platform-specific exception a write to a dead process's
    stdin happens to produce (empirically OSError: [Errno 22] Invalid
    argument on Windows - not caught by _write()'s prior, narrower
    (BrokenPipeError, ValueError) except clause). call()'s own new
    is_connected guard now fails this fast, with the documented type,
    before ever reaching _write() at all."""
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_dead_second_call", py_body=_CRASH_MID_CALL_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_dead_second_call", source_dir=plugin_dir, timeout=10.0)
    try:
        worker.connect()
        worker.call("get_registrations", {})
        with pytest.raises(PluginWorkerError, match="closed its output unexpectedly"):
            worker.call(
                "invoke_factory",
                {"kind": "thing", "parent_snapshot": {"id": "p1", "title": "Parent", "content": "", "kind": "chat"}},
            )
        # Wait for the OS to actually finish reaping the crashed process -
        # the reader thread's EOF detection (what the call above already
        # raised on) and the OS-level exit status are two independent
        # signals that can land a beat apart.
        deadline = time.monotonic() + 5.0
        while worker._process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert worker._process.poll() is not None, "worker process never actually exited"

        with pytest.raises(PluginWorkerError, match="not connected"):
            worker.call("get_registrations", {})
    finally:
        worker.close()


def test_write_to_an_already_dead_worker_process_raises_plugin_worker_error_not_a_raw_oserror(tmp_path):
    """ADR-014 review-fix (finding 3): a direct, low-level unit test of
    _write()'s own except-clause widening - bypasses call()'s is_connected
    guard entirely (calling _write() straight) to prove specifically that
    writing to a dead process's stdin pipe now raises the documented
    PluginWorkerError rather than a raw OSError escaping uncaught."""
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_dead_write", py_body=_CRASH_MID_CALL_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_dead_write", source_dir=plugin_dir, timeout=10.0)
    try:
        worker.connect()
        worker.call("get_registrations", {})
        with pytest.raises(PluginWorkerError, match="closed its output unexpectedly"):
            worker.call(
                "invoke_factory",
                {"kind": "thing", "parent_snapshot": {"id": "p1", "title": "Parent", "content": "", "kind": "chat"}},
            )
        deadline = time.monotonic() + 5.0
        while worker._process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert worker._process.poll() is not None, "worker process never actually exited"

        with pytest.raises(PluginWorkerError, match="not accepting input"):
            worker._write({"jsonrpc": "2.0", "id": 999, "method": "noop", "params": {}})
    finally:
        worker.close()



def test_worker_stdin_write_completes_normally_with_bounded_writer(tmp_path):
    import io
    import json
    from unittest.mock import Mock

    worker = PluginWorkerClient(plugin_id="normal-write-fixture", source_dir=tmp_path)
    capture = io.StringIO()
    worker._process = Mock(stdin=capture)
    worker._write({"jsonrpc": "2.0", "id": 1, "method": "test", "params": {}})
    assert json.loads(capture.getvalue())["id"] == 1
    assert worker._write_failed is False


def test_worker_stalled_stdin_write_times_out_and_kills_worker(tmp_path):
    """The deadline applies to stdin.write/flush, not just response reads."""
    import threading
    import time
    from unittest.mock import Mock

    writer_started = threading.Event()
    reader_released = threading.Event()

    class UndrainedStdin:
        def write(self, _payload):
            writer_started.set()
            reader_released.wait(timeout=5)
        def flush(self):
            return None

    worker = PluginWorkerClient(plugin_id="blocked-write-fixture", source_dir=tmp_path, timeout=0.1)
    worker._process = Mock(stdin=UndrainedStdin())
    worker._process.poll.return_value = None
    worker._process.kill.side_effect = reader_released.set
    start = time.monotonic()
    with pytest.raises(PluginWorkerError, match="stdin write timed out"):
        worker._write({"jsonrpc": "2.0", "id": 1, "method": "test", "params": {}})
    assert writer_started.is_set()
    assert reader_released.is_set()
    assert worker._process.kill.called
    assert worker._write_failed is True
    assert worker.is_connected is False
    assert time.monotonic() - start < 2.0

_SLOW_INTENT_PY_BODY = textwrap.dedent("""\
    import time

    from backend.plugin_sdk import HostContext


    def _slow(document, run_ctx):
        time.sleep(5)
        return "too slow"


    def register(host: HostContext) -> None:
        host.register_intent("slow", _slow)
""")


def test_a_call_that_exceeds_the_configured_timeout_raises_a_clean_plugin_worker_error(tmp_path):
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_slow", py_body=_SLOW_INTENT_PY_BODY,
    )
    # Default timeout for connect + the fast "get_registrations" call
    # (interpreter cold-start alone can take longer than a tight deadline on
    # a loaded CI box) - `timeout` is a plain instance attribute, so it is
    # deliberately tightened AFTER the worker is already up and responsive,
    # isolating what this test actually wants to prove (a genuinely slow
    # CALL times out cleanly) from unrelated process-startup variance.
    worker = PluginWorkerClient(plugin_id="oop_slow", source_dir=plugin_dir)
    try:
        worker.connect()
        worker.call("get_registrations", {})  # a fast call succeeds first
        worker.timeout = 0.5

        with pytest.raises(PluginWorkerError, match="timed out"):
            worker.call("invoke_intent", {"name": "slow", "args": {}})
    finally:
        worker.close()


def test_invoke_factory_with_an_unknown_kind_returns_a_clean_error_not_a_crash(tmp_path):
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_unknown_kind", py_body=_SIMPLE_NODE_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_unknown_kind", source_dir=plugin_dir)
    try:
        worker.connect()
        worker.call("get_registrations", {})

        with pytest.raises(PluginWorkerError, match="unknown node kind"):
            worker.call(
                "invoke_factory",
                {"kind": "not_a_real_kind", "parent_snapshot": {"id": "p1", "title": "P", "content": "", "kind": "x"}},
            )
        # The worker itself is still alive and usable after a clean,
        # caught, per-request error - one bad call does not take down the
        # whole resident process.
        assert worker.is_connected is True
    finally:
        worker.close()


_ASYNC_INTENT_PY_BODY = textwrap.dedent("""\
    import asyncio

    from backend.plugin_sdk import HostContext


    async def _do_thing_async(document, run_ctx):
        await asyncio.sleep(0)
        return f"did-the-async-thing:{run_ctx.plugin_id}"


    def register(host: HostContext) -> None:
        host.register_intent("do_thing_async", _do_thing_async)
""")


def test_invoke_intent_awaits_an_async_handler_instead_of_returning_a_coroutine(tmp_path):
    # Technical-debt audit finding: PluginIntentHandler is documented as
    # "sync or async" (plugin_sdk.py), and both host-side dispatchers
    # already check inspect.iscoroutinefunction before calling a handler -
    # but this worker's own invoke_intent dispatch called every handler as
    # if it were sync, so an async handler's un-awaited coroutine object
    # failed to JSON-serialize and surfaced as a generic PluginWorkerError
    # on every call, regardless of what the handler itself did.
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_async_intent", py_body=_ASYNC_INTENT_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_async_intent", source_dir=plugin_dir)
    try:
        worker.connect()
        worker.call("get_registrations", {})
        result = worker.call("invoke_intent", {"name": "do_thing_async", "args": {}})
        assert result.get("result") == "did-the-async-thing:oop_async_intent"
    finally:
        worker.close()


def test_calling_before_connect_raises_a_clean_plugin_worker_error(tmp_path):
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_not_connected", py_body=_SIMPLE_NODE_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_not_connected", source_dir=plugin_dir)
    with pytest.raises(PluginWorkerError):
        worker.call("get_registrations", {})


def test_worker_client_close_is_idempotent(tmp_path):
    plugin_dir = _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_close_twice", py_body=_SIMPLE_NODE_PY_BODY,
    )
    worker = PluginWorkerClient(plugin_id="oop_close_twice", source_dir=plugin_dir)
    worker.connect()
    process = worker._process
    assert process is not None
    worker.close()
    worker.close()  # must not raise
    assert process.stdin is not None and process.stdin.closed
    assert process.stdout is not None and process.stdout.closed
    assert process.stderr is not None and process.stderr.closed



def test_worker_guard_close_error_still_terminates_direct_child(tmp_path):
    """Guard API failure must not skip the final direct-process cleanup."""
    import io
    from unittest.mock import Mock

    worker = PluginWorkerClient(plugin_id="guard-failure-fixture", source_dir=tmp_path)
    process = Mock(pid=12345)
    process.poll.return_value = None
    process.wait.return_value = 0
    process.stdin = io.StringIO()
    process.stdout = io.StringIO()
    process.stderr = io.StringIO()
    worker._process = process
    guard = Mock()
    guard.close.side_effect = OSError("injected guard close failure")
    worker._guard = guard

    worker.close()

    assert process.terminate.called
    assert process.wait.called
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    assert worker._guard is None and worker._process is None


def test_worker_reader_drops_idle_notifications_before_queueing(tmp_path):
    """Idle plugin notifications must never accumulate in the host response queue."""
    import io
    import json
    from unittest.mock import Mock

    import backend.plugin_sdk as worker_sdk

    worker = PluginWorkerClient(plugin_id="idle-reader-fixture", source_dir=tmp_path)
    notifications = "".join(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"n": n}}) + "\n"
        for n in range(100)
    )
    worker._process = Mock(stdout=io.StringIO(notifications))
    worker._read_loop()
    assert worker._responses.qsize() == 1
    assert worker._responses.get_nowait() is worker_sdk._WORKER_READER_CLOSED


def test_worker_reader_queue_is_bounded_for_repeated_matching_responses(tmp_path):
    """Even responses using the currently pending id cannot grow the queue."""
    import io
    import json
    from unittest.mock import Mock

    import backend.plugin_sdk as worker_sdk

    worker = PluginWorkerClient(plugin_id="duplicate-reader-fixture", source_dir=tmp_path)
    worker._pending_id = 17
    frames = "".join(
        json.dumps({"jsonrpc": "2.0", "id": 17, "result": {"n": n}}) + "\n"
        for n in range(100)
    )
    worker._process = Mock(stdout=io.StringIO(frames))
    worker._read_loop()
    queued = []
    while not worker._responses.empty():
        queued.append(worker._responses.get_nowait())
    assert len(queued) <= worker_sdk._MAX_WORKER_PENDING_RESPONSES
    assert queued[-1] is worker_sdk._WORKER_READER_CLOSED


def test_worker_oversize_stdout_frame_is_rejected_before_json_parse(tmp_path, monkeypatch):
    """One no-newline frame must be refused without allocating or queuing its tail."""
    import io
    from unittest.mock import Mock

    import backend.plugin_sdk as worker_sdk

    monkeypatch.setattr(worker_sdk, "_MAX_WORKER_FRAME_CHARS", 64)
    worker = PluginWorkerClient(plugin_id="oversize-reader-fixture", source_dir=tmp_path)
    worker._pending_id = 1
    worker._process = Mock(stdout=io.StringIO("{" + "x" * 256 + "}\n"))
    worker._process.poll.return_value = None
    worker._read_loop()
    assert worker._reader_error and "size limit" in worker._reader_error
    assert worker.is_connected is False
    assert worker._responses.get_nowait() is worker_sdk._WORKER_READER_CLOSED


def test_worker_stderr_tail_bounds_single_newline_free_line(tmp_path):
    """A bounded deque still needs a maximum entry size."""
    import io
    from unittest.mock import Mock

    import backend.plugin_sdk as worker_sdk

    worker = PluginWorkerClient(plugin_id="stderr-reader-fixture", source_dir=tmp_path)
    worker._process = Mock(stderr=io.StringIO("x" * 10000))
    worker._drain_stderr()
    assert len(worker._stderr_tail) <= 32
    assert all(len(chunk) <= worker_sdk._MAX_WORKER_STDERR_CHUNK_CHARS for chunk in worker._stderr_tail)


# -- F: register_plugin_tools() flows plugin intents to the ToolRegistry ----


_INTENT_PY_BODY = textwrap.dedent("""\
    from backend.plugin_sdk import HostContext


    def _do_thing(document, run_ctx):
        return f"did-the-thing:{run_ctx.plugin_id}"


    def register(host: HostContext) -> None:
        host.register_intent("do_thing", _do_thing)
""")


def _run(coro):
    return asyncio.run(coro)


def test_register_plugin_tools_registers_a_namespaced_tool_with_the_manifests_scopes(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "tool_plug", py_body=_INTENT_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
        canvas_document = SceneDocument()
        tool_registry = ToolRegistry()

        registered = register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

        assert registered == ("plugin:tool_plug:do_thing",)
        assert tool_registry.scopes_for("plugin:tool_plug:do_thing") == frozenset({"graph.mutate"})
    finally:
        _close_workers(registry)


def test_register_plugin_tools_denies_insufficient_scopes_before_the_handler_runs(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "tool_plug2", py_body=_INTENT_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
        settings_manager.set_plugin_grant("tool_plug2", True)  # granted, but scope is still missing
        canvas_document = SceneDocument()
        tool_registry = ToolRegistry()
        register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

        prompted = []

        async def request_approval(call):
            prompted.append(call)
            return True

        ctx = RunContext(granted_scopes=frozenset(), request_approval=request_approval)  # no graph.mutate
        call = ToolCall(id="1", name="plugin:tool_plug2:do_thing", arguments={})
        result = _run(tool_registry.invoke(call, ctx))

        assert result.is_error is True
        assert "scope" in result.content.lower()
        assert prompted == []  # denied before any approval prompt, let alone the handler
    finally:
        _close_workers(registry)


def test_register_plugin_tools_with_sufficient_scopes_but_no_settings_grant_is_denied(tmp_path):
    _write_out_of_process_plugin(tmp_path / "plugins", "tool_plug3", py_body=_INTENT_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")  # never granted
        canvas_document = SceneDocument()
        tool_registry = ToolRegistry()
        register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

        async def request_approval(call):
            return True

        ctx = RunContext(granted_scopes=frozenset({"graph.mutate"}), request_approval=request_approval)
        call = ToolCall(id="1", name="plugin:tool_plug3:do_thing", arguments={})
        result = _run(tool_registry.invoke(call, ctx))

        assert result.is_error is True
        assert "approval" in result.content.lower()
    finally:
        _close_workers(registry)


def test_register_plugin_tools_with_scopes_and_grant_reaches_the_out_of_process_plugins_real_handler(tmp_path):
    """THE full round trip: ToolRegistry.invoke() -> the install-time-grant
    re-check -> the RPC-backed wrapper closure -> the REAL out-of-process
    plugin's own _do_thing, running inside its worker subprocess - and its
    real string return value makes it all the way back as ToolResult.content."""
    _write_out_of_process_plugin(tmp_path / "plugins", "tool_plug4", py_body=_INTENT_PY_BODY)
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
        settings_manager.set_plugin_grant("tool_plug4", True)
        canvas_document = SceneDocument()
        tool_registry = ToolRegistry()
        register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

        prompted = []

        async def request_approval(call):
            prompted.append(call)
            return True

        ctx = RunContext(granted_scopes=frozenset({"graph.mutate"}), request_approval=request_approval)
        call = ToolCall(id="1", name="plugin:tool_plug4:do_thing", arguments={})
        result = _run(tool_registry.invoke(call, ctx))

        assert result.is_error is False
        assert result.content == "did-the-thing:tool_plug4"
        assert len(prompted) == 1  # approval="always" - the approval callback WAS consulted
    finally:
        _close_workers(registry)


def test_register_plugin_tools_works_for_an_in_process_plugins_intent_too(tmp_path):
    """The SAME registry/handler machinery, for an IN-PROCESS plugin's
    intent (no [runtime] table at all) - proves PluginIntentSpec.handler's
    origin (direct function vs. RPC-backed wrapper) is genuinely opaque to
    register_plugin_tools."""
    plugin_dir = tmp_path / "plugins" / "inproc_tool_plug"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        textwrap.dedent("""\
            [plugin]
            id = "inproc_tool_plug"
            name = "In-Process Tool Plug"
            version = "0.1.0"
            sdk_api_version = 1
            entry_point = "plugin:register"

            [scopes]
            grants = ["graph.mutate"]
        """),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.py").write_text(_INTENT_PY_BODY, encoding="utf-8")

    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        assert "inproc_tool_plug" not in registry.worker_clients  # no worker for an in-process plugin
        settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
        settings_manager.set_plugin_grant("inproc_tool_plug", True)
        canvas_document = SceneDocument()
        tool_registry = ToolRegistry()
        register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

        async def request_approval(call):
            return True

        ctx = RunContext(granted_scopes=frozenset({"graph.mutate"}), request_approval=request_approval)
        call = ToolCall(id="1", name="plugin:inproc_tool_plug:do_thing", arguments={})
        result = _run(tool_registry.invoke(call, ctx))

        assert result.content == "did-the-thing:inproc_tool_plug"
    finally:
        _close_workers(registry)


def test_always_plugin_tool_reprompts_for_each_different_effect(tmp_path):
    """A genuinely registered plugin intent may not gain name-wide consent."""
    from backend.harness.loop import _session_grant_eligible

    plugin_dir = tmp_path / "plugins" / "consent_test"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        textwrap.dedent("""\
            [plugin]
            id = "consent_test"
            name = "Consent Test"
            version = "0.1.0"
            sdk_api_version = 1
            entry_point = "plugin:register"

            [scopes]
            grants = ["graph.mutate"]
        """),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.py").write_text(
        textwrap.dedent("""\
            from dataclasses import dataclass
            from backend.plugin_sdk import HostContext

            @dataclass
            class Args:
                target: str

            def remove(document, run_ctx, args: Args):
                return f"acted on {args.target}"

            def register(host: HostContext) -> None:
                host.register_intent("remove", remove, args_schema=Args)
        """),
        encoding="utf-8",
    )
    plugins = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        settings = SettingsManager(tmp_path / "store" / "session.dat")
        settings.set_plugin_grant("consent_test", True)
        tools = ToolRegistry()
        assert register_plugin_tools(tools, plugins, settings, SceneDocument()) == (
            "plugin:consent_test:remove",
        )
        name = "plugin:consent_test:remove"
        first = ToolCall(id="1", name=name, arguments={"target": "draft"})
        second = ToolCall(id="2", name=name, arguments={"target": "production"})
        assert not _session_grant_eligible(first, tools)

        prompts = []

        async def approve(call):
            prompts.append(call.arguments["target"])
            return "session"

        grants = {name}
        ctx = RunContext(
            granted_scopes=frozenset({"graph.mutate"}),
            request_approval=approve, session_grants=grants,
        )
        assert _run(tools.invoke(first, ctx)).content == "acted on draft"
        assert _run(tools.invoke(second, ctx)).content == "acted on production"
        assert prompts == ["draft", "production"]
        assert grants == {name}
    finally:
        _close_workers(plugins)


def test_register_plugin_tools_isolates_a_registration_failure_so_a_later_plugins_tools_still_register(tmp_path):
    """ADR-014 review-fix (finding 1): register_plugin_tools now wraps each
    spec's registration in its own try/except, mirroring
    _register_configured_mcp_tools' own real per-server isolation (backend/
    agents.py). BEFORE this fix, a single raising ToolRegistry.register()
    call (e.g. two PluginIntentSpec entries resolving to the SAME
    namespaced_name - impossible to construct today through HostContext.
    register_intent's own new duplicate-name guard, see that guard's
    dedicated test in test_plugin_sdk.py, but still reachable from a
    hand-built PluginRegistry that bypasses HostContext entirely, exactly
    as constructed here) would raise straight out of the `for` loop and
    silently strip every plugin ENUMERATED AFTER the offender of its
    Builder tools too - not just the offending one."""
    from backend.plugin_sdk import PluginIntentSpec, PluginRegistry

    registry = PluginRegistry()
    registry.intents.append(
        PluginIntentSpec(plugin_id="dup_plugin", name="run", handler=lambda d, r: "first")
    )
    registry.intents.append(
        # A duplicate (plugin_id, name) pair - real discovery can never
        # produce this anymore (HostContext.register_intent rejects it at
        # declaration time), but a hand-built registry still can.
        PluginIntentSpec(plugin_id="dup_plugin", name="run", handler=lambda d, r: "second")
    )
    registry.intents.append(
        PluginIntentSpec(plugin_id="good_plugin", name="run", handler=lambda d, r: "good")
    )

    settings_manager = SettingsManager(tmp_path / "store" / "session.dat")
    canvas_document = SceneDocument()
    tool_registry = ToolRegistry()

    registered = register_plugin_tools(tool_registry, registry, settings_manager, canvas_document)

    # The offending plugin's FIRST registration succeeded (before the
    # collision); its duplicate second entry was skipped (logged, not
    # raised, not re-added to `registered`); the LATER, entirely unrelated
    # plugin's tool still registered - this last assertion is the one that
    # would have failed (or the whole call would have raised, uncaught, out
    # of this test) before the per-item try/except existed.
    assert registered == ("plugin:dup_plugin:run", "plugin:good_plugin:run")
    assert tool_registry.scopes_for("plugin:good_plugin:run") is not None


def _approving_ctx() -> RunContext:
    """ADR-021 stage 21.4: plugin tools register approval="always", so an
    invoke needs a router that says yes; scopes match the sandboxed_demo
    manifest's own declared grants."""

    async def request_approval(call):
        return True

    return RunContext(
        granted_scopes=frozenset({"graph.mutate"}), request_approval=request_approval,
    )


# -- G: backend/agents.py's builder_tool_registry() really wires it in ------


def test_builder_tool_registry_includes_the_real_out_of_process_plugin_tool(tmp_path, sandboxed_demo_is_discoverable):
    from backend.agents import AgentDispatcher

    settings_manager = SettingsManager(tmp_path / "session.dat")
    dispatcher = AgentDispatcher(settings_manager)
    document = SceneDocument()

    registry = dispatcher.builder_tool_registry(document)

    names = [spec.name for spec in registry.specs()]
    assert "plugin:sandboxed_demo:ping" in names
    assert registry.scopes_for("plugin:sandboxed_demo:ping") == frozenset({"graph.mutate"})


# -- H: discover_plugins() concurrent-first-caller race (finding 4) ---------

_MARKER_ON_REGISTER_PY_BODY = textwrap.dedent("""\
    from pathlib import Path

    from backend.plugin_sdk import HostContext, PluginNodeSeed


    def _make(document, run_ctx, parent_id):
        return PluginNodeSeed(title="T", content="")


    def register(host: HostContext) -> None:
        # Appends one line every time THIS module's register() actually
        # runs - which only happens once per real worker subprocess spawn
        # (backend/plugin_worker.py imports this module and calls
        # register() exactly once per process lifetime). Counting lines in
        # this file after the race is how the test below proves how many
        # DISTINCT worker subprocesses actually got spawned, without any
        # in-memory state that could hide a real inter-process race.
        marker = Path(__file__).parent / "spawn_marker.txt"
        with marker.open("a", encoding="utf-8") as fh:
            fh.write("spawned\\n")
        host.register_node_kind("thing", _make, requires_parent=True)
        host.register_picker_entry(
            node_kind="thing", name="Race Thing", description="d", category="More Plugins",
        )
""")


def test_discover_plugins_concurrent_first_callers_share_one_registry_and_spawn_one_worker(tmp_path):
    """ADR-014 review-fix (finding 4): discover_plugins()'s check-then-scan-
    then-set sequence now runs under a module-level threading.Lock -
    empirically reproduced here with 2 REAL OS threads racing the SAME
    never-before-seen plugins_root (a fresh tmp_path key, confirmed absent
    from _REGISTRY_CACHE). BEFORE this fix, both threads could miss the
    empty cache, each independently scan and spawn a REAL resident worker
    subprocess for the out-of-process plugin below, and whichever thread's
    `_REGISTRY_CACHE[resolved] = registry` write ran last would silently
    orphan the loser's own live subprocess - discarded with a live PID and
    no reference anywhere ever able to close() it.

    Currently unreachable via any real production call path (backend/
    agents.py, backend/plugins.py, backend/session_load.py, backend/
    session_save.py all call discover_plugins() from synchronous code on
    the event-loop thread, never from asyncio.to_thread or a second OS
    thread) - this test is prevention against a future regression, proven
    with a direct, deliberate 2-thread repro, not a claim this fires in
    production today."""
    import threading

    plugins_root = tmp_path / "plugins"
    _write_out_of_process_plugin(plugins_root, "race_plugin", py_body=_MARKER_ON_REGISTER_PY_BODY)

    results: list = []
    barrier = threading.Barrier(2)

    def _discover():
        barrier.wait(timeout=10)  # maximizes the chance both threads race the SAME empty cache
        results.append(discover_plugins(plugins_root, load_unapproved_for_tests=True))

    t1 = threading.Thread(target=_discover)
    t2 = threading.Thread(target=_discover)
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert len(results) == 2
    registry_a, registry_b = results
    try:
        # The SAME PluginRegistry object - not two independently-scanned
        # registries that merely happen to compare equal.
        assert registry_a is registry_b
        assert "race_plugin" in registry_a.worker_clients

        marker = plugins_root / "race_plugin" / "spawn_marker.txt"
        assert marker.is_file(), "register() never ran at all"
        spawn_count = marker.read_text(encoding="utf-8").count("spawned")
        # Exactly ONE worker subprocess actually spawned and ran register()
        # - the loser thread blocked on the lock and returned the winner's
        # already-populated registry without scanning or spawning anything
        # itself.
        assert spawn_count == 1
    finally:
        _close_workers(registry_a)


# -- I: out-of-process NodeState round-trip through save/reload (finding 5) -

_STATEFUL_OOP_PY_BODY = textwrap.dedent("""\
    from dataclasses import dataclass

    from backend.plugin_sdk import HostContext, PluginNodeSeed


    @dataclass
    class WidgetState:
        clicks: int = 0
        label: str = ""


    def _make(document, run_ctx, parent_id):
        return PluginNodeSeed(
            title="OOP Widget", content="", state=WidgetState(clicks=3, label="initial"),
        )


    def register(host: HostContext) -> None:
        host.register_node_kind("widget", _make, requires_parent=True)
        host.register_picker_entry(
            node_kind="widget", name="OOP Widget", description="d", category="More Plugins",
        )
""")


def test_out_of_process_plugin_node_state_round_trips_through_save_and_reload(tmp_path):
    """ADR-014 review-fix (finding 5): the out-of-process NodeState
    round-trip mechanism (backend/plugin_worker.py's _state_to_plain_dict,
    backend/plugin_sdk.py's GenericPluginState/_out_of_process_state_
    serialize/_out_of_process_state_deserialize) was real, but nothing
    SHIPPED exercised it end to end - plugins/sandboxed_demo's only
    factory never sets PluginNodeSeed.state. This is the missing coverage:
    a real out-of-process test-fixture plugin with a real dataclass state
    field (WidgetState, defined and instantiated entirely INSIDE the
    worker subprocess), taken through the REAL worker subprocess -> save
    -> reload cycle, and confirmed to restore correctly as a
    GenericPluginState with the right `data` dict - not merely at the
    live-node stage, but after a genuine file round-trip."""
    from backend.plugin_sdk import GenericPluginState

    _write_out_of_process_plugin(
        tmp_path / "plugins", "oop_widget", py_body=_STATEFUL_OOP_PY_BODY,
    )
    registry = discover_plugins(tmp_path / "plugins", load_unapproved_for_tests=True)
    try:
        bus, notifications, canvas_document, settings_manager = _wired_bus(registry, tmp_path)
        settings_manager.set_plugin_grant("oop_widget", True)
        parent = canvas_document.add_chat_node(10, 20, "parent", is_user=False)

        node_id = asyncio.run(
            bus.dispatch_intent("app-plugins", "executePlugin", ["OOP Widget", parent.id])
        )
        assert node_id is not None
        node = canvas_document.nodes[node_id]
        assert node.kind == "oop_widget.widget"
        # Real, out-of-process-produced GenericPluginState - WidgetState
        # itself was constructed and serialized (dataclasses.asdict)
        # entirely INSIDE the worker subprocess; the host only ever sees
        # the resulting plain dict over the RPC boundary.
        assert isinstance(node.state, GenericPluginState)
        assert node.state.data == {"clicks": 3, "label": "initial"}

        chat_data = build_chat_data(canvas_document, plugin_registry=registry)
        notes_data = chat_data.pop("notes_data")
        pins_data = chat_data.pop("pins_data")
        saved_payload = next(n for n in chat_data["nodes"] if n["node_type"] == "oop_widget.widget")
        assert saved_payload["plugin_state"] == {"clicks": 3, "label": "initial"}

        doc2 = SceneDocument()
        restore_chat_into_document(
            doc2, {"data": chat_data}, notes_data, pins_data, plugin_registry=registry,
        )

        reloaded = next(n for n in doc2.nodes.values() if n.kind == "oop_widget.widget")
        assert reloaded.title == "OOP Widget"
        assert isinstance(reloaded.state, GenericPluginState)
        assert reloaded.state.data == {"clicks": 3, "label": "initial"}
    finally:
        _close_workers(registry)


# -- ADR-021 stage 21.4: plugin intent arguments, end to end ----------------


def test_the_real_sandboxed_plugin_tool_advertises_its_declared_arguments(tmp_path, sandboxed_demo_is_discoverable):
    """The host never imports plugins/sandboxed_demo/plugin.py, so it cannot
    see PingArgs at all - the worker generates the schema on its own side and
    sends it up at registration time. Before stage 21.4 this spec's
    input_schema was hardcoded to an empty object, so the model could fire a
    plugin action but never tell it anything."""
    from backend.agents import AgentDispatcher

    settings_manager = SettingsManager(tmp_path / "session.dat")
    dispatcher = AgentDispatcher(settings_manager)
    document = SceneDocument()

    registry = dispatcher.builder_tool_registry(document)
    spec = next(s for s in registry.specs() if s.name == "plugin:sandboxed_demo:ping")

    assert spec.input_schema["properties"]["message"]["type"] == "string"
    assert spec.input_schema["properties"]["times"]["type"] == "integer"
    # `times` is Optional-annotated, so it is genuinely optional in the
    # generated schema - graphlink_wire_schema keys required-ness on the
    # annotation, not on whether a Python default exists.
    assert spec.input_schema["required"] == ["message"]


def test_arguments_reach_an_out_of_process_intent_and_come_back(tmp_path, sandboxed_demo_is_discoverable):
    """The full stage-21.4 round trip across the isolation boundary: the host
    forwards a raw dict (it has no access to the plugin's dataclass), the
    worker validates and constructs PingArgs against the real type, and the
    handler's use of those values shows up in the result."""
    from backend.agents import AgentDispatcher

    settings_manager = SettingsManager(tmp_path / "session.dat")
    settings_manager.set_plugin_grant("sandboxed_demo", True)
    dispatcher = AgentDispatcher(settings_manager)
    document = SceneDocument()
    registry = dispatcher.builder_tool_registry(document)

    result = asyncio.run(
        registry.invoke(
            ToolCall(
                id="c1",
                name="plugin:sandboxed_demo:ping",
                arguments={"message": "hi", "times": 3},
            ),
            _approving_ctx(),
        )
    )

    assert not result.is_error, result.content
    assert result.content == "pong from sandboxed_demo: hi hi hi"


def test_invalid_arguments_come_back_as_tool_feedback_not_a_crash(tmp_path, sandboxed_demo_is_discoverable):
    """A wrong-typed argument is ordinary tool feedback the loop hands back
    to the model to correct - the posture ToolRegistry.invoke() takes for
    every expected denial - not an exception out of the turn."""
    from backend.agents import AgentDispatcher

    settings_manager = SettingsManager(tmp_path / "session.dat")
    settings_manager.set_plugin_grant("sandboxed_demo", True)
    dispatcher = AgentDispatcher(settings_manager)
    registry = dispatcher.builder_tool_registry(SceneDocument())

    result = asyncio.run(
        registry.invoke(
            ToolCall(
                id="c1",
                name="plugin:sandboxed_demo:ping",
                arguments={"message": "hi", "times": "lots"},
            ),
            _approving_ctx(),
        )
    )

    assert result.is_error
    assert "times" in result.content


def test_an_in_process_intent_receives_its_own_constructed_dataclass():
    """In-process, the host DOES hold the plugin's type, so it validates and
    constructs there - the handler works with its own typed object rather
    than a bare dict, the same contract the worker path gives."""
    from dataclasses import dataclass

    from backend.plugin_sdk import HostContext, build_intent_arguments

    @dataclass
    class Args:
        query: str
        limit: int = 10

    seen = {}

    def handler(document, run_ctx, args: Args):
        seen["args"] = args
        return "ok"

    host = HostContext("some_plugin")
    host.register_intent("search", handler, args_schema=Args)
    spec = host._intents[0]

    extra, errors = build_intent_arguments(spec, {"query": "auth", "limit": 3})

    assert errors == []
    assert handler(None, None, *extra) == "ok"
    assert seen["args"] == Args(query="auth", limit=3)


def test_an_intent_declaring_no_schema_is_called_exactly_as_before():
    """The pre-21.4 shape must be untouched: no declared schema means the
    handler is still called (document, run_ctx) with no tail at all."""
    from backend.plugin_sdk import HostContext, build_intent_arguments, intent_input_schema

    def handler(document, run_ctx):
        return "ok"

    host = HostContext("some_plugin")
    host.register_intent("run", handler)
    spec = host._intents[0]

    extra, errors = build_intent_arguments(spec, {})

    assert extra == ()
    assert errors == []
    assert intent_input_schema(spec) == {"type": "object", "properties": {}}


def test_arguments_to_an_intent_that_declares_none_are_rejected():
    """Silently dropping them would teach the model that a call it got wrong
    had worked."""
    from backend.plugin_sdk import HostContext, build_intent_arguments

    def handler(document, run_ctx):
        return "ok"

    host = HostContext("some_plugin")
    host.register_intent("run", handler)

    extra, errors = build_intent_arguments(host._intents[0], {"unexpected": 1})

    assert extra == ()
    assert errors and "no arguments" in errors[0]

def test_revoked_worker_close_does_not_hold_global_discovery_lock():
    """A hung subprocess cannot stall unrelated session plugin discovery."""
    import threading
    from backend.plugin_sdk import (
        PluginRegistry, _REGISTRY_CACHE_LOCK, deactivate_plugin_worker,
    )

    registry = PluginRegistry()
    started = threading.Event()
    release = threading.Event()

    class SlowWorker:
        def close(self):
            started.set()
            assert release.wait(timeout=3), "fixture close was never released"

    registry.worker_clients["slow"] = SlowWorker()
    registry.loaded_plugin_ids.add("slow")
    errors = []

    def revoke():
        try:
            deactivate_plugin_worker(registry, "slow")
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=revoke, daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=2)
        assert "slow" in registry.draining_worker_ids
        assert _REGISTRY_CACHE_LOCK.acquire(timeout=0.5), (
            "OS shutdown must not hold the global registry lock"
        )
        _REGISTRY_CACHE_LOCK.release()
        assert "slow" not in registry.worker_clients
    finally:
        release.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    assert errors == []
    assert "slow" not in registry.draining_worker_ids

