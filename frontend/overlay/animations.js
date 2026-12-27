// The animation presets (#347): how an element enters and leaves. The server sends the preset and its duration with
// every element (src/chatbot2k/stage/animations.py) and times a script's waits from them, so an animation must take
// exactly `duration_ms` (the tween engine runs on absolute time and sets the end values exactly).
//
// Every preset animates the element's wrapper, a container around the template's tree whose pivot and position are
// the tree's anchor point (the root's x/y): scaling and shaking happen around it, slides move it.

import { STAGE_HEIGHT, STAGE_WIDTH } from "./stage.js";

// How far beyond the edge a slide starts or ends, so that shadows and outlines are off screen, too.
const SLIDE_MARGIN = 40;

function slideOffset(wrapper, preset) {
    return slideOffsetOf(wrapper.getBounds(), preset);
}

/**
 * How far something with these bounds (on the canvas) must move for a slide preset to take it just off screen. Also
 * used for the slides of a template's nodes (timeline.js, #577), from the node's own bounds.
 */
export function slideOffsetOf(bounds, preset) {
    switch (preset) {
        case "slide-left":
            return { x: -(bounds.x + bounds.width) - SLIDE_MARGIN, y: 0 };
        case "slide-right":
            return { x: STAGE_WIDTH - bounds.x + SLIDE_MARGIN, y: 0 };
        case "slide-top":
            return { x: 0, y: -(bounds.y + bounds.height) - SLIDE_MARGIN };
        case "slide-bottom":
            return { x: 0, y: STAGE_HEIGHT - bounds.y + SLIDE_MARGIN };
        default:
            return { x: 0, y: 0 };
    }
}

function shake(tweener, wrapper, duration, base) {
    // A decaying horizontal shake (four swings), back to exactly where it started.
    const amplitude = 24;
    return tweener.to(
        {},
        {},
        {
            duration,
            onUpdate: (progress) => {
                wrapper.x = progress >= 1 ? base.x : base.x + Math.sin(progress * Math.PI * 8) * amplitude * (1 - progress);
            },
        },
    ).finished;
}

/**
 * Runs an animation (`{preset, duration_ms}`) on the wrapper: `phase` is "enter" or "exit". Resolves when it has
 * ended. `base` is the wrapper's resting position.
 */
export function animate(tweener, wrapper, animation, phase, base) {
    const preset = animation?.preset || "none";
    const duration = Math.max(0, animation?.duration_ms || 0);
    const entering = phase === "enter";
    if (entering) wrapper.position.set(base.x, base.y);
    if (preset === "none" || duration === 0) {
        wrapper.alpha = entering ? 1 : 0;
        wrapper.scale.set(1);
        return Promise.resolve();
    }
    switch (preset) {
        case "fade":
            wrapper.alpha = entering ? 0 : wrapper.alpha;
            return tweener.to(wrapper, { alpha: entering ? 1 : 0 }, { duration, easing: entering ? "quadOut" : "quadIn" })
                .finished;
        case "pop":
            if (entering) {
                wrapper.alpha = 0;
                wrapper.scale.set(0.3);
                tweener.to(wrapper, { alpha: 1 }, { duration: duration * 0.4, easing: "quadOut" });
                return tweener.to(wrapper, { "scale.x": 1, "scale.y": 1 }, { duration, easing: "backOut" }).finished;
            }
            tweener.to(wrapper, { alpha: 0 }, { duration, easing: "quadIn" });
            return tweener.to(wrapper, { "scale.x": 0.6, "scale.y": 0.6 }, { duration, easing: "backIn" }).finished;
        case "shake":
            if (entering) {
                wrapper.alpha = 1;
                return shake(tweener, wrapper, duration, base);
            }
            tweener.to(wrapper, { alpha: 0 }, { duration, easing: "quadIn" });
            return shake(tweener, wrapper, duration, base);
        case "slide-left":
        case "slide-right":
        case "slide-top":
        case "slide-bottom": {
            wrapper.alpha = 1;
            const offset = slideOffset(wrapper, preset);
            const outside = { x: base.x + offset.x, y: base.y + offset.y };
            if (entering) {
                wrapper.position.set(outside.x, outside.y);
                return tweener.to(wrapper, { x: base.x, y: base.y }, { duration, easing: "cubicOut" }).finished;
            }
            return tweener.to(wrapper, { x: outside.x, y: outside.y }, { duration, easing: "cubicIn" }).finished;
        }
        default:
            // A preset this overlay doesn't know (a newer server): no animation, but the same duration.
            wrapper.alpha = entering ? 1 : 0;
            return tweener.wait(duration);
    }
}
