// Level meters of the audio mixer (#385; admin overview and mixer page). The overlay measures the levels; the server relays them as
// server-sent events (`MeterSnapshot`, see src/chatbot2k/meters.py) to the card's `data-url`.
//
// Also the meters of the limiters (#386) and compressors (#398): input, gain reduction and output, and a note when one
// that is on doesn't run on the overlay.
//
// Connected only while the card is visible. The bar is the RMS level, the line the peak: it holds for 1.5 s, then
// falls at 20 dB/s (with reduced motion: it jumps to the current peak instead). Scale: −60 to 0 dBFS, like the faders.
// The meters are hidden from screen readers; the status line says when there are no levels, and why.

const MIN_DB = -60;
const PEAK_HOLD_MS = 1500;
const PEAK_FALL_DB_PER_SECOND = 20;

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function statusText(snapshot) {
    if (snapshot.overlays === 0) {
        return "No overlay connected: meters need the overlay running (OBS).";
    }
    if (!snapshot.is_metering) {
        return (
            "The overlay sends no levels, so the meters (and whether the limiters run) can't be shown. It needs https " +
            "(or localhost) and a connection that allows WebSockets, and in a normal browser a click on the page."
        );
    }
    if (snapshot.overlays > 1) {
        return `${snapshot.overlays} overlays connected; the meters show one of them.`;
    }
    return "";
}

// 0 to 100 (%) on the meter's scale.
function position(db) {
    if (db === null || db === undefined || db <= MIN_DB) {
        return 0;
    }
    return Math.min(100, ((db - MIN_DB) / -MIN_DB) * 100);
}

// The color of the peak line: green, yellow from −12, red from −3 dBFS (the bar's gradient uses the same steps).
function zone(db) {
    if (db === null) {
        return "off";
    }
    if (db >= -3) {
        return "red";
    }
    return db >= -12 ? "yellow" : "green";
}

// The gain reduction meter: 0 to −24 dB, as 0 to 100 % (from the right).
const REDUCTION_RANGE_DB = 24;
// A limiter that is on counts as inactive when the overlay sends no meters for it for this long.
const INACTIVE_AFTER_MS = 1000;

function reductionPosition(db) {
    return Math.min(100, Math.max(0, (-db / REDUCTION_RANGE_DB) * 100));
}

function initMeterCard(card) {
    if (card.dataset.metersReady !== undefined) {
        return;
    }
    card.dataset.metersReady = "";
    const status = card.querySelector("[data-meter-status]");
    // Level meters: { el, read(snapshot) -> { peak, rms } or undefined, rms, peak, heldPeak, heldAt }.
    const meters = [];
    const addMeter = (el, read) => meters.push({ el, read, rms: null, peak: null, heldPeak: null, heldAt: 0 });
    for (const el of card.querySelectorAll("[data-level-meter]")) {
        addMeter(el, (snapshot) => snapshot.channels?.[el.dataset.levelMeter]);
    }
    // Limiters (#386): their input and output meters, the gain reduction meter, and the "inactive" note.
    const limiters = [];
    for (const section of card.querySelectorAll("[data-limiter]")) {
        const channel = section.dataset.limiterChannel;
        const reading = (snapshot) => snapshot.limiters?.[channel];
        addMeter(section.querySelector('[data-limiter-meter="input"]'), (snapshot) => reading(snapshot)?.input);
        addMeter(section.querySelector('[data-limiter-meter="output"]'), (snapshot) => reading(snapshot)?.output);
        limiters.push({
            section,
            channel,
            // (The mixer page shows it twice: in the effect slot and in its settings.)
            reductions: [...section.querySelectorAll('[data-limiter-meter="reduction"]')],
            reductionTexts: [...section.querySelectorAll("[data-limiter-reduction-text]")],
            value: 0,
            heldMax: 0,
            heldAt: 0,
            inactiveSince: null,
        });
    }
    let source = null;
    let frame = null;
    let lastDraw = 0;

    function setStatus(text) {
        if (status && status.textContent !== text) {
            status.textContent = text;
            status.hidden = text === "";
        }
    }

    function onLimiterSnapshot(limiter, snapshot, now) {
        const reading = snapshot.limiters?.[limiter.channel];
        limiter.value = reading?.gain_reduction ?? 0;
        const max = reading?.gain_reduction_max ?? 0;
        for (const reduction of limiter.reductions) {
            reduction.dataset.reductionDb = reading ? String(max) : "";
        }
        const text = reading && limiter.value < -0.05 ? `−${(-limiter.value).toFixed(1)}` : "0.0";
        for (const reductionText of limiter.reductionTexts) {
            if (reductionText.textContent !== text) {
                reductionText.textContent = text;
            }
        }
        if (max <= limiter.heldMax) {
            limiter.heldMax = max;
            limiter.heldAt = now;
        }
        // Not bypassed, but the overlay, which does send levels, doesn't run it (for more than a moment: a limiter just switched
        // on reports shortly). An overlay that sends no levels at all may still run it: the status line covers that.
        const isEnabled = limiter.section.dataset.enabled === "true";
        const isInactive = Boolean(isEnabled) && snapshot.is_metering && !reading;
        limiter.inactiveSince = isInactive ? (limiter.inactiveSince ?? now) : null;
        const note = limiter.section.querySelector("[data-limiter-inactive]");
        const showNote = limiter.inactiveSince !== null && now - limiter.inactiveSince > INACTIVE_AFTER_MS;
        if (note && note.hidden === showNote) {
            note.hidden = !showNote;
        }
        limiter.section.dataset.active = String(Boolean(reading));
        // Reducing noticeably now (the effect slot's light turns yellow).
        limiter.section.dataset.limiting = String(Boolean(reading) && limiter.value < -0.5);
    }

    function onSnapshot(snapshot) {
        setStatus(statusText(snapshot));
        card.dataset.metering = String(snapshot.is_metering);
        const now = performance.now();
        for (const limiter of limiters) {
            onLimiterSnapshot(limiter, snapshot, now);
        }
        for (const meter of meters) {
            const reading = meter.read(snapshot);
            meter.rms = reading?.rms ?? null;
            meter.peak = reading?.peak ?? null;
            meter.el.dataset.rmsDb = meter.rms ?? "";
            meter.el.dataset.peakDb = meter.peak ?? "";
            if (meter.peak !== null && (meter.heldPeak === null || meter.peak >= meter.heldPeak)) {
                meter.heldPeak = meter.peak;
                meter.heldAt = now;
            }
        }
    }

    function draw(now) {
        const seconds = lastDraw ? (now - lastDraw) / 1000 : 0;
        lastDraw = now;
        for (const limiter of limiters) {
            if (now - limiter.heldAt > PEAK_HOLD_MS) {
                // The held reduction goes back towards the current one, like a falling peak.
                limiter.heldMax = reducedMotion.matches
                    ? limiter.value
                    : Math.min(0, Math.max(limiter.value, limiter.heldMax + PEAK_FALL_DB_PER_SECOND * seconds));
            }
            for (const reduction of limiter.reductions) {
                reduction.style.setProperty("--reduction", `${reductionPosition(limiter.value)}%`);
                reduction.style.setProperty("--reduction-max", `${reductionPosition(limiter.heldMax)}%`);
            }
        }
        for (const meter of meters) {
            if (meter.heldPeak !== null && now - meter.heldAt > PEAK_HOLD_MS) {
                if (reducedMotion.matches) {
                    meter.heldPeak = meter.peak;
                    meter.heldAt = now;
                } else {
                    const fallen = meter.heldPeak - PEAK_FALL_DB_PER_SECOND * seconds;
                    meter.heldPeak = meter.peak !== null && meter.peak > fallen ? meter.peak : fallen;
                    if (meter.heldPeak <= MIN_DB) {
                        meter.heldPeak = null;
                    }
                }
            }
            meter.el.style.setProperty("--meter-rms", `${position(meter.rms)}%`);
            meter.el.style.setProperty("--meter-peak", `${position(meter.heldPeak)}%`);
            meter.el.dataset.zone = zone(meter.heldPeak);
        }
        frame = requestAnimationFrame(draw);
    }

    function connect() {
        if (source) {
            return;
        }
        source = new EventSource(card.dataset.url);
        source.onmessage = (event) => {
            try {
                onSnapshot(JSON.parse(event.data));
            } catch {
                // Not a snapshot: ignore it.
            }
        };
        // EventSource reconnects on its own after an error.
        lastDraw = 0;
        frame = requestAnimationFrame(draw);
    }

    function disconnect() {
        source?.close();
        source = null;
        if (frame !== null) {
            cancelAnimationFrame(frame);
            frame = null;
        }
    }

    // The mixer page swaps the desk after adding or deleting a group (#456): the old card stops.
    let observer = null;
    card.addEventListener("htmx:beforeCleanupElement", (event) => {
        if (event.target === card) {
            observer?.disconnect();
            disconnect();
        }
    });

    if (!("IntersectionObserver" in window)) {
        connect();
        return;
    }
    observer = new IntersectionObserver((entries) => {
        const visible = entries.some((entry) => entry.isIntersecting);
        if (visible) {
            connect();
        } else {
            disconnect();
        }
    });
    observer.observe(card);
}

export function initMixerMetersContent(root) {
    const cards = root.matches?.("[data-mixer-meters]") ? [root] : root.querySelectorAll("[data-mixer-meters]");
    for (const card of cards) {
        initMeterCard(card);
    }
}
