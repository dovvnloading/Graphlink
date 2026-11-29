"""Authenticated, SSRF-resistant media preview for Fal Media Studio images.

Graphlink's document CSP intentionally sets img-src 'self' data:, and that
must NOT be relaxed to permit arbitrary model-controlled remote URLs. The
preview route resolves a generated image from the current session's OWN
saved node gallery. It will only fetch HTTPS files from Fal's media CDN,
bounded by size and MIME and without forwarding any user credentials.
"""
from __future__ import annotations

import asyncio
import ipaddress
from urllib.parse import urlsplit

import requests
from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse

from backend.assets import _get_canvas_document
from backend.domain.node_access import optional_node
from backend.domain.node_states import FalMediaState
from backend.events import EventBus
from backend.fal_media_domain import MAX_RESULTS, read_media

MAX_PREVIEW_BYTES = 20 * 1024 * 1024
MEDIA_CONTENT_TYPES = {
    "image/png", "image/jpeg", "image/webp", "image/gif", "image/avif",
}


def safe_media_host(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 4096:
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or (port is not None and port != 443):
        return False
    if parts.username or parts.password or not host or not parts.netloc:
        return False
    # Untrusted model output cannot coerce a fetch to localhost/private IP,
    # a company intranet, or an unrelated third-party CDN.
    if host != "fal.media" and not host.endswith(".fal.media"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return True


def _image_bytes(url: str) -> tuple[bytes, str]:
    try:
        response = requests.get(url, timeout=(5, 25), stream=True, allow_redirects=False)
    except requests.RequestException:
        raise ValueError("The media preview could not be retrieved.") from None
    with response:
        if response.status_code != 200:
            raise ValueError("The media preview is unavailable.")
        media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if media_type not in MEDIA_CONTENT_TYPES:
            raise ValueError("Fal returned an unsupported preview content type.")
        length = response.headers.get("Content-Length")
        if length is not None:
            try:
                size = int(length)
            except (ValueError, TypeError):
                raise ValueError("Fal returned an invalid media length.") from None
            if size < 0 or size > MAX_PREVIEW_BYTES:
                raise ValueError("Media preview exceeds the 20 MiB size limit.")
        collected = bytearray()
        try:
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                if len(collected) + len(chunk) > MAX_PREVIEW_BYTES:
                    raise ValueError("Media preview exceeds the 20 MiB size limit.")
                collected.extend(chunk)
        except requests.RequestException:
            raise ValueError("Media preview download was interrupted.") from None
        return bytes(collected), media_type


def _job_identity(entry: dict) -> tuple[str, str]:
    request_id = entry.get("requestId")
    created_at = entry.get("createdAt")
    return (
        request_id if isinstance(request_id, str) else "",
        created_at if isinstance(created_at, str) else "",
    )


def _output_at(entry: object, output_index: int) -> object:
    if not isinstance(entry, dict) or not isinstance(entry.get("outputs"), list):
        return None
    outputs = entry["outputs"]
    if output_index not in range(min(len(outputs), MAX_RESULTS)):
        return None
    return outputs[output_index]


def _unavailable(message: str = "media not found", *, status: int = 404) -> Response:
    # A missing result may be restored later. Never cache a failed lookup.
    return JSONResponse({"error": message}, status_code=status,
                        headers={"Cache-Control": "no-store"})


async def _preview_response(output: object, *, cache_control: str) -> Response:
    if not isinstance(output, dict) or output.get("kind") != "image":
        return _unavailable()
    url = output.get("url")
    if not isinstance(url, str) or not safe_media_host(url):
        return _unavailable("media cannot be previewed safely")
    try:
        content, mime = await asyncio.to_thread(_image_bytes, url)
    except ValueError as exc:
        return _unavailable(str(exc), status=502)
    return Response(
        content=content,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'inline; filename="fal-preview"',
            "Cache-Control": cache_control,
            "Referrer-Policy": "no-referrer",
        },
    )


def register_fal_media_preview(app: FastAPI, event_bus: EventBus) -> None:
    def gallery(node_id: str, session: str) -> list:
        document = _get_canvas_document(event_bus, session)
        if document is None:
            return []
        node = optional_node(document.nodes, node_id, "fal_media", FalMediaState)
        return read_media(node)["history"] if node is not None else []

    @app.get("/api/fal-media/preview/{node_id}/job/{output_index}")
    async def preview_fal_job(
        node_id: str, output_index: int, request_id: str = "",
        created_at: str = "", session: str = "default",
    ) -> Response:
        # The completed job's request ID and completion timestamp form its
        # version. A repeated completion gets a new timestamp; a legacy job
        # with no request ID can still be addressed by its saved timestamp.
        # Never fall back to the current position, including on eviction.
        identity = (request_id, created_at)
        if not any(identity):
            return _unavailable()
        matches = [entry for entry in gallery(node_id, session)
                   if isinstance(entry, dict) and _job_identity(entry) == identity]
        if len(matches) != 1:
            return _unavailable()
        return await _preview_response(_output_at(matches[0], output_index),
                                       cache_control="private, max-age=300")

    @app.get("/api/fal-media/preview/{node_id}/{history_index}/{output_index}")
    async def preview_fal_media(
        node_id: str, history_index: int, output_index: int, session: str = "default",
    ) -> Response:
        # Compatibility for older clients only. Positional URLs are mutable
        # and must never be reused from a fresh HTTP cache entry.
        history = gallery(node_id, session)
        if history_index not in range(len(history)):
            return _unavailable()
        return await _preview_response(_output_at(history[history_index], output_index),
                                       cache_control="no-store")
