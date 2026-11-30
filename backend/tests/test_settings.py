"""Settings dialog topic tests (Qt-removal plan R2.5d, extended R7.4a)."""

import asyncio
import threading

import ollama
import pytest
from graphlink_settings_store import SettingsManager

import api_provider
import graphlink_task_config as config
import backend.settings as settings_module
import backend.api.intents_settings_api_provider as intents_settings_api_provider_module
import backend.api.intents_settings_llama_cpp as intents_settings_llama_cpp_module
import backend.api.intents_settings_ollama as intents_settings_ollama_module
from backend import native_dialogs
from backend.events import SessionBus
from backend.notifications import NotificationState
from backend.settings import _mcp_servers_for_wire, register_settings, settings_payload


@pytest.fixture
def manager(tmp_path):
    return SettingsManager(tmp_path / "session.dat")


class Recorder:
    def __init__(self):
        self.messages = []

    async def send_json(self, data):
        self.messages.append(data)


def test_settings_payload_shape_matches_generated_validator_shape(manager):
    payload = settings_payload(manager)
    assert set(payload) == {
        "showTokenCounter",
        "enableSystemPrompt",
        "notificationPreferences",
        "githubTokenConfigured",
        "secretsEncryptedAtRest",
        "logLevel",
        "autoModelPolicy",
        "theme",
        "hasCompletedOnboarding",
        "knowledgeEmbeddingSource",
        "knowledgeEmbeddingModel",
        "knowledgeCloudProvider",
        "knowledgeCloudOptIn",
    }


def test_settings_payload_reflects_real_manager_defaults(manager):
    payload = settings_payload(manager)
    # R8a: the token counter overlay is off by default - opt-in, not opt-out.
    assert payload["showTokenCounter"] is False
    assert payload["enableSystemPrompt"] is True
    assert payload["githubTokenConfigured"] is False
    assert set(payload["notificationPreferences"]) == set(SettingsManager.NOTIFICATION_TYPES)
    assert payload["logLevel"] == "INFO"
    # ADR-018 stage 18.4: "cheapest-capable" by default.
    assert payload["autoModelPolicy"] == "cheapest-capable"
    # ADR-012 stage 12.2: "system" by default - defers to prefers-color-scheme.
    assert payload["theme"] == "system"


def test_settings_never_imports_qt():
    # A plain `assert "PySide6" not in sys.modules` is only meaningful in a
    # process where nothing else has imported PySide6 - running under the
    # full repo-wide pytest suite, sys.modules could otherwise already be
    # contaminated by an unrelated test collected earlier in the same
    # process, regardless of what this module itself imports (graphlink_app/
    # 's own Qt widget tests were one such source before that package was
    # deleted outright in the Qt-removal cutover; a fresh subprocess is the
    # only check immune to whatever else the process has imported by then,
    # not just to that one retired source). Only a fresh subprocess importing
    # ONLY backend.settings actually answers "does this transitively pull in
    # Qt".
    import subprocess
    import sys as _sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [_sys.executable, "-c", "import backend.settings, sys; assert 'PySide6' not in sys.modules"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_register_settings_publishes_active_section_alongside_manager_state(manager):
    bus = SessionBus("settings-test")
    register_settings(bus, manager)

    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.publish("app-settings"))
    payload = recorder.messages[0]["payload"]
    assert payload["activeSection"] == "general"


def test_set_active_section_intent_updates_only_local_ui_state(manager):
    bus = SessionBus("settings-active-section-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setActiveSection", ["integrations"]))
    payload = recorder.messages[-1]["payload"]
    assert payload["activeSection"] == "integrations"


def test_set_show_token_counter_intent(manager):
    bus = SessionBus("settings-token-counter-test")
    register_settings(bus, manager)

    # Default is now False - assert the intent actually flips state (True is
    # the meaningful direction to prove; False-on-False would be a no-op
    # that could pass even if the setter never ran at all).
    assert manager.get_show_token_counter() is False
    asyncio.run(bus.dispatch_intent("app-settings", "setShowTokenCounter", [True]))
    assert manager.get_show_token_counter() is True

    asyncio.run(bus.dispatch_intent("app-settings", "setShowTokenCounter", [False]))
    assert manager.get_show_token_counter() is False


def test_set_enable_system_prompt_intent(manager):
    bus = SessionBus("settings-system-prompt-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setEnableSystemPrompt", [False]))
    assert manager.get_enable_system_prompt() is False


# -- ADR-016 stage 16.1: log-level setting -------------------------------


def test_get_log_level_defaults_to_info(manager):
    assert manager.get_log_level() == "INFO"


def test_set_log_level_persists_and_rejects_unknown_levels(manager):
    manager.set_log_level("DEBUG")
    assert manager.get_log_level() == "DEBUG"

    manager.set_log_level("not-a-real-level")
    assert manager.get_log_level() == "DEBUG"  # unchanged, not overwritten with garbage


def test_set_log_level_intent_persists_and_applies_live(manager):
    import logging

    bus = SessionBus("settings-log-level-test")
    register_settings(bus, manager)
    root_level_before = logging.getLogger().level
    try:
        asyncio.run(bus.dispatch_intent("app-settings", "setLogLevel", ["DEBUG"]))
        assert manager.get_log_level() == "DEBUG"
        assert logging.getLogger().level == logging.DEBUG
    finally:
        logging.getLogger().setLevel(root_level_before)


# -- ADR-012 stage 12.2: theme setting -----------------------------------


def test_get_theme_defaults_to_system(manager):
    assert manager.get_theme() == "system"


def test_set_theme_persists_and_rejects_unknown_themes(manager):
    manager.set_theme("dark")
    assert manager.get_theme() == "dark"

    manager.set_theme("not-a-real-theme")
    assert manager.get_theme() == "dark"  # unchanged, not overwritten with garbage


def test_set_theme_intent_persists_and_republishes(manager):
    bus = SessionBus("settings-theme-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setTheme", ["light"]))
    assert manager.get_theme() == "light"


def test_set_notification_preference_intent_updates_a_single_type(manager):
    bus = SessionBus("settings-notification-pref-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setNotificationPreference", ["warning", False]))
    prefs = manager.get_notification_preferences()
    assert prefs["warning"] is False
    # Untouched types keep their default - a single-field update, not a
    # wholesale replace.
    assert prefs["info"] is True


def test_set_github_token_intent_persists_and_reports_configured(manager):
    bus = SessionBus("settings-github-token-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setGithubToken", ["ghp_abc123"]))
    assert manager.get_github_token() == "ghp_abc123"
    payload = settings_payload(manager)
    assert payload["githubTokenConfigured"] is True
    # Write-only: the payload never carries the raw token value.
    assert "ghp_abc123" not in payload.values()


def test_clear_github_token_intent(manager):
    bus = SessionBus("settings-github-token-clear-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setGithubToken", ["ghp_abc123"]))
    asyncio.run(bus.dispatch_intent("app-settings", "clearGithubToken", []))
    assert manager.get_github_token() == ""
    assert settings_payload(manager)["githubTokenConfigured"] is False


# -- R7.3: SettingsManager.schema_version (graphlink_settings_store.py) - ported
# -- from graphlink_app/tests/test_schema_version.py's own Qt-free class.
# -- Its sibling TestChatPayloadSchemaVersion is NOT ported here: it exercises
# -- graphlink_scene.ChatScene/graphlink_session.serializers.SceneSerializer,
# -- both Qt-tainted with no backend/ equivalent to test against.


def test_a_fresh_settings_file_has_the_current_schema_version(manager):
    assert manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION


def test_an_old_settings_file_without_schema_version_is_backfilled(tmp_path):
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(json.dumps({"show_token_counter": True}), encoding="utf-8")

    old_manager = SettingsManager(state_file)

    # Backfilled in memory immediately, the same as every other pre-existing
    # key here (show_token_counter, ...) - none of those write back to disk
    # until the next explicit set_*() call either, so schema_version
    # matching that existing pattern is correct, not a gap.
    assert old_manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION

    old_manager.set_show_token_counter(False)  # any setter call persists the whole (now-backfilled) state
    assert json.loads(state_file.read_text(encoding="utf-8"))["schema_version"] == SettingsManager.CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize(
    "corrupt_schema_version",
    [None, "not-a-version", [1], {"major": 1}, True],
)
def test_a_non_numeric_schema_version_is_backfilled_not_crashed_on(tmp_path, corrupt_schema_version):
    # REVIEW-FIX regression: none of the dict migrations touch
    # 'schema_version' itself, so a syntactically-valid-JSON but non-numeric
    # value (a disk-level bit flip, or a hand-edited session.dat - a
    # scenario this exact code region's own comments already anticipate)
    # passed straight through to the `<` comparison, which raised an
    # uncaught TypeError and took down SettingsManager.__init__ - and the
    # whole app at boot - with no self-heal path. A non-numeric value must
    # be treated the same as a missing one: backfilled to
    # CURRENT_SCHEMA_VERSION, not a crash. (True is included even though it
    # is technically an int subclass - it isn't a real version number
    # either.)
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(
        json.dumps({"schema_version": corrupt_schema_version, "show_token_counter": True}),
        encoding="utf-8",
    )

    manager = SettingsManager(state_file)  # must not raise

    assert manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION
    manager.set_show_token_counter(False)  # persists the now-backfilled state
    assert json.loads(state_file.read_text(encoding="utf-8"))["schema_version"] == SettingsManager.CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize("corrupt_root", ["[]", '"just a string"', "42", "null", "true"])
def test_a_non_object_settings_file_is_treated_as_corrupt_not_crashed_on(tmp_path, corrupt_root):
    # SECURITY-FIX: json.load returns a non-dict for a syntactically valid
    # file whose root is a list/string/number/null - the migrations then do
    # `key in state` / `state[key] = ...` and raise TypeError, which
    # _load_state's except (JSONDecodeError/UnicodeDecodeError/IOError only)
    # does NOT catch, crashing the app at boot on every launch. A wrong-
    # typed root is corruption and must take the backup-and-replace path.
    state_file = tmp_path / "session.dat"
    state_file.write_text(corrupt_root, encoding="utf-8")

    manager = SettingsManager(state_file)  # must not raise

    assert manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION
    # A .corrupted-* backup of the bad file is left behind, same as for
    # unparseable bytes.
    assert any(p.name.startswith("session.dat.corrupted") for p in tmp_path.iterdir())


def test_a_non_dict_api_models_field_does_not_crash_the_migration(tmp_path):
    # SECURITY-FIX: migration_002 did dict(state.get("api_models", {}) or {}),
    # which raised ValueError for a non-empty list ("dictionary update
    # sequence element #0 has length N"), escaping _load_state uncaught.
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(json.dumps({"api_models": ["gpt-4", "gpt-5"]}), encoding="utf-8")

    manager = SettingsManager(state_file)  # must not raise

    # The wrong-typed field falls back to an empty models dict rather than
    # crashing, and the store is usable.
    assert isinstance(manager.get_api_models(), dict)


# -- ADR-009 stage 9.1: scattered `if 'field' not in state` backfills refactored
# -- into an explicit, ordered migration chain (graphlink_migrations.
# -- run_dict_migrations). These are before/after equivalence tests: loading an
# -- OLD-shape state dict through the new chain must land on exactly what the
# -- old scattered-if-check code produced, not just "doesn't crash".


def test_migration_chain_backfills_baseline_fields_to_documented_defaults(tmp_path):
    import json

    state_file = tmp_path / "session.dat"
    # A genuinely old file: only two of the ~35 migration-"1" (baseline)
    # fields present, everything else - including schema_version itself -
    # absent, the same shape a pre-schema-version session.dat had.
    state_file.write_text(
        json.dumps({"api_provider": "Anthropic", "current_mode": "API Endpoint"}),
        encoding="utf-8",
    )

    manager = SettingsManager(state_file)

    # Values that were already present survive untouched...
    assert manager.get_api_provider() == "Anthropic"
    assert manager.get_current_mode() == "API Endpoint"
    # ...and every missing baseline field lands on exactly the default
    # _create_initial_state() documents for a brand-new file - the retired
    # scattered if-check chain and the new migration chain must agree byte
    # for byte on these.
    assert manager.get_show_token_counter() is False
    assert manager.get_ollama_chat_model() == ""
    assert manager.get_ollama_scanned_models() == []
    assert manager.get_llama_cpp_n_ctx() == 4096
    assert manager.get_llama_cpp_n_gpu_layers() == 0
    assert manager.get_llama_cpp_n_threads() == 0
    assert manager.get_api_base_url() == "https://api.openai.com/v1"
    assert manager.get_openai_key() == ""
    assert manager.get_enable_system_prompt() is True
    assert manager.get_update_notifications_enabled() is False
    assert manager.get_notification_preferences() == {
        notification_type: True for notification_type in SettingsManager.NOTIFICATION_TYPES
    }
    assert manager.get_update_status_message() == "Automatic update checks are off."
    assert manager.get_update_status_level() == "info"
    assert manager.get_update_available() is False
    assert manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION


def test_migration_chain_applies_in_order_across_multiple_version_boundaries(tmp_path):
    # A file old enough to predate every version boundary at once: no
    # schema_version, no api_provider/api_models (migration "1", baseline),
    # no api_models_by_provider (migration "2") or
    # api_model_catalog_by_provider (migration "3"), and the pre-R8a 2-value
    # reasoning "mode" instead of the graded "level" (migration "4").
    #
    # api_provider is deliberately OMITTED (not just left at its default)
    # rather than set explicitly, so this test actually proves ordering, not
    # just presence: migration "2"'s api_models_by_provider default is keyed
    # by state['api_provider'] - which exists in the working dict ONLY
    # because migration "1" already ran and backfilled it earlier in the
    # SAME chain application. If the runner applied these out of order (or a
    # future edit reordered the migrations dict), this would key
    # api_models_by_provider by "" or crash instead of landing on the
    # documented "OpenAI-Compatible" default.
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(
        json.dumps({
            "ollama_reasoning_mode": "Quick",
            "llama_cpp_reasoning_mode": "Thinking",
        }),
        encoding="utf-8",
    )

    manager = SettingsManager(state_file)

    # Migration "1" backfilled api_provider to its documented default...
    assert manager.get_api_provider() == "OpenAI-Compatible"
    # ...and migration "2" read that freshly-backfilled value (not a
    # missing/blank one) when it built api_models_by_provider - asserted
    # directly against the stored dict's own key, not through get_api_models'
    # provider-defaulting fallback, which would pass even if the key were
    # wrong.
    assert set(manager.state["api_models_by_provider"].keys()) == {"OpenAI-Compatible"}
    assert manager.state["api_models_by_provider"]["OpenAI-Compatible"] == {}
    # Migration "3" backfilled the empty catalog table.
    assert manager.get_api_model_catalog("OpenAI-Compatible") == []
    # Migration "4" faithfully translated the legacy 2-value mode fields
    # (Quick -> off, Thinking -> high), added the 3 new cloud fields, and
    # removed the retired legacy keys - and its own mcp_servers backfill
    # (added later, no version bump of its own - see that migration's
    # docstring) still ran too.
    assert manager.get_ollama_reasoning_level() == "off"
    assert manager.get_llama_cpp_reasoning_level() == "high"
    assert manager.get_anthropic_reasoning_level() == "off"
    assert manager.get_gemini_reasoning_level() == "off"
    assert manager.get_openai_reasoning_level() == "off"
    assert manager.get_mcp_servers() == []
    assert manager.get_schema_version() == SettingsManager.CURRENT_SCHEMA_VERSION

    assert "ollama_reasoning_mode" not in manager.state
    assert "llama_cpp_reasoning_mode" not in manager.state


def test_migration_chain_is_a_no_op_on_an_already_current_freshly_created_file(tmp_path):
    # Pin for the eager-save timing this refactor had to preserve
    # (test_migration_does_not_rewrite_when_nothing_needs_migrating in
    # test_backend_secrets_at_rest.py already covers the on-disk mtime side
    # of this from a fresh file; this covers the in-memory signal the
    # refactor derives that from) - re-running every migration function
    # against a dict _create_initial_state() already fully populated must
    # change nothing at all, not even incidentally.
    state_file = tmp_path / "session.dat"
    SettingsManager(state_file)  # creates the file fresh
    on_disk_after_create = state_file.read_text(encoding="utf-8")

    SettingsManager(state_file)  # second load - every migration is a no-op

    assert state_file.read_text(encoding="utf-8") == on_disk_after_create


# -- ADR-007 stage 7.5: MCP server configuration -----------------------------


def test_get_mcp_servers_defaults_to_an_empty_list(manager):
    assert manager.get_mcp_servers() == []


def test_a_pre_7_5_settings_file_backfills_mcp_servers_to_an_empty_list(tmp_path):
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(json.dumps({"show_token_counter": True}), encoding="utf-8")

    old_manager = SettingsManager(state_file)
    assert old_manager.get_mcp_servers() == []


def test_set_mcp_servers_persists_and_normalizes_a_round_trip(manager):
    manager.set_mcp_servers([
        {
            "name": "fs",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
            "scopes": ["fs.read"],
            "approval": "always",
            "enabled_tools": ["read_file"],
            "enabled": True,
        },
    ])
    servers = manager.get_mcp_servers()
    assert servers[0].pop("id")  # server-assigned, non-empty, but not deterministic
    assert servers == [
        {
            "name": "fs",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
            "scopes": ["fs.read"],
            "approval": "always",
            "enabled_tools": ["read_file"],
            "enabled": True,
            "timeout": 30.0,
            "env": {},
            "transport": "stdio",
            "url": "",
            "headers": {},
        },
    ]

    reloaded = SettingsManager(manager.state_file)
    assert reloaded.get_mcp_servers() == manager.get_mcp_servers()


def test_set_mcp_servers_replaces_the_whole_list_not_a_merge(manager):
    manager.set_mcp_servers([{"name": "fs", "command": "npx"}])
    manager.set_mcp_servers([{"name": "git", "command": "uvx"}])
    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["git"]


def test_set_mcp_servers_drops_an_entry_missing_a_name_or_command(manager):
    manager.set_mcp_servers([
        {"name": "", "command": "npx"},
        {"name": "fs"},  # no command
        {"name": "valid", "command": "npx"},
    ])
    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["valid"]


def test_set_mcp_servers_tolerates_a_non_numeric_timeout_on_one_entry(manager):
    # REVIEW-FIX regression: a non-numeric truthy "timeout" used to raise
    # ValueError out of float() for THIS entry, aborting the whole
    # bulk-replace call and discarding "git"'s valid edit too - contrary to
    # this method's own docstring ("everything else normalized/defaulted").
    manager.set_mcp_servers([
        {"name": "fs", "command": "npx", "timeout": "not-a-number"},
        {"name": "git", "command": "uvx"},
    ])
    servers = manager.get_mcp_servers()
    assert [entry["name"] for entry in servers] == ["fs", "git"]
    # The malformed value is coerced to the same default a missing timeout
    # gets, not dropped or left malformed.
    assert servers[0]["timeout"] == 30.0
    assert servers[1]["timeout"] == 30.0


def test_set_mcp_servers_tolerates_non_iterable_args_on_one_entry(manager):
    # REVIEW-FIX regression: a non-iterable "args" (e.g. an int) used to
    # raise TypeError out of the list comprehension for THIS entry, aborting
    # the whole bulk-replace call and discarding "git"'s valid edit too.
    manager.set_mcp_servers([
        {"name": "fs", "command": "npx", "args": 42},
        {"name": "git", "command": "uvx"},
    ])
    servers = manager.get_mcp_servers()
    assert [entry["name"] for entry in servers] == ["fs", "git"]
    assert servers[0]["args"] == []


def test_get_mcp_servers_tolerates_a_malformed_entry_on_disk_without_dropping_the_rest(tmp_path):
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(
        json.dumps({"mcp_servers": ["not a dict", {"name": "ok", "command": "npx"}, {"command": "no name"}]}),
        encoding="utf-8",
    )
    manager = SettingsManager(state_file)
    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["ok"]


# -- ADR-016 stage 16.2: pricing overrides -----------------------------------


def test_get_pricing_overrides_defaults_to_empty(manager):
    assert manager.get_pricing_overrides() == {}


def test_set_pricing_overrides_persists_and_normalizes_a_round_trip(manager):
    manager.set_pricing_overrides({"My-Custom-Model": {"input": 1.5, "output": 3.0}})
    assert manager.get_pricing_overrides() == {
        "my-custom-model": {"input": 1.5, "output": 3.0},  # lowercased key
    }

    reloaded = SettingsManager(manager.state_file)
    assert reloaded.get_pricing_overrides() == manager.get_pricing_overrides()


def test_set_pricing_overrides_replaces_the_whole_table_not_a_merge(manager):
    manager.set_pricing_overrides({"model-a": {"input": 1.0, "output": 1.0}})
    manager.set_pricing_overrides({"model-b": {"input": 2.0, "output": 2.0}})
    assert set(manager.get_pricing_overrides()) == {"model-b"}


def test_set_pricing_overrides_drops_malformed_entries(manager):
    manager.set_pricing_overrides({
        "": {"input": 1.0, "output": 1.0},  # empty key
        "negative": {"input": -1.0, "output": 1.0},  # negative price
        "not-a-dict": "oops",
        "valid": {"input": 1.0, "output": 2.0},
    })
    assert manager.get_pricing_overrides() == {"valid": {"input": 1.0, "output": 2.0}}


def test_get_pricing_overrides_tolerates_a_malformed_table_on_disk(tmp_path):
    import json

    state_file = tmp_path / "session.dat"
    state_file.write_text(json.dumps({"pricing_overrides": "not a dict"}), encoding="utf-8")
    manager = SettingsManager(state_file)
    assert manager.get_pricing_overrides() == {}


# -- R7.4a: API-provider settings page. New intents on the same "app-settings"
# -- topic: setViewingApiProvider (session-local, mirrors setActiveSection),
# -- loadApiModels/saveApiConfiguration (async, wrap api_provider.py calls via
# -- asyncio.to_thread - monkeypatched below so no real network call happens),
# -- resetApiSettings. Ported/adapted from graphlink_app/tests/
# -- test_settings_bridge_api_page.py's pure-logic assertions (required-task-
# -- per-provider validation, commit-only-on-init-success ordering,
# -- key-never-in-payload invariant) - its QThread-driving TestLoadAvailable
# -- Models tests are NOT ported as-is since there is no QThread here; the
# -- same contract is covered directly via loadApiModels instead.


def _six_task_models(**overrides):
    models = {
        config.TASK_TITLE: "gpt-4o-mini",
        config.TASK_CHAT: "gpt-4o",
        config.TASK_CHART: "gpt-4o",
        config.TASK_IMAGE_GEN: "dall-e-3",
        config.TASK_WEB_VALIDATE: "gpt-4o-mini",
        config.TASK_WEB_SUMMARIZE: "gpt-4o-mini",
    }
    models.update(overrides)
    return models


def test_set_viewing_api_provider_intent_updates_only_local_ui_state(manager):
    bus = SessionBus("settings-viewing-provider-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setViewingApiProvider", [config.API_PROVIDER_ANTHROPIC]))

    payload = recorder.messages[-1]["payload"]
    assert payload["viewingApiProvider"] == config.API_PROVIDER_ANTHROPIC
    # The persisted/active provider is untouched - only Save changes this.
    assert payload["activeApiProvider"] == "OpenAI"


def test_load_api_models_success_persists_catalog_and_publishes_status(manager, monkeypatch):
    # ADR-006 stage 6.5: loadApiModels routes through the state-free
    # list_models_for_config (a throwaway client), never initialize_api -
    # the old mock-API_PROVIDER_TYPE dance for the post-hoc stale-provider
    # guard is gone with the guard itself.
    monkeypatch.setattr(api_provider, "list_models_for_config", lambda *a, **k: ["gpt-4o"])
    bus = SessionBus("settings-load-models-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "sk-test", "https://api.openai.com/v1"]
        )
    )

    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "success"
    assert manager.get_api_model_catalog(config.API_PROVIDER_OPENAI)[0]["model_id"] == "gpt-4o"


def test_load_api_models_failure_sets_error_status_and_does_not_persist(manager, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(api_provider, "list_models_for_config", _boom)
    bus = SessionBus("settings-load-models-error-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    asyncio.run(
        bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "sk-test", "https://x/v1"])
    )

    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "error"
    assert "connection refused" in payload["apiCatalogMessage"]
    assert manager.get_api_model_catalog(config.API_PROVIDER_OPENAI) == []


def test_load_api_models_refreshes_native_gemini_catalog(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(api_provider, "list_models_for_config",
                        lambda *args: calls.append(args) or ["gemini-from-endpoint"])
    bus = SessionBus("settings-load-models-gemini-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setViewingApiProvider", [config.API_PROVIDER_GEMINI]))
    asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_GEMINI, "test-key", ""]))
    assert calls == [(config.API_PROVIDER_GEMINI, "test-key", None)]
    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "success"
    assert payload["apiModelCatalog"][0]["modelId"] == "gemini-from-endpoint"


def test_save_api_configuration_rejects_missing_api_key(manager):
    notifications = NotificationState()
    bus = SessionBus("settings-save-missing-key-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "", _six_task_models()]
        )
    )

    assert manager.get_openai_key() == ""
    assert notifications.msg_type == "warning"
    assert "API Key" in notifications.message


def test_save_api_configuration_replies_with_its_authoritative_outcome(manager, monkeypatch):
    # #1217: the settings form keeps the entered key unless the reply confirms
    # the save; a refusal reply carries the same actionable message.
    notifications = NotificationState()
    bus = SessionBus("settings-save-outcome-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    refused = asyncio.run(bus.dispatch_intent(
        "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "", _six_task_models()]))
    assert refused == {"saved": False, "message": notifications.message}
    unknown = asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", ["Nope", "", "k", {}]))
    assert unknown["saved"] is False

    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    saved = asyncio.run(bus.dispatch_intent(
        "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", _six_task_models()]))
    assert saved == {"saved": True}
    assert "sk-test" not in str(refused) + str(unknown)


def test_save_api_configuration_rejects_missing_required_model(manager):
    notifications = NotificationState()
    bus = SessionBus("settings-save-missing-model-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings",
            "saveApiConfiguration",
            [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", _six_task_models(task_chat="")],
        )
    )

    assert manager.get_openai_key() == ""
    assert notifications.msg_type == "warning"
    assert config.TASK_CHAT in notifications.message


def test_save_api_configuration_anthropic_does_not_require_image_gen_task(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    bus = SessionBus("settings-save-anthropic-test")
    register_settings(bus, manager)

    models = _six_task_models()
    del models[config.TASK_IMAGE_GEN]  # Anthropic doesn't support image generation
    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_ANTHROPIC, "", "sk-ant-test", models]
        )
    )

    assert manager.get_api_provider() == config.API_PROVIDER_ANTHROPIC
    assert manager.get_anthropic_key() == "sk-ant-test"


def test_save_api_configuration_accepts_a_text_only_endpoint_without_an_image_model(manager, monkeypatch):
    # ADR-006 stage 6.5 (H6): TASK_IMAGE_GEN is optional for EVERY provider
    # now, not just Anthropic - a text-only OpenAI-compatible endpoint
    # (vLLM, LM Studio, llama-server) has no image model to offer, and
    # image generation is capability-gated at call time instead
    # (generate_image's own "No image generation model configured" error).
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    notifications = NotificationState()
    bus = SessionBus("settings-save-text-only-endpoint-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    models = _six_task_models()
    del models[config.TASK_IMAGE_GEN]
    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", models]
        )
    )

    assert manager.get_api_provider() == config.API_PROVIDER_OPENAI
    assert manager.get_openai_key() == "sk-test"
    assert notifications.msg_type == "success"


def test_save_api_configuration_does_not_persist_when_provider_init_fails(manager):
    def _boom(*a, **k):
        raise RuntimeError("bad endpoint")

    notifications = NotificationState()
    bus = SessionBus("settings-save-init-fails-test")
    bus.register_topic("notification", notifications.payload)

    import backend.settings as settings_module

    # No monkeypatch fixture at module scope here - patch directly and undo,
    # keeping this test symmetric with the others' monkeypatch(manager)-only
    # signature while still exercising the real failure path.
    original = settings_module.api_provider._build_api_client
    settings_module.api_provider._build_api_client = _boom
    try:
        register_settings(bus, manager, notifications)
        asyncio.run(
            bus.dispatch_intent(
                "app-settings",
                "saveApiConfiguration",
                [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", _six_task_models()],
            )
        )
    finally:
        settings_module.api_provider._build_api_client = original

    assert manager.get_openai_key() == ""  # rejected key must not overwrite the last known-good profile
    assert notifications.msg_type == "error"
    assert "bad endpoint" in notifications.message


def test_save_api_configuration_persists_on_success_and_routes_task_models(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    notifications = NotificationState()
    bus = SessionBus("settings-save-success-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    models = _six_task_models()
    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", models]
        )
    )

    assert manager.get_api_provider() == config.API_PROVIDER_OPENAI
    assert manager.get_openai_key() == "sk-test"
    assert manager.get_api_models(config.API_PROVIDER_OPENAI) == models
    assert api_provider.DEFAULT_RUNTIME.snapshot().api_models == models
    assert notifications.msg_type == "success"
    # ADR-006 stage 6.5: a successful save flips the LIVE provider to this
    # API endpoint, so the persisted mode must follow - previously a restart
    # silently booted back into whatever mode was last persisted.
    assert manager.get_current_mode() == config.MODE_API_ENDPOINT


def test_save_api_configuration_redacts_the_key_from_a_provider_error_message(manager):
    # Regression test: some HTTP client libraries embed request parameters
    # (including a rejected key) in their exception text. The legacy bridge
    # this page replaces redacted for exactly this reason; the original
    # R7.4a port surfaced str(exc) verbatim, re-leaking a "write-only" key
    # through the failure path this page's own module docstring says never
    # happens.
    secret = "sk-should-never-leak"

    def _boom(*a, **k):
        raise RuntimeError(f"401 unauthorized: rejected key '{secret}'")

    import backend.settings as settings_module

    original = settings_module.api_provider._build_api_client
    settings_module.api_provider._build_api_client = _boom
    notifications = NotificationState()
    bus = SessionBus("settings-save-redaction-test")
    bus.register_topic("notification", notifications.payload)
    try:
        register_settings(bus, manager, notifications)
        asyncio.run(
            bus.dispatch_intent(
                "app-settings",
                "saveApiConfiguration",
                [config.API_PROVIDER_OPENAI, "https://x/v1", secret, _six_task_models()],
            )
        )
    finally:
        settings_module.api_provider._build_api_client = original

    assert secret not in notifications.message
    assert "***" in notifications.message


def test_load_api_models_redacts_the_key_from_a_provider_error_message(manager, monkeypatch):
    secret = "sk-should-never-leak-either"

    def _boom(*a, **k):
        raise RuntimeError(f"connection refused for key {secret}")

    monkeypatch.setattr(api_provider, "list_models_for_config", _boom)
    bus = SessionBus("settings-load-redaction-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    asyncio.run(
        bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, secret, "https://x/v1"])
    )

    payload = recorder.messages[-1]["payload"]
    assert secret not in payload["apiCatalogMessage"]
    assert "***" in payload["apiCatalogMessage"]


def test_load_api_models_falls_back_to_the_saved_key_when_the_field_is_blank(manager, monkeypatch):
    # This page never sends the saved key to the client, so an already-
    # configured user opens the dialog with a blank key field. Without a
    # server-side fallback, Load is simply unusable for them - it fails
    # with "API key not configured" while the same payload reports
    # apiKeyConfigured=true. Legacy avoided this by pre-filling the field.
    seen = []
    monkeypatch.setattr(
        api_provider,
        "list_models_for_config",
        lambda provider, key, base_url=None: seen.append(key) or [],
    )
    manager.set_api_settings(config.API_PROVIDER_OPENAI, "https://x/v1", "sk-saved-openai", "", "")
    bus = SessionBus("settings-load-key-fallback-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "", "https://x/v1"]))

    assert seen == ["sk-saved-openai"]


# -- SECURITY-FIX: the stored key must never be sent to a base_url it wasn't
# -- saved against - see load_api_models' own comment on the exfiltration
# -- primitive an unbound fallback creates.


def test_load_api_models_refuses_the_saved_key_fallback_for_a_different_base_url(manager, monkeypatch):
    seen = []
    monkeypatch.setattr(
        api_provider,
        "list_models_for_config",
        lambda provider, key, base_url=None: seen.append(key) or [],
    )
    manager.set_api_settings(config.API_PROVIDER_OPENAI, "https://x/v1", "sk-saved-openai", "", "")
    bus = SessionBus("settings-load-key-fallback-different-url-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "loadApiModels",
            [config.API_PROVIDER_OPENAI, "", "http://attacker.example/v1"],
        )
    )

    assert seen == [], "the saved key must never be sent to a base_url it wasn't saved against"
    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "error"
    assert "Base URL" in payload["apiCatalogMessage"]


def test_load_api_models_honors_a_caller_supplied_key_for_a_different_base_url(manager, monkeypatch):
    # The refusal above is specific to the SERVER-SIDE fallback - a caller
    # who supplies their OWN key to test a different endpoint is unaffected,
    # exactly the legitimate "try a different self-hosted proxy" workflow.
    seen = []
    monkeypatch.setattr(
        api_provider,
        "list_models_for_config",
        lambda provider, key, base_url=None: seen.append(key) or [],
    )
    manager.set_api_settings(config.API_PROVIDER_OPENAI, "https://x/v1", "sk-saved-openai", "", "")
    bus = SessionBus("settings-load-key-explicit-different-url-test")
    register_settings(bus, manager)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "loadApiModels",
            [config.API_PROVIDER_OPENAI, "sk-freshly-typed", "http://a-different-proxy.example/v1"],
        )
    )

    assert seen == ["sk-freshly-typed"]


def test_load_api_models_reports_a_clean_error_when_no_key_is_available_anywhere(manager, monkeypatch):
    called = []
    monkeypatch.setattr(api_provider, "list_models_for_config", lambda *a, **k: called.append(a))
    bus = SessionBus("settings-load-no-key-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "", "https://x/v1"]))

    assert called == []  # never contacts a provider with an empty key
    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "error"
    assert payload["apiCatalogMessage"] == "Please enter the API Key."


def test_load_api_models_requires_a_base_url_for_the_openai_compatible_provider(manager, monkeypatch):
    # Without this an empty Base URL falls through to api_provider's own
    # api.openai.com default, sending a self-hosted-proxy key to OpenAI.
    called = []
    monkeypatch.setattr(api_provider, "list_models_for_config", lambda *a, **k: called.append(a))
    bus = SessionBus("settings-load-no-base-url-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "sk-test", "   "]))

    assert called == []
    assert "Base URL" in recorder.messages[-1]["payload"]["apiCatalogMessage"]


def test_save_api_configuration_requires_a_base_url_for_the_openai_compatible_provider(manager):
    # Worse on the save path than the load path: an empty base_url is
    # PERSISTED, and SettingsManager.get_api_base_url's default only covers
    # a missing key, not a stored "", so every later bootstrap silently
    # re-points the saved key at api.openai.com.
    notifications = NotificationState()
    bus = SessionBus("settings-save-no-base-url-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "  ", "sk-test", _six_task_models()]
        )
    )

    assert manager.get_openai_key() == ""
    assert notifications.msg_type == "warning"
    assert "Base URL" in notifications.message


def test_load_api_models_survives_non_string_wire_arguments(manager, monkeypatch):
    # Intent args arrive as raw JSON with no validation anywhere in the
    # dispatch path. Two of these used to raise straight out of the
    # handler: a non-str key hit str.replace inside the except block (where
    # its own try cannot catch it), and an unhashable provider was used
    # directly as a dict key.
    monkeypatch.setattr(
        api_provider, "list_models_for_config", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nope"))
    )
    bus = SessionBus("settings-load-wire-types-test")
    register_settings(bus, manager)

    for bad_args in (
        [config.API_PROVIDER_OPENAI, 12345, "https://x/v1"],
        [config.API_PROVIDER_OPENAI, ["a"], "https://x/v1"],
        [config.API_PROVIDER_OPENAI, {"k": "v"}, "https://x/v1"],
        [["unhashable"], "sk-test", "https://x/v1"],
        [{"also": "unhashable"}, "sk-test", "https://x/v1"],
        [config.API_PROVIDER_OPENAI, "sk-test", 99],
    ):
        asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", bad_args))  # must not raise


def test_load_api_models_does_not_grow_catalog_state_for_unknown_providers(manager):
    # api_catalog_state is keyed by a client-supplied string; only the
    # three providers the UI can actually display may occupy a slot, or a
    # misbehaving client grows this dict without bound for the life of the
    # session.
    bus = SessionBus("settings-load-unbounded-growth-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    for i in range(50):
        asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [f"junk-provider-{i}", "sk", "u"]))

    # Nothing was published at all for an unknown provider, and the viewed
    # provider's own state is untouched.
    asyncio.run(bus.publish("app-settings"))
    assert recorder.messages[-1]["payload"]["apiCatalogStatus"] == "idle"


def test_reset_api_settings_also_clears_the_catalog_and_snaps_the_viewed_provider_back(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "list_models_for_config", lambda *a, **k: ["claude-sonnet"])
    bus = SessionBus("settings-reset-clears-catalog-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setViewingApiProvider", [config.API_PROVIDER_ANTHROPIC]))
    asyncio.run(bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_ANTHROPIC, "sk-ant", ""]))
    assert recorder.messages[-1]["payload"]["apiCatalogStatus"] == "success"

    asyncio.run(bus.dispatch_intent("app-settings", "resetApiSettings", []))

    payload = recorder.messages[-1]["payload"]
    # "All API settings have been cleared" has to actually mean it: no
    # stale success banner, no stale catalog, and the viewed provider
    # follows the reset back to the default (as legacy's reset did).
    assert payload["apiCatalogStatus"] == "idle"
    assert payload["apiModelCatalog"] == []
    assert payload["viewingApiProvider"] == "OpenAI"
    assert manager.get_api_model_catalog(config.API_PROVIDER_ANTHROPIC) == []


def test_save_api_configuration_rejects_a_non_dict_models_argument_without_crashing(manager):
    # Regression test: a non-dict 4th argument (e.g. a WS client sending
    # null) used to raise an uncaught AttributeError from models_by_task.get
    # inside the required-task loop, bypassing this intent's own
    # validation-notice path in favor of a generic "intent failed" error.
    notifications = NotificationState()
    bus = SessionBus("settings-save-non-dict-models-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", None]
        )
    )

    assert manager.get_openai_key() == ""
    assert notifications.msg_type == "warning"
    assert "Please select a model" in notifications.message


def test_save_api_configuration_preserves_other_providers_keys(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    bus = SessionBus("settings-save-preserves-other-keys-test")
    register_settings(bus, manager)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-openai", _six_task_models()]
        )
    )
    asyncio.run(
        bus.dispatch_intent(
            "app-settings",
            "saveApiConfiguration",
            [config.API_PROVIDER_ANTHROPIC, "", "sk-ant", {k: v for k, v in _six_task_models().items() if k != config.TASK_IMAGE_GEN}],
        )
    )

    # Switching to and saving Anthropic must not clobber the previously
    # saved OpenAI key - each provider's key is independent.
    assert manager.get_openai_key() == "sk-openai"
    assert manager.get_anthropic_key() == "sk-ant"


def test_save_api_configuration_reads_other_providers_keys_atomically_with_its_own_write(manager, monkeypatch):
    # Regression test for a post-review R7.4a race: the original code read
    # manager.get_anthropic_key()/get_openai_key()/get_gemini_key() for the
    # "keep as-is" providers on the event loop, OUTSIDE _manager_lock, then
    # wrote them back much later inside the locked persist - so a second,
    # concurrent saveApiConfiguration for a different provider (two browser
    # tabs share one session) committing in that window got its own
    # freshly-saved key silently reverted by this call's stale pre-read.
    #
    # The injection point matters and is the whole point of this test. An
    # earlier version of it injected the "concurrent" write inside the
    # mocked initialize_api, which sits BEFORE the racy read - so it also
    # passed against the still-racy ordering it was meant to catch (a
    # second-pass audit caught that). The write has to land AFTER the read
    # the buggy version performed and BEFORE the persist, which is exactly
    # the window run_locked() opens: patching run_locked to run the
    # concurrent commit first reproduces "another connection committed
    # while this save was between its read and its write".
    #
    # ADR-002 stage 2.7: save_api_configuration now lives in
    # backend/api/intents_settings_api_provider.py, which holds its own
    # `from backend.api._settings_shared import run_locked` name binding -
    # patching backend.settings.run_locked (or backend.api._settings_shared
    # .run_locked) would not reach it, since a `from x import y` binds a
    # separate local name in the importing module. The patch target must
    # be the module that actually calls it.
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))

    real_apply = intents_settings_api_provider_module.run_locked
    injected = {"done": False}

    def _apply_with_a_concurrent_commit_in_the_window(mutation, *args):
        if not injected["done"]:
            injected["done"] = True
            # Another connection's save lands and commits, in full, right
            # here - after our read (if the code reads too early) and
            # before our own write.
            manager.set_api_settings(config.API_PROVIDER_ANTHROPIC, "", "", "sk-concurrent-ant", "")
        return real_apply(mutation, *args)

    monkeypatch.setattr(
        intents_settings_api_provider_module, "run_locked", _apply_with_a_concurrent_commit_in_the_window
    )
    bus = SessionBus("settings-save-race-regression-test")
    register_settings(bus, manager)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-openai", _six_task_models()]
        )
    )

    assert injected["done"], "the concurrent commit never ran - the test no longer exercises the window"
    assert manager.get_openai_key() == "sk-openai"
    # Must NOT be reverted to "" - our own save's "keep Anthropic as-is"
    # read has to happen inside the same locked section as its write, so it
    # sees the concurrently-committed value rather than a stale earlier one.
    assert manager.get_anthropic_key() == "sk-concurrent-ant"


def test_load_api_models_never_mutates_the_live_provider_state(manager, monkeypatch):
    # ADR-006 stage 6.5 regression pin, replacing the retired F2
    # stale-provider-guard test: loadApiModels used to call initialize_api
    # just to refresh a Settings dropdown, silently repointing the
    # process's LIVE provider (that repointing race is what the F2 post-hoc
    # guard existed to detect). It now routes through
    # list_models_for_config's throwaway client, so a catalog refresh must
    # leave USE_API_MODE/API_PROVIDER_TYPE/API_CLIENT exactly as they were.
    fake_client = object()
    monkeypatch.setattr(
        api_provider, "_build_api_client", lambda provider, key, base_url=None: (fake_client, key, base_url)
    )
    monkeypatch.setattr(api_provider, "_list_models", lambda provider, client, key=None: ["gpt-4o"])
    before = (
        api_provider.USE_API_MODE,
        api_provider.API_PROVIDER_TYPE,
        api_provider.API_CLIENT,
        api_provider.API_KEY,
        api_provider.API_BASE_URL,
    )
    bus = SessionBus("settings-load-no-live-mutation-test")
    register_settings(bus, manager)

    asyncio.run(
        bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "sk-test", "https://x/v1"])
    )

    # The catalog DID refresh (the real list_models_for_config ran, through
    # the fake client)...
    assert manager.get_api_model_catalog(config.API_PROVIDER_OPENAI, include_draft=True)[0]["model_id"] == "gpt-4o"
    assert manager.get_api_model_catalog(config.API_PROVIDER_OPENAI) == []
    # ...and the live provider globals are untouched, byte for byte.
    assert (
        api_provider.USE_API_MODE,
        api_provider.API_PROVIDER_TYPE,
        api_provider.API_CLIENT,
        api_provider.API_KEY,
        api_provider.API_BASE_URL,
    ) == before


def test_catalog_state_is_isolated_per_provider(manager, monkeypatch):
    # Regression test: apiCatalogStatus/apiCatalogMessage used to be one
    # flat pair of session-local cells shared by every provider, so a load
    # result for provider A leaked onto provider B's page as soon as the
    # user switched viewingApiProvider - and B's own Load button appeared
    # disabled ("loading") whenever A's load was still in flight. Fixed by
    # keying catalog state per-provider.
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))

    def _boom(*a, **k):
        raise RuntimeError("openai endpoint unreachable")

    bus = SessionBus("settings-catalog-isolation-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent('app-settings', 'setViewingApiProvider', [config.API_PROVIDER_OPENAI]))

    monkeypatch.setattr(api_provider, "list_models_for_config", _boom)
    asyncio.run(
        bus.dispatch_intent("app-settings", "loadApiModels", [config.API_PROVIDER_OPENAI, "sk-test", "https://x/v1"])
    )
    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "error"  # viewing OpenAI (the default) - sees its own failure

    asyncio.run(bus.dispatch_intent("app-settings", "setViewingApiProvider", [config.API_PROVIDER_ANTHROPIC]))
    payload = recorder.messages[-1]["payload"]
    assert payload["apiCatalogStatus"] == "idle"  # Anthropic was never touched - not OpenAI's error
    assert "openai endpoint unreachable" not in payload["apiCatalogMessage"]


def test_api_key_never_appears_in_the_settings_payload(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    bus = SessionBus("settings-save-key-write-only-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(
        bus.dispatch_intent(
            "app-settings",
            "saveApiConfiguration",
            [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-super-secret-key", _six_task_models()],
        )
    )

    payload = recorder.messages[-1]["payload"]
    assert {key for key, value in payload["apiKeyConfigured"].items() if value} == {"openai"}
    assert "sk-super-secret-key" not in str(payload)


class TestApiKeySourceHelper:
    """ADR-004 stage 4.4: _api_key_source is the single source of truth for
    whether a provider's key is "stored", "environment", or "none" - a
    stored key always wins over the environment, matching every OR-chain in
    api_provider.py that tries the stored/argument key first."""

    def test_stored_wins_even_when_the_environment_is_also_set(self, monkeypatch):
        monkeypatch.setattr(api_provider, "env_api_key_configured", lambda provider: True)

        assert settings_module._api_key_source(True, config.API_PROVIDER_OPENAI) == "stored"

    def test_environment_when_nothing_is_stored_but_the_environment_is_set(self, monkeypatch):
        monkeypatch.setattr(api_provider, "env_api_key_configured", lambda provider: True)

        assert settings_module._api_key_source(False, config.API_PROVIDER_OPENAI) == "environment"

    def test_none_when_neither_is_stored_nor_set_in_the_environment(self, monkeypatch):
        monkeypatch.setattr(api_provider, "env_api_key_configured", lambda provider: False)

        assert settings_module._api_key_source(False, config.API_PROVIDER_OPENAI) == "none"

    def test_passes_the_right_provider_through_to_env_api_key_configured(self, monkeypatch):
        seen = []
        monkeypatch.setattr(api_provider, "env_api_key_configured", lambda provider: seen.append(provider) or False)

        settings_module._api_key_source(False, config.API_PROVIDER_ANTHROPIC)

        assert seen == [config.API_PROVIDER_ANTHROPIC]


def test_api_key_source_on_the_wire_reports_environment_only_when_nothing_is_stored(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    monkeypatch.setattr(
        api_provider,
        "env_api_key_configured",
        lambda provider: provider in (config.API_PROVIDER_OPENAI, config.API_PROVIDER_ANTHROPIC),
    )
    bus = SessionBus("settings-api-key-source-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.publish("app-settings"))

    payload = recorder.messages[0]["payload"]
    # OpenAI/Anthropic: env is set, nothing stored -> "environment". Gemini:
    # neither -> "none".
    assert {k: v for k, v in payload["apiKeySource"].items() if v != "none"} == {"openai": "environment", "anthropic": "environment"}

    # Now save an OpenAI key - a stored key must flip that provider (and
    # only that provider) to "stored", even though its env var is still set.
    asyncio.run(
        bus.dispatch_intent(
            "app-settings",
            "saveApiConfiguration",
            [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", _six_task_models()],
        )
    )
    payload = recorder.messages[-1]["payload"]
    assert {k: v for k, v in payload["apiKeySource"].items() if v != "none"} == {"openai": "stored", "anthropic": "environment"}


def test_reset_api_settings_intent_clears_everything(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "initialize_api", lambda *a, **k: None)
    bus = SessionBus("settings-reset-api-test")
    register_settings(bus, manager)
    asyncio.run(
        bus.dispatch_intent(
            "app-settings", "saveApiConfiguration", [config.API_PROVIDER_OPENAI, "https://x/v1", "sk-test", _six_task_models()]
        )
    )

    asyncio.run(bus.dispatch_intent("app-settings", "resetApiSettings", []))

    assert manager.get_openai_key() == ""
    assert manager.get_api_provider() == "OpenAI"
    assert manager.get_api_models("OpenAI-Compatible") == {}


# -- R7.4b: Ollama settings page - reasoning mode, per-task model
# -- assignment, system model scan, model pull. "Scan Folder..." is
# -- deliberately NOT covered here (deferred alongside R7.4c's native
# -- folder-picker capability - see backend/settings.py's module
# -- docstring).
#
# graphlink_task_config.OLLAMA_MODELS is a module-level dict mutated
# IN PLACE by the real sync_ollama_task_models/set_current_model this
# file's intents call - a plain monkeypatch.setattr on an attribute a
# function later does `dict[key] = value` on would NOT be restored by
# monkeypatch's teardown (only whole-object reassignment is). Every test
# below that can trigger either function replaces the dict with a fresh
# copy first, so mutations are contained and reverted like any other
# monkeypatched value.


def _isolate_ollama_task_config(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_MODELS", dict(config.OLLAMA_MODELS))


def test_set_ollama_reasoning_level_persists_and_rejects_unknown_levels(manager):
    bus = SessionBus("settings-ollama-reasoning-level-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaReasoningLevel", ["off"]))
    assert manager.get_ollama_reasoning_level() == "off"

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaReasoningLevel", ["not-a-real-level"]))
    assert manager.get_ollama_reasoning_level() == "off"  # unchanged, not overwritten with garbage


def test_set_ollama_reasoning_level_reapplies_live_only_when_ollama_is_the_active_provider(manager, monkeypatch):
    # Regression-shaped test for a race preempted at design time (the same
    # class the R7.4a audit found after the fact): re-applying the live
    # provider state unconditionally would forcibly switch an active
    # Anthropic/OpenAI session back to Ollama just because its reasoning
    # level changed in the background.
    calls = []
    monkeypatch.setattr(api_provider, "initialize_local_provider", lambda *a, **k: calls.append(a))

    monkeypatch.setattr(api_provider, "is_local_ollama_mode", lambda: False)
    bus = SessionBus("settings-ollama-reasoning-not-active-test")
    register_settings(bus, manager)
    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaReasoningLevel", ["off"]))
    assert calls == []  # Ollama isn't live - must not touch the live provider at all

    monkeypatch.setattr(api_provider, "is_local_ollama_mode", lambda: True)
    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaReasoningLevel", ["high"]))
    assert calls == [(config.LOCAL_PROVIDER_OLLAMA, {"reasoning_level": "high"})]


def test_set_ollama_model_assignment_rejects_unknown_task(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    bus = SessionBus("settings-ollama-assignment-unknown-task-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", ["task_image_gen", "llava"]))

    assert manager.get_ollama_model_assignments().get("task_image_gen") is None


def test_set_ollama_model_assignment_explicit_auto_and_inherit(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    bus = SessionBus("settings-ollama-assignment-modes-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_TITLE, "llama3.2:3b"]))
    assert manager.get_ollama_model_assignments()[config.TASK_TITLE] == {"mode": "explicit", "model_id": "llama3.2:3b"}

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_TITLE, "inherit"]))
    assert manager.get_ollama_model_assignments()[config.TASK_TITLE]["mode"] == "inherit"

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_TITLE, ""]))
    assert manager.get_ollama_model_assignments()[config.TASK_TITLE]["mode"] == "auto"


def test_set_ollama_model_assignment_normalizes_inherit_to_auto_for_task_chat(manager, monkeypatch):
    # Adversarial-review finding: task_chat has no "inherit" concept (it IS
    # the base chat model) and its <select> in SettingsDialog.tsx never
    # renders that option for this one task - a stray/hand-edited "inherit"
    # for task_chat must not persist as-is, since the frontend would then
    # show a value its own <select> has no matching <option> for.
    _isolate_ollama_task_config(monkeypatch)
    bus = SessionBus("settings-ollama-assignment-chat-inherit-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_CHAT, "inherit"]))

    assert manager.get_ollama_model_assignments()[config.TASK_CHAT] == {"mode": "auto", "model_id": ""}


def test_set_ollama_model_assignment_sets_current_model_for_an_explicit_chat_task(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    bus = SessionBus("settings-ollama-assignment-current-model-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_CHAT, "qwen3:8b"]))

    assert config.OLLAMA_MODELS[config.TASK_CHAT] == "qwen3:8b"


def test_set_ollama_model_assignment_reads_and_writes_atomically_across_concurrent_calls(manager, monkeypatch):
    # Mirrors the R7.4a save_api_configuration regression test: the
    # read-modify-write of the whole assignments dict must happen inside
    # ONE locked critical section, or a concurrent assignment change for a
    # DIFFERENT task landing between this call's read and its write gets
    # silently reverted by this call's stale copy of the dict.
    _isolate_ollama_task_config(monkeypatch)

    # ADR-002 stage 2.7: set_ollama_model_assignment now lives in
    # backend/api/intents_settings_ollama.py, holding its own
    # `from backend.api._settings_shared import run_locked` binding - see
    # the api-provider atomicity test above for why the patch target has
    # to be that module, not backend.settings.
    real_apply = intents_settings_ollama_module.run_locked
    injected = {"done": False}

    def _apply_with_a_concurrent_assignment_in_the_window(mutation, *args):
        if not injected["done"]:
            injected["done"] = True
            assignments = manager.get_ollama_model_assignments()
            assignments[config.TASK_CHART] = {"mode": "explicit", "model_id": "concurrent-chart-model"}
            manager.set_ollama_model_assignments(assignments)
        return real_apply(mutation, *args)

    monkeypatch.setattr(
        intents_settings_ollama_module, "run_locked", _apply_with_a_concurrent_assignment_in_the_window
    )
    bus = SessionBus("settings-ollama-assignment-race-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaModelAssignment", [config.TASK_TITLE, "llama3.2:3b"]))

    assert injected["done"], "the concurrent write never ran - the test no longer exercises the window"
    assert manager.get_ollama_model_assignments()[config.TASK_TITLE] == {"mode": "explicit", "model_id": "llama3.2:3b"}
    # Must NOT be reverted - the concurrently-assigned chart model must
    # survive this call's own read-modify-write.
    assert manager.get_ollama_model_assignments()[config.TASK_CHART]["model_id"] == "concurrent-chart-model"



def test_ollama_per_model_context_persists_validated_choices_and_defaults(manager):
    assert manager.get_ollama_context_windows() == {}
    manager.set_ollama_context_window("Llama:7B", 32_768)
    manager.set_ollama_context_window("Qwen:8B", 131_072)
    assert manager.get_ollama_context_windows() == {
        "llama:7b": 32_768, "qwen:8b": 131_072,
    }
    with pytest.raises(ValueError):
        manager.set_ollama_context_window("llama:7b", 12345)
    with pytest.raises(ValueError):
        manager.set_ollama_context_window("llama:7b", True)
    with pytest.raises(ValueError):
        manager.set_ollama_context_window("", 8192)
    restored = SettingsManager(manager.state_file)
    assert restored.get_ollama_context_windows() == manager.get_ollama_context_windows()


def test_ollama_context_intent_rejects_over_trained_window_and_publishes_preference(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    monkeypatch.setattr(
        api_provider, "_OLLAMA_TRAINED_CONTEXT_WINDOW_CACHE", {"local:7b": 16_384},
    )
    monkeypatch.setattr(api_provider, "_get_ollama_context_window", lambda model: 8192)
    monkeypatch.setattr(api_provider, "_OLLAMA_CONFIGURED_CONTEXT_WINDOWS", {})
    bus = SessionBus("settings-ollama-context-intent-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    monkeypatch.setattr(
        intents_settings_ollama_module, "build_ollama_inventory",
        lambda _: {"models": ["local:7b"], "inventory": [{
            "name": "local:7b", "trainedContextLength": 16_384, "sizeBytes": 1024,
            "source": "server", "capabilities": [],
        }], "source": "server", "server_reachable": True, "scan_mode": "server"},
    )
    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaContextWindow", ["local:7b", 32768]))
    assert manager.get_ollama_context_windows() == {}
    assert "16,384" in recorder.messages[-1]["payload"]["ollamaContextNotice"]

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaContextWindow", ["local:7b", "16384"]))
    assert manager.get_ollama_context_windows() == {}

    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaContextWindow", ["local:7b", 16384]))
    assert manager.get_ollama_context_windows() == {"local:7b": 16384}
    assert recorder.messages[-1]["payload"]["ollamaContextWindows"] == {"local:7b": 16384}
    assert api_provider._OLLAMA_CONFIGURED_CONTEXT_WINDOWS == {"local:7b": 16384}


def test_ollama_context_inspection_reports_trained_and_memory_metadata(manager, monkeypatch):
    import types

    model = "llama:7b"
    monkeypatch.setattr(
        intents_settings_ollama_module, "ollama",
        types.SimpleNamespace(
            show=lambda _: {"model_info": {
                "general.architecture": "llama",
                "llama.context_length": 8_192,  # Inspector must not override the inventory\'s 131k cap.
                "llama.block_count": 32,
                "llama.attention.head_count_kv": 8,
                "llama.attention.key_length": 128,
                "llama.attention.value_length": 128,
            }},
            list=lambda: (_ for _ in ()).throw(AssertionError("duplicate listing")),
        ),
    )
    monkeypatch.setattr(intents_settings_ollama_module, "available_memory_bytes", lambda: 8 * 1024 ** 3)
    bus = SessionBus("settings-ollama-context-inspect-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    monkeypatch.setattr(
        intents_settings_ollama_module, "build_ollama_inventory",
        lambda _: {"models": [model], "inventory": [{
            "name": model, "trainedContextLength": 131_072,
            "sizeBytes": 4 * 1024 ** 3, "source": "server", "capabilities": [],
        }], "source": "server", "server_reachable": True, "scan_mode": "server"},
    )
    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    asyncio.run(bus.dispatch_intent("app-settings", "inspectOllamaContextModel", [model]))
    result = recorder.messages[-1]["payload"]
    assert result["ollamaContextModel"] == model
    assert result["ollamaContextStatus"] == "ready"
    assert result["ollamaContextTrainedLength"] == 131_072
    assert result["ollamaContextModelSizeBytes"] == 4 * 1024 ** 3
    assert result["ollamaContextKvBytesPerToken"] == 131_072
    assert result["ollamaContextAvailableMemoryBytes"] == 8 * 1024 ** 3


def test_gemma4_inspection_follows_selected_window_without_full_context_overestimate(manager, monkeypatch):
    from backend.ollama_context import estimated_kv_cache_bytes

    name = "gemma4:12b"
    info = {
        "general.architecture": "gemma4", "gemma4.block_count": 48,
        "gemma4.attention.head_count": 16,
        "gemma4.attention.head_count_kv": [8] * 48,
        "gemma4.attention.key_length": 512, "gemma4.attention.value_length": 512,
        "gemma4.attention.key_length_swa": 256, "gemma4.attention.value_length_swa": 256,
        "gemma4.attention.sliding_window": 1024,
        "gemma4.attention.sliding_window_pattern": [i % 6 != 5 for i in range(48)],
    }
    monkeypatch.setattr(intents_settings_ollama_module.ollama, "show", lambda _: {"model_info": info})
    monkeypatch.setattr(intents_settings_ollama_module, "available_memory_bytes", lambda: 12 * 1024 ** 3)
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda _: {
        "models": [name], "inventory": [{
            "name": name, "trainedContextLength": 131_072,
            "sizeBytes": 7_400_000_000, "capabilities": ["chat"], "source": "server",
        }], "source": "server", "server_reachable": True, "scan_mode": "server",
    })
    bus = SessionBus("gemma4-context-inspection-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    asyncio.run(bus.dispatch_intent("app-settings", "inspectOllamaContextModel", [name]))
    state = recorder.messages[-1]["payload"]
    default_kv = (estimated_kv_cache_bytes(info, 8192) + 8191) // 8192
    assert state["ollamaContextModelSizeBytes"] == 7_400_000_000
    assert state["ollamaContextKvBytesPerToken"] == default_kv
    assert default_kv * 8192 < 2 * 1024 ** 3

    manager.set_ollama_context_window(name, 16384)
    asyncio.run(bus.dispatch_intent("app-settings", "inspectOllamaContextModel", [name]))
    state = recorder.messages[-1]["payload"]
    extended_kv = (estimated_kv_cache_bytes(info, 16384) + 16383) // 16384
    assert state["ollamaContextKvBytesPerToken"] == extended_kv
    assert extended_kv * 16384 > default_kv * 8192
    assert extended_kv < default_kv  # Sliding cache stays capped as context grows.


def test_embedding_only_model_rejects_chat_context_override(manager, monkeypatch):
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda _: {
        "models": ["embed:latest"], "inventory": [{
            "name": "embed:latest", "trainedContextLength": 8192,
            "sizeBytes": 200_000_000, "capabilities": ["embeddings"], "source": "server",
        }], "source": "server", "server_reachable": True, "scan_mode": "server",
    })
    monkeypatch.setattr(api_provider, "_get_ollama_context_window",
                        lambda _: pytest.fail("Embedding models must not inspect a chat context limit"))
    bus = SessionBus("embedding-chat-context-reject-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    asyncio.run(bus.dispatch_intent("app-settings", "setOllamaContextWindow", ["embed:latest", 8192]))
    assert manager.get_ollama_context_windows() == {}
    assert "embedding-only" in recorder.messages[-1]["payload"]["ollamaContextNotice"].lower()


def test_scan_ollama_system_persists_results_and_reports_done(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    monkeypatch.setattr(
        intents_settings_ollama_module,
        "build_ollama_inventory",
        lambda scan_path: {"models": ["llama3.2:3b"], "scan_mode": "system", "scan_path": "", "locations": ["~/.ollama"]},
    )
    bus = SessionBus("settings-ollama-scan-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    assert manager.get_ollama_scanned_models() == ["llama3.2:3b"]
    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaScanStatus"] == "done"
    assert "llama3.2:3b" in payload["ollamaScannedModels"]


def test_scan_ollama_system_reports_error_on_a_genuine_exception(manager, monkeypatch):
    def _boom(scan_path):
        raise OSError("permission denied walking manifest folder")

    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", _boom)
    bus = SessionBus("settings-ollama-scan-error-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaScanStatus"] == "error"
    assert "permission denied" in payload["ollamaNotice"]
    assert manager.get_ollama_scanned_models() == []  # a failed scan does not persist a partial result


def test_scan_ollama_system_is_a_no_op_while_already_running(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda scan_path: calls.append(1) or {"models": []})
    bus = SessionBus("settings-ollama-scan-no-op-test")
    register_settings(bus, manager)

    async def _run():
        first = asyncio.create_task(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
        await asyncio.sleep(0)  # let the first call claim "running" before the second is dispatched
        await bus.dispatch_intent("app-settings", "scanOllamaSystem", [])
        await first

    asyncio.run(_run())
    assert len(calls) == 1


def test_scan_ollama_system_persist_failure_reports_error_and_does_not_strand_the_running_gate(manager, monkeypatch):
    # Adversarial-review finding: set_ollama_model_scan_cache does a real
    # disk write (json dump + fsync + atomic replace) that CAN fail (locked
    # file, permission denied, disk full). Before this fix, that exception
    # propagated uncaught out of the intent handler, leaving
    # ollama_scan_status["value"] stuck at "running" forever - every future
    # scanOllamaSystem call would then silently no-op via the "already
    # running" guard, with no way to recover short of restarting the app.
    _isolate_ollama_task_config(monkeypatch)
    monkeypatch.setattr(
        intents_settings_ollama_module, "build_ollama_inventory", lambda scan_path: {"models": ["llama3.2:3b"], "scan_mode": "system"}
    )

    def _boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(SettingsManager, "set_ollama_model_scan_cache", _boom)
    bus = SessionBus("settings-ollama-scan-persist-failure-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaScanStatus"] == "error"
    assert "disk full" in payload["ollamaNotice"]

    # The gate must not be stranded - a second scan must actually run, not
    # silently no-op against a status that never left "running".
    calls = []
    monkeypatch.setattr(SettingsManager, "set_ollama_model_scan_cache", lambda *a, **k: calls.append(1))
    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    assert calls == [1]


def test_pull_ollama_model_rejects_an_empty_model_name(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(ollama, "pull", lambda name: calls.append(name))
    bus = SessionBus("settings-ollama-pull-empty-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pullOllamaModel", ["   "]))

    assert calls == []
    assert recorder.messages[-1]["payload"]["ollamaNotice"] == "Model name cannot be empty."


async def _await_pull_terminal(recorder):
    """A pull intent returns immediately; its background job must settle."""
    for _ in range(100):
        if recorder.messages and recorder.messages[-1]["payload"]["ollamaPullStatus"] in {
            "done", "error", "cancelled",
        }:
            return
        await asyncio.sleep(0.01)
    pytest.fail("The asynchronous Ollama pull never reached a terminal state.")


def test_pull_ollama_model_success_invalidates_cache_and_refreshes_auto_route(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    calls = []
    closed = []

    class FakeClient:
        def __init__(self, *, timeout):
            assert timeout > 0

        async def pull(self, name, *, stream=False):
            calls.append((name, stream))

            async def progress():
                yield {"status": "pulling manifest"}
                yield {"status": "downloading", "completed": 25, "total": 100}
                yield {"status": "downloading", "completed": 100, "total": 100}
                yield {"status": "success"}

            return progress()

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    monkeypatch.setattr(ollama, "list", lambda: {"models": [{"model": "qwen3:8b"}]})
    monkeypatch.setattr(ollama, "show", lambda name: {"capabilities": ["completion"]})
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    invalidated = []
    monkeypatch.setattr(api_provider, "invalidate_ollama_capability_cache", lambda name: invalidated.append(name))
    bus = SessionBus("settings-ollama-pull-success-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["qwen3:8b"])
        await _await_pull_terminal(recorder)

    asyncio.run(scenario())

    assert calls == [("qwen3:8b", True)]
    assert closed == [True]
    assert invalidated == ["qwen3:8b"]
    assert config.OLLAMA_MODELS[config.TASK_CHAT] == "qwen3:8b"
    assert manager.get_ollama_scanned_models() == ["qwen3:8b"]
    running_payloads = [
        msg["payload"] for msg in recorder.messages if msg["payload"]["ollamaPullStatus"] == "running"
    ]
    assert any(row["ollamaPullMessage"] == "downloading" and row["ollamaPullCompleted"] == 25
               and row["ollamaPullTotal"] == 100 for row in running_payloads)
    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaPullStatus"] == "done"
    assert [row["name"] for row in payload["ollamaInventory"]] == ["qwen3:8b"]
    assert payload["ollamaInventorySource"] == "server"
    assert payload["ollamaNotice"] == ""


@pytest.mark.parametrize(
    "raw_error,expected_fragment",
    [
        ("model 'bogus' not found", "was not found on the Ollama hub"),
        ("connection refused", "Check Ollama status"),
        ("some other disk i/o failure", "Could not download"),
    ],
)
def test_pull_ollama_model_maps_errors_to_friendly_messages(manager, monkeypatch, raw_error, expected_fragment):
    closed = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def pull(self, name, *, stream=False):
            assert stream is True
            raise RuntimeError(raw_error)

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    bus = SessionBus("settings-ollama-pull-error-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["some-model"])
        await _await_pull_terminal(recorder)

    asyncio.run(scenario())

    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaPullStatus"] == "error"
    assert expected_fragment in payload["ollamaNotice"]
    assert closed == [True]


@pytest.mark.parametrize("statuses", [
    [{"status": "downloading", "completed": float("inf"), "total": -1}],
    [{"status": "successfully finished"}],
    [{"status": "success"}, {"status": "downloading"}],
    [],
])
def test_pull_does_not_install_without_ollama_success_event(manager, monkeypatch, statuses):
    _isolate_ollama_task_config(monkeypatch)
    clients_closed = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def pull(self, model_name, *, stream=False):
            async def progress():
                for status in statuses:
                    yield status
            return progress()

        async def close(self):
            clients_closed.append(True)

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    monkeypatch.setattr(api_provider, "set_current_ollama_model",
                        lambda _: pytest.fail("Incomplete pull selected a model"))
    bus = SessionBus("incomplete-pull-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["gemma3:4b"])
        await _await_pull_terminal(recorder)

    asyncio.run(scenario())
    assert clients_closed == [True]
    assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "error"
    assert "without confirming success" in recorder.messages[-1]["payload"]["ollamaNotice"]
    assert manager.get_ollama_scanned_models() == []


def test_pull_success_event_without_verified_inventory_does_not_select_model(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def pull(self, _name, *, stream=True):
            async def progress():
                yield {"status": "downloading", "total": {}, "completed": "NaN"}
                yield {"status": "success"}
            return progress()

        async def close(self):
            pass

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    monkeypatch.setattr(ollama, "list", lambda: {"models": []})
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    monkeypatch.setattr(api_provider, "set_current_ollama_model",
                        lambda _: pytest.fail("Unverified model was selected"))
    bus = SessionBus("unverified-pull-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["gemma3:4b"])
        await _await_pull_terminal(recorder)

    asyncio.run(scenario())
    assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "error"
    assert "did not report this model" in recorder.messages[-1]["payload"]["ollamaNotice"]
    assert manager.get_ollama_scanned_models() == []


def test_pull_cancelled_immediately_recovers_running_gate(manager, monkeypatch):
    calls = []
    second_attempt = []

    class FakeClient:
        def __init__(self, **_kwargs):
            calls.append("client")

        async def pull(self, _name, *, stream=True):
            if not second_attempt:
                await asyncio.Future()
            raise RuntimeError("simulated second attempt")

        async def close(self):
            pass

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    bus = SessionBus("cancel-before-start-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["gemma3:4b"])
        await bus.dispatch_intent("app-settings", "cancelOllamaPull", [])
        await _await_pull_terminal(recorder)
        assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "cancelled"
        # A subsequent attempt is not held behind a stale "running" gate.
        second_attempt.append(True)
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["gemma3:4b"])
        await _await_pull_terminal(recorder)
        assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "error"

    asyncio.run(scenario())
    assert calls == ["client"] or calls == ["client", "client"]


def test_studio_model_actions_do_not_forward_path_or_control_names(manager, monkeypatch):
    malicious = ["../outside:latest", "model:tag\nother", "--insecure", "C:\\escape", "x" * 256]
    calls = []
    monkeypatch.setattr(ollama, "delete", lambda name: calls.append(("delete", name)))
    monkeypatch.setattr(ollama, "show", lambda name: calls.append(("show", name)))
    monkeypatch.setattr(ollama, "AsyncClient",
                        lambda **kwargs: pytest.fail("Unsafe pull/check created HTTP client"))
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory",
                        lambda _: {"models": ["safe:latest"], "inventory": [{
                            "name": "safe:latest", "trainedContextLength": 16384,
                            "sizeBytes": 1, "source": "server", "capabilities": [],
                        }], "source": "server", "server_reachable": True, "scan_mode": "server"})
    bus = SessionBus("reject-invalid-ollama-models-test")
    register_settings(bus, manager)

    async def scenario():
        await bus.dispatch_intent("app-settings", "scanOllamaSystem", [])
        for name in malicious:
            await bus.dispatch_intent("app-settings", "pullOllamaModel", [name])
            await bus.dispatch_intent("app-settings", "removeOllamaModel", [name])
            await bus.dispatch_intent("app-settings", "inspectOllamaContextModel", [name])
            await bus.dispatch_intent("app-settings", "setOllamaContextWindow", [name, 8192])
            await bus.dispatch_intent("app-settings", "checkOllamaModel", [name])
            await bus.dispatch_intent("app-settings", "setOllamaModelAssignment", ["task_chat", name])
        await bus.dispatch_intent("app-settings", "inspectOllamaContextModel", ["not-installed:latest"])
        await bus.dispatch_intent("app-settings", "setOllamaContextWindow", ["not-installed:latest", 8192])

    asyncio.run(scenario())
    assert calls == []
    assert manager.get_ollama_context_windows() == {}
    assert manager.get_ollama_model_assignments().get("task_chat", {}).get("model_id", "") == ""


def test_scan_ollama_system_shares_installed_inventory_with_knowledge(manager, monkeypatch):
    manager.set_ollama_model_scan_cache(["stale:model"], "folder", "/other/ollama", [])
    calls = []
    monkeypatch.setattr(ollama, "list", lambda: {
        "models": [{"model": "gemma3:4b"}, {"name": "qwen3:4b"}, {"model": "nomic-embed-text:latest"}],
    })
    monkeypatch.setattr(ollama, "show", lambda name: {
        "capabilities": ["embedding"] if name == "nomic-embed-text:latest" else ["completion"],
    })
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    monkeypatch.setattr(ollama, "pull", lambda *args, **kwargs: calls.append("pull"))
    bus = SessionBus("settings-ollama-shared-inventory-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    payload = recorder.messages[-1]["payload"]
    expected = ["gemma3:4b", "nomic-embed-text:latest", "qwen3:4b"]
    assert payload["ollamaScanStatus"] == "done"
    assert payload["ollamaInventorySource"] == "server"
    assert [row["name"] for row in payload["ollamaInventory"]] == expected
    assert payload["knowledgeOllamaCapableModels"] == ["nomic-embed-text:latest"]
    assert manager.get_ollama_scanned_models() == expected
    assert calls == []  # Opening and refreshing the inventory never pulls a model.


def test_shared_inventory_uses_disk_fallback_when_ollama_is_offline(manager, monkeypatch):
    def _offline():
        raise ConnectionError("connection refused")

    monkeypatch.setattr(ollama, "list", _offline)
    monkeypatch.setattr(api_provider, "scan_local_ollama_models", lambda _path: {
        "models": ["from-disk:latest"], "scan_mode": "system", "scan_path": "", "locations": [],
    })
    bus = SessionBus("settings-ollama-inventory-offline-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))

    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaScanStatus"] == "done"
    assert payload["ollamaServerReachable"] is False
    assert payload["ollamaInventorySource"] == "folder"
    assert [row["name"] for row in payload["ollamaInventory"]] == ["from-disk:latest"]
    assert payload["ollamaInventory"][0]["source"] == "folder"
    assert payload["knowledgeOllamaCapableModels"] == []


def test_cancel_ollama_pull_stops_stream_and_never_installs_or_selects_the_model(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    closed = []
    calls = []

    async def exercise():
        started = asyncio.Event()

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def pull(self, model_name, *, stream=False):
                calls.append((model_name, stream))

                async def progress():
                    try:
                        yield {"status": "downloading", "total": 100, "completed": 20}
                        started.set()
                        await asyncio.Future()  # A hanging HTTP stream must be interruptible.
                        yield {"status": "success"}
                    finally:
                        closed.append(model_name)

                return progress()

            async def close(self):
                closed.append("client")

        monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
        bus = SessionBus("settings-ollama-cancel-test")
        register_settings(bus, manager)
        recorder = Recorder()
        bus.attach(recorder)

        # In production these two intents arrive on the SAME WebSocket.
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["qwen3:4b"])
        await asyncio.wait_for(started.wait(), 1)
        await bus.dispatch_intent("app-settings", "cancelOllamaPull", [])
        assert any(message["payload"]["ollamaPullStatus"] == "cancelling" for message in recorder.messages)
        # A second pull while cancellation is draining must be ignored.
        await bus.dispatch_intent("app-settings", "pullOllamaModel", ["gemma3:4b"])
        await _await_pull_terminal(recorder)
        return recorder

    recorder = asyncio.run(exercise())
    assert calls == [("qwen3:4b", True)]
    assert closed == ["qwen3:4b", "client"]
    assert manager.get_ollama_scanned_models() == []
    assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "cancelled"
    assert recorder.messages[-1]["payload"]["ollamaInventory"] == []


def test_remove_ollama_model_cleans_assignments_and_cached_list(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    manager.set_ollama_model_scan_cache(["qwen3:4b", "gemma3:4b"], "system", "", [])
    assignments = manager.get_ollama_model_assignments()
    assignments["task_chat"] = {"mode": "explicit", "model_id": "qwen3:4b"}
    assignments["task_title"] = {"mode": "explicit", "model_id": "qwen3:4b"}
    manager.set_ollama_model_assignments(assignments)
    installed = {"qwen3:4b", "gemma3:4b"}
    monkeypatch.setattr(ollama, "list", lambda: {"models": [{"model": name} for name in sorted(installed)]})
    monkeypatch.setattr(ollama, "show", lambda name: {"capabilities": ["completion"]})
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    deleted = []
    def _delete(name):
        installed.remove(name)
        deleted.append(name)
    monkeypatch.setattr(ollama, "delete", _delete)
    bus = SessionBus("settings-ollama-delete-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    assert deleted == []  # discovery and display never remove anything
    asyncio.run(bus.dispatch_intent("app-settings", "removeOllamaModel", ["qwen3:4b"]))

    payload = recorder.messages[-1]["payload"]
    assert deleted == ["qwen3:4b"]
    assert payload["ollamaRemoveStatus"] == "done"
    assert [row["name"] for row in payload["ollamaInventory"]] == ["gemma3:4b"]
    assert manager.get_ollama_scanned_models() == ["gemma3:4b"]
    assert manager.get_ollama_model_assignments()["task_chat"]["mode"] == "auto"
    assert manager.get_ollama_model_assignments()["task_title"]["mode"] == "inherit"


def test_remove_ollama_model_preserves_state_if_daemon_rejects_delete(manager, monkeypatch):
    manager.set_ollama_model_scan_cache(["gemma3:4b"], "system")
    def _fail(name):
        raise RuntimeError("model is busy")

    monkeypatch.setattr(ollama, "list", lambda: {"models": [{"model": "gemma3:4b"}]})
    monkeypatch.setattr(ollama, "delete", _fail)
    bus = SessionBus("settings-ollama-delete-error-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    asyncio.run(bus.dispatch_intent("app-settings", "removeOllamaModel", ["gemma3:4b"]))

    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaRemoveStatus"] == "error"
    assert "model is busy" in payload["ollamaNotice"]
    assert [row["name"] for row in payload["ollamaInventory"]] == ["gemma3:4b"]
    assert manager.get_ollama_scanned_models() == ["gemma3:4b"]


def test_remove_ollama_model_rejects_disk_only_inventory(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(ollama, "delete", lambda name: calls.append(name))
    bus = SessionBus("settings-ollama-folder-delete-rejected-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "removeOllamaModel", ["stale:model"]))

    assert calls == []
    assert "Refresh the Ollama server inventory" in recorder.messages[-1]["payload"]["ollamaNotice"]


# -- R7.4c: Llama.cpp settings page (reasoning mode, runtime tunables,
# -- GGUF model scan/browse, chat/naming model paths) plus the retroactive
# -- un-defer of the Ollama page's own "Scan Folder..." button, now that
# -- native_dialogs.py exists.


def test_pick_ollama_scan_folder_scans_the_picked_folder(manager, monkeypatch):
    async def _fake_pick_folder(directory=""):
        return "C:/models/ollama"

    monkeypatch.setattr(native_dialogs, "pick_folder", _fake_pick_folder)
    monkeypatch.setattr(
        intents_settings_ollama_module,
        "build_ollama_inventory",
        lambda scan_path: {"models": ["llama3.2:3b"], "scan_mode": "folder", "scan_path": scan_path, "locations": [scan_path]},
    )
    bus = SessionBus("settings-pick-ollama-scan-folder-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickOllamaScanFolder", []))

    assert manager.get_ollama_scanned_models() == ["llama3.2:3b"]
    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaScanStatus"] == "done"


def test_pick_ollama_scan_folder_is_a_no_op_when_cancelled(manager, monkeypatch):
    async def _fake_pick_folder(directory=""):
        return None

    calls = []
    monkeypatch.setattr(native_dialogs, "pick_folder", _fake_pick_folder)
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda scan_path: calls.append(1) or {"models": []})
    bus = SessionBus("settings-pick-ollama-scan-folder-cancel-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickOllamaScanFolder", []))

    assert calls == []
    assert recorder.messages[-1]["payload"]["ollamaScanStatus"] == "idle"


def test_set_llama_cpp_reasoning_level_reapply_failure_reports_a_notice_without_crashing(manager, monkeypatch):
    # Unlike Ollama's reasoning-level reapply, this one has a REAL failure
    # mode: initialize_local_provider re-validates chat_model_path every
    # call, which can raise if the persisted GGUF file no longer exists.
    monkeypatch.setattr(api_provider, "is_local_llama_cpp_mode", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("Llama.cpp model file was not found: C:/gone.gguf")

    monkeypatch.setattr(api_provider, "initialize_local_provider", _boom)
    bus = SessionBus("settings-llama-cpp-reasoning-reapply-failure-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppReasoningLevel", ["off"]))

    # The level is still persisted even though the live reapply failed.
    assert manager.get_llama_cpp_reasoning_level() == "off"
    payload = recorder.messages[-1]["payload"]
    assert "could not be applied to the live model" in payload["llamaCppNotice"]


def test_set_llama_cpp_n_ctx_persists_and_rejects_non_numeric(manager):
    bus = SessionBus("settings-llama-cpp-n-ctx-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppNCtx", [8192]))
    assert manager.get_llama_cpp_n_ctx() == 8192

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppNCtx", ["not-a-number"]))
    assert manager.get_llama_cpp_n_ctx() == 8192  # unchanged, not coerced to garbage


def test_set_llama_cpp_runtime_fields_read_and_write_atomically_across_concurrent_calls(manager, monkeypatch):
    # Mirrors R7.4b's set_ollama_model_assignment atomicity regression test:
    # set_llama_cpp_runtime requires ALL FOUR kwargs every call (no partial
    # update), so a stale pre-await read of the "current" values would
    # silently revert a concurrent change to a DIFFERENT runtime field
    # landing in the window between this call's read and its write.
    # ADR-002 stage 2.7: _set_llama_cpp_runtime_field now lives in
    # backend/api/intents_settings_llama_cpp.py, holding its own
    # `from backend.api._settings_shared import run_locked` binding - see
    # the api-provider atomicity test above for why the patch target has
    # to be that module, not backend.settings.
    real_apply = intents_settings_llama_cpp_module.run_locked
    injected = {"done": False}

    def _apply_with_a_concurrent_runtime_change_in_the_window(mutation, *args):
        if not injected["done"]:
            injected["done"] = True
            manager.set_llama_cpp_runtime(n_ctx=4096, n_gpu_layers=0, n_threads=99, chat_format="")
        return real_apply(mutation, *args)

    monkeypatch.setattr(
        intents_settings_llama_cpp_module, "run_locked", _apply_with_a_concurrent_runtime_change_in_the_window
    )
    bus = SessionBus("settings-llama-cpp-runtime-race-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppNCtx", [16384]))

    assert injected["done"], "the concurrent write never ran - the test no longer exercises the window"
    assert manager.get_llama_cpp_n_ctx() == 16384
    # Must NOT be reverted - the concurrently-set n_threads must survive.
    assert manager.get_llama_cpp_n_threads() == 99


def test_pick_llama_cpp_chat_model_file_stages_path_when_a_file_is_picked(manager, monkeypatch):
    async def _fake_pick_file(file_types=(), directory=""):
        return "C:/models/chat.gguf"

    monkeypatch.setattr(native_dialogs, "pick_file", _fake_pick_file)
    bus = SessionBus("settings-llama-cpp-pick-chat-file-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickLlamaCppChatModelFile", []))

    assert recorder.messages[-1]["payload"]["llamaCppChatModelPath"] == "C:/models/chat.gguf"
    # Staged only - never persisted until Save.
    assert manager.get_llama_cpp_chat_model_path() == ""


def test_pick_llama_cpp_chat_model_file_does_nothing_when_the_dialog_is_cancelled(manager, monkeypatch):
    async def _fake_pick_file(file_types=(), directory=""):
        return None

    monkeypatch.setattr(native_dialogs, "pick_file", _fake_pick_file)
    bus = SessionBus("settings-llama-cpp-pick-chat-file-cancel-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickLlamaCppChatModelFile", []))

    assert recorder.messages == []  # no publish at all when nothing was picked


def test_set_llama_cpp_chat_model_path_stages_without_persisting(manager):
    bus = SessionBus("settings-llama-cpp-set-chat-path-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", ["C:/models/scanned.gguf"]))

    assert recorder.messages[-1]["payload"]["llamaCppChatModelPath"] == "C:/models/scanned.gguf"
    assert manager.get_llama_cpp_chat_model_path() == ""


def test_llama_cpp_cards_follow_staged_paths_not_unselected_scan_results(manager, tmp_path):
    gguf = tmp_path / "selected.gguf"
    gguf.write_bytes(b"unreadable header")
    manager.set_llama_cpp_model_scan_cache(["C:/models/unselected.gguf"], "system", "", [])
    bus = SessionBus("settings-llama-cpp-card-snapshot-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(gguf)]))

    payload = recorder.messages[-1]["payload"]
    assert payload["llamaCppChatModelPath"] == str(gguf)
    assert payload["llamaCppModels"] == [{
        "path": str(gguf),
        "name": "selected.gguf",
        "sizeBytes": len(b"unreadable header"),
        "quantization": "",
        "trainedContextLength": None,
        "capabilities": [],
    }]
    assert manager.get_llama_cpp_chat_model_path() == ""


def test_scan_llama_cpp_system_persists_results_and_reports_done(manager, monkeypatch):
    monkeypatch.setattr(
        api_provider,
        "scan_local_llama_cpp_models",
        lambda scan_path: {"models": ["C:/models/a.gguf"], "scan_mode": "system", "scan_path": "", "locations": ["C:/models"], "truncated": False},
    )
    bus = SessionBus("settings-llama-cpp-scan-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanLlamaCppSystem", []))

    assert manager.get_llama_cpp_scanned_models() == ["C:/models/a.gguf"]
    payload = recorder.messages[-1]["payload"]
    assert payload["llamaCppScanStatus"] == "done"
    assert payload["llamaCppNotice"] == ""


def test_scan_llama_cpp_system_reports_truncated_scans(manager, monkeypatch):
    monkeypatch.setattr(
        api_provider,
        "scan_local_llama_cpp_models",
        lambda scan_path: {"models": [], "scan_mode": "system", "scan_path": "", "locations": [], "truncated": True},
    )
    bus = SessionBus("settings-llama-cpp-scan-truncated-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanLlamaCppSystem", []))

    payload = recorder.messages[-1]["payload"]
    assert payload["llamaCppScanStatus"] == "done"
    assert "stopped early" in payload["llamaCppNotice"]


def test_pick_llama_cpp_scan_folder_scans_the_picked_folder(manager, monkeypatch):
    # R8b: pickLlamaCppScanFolder now shares pick_scan_folder_and_run with
    # pickOllamaScanFolder (see test_pick_ollama_scan_folder_scans_the_picked_folder
    # above) - this covers the Llama.cpp-specific wiring (llama_scan_status/
    # llama_notice, get_llama_cpp_model_scan_path) that had no direct
    # intent-level test before the extraction.
    async def _fake_pick_folder(directory=""):
        return "C:/models/llama"

    monkeypatch.setattr(native_dialogs, "pick_folder", _fake_pick_folder)
    monkeypatch.setattr(
        api_provider,
        "scan_local_llama_cpp_models",
        lambda scan_path: {
            "models": ["C:/models/llama/a.gguf"], "scan_mode": "folder", "scan_path": scan_path,
            "locations": [scan_path], "truncated": False,
        },
    )
    bus = SessionBus("settings-pick-llama-cpp-scan-folder-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickLlamaCppScanFolder", []))

    assert manager.get_llama_cpp_scanned_models() == ["C:/models/llama/a.gguf"]
    payload = recorder.messages[-1]["payload"]
    assert payload["llamaCppScanStatus"] == "done"


def test_pick_llama_cpp_scan_folder_is_a_no_op_when_cancelled(manager, monkeypatch):
    async def _fake_pick_folder(directory=""):
        return None

    calls = []
    monkeypatch.setattr(native_dialogs, "pick_folder", _fake_pick_folder)
    monkeypatch.setattr(api_provider, "scan_local_llama_cpp_models", lambda scan_path: calls.append(1) or {"models": []})
    bus = SessionBus("settings-pick-llama-cpp-scan-folder-cancel-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "pickLlamaCppScanFolder", []))

    assert calls == []
    assert recorder.messages[-1]["payload"]["llamaCppScanStatus"] == "idle"


def test_save_llama_cpp_settings_rejects_missing_chat_path(manager):
    bus = SessionBus("settings-llama-cpp-save-missing-chat-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))

    assert recorder.messages[-1]["payload"]["llamaCppNotice"] == "Chat Model File cannot be empty."
    assert manager.get_llama_cpp_chat_model_path() == ""


def test_save_llama_cpp_settings_rejects_an_invalid_title_path_even_with_a_valid_chat_path(manager, tmp_path):
    chat_gguf = tmp_path / "chat.gguf"
    chat_gguf.write_text("fake gguf bytes")
    bus = SessionBus("settings-llama-cpp-save-invalid-title-test")
    register_settings(bus, manager)
    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(chat_gguf)]))
    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppTitleModelPath", ["C:/does/not/exist-title.gguf"]))
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))

    assert (
        recorder.messages[-1]["payload"]["llamaCppNotice"]
        == "Chat naming model file was not found: C:/does/not/exist-title.gguf"
    )
    assert manager.get_llama_cpp_chat_model_path() == ""  # nothing persisted, not even the valid chat path


def test_save_llama_cpp_settings_persists_on_success_with_an_optional_blank_title(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(api_provider, "is_local_llama_cpp_mode", lambda: False)
    chat_gguf = tmp_path / "chat.gguf"
    chat_gguf.write_text("fake gguf bytes")
    bus = SessionBus("settings-llama-cpp-save-success-test")
    register_settings(bus, manager)
    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(chat_gguf)]))
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))

    assert manager.get_llama_cpp_chat_model_path() == str(chat_gguf)
    assert manager.get_llama_cpp_title_model_override_path() == ""
    assert recorder.messages[-1]["payload"]["llamaCppNotice"] == ""


def test_save_llama_cpp_settings_reapplies_live_only_when_llama_cpp_is_the_active_provider(manager, tmp_path, monkeypatch):
    chat_gguf = tmp_path / "chat.gguf"
    chat_gguf.write_text("fake gguf bytes")
    calls = []
    monkeypatch.setattr(api_provider, "initialize_local_provider", lambda *a, **k: calls.append(a))
    bus = SessionBus("settings-llama-cpp-save-reapply-gate-test")
    register_settings(bus, manager)
    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(chat_gguf)]))

    monkeypatch.setattr(api_provider, "is_local_llama_cpp_mode", lambda: False)
    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))
    assert calls == []
    assert manager.get_llama_cpp_chat_model_path() == str(chat_gguf)  # still persists even when not live-active

    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(chat_gguf)]))
    monkeypatch.setattr(api_provider, "is_local_llama_cpp_mode", lambda: True)
    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))
    assert len(calls) == 1
    assert calls[0][0] == config.LOCAL_PROVIDER_LLAMACPP
    assert calls[0][1]["chat_model_path"] == str(chat_gguf)


def test_save_llama_cpp_settings_aborts_without_persisting_when_the_live_reapply_fails(manager, tmp_path, monkeypatch):
    # The most important defect this shape has to catch: a bad live-init
    # call (e.g. an invalid GGUF file that fails to load) must not
    # persist the new paths at all - Save should be all-or-nothing.
    chat_gguf = tmp_path / "chat.gguf"
    chat_gguf.write_text("fake gguf bytes")
    monkeypatch.setattr(api_provider, "is_local_llama_cpp_mode", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("failed to load model")

    monkeypatch.setattr(api_provider, "initialize_local_provider", _boom)
    bus = SessionBus("settings-llama-cpp-save-reapply-failure-test")
    register_settings(bus, manager)
    asyncio.run(bus.dispatch_intent("app-settings", "setLlamaCppChatModelPath", [str(chat_gguf)]))
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "saveLlamaCppSettings", []))

    assert "Invalid Llama.cpp configuration" in recorder.messages[-1]["payload"]["llamaCppNotice"]
    assert manager.get_llama_cpp_chat_model_path() == ""  # NOT persisted - the whole save aborted


# -- ADR-006 stage 6.5: setProviderMode - the first runtime path back to
# -- Ollama/Llama.cpp from API mode without a restart. Routes through
# -- backend.agents.apply_provider_mode (the same three-way dispatch
# -- bootstrap_provider_state uses) and persists manager.set_current_mode.


def test_set_provider_mode_switches_to_ollama_and_persists_the_mode(manager, monkeypatch):
    applied = []
    monkeypatch.setattr(
        api_provider, "initialize_local_provider", lambda provider, settings=None, **k: applied.append((provider, settings))
    )
    manager.set_current_mode(config.MODE_API_ENDPOINT)  # simulate a running API session
    notifications = NotificationState()
    bus = SessionBus("settings-set-provider-mode-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setProviderMode", [config.MODE_OLLAMA_LOCAL]))

    # The live switch ran through apply_provider_mode's Ollama branch...
    assert applied == [(config.LOCAL_PROVIDER_OLLAMA, {"reasoning_level": manager.get_ollama_reasoning_level()})]
    # ...the choice survives a restart...
    assert manager.get_current_mode() == config.MODE_OLLAMA_LOCAL
    # ...and the session heard about both the banner and the settings state.
    assert notifications.msg_type == "success"
    assert config.MODE_OLLAMA_LOCAL in notifications.message
    assert recorder.messages[-1]["topic"] == "app-settings"


def test_set_provider_mode_rejects_an_unknown_mode_without_touching_state(manager, monkeypatch):
    applied = []
    monkeypatch.setattr(api_provider, "initialize_local_provider", lambda *a, **k: applied.append(a))
    monkeypatch.setattr(api_provider, "initialize_api", lambda *a, **k: applied.append(a))
    notifications = NotificationState()
    bus = SessionBus("settings-set-provider-mode-unknown-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(bus.dispatch_intent("app-settings", "setProviderMode", ["Some Nonsense Mode"]))

    assert applied == []  # no live switch was even attempted
    assert manager.get_current_mode() == config.MODE_OLLAMA_LOCAL  # the persisted default is untouched
    assert notifications.msg_type == "warning"
    assert "Some Nonsense Mode" in notifications.message


def test_set_provider_mode_failure_does_not_persist_the_mode(manager, monkeypatch):
    # A failed live switch must not change what the next restart boots into.
    def _boom(*a, **k):
        raise RuntimeError("ollama daemon unreachable")

    monkeypatch.setattr(api_provider, "initialize_local_provider", _boom)
    manager.set_current_mode(config.MODE_API_ENDPOINT)
    notifications = NotificationState()
    bus = SessionBus("settings-set-provider-mode-failure-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)

    asyncio.run(bus.dispatch_intent("app-settings", "setProviderMode", [config.MODE_OLLAMA_LOCAL]))

    assert manager.get_current_mode() == config.MODE_API_ENDPOINT  # unchanged
    assert notifications.msg_type == "error"
    assert "ollama daemon unreachable" in notifications.message


# -- ADR-012 stage 12.6: providerMode on the app-settings snapshot - the
# -- switcher's read side. setProviderMode (above) has existed since ADR-006
# -- stage 6.5 with nothing in the wire payload ever surfacing which mode was
# -- actually active, so the frontend had no way to render current state.


def test_provider_mode_is_exposed_on_the_app_settings_snapshot(manager):
    bus = SessionBus("settings-provider-mode-snapshot-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.publish("app-settings"))

    # manager.get_current_mode()'s own default (graphlink_settings_store.py).
    assert recorder.messages[-1]["payload"]["providerMode"] == config.MODE_OLLAMA_LOCAL


def test_provider_mode_on_the_snapshot_updates_after_a_successful_switch(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "initialize_local_provider", lambda *a, **k: None)
    manager.set_current_mode(config.MODE_API_ENDPOINT)
    notifications = NotificationState()
    bus = SessionBus("settings-provider-mode-snapshot-switch-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setProviderMode", [config.MODE_OLLAMA_LOCAL]))

    assert recorder.messages[-1]["payload"]["providerMode"] == config.MODE_OLLAMA_LOCAL


def test_provider_mode_on_the_snapshot_is_untouched_by_a_failed_switch(manager, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("ollama daemon unreachable")

    monkeypatch.setattr(api_provider, "initialize_local_provider", _boom)
    manager.set_current_mode(config.MODE_API_ENDPOINT)
    notifications = NotificationState()
    bus = SessionBus("settings-provider-mode-snapshot-failure-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.publish("app-settings"))  # seed one snapshot to inspect below

    asyncio.run(bus.dispatch_intent("app-settings", "setProviderMode", [config.MODE_OLLAMA_LOCAL]))

    # set_provider_mode's except branch (intents_settings_general.py)
    # publishes "notification", never "app-settings" - so no NEW snapshot
    # exists; the only one on record is the seed publish above, still
    # showing the untouched persisted mode.
    app_settings_messages = [m for m in recorder.messages if m["topic"] == "app-settings"]
    assert len(app_settings_messages) == 1
    assert app_settings_messages[-1]["payload"]["providerMode"] == config.MODE_API_ENDPOINT


# -- ADR-012 stage 12.6: setMcpServers - the deferred UI-write half of
# -- ADR-007 stage 7.5's MCP client (backend/mcp_client.py's own module
# -- docstring explicitly deferred this surface to ADR-012). Bulk-replace,
# -- same "whole value" persistence shape as SettingsManager.get_mcp_servers/
# -- set_mcp_servers themselves.


def test_set_mcp_servers_is_registered_on_app_settings(manager):
    bus = SessionBus("settings-set-mcp-servers-registration-test")
    register_settings(bus, manager)

    assert ("app-settings", "setMcpServers") in bus._intents


def test_set_mcp_servers_invalidates_the_builder_registry_cache(manager):
    # SECURITY-FIX regression: AgentDispatcher.builder_tool_registry() caches
    # its ToolRegistry (and connected MCP clients) for the dispatcher's whole
    # lifetime with nothing to invalidate it, so disabling/removing an MCP
    # server - or narrowing its enabled_tools/scopes/approval - in Settings
    # had no effect on a session whose Builder had already started once: the
    # stale registry kept granting the OLD tools under the OLD scopes for
    # the rest of the session. setMcpServers must now clear the cache on
    # every save so the Builder's next start rebuilds from what was just
    # persisted.
    from backend.agents import AgentDispatcher

    dispatcher = AgentDispatcher(manager)
    # Stand in for "a Builder already ran once this session and cached a
    # registry" without paying for a real ToolRegistry/MCP connection build.
    dispatcher._builder_registry = object()

    bus = SessionBus("settings-set-mcp-servers-invalidation-test")
    register_settings(bus, manager, agent_dispatcher=dispatcher)

    asyncio.run(bus.dispatch_intent("app-settings", "setMcpServers", [[{"name": "fs", "command": "npx"}]]))

    assert dispatcher._builder_registry is None


def test_set_mcp_servers_without_a_dispatcher_still_saves(manager):
    # agent_dispatcher is optional (trailing, defaulted None) - callers that
    # don't have one (most of the pre-existing test suite) must keep working
    # exactly as before; the invalidation call is skipped, not a crash.
    bus = SessionBus("settings-set-mcp-servers-no-dispatcher-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setMcpServers", [[{"name": "fs", "command": "npx"}]]))

    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["fs"]


def test_set_mcp_servers_rejects_a_non_list_payload_without_persisting(manager):
    manager.set_mcp_servers([{"name": "fs", "command": "npx"}])  # seed a pre-existing config
    notifications = NotificationState()
    bus = SessionBus("settings-set-mcp-servers-non-list-test")
    bus.register_topic("notification", notifications.payload)
    register_settings(bus, manager, notifications)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "setMcpServers", [{"not": "a list"}]))

    # The seeded config survives untouched...
    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["fs"]
    # ...and the rejection is surfaced, not silent.
    assert notifications.msg_type == "warning"
    assert "malformed" in notifications.message.lower()
    # No new app-settings snapshot was published - only the notification.
    assert all(m["topic"] != "app-settings" for m in recorder.messages)


def test_set_mcp_servers_rejects_a_list_containing_a_non_dict_entry(manager):
    manager.set_mcp_servers([{"name": "fs", "command": "npx"}])  # seed a pre-existing config
    bus = SessionBus("settings-set-mcp-servers-non-dict-entry-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "setMcpServers", [["not a dict"]]))

    assert [entry["name"] for entry in manager.get_mcp_servers()] == ["fs"]


def test_mcp_servers_is_exposed_on_the_app_settings_snapshot(manager):
    manager.set_mcp_servers([{"name": "git", "command": "uvx", "enabled": False}])
    bus = SessionBus("settings-mcp-servers-snapshot-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.publish("app-settings"))

    servers = recorder.messages[-1]["payload"]["mcpServers"]
    assert len(servers) == 1
    assert servers[0]["name"] == "git"
    assert servers[0]["command"] == "uvx"
    assert servers[0]["enabled"] is False
    # camelCase on the wire, not SettingsManager's own snake_case.
    assert "enabledTools" in servers[0]
    assert "enabled_tools" not in servers[0]


# -- Workspace Agent: trusted folders can be reviewed and revoked --------


def test_workspace_agent_trusted_folders_are_listed_and_revoked_individually(manager):
    project_a, project_b = "/projects/alpha", "/projects/beta"
    manager.add_harness_trusted_dir(project_a)
    manager.add_harness_trusted_dir(project_b)
    bus = SessionBus("settings-workspace-trust-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.publish("app-settings"))
    assert recorder.messages[-1]["payload"]["harnessTrustedDirs"] == [project_a, project_b]
    assert ("app-settings", "revokeHarnessTrustedDir") in bus._intents

    asyncio.run(bus.dispatch_intent("app-settings", "revokeHarnessTrustedDir", [project_a]))
    assert recorder.messages[-1]["payload"]["harnessTrustedDirs"] == [project_b]
    assert manager.get_harness_trusted_dirs() == [project_b]
    assert SettingsManager(manager.state_file).get_harness_trusted_dirs() == [project_b]


def test_workspace_agent_revocation_rejects_invalid_or_unlisted_paths(manager):
    project = "/projects/keep"
    manager.add_harness_trusted_dir(project)
    bus = SessionBus("settings-workspace-trust-invalid-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    for invalid in (None, "", [], {"path": project}):
        asyncio.run(bus.dispatch_intent("app-settings", "revokeHarnessTrustedDir", [invalid]))
        assert manager.get_harness_trusted_dirs() == [project]
    assert not recorder.messages, "malformed requests must not publish a settings change"

    # An unlisted path cannot revoke a different grant, even if its name is
    # a parent of the trusted directory.
    asyncio.run(bus.dispatch_intent("app-settings", "revokeHarnessTrustedDir", ["/projects"]))
    assert manager.get_harness_trusted_dirs() == [project]

    asyncio.run(bus.dispatch_intent("app-settings", "revokeHarnessTrustedDir", [project]))
    asyncio.run(bus.dispatch_intent("app-settings", "revokeHarnessTrustedDir", [project]))
    assert manager.get_harness_trusted_dirs() == []


def test_workspace_agent_revocation_retires_idle_processes_but_defers_active_tasks(
    manager, tmp_path,
):
    from unittest.mock import Mock

    from backend.agent_dispatch.harness import HarnessDispatchOps
    from backend.harness.shell_sessions import ShellSessionRegistry
    from backend.harness.tools_python import PythonReplRegistry

    project = tmp_path / "trusted"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    manager.add_harness_trusted_dir(str(project))
    manager.add_harness_trusted_dir(str(other))

    dispatcher = HarnessDispatchOps()
    shells = ShellSessionRegistry()
    repls = PythonReplRegistry()
    shell_processes = {}
    interpreters = {}
    for workspace_id, root in (("idle", project), ("active", project), ("other", other)):
        shells.bind_root(workspace_id, root)
        shell_processes[workspace_id] = Mock()
        shells._by_workspace[workspace_id] = {"dev-server": shell_processes[workspace_id]}
        interpreters[workspace_id] = Mock()
        repls._repls[workspace_id] = (interpreters[workspace_id], root)
        repls._profiles[workspace_id] = "host"
    dispatcher._harness_shell_sessions = shells
    dispatcher._harness_python_repls = repls
    dispatcher._harness_active_workspaces = {"running-request": "active"}
    idle_grants = dispatcher.bind_harness_session_grants("idle", project)
    active_grants = dispatcher.bind_harness_session_grants("active", project)
    other_grants = dispatcher.bind_harness_session_grants("other", other)
    idle_grants.add("fs.write")
    active_grants.add("fs.edit")
    other_grants.add("fs.write")

    bus = SessionBus("settings-revoke-processes-test")
    register_settings(bus, manager, agent_dispatcher=dispatcher)
    asyncio.run(bus.dispatch_intent(
        "app-settings", "revokeHarnessTrustedDir", [str(project)],
    ))

    assert manager.get_harness_trusted_dirs() == [str(other)]
    assert not idle_grants and not active_grants
    assert other_grants == {"fs.write"}, "unrelated roots retain consent"
    shell_processes["idle"].stop.assert_called_once_with()
    interpreters["idle"].stop.assert_called_once_with()
    shell_processes["active"].stop.assert_not_called()
    interpreters["active"].stop.assert_not_called()
    shell_processes["other"].stop.assert_not_called()
    interpreters["other"].stop.assert_not_called()

    # The running task's frozen root remains usable until the worker exits;
    # then its finalizer drains the pending revocation.
    dispatcher._harness_active_workspaces.pop("running-request")
    asyncio.run(dispatcher._retire_revoked_harness_roots())
    shell_processes["active"].stop.assert_called_once_with()
    interpreters["active"].stop.assert_called_once_with()
    assert not shells._roots.get("active")
    assert "active" not in repls._repls
    assert shells._roots["other"] == other.resolve()
    assert "other" in repls._repls

    # A pending active-run approval may still resolve after revocation. It
    # must land only in the detached old set, not in the next task's grants.
    active_grants.add("fs.write")
    manager.add_harness_trusted_dir(str(project))
    dispatcher.harness_root_granted(str(project))
    renewed = dispatcher.bind_harness_session_grants("active", project)
    assert renewed is not active_grants
    assert renewed == set(), "regranting a folder must not reapprove fs writes"
    assert other_grants == {"fs.write"}

    from backend.providers.base import ToolCall, ToolSpec
    from backend.tools import FS_WRITE, RunContext, ToolRegistry, ToolResult

    prompted = []

    async def approve(call):
        prompted.append(call.arguments["path"])
        return True

    async def write(call, ctx):
        return ToolResult(content="ok")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(name="fs.write", description="write", input_schema={"type": "object"}),
        write, scopes={FS_WRITE}, approval="once",
    )
    ctx = RunContext(
        granted_scopes=frozenset({FS_WRITE}), request_approval=approve,
        session_grants=renewed,
    )
    result = asyncio.run(registry.invoke(
        ToolCall(id="new-file", name="fs.write",
                 arguments={"path": "new-file.txt", "content": "new"}),
        ctx,
    ))
    assert not result.is_error
    assert prompted == ["new-file.txt"], "first write after regrant must prompt"


# -- ADR-008 stage 8.6: Builder recipes ---------------------------------------

def test_get_recipes_defaults_to_an_empty_list(manager):
    assert manager.get_recipes() == []


def test_recipes_round_trip_normalized(manager):
    manager.set_recipes([
        {"name": " My recipe ", "goal": "do the thing", "steps": ["a", " b ", ""],
         "mode": "autopilot", "description": "d"},
        {"name": "", "goal": "nameless - dropped"},
        "not a dict",
        {"name": "goalless - dropped"},
        {"name": "bad mode", "goal": "g", "mode": "warp-speed"},
    ])
    recipes = manager.get_recipes()
    assert [r["name"] for r in recipes] == ["My recipe", "bad mode"]
    assert recipes[0]["steps"] == ["a", "b"]
    assert recipes[0]["mode"] == "autopilot"
    assert recipes[1]["mode"] == "copilot", "an unknown mode normalizes to copilot"


def test_set_recipes_replaces_the_whole_list(manager):
    manager.set_recipes([{"name": "one", "goal": "g"}])
    manager.set_recipes([{"name": "two", "goal": "g"}])
    assert [r["name"] for r in manager.get_recipes()] == ["two"]


# -- MCP env values are secrets: encrypted at rest, never on the wire --------


def test_mcp_env_values_are_encrypted_at_rest_and_never_sent_on_the_wire(tmp_path):
    """The regression this closes: per-server `env` was introduced to stop MCP
    servers inheriting the backend's whole environment, but the values it
    holds - a GITHUB_TOKEN, a BRAVE_API_KEY - were written to session.dat as
    plaintext JSON AND republished in every app-settings payload, while the
    API keys sitting beside them were encrypted and write-only."""
    import json as _json

    from graphlink_settings_store import SettingsManager as _SettingsManager

    state_file = tmp_path / "session.dat"
    manager = _SettingsManager(state_file)
    manager.set_mcp_servers([
        {"name": "gh", "command": "npx", "env": {"GITHUB_TOKEN": "ghp_super_secret_value"}},
    ])

    # 1. Not readable as plaintext in the settings file.
    on_disk = state_file.read_text(encoding="utf-8")
    assert "ghp_super_secret_value" not in on_disk, "MCP env value stored in plaintext"
    # The NAME is fine - it is not the secret, and Settings lists it.
    assert "GITHUB_TOKEN" in on_disk

    # 2. The spawn path still gets the real value back.
    servers = manager.get_mcp_servers()
    assert servers[0]["env"] == {"GITHUB_TOKEN": "ghp_super_secret_value"}

    # 3. The wire payload carries the name and NOT the value.
    wire = _mcp_servers_for_wire(manager)
    assert wire[0]["envKeys"] == ["GITHUB_TOKEN"]
    assert "env" not in wire[0]
    assert "ghp_super_secret_value" not in _json.dumps(wire)


def test_editing_another_server_does_not_wipe_configured_env_values(tmp_path):
    """Because the wire no longer echoes env values back, an ordinary edit -
    toggling one server's checkbox - sends the whole list WITHOUT them. That
    must mean "leave them alone", not "clear them"."""
    from graphlink_settings_store import SettingsManager as _SettingsManager

    manager = _SettingsManager(tmp_path / "session.dat")
    manager.set_mcp_servers([
        {"name": "gh", "command": "npx", "env": {"GITHUB_TOKEN": "ghp_keep_me"}},
        {"name": "fs", "command": "uvx", "env": {}},
    ])
    ids = {s["name"]: s["id"] for s in manager.get_mcp_servers()}

    # Exactly what the settings page now sends when the user unticks "fs":
    # every field it knows about (including the id it was assigned on the
    # first call, echoed back exactly as the wire delivered it), and no
    # `env` at all.
    manager.set_mcp_servers([
        {"id": ids["gh"], "name": "gh", "command": "npx"},
        {"id": ids["fs"], "name": "fs", "command": "uvx", "enabled": False},
    ])

    servers = {s["name"]: s for s in manager.get_mcp_servers()}
    assert servers["gh"]["env"] == {"GITHUB_TOKEN": "ghp_keep_me"}, "an unrelated edit erased a configured secret"
    assert servers["fs"]["enabled"] is False


def test_editing_another_server_sharing_the_same_name_no_longer_swaps_env_values(tmp_path):
    """REVIEW-FIX regression: preserved_env used to be keyed by `name` alone.
    Two servers can share a name - nothing has ever enforced uniqueness on
    it - so an edit to one that omits `env` could silently adopt the OTHER
    same-named server's secret, or vice versa. Keying by the server-assigned
    `id` instead makes that impossible: same name, different id, no swap."""
    from graphlink_settings_store import SettingsManager as _SettingsManager

    manager = _SettingsManager(tmp_path / "session.dat")
    manager.set_mcp_servers([
        {"name": "search", "command": "npx", "env": {"BRAVE_API_KEY": "brave-secret"}},
        {"name": "search", "command": "uvx", "env": {"OTHER_KEY": "other-secret"}},
    ])
    before = manager.get_mcp_servers()
    ids = [s["id"] for s in before]
    assert ids[0] != ids[1]

    # Round-trip both, echoing each its OWN id, with no `env` on either -
    # exactly what toggling an unrelated third server would send.
    manager.set_mcp_servers([
        {"id": ids[0], "name": "search", "command": "npx"},
        {"id": ids[1], "name": "search", "command": "uvx"},
    ])

    after = manager.get_mcp_servers()
    assert after[0]["env"] == {"BRAVE_API_KEY": "brave-secret"}
    assert after[1]["env"] == {"OTHER_KEY": "other-secret"}


def test_an_explicit_env_still_replaces_what_is_stored(tmp_path):
    """The preservation rule must not make env impossible to change or clear:
    an entry that DOES carry `env` is authoritative for that server."""
    from graphlink_settings_store import SettingsManager as _SettingsManager

    manager = _SettingsManager(tmp_path / "session.dat")
    manager.set_mcp_servers([{"name": "gh", "command": "npx", "env": {"OLD": "1"}}])

    manager.set_mcp_servers([{"name": "gh", "command": "npx", "env": {"NEW": "2"}}])
    assert manager.get_mcp_servers()[0]["env"] == {"NEW": "2"}

    manager.set_mcp_servers([{"name": "gh", "command": "npx", "env": {}}])
    assert manager.get_mcp_servers()[0]["env"] == {}


def test_switching_cloud_profiles_preserves_scoped_routes_endpoints_and_credentials(manager, monkeypatch):
    from graphlink_cloud_providers import CLOUD_PROVIDERS

    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    runtime = api_provider.ProviderRuntime()
    bus = SessionBus("cloud-profile-roundtrip")
    register_settings(bus, manager, provider_runtime=runtime)
    composer_refreshes = []
    bus.register_topic("app-composer", lambda: composer_refreshes.append(runtime.snapshot().api_provider_type) or {})
    custom = "https://private.example/v1"

    def save(name, url, key, models):
        asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", [name, url, key, models]))

    save(config.API_PROVIDER_OPENAI, custom, "proxy-key", {config.TASK_CHAT: "private-model",
                                                          config.TASK_IMAGE_GEN: "private-image"})
    save("DeepSeek", "https://untrusted.example/v1", "deepseek-key", {config.TASK_CHAT: "deepseek-model"})
    save("OpenAI", "", "direct-key", {config.TASK_CHAT: "gpt-model"})
    save(config.API_PROVIDER_OPENAI, custom, "", {config.TASK_CHAT: "private-model"})
    assert runtime.snapshot().api_key == "proxy-key"
    assert runtime.snapshot().api_models[config.TASK_TITLE] == "private-model"
    assert runtime.snapshot().api_models[config.TASK_IMAGE_GEN] is None
    assert composer_refreshes == [config.API_PROVIDER_OPENAI, "DeepSeek", "OpenAI", config.API_PROVIDER_OPENAI]
    reloaded = SettingsManager(manager.state_file)
    assert reloaded.get_api_base_url("DeepSeek") == CLOUD_PROVIDERS["DeepSeek"].base_url
    assert reloaded.get_api_base_url(config.API_PROVIDER_OPENAI) == custom
    assert reloaded.get_provider_key("DeepSeek") == "deepseek-key"
    assert reloaded.get_provider_key("OpenAI") == "direct-key"
    assert reloaded.get_api_models("DeepSeek") == {config.TASK_CHAT: "deepseek-model"}
    asyncio.run(bus.dispatch_intent("app-settings", "resetApiSettings", []))
    assert runtime.is_local_ollama_mode()
    assert not runtime.snapshot().api_key
    assert manager.get_current_mode() == config.MODE_OLLAMA_LOCAL
    assert manager.get_api_provider() == "OpenAI"


def test_environment_key_is_usable_only_on_its_bound_service_and_never_persisted(manager, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "environment-secret")
    calls = []
    monkeypatch.setattr(api_provider, "_build_api_client",
                        lambda p, k, u: calls.append((p, k, u)) or (object(), k, u))
    runtime = api_provider.ProviderRuntime()
    bus = SessionBus("cloud-environment-key")
    register_settings(bus, manager, provider_runtime=runtime)
    recorder = Recorder()
    bus.attach(recorder)
    asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", [
        "DeepSeek", "https://not-deepseek.example/v1", "", {config.TASK_CHAT: "my-model"},
    ]))
    assert calls == [("DeepSeek", "environment-secret", "https://api.deepseek.com")]
    assert manager.get_provider_key("DeepSeek") == ""
    assert "environment-secret" not in manager.state_file.read_text()
    assert "environment-secret" not in str(recorder.messages)
    assert recorder.messages[-1]["payload"]["apiKeySource"]["deepseek"] == "environment"

    monkeypatch.setenv("OPENAI_API_KEY", "openai-environment-secret")
    asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", [
        config.API_PROVIDER_OPENAI, "https://private.example/v1", "", {config.TASK_CHAT: "my-model"},
    ]))
    assert len(calls) == 1


def test_failed_cloud_settings_write_preserves_saved_and_live_profile(manager, monkeypatch):
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: (object(), k, u))
    runtime = api_provider.ProviderRuntime()
    bus = SessionBus("disk-failure")
    notices = NotificationState()
    bus.register_topic("notification", notices.payload)
    register_settings(bus, manager, notices, provider_runtime=runtime)

    def save(name):
        asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", [
            name, "", name + "-key", {config.TASK_CHAT: "my-model"},
        ]))

    save("DeepSeek")
    before = manager.state_file.read_text()
    def disk_full(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(manager, "_save_state", disk_full)
    save("Moonshot AI")
    assert notices.msg_type == "error" and "disk full" in notices.message
    assert manager.state_file.read_text() == before
    assert manager.get_api_provider() == "DeepSeek"
    assert manager.get_provider_key("Moonshot AI") == ""
    assert runtime.snapshot().api_provider_type == "DeepSeek"


def test_reset_discards_inflight_catalog_even_when_another_session_requested_it(manager, monkeypatch):

    started, resume = threading.Event(), threading.Event()
    def list_models(*_args):
        started.set()
        assert resume.wait(5)
        return ["stale-model"]

    monkeypatch.setattr(api_provider, "list_models_for_config", list_models)
    a, b = SessionBus("refresh"), SessionBus("reset")
    register_settings(a, manager, provider_runtime=api_provider.ProviderRuntime())
    register_settings(b, manager, provider_runtime=api_provider.ProviderRuntime())
    async def interleave():
        pending = asyncio.create_task(a.dispatch_intent("app-settings", "loadApiModels", ["DeepSeek", "key", ""]))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            await b.dispatch_intent("app-settings", "resetApiSettings", [])
        finally:
            resume.set()
        await pending
    asyncio.run(interleave())
    assert manager.get_api_model_catalog("DeepSeek", include_draft=True) == []
    assert SettingsManager(manager.state_file).get_api_model_catalog("DeepSeek") == []


@pytest.mark.parametrize(("provider", "valid", "invalid"), [
    ("ByteDance ModelArk", "https://ark.cn-beijing.volces.com/api/v3", "https://volces.com.evil.example/api/v3"),
    ("Amazon Bedrock", "https://bedrock-mantle.eu-west-1.api.aws/v1", "https://bedrock-mantle.eu-west-1.api.aws.evil/v1"),
    ("Azure OpenAI", "https://resource.openai.azure.com/openai/v1", "https://resource.openai.azure.com@evil/openai/v1"),
    ("Google Vertex AI", "https://aiplatform.googleapis.com/v1/projects/graphlink/locations/global/endpoints/openapi",
     "https://other.example/v1/projects/graphlink/locations/global/endpoints/openapi"),
    ("Alibaba Cloud Model Studio", "https://ws-demo.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
     "http://ws-demo.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"),
])
def test_cloud_deployment_urls_bind_to_vendor_destinations(provider, valid, invalid):
    from graphlink_cloud_providers import CLOUD_PROVIDERS

    profile = CLOUD_PROVIDERS[provider]
    assert profile.endpoint(valid + "/") == valid
    with pytest.raises(ValueError):
        profile.endpoint(invalid)


def test_keyless_local_endpoint_drops_a_previous_remote_key(manager, monkeypatch):
    # Both the live activation and a later cold start must see a keyless URL.
    runtime = api_provider.ProviderRuntime()
    bus = SessionBus("keyless-custom")
    register_settings(bus, manager, provider_runtime=runtime)
    calls = []
    monkeypatch.setattr(api_provider, "_build_api_client", lambda p, k, u: calls.append((u, k)) or (object(), k, u))
    for endpoint, key in (("https://remote.example/v1", "remote-secret"), ("http://127.0.0.1:8000/v1", "")):
        asyncio.run(bus.dispatch_intent("app-settings", "saveApiConfiguration", [
            config.API_PROVIDER_OPENAI, endpoint, key, {config.TASK_CHAT: "chat"},
        ]))
    assert calls == [("https://remote.example/v1", "remote-secret"), ("http://127.0.0.1:8000/v1", "")]
    reloaded = SettingsManager(manager.state_file)
    assert reloaded.get_openai_key() == ""
    assert reloaded.get_api_base_url() == "http://127.0.0.1:8000/v1"


# -- Knowledge source settings: persistence, capability discovery, consent --


def test_knowledge_settings_intent_persists_ollama_and_off(manager, monkeypatch):
    bus = SessionBus("settings-knowledge-persist")
    register_settings(bus, manager)
    monkeypatch.setattr(api_provider, "ollama_supports_embedding", lambda model: model == "nomic-embed-text:latest")

    asyncio.run(bus.dispatch_intent(
        "app-settings", "setKnowledgeEmbedding", ["ollama", "nomic-embed-text:latest", "", False],
    ))
    assert manager.get_knowledge_embedding_settings()["model"] == "nomic-embed-text:latest"
    assert SettingsManager(manager.state_file).get_knowledge_embedding_settings()["source"] == "ollama"

    asyncio.run(bus.dispatch_intent(
        "app-settings", "setKnowledgeEmbedding", ["ollama", "llama3:latest", "", False],
    ))
    assert manager.get_knowledge_embedding_settings()["model"] == "nomic-embed-text:latest"

    asyncio.run(bus.dispatch_intent("app-settings", "setKnowledgeEmbedding", ["off", "", "", False]))
    assert manager.get_knowledge_embedding_settings()["source"] == "off"


def test_knowledge_settings_cloud_requires_explicit_consent(manager, monkeypatch):
    bus = SessionBus("settings-knowledge-cloud-consent")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent(
        "app-settings", "setKnowledgeEmbedding", ["cloud", "text-embedding-3-small", "OpenAI", False],
    ))
    assert manager.get_knowledge_embedding_settings()["source"] == "off"
    assert "explicit consent" in recorder.messages[-1]["payload"]["knowledgeNotice"]

    asyncio.run(bus.dispatch_intent(
        "app-settings", "setKnowledgeEmbedding", ["cloud", "text-embedding-3-small", "OpenAI", True],
    ))
    assert manager.get_knowledge_embedding_settings()["source"] == "cloud"
    assert recorder.messages[-1]["payload"]["knowledgeCloudOptIn"] is True

    # Testing a cloud source without consent must not construct a client.
    def forbidden(*_args):
        raise AssertionError("No cloud client without consent")

    monkeypatch.setattr(api_provider, "_build_api_client", forbidden)
    asyncio.run(bus.dispatch_intent(
        "app-settings", "testKnowledgeEmbedding", ["cloud", "text-embedding-3-small", "OpenAI", False],
    ))
    payload = recorder.messages[-1]["payload"]
    assert payload["knowledgeTestStatus"] == "error"
    assert "consent" in payload["knowledgeNotice"]


def test_knowledge_scan_lists_embedding_models_first_and_suggests_nomic(manager, monkeypatch):
    bus = SessionBus("settings-knowledge-model-scan")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    models = ("llama3:8b", "mxbai-embed-large:latest", "nomic-embed-text:latest")
    monkeypatch.setattr(
        intents_settings_ollama_module, "build_ollama_inventory",
        lambda _scan_path: {
            "models": list(models), "scan_mode": "server", "source": "server",
            "server_reachable": True,
            "inventory": [
                {
                    "name": name, "capabilities": ["chat"] if name == "llama3:8b" else ["embeddings"],
                    "family": "", "parameterSize": "", "quantization": "",
                    "sizeBytes": None, "trainedContextLength": None, "loaded": False,
                    "memoryBytes": None, "vramBytes": None, "source": "server",
                }
                for name in models
            ],
        },
    )

    asyncio.run(bus.dispatch_intent("app-settings", "scanKnowledgeOllamaModels", []))
    payload = recorder.messages[-1]["payload"]
    assert payload["knowledgeScanStatus"] == "done"
    assert payload["knowledgeOllamaModels"] == [
        "nomic-embed-text:latest", "mxbai-embed-large:latest", "llama3:8b",
    ]
    assert payload["knowledgeOllamaCapableModels"] == [
        "nomic-embed-text:latest", "mxbai-embed-large:latest",
    ]
    assert payload["ollamaScanStatus"] == "done"
    assert payload["ollamaInventorySource"] == "server"
    assert payload["ollamaServerReachable"] is True
    assert [item["name"] for item in payload["ollamaInventory"]] == list(models)
    assert manager.get_ollama_scanned_models() == sorted(models, key=str.lower)


def test_shared_ollama_inventory_refresh_is_visible_to_both_settings_pages(manager, monkeypatch):
    calls = []
    inventory = [{
        "name": "nomic-embed-text:latest", "sizeBytes": 900000000,
        "family": "bert", "parameterSize": "137M", "quantization": "F16",
        "capabilities": ["embeddings"], "trainedContextLength": 8192,
        "loaded": True, "memoryBytes": 1500000000, "vramBytes": 750000000,
        "source": "server",
    }]

    def fake_scan(_scan_path):
        calls.append(1)
        return {
            "models": ["nomic-embed-text:latest"], "inventory": inventory,
            "source": "server", "scan_mode": "server", "server_reachable": True,
        }

    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", fake_scan)
    bus = SessionBus("shared-ollama-inventory")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    first = recorder.messages[-1]["payload"]
    assert first["ollamaInventory"] == inventory
    assert first["knowledgeOllamaModels"] == ["nomic-embed-text:latest"]
    assert first["knowledgeOllamaCapableModels"] == ["nomic-embed-text:latest"]
    assert first["ollamaScanStatus"] == first["knowledgeScanStatus"] == "done"

    asyncio.run(bus.dispatch_intent("app-settings", "scanKnowledgeOllamaModels", []))
    second_payload = recorder.messages[-1]["payload"]
    assert len(calls) == 2
    assert second_payload["ollamaInventory"] == first["ollamaInventory"]
    assert second_payload["ollamaServerReachable"] is True


def test_knowledge_test_status_reports_synthetic_model_response(manager, monkeypatch):
    from backend.api import intents_settings_knowledge

    bus = SessionBus("settings-knowledge-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    inputs = []
    monkeypatch.setattr(
        intents_settings_knowledge, "test_embedding_choice",
        lambda *_args: inputs.append(_args) or 768,
    )

    asyncio.run(bus.dispatch_intent(
        "app-settings", "testKnowledgeEmbedding", ["ollama", "nomic-embed-text:latest", "", False],
    ))
    assert inputs
    assert recorder.messages[-1]["payload"]["knowledgeTestStatus"] == "done"
    assert "768 dimensions" in recorder.messages[-1]["payload"]["knowledgeNotice"]


def test_knowledge_test_publishes_running_during_cold_ollama_load(manager, monkeypatch):

    from backend.api import intents_settings_knowledge

    bus = SessionBus("settings-knowledge-cold-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)
    started = threading.Event()
    release = threading.Event()

    def cold_embedding(*_args):
        started.set()
        if not release.wait(5):
            raise AssertionError("Cold embedding test was not released")
        return 768

    monkeypatch.setattr(intents_settings_knowledge, "test_embedding_choice", cold_embedding)

    async def exercise():
        test_task = asyncio.create_task(bus.dispatch_intent(
            "app-settings", "testKnowledgeEmbedding",
            ["ollama", "nomic-embed-text:latest", "", False],
        ))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(started.wait, 5), timeout=6)
            payload = recorder.messages[-1]["payload"]
            assert payload["knowledgeTestStatus"] == "running"
            assert payload["knowledgeNotice"] == ""
        finally:
            release.set()
        await test_task

    asyncio.run(exercise())
    payload = recorder.messages[-1]["payload"]
    assert payload["knowledgeTestStatus"] == "done"
    assert "768 dimensions" in payload["knowledgeNotice"]



async def _await_ollama_start(recorder):
    # Start returns a WS acknowledgement immediately; state settles in a task.
    for _ in range(200):
        if recorder.messages and recorder.messages[-1]["payload"]["ollamaStartStatus"] == "idle":
            return
        await asyncio.sleep(0.01)
    pytest.fail("Ollama start did not settle")


async def _await_ollama_inventory(recorder):
    for _ in range(200):
        if (recorder.messages and recorder.messages[-1]["payload"]["ollamaScanStatus"] == "done"
                and recorder.messages[-1]["payload"]["ollamaInventorySource"] == "server"):
            return
        await asyncio.sleep(0.01)
    pytest.fail("Ollama inventory did not refresh")


def test_ollama_connect_replaces_disk_only_inventory_without_another_manual_refresh(manager, monkeypatch):
    statuses = iter(("installed", "running", "running"))
    monkeypatch.setattr(intents_settings_ollama_module, "check_ollama_server_status", lambda: next(statuses))
    scans = []

    def scan(_path):
        scans.append("scan")
        if len(scans) == 1:
            return {
                "models": ["qwen:latest"], "inventory": [{
                    "name": "qwen:latest", "source": "folder", "family": "",
                    "capabilities": [], "loaded": None,
                }],
                "source": "folder", "server_reachable": False, "server_status": "installed",
                "scan_mode": "system", "scan_path": "", "locations": [],
            }
        return {
            "models": ["qwen:latest"], "inventory": [{
                "name": "qwen:latest", "source": "server", "family": "qwen",
                "parameterSize": "4B", "capabilities": ["chat", "tools"],
                "loaded": False, "trainedContextLength": 32768,
            }],
            "source": "server", "server_reachable": True, "server_status": "running",
            "scan_mode": "server", "scan_path": "", "locations": [],
        }

    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", scan)
    bus = SessionBus("settings-ollama-connect-refresh-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def exercise():
        await bus.dispatch_intent("app-settings", "scanOllamaSystem", [])
        assert recorder.messages[-1]["payload"]["ollamaInventorySource"] == "folder"
        await bus.dispatch_intent("app-settings", "checkOllamaStatus", [])
        assert len(scans) == 1  # Offline health polling remains cheap.
        await bus.dispatch_intent("app-settings", "checkOllamaStatus", [])
        await _await_ollama_inventory(recorder)
        connected = recorder.messages[-1]["payload"]
        assert connected["ollamaServerStatus"] == "running"
        assert connected["ollamaInventorySource"] == "server"
        assert connected["ollamaInventory"][0]["family"] == "qwen"
        assert connected["ollamaInventory"][0]["capabilities"] == ["chat", "tools"]
        assert connected["ollamaInventory"][0]["trainedContextLength"] == 32768
        assert manager.get_ollama_scanned_models() == ["qwen:latest"]

        await bus.dispatch_intent("app-settings", "checkOllamaStatus", [])
        assert len(scans) == 2  # No expensive rescan on each connected poll.

    asyncio.run(exercise())


def test_start_ollama_reports_starting_then_running_without_model_download(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama", lambda: calls.append("start") or True)
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama_server_fallback",
                        lambda: pytest.fail("Healthy GUI launch must not start another server"))
    monkeypatch.setattr(intents_settings_ollama_module, "check_ollama_server_status", lambda: "running")
    scans = []

    def scan(_path):
        scans.append("scan")
        return {
            "models": [], "inventory": [], "source": "server",
            "server_reachable": True, "server_status": "running",
            "scan_mode": "server", "scan_path": "", "locations": [],
        }

    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", scan)
    monkeypatch.setattr(ollama, "pull", lambda *_args, **_kwargs: pytest.fail("Start must not download models"))
    bus = SessionBus("settings-start-ollama-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def exercise():
        await bus.dispatch_intent("app-settings", "startOllama", [])
        assert recorder.messages[-1]["payload"]["ollamaStartStatus"] == "starting"
        await _await_ollama_start(recorder)
        await _await_ollama_inventory(recorder)

    asyncio.run(exercise())
    assert calls == ["start"]
    assert scans == ["scan"]
    assert any(item["payload"]["ollamaStartStatus"] == "starting" for item in recorder.messages)
    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaStartStatus"] == "idle"
    assert payload["ollamaServerStatus"] == "running"
    assert payload["ollamaServerReachable"] is True
    assert payload["ollamaStartError"] == ""


def test_start_ollama_tries_cli_after_tray_does_not_serve(manager, monkeypatch):
    calls = []
    statuses = iter(("installed", "running"))
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama",
                        lambda: calls.append("tray") or True)
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama_server_fallback",
                        lambda: calls.append("cli") or True)
    monkeypatch.setattr(intents_settings_ollama_module, "check_ollama_server_status",
                        lambda: next(statuses))
    monkeypatch.setattr(intents_settings_ollama_module, "OLLAMA_TRAY_START_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(intents_settings_ollama_module, "OLLAMA_CLI_START_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda _path: {
        "models": [], "inventory": [], "source": "server", "server_reachable": True,
        "server_status": "running", "scan_mode": "server",
    })
    bus = SessionBus("settings-start-ollama-tray-fallback-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def exercise():
        await bus.dispatch_intent("app-settings", "startOllama", [])
        await _await_ollama_start(recorder)
        await _await_ollama_inventory(recorder)

    asyncio.run(exercise())
    assert calls == ["tray", "cli"]
    assert recorder.messages[-1]["payload"]["ollamaServerStatus"] == "running"
    assert recorder.messages[-1]["payload"]["ollamaStartError"] == ""


@pytest.mark.parametrize("fallback_available", [True, False])
def test_start_ollama_fails_boundedly_when_neither_launch_brings_up_server(
    manager, monkeypatch, fallback_available,
):
    calls = []
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama",
                        lambda: calls.append("tray") or True)
    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama_server_fallback",
                        lambda: calls.append("fallback") or fallback_available)
    monkeypatch.setattr(intents_settings_ollama_module, "check_ollama_server_status", lambda: "installed")
    monkeypatch.setattr(intents_settings_ollama_module, "OLLAMA_TRAY_START_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(intents_settings_ollama_module, "OLLAMA_CLI_START_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory",
                        lambda _path: pytest.fail("Unreachable server cannot provide verified inventory"))
    bus = SessionBus("settings-start-ollama-no-server-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def exercise():
        await bus.dispatch_intent("app-settings", "startOllama", [])
        await _await_ollama_start(recorder)

    asyncio.run(exercise())
    assert calls == ["tray", "fallback"]
    payload = recorder.messages[-1]["payload"]
    assert payload["ollamaStartStatus"] == "idle"
    assert payload["ollamaServerStatus"] == "installed"
    assert payload["ollamaServerReachable"] is False
    assert "did not start a responding server" in payload["ollamaStartError"]
    assert "manually" in payload["ollamaStartError"]


def test_start_ollama_refuses_uninstalled_app_and_surfaces_spawn_failures(manager, monkeypatch):
    def missing():
        raise FileNotFoundError("Ollama is not installed")

    monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama", missing)
    monkeypatch.setattr(intents_settings_ollama_module, "build_ollama_inventory", lambda _path: {
        "models": [], "inventory": [], "source": "server", "server_reachable": True,
        "server_status": "running", "scan_mode": "server",
    })
    bus = SessionBus("settings-start-ollama-failure-test")
    register_settings(bus, manager)
    recorder = Recorder()
    bus.attach(recorder)

    async def exercise():
        await bus.dispatch_intent("app-settings", "startOllama", [])
        await _await_ollama_start(recorder)
        payload = recorder.messages[-1]["payload"]
        assert payload["ollamaServerStatus"] == "not_found"
        assert payload["ollamaStartStatus"] == "idle"
        assert "could not find" in payload["ollamaStartError"].lower()

        # Starting Ollama externally must clear a stale failure banner on connect.
        monkeypatch.setattr(intents_settings_ollama_module, "check_ollama_server_status", lambda: "running")
        await bus.dispatch_intent("app-settings", "checkOllamaStatus", [])
        assert recorder.messages[-1]["payload"]["ollamaServerStatus"] == "running"
        assert recorder.messages[-1]["payload"]["ollamaStartError"] == ""
        await _await_ollama_inventory(recorder)

        def spawn_failed():
            raise OSError("permission denied")

        monkeypatch.setattr(intents_settings_ollama_module, "start_installed_ollama", spawn_failed)
        await bus.dispatch_intent("app-settings", "startOllama", [])
        await _await_ollama_start(recorder)
        payload = recorder.messages[-1]["payload"]
        assert payload["ollamaStartStatus"] == "idle"
        assert "permission denied" in payload["ollamaStartError"]

    asyncio.run(exercise())


def test_saved_ollama_assignments_reject_legacy_path_tricks(manager):
    from backend.api._settings_shared import apply_ollama_chat_model

    manager.state["ollama_model_assignments"] = {
        "task_chat": {"mode": "explicit", "model_id": "../outside:latest"},
        "task_title": {"mode": "explicit", "model_id": "bad\\model"},
        "task_chart": {"mode": "explicit", "model_id": "safe:latest"},
    }
    cleaned = manager.get_ollama_model_assignments()
    assert cleaned["task_chat"]["mode"] == "auto"
    assert cleaned["task_title"]["mode"] == "inherit"
    assert cleaned["task_chart"]["model_id"] == "safe:latest"

    manager.set_ollama_model_assignments(manager.state["ollama_model_assignments"])
    assert manager.state["ollama_model_assignments"] == cleaned
    asyncio.run(apply_ollama_chat_model(manager, "../outside:latest"))
    assert manager.get_ollama_model_assignments() == cleaned


def test_verified_embedding_only_model_is_not_an_auto_chat_route_even_after_restart(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    monkeypatch.setattr(ollama, "list", lambda: {"models": [
        {"model": "nomic-embed-text:latest"}, {"model": "qwen3:4b"},
    ]})
    monkeypatch.setattr(ollama, "show", lambda name: {
        "capabilities": ["embedding"] if name.startswith("nomic") else ["completion"],
    })
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    bus = SessionBus("settings-ollama-auto-capabilities-test")
    register_settings(bus, manager)

    asyncio.run(bus.dispatch_intent("app-settings", "scanOllamaSystem", []))
    assert manager.get_ollama_scanned_models() == ["nomic-embed-text:latest", "qwen3:4b"]
    assert manager.get_ollama_verified_capabilities() == {
        "nomic-embed-text:latest": ["embeddings"], "qwen3:4b": ["chat"],
    }
    assert config.OLLAMA_MODELS[config.TASK_CHAT] == "qwen3:4b"

    restored = SettingsManager(manager.state_file)
    config.sync_ollama_task_models(restored)
    assert config.OLLAMA_MODELS[config.TASK_CHAT] == "qwen3:4b"

    # When the only installed model is an embedding model, Auto is unconfigured,
    # rather than silently routing a chat request to an incompatible model.
    restored.set_ollama_model_scan_cache(
        ["nomic-embed-text:latest"], "server", verified_capabilities={
            "nomic-embed-text:latest": ["embeddings"],
        },
    )
    config.sync_ollama_task_models(restored)
    assert config.OLLAMA_MODELS[config.TASK_CHAT] == ""


def test_pulling_embedding_model_does_not_replace_explicit_chat_route(manager, monkeypatch):
    _isolate_ollama_task_config(monkeypatch)
    manager.set_ollama_chat_model("qwen3:4b")
    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def pull(self, _name, *, stream=False):
            assert stream is True

            async def progress():
                yield {"status": "success"}

            return progress()

        async def close(self):
            pass

    monkeypatch.setattr(ollama, "AsyncClient", FakeClient)
    monkeypatch.setattr(ollama, "list", lambda: {"models": [
        {"model": "nomic-embed-text:latest"}, {"model": "qwen3:4b"},
    ]})
    monkeypatch.setattr(ollama, "show", lambda name: {
        "capabilities": ["embedding"] if name.startswith("nomic") else ["completion"],
    })
    monkeypatch.setattr(ollama, "ps", lambda: {"models": []})
    monkeypatch.setattr(
        api_provider, "set_current_ollama_model",
        lambda _model: pytest.fail("Pull should never explicitly change the chat selection"),
    )
    bus = SessionBus("settings-pull-embedding-retains-chat-test")
    register_settings(bus, manager)

    recorder = Recorder()
    bus.attach(recorder)

    async def scenario():
        await bus.dispatch_intent(
            "app-settings", "pullOllamaModel", ["nomic-embed-text:latest"],
        )
        await _await_pull_terminal(recorder)

    asyncio.run(scenario())
    assert recorder.messages[-1]["payload"]["ollamaPullStatus"] == "done"
    assert manager.get_ollama_model_assignments()["task_chat"] == {
        "mode": "explicit", "model_id": "qwen3:4b",
    }
    assert config.OLLAMA_MODELS[config.TASK_CHAT] == "qwen3:4b"
    assert manager.get_ollama_verified_capabilities()["nomic-embed-text:latest"] == ["embeddings"]
