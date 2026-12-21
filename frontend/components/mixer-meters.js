// Level meters of the audio mixer (#385, admin overview). The overlay measures the levels; the server relays them as
// server-sent events (`MeterSnapshot`, see src/chatbot2k/meters.py) to the card's `data-url`.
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
        return "The overlay sends no levels. It needs https (or localhost), and in a normal browser a click on the page.";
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

function initMeterCard(card) {
    if (card.dataset.metersReady !== undefined) {
        return;
    }
    card.dataset.metersReady = "";
    const status = card.querySelector("[data-meter-status]");
    const meters = new Map(); // channel -> { el, rms, peak, heldPeak, heldAt }
    for (const el of card.querySelectorAll("[data-level-meter]")) {
        meters.set(el.dataset.levelMeter, { el, rms: null, peak: null, heldPeak: null, heldAt: 0 });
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

    function onSnapshot(snapshot) {
        setStatus(statusText(snapshot));
        card.dataset.metering = String(snapshot.is_metering);
        const now = performance.now();
        for (const [channel, meter] of meters) {
            const reading = snapshot.channels?.[channel];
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
        for (const meter of meters.values()) {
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

    if (!("IntersectionObserver" in window)) {
        connect();
        return;
    }
    new IntersectionObserver((entries) => {
        const visible = entries.some((entry) => entry.isIntersecting);
        if (visible) {
            connect();
        } else {
            disconnect();
        }
    }).observe(card);
}

export function initMixerMetersContent(root) {
    const cards = root.matches?.("[data-mixer-meters]") ? [root] : root.querySelectorAll("[data-mixer-meters]");
    for (const card of cards) {
        initMeterCard(card);
    }
}
