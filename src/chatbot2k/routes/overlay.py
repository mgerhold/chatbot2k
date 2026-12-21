import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Annotated
from typing import Final
from uuid import uuid4

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.constants import TTS_AUDIO_ROUTE_PREFIX
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_templates
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import load_mixer_state
from chatbot2k.overlay_version import OverlayReconnectEvent
from chatbot2k.overlay_version import OverlayVersionEvent
from chatbot2k.overlay_version import get_overlay_version
from chatbot2k.utils.sse import sse_encode

router: Final = APIRouter()


@router.get("/overlay")
async def overlay(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    version: Annotated[str, Depends(get_overlay_version)],
) -> Response:
    response: Final = templates.TemplateResponse(
        request=request,
        name="overlay.html",
        context={"overlay_version": version},
    )
    # When the overlay reloads itself for a new version (#382), it must get the new page, not a cached one.
    response.headers["Cache-Control"] = "no-cache"
    return response


_SSE_KEEP_ALIVE_INTERVAL = 1.0


@router.get("/overlay/events", name="overlay_events")
async def overlay_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    version: Annotated[str, Depends(get_overlay_version)],
) -> StreamingResponse:
    async def _generate() -> AsyncIterator[bytes]:
        uuid: Final = uuid4()
        logging.info(f"Client connected to `/overlay/events` with UUID {uuid}")
        app_state.overlay_event_queues[uuid] = asyncio.Queue()
        try:
            # First the version of the overlay page, so an overlay running old code reloads itself (#382). Then the
            # current mixer settings: the overlay keeps no state (also after a reconnect). Changes made from here on
            # are already queued.
            yield sse_encode(OverlayVersionEvent(overlay_version=version)).encode("utf-8")
            yield sse_encode(MixerEvent(mixer=load_mixer_state(app_state.database))).encode("utf-8")
            while True:
                if app_state.is_shutting_down.is_set() or await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        app_state.overlay_event_queues[uuid].get(),
                        timeout=_SSE_KEEP_ALIVE_INTERVAL,
                    )
                except TimeoutError:
                    # No new events--we send a comment message as keep-alive and continue waiting.
                    yield b": keep-alive\r\n\r\n"
                    continue
                if isinstance(event, OverlayReconnectEvent):
                    # The overlay reconnects on its own.
                    break
                yield sse_encode(event).encode("utf-8")
        except asyncio.CancelledError:
            # Client went away, stop sending events.
            pass
        finally:
            logging.info(f"Client disconnected from `/overlay/events` with UUID {uuid}")
            del app_state.overlay_event_queues[uuid]

    headers: Final = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",  # If behind nginx, prevents buffering.
    }
    return StreamingResponse(_generate(), media_type="text/event-stream", headers=headers)


@router.get(TTS_AUDIO_ROUTE_PREFIX + "/{audio_id}.wav", name="tts_audio")
async def tts_audio(
    audio_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Synthesized speech for the overlay. Ids are random and expire shortly after playback."""
    wav: Final = app_state.tts_audio_store.get(audio_id)
    if wav is None:
        raise HTTPException(status_code=404)
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})
