// The placement editor of a video clip (#432, templates/components/placement.html): a box on a 16:9 frame that stands
// for the overlay's 1920×1080 canvas. Drag the box to move it, a corner to resize it; the number fields follow (and can
// be typed in). "Keep aspect ratio" keeps the video's own ratio while resizing. Moving snaps to the edges and the
// center. Saving and the overlay preview are htmx requests of the form, with the fields' values.
const WIDTH = 1920;
const HEIGHT = 1080;
const MIN_WIDTH = 32;
const MIN_HEIGHT = 18;
// (Canvas pixels.) How close an edge or the center must come to snap.
const SNAP = 24;

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

function clampBox(box) {
    const width = clamp(Math.round(box.width), MIN_WIDTH, WIDTH);
    const height = clamp(Math.round(box.height), MIN_HEIGHT, HEIGHT);
    return {
        x: clamp(Math.round(box.x), 0, WIDTH - width),
        y: clamp(Math.round(box.y), 0, HEIGHT - height),
        width,
        height,
    };
}

/** Moves a position to 0, the center or the far edge when it's close. */
function snap(position, size, total) {
    for (const target of [0, (total - size) / 2, total - size]) {
        if (Math.abs(position - target) <= SNAP) {
            return target;
        }
    }
    return position;
}

function initEditor(editor) {
    if (editor.dataset.placementReady) {
        return;
    }
    editor.dataset.placementReady = "true";
    const canvas = editor.querySelector("[data-placement-canvas]");
    const boxElement = editor.querySelector("[data-placement-box]");
    const video = editor.querySelector("[data-placement-video]");
    const keepAspect = editor.querySelector("[data-placement-keep-aspect]");
    const fields = Object.fromEntries(
        [...editor.querySelectorAll("[data-placement-field]")].map((field) => [field.dataset.placementField, field]),
    );
    let videoRatio = null;

    const read = () =>
        clampBox({
            x: Number(fields.x.value) || 0,
            y: Number(fields.y.value) || 0,
            width: Number(fields.width.value) || WIDTH,
            height: Number(fields.height.value) || HEIGHT,
        });
    let box = read();

    const render = () => {
        boxElement.style.left = `${(box.x / WIDTH) * 100}%`;
        boxElement.style.top = `${(box.y / HEIGHT) * 100}%`;
        boxElement.style.width = `${(box.width / WIDTH) * 100}%`;
        boxElement.style.height = `${(box.height / HEIGHT) * 100}%`;
        for (const [name, field] of Object.entries(fields)) {
            if (Number(field.value) !== box[name]) {
                field.value = String(box[name]);
            }
        }
    };
    const set = (next) => {
        box = clampBox(next);
        render();
    };
    const ratio = () => videoRatio || box.width / box.height;

    /** The largest box of `ratio` that fits into `width` × `height`. */
    const fitRatio = (width, height, r) => (width / height > r ? [height * r, height] : [width, width / r]);

    video?.addEventListener("loadedmetadata", () => {
        if (video.videoWidth && video.videoHeight) {
            videoRatio = video.videoWidth / video.videoHeight;
        }
    });

    for (const [name, field] of Object.entries(fields)) {
        field.addEventListener("change", () => {
            const next = { ...box, [name]: Number(field.value) || 0 };
            if (keepAspect.checked && (name === "width" || name === "height")) {
                if (name === "width") {
                    next.height = next.width / ratio();
                } else {
                    next.width = next.height * ratio();
                }
                // Too big for the canvas: as big as fits.
                if (next.width > WIDTH || next.height > HEIGHT) {
                    [next.width, next.height] = fitRatio(WIDTH, HEIGHT, ratio());
                }
            }
            set(next);
        });
    }

    editor.querySelector("[data-placement-center]")?.addEventListener("click", () => {
        set({ ...box, x: (WIDTH - box.width) / 2, y: (HEIGHT - box.height) / 2 });
    });
    editor.querySelector("[data-placement-fill]")?.addEventListener("click", () => {
        set({ x: 0, y: 0, width: WIDTH, height: HEIGHT });
    });

    // Dragging: the box (move) or a corner (resize, the opposite corner stays).
    let drag = null;
    boxElement.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) {
            return;
        }
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        drag = {
            pointerId: event.pointerId,
            handle: event.target.closest("[data-placement-handle]")?.dataset.placementHandle || null,
            startX: event.clientX,
            startY: event.clientY,
            scale: WIDTH / rect.width,
            start: { ...box },
            ratio: ratio(),
        };
        boxElement.setPointerCapture(event.pointerId);
        boxElement.dataset.dragging = "true";
    });
    boxElement.addEventListener("pointermove", (event) => {
        if (!drag || event.pointerId !== drag.pointerId) {
            return;
        }
        const dx = (event.clientX - drag.startX) * drag.scale;
        const dy = (event.clientY - drag.startY) * drag.scale;
        const { start } = drag;
        if (!drag.handle) {
            const width = start.width;
            const height = start.height;
            set({
                x: snap(clamp(start.x + dx, 0, WIDTH - width), width, WIDTH),
                y: snap(clamp(start.y + dy, 0, HEIGHT - height), height, HEIGHT),
                width,
                height,
            });
            return;
        }
        const west = drag.handle.includes("w");
        const north = drag.handle.includes("n");
        // The fixed corner, and how far the dragged one may go.
        const fixedX = west ? start.x + start.width : start.x;
        const fixedY = north ? start.y + start.height : start.y;
        const maxWidth = west ? fixedX : WIDTH - fixedX;
        const maxHeight = north ? fixedY : HEIGHT - fixedY;
        let width = clamp(start.width + (west ? -dx : dx), MIN_WIDTH, maxWidth);
        let height = clamp(start.height + (north ? -dy : dy), MIN_HEIGHT, maxHeight);
        if (keepAspect.checked) {
            // The axis that moved more leads; the other follows the ratio (within the room there is).
            if (Math.abs(dx) >= Math.abs(dy)) {
                height = width / drag.ratio;
            } else {
                width = height * drag.ratio;
            }
            if (width > maxWidth || height > maxHeight) {
                [width, height] = fitRatio(maxWidth, maxHeight, drag.ratio);
            }
        }
        set({ x: west ? fixedX - width : fixedX, y: north ? fixedY - height : fixedY, width, height });
    });
    const endDrag = (event) => {
        if (!drag || event.pointerId !== drag.pointerId) {
            return;
        }
        drag = null;
        delete boxElement.dataset.dragging;
    };
    boxElement.addEventListener("pointerup", endDrag);
    boxElement.addEventListener("pointercancel", endDrag);

    render();
}

export function initPlacementEditorContent(root) {
    for (const editor of root.querySelectorAll("[data-placement-editor]")) {
        initEditor(editor);
    }
}
