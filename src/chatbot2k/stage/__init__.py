"""The Stage (#344): everything the overlay shows and plays, managed on the Stage page of the admin area.

Decided in #345:

- **One OBS browser source**, `/overlay?key=<secret>` (`overlay_key`), shows every layer on a fixed virtual canvas of
  1920x1080, scaled to the size of the source. It renders with PixiJS (`frontend/overlay/`).
- **Layers** (`layers`) are created, renamed, reordered, shown and hidden on the Stage page or by scripts. Each has a
  volume and a mute for its sounds: clip x layer -> mixer channel of the sound's kind -> master. Hiding a layer also
  mutes it.
- **Scene state on the server, persistent state only:** an overlay that connects gets the layers (and the persistent
  elements) after the version and the mixer, so a reloaded browser source restores them.
- **Elements** (`elements`, #347) are made from templates (`templates`: JSON scene descriptions with text, shapes,
  images, GIFs and videos) and enter and leave with animation presets (`animations`). Scripts show them
  (`script_effects`); they leave when the script ends unless they're persistent. Assets come from an `AssetResolver`
  (`assets`: the ones uploaded on the Assets page, #348).
- **Overlay messages** are JSON objects on the overlay's event stream (`/overlay/events`), told apart by their one
  top-level key, like the older messages (`clip_url`, `tts_audio_url`, `mixer`, ...). See `protocol` for the Stage's.
"""
