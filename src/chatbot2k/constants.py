from pathlib import Path

STATIC_FILES_DIRECTORY = Path(__file__).parent.parent.parent / "static"
SOUNDBOARD_FILES_DIRECTORY = STATIC_FILES_DIRECTORY / "soundboard"
# The following version is relative to the web server root.
RELATIVE_SOUNDBOARD_FILES_DIRECTORY = Path("static") / "soundboard"
# The overlay fetches synthesized speech from here (see `routes/overlay.py`).
TTS_AUDIO_ROUTE_PREFIX = "/overlay/tts"
# The files of the Stage's assets (#348): next to the soundboard files (in the same volume of the Docker setup).
STAGE_ASSETS_DIRECTORY = SOUNDBOARD_FILES_DIRECTORY / "stage-assets"
RELATIVE_STAGE_ASSETS_DIRECTORY = RELATIVE_SOUNDBOARD_FILES_DIRECTORY / "stage-assets"
# The assets that came with the bot before #348. A migration copied them into `STAGE_ASSETS_DIRECTORY` once.
BUNDLED_STAGE_ASSETS_DIRECTORY = STATIC_FILES_DIRECTORY / "stage"
