"""Real WebM and Ogg fixtures for issue #1192 (no media tools needed in CI).

Audio fixtures: ffmpeg -f lavfi -i anullsrc=r=48000:cl=mono -t 1
-c:a libopus -vn audio-opus.{webm,ogg} (one invocation per extension).
Video: ffmpeg -f lavfi -i color=c=black:s=16x16:r=1 -t 1
-c:v libvpx-vp9 -an video-only.webm.
"""

import hashlib
import struct
from pathlib import Path

import pytest

import graphlink_audio as audio

FIXTURES = Path(__file__).parent / "fixtures"
DURATION = b"\x44\x89\x88" + struct.pack(">d", 1008.0)


def webm_bytes():
    return (FIXTURES / "audio-opus.webm").read_bytes()


def replace_once(data, old, new):
    assert data.count(old) == 1, "fixture metadata changed"
    assert len(old) == len(new)
    return data.replace(old, new, 1)


def write_webm(tmp_path, data):
    path = tmp_path / "recording.webm"
    path.write_bytes(data)
    return str(path)


@pytest.mark.parametrize(("name", "mime", "seconds"), [
    ("audio-opus.webm", "audio/webm", 1.008),
    ("audio-opus.ogg", "audio/ogg", 1.0),
])
def test_real_audio_inspection(name, mime, seconds):
    path = FIXTURES / name
    info = audio.inspect_audio_file(str(path))
    assert info["duration_seconds"] == pytest.approx(seconds, abs=0.01)
    assert info["mime_type"] == mime
    assert info["byte_size"] == path.stat().st_size
    assert info["path"] == str(path.resolve())


@pytest.mark.parametrize(("name", "mime"), [
    ("audio-opus.webm", "audio/webm"), ("audio-opus.ogg", "audio/ogg"),
])
def test_real_audio_stages_with_content_identity(tmp_path, name, mime):
    from backend.attachments import stage_file

    path = tmp_path / name
    path.write_bytes((FIXTURES / name).read_bytes())
    staged = stage_file(str(path))
    assert staged.kind == "audio"
    assert staged.mime_type == mime
    assert staged.duration_seconds == pytest.approx(1.0, abs=0.02)
    assert staged.byte_size == path.stat().st_size
    assert staged.context_label == "Audio | 0:01"
    assert staged.extracted_text is None
    assert staged.content_part == {
        "type": "audio_file", "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def test_webm_staging_keeps_byte_limit(monkeypatch):
    from backend import attachments

    monkeypatch.setattr(attachments, "MAX_STAGED_FILE_BYTES", 8)
    with pytest.raises(attachments.AttachmentError, match="file limit"):
        attachments.stage_file(str(FIXTURES / "audio-opus.webm"))


def test_webm_staging_propagates_validation_error():
    from backend.attachments import AttachmentError, stage_file

    with pytest.raises(AttachmentError, match="WebM audio duration"):
        stage_file(str(FIXTURES / "video-only.webm"))


def test_webm_picker_contract():
    from backend.composer import ATTACH_FILE_TYPES

    assert audio.is_supported_audio_file("recording.WEBM")
    assert audio.guess_audio_mime_type("recording.WEBM") == "audio/webm"
    assert "*.webm" in ATTACH_FILE_TYPES[0]


def test_webm_does_not_need_mutagen(monkeypatch):
    monkeypatch.setattr(audio, "MUTAGEN_AVAILABLE", False)
    assert audio.inspect_audio_file(str(FIXTURES / "audio-opus.webm"))["duration_seconds"] > 0


def test_video_only_webm_is_not_audio():
    with pytest.raises(audio.AudioValidationError, match="WebM audio duration"):
        audio.inspect_audio_file(str(FIXTURES / "video-only.webm"))


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -1.0, 0.0])
def test_invalid_webm_duration(tmp_path, duration):
    data = replace_once(webm_bytes(), DURATION, DURATION[:3] + struct.pack(">d", duration))
    with pytest.raises(audio.AudioValidationError):
        audio.inspect_audio_file(write_webm(tmp_path, data))


def test_real_webm_over_duration_limit(tmp_path):
    duration = (audio.MAX_AUDIO_DURATION_SECONDS + 1) * 1000.0
    data = replace_once(webm_bytes(), DURATION, DURATION[:3] + struct.pack(">d", duration))
    with pytest.raises(audio.AudioValidationError, match="maximum supported length"):
        audio.inspect_audio_file(write_webm(tmp_path, data))


def test_webm_timestamp_scale(tmp_path):
    scale = b"\x2a\xd7\xb1\x83"
    data = replace_once(webm_bytes(), scale + bytes.fromhex("0f4240"), scale + bytes.fromhex("1e8480"))
    info = audio.inspect_audio_file(write_webm(tmp_path, data))
    assert info["duration_seconds"] == pytest.approx(2.016)


def test_webm_unknown_segment_size(tmp_path):
    data = webm_bytes()
    start = data.index(bytes.fromhex("18538067")) + 4
    assert data[start] == 1  # eight-byte EBML size field
    data = data[:start] + b"\x01" + b"\xff" * 7 + data[start + 8:]
    assert audio.inspect_audio_file(write_webm(tmp_path, data))["duration_seconds"] == pytest.approx(1.008)


def test_webm_missing_duration_has_actionable_error(tmp_path):
    data = replace_once(webm_bytes(), DURATION, b"\x44\x8a" + DURATION[2:])
    with pytest.raises(audio.AudioValidationError, match="finalized audio-only WebM.*Ogg or WAV"):
        audio.inspect_audio_file(write_webm(tmp_path, data))


@pytest.mark.parametrize("data", [b"", b"not WebM", b"\x1a\x45\xdf\xa3\x00"])
def test_unreadable_webm(tmp_path, data):
    with pytest.raises(audio.AudioValidationError, match="WebM audio duration"):
        audio.inspect_audio_file(write_webm(tmp_path, data))


def test_truncated_webm(tmp_path):
    with pytest.raises(audio.AudioValidationError, match="WebM audio duration"):
        audio.inspect_audio_file(write_webm(tmp_path, webm_bytes()[:-1]))


def test_wrong_doctype(tmp_path):
    data = replace_once(webm_bytes(), b"\x42\x82\x84webm", b"\x42\x82\x84xxxx")
    with pytest.raises(audio.AudioValidationError, match="WebM audio duration"):
        audio.inspect_audio_file(write_webm(tmp_path, data))


def test_unsupported_extension_is_still_rejected(tmp_path):
    path = tmp_path / "recording.bin"
    path.write_bytes(webm_bytes())
    with pytest.raises(audio.AudioValidationError, match="Unsupported audio format"):
        audio.inspect_audio_file(str(path))


def test_webm_default_timestamp_scale(tmp_path):
    data = replace_once(webm_bytes(), b"\x2a\xd7\xb1\x83", b"\x2a\xd7\xb2\x83")
    assert audio.inspect_audio_file(write_webm(tmp_path, data))["duration_seconds"] == pytest.approx(1.008)


def test_webm_metadata_walk_is_bounded(tmp_path):
    data = webm_bytes()
    start = data.index(bytes.fromhex("18538067")) + 4
    # Unknown-sized Segment with more than the header budget of empty Voids.
    data = data[:start] + b"\x01" + b"\xff" * 7 + b"\xec\x80" * 16_385 + data[start + 8:]
    with pytest.raises(audio.AudioValidationError, match="WebM audio duration"):
        audio.inspect_audio_file(write_webm(tmp_path, data))
