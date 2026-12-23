// The preview and placement editor of a video clip (#432, #457; templates/components/placement.html): a 16:9 frame that
// stands for the overlay's 1920×1080 canvas, with the video in its box as the overlay shows it: cropped (per edge, in
// percent of the video), fitted into the box, and rotated around the box's center. The clip's player plays the video in
// the frame (clip-player.js moves its video into the crop element). Drag the box to move it, a corner to resize it;
// the number fields follow (and can be typed in). "Keep aspect ratio" keeps the cropped video's ratio while resizing.
// Moving snaps to the edges and the center.
//
// Randomized placement (#457): "Random" next to X, Y, the size, the rotation or the crop turns its fields into a range
// (the field is the lower end, `<name>_max` the upper end, sent only while the range is on). The box shows the lower
// ends; a dashed area shows where the video can land. Moving the box moves the ranges along. The values are kept valid
// like on the server (`chatbot2k.types.clip_placement`): every box that can be drawn lies inside the canvas.
//
// Saving and the overlay preview are htmx requests of the form, with the fields' values.
const WIDTH = 1920;
const HEIGHT = 1080;
const MIN_WIDTH = 32;
const MIN_HEIGHT = 18;
const MAX_ROTATION = 180;
const MAX_CROP = 90;
// (Canvas pixels.) How close an edge or the center must come to snap.
const SNAP = 24;
const EDGES = ["left", "top", "right", "bottom"];

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const tenths = (value) => Math.round(value * 10) / 10;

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

/** Moves a position to `low`, the center or the far edge when it's close. */
function snap(position, size, total, low = 0) {
    for (const target of [low, (total - size) / 2, total - size]) {
        if (Math.abs(position - target) <= SNAP) {
            return target;
        }
    }
    return position;
}

/** The largest box of `ratio` that fits into `width` × `height`. */
const fitRatio = (width, height, r) => (width / height > r ? [height * r, height] : [width, width / r]);

function initEditor(editor) {
    if (editor.dataset.placementReady) {
        return;
    }
    editor.dataset.placementReady = "true";
    const canvas = editor.querySelector("[data-placement-canvas]");
    const boxElement = editor.querySelector("[data-placement-box]");
    const cropElement = editor.querySelector("[data-placement-crop]");
    const areaElement = editor.querySelector("[data-placement-area]");
    const video = editor.querySelector("[data-placement-video]");
    const keepAspect = editor.querySelector("[data-placement-keep-aspect]");
    const heightNote = editor.querySelector("[data-placement-height-note]");
    const fields = Object.fromEntries(
        [...editor.querySelectorAll("[data-placement-field]")].map((field) => [field.dataset.placementField, field]),
    );
    const toggles = Object.fromEntries(
        [...editor.querySelectorAll("[data-placement-random]")].map((toggle) => [toggle.dataset.placementRandom, toggle]),
    );
    // The fields of a range's upper ends, by toggle.
    const maxFields = {
        x: [fields.x_max],
        y: [fields.y_max],
        size: [fields.width_max],
        rotation: [fields.rotation_max],
        crop: EDGES.map((edge) => fields[`crop_${edge}_max`]),
    };
    let videoRatio = null;

    const number = (name, fallback = 0) => {
        const value = Number(fields[name]?.value);
        return Number.isFinite(value) && fields[name]?.value !== "" ? value : fallback;
    };
    const random = Object.fromEntries(Object.entries(toggles).map(([name, toggle]) => [name, toggle.checked]));
    let box = clampBox({
        x: number("x"),
        y: number("y"),
        width: number("width", WIDTH),
        height: number("height", HEIGHT),
    });
    let rotation = number("rotation");
    let crop = Object.fromEntries(EDGES.map((edge) => [edge, number(`crop_${edge}`)]));
    const max = {
        x: number("x_max", box.x),
        y: number("y_max", box.y),
        width: number("width_max", box.width),
        rotation: number("rotation_max", rotation),
        crop: Object.fromEntries(EDGES.map((edge) => [edge, number(`crop_${edge}_max`, crop[edge])])),
    };

    const widestWidth = () => (random.size ? max.width : box.width);
    const heightFor = (width) => Math.round((box.height * width) / box.width);
    const spanX = () => (random.x ? max.x - box.x : 0);
    const spanY = () => (random.y ? max.y - box.y : 0);
    /** The aspect ratio of the cropped video (the box's own while the video's isn't known yet). */
    const ratio = () =>
        videoRatio
            ? (videoRatio * (100 - crop.left - crop.right)) / Math.max(1, 100 - crop.top - crop.bottom)
            : box.width / box.height;

    /** Keeps every value valid (like `ClipPlacement` on the server). */
    const normalize = () => {
        box = clampBox(box);
        rotation = tenths(clamp(rotation, -MAX_ROTATION, MAX_ROTATION));
        crop.left = tenths(clamp(crop.left, 0, MAX_CROP));
        crop.right = tenths(clamp(crop.right, 0, MAX_CROP - crop.left));
        crop.top = tenths(clamp(crop.top, 0, MAX_CROP));
        crop.bottom = tenths(clamp(crop.bottom, 0, MAX_CROP - crop.top));
        const widest = Math.max(box.width, Math.floor(Math.min(WIDTH - box.x, ((HEIGHT - box.y) * box.width) / box.height)));
        max.width = Math.round(clamp(max.width, box.width, widest));
        max.x = Math.round(clamp(max.x, box.x, WIDTH - widestWidth()));
        max.y = Math.round(clamp(max.y, box.y, HEIGHT - heightFor(widestWidth())));
        max.rotation = tenths(clamp(max.rotation, rotation, MAX_ROTATION));
        max.crop.left = tenths(clamp(max.crop.left, crop.left, MAX_CROP - crop.right));
        max.crop.right = tenths(clamp(max.crop.right, crop.right, MAX_CROP - max.crop.left));
        max.crop.top = tenths(clamp(max.crop.top, crop.top, MAX_CROP - crop.bottom));
        max.crop.bottom = tenths(clamp(max.crop.bottom, crop.bottom, MAX_CROP - max.crop.top));
    };

    const values = () => ({
        ...box,
        rotation,
        ...Object.fromEntries(EDGES.map((edge) => [`crop_${edge}`, crop[edge]])),
        x_max: max.x,
        y_max: max.y,
        width_max: max.width,
        rotation_max: max.rotation,
        ...Object.fromEntries(EDGES.map((edge) => [`crop_${edge}_max`, max.crop[edge]])),
    });

    /** The video in the box: the crop element is the cropped video fitted into the box; the video inside it is
     * positioned so that only the cropped part shows (percentages, so it scales with the frame). */
    const renderVideo = () => {
        const naturalWidth = videoRatio || box.width / box.height;
        const naturalHeight = 1;
        const croppedWidth = naturalWidth * (1 - (crop.left + crop.right) / 100);
        const croppedHeight = naturalHeight * (1 - (crop.top + crop.bottom) / 100);
        const scale = Math.min(box.width / croppedWidth, box.height / croppedHeight);
        const shownWidth = croppedWidth * scale;
        const shownHeight = croppedHeight * scale;
        const style = cropElement.style;
        style.width = `${(shownWidth / box.width) * 100}%`;
        style.height = `${(shownHeight / box.height) * 100}%`;
        style.left = `${((box.width - shownWidth) / 2 / box.width) * 100}%`;
        style.top = `${((box.height - shownHeight) / 2 / box.height) * 100}%`;
        style.setProperty("--video-width", `${(naturalWidth / croppedWidth) * 100}%`);
        style.setProperty("--video-height", `${(naturalHeight / croppedHeight) * 100}%`);
        style.setProperty("--video-left", `${(-(crop.left / 100) * naturalWidth / croppedWidth) * 100}%`);
        style.setProperty("--video-top", `${(-(crop.top / 100) * naturalHeight / croppedHeight) * 100}%`);
    };

    /** Where the video can land (randomized): the bounding box of every box that can be drawn, rotated. */
    const renderArea = () => {
        const isRandom = random.x || random.y || random.size || random.rotation;
        areaElement.hidden = !isRandom;
        if (!isRandom) {
            return;
        }
        const xs = random.x ? [box.x, max.x] : [box.x];
        const ys = random.y ? [box.y, max.y] : [box.y];
        const widths = random.size ? [box.width, max.width] : [box.width];
        const angles = [rotation];
        if (random.rotation) {
            // (Sampled: the extent of a rotated box isn't monotonic in the angle.)
            for (let angle = rotation; angle < max.rotation; angle += 5) {
                angles.push(angle);
            }
            angles.push(max.rotation);
        }
        let left = Infinity;
        let top = Infinity;
        let right = -Infinity;
        let bottom = -Infinity;
        for (const width of widths) {
            const height = heightFor(width);
            for (const angle of angles) {
                const radians = (angle * Math.PI) / 180;
                const cos = Math.abs(Math.cos(radians));
                const sin = Math.abs(Math.sin(radians));
                const halfX = (width * cos + height * sin) / 2;
                const halfY = (width * sin + height * cos) / 2;
                for (const x of xs) {
                    left = Math.min(left, x + width / 2 - halfX);
                    right = Math.max(right, x + width / 2 + halfX);
                }
                for (const y of ys) {
                    top = Math.min(top, y + height / 2 - halfY);
                    bottom = Math.max(bottom, y + height / 2 + halfY);
                }
            }
        }
        areaElement.style.left = `${(left / WIDTH) * 100}%`;
        areaElement.style.top = `${(top / HEIGHT) * 100}%`;
        areaElement.style.width = `${((right - left) / WIDTH) * 100}%`;
        areaElement.style.height = `${((bottom - top) / HEIGHT) * 100}%`;
        areaElement.dataset.bounds = [left, top, right - left, bottom - top].map(Math.round).join(",");
    };

    const render = () => {
        boxElement.style.left = `${(box.x / WIDTH) * 100}%`;
        boxElement.style.top = `${(box.y / HEIGHT) * 100}%`;
        boxElement.style.width = `${(box.width / WIDTH) * 100}%`;
        boxElement.style.height = `${(box.height / HEIGHT) * 100}%`;
        boxElement.style.transform = rotation ? `rotate(${rotation}deg)` : "";
        renderVideo();
        renderArea();
        for (const [name, value] of Object.entries(values())) {
            const field = fields[name];
            if (field && Number(field.value) !== value) {
                field.value = String(value);
            }
        }
        for (const [name, toggle] of Object.entries(toggles)) {
            toggle.checked = random[name];
            const range = editor.querySelector(`[data-placement-range="${name}"]`);
            if (random[name]) {
                range?.setAttribute("data-randomized", "");
            } else {
                range?.removeAttribute("data-randomized");
            }
            for (const field of maxFields[name] ?? []) {
                if (field) {
                    field.disabled = !random[name];
                }
            }
        }
        if (heightNote) {
            heightNote.hidden = !random.size;
        }
    };
    const update = () => {
        normalize();
        render();
    };

    video?.addEventListener("loadedmetadata", () => {
        if (video.videoWidth && video.videoHeight) {
            videoRatio = video.videoWidth / video.videoHeight;
            render();
        }
    });

    for (const [name, field] of Object.entries(fields)) {
        field.addEventListener("change", () => {
            const value = Number(field.value) || 0;
            if (name in box) {
                const next = { ...box, [name]: value };
                if (keepAspect.checked && (name === "width" || name === "height")) {
                    const r = ratio();
                    if (name === "width") {
                        next.height = next.width / r;
                    } else {
                        next.width = next.height * r;
                    }
                    // Too big for the canvas: as big as fits.
                    if (next.width > WIDTH || next.height > HEIGHT) {
                        [next.width, next.height] = fitRatio(WIDTH, HEIGHT, r);
                    }
                }
                box = next;
            } else if (name === "rotation") {
                rotation = value;
            } else if (name.startsWith("crop_") && !name.endsWith("_max")) {
                crop = { ...crop, [name.slice(5)]: value };
            } else if (name.endsWith("_max")) {
                const base = name.slice(0, -4);
                if (base.startsWith("crop_")) {
                    max.crop[base.slice(5)] = value;
                } else {
                    max[base] = value;
                }
            }
            update();
        });
    }

    for (const [name, toggle] of Object.entries(toggles)) {
        toggle.addEventListener("change", () => {
            random[name] = toggle.checked;
            // A range starts at the value itself (from = to).
            if (toggle.checked) {
                if (name === "x") max.x = box.x;
                if (name === "y") max.y = box.y;
                if (name === "size") max.width = box.width;
                if (name === "rotation") max.rotation = rotation;
                if (name === "crop") max.crop = { ...crop };
            }
            update();
        });
    }

    editor.querySelector("[data-placement-center]")?.addEventListener("click", () => {
        // The whole range of positions is centered.
        const sx = spanX();
        const sy = spanY();
        box = { ...box, x: (WIDTH - widestWidth() - sx) / 2, y: (HEIGHT - heightFor(widestWidth()) - sy) / 2 };
        box = clampBox(box);
        max.x = box.x + sx;
        max.y = box.y + sy;
        update();
    });
    editor.querySelector("[data-placement-fill]")?.addEventListener("click", () => {
        box = { x: 0, y: 0, width: WIDTH, height: HEIGHT };
        random.x = false;
        random.y = false;
        random.size = false;
        update();
    });

    // Dragging: the box (move, with its ranges) or a corner (resize, the opposite corner stays).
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
            spanX: spanX(),
            spanY: spanY(),
            widest: widestWidth(),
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
            // The range moves along: the widest box at the far end stays inside the canvas.
            const roomX = WIDTH - drag.widest - drag.spanX;
            const roomY = HEIGHT - heightFor(drag.widest) - drag.spanY;
            const x = snap(clamp(start.x + dx, 0, roomX), drag.widest + drag.spanX, WIDTH);
            const y = snap(clamp(start.y + dy, 0, roomY), heightFor(drag.widest) + drag.spanY, HEIGHT);
            box = { ...box, x, y };
            max.x = Math.round(x) + drag.spanX;
            max.y = Math.round(y) + drag.spanY;
            update();
            return;
        }
        const west = drag.handle.includes("w");
        const north = drag.handle.includes("n");
        if (!rotation) {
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
            box = { x: west ? fixedX - width : fixedX, y: north ? fixedY - height : fixedY, width, height };
            update();
            return;
        }
        // A rotated box: the pointer moves in the box's own directions, and the opposite corner stays where it is on
        // the screen (the box is then kept inside the canvas).
        const radians = (rotation * Math.PI) / 180;
        const cos = Math.cos(radians);
        const sin = Math.sin(radians);
        const localX = dx * cos + dy * sin;
        const localY = -dx * sin + dy * cos;
        let width = Math.max(MIN_WIDTH, start.width + (west ? -localX : localX));
        let height = Math.max(MIN_HEIGHT, start.height + (north ? -localY : localY));
        if (keepAspect.checked) {
            if (Math.abs(localX) >= Math.abs(localY)) {
                height = width / drag.ratio;
            } else {
                width = height * drag.ratio;
            }
        }
        [width, height] = width > WIDTH || height > HEIGHT ? fitRatio(WIDTH, HEIGHT, width / height) : [width, height];
        const toCorner = (w, h) => [(west ? w : -w) / 2, (north ? h : -h) / 2];
        const [fx0, fy0] = toCorner(start.width, start.height);
        const centerX = start.x + start.width / 2;
        const centerY = start.y + start.height / 2;
        const fixedX = centerX + fx0 * cos - fy0 * sin;
        const fixedY = centerY + fx0 * sin + fy0 * cos;
        const [fx1, fy1] = toCorner(width, height);
        const newCenterX = fixedX - (fx1 * cos - fy1 * sin);
        const newCenterY = fixedY - (fx1 * sin + fy1 * cos);
        box = { x: newCenterX - width / 2, y: newCenterY - height / 2, width, height };
        update();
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

    update();
}

export function initPlacementEditorContent(root) {
    for (const editor of root.querySelectorAll("[data-placement-editor]")) {
        initEditor(editor);
    }
}
