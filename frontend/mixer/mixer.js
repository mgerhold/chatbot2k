// The audio mixer (#318, #384, #392, #398, #435): the Web Audio graph of strips, groups, sends and effect chains that
// the overlay (templates/overlay.html) plays every sound through, and that the alert editor's preview (#660,
// frontend/components/alert-editor.js) plays its sounds through, so they sound as they will on stream. Built to
// static/js/mixer.bundle.js (a classic script, `npm run build:mixer`), which both pages load before their own code:
//
//   const mixer = window.StageMixer.createMixer({ workletUrl, reverbUrls, output, meters, onMeters, onWorkletReady });
//   mixer.context()              // the audio context (made on first use; null if the browser has none)
//   mixer.apply(state)           // the mixer's settings (the `mixer` message, `chatbot2k.mixer.MixerState`)
//   mixer.routeOf(kind)          // the layer a kind of sound is routed to (null: none, straight to the master)
//   mixer.connectMedia(el, kind, clipVolume, layerId?)  // a media element through the graph; returns a disconnect
//   mixer.connectSource(node, clipVolume, layerId)      // a source node (e.g. an AudioBufferSourceNode); the same
//   mixer.testTone(key)          // a short tone through a strip
//   mixer.resume()               // resumes the audio context (browsers start it suspended until a click)
//   await mixer.ready()          // once the worklet (or the reason it's off) and the reverbs in use have loaded
//   mixer.meterFrame()           // the meters since the last frame (the overlay sends it to the server)
//   mixer.meterStatus()          // `{ ready, offReason }`: whether the meters (and the worklet effects) run
//   mixer.view                   // read-only, for the e2e tests and debugging (the overlay's `window.overlayMixer`)
//
// Every `createMixer` is a graph of its own, with its own audio context. Options: `workletUrl` (mixer-worklet.js) and
// `reverbUrls` (`{ room, hall, cave }`, the reverb's impulse responses) are the page's asset URLs; `output`
// (`(context) => AudioNode`) is where the master goes (default: the speakers); `meters: false` leaves the level meters
// out (the worklet effects still run); `onMeters()` is called on every report of the master meter (it sets the pace of
// the overlay's meter frames); `onWorkletReady()` once the worklet has loaded.
//
// Moved here from templates/overlay.html (#660) without changing what it does.

function createMixer({
    workletUrl,
    reverbUrls = {},
    output = (context) => context.destination,
    meters = true,
    onMeters = () => {},
    onWorkletReady = () => {},
} = {}) {
    // ---- Audio mixer (#318, #384, #392, #435) ----
    // Every sound plays through one Web Audio graph of strips, like on a mixing desk:
    //   media element -> clip gain -> layer strip -> (group strip) -> master strip -> speakers
    // The Stage layers are the input channels; the kinds of sound (soundboard, entrance_sound, tts, overlay) go to the
    // layer they're routed to (`sound_routes`), or without a route straight to the master (through `directBus`).
    // Elements' videos go to their element's layer. A layer feeds the master or a group; a group feeds the master,
    // a side-chain target or nothing (#398).
    //
    // Sends (#398): a layer's sends take its sound after its effects into groups, each at its level (after the
    // fader: times the fader's volume, but never its mute, hiding or solo). A group routed to a side-chain target (a
    // compressor with its side-chain on, `output` "<strip>/<id>") feeds that compressor's key input instead of the
    // master, so its level drives the compressor (ducking); several groups may feed one key. Such a group isn't
    // heard, and a solo doesn't silence it. The server refuses routes that would loop.
    // A strip is: input gain -> effect chain (#398) -> fader (volume, mute, solo; a layer's also off while it's
    // hidden, unless it plays while hidden, #433) -> level meter. The master strip has no input gain. The admin pages
    // change the strips live (`mixer` events, also sent when the overlay connects); the test tone of the mixer plays
    // through the same strips. Strips are named by key: "master", "layer-<id>", "group-<id>".
    //
    // Solo ("solo in place", like `chatbot2k.mixer`): while anything is soloed, only a soloed layer, the layers of a
    // soloed group, and a group that is soloed or has a soloed layer are heard; sounds without a layer are silent.
    // The master never is. Mute wins over solo.
    //
    // This works in OBS with "Control audio via OBS" (checked with tools/obs-audio-test, see #345). When the mixer
    // seemed to have no effect there, OBS was showing an old overlay page (#382 makes the overlay reload itself).
    //
    // OBS browser sources may always play audio. Normal browsers start the audio context suspended until the page
    // was clicked; media that starts while it's suspended plays without the graph instead, with the mixer's volume
    // set on the element (`HTMLMediaElement.volume`, updated live, at most full volume), so it isn't silent.
    const DEFAULT_STRIP = { input_gain_db: 0.0, volume: 1.0, is_muted: false, is_soloed: false, effects: [] };
    const mixerState = { master: { ...DEFAULT_STRIP }, layers: [], groups: [], sound_routes: {} };
    let audioContext = null;
    // key -> { name, input: GainNode, fader: GainNode, effects: [effect], wiring, meter, to, sends } (see "Effects"
    // below; `to`: the node it feeds, null for nothing; `sends`: a layer's, send ID -> { node: GainNode, groupId })
    const strips = new Map();
    // Sounds without a layer -> the master (off while something is soloed).
    let directBus = null;
    // The media playing through the graph now (for the read-only view below). `key`: its layer's strip, or null.
    const routedMedia = new Set(); // { el, kind, clipGain, layerId, key }
    // The media playing without the graph (audio context not running): their volume is updated when the mixer
    // changes.
    const unroutedMedia = new Set(); // { el, kind, clipVolume, layerId, key }

    function clamp01(value) {
      return Math.max(0.0, Math.min(1.0, value));
    }

    const layerKey = (id) => `layer-${id}`;
    const groupKey = (id) => `group-${id}`;

    function layerById(id) {
      return mixerState.layers.find((layer) => layer.id === id) || null;
    }

    function groupById(id) {
      return id == null ? null : mixerState.groups.find((group) => group.id === id) || null;
    }

    // { kind: "master" | "layer" | "group", item } (item: the layer or group; null for the master or an unknown key).
    function stripOf(key) {
      if (key === "master") return { kind: "master", item: null };
      const match = /^(layer|group)-(\d+)$/.exec(key);
      if (!match) return { kind: null, item: null };
      const id = Number(match[2]);
      return { kind: match[1], item: match[1] === "layer" ? layerById(id) : groupById(id) };
    }

    function stripState(key) {
      if (key === "master") return { ...DEFAULT_STRIP, ...mixerState.master };
      const { item } = stripOf(key);
      return { ...DEFAULT_STRIP, ...((item && item.strip) || {}) };
    }

    // The layer a kind of sound goes to (null: none, straight to the master).
    function routeOf(kind) {
      const layerId = mixerState.sound_routes[kind];
      return layerId != null && layerById(layerId) ? layerId : null;
    }

    function isAnySoloed() {
      return mixerState.layers.some((layer) => layer.strip.is_soloed) ||
        mixerState.groups.some((group) => group.strip.is_soloed);
    }

    function isHeardInSolo(key) {
      if (key === "master" || !isAnySoloed()) return true;
      const { kind, item } = stripOf(key);
      if (!item) return false;
      if (kind === "layer") {
        const group = groupById(item.group_id);
        return item.strip.is_soloed || Boolean(group && group.strip.is_soloed);
      }
      return item.strip.is_soloed ||
        mixerState.layers.some((layer) => layer.group_id === item.id && layer.strip.is_soloed);
    }

    // The gain of a strip's fader, with its mute, hiding (layers) and the solos.
    function faderGain(key) {
      const state = stripState(key);
      if (state.is_muted) return 0.0;
      const { kind, item } = stripOf(key);
      // (A group that isn't heard, e.g. a side-chain key, isn't silenced by a solo.)
      if (kind === "group" && item && !isGroupHeard(item)) return Math.max(0.0, state.volume);
      // Hidden means muted, unless it was unmuted while hidden (#433).
      if (kind === "layer" && item && !item.is_visible && !item.plays_while_hidden) return 0.0;
      if (!isHeardInSolo(key)) return 0.0;
      return Math.max(0.0, state.volume);
    }

    function inputGain(key) {
      return key === "master" ? 1.0 : 10 ** ((stripState(key).input_gain_db || 0) / 20);
    }

    function directGain() {
      return isAnySoloed() ? 0.0 : 1.0;
    }

    function isGroupHeard(group) {
      return (group.output || "master") === "master";
    }

    // The strip a strip goes to: a layer to its group (if it still exists) or the master, a group to the master
    // (null: the master goes to the speakers; a group that goes to a side-chain target or nothing).
    function outputKey(key) {
      if (key === "master") return null;
      const { kind, item } = stripOf(key);
      if (kind === "layer" && item && groupById(item.group_id)) return groupKey(item.group_id);
      if (kind === "group" && item && !isGroupHeard(item)) return null;
      return "master";
    }

    // The side-chain target of a group as { strip, id } (null: none).
    function sideChainOf(key) {
      const { kind, item } = stripOf(key);
      if (kind !== "group" || !item) return null;
      const match = /^(master|(?:layer|group)-\d+)\/(\d+)$/.exec(item.output || "");
      if (!match || (match[1] !== "master" && !stripOf(match[1]).item)) return null;
      return { strip: match[1], id: Number(match[2]) };
    }

    // The node a strip feeds: the input of the strip it goes to, a compressor's key input, or null (nothing).
    function stripTarget(key) {
      const next = outputKey(key);
      if (next) return ensureStrip(next).input;
      const target = sideChainOf(key);
      if (!target) return null;
      const effect = ensureStrip(target.strip).effects.find((other) => other.id === target.id);
      return (effect && effect.keyInput) || null;
    }

    // A send's gain: its level when it's on, after the fader also times the fader's volume (not its mute).
    function sendGain(key, send) {
      if (!send.is_on) return 0.0;
      const level = 10 ** ((send.level_db || 0) / 20);
      return send.tap === "post_fader" ? level * Math.max(0.0, stripState(key).volume) : level;
    }

    function sendsOf(key) {
      const { kind, item } = stripOf(key);
      return kind === "layer" && item ? (item.sends || []).filter((send) => groupById(send.group_id)) : [];
    }

    // Builds the layer's send nodes that are new (by ID and group), drops those that are gone.
    function syncSends(strip) {
      const wanted = sendsOf(strip.name);
      const next = new Map();
      for (const send of wanted) {
        let entry = strip.sends.get(send.id);
        if (entry && entry.groupId !== send.group_id) entry = null;
        if (!entry) {
          const node = audioContext.createGain();
          node.gain.value = sendGain(strip.name, send);
          gainTargets.set(node, node.gain.value);
          node.connect(ensureStrip(groupKey(send.group_id)).input);
          entry = { node, groupId: send.group_id };
        }
        next.set(send.id, entry);
      }
      for (const [id, entry] of strip.sends) {
        if (next.get(id) !== entry) {
          try { entry.node.disconnect(); } catch {}
        }
      }
      strip.sends = next;
    }

    function getAudioContext() {
      if (audioContext) return audioContext;
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return null;
      try {
        audioContext = new Ctx();
      } catch {
        return null;
      }
      createStrip("master", output(audioContext));
      directBus = audioContext.createGain();
      directBus.gain.value = directGain();
      directBus.connect(strips.get("master").input);
      syncStrips();
      setUpMeters();
      return audioContext;
    }

    function createStrip(key, to) {
      const strip = {
        name: key, input: audioContext.createGain(), fader: audioContext.createGain(), effects: [], to, sends: new Map(),
      };
      strip.input.gain.value = inputGain(key);
      strip.fader.gain.value = faderGain(key);
      gainTargets.set(strip.input, strip.input.gain.value);
      gainTargets.set(strip.fader, strip.fader.gain.value);
      strips.set(key, strip);
      wireStrip(strip);
      return strip;
    }

    // The strip (created with what it feeds, if it doesn't exist yet).
    function ensureStrip(key) {
      const existing = strips.get(key);
      if (existing) return existing;
      const next = outputKey(key);
      // (A group to a side-chain target gets connected by syncOutputs, once the target's effects exist.)
      return createStrip(key, next ? ensureStrip(next).input : null);
    }

    // Connects input -> effects -> fader -> (meter) -> next: the effects that process (not bypassed; a limiter
    // always, it bypasses itself without a delay), and the meter once the worklet is loaded; a layer's sends after
    // its effects. Only rewired when that changes (a rewire may click, a changed setting doesn't).
    function wireStrip(strip, force = true) {
      syncEffects(strip);
      syncSends(strip);
      if (meters && metersReady && !strip.meter) addMeter(strip);
      const active = strip.effects.filter((effect) => effect.processes());
      const sendWiring = [...strip.sends].map(([id, entry]) => `${id}>${entry.groupId}`).join(",");
      const wiring = active.map((effect) => effect.key).join(",") + (sendWiring ? `|${sendWiring}` : "");
      if (!force && wiring === strip.wiring) return;
      strip.wiring = wiring;
      strip.input.disconnect();
      for (const effect of strip.effects) effect.output.disconnect();
      strip.fader.disconnect();
      if (strip.meter) strip.meter.disconnect();
      let previous = strip.input;
      for (const effect of active) {
        previous.connect(effect.input);
        previous = effect.output;
      }
      previous.connect(strip.fader);
      for (const entry of strip.sends.values()) previous.connect(entry.node);
      const last = strip.meter || strip.fader;
      if (strip.meter) strip.fader.connect(strip.meter);
      if (strip.to) last.connect(strip.to);
    }

    function removeStrip(key) {
      const strip = strips.get(key);
      if (!strip) return;
      strips.delete(key);
      for (const node of [strip.input, strip.fader, strip.meter, ...[...strip.sends.values()].map((e) => e.node)]) {
        try { node && node.disconnect(); } catch {}
      }
      strip.sends = new Map();
      for (const effect of strip.effects) effect.dispose();
      strip.effects = [];
      if (strip.meter) strip.meter.port.onmessage = null;
      meterReadings.delete(key);
      // A sound on a deleted layer goes on, straight to the master.
      for (const entry of routedMedia) {
        if (entry.key !== key) continue;
        try { entry.clipGain.disconnect(); entry.clipGain.connect(directBus); } catch {}
        entry.key = null;
      }
    }

    // Every layer and group the mixer knows has its strip (so its effects run, and the meters show it, from the
    // start), each connected to where it goes now; the strips of deleted layers and groups go.
    function syncStrips() {
      const wanted = new Set(["master", ...mixerState.groups.map((g) => groupKey(g.id)), ...mixerState.layers.map((l) => layerKey(l.id))]);
      for (const key of [...strips.keys()]) {
        if (!wanted.has(key)) removeStrip(key);
      }
      for (const key of wanted) ensureStrip(key);
      syncOutputs();
    }

    // Connects every strip to what it feeds now (also after effects were built: a side-chain target's key input).
    function syncOutputs() {
      for (const [key, strip] of strips) {
        if (key === "master") continue;
        const to = stripTarget(key);
        if (strip.to !== to) {
          strip.to = to;
          wireStrip(strip);
        }
      }
    }

    // Where a sound enters the mixer: its layer's strip, or (no layer, or an unknown one) the direct bus.
    function mixerInput(layerId) {
      if (layerId != null && layerById(layerId)) {
        const key = layerKey(layerId);
        return { node: ensureStrip(key).input, key };
      }
      return { node: directBus, key: null };
    }

    // Routes a media element through the mixer, or (while the audio context isn't running) sets its volume directly.
    // `layerId`: the layer it plays on (by default the one its kind is routed to; null: none). Returns a function
    // that disconnects it again.
    function connectToMixer(el, kind, clipVolume, layerId = routeOf(kind)) {
      const ctx = getAudioContext();
      if (ctx && ctx.state === "running") {
        try {
          // Reroutes the element's output into the graph (it no longer plays on its own).
          const source = ctx.createMediaElementSource(el);
          const clipGain = ctx.createGain();
          clipGain.gain.value = clamp01(clipVolume);
          source.connect(clipGain);
          const input = mixerInput(layerId);
          clipGain.connect(input.node);
          settleGains(chainOf(input.key));
          el.volume = 1.0;
          const entry = { el, kind, clipGain, layerId, key: input.key };
          routedMedia.add(entry);
          return () => {
            routedMedia.delete(entry);
            try { source.disconnect(); clipGain.disconnect(); } catch {}
          };
        } catch {}
      }
      const entry = { el, kind, clipVolume, layerId, key: layerId != null && layerById(layerId) ? layerKey(layerId) : null };
      unroutedMedia.add(entry);
      applyMediaVolume(entry);
      return () => unroutedMedia.delete(entry);
    }

    // The gain of a strip and what it feeds, down to the master (without the graph: no effects).
    function pathGain(key) {
      let gain = 1.0;
      let last = key;
      for (let current = key; current; current = outputKey(current)) {
        gain *= inputGain(current) * faderGain(current);
        last = current;
      }
      // (A sound that doesn't reach the master, e.g. through a side-chain group, isn't heard.)
      return last === "master" ? gain : 0.0;
    }

    // (Without the graph there are no effects, and nothing plays louder than at full volume.)
    function applyMediaVolume(entry) {
      const path = entry.key && stripOf(entry.key).item ? pathGain(entry.key) : directGain() * pathGain("master");
      entry.el.volume = clamp01(path * clamp01(entry.clipVolume));
    }

    // The gain each node is heading for (`AudioParam.value` lags behind while it ramps, and browsers may not update
    // it at all while nothing plays through the node).
    const gainTargets = new WeakMap(); // GainNode -> number
    // How each node's gain was changed last: "ramp" (something was playing) or "set" (for the tests).
    const gainChanges = new WeakMap(); // GainNode -> "ramp" | "set"
    // Test tones playing now (media playing now: `routedMedia`).
    let playingTones = 0;

    function isAnythingPlaying() {
      return routedMedia.size > 0 || playingTones > 0;
    }

    // Puts a node's gain at a value right away, without a ramp, dropping what was scheduled (also a ramp that
    // started earlier: `cancelScheduledValues(now)` would keep it).
    function snapGain(gainNode, value) {
      const param = gainNode.gain;
      param.cancelScheduledValues(0);
      param.value = value;
      gainChanges.set(gainNode, "set");
    }

    // A new gain for a node. While something plays, with a short ramp, so that moving a slider doesn't click. While
    // nothing plays, at once: a ramp scheduled while no sound flows through the node may only start once sound
    // flows again (seen in OBS, 2026-12-22: after muting a layer, the next sound still played at the old gain).
    function setGain(gainNode, value) {
      gainTargets.set(gainNode, value);
      if (!isAnythingPlaying()) {
        snapGain(gainNode, value);
        return;
      }
      const param = gainNode.gain;
      const now = audioContext.currentTime;
      const current = param.value;
      param.cancelScheduledValues(0);
      param.setValueAtTime(current, now);
      param.setTargetAtTime(value, now, 0.02);
      gainChanges.set(gainNode, "ramp");
    }

    function targetOf(gainNode) {
      return gainTargets.has(gainNode) ? gainTargets.get(gainNode) : gainNode.gain.value;
    }

    // Before a sound starts: every node it goes through is at its target (not still at an old gain, see setGain).
    function settleGains(nodes) {
      for (const node of nodes) {
        if (node && Math.abs(node.gain.value - targetOf(node)) > 1e-6) snapGain(node, targetOf(node));
      }
    }

    // The gain nodes a sound that enters at this strip (null: the direct bus) goes through.
    function chainOf(key) {
      const nodes = key ? [] : [directBus];
      for (let current = key || "master"; current; current = outputKey(current)) {
        const strip = strips.get(current);
        if (strip) nodes.push(strip.input, strip.fader);
      }
      return nodes;
    }

    function applyMixer(state) {
      mixerState.master = state.master || { ...DEFAULT_STRIP };
      mixerState.layers = state.layers || [];
      mixerState.groups = state.groups || [];
      mixerState.sound_routes = state.sound_routes || {};
      if (audioContext) {
        syncStrips();
        for (const [key, strip] of strips) {
          setGain(strip.input, inputGain(key));
          setGain(strip.fader, faderGain(key));
          wireStrip(strip, false);
          for (const send of sendsOf(key)) {
            const entry = strip.sends.get(send.id);
            if (entry) setGain(entry.node, sendGain(key, send));
          }
        }
        syncOutputs();
        setGain(directBus, directGain());
      }
      for (const entry of unroutedMedia) applyMediaVolume(entry);
    }

    // A short tone through a strip ("Test" button in the mixer).
    function playTestTone(key) {
      const ctx = getAudioContext();
      if (!ctx) return;
      if (key !== "master" && !stripOf(key).item) return;
      const play = () => {
        const target = ensureStrip(key).input;
        const oscillator = ctx.createOscillator();
        const envelope = ctx.createGain();
        const start = ctx.currentTime + 0.01;
        oscillator.type = "sine";
        oscillator.frequency.setValueAtTime(660, start);
        oscillator.frequency.setValueAtTime(880, start + 0.15);
        envelope.gain.setValueAtTime(0.0, start);
        envelope.gain.linearRampToValueAtTime(0.5, start + 0.02);
        envelope.gain.setValueAtTime(0.5, start + 0.28);
        envelope.gain.linearRampToValueAtTime(0.0, start + 0.35);
        oscillator.connect(envelope);
        envelope.connect(target);
        settleGains(chainOf(key));
        playingTones++;
        oscillator.start(start);
        oscillator.stop(start + 0.36);
        oscillator.onended = () => {
          playingTones--;
          try { oscillator.disconnect(); envelope.disconnect(); } catch {}
        };
      };
      if (ctx.state === "running") play();
      else ctx.resume().then(play, () => {});
    }

    // ---- Effects (#386, #398) and level meters (#385) ----
    // Every strip has an effect chain (`effects` of its state, in signal order). Each effect is built from its type
    // (`EFFECT_BUILDERS`) as `{ key, input, output, processes(), configure(settings), dispose() }`: it gets its settings
    // at once and again on every change (live, without rebuilding it). Most are native Web Audio nodes; the limiter,
    // the compressor and the bitcrusher are AudioWorklets (static/overlay/mixer-worklet.js), and so is the level
    // meter after each fader. A bypassed effect isn't wired into the strip (it costs nothing); a bypassed limiter or
    // compressor stays wired and passes the sound unchanged (and without the limiter's lookahead delay). Effects are
    // keyed "<strip>/<id>".
    // The meters measure post-fader, so a muted channel shows nothing. About 20 times a second the overlay sends the
    // levels (dBFS) of all of them, and the meters of the limiters and compressors that aren't bypassed, over a
    // WebSocket to `/overlay/meters`; the mixer shows them. The master meter's reports set the pace (timers are
    // slowed down in background tabs; the audio isn't).
    // AudioWorklet needs a secure context (https or localhost): elsewhere (e.g. an OBS "Local file" page) there are
    // no limiters, compressors, bitcrushers and meters, and the console says why; the other effects still work.
    const METER_WORKLET_URL = workletUrl;
    // The impulse responses of the reverb (made by tools/generate_reverb_impulses.py).
    const REVERB_URLS = reverbUrls;
    // A meter that reported nothing for this long (e.g. the audio context stopped) counts as silent.
    const METER_STALE_AFTER = 150; // ms
    let metersReady = false;
    let metersOffReason = null;
    const meterReadings = new Map(); // strip key -> { peak, rms, at, peakSinceSend }
    // effect key -> { input, output, gainReduction, gainReductionMax, at } (linear; peaks and the most gain
    // reduction since the last frame) of the limiters and compressors; no entry while one is bypassed.
    const limiterReadings = new Map();
    // Settles once the worklet has loaded, or it's clear that it won't (see `ready()`).
    let settleWorklet = null;
    const workletSettled = new Promise((resolve) => {
      settleWorklet = resolve;
    });

    function setUpMeters() {
      if (!audioContext.audioWorklet || typeof AudioWorkletNode === "undefined") {
        metersOffReason = window.isSecureContext
          ? "this browser has no AudioWorklet"
          : "AudioWorklet needs a secure context (https or localhost)";
        console.log(`Limiters and level meters off: ${metersOffReason}.`);
        settleWorklet();
        return;
      }
      audioContext.audioWorklet.addModule(METER_WORKLET_URL).then(
        () => {
          metersReady = true;
          // Put the limiters and meters into the strips that exist by now.
          for (const strip of strips.values()) wireStrip(strip);
          syncOutputs();
          settleWorklet();
          onWorkletReady();
        },
        (error) => {
          metersOffReason = `the mixer worklet didn't load (${error})`;
          console.log(`Limiters and level meters off: ${metersOffReason}.`);
          settleWorklet();
          // The graph is unchanged: everything still plays, just without limiters and meters.
        }
      );
    }

    function addMeter(strip) {
      const channel = strip.name;
      const meter = new AudioWorkletNode(audioContext, "level-meter");
      meter.port.onmessage = (event) => {
        const { peak, rms } = event.data;
        const previous = meterReadings.get(channel);
        const peakSinceSend = previous ? Math.max(previous.peakSinceSend, peak) : peak;
        meterReadings.set(channel, { peak, rms, at: performance.now(), peakSinceSend });
        if (channel === "master") onMeters();
      };
      strip.meter = meter;
    }

    // Builds the strip's effects that are new, configures those that stay, and drops those that are gone (by ID; an
    // effect whose type changed is built again). Without the worklet, the worklet effects are left out.
    function syncEffects(strip) {
      const wanted = stripState(strip.name).effects || [];
      const existing = new Map(strip.effects.map((effect) => [effect.id, effect]));
      const next = [];
      for (const settings of wanted) {
        let effect = existing.get(settings.id);
        if (effect && effect.type !== settings.type) effect = null;
        if (effect) {
          existing.delete(settings.id);
          effect.configure(settings);
        } else {
          const build = EFFECT_BUILDERS[settings.type];
          if (!build) continue;
          effect = build(`${strip.name}/${settings.id}`, settings);
          if (!effect) continue;
          effect.id = settings.id;
          effect.type = settings.type;
          effect.configure(settings);
        }
        next.push(effect);
      }
      for (const effect of existing.values()) {
        try { effect.output.disconnect(); } catch {}
        effect.dispose();
      }
      strip.effects = next;
    }

    // Sets an effect's parameter: smoothly while something plays, at once while nothing does (see setGain).
    function setParam(param, value) {
      if (!isAnythingPlaying()) {
        param.cancelScheduledValues(0);
        param.value = value;
        return;
      }
      const now = audioContext.currentTime;
      param.cancelScheduledValues(0);
      param.setValueAtTime(param.value, now);
      param.setTargetAtTime(value, now, 0.02);
    }

    const dbGain = (db) => 10 ** (db / 20);

    // An effect made of native nodes between an input and an output gain; `processes()` while it isn't bypassed.
    function nativeEffect(key, parts) {
      const input = audioContext.createGain();
      const output = audioContext.createGain();
      let bypassed = true;
      const effect = {
        key,
        input,
        output,
        processes: () => !bypassed,
        configure(settings) {
          bypassed = settings.is_bypassed !== false;
          parts.configure(settings);
        },
        dispose() {
          for (const node of [input, output, ...parts.nodes]) {
            try { node.disconnect(); } catch {}
          }
          for (const source of parts.sources || []) {
            try { source.stop(); } catch {}
          }
        },
      };
      parts.connect(input, output);
      for (const source of parts.sources || []) source.start();
      return effect;
    }

    function filter(type, q = null) {
      const node = audioContext.createBiquadFilter();
      node.type = type;
      if (q !== null) node.Q.value = q;
      return node;
    }

    // Connects nodes one after the other (and disconnects what they fed before: call it before other connections).
    function chainNodes(nodes) {
      for (let i = 0; i < nodes.length - 1; i++) {
        nodes[i].disconnect();
        nodes[i].connect(nodes[i + 1]);
      }
    }

    // Soft clipping: tanh of the input times `drive` (linear), normalized so full scale stays at full scale.
    function clipCurve(drive) {
      const curve = new Float32Array(1024);
      const norm = Math.tanh(drive);
      for (let i = 0; i < curve.length; i++) {
        const x = (i / (curve.length - 1)) * 2 - 1;
        curve[i] = Math.tanh(drive * x) / norm;
      }
      return curve;
    }

    // White noise (2 s, looped), made once.
    let noiseBuffer = null;
    function getNoiseBuffer() {
      if (noiseBuffer) return noiseBuffer;
      noiseBuffer = audioContext.createBuffer(1, audioContext.sampleRate * 2, audioContext.sampleRate);
      const samples = noiseBuffer.getChannelData(0);
      for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1;
      return noiseBuffer;
    }

    // The impulse responses, each loaded once (a promise of the AudioBuffer, or of null if it couldn't load).
    const reverbImpulses = new Map();
    function reverbImpulse(space) {
      if (!reverbImpulses.has(space)) {
        const url = REVERB_URLS[space] || REVERB_URLS.room;
        reverbImpulses.set(
          space,
          fetch(url)
            .then((response) => {
              if (!response.ok) throw new Error(`HTTP ${response.status}`);
              return response.arrayBuffer();
            })
            .then((data) => audioContext.decodeAudioData(data))
            .catch((error) => {
              console.log(`Reverb '${space}' didn't load (${error}).`);
              return null;
            })
        );
      }
      return reverbImpulses.get(space);
    }

    // The telephone effect's presets: band (Hz), a resonance, distortion (drive) and how much crackle.
    const TELEPHONE_PRESETS = {
      telephone: { low: 400, high: 3400, peakHz: 1800, peakDb: 4, peakQ: 1.2, drive: 4, noise: 1.0, level: 1.4 },
      radio: { low: 250, high: 5000, peakHz: 1200, peakDb: 3, peakQ: 0.9, drive: 2.5, noise: 1.6, level: 1.2 },
      megaphone: { low: 600, high: 3200, peakHz: 1500, peakDb: 8, peakQ: 2.0, drive: 10, noise: 0.6, level: 1.0 },
    };

    // A limiter or compressor: an AudioWorklet that bypasses itself (so it stays wired) and reports its meters while
    // it's on (in `limiterReadings`). `toWorklet`: its settings as the worklet takes them.
    // `sideChain`: it has a key input (`keyInput`, the worklet's second input) that groups can feed (#398).
    function dynamicsEffect(key, processor, settings, toWorklet, sideChain = false) {
      if (!metersReady) return null;
      const node = new AudioWorkletNode(audioContext, processor, {
        numberOfInputs: sideChain ? 2 : 1,
        processorOptions: { settings: toWorklet(settings) },
      });
      const keyInput = sideChain ? audioContext.createGain() : null;
      if (keyInput) keyInput.connect(node, 0, 1);
      node.port.onmessage = (event) => {
        const report = event.data;
        if (!report) {
          limiterReadings.delete(key);
          return;
        }
        const previous = limiterReadings.get(key);
        limiterReadings.set(key, {
          input: { peak: Math.max(report.input.peak, previous ? previous.input.peak : 0), rms: report.input.rms },
          output: { peak: Math.max(report.output.peak, previous ? previous.output.peak : 0), rms: report.output.rms },
          gainReduction: report.gainReduction,
          gainReductionMax: Math.min(report.gainReductionMax, previous ? previous.gainReductionMax : 1),
          at: performance.now(),
        });
      };
      return {
        key,
        input: node,
        output: node,
        keyInput,
        processes: () => true,
        configure: (next) => node.port.postMessage(toWorklet(next)),
        dispose() {
          node.port.onmessage = null;
          node.port.postMessage({ dispose: true });
          try { node.disconnect(); } catch {}
          try { keyInput && keyInput.disconnect(); } catch {}
          limiterReadings.delete(key);
        },
      };
    }

    const EFFECT_BUILDERS = {
      limiter: (key, settings) => dynamicsEffect(key, "limiter", settings, limiterSettings),

      compressor: (key, settings) => dynamicsEffect(key, "compressor", settings, compressorSettings, true),

      // An AudioWorklet that is wired only while it isn't bypassed (it passes the sound unchanged meanwhile).
      bitcrusher(key, settings) {
        if (!metersReady) return null;
        const node = new AudioWorkletNode(audioContext, "bitcrusher", {
          processorOptions: { settings: bitcrusherSettings(settings) },
        });
        let bypassed = true;
        return {
          key,
          input: node,
          output: node,
          processes: () => !bypassed,
          configure(next) {
            bypassed = next.is_bypassed !== false;
            node.port.postMessage(bitcrusherSettings(next));
          },
          dispose() {
            node.port.postMessage({ dispose: true });
            try { node.disconnect(); } catch {}
          },
        };
      },

      // Ring modulation: the sound times a sine (a gain at 0 whose gain the oscillator drives), mixed with the dry
      // sound.
      robot(key) {
        const dry = audioContext.createGain();
        const modulator = audioContext.createGain();
        modulator.gain.value = 0;
        const carrier = audioContext.createOscillator();
        const wet = audioContext.createGain();
        return nativeEffect(key, {
          nodes: [dry, modulator, carrier, wet],
          sources: [carrier],
          connect(input, output) {
            chainNodes([input, modulator, wet, output]);
            carrier.connect(modulator.gain);
            input.connect(dry);
            dry.connect(output);
          },
          configure(s) {
            setParam(carrier.frequency, s.frequency_hz);
            const mix = s.mix_percent / 100;
            setParam(wet.gain, mix);
            setParam(dry.gain, 1 - mix);
          },
        });
      },

      // High-pass, low shelf, three peaking bands, high shelf, low-pass; the passes only while they're on.
      eq(key) {
        const highPass = filter("highpass", Math.SQRT1_2);
        const lowShelf = filter("lowshelf");
        const bands = [filter("peaking"), filter("peaking"), filter("peaking")];
        const highShelf = filter("highshelf");
        const lowPass = filter("lowpass", Math.SQRT1_2);
        let input = null;
        let output = null;
        let passes = null;
        return nativeEffect(key, {
          nodes: [highPass, lowShelf, ...bands, highShelf, lowPass],
          connect(from, to) {
            input = from;
            output = to;
          },
          configure(s) {
            setParam(highPass.frequency, s.high_pass_hz);
            setParam(lowShelf.frequency, s.low_shelf_hz);
            setParam(lowShelf.gain, s.low_shelf_gain_db);
            bands.forEach((band, i) => {
              setParam(band.frequency, s[`band_${i + 1}_hz`]);
              setParam(band.gain, s[`band_${i + 1}_gain_db`]);
              setParam(band.Q, s[`band_${i + 1}_q`]);
            });
            setParam(highShelf.frequency, s.high_shelf_hz);
            setParam(highShelf.gain, s.high_shelf_gain_db);
            setParam(lowPass.frequency, s.low_pass_hz);
            const wanted = `${Boolean(s.is_high_pass_on)},${Boolean(s.is_low_pass_on)}`;
            if (wanted !== passes) {
              passes = wanted;
              input.disconnect();
              chainNodes([
                input,
                ...(s.is_high_pass_on ? [highPass] : []),
                lowShelf,
                ...bands,
                highShelf,
                ...(s.is_low_pass_on ? [lowPass] : []),
                output,
              ]);
            }
          },
        });
      },

      // The dry sound, plus a delay that feeds back into itself.
      echo(key) {
        const dry = audioContext.createGain();
        const delay = audioContext.createDelay(2.5);
        const feedback = audioContext.createGain();
        const wet = audioContext.createGain();
        return nativeEffect(key, {
          nodes: [dry, delay, feedback, wet],
          connect(input, output) {
            input.connect(dry);
            dry.connect(output);
            input.connect(delay);
            delay.connect(feedback);
            feedback.connect(delay);
            delay.connect(wet);
            wet.connect(output);
          },
          configure(s) {
            setParam(delay.delayTime, s.time_ms / 1000);
            setParam(feedback.gain, s.feedback_percent / 100);
            setParam(wet.gain, s.mix_percent / 100);
          },
        });
      },

      // A stereo panner, whose position an oscillator moves for auto-pan.
      pan(key) {
        const panner = audioContext.createStereoPanner();
        const lfo = audioContext.createOscillator();
        const depth = audioContext.createGain();
        depth.gain.value = 0;
        return nativeEffect(key, {
          nodes: [panner, lfo, depth],
          sources: [lfo],
          connect(input, output) {
            input.connect(panner);
            panner.connect(output);
            lfo.connect(depth);
            depth.connect(panner.pan);
          },
          configure(s) {
            setParam(panner.pan, s.position / 100);
            setParam(depth.gain, s.auto_pan_depth_percent / 100);
            setParam(lfo.frequency, s.auto_pan_rate_hz);
          },
        });
      },

      // A band-pass with a resonance, soft clipping, and noise times the sound (crackle that follows it).
      telephone(key) {
        const highPass1 = filter("highpass", Math.SQRT1_2);
        const highPass2 = filter("highpass", Math.SQRT1_2);
        const lowPass1 = filter("lowpass", Math.SQRT1_2);
        const lowPass2 = filter("lowpass", Math.SQRT1_2);
        const peak = filter("peaking");
        const shaper = audioContext.createWaveShaper();
        shaper.oversample = "2x";
        const level = audioContext.createGain();
        const noise = audioContext.createBufferSource();
        noise.buffer = getNoiseBuffer();
        noise.loop = true;
        // Noise times the band-passed sound: its gain is 0 plus the sound.
        const crackle = audioContext.createGain();
        crackle.gain.value = 0;
        const noiseAmount = audioContext.createGain();
        let preset = null;
        let noisePercent = null;
        const nodes = [highPass1, highPass2, lowPass1, lowPass2, peak, shaper, level, noise, crackle, noiseAmount];
        return nativeEffect(key, {
          nodes,
          sources: [noise],
          connect(input, output) {
            chainNodes([input, highPass1, highPass2, lowPass1, lowPass2, peak, shaper, level, output]);
            peak.connect(crackle.gain);
            noise.connect(crackle);
            crackle.connect(noiseAmount);
            noiseAmount.connect(output);
          },
          configure(s) {
            const values = TELEPHONE_PRESETS[s.preset] || TELEPHONE_PRESETS.telephone;
            if (s.preset !== preset) {
              preset = s.preset;
              for (const node of [highPass1, highPass2]) setParam(node.frequency, values.low);
              for (const node of [lowPass1, lowPass2]) setParam(node.frequency, values.high);
              setParam(peak.frequency, values.peakHz);
              setParam(peak.gain, values.peakDb);
              setParam(peak.Q, values.peakQ);
              shaper.curve = clipCurve(values.drive);
              setParam(level.gain, values.level);
              noisePercent = null;
            }
            if (s.noise_percent !== noisePercent) {
              noisePercent = s.noise_percent;
              setParam(noiseAmount.gain, (s.noise_percent / 100) * values.noise * 0.5);
            }
          },
        });
      },

      // Soft clipping after the drive, a low-pass for the tone, mixed with the dry sound, then the output gain.
      distortion(key) {
        const dry = audioContext.createGain();
        const shaper = audioContext.createWaveShaper();
        shaper.oversample = "4x";
        const tone = filter("lowpass", Math.SQRT1_2);
        const wet = audioContext.createGain();
        const level = audioContext.createGain();
        let drive = null;
        return nativeEffect(key, {
          nodes: [dry, shaper, tone, wet, level],
          connect(input, output) {
            chainNodes([input, shaper, tone, wet, level, output]);
            input.connect(dry);
            dry.connect(level);
          },
          configure(s) {
            const gain = dbGain(s.drive_db);
            if (s.drive_db !== drive) {
              drive = s.drive_db;
              // (Unnormalized: quiet sounds get louder with the drive, loud ones are clipped at full scale.)
              const curve = clipCurve(gain);
              const norm = Math.tanh(gain);
              for (let i = 0; i < curve.length; i++) curve[i] *= norm;
              shaper.curve = curve;
            }
            setParam(tone.frequency, s.tone_hz);
            const mix = s.mix_percent / 100;
            // Half the drive's boost is taken back, so turning up the drive doesn't make everything much louder.
            setParam(wet.gain, mix / Math.sqrt(gain));
            setParam(dry.gain, 1 - mix);
            setParam(level.gain, dbGain(s.output_gain_db));
          },
        });
      },

      // The dry sound, plus a convolution with the space's impulse response after the pre-delay.
      reverb(key) {
        const dry = audioContext.createGain();
        const preDelay = audioContext.createDelay(0.25);
        const convolver = audioContext.createConvolver();
        const wet = audioContext.createGain();
        let space = null;
        return nativeEffect(key, {
          nodes: [dry, preDelay, convolver, wet],
          connect(input, output) {
            chainNodes([input, preDelay, convolver, wet, output]);
            input.connect(dry);
            dry.connect(output);
          },
          configure(s) {
            if (s.space !== space) {
              space = s.space;
              const wanted = s.space;
              reverbImpulse(wanted).then((buffer) => {
                if (buffer && space === wanted) convolver.buffer = buffer;
              });
            }
            setParam(preDelay.delayTime, s.pre_delay_ms / 1000);
            setParam(wet.gain, s.mix_percent / 100);
          },
        });
      },
    };

    // A limiter's settings, as the worklet takes them.
    function limiterSettings(settings) {
      return {
        enabled: settings.is_bypassed === false,
        ceilingDb: settings.ceiling_db,
        outputGainDb: settings.output_gain_db,
        releaseMs: settings.release_ms,
        lookaheadMs: settings.lookahead_ms,
      };
    }

    function compressorSettings(settings) {
      return {
        enabled: settings.is_bypassed === false,
        thresholdDb: settings.threshold_db,
        ratio: settings.ratio,
        kneeDb: settings.knee_db,
        attackMs: settings.attack_ms,
        releaseMs: settings.release_ms,
        makeupGainDb: settings.makeup_gain_db,
        holdMs: settings.hold_ms || 0,
        sideChain: settings.is_side_chain_on === true,
      };
    }

    function bitcrusherSettings(settings) {
      return {
        enabled: settings.is_bypassed === false,
        bits: settings.bits,
        sampleRateHz: settings.sample_rate_hz,
        mix: settings.mix_percent / 100,
      };
    }

    // A gain reduction in dB (0 or less), rounded to 0.1 dB.
    function reductionDecibels(gain) {
      return Math.max(-200, Math.min(0, Math.round(200 * Math.log10(Math.max(gain, 1e-10))) / 10));
    }

    // dBFS, rounded to 0.1 dB; null for silence.
    function toDecibels(linear) {
      if (!(linear > 1e-10)) return null;
      return Math.min(24, Math.round(200 * Math.log10(linear)) / 10);
    }

    function meterFrame() {
      const now = performance.now();
      const channels = {};
      for (const [channel, reading] of meterReadings) {
        const isFresh = now - reading.at <= METER_STALE_AFTER;
        channels[channel] = isFresh
          ? { peak: toDecibels(reading.peakSinceSend), rms: toDecibels(reading.rms) }
          : { peak: null, rms: null };
        reading.peakSinceSend = 0;
      }
      const limiterFrames = {};
      for (const [channel, reading] of limiterReadings) {
        if (now - reading.at > METER_STALE_AFTER) continue;
        limiterFrames[channel] = {
          input: { peak: toDecibels(reading.input.peak), rms: toDecibels(reading.input.rms) },
          output: { peak: toDecibels(reading.output.peak), rms: toDecibels(reading.output.rms) },
          gain_reduction: reductionDecibels(reading.gainReduction),
          gain_reduction_max: reductionDecibels(reading.gainReductionMax),
        };
        reading.input.peak = 0;
        reading.output.peak = 0;
        reading.gainReductionMax = 1;
      }
      return { channels, limiters: limiterFrames };
    }

    // Read-only view of the mixer, for the end-to-end tests and for debugging (e.g. in OBS's browser source console).
    const view = {
      state: () => JSON.parse(JSON.stringify(mixerState)),
      contextState: () => (audioContext ? audioContext.state : null),
      // The strips the graph has now (keys).
      strips: () => [...strips.keys()],
      // The gain of a strip's fader (with mute, hiding and solo), and of its input gain.
      gain: (key) => (strips.has(key) ? targetOf(strips.get(key).fader) : null),
      inputGain: (key) => (strips.has(key) ? targetOf(strips.get(key).input) : null),
      // Where a strip goes (its key; null: the speakers).
      output: (key) => {
        const strip = strips.get(key);
        if (!strip) return null;
        return [...strips].find(([, other]) => other.input === strip.to)?.[0] ?? null;
      },
      // Where a group's fader goes now: a strip's key, a side-chain target's effect key, or null (nothing).
      groupOutput: (key) => {
        const strip = strips.get(key);
        if (!strip || !strip.to) return null;
        for (const [other, candidate] of strips) {
          if (candidate.input === strip.to) return other;
          const effect = candidate.effects.find((e) => e.keyInput && e.keyInput === strip.to);
          if (effect) return effect.key;
        }
        return null;
      },
      // A layer's sends in the graph, as `{ id, group, gain }` (gain: what it heads for; null: no such strip).
      sends: (key) => {
        const strip = strips.get(key);
        return strip
          ? [...strip.sends].map(([id, entry]) => ({ id, group: groupKey(entry.groupId), gain: targetOf(entry.node) }))
          : null;
      },
      // The gain of sounds without a layer (off while something is soloed).
      directGain: () => (directBus ? targetOf(directBus) : null),
      // The media playing through the graph now, as `{ kind, clipGain, layerId, strip }`.
      routedMedia: () =>
        [...routedMedia].map((entry) => ({
          kind: entry.kind, clipGain: entry.clipGain.gain.value, layerId: entry.layerId, strip: entry.key,
        })),
      // A layer's fader gain (null if the graph has no strip for it).
      layerGain: (layerId) => (strips.has(layerKey(layerId)) ? targetOf(strips.get(layerKey(layerId)).fader) : null),
      // The gain a layer's fader has now (its AudioParam), and how it was changed last.
      layerParam: (layerId) => {
        const strip = strips.get(layerKey(layerId));
        return strip ? { value: strip.fader.gain.value, change: gainChanges.get(strip.fader) || null } : null;
      },
      // The same for any strip's fader.
      faderParam: (key) => {
        const strip = strips.get(key);
        return strip ? { value: strip.fader.gain.value, change: gainChanges.get(strip.fader) || null } : null;
      },
      // The media playing without the graph (audio context not running), as `{ kind, volume }`.
      mediaVolumes: () => [...unroutedMedia].map((entry) => ({ kind: entry.kind, volume: entry.el.volume })),
      // The limiters and compressors that aren't bypassed and run (effect keys, "<strip>/<id>").
      activeLimiters: () => [...limiterReadings.keys()],
      // A strip's effects in the graph, in order, as `{ id, type, processes }` (null: no such strip).
      effects: (key) => {
        const strip = strips.get(key);
        return strip ? strip.effects.map((effect) => ({ id: effect.id, type: effect.type, processes: effect.processes() })) : null;
      },
      // The effects wired into a strip now, in order (their keys; bypassed ones aren't).
      wiring: (key) => (strips.has(key) ? strips.get(key).wiring.split(",").filter(Boolean) : null),
    };

    function resumeAudio() {
      const ctx = getAudioContext();
      if (ctx && ctx.state !== "running") ctx.resume().catch(() => {});
    }

    // Routes a source node (e.g. an AudioBufferSourceNode that is about to start) through the mixer: its clip gain
    // into its layer's strip (null or an unknown layer: the direct bus). It counts as playing (gain changes ramp)
    // until the returned function disconnects it, which happens by itself once it ends.
    function connectSource(node, clipVolume, layerId) {
      const ctx = getAudioContext();
      if (!ctx) return () => {};
      const clipGain = ctx.createGain();
      clipGain.gain.value = clamp01(clipVolume);
      node.connect(clipGain);
      const input = mixerInput(layerId);
      clipGain.connect(input.node);
      settleGains(chainOf(input.key));
      const entry = { el: null, kind: "source", clipGain, layerId, key: input.key };
      routedMedia.add(entry);
      const disconnect = () => {
        if (!routedMedia.delete(entry)) return;
        try { node.disconnect(); clipGain.disconnect(); } catch {}
      };
      node.addEventListener?.("ended", disconnect);
      return disconnect;
    }

    return {
      context: getAudioContext,
      apply: applyMixer,
      routeOf,
      connectMedia: connectToMixer,
      connectSource,
      testTone: playTestTone,
      resume: resumeAudio,
      // (Only after `context()`: the worklet starts loading with the audio context.)
      async ready() {
        if (!audioContext) return;
        await workletSettled;
        await Promise.all([...reverbImpulses.values()]);
      },
      meterFrame,
      meterStatus: () => ({ ready: metersReady, offReason: metersOffReason }),
      view,
    };
}

window.StageMixer = { createMixer };
