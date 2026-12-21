# OBS audio routing test

A test page for the Stage concept (#345). Its question: with **"Control audio via OBS"**, which audio routes inside a
browser source does OBS actually record? The answer decides whether the overlay can process its audio itself, for
example with a limiter per mixer channel, or with level meters per channel shown in the web interface.

Background (#378): with "Control audio via OBS", the mixer's Web Audio gain nodes had no effect on the overlay's clips,
but they did affect the synthesized test tone. The first run of this page in OBS 33.0.3 showed that Web Audio
processing of media elements does work (tests 3–8 at the expected levels). So the cause is still open. Tests 9 and 10
change the volume **while** the signal plays, like a slider, which the old overlay did and test 3 doesn't.

The page is self-contained: it generates its test signal itself and needs no server.

## Running it in OBS

1. Add a **Browser** source. Check **Local file** and select `tools/obs-audio-test/index.html`. For the limiter tests
   (6–8), serve the page from localhost instead: run `python3 -m http.server 8765` in this folder and use
   `http://localhost:8765/` as the URL (see the notes).
2. Set the width to **1920** and the height to **1080**, and check **Control audio via OBS**.
3. Open the OBS **audio mixer** and watch the meter of this source. The page runs all tests in a loop. Each test plays
   1.5 s at **−24 dBFS** and then 1.5 s at **−6 dBFS** (a 440 Hz tone, with a 20 ms fade between the parts), and the
   page shows which test is playing.
4. For each test, note the peak of the OBS meter for both parts. To play a single test, right-click the source →
   **Interact** and click its **Play** button. **Stop** ends the loop.

The page also measures levels itself (the bars and the "Page meter" column). It can only measure audio that passes
through Web Audio, which is the question for the meters in the web interface.

You can also open the page in a normal browser: click once to allow audio. There, every route works (checked in
Chromium), so the browser isn't the question. Only OBS is.

## Reading the results

| Test | OBS meter (quiet / loud) | Meaning |
|---|---|---|
| 1. Reference | −24 / −6 | The meter reads correctly; the other tests compare against this. |
| 2. Element volume 0.25 | −36 / −18 | The current overlay's mixing (#378) works. |
| 3. createMediaElementSource → gain | −36 / −18 | OBS records the Web Audio output (OBS 33.0.3: yes). |
| | −24 / −6 | OBS records media elements before Web Audio. |
| | louder than −6, or both levels at once | OBS records both: the audio is doubled. |
| 4./5. captureStream → gain | −36 / −18 | **In-page processing works**: the element is silenced, and its captured stream is processed and recorded. |
| | silent | Silencing the element that way also silences its captured stream (compare 4 = muted with 5 = volume 0). |
| | −24 / −6 or louder | The element's own output still reaches OBS despite being silenced. |
| 6./7. captureStream → limiter | −24 / −18 | **The in-page limiter works** (the loud part is held at −18 dBFS). |
| 8. Decoded buffer → limiter | −24 / −18 | Decoding the file and playing it with Web Audio works (a fallback for audio files, not for videos). |
| 9. Old overlay route, changed while playing | −24 / −18 | Live gain changes (`setTargetAtTime`) arrive in OBS: the old overlay's mixing should have worked. |
| | −24 / −6 | Live gain changes don't arrive in OBS: the cause of #378. |
| 10. Element volume, changed while playing | −24 / −18 | The current overlay's live changes (#378) work in OBS. |

Tests 9 and 10 move the volume 250 ms before the loud part (timers aren't sample-exact), so the end of the quiet part
is quieter as well.

Results so far (OBS 33.0.3): every route reaches the expected level, including the live changes in tests 9 and 10.
Tests 6–8 had artifacts while the limiter ran in the `ScriptProcessorNode` fallback (see the notes); check that they're
clean with the AudioWorklet.

## Notes

- The limiter is a peak limiter with 5 ms lookahead and no makeup gain (`DynamicsCompressorNode` would add makeup gain
  automatically). The signal is delayed by 5 ms, and the gain is already down when a peak arrives, so it doesn't bend
  the waveform. On a sine it holds exactly −18.00 dBFS with no measurable harmonic distortion. The first version reacted
  to each sample and distorted.
- It runs as an AudioWorklet, loaded from a `data:` URL (as a `file://` page, Chromium refuses a `blob:` URL but
  accepts a `data:` URL). AudioWorklet only exists in a **secure context** (https, localhost, `file://`). OBS's
  "Local file" serves the page as `http://absolute/...`, which isn't one, so there the limiter runs in a
  `ScriptProcessorNode`. That runs on the page's main thread and drops out in OBS (audible artifacts in tests 6–8). The
  test's description line says which one runs and why. The real overlay is served over https, so it would use the
  worklet.
- **Crackles heard while testing are OBS's audio monitoring, not the page.** Results on 2026-12-21 (OBS 33.0.3):
  - Recordings were clean, including the start of each sound, while the monitored sound crackled now and then, and
    especially at the first sound after a pause, whatever the route.
  - Part of it was a sample rate mismatch: the monitoring device ran at 44.1 kHz, OBS at 48 kHz.
  - The startup crackle remained at 48 kHz, so it's OBS re-syncing its monitoring buffer.
  - The "Keep the audio output running" switch (digital silence or −120 dBFS noise) didn't change it.
  - To judge audio quality, listen to a recording, not to the monitoring.
- `captureStream()` delivers the element's audio before its own volume. Test 2 shows −6 dBFS on the page's input meter
  even though the element plays at 0.25. Meters fed from it have to multiply in the volume themselves.
