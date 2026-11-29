import math
import mimetypes
import struct
import wave
from pathlib import Path

try:
    from mutagen import File as MutagenFile
    MUTAGEN_AVAILABLE = True
except ImportError:
    MutagenFile = None
    MUTAGEN_AVAILABLE = False


SUPPORTED_AUDIO_EXTENSIONS = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".mp4",
    ".mpeg",
    ".mpga",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".webm",
}

MAX_AUDIO_DURATION_SECONDS = 4 * 60 * 60

_AUDIO_MIME_OVERRIDES = {
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".mp4": "audio/mp4",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}

class AudioValidationError(ValueError):
    pass


def is_supported_audio_file(file_path: str) -> bool:
    return Path(file_path).suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS


def guess_audio_mime_type(file_path: str) -> str:
    extension = Path(file_path).suffix.lower()
    if extension in _AUDIO_MIME_OVERRIDES:
        return _AUDIO_MIME_OVERRIDES[extension]

    guessed, _ = mimetypes.guess_type(file_path)
    return guessed or "application/octet-stream"


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "Unknown"

    total_seconds = max(0, int(round(float(seconds))))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:d}:{secs:02d}"


def inspect_audio_file(file_path: str) -> dict:
    path = Path(file_path)
    if not path.is_file():
        raise AudioValidationError(f"File not found: {file_path}")

    if path.suffix.lower() not in SUPPORTED_AUDIO_EXTENSIONS:
        raise AudioValidationError(
            f"Unsupported audio format '{path.suffix.lower() or path.name}'."
        )

    duration_seconds = _probe_audio_duration_seconds(path)
    if duration_seconds is None or not math.isfinite(duration_seconds):
        if path.suffix.lower() == ".webm":
            raise AudioValidationError(
                f"Could not read WebM audio duration for '{path.name}'. "
                "Use a finalized audio-only WebM recording (Opus or Vorbis) "
                "or convert it to Ogg or WAV."
            )
        dependency_hint = ""
        if not MUTAGEN_AVAILABLE:
            dependency_hint = " Install dependencies with: pip install -r requirements.txt"
        raise AudioValidationError(
            f"Could not read the duration for '{path.name}'.{dependency_hint}"
        )

    if duration_seconds <= 0:
        raise AudioValidationError(f"'{path.name}' does not contain a readable audio stream.")

    if duration_seconds > MAX_AUDIO_DURATION_SECONDS:
        raise AudioValidationError(
            f"'{path.name}' is {format_duration(duration_seconds)} long. "
            f"The maximum supported length is {format_duration(MAX_AUDIO_DURATION_SECONDS)}."
        )

    return {
        "path": str(path.resolve()),
        "mime_type": guess_audio_mime_type(str(path)),
        "duration_seconds": float(duration_seconds),
        "byte_size": path.stat().st_size,
    }


def _probe_audio_duration_seconds(path: Path) -> float | None:
    if path.suffix.lower() == ".webm":
        return _probe_webm_duration_seconds(path)

    if MUTAGEN_AVAILABLE:
        try:
            parsed = MutagenFile(path)
            info = getattr(parsed, "info", None)
            length = float(getattr(info, "length", 0) or 0)
            if length > 0:
                return length
        except Exception:
            pass

    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wav_file:
                frame_rate = wav_file.getframerate()
                frame_count = wav_file.getnframes()
                if frame_rate > 0 and frame_count > 0:
                    return frame_count / float(frame_rate)
        except Exception:
            pass

    return None


class _WebmMetadataReader:
    """Read only the EBML headers needed for a WebM audio duration.

    Element sizes are untrusted: check each against its parent, skip media
    payloads by seeking, and bound the total number of headers visited. This
    is a metadata probe, not a codec decoder or a general Matroska parser.
    """

    def __init__(self, stream):
        self.stream = stream
        self.remaining = 16_384

    def _vint(self, limit, *, identifier=False):
        if self.stream.tell() >= limit:
            raise ValueError("Truncated EBML header")
        first = self.stream.read(1)
        if not first or first == b"\x00":
            raise ValueError("Invalid EBML integer")
        width = 9 - first[0].bit_length()
        if width > (4 if identifier else 8) or self.stream.tell() + width - 1 > limit:
            raise ValueError("Invalid EBML integer width")
        rest = self.stream.read(width - 1)
        if len(rest) != width - 1:
            raise ValueError("Truncated EBML integer")
        value = int.from_bytes(first + rest, "big")
        if identifier:
            return value
        value ^= 1 << (7 * width)
        return None if value == (1 << (7 * width)) - 1 else value

    def elements(self, limit, *, unknown_ids=()):
        while self.stream.tell() < limit:
            self.remaining -= 1
            if self.remaining < 0:
                raise ValueError("Too many EBML headers")
            identifier = self._vint(limit, identifier=True)
            size = self._vint(limit)
            if size is None:
                if identifier not in unknown_ids:
                    raise ValueError("Unexpected unknown EBML element size")
                end = limit
            else:
                end = self.stream.tell() + size
                if end > limit:
                    raise ValueError("EBML element exceeds parent")
            yield identifier, end
            self.stream.seek(end)

    def read(self, end, sizes):
        size = end - self.stream.tell()
        if size not in sizes:
            raise ValueError("Invalid EBML metadata size")
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("Truncated EBML metadata")
        return data

    def uint(self, end):
        return int.from_bytes(self.read(end, range(1, 9)), "big")

    def info(self, end):
        scale = 1_000_000  # TimestampScale defaults to 1 ms, in nanoseconds.
        duration = None
        for identifier, field_end in self.elements(end):
            if identifier == 0x2AD7B1:  # TimestampScale
                scale = self.uint(field_end)
            elif identifier == 0x4489:  # Duration, in Segment ticks
                data = self.read(field_end, (4, 8))
                duration = struct.unpack(">f" if len(data) == 4 else ">d", data)[0]
        if duration is None or scale <= 0:
            return None
        return duration * scale / 1_000_000_000

    def audio_only(self, end):
        audio = video = False
        for identifier, entry_end in self.elements(end):
            if identifier != 0xAE:  # TrackEntry
                continue
            track_type = None
            codec = None
            for field, field_end in self.elements(entry_end):
                if field == 0x83:  # TrackType
                    track_type = self.uint(field_end)
                elif field == 0x86:  # CodecID
                    codec = self.read(field_end, range(1, 33))
            audio |= track_type == 2 and codec in (b"A_OPUS", b"A_VORBIS")
            video |= track_type == 1
        return audio and not video

    def duration(self, end):
        # Require the EBML header and WebM DocType, not just a .webm suffix.
        for identifier, header_end in self.elements(end, unknown_ids=(0x18538067,)):
            if identifier != 0x1A45DFA3:
                return None
            webm = False
            for field, field_end in self.elements(header_end):
                if field == 0x4282:  # DocType
                    webm = self.read(field_end, (4,)) == b"webm"
            if not webm:
                return None
            break
        else:
            return None
        self.stream.seek(header_end)
        for identifier, segment_end in self.elements(end, unknown_ids=(0x18538067,)):
            if identifier in (0xEC, 0xBF):  # Void / CRC-32
                continue
            if identifier != 0x18538067:  # Segment
                return None
            duration = None
            audio = False
            has_cluster = False
            for field, field_end in self.elements(segment_end, unknown_ids=(0x1F43B675,)):
                if field == 0x1549A966:  # Info
                    duration = self.info(field_end)
                elif field == 0x1654AE6B:  # Tracks
                    audio = self.audio_only(field_end)
                elif field == 0x1F43B675:  # Cluster (media payload)
                    has_cluster = field_end > self.stream.tell()
                if duration is not None and audio and has_cluster:
                    return duration
            return None
        return None


def _probe_webm_duration_seconds(path: Path) -> float | None:
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            stream.seek(0)
            return _WebmMetadataReader(stream).duration(end)
    except (OSError, ValueError, struct.error):
        return None
