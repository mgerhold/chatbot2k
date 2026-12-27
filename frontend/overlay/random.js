// Seeded randomness for the renderer (#574). Renderer code never uses the browser's unseeded generator (a unit test
// checks this): effects that need randomness (e.g. particles, later) draw from the stage's generator, so a frame at a
// given time is the same in every run with the same seed (tests, previews, frames rendered for inspection).

/** A small, fast 32-bit PRNG (mulberry32). */
export function createRandom(seed) {
    let state = seed >>> 0;
    const next = () => {
        state = (state + 0x6d2b79f5) >>> 0;
        let t = state;
        t = Math.imul(t ^ (t >>> 15), t | 1);
        t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    return {
        seed: seed >>> 0,
        /** A number in [0, 1). */
        next,
        /** A number in [min, max). */
        range: (min, max) => min + (max - min) * next(),
        /** An integer in [min, max]. */
        int: (min, max) => Math.floor(min + (max - min + 1) * next()),
    };
}

/** A seed for the live overlay, where runs don't have to repeat. */
export function freshSeed() {
    const values = new Uint32Array(1);
    crypto.getRandomValues(values);
    return values[0];
}
