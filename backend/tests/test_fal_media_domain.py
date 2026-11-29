"""No-network tests for Fal Media Studio's pricing, schemas, queue and state.

These tests intentionally never call an external Fal endpoint: results and
pricing are controlled so a 'zero' price can never be accidentally fabricated.
"""
from __future__ import annotations

import json

import pytest

from backend.domain.graph import SceneDocument
from backend.domain.node_states import FalMediaState
from backend.fal_integration import FalError
from backend.fal_media_domain import (
    completed_media, fresh_media, model_catalog_page, outputs_for,
    parse_arguments, read_media, request_arguments, request_caption, store_media,
    summarize_schema, validate_edit,
)
from graphlink_settings_store import SettingsManager


class FakeCatalogClient:
    def __init__(self, rates=None, should_fail=False):
        self.searches = []
        self.rates = rates or []
        self.should_fail = should_fail

    def search_models(self, *, query, category, limit, cursor):
        self.searches.append((query, category, limit, cursor))
        return {
            "models": [
                {"endpoint_id": "fal-ai/model-premium",
                 "metadata": {"display_name": "Studio Premium", "description": "High quality"}},
                {"endpoint_id": "fal-ai/model-economy",
                 "metadata": {"display_name": "Studio Economy", "description": "Fast and affordable"}},
                {"endpoint_id": "fal-ai/model-unknown",
                 "metadata": {"display_name": "Undisclosed rate"}},
                {"endpoint_id": "fal-ai/model-unit",
                 "metadata": {"display_name": "Megapixel billed"}},
                {"endpoint_id": "https://bad.example/path",
                 "metadata": {"display_name": "Unsafe endpoint"}},
            ],
            "has_more": True, "next_cursor": "page2",
        }

    def model_pricing_batch(self, ids):
        if self.should_fail:
            raise FalError("Pricing API unavailable.")
        return {"prices": self.rates}


def test_pricing_sort_groups_identical_units_and_puts_unpriced_last():
    rates = [
        {"endpoint_id": "fal-ai/model-premium", "unit_price": 0.35, "unit": "image", "currency": "USD"},
        {"endpoint_id": "fal-ai/model-economy", "unit_price": 0.01, "unit": "image", "currency": "USD"},
        {"endpoint_id": "fal-ai/model-unit", "unit_price": 0.002, "unit": "megapixel", "currency": "USD"},
    ]
    client = FakeCatalogClient(rates=rates)
    result = model_catalog_page(client, mode="image", operation="text-to-image", query="flux", limit=10)
    assert client.searches == [("flux", "text-to-image", 10, None)]
    assert [m["id"] for m in result["models"]] == [
        "fal-ai/model-economy", "fal-ai/model-premium",
        "fal-ai/model-unit", "fal-ai/model-unknown",
    ]
    assert result["models"][0]["price"] == 0.01
    assert result["models"][1]["unit"] == "image"
    assert result["models"][2]["unit"] == "megapixel"
    assert result["models"][3]["price"] is None
    assert result["hasMore"] is True and result["nextCursor"] == "page2"


def test_failed_pricing_never_guesses_free_or_zero_cost():
    result = model_catalog_page(FakeCatalogClient(should_fail=True),
                                mode="video", operation="text-to-video", query="")
    assert result["pricingWarning"]
    assert all(item["price"] is None for item in result["models"])


@pytest.mark.parametrize("invalid", [
    ("still", "text-to-image"), ("video", "text-to-image"),
    ("audio", "image-to-video"), ("image", "unknown"),
])
def test_invalid_media_category_is_rejected(invalid):
    client = FakeCatalogClient()
    with pytest.raises(FalError, match="category"):
        model_catalog_page(client, mode=invalid[0], operation=invalid[1], query="")
    assert client.searches == []


def test_openapi_schema_controls_are_bounded_and_keep_required_fields():
    details = {"openapi": {
        "openapi": "3.0.0",
        "components": {"schemas": {
            "Input": {"type": "object",
                      "required": ["prompt", "duration"],
                      "properties": {
                          "prompt": {"type": "string", "description": "What to generate"},
                          "duration": {"type": "integer", "enum": [5, 10, 15], "default": 5},
                          "image_url": {"type": "string", "format": "uri"},
                          "seed": {"type": "integer"},
                      }},
        }},
        "paths": {"/": {"post": {"requestBody": {"content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/Input"}}
        }}}}},
    }}
    result = summarize_schema(details)
    assert result["warning"] == ""
    assert [field["name"] for field in result["fields"]] == ["prompt", "duration", "image_url", "seed"]
    assert result["required"] == ["prompt", "duration"]
    duration = result["fields"][1]
    assert duration["enum"] == [5, 10, 15]
    assert duration["default"] == 5


def test_state_edit_and_request_args_are_exactly_model_specific():
    media = fresh_media()
    changed = validate_edit(media, "image", "text-to-image", "fal-ai/model",
                            "Example", "Create a sunrise", '{"seed":100,"num_images":2}')
    assert changed["modelId"] == "fal-ai/model"
    assert changed["prompt"] == "Create a sunrise"
    assert request_arguments(changed) == {
        "seed": 100, "num_images": 2, "prompt": "Create a sunrise",
    }
    assert media["modelId"] == ""
    changed["status"] = "queued"
    with pytest.raises(FalError, match="active"):
        validate_edit(changed, "video", "text-to-video", "fal-ai/model2",
                      "Other", "Prompt", "{}")


@pytest.mark.parametrize("bad", ["null", "[]", "NaN", '{"a": NaN}', "not-json"])
def test_bad_model_json_is_rejected_before_any_remote_call(bad):
    with pytest.raises(FalError):
        parse_arguments(bad)


def test_speech_prompt_maps_to_text_parameter_not_image_prompt():
    media = validate_edit(fresh_media(), "audio", "text-to-speech",
                          "fal-ai/elevenlabs/tts/multilingual-v2",
                          "ElevenLabs", "Welcome to our studio", '{"voice":"calm"}')
    assert request_arguments(media) == {
        "voice": "calm", "text": "Welcome to our studio",
    }
    media["argumentsJson"] = '{"text":"Advanced transcript","voice":"calm"}'
    assert request_arguments(media)["text"] == "Advanced transcript"
    assert "prompt" not in request_arguments(media)
    completed = completed_media(media, {"audio": {"url": "https://v3.fal.media/voice.mp3"}})
    assert completed["history"][0]["prompt"] == request_arguments(media)["text"]


@pytest.mark.parametrize("mode,operation,draft,arguments,expected", [
    ("audio", "text-to-speech", "Original draft",
     {"text": "Actual submitted text", "voice": "calm"}, "Actual submitted text"),
    ("image", "text-to-image", "Original draft", {"prompt": "Actual image"}, "Actual image"),
    ("video", "text-to-video", "Original draft", {"prompt": "Actual video"}, "Actual video"),
    ("image", "text-to-image", "  Ordinary prompt  ", {"seed": 5}, "Ordinary prompt"),
    ("audio", "text-to-speech", "", {"text": "JSON-only speech"}, "JSON-only speech"),
    ("image", "text-to-image", "", {"prompt": "JSON-only image"}, "JSON-only image"),
    ("image", "text-to-image", "Old", {"prompt": "🌅" * 450}, "🌅" * 400),
    ("image", "text-to-image", "Old", {"prompt": ""}, "Old"),
    ("image", "text-to-image", "Old", {"prompt": ["structured"]}, ""),
    ("audio", "text-to-speech", "Old", {"text": True}, ""),
    ("audio", "text-to-audio", "", {"audio_url": "https://example.test/input.wav"}, ""),
    ("all", "all", "Unused draft", {"prompt": "Recognized prompt"}, "Recognized prompt"),
    ("all", "all", "Unused draft", {"text": "Recognized text"}, "Recognized text"),
    ("all", "all", "Unused draft", {"prompt": "One", "text": "Two"}, ""),
    ("all", "all", "Unused draft", {"audio_url": "https://example.test/input.wav"}, ""),
    ("all", "all", "Unused draft", {}, ""),
    ("all", "all", "Unused draft", {"prompt": 12, "text": " "}, ""),
], ids=[
    "tts-override", "image-override", "video-override", "ordinary-trimmed",
    "json-only-tts", "json-only-image", "unicode-bound", "empty-override-falls-back",
    "structured-prompt", "boolean-text", "no-text", "all-prompt", "all-text",
    "all-ambiguous", "all-nonstandard", "all-empty", "all-nonstring",
])
def test_completed_caption_matches_submitted_text(mode, operation, draft, arguments, expected):
    media = validate_edit(fresh_media(), mode, operation, "fal-ai/example",
                          "Example", draft, json.dumps(arguments))
    media["requestId"] = "job"
    # Existing in-flight jobs had no captured caption. The frozen arguments
    # are still authoritative; completion must not mutate the old state.
    media.pop("submittedPrompt")
    before = json.dumps(media)
    assert completed_media(media, {})["history"][0]["prompt"] == expected
    assert json.dumps(media) == before
    assert request_caption(media, request_arguments(media)) == expected


@pytest.mark.parametrize("captured", ["Exact submitted caption", "", "x" * 450],
                         ids=["exact", "explicitly-absent", "bounded"])
def test_captured_caption_survives_serialization_and_takes_precedence(captured):
    media = fresh_media()
    media.update(status="queued", requestId="new", prompt="Different draft", submittedPrompt=captured,
                 history=[{"requestId": "old", "prompt": "Legacy caption"}])
    doc = SceneDocument()
    node = doc.add_plugin_node("fal_media", 20, 40, None,
                               title="Fal Media Studio", state=FalMediaState())
    store_media(node, media)
    restored = read_media(node)
    finished = completed_media(restored, {})
    assert finished["history"][0]["prompt"] == captured[:400]
    assert finished["history"][1] == media["history"][0]
    assert finished["submittedPrompt"] is None
    assert restored["status"] == "queued"


@pytest.mark.parametrize("raw", ["not-json", "{}", "[]"])
def test_unrecoverable_legacy_input_does_not_discard_result(raw):
    media = fresh_media()
    media.update(argumentsJson=raw, requestId="legacy")
    finished = completed_media(media, {"images": [{"url": "https://v3.fal.media/output.png"}]})
    assert finished["history"][0]["prompt"] == ""
    assert len(finished["history"][0]["outputs"]) == 1


def test_output_gallery_handles_multiple_modalities_without_blob_inline():
    results = {
        "images": [{"url": "https://v3.fal.media/files/one.png"}],
        "video": {"url": "https://v3.fal.media/files/clip.mp4"},
        "audio": {"url": "https://v3.fal.media/files/voice.mp3"},
    }
    out = outputs_for(results, "video")
    assert set(x["kind"] for x in out) == {"image", "video", "audio"}
    assert len(out) == 3
    assert all("data:" not in x["url"] for x in out)
    media = fresh_media()
    media.update({"modelId": "fal-ai/model", "modelName": "Model", "mode": "video",
                  "prompt": "Movie", "requestId": "abc"})
    finished = completed_media(media, results, now="2026-11-13T00:00:00Z")
    assert finished["status"] == "completed"
    assert len(finished["history"][0]["outputs"]) == 3
    assert finished["history"][0]["requestId"] == "abc"
    assert media["history"] == []


def test_bad_media_url_ports_are_ignored_without_discarding_valid_outputs():
    result = {
        "images": [
            {"url": "https://v3.fal.media:not-a-port/image.png"},
            {"url": "https://v3.fal.media/files/good.png"},
            {"url": "https://user:password@v3.fal.media/files/signed.png"},
        ]
    }
    assert outputs_for(result, "image") == [
        {"url": "https://v3.fal.media/files/good.png", "kind": "image"}
    ]


def test_node_media_serialization_only_saves_bounded_model_state():
    doc = SceneDocument()
    node = doc.add_plugin_node("fal_media", 20, 40, None,
                               title="Fal Media Studio", state=FalMediaState())
    media = fresh_media()
    media["prompt"] = "Golden hour"
    media["modelId"] = "fal-ai/model"
    media["quote"] = {"status": "ready", "id": "secret-nonce"}
    store_media(node, media)
    node.state.catalog_json = json.dumps({"models": [1, 2, 3]})
    node.state.schema_json = json.dumps({"large": True})
    from backend.session_save import _serialize_fal_media_node
    from backend.session_load import _restore_fal_media_payload
    saved = _serialize_fal_media_node(node)
    assert saved["media"]["quote"] is None
    assert "catalog" not in saved and "schema" not in saved
    restored = _restore_fal_media_payload({"position": {"x": 20, "y": 40}, **saved})
    assert restored.kind == "fal_media"
    assert read_media(restored)["prompt"] == "Golden hour"
    assert restored.state.catalog_json == ""
    assert restored.state.schema_json == ""


def test_interrupted_submission_never_silently_retries_a_billable_job():
    from backend.session_load import _restore_fal_media_payload
    media = fresh_media()
    media["status"] = "submitting"
    restored = _restore_fal_media_payload({"position": {"x": 0, "y": 0},
                                          "node_type": "fal_media", "media": media})
    assert read_media(restored)["status"] == "unconfirmed"
    assert "Check your Fal dashboard" in read_media(restored)["error"]


def test_favorite_state_is_global_bounded_idempotent_and_survives_restart(tmp_path):
    path = tmp_path / "session.dat"
    manager = SettingsManager(path)
    assert manager.get_fal_media_favorites() == []
    manager.set_fal_media_favorite("fal-ai/model", True)
    manager.set_fal_media_favorite("fal-ai/model", True)
    manager.set_fal_media_favorite("fal-ai/second", True)
    assert manager.get_fal_media_favorites() == ["fal-ai/model", "fal-ai/second"]
    assert SettingsManager(path).get_fal_media_favorites() == ["fal-ai/model", "fal-ai/second"]
    manager.set_fal_media_favorite("fal-ai/model", False)
    assert manager.get_fal_media_favorites() == ["fal-ai/second"]


def test_full_catalog_omits_category_and_all_mode_sends_exact_json():
    client = FakeCatalogClient()
    result = model_catalog_page(client, mode="all", operation="all", query="transcribe")
    assert client.searches == [("transcribe", "", 40, None)]
    assert result["mode"] == "all"
    raw = '{"audio_url":"https://v3.fal.media/input.wav","chunk_level":"word"}'
    media = validate_edit(fresh_media(), "all", "all", "fal-ai/whisper", "Whisper",
                          "This field is from a previous draft", raw)
    assert request_arguments(media) == json.loads(raw)
    media["argumentsJson"] = "{}"
    assert request_arguments(media) == {}


def test_model_results_index_nested_files_and_escape_pointer_tokens():
    from backend.fal_results import result_assets
    root = "https://v3.fal.media/"
    data = {
        "out/~model": [{"url": root + "opaque", "content_type": "model/gltf-binary"}],
        "files": [{"url": root + "sound", "file_name": "voice.mp3"}],
        "nested": [root + "training.zip", root + "opaque", "not a link"],
        "images": [root + "no-extension"],
        "bad": ["https://user:pass@host/path", "data:image/png;base64,aaa"],
    }
    assert result_assets(data) == [
        {"path": "/out~1~0model/0/url", "kind": "3d", "url": root + "opaque"},
        {"path": "/files/0/url", "kind": "audio", "url": root + "sound"},
        {"path": "/nested/0", "kind": "file", "url": root + "training.zip"},
        {"path": "/images/0", "kind": "image", "url": root + "no-extension"},
    ]
    assert result_assets(data, limit=1) == result_assets(data)[:1]
    assert result_assets(root + "mesh.ply")[0]["path"] == ""


def test_completed_history_keeps_text_and_structured_results_bounded():
    media = fresh_media()
    media.update(mode="all", operation="all")
    transcript = {"text": "Hello world", "chunks": [{"timestamp": [0, 1.0], "text": "Hello"}]}
    entry = completed_media(media, transcript)["history"][0]
    assert entry["outputs"] == []
    assert json.loads(entry["resultPreview"]) == transcript

    data = {"inline": "data:image/png;base64,SENSITIVE", "bytes_base64": "SENSITIVE",
            "model": {"url": "https://v3.fal.media/model.glb"}, "text": "x" * 10_000}
    mixed = completed_media(media, data)["history"][0]
    assert mixed["outputs"][0]["kind"] == "3d"
    assert "SENSITIVE" not in mixed["resultPreview"]
    assert len(mixed["resultPreview"]) <= 4096
    assert mixed["resultPreview"].endswith("…")


def test_form_follows_the_selected_endpoint_when_another_post_comes_first():
    endpoint = "fal-ai/example/mesh"
    def route(field):
        return {"post": {"requestBody": {"content": {"application/json": {
            "schema": {"type": "object", "properties": {field: {"type": "string"}}}
        }}}}}
    result = summarize_schema({"endpoint_id": endpoint, "openapi": {"paths": {
        "/fal-ai/example": route("prompt"), "/" + endpoint: route("input_mesh"),
    }}})
    assert [field["name"] for field in result["fields"]] == ["input_mesh"]
