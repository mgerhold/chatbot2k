// Saves changes one request after the other, always merging what came in meanwhile: while a slider moves, the saved
// value follows it, and the last one saved is where it stopped (used by the mixer's strips and limiters).

// The pause between two saves while a control moves.
const CONTINUOUS_SAVE_INTERVAL_MS = 80;

// Per key (e.g. an element): whether a save is running, and the changes still to be saved (merged).
const pendingSaves = new WeakMap();

async function post(url, changes) {
    const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(changes),
    });
    if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
    }
}

// `onResult(ok, changes)` is called after every request.
export function saveMerged(key, url, changes, onResult) {
    let state = pendingSaves.get(key);
    if (!state) {
        state = { busy: false, next: null };
        pendingSaves.set(key, state);
    }
    state.next = { ...(state.next || {}), ...changes };
    if (state.busy) {
        return;
    }
    state.busy = true;
    (async () => {
        while (state.next !== null) {
            const next = state.next;
            state.next = null;
            try {
                await post(url, next);
                onResult(true, next);
            } catch {
                onResult(false, next);
            }
            await new Promise((resolve) => window.setTimeout(resolve, CONTINUOUS_SAVE_INTERVAL_MS));
        }
        state.busy = false;
    })();
}
