"""Offline Fal completions for the disposable Playwright harness only."""
from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

from fastapi import APIRouter, HTTPException
from PIL import Image

from backend.domain.node_states import FalMediaState
from backend.fal_integration import FalError
from backend.fal_media_domain import completed_media, fresh_media, read_media, store_media
from backend.session_context import get_session_context

COLORS = {"red": (255, 0, 0), "blue": (0, 0, 255), "green": (0, 255, 0)}
URLS = {color: f"https://v3.fal.media/files/e2e-{color}.png" for color in COLORS}


@contextmanager
def install_fal_media_fixtures(app):
    """Stub only the CDN download and Fal client; use real preview and scene routes."""
    node_id = None
    router = APIRouter(prefix="/api/e2e")

    @router.post("/fal-media/complete/{color}")
    async def complete(color: str):
        nonlocal node_id
        if color not in COLORS:
            raise HTTPException(404, "unknown fixed fixture")
        bus = app.state.bus.session()
        document = get_session_context(bus).canvas_document
        if color == "red":
            node = document.add_plugin_node("fal_media", 40, 40, None,
                                            title="Fal Media Studio", state=FalMediaState())
            node_id = node.id
            media = fresh_media()
        else:
            node = document.nodes.get(node_id)
            if node is None or not isinstance(node.state, FalMediaState):
                raise HTTPException(409, "start with the red fixture")
            media = read_media(node)
        media.update({"modelId": "fal-ai/e2e", "modelName": "Offline fixture",
                      "requestId": f"fixture-{color}", "prompt": color})
        store_media(node, completed_media(media, {"images": [{"url": URLS[color]}]}))
        await bus.publish("scene")
        return {"node_id": node_id}

    def image_bytes(url):
        color = next((color for color, value in URLS.items() if value == url), None)
        if color is None:
            raise ValueError("Unknown offline fixture image.")
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), COLORS[color]).save(buffer, format="PNG")
            return buffer.getvalue(), "image/png"

    # Production create_app never registers this route. Keep the normal HTTP
    # middleware, proxy selection and cache headers in the browser's path.
    app.router.routes[0:0] = router.routes
    with patch("backend.fal_media_preview._image_bytes", side_effect=image_bytes), \
         patch("backend.fal_media_controller.FalMediaController._client",
               side_effect=FalError("Fal network disabled in offline E2E fixture")):
        yield
