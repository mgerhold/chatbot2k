"""Tests for the in-memory TTS audio store and the overlay route that serves it."""

from typing import cast

import pytest
from fastapi import HTTPException

from chatbot2k.app_state import AppState
from chatbot2k.routes import overlay
from chatbot2k.tts.audio_store import TtsAudioStore


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_stored_audio_can_be_fetched_until_it_expires() -> None:
    clock = _FakeClock()
    store = TtsAudioStore(clock=clock)
    audio_id = store.add(b"RIFF...", keep_for_seconds=10)
    assert store.get(audio_id) == b"RIFF..."
    clock.now += 9.9
    assert store.get(audio_id) == b"RIFF..."
    clock.now += 0.1
    assert store.get(audio_id) is None
    assert len(store) == 0


def test_ids_are_unique_and_unknown_ids_return_nothing() -> None:
    store = TtsAudioStore()
    ids = {store.add(b"x", keep_for_seconds=10) for _ in range(100)}
    assert len(ids) == 100
    assert store.get("does-not-exist") is None


class _FakeAppState:
    def __init__(self) -> None:
        self.tts_audio_store = TtsAudioStore()


@pytest.mark.asyncio
async def test_route_serves_stored_audio() -> None:
    app_state = _FakeAppState()
    audio_id = app_state.tts_audio_store.add(b"RIFF-wav", keep_for_seconds=10)
    response = await overlay.tts_audio(audio_id, cast(AppState, app_state))
    assert response.body == b"RIFF-wav"
    assert response.media_type == "audio/wav"
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
async def test_route_returns_404_for_unknown_audio() -> None:
    with pytest.raises(HTTPException) as error:
        await overlay.tts_audio("unknown", cast(AppState, _FakeAppState()))
    assert error.value.status_code == 404
