// The preview and placement editor of a video clip (#432, #457; templates/components/placement.html): a 16:9 frame that
// stands for the overlay's 1920×1080 canvas, with the video in its box as the overlay shows it: cropped (per edge, in
// percent of the video), fitted into the box, and rotated around the box's center. The clip's player plays the video in
// the frame (clip-player.js moves its video into the crop element). The number fields follow every change and update
// the frame while they are typed in (#464). "Keep aspect ratio" keeps the cropped video's ratio while resizing.
//
// With the mouse (#464): drag the box to move it (it snaps to the edges and the center), a corner to resize it, the
// round knob to rotate it (Shift: in steps of 15°; it snaps to multiples of 45°), and the bars on the picture's edges to
// crop it (the picture stays where it is; the box shrinks to the cropped picture).
//
// Randomized placement (#457): "Random" next to X, Y, the size, the rotation or the crop turns its fields into a range
// (the field is the lower end, `<name>_max` the upper end, sent only while the range is on). The box shows the lower
// ends; a dashed area shows where the video can land, and a dashed box ("to") the upper ends of X, Y, the size and the
// rotation, which can be dragged, resized (its corner) and rotated (its knob) like the box. A random crop shows the
// part of the video that its upper ends leave as a dashed frame in the picture, with draggable edges. Moving the box
// moves the X and Y ranges along. The values are kept valid like on the server (`chatbot2k.types.clip_placement`).
//
// Past the canvas edges (#475): a box may reach past the edges, so only part of the clip shows; at least the smallest
// box (32×18) of every box that can be drawn stays on the canvas. The frame has a margin around the canvas, and the
// corners and knobs of a box that isn't rotated are kept inside the visible part of the box (dragging them works as
// usual, by how far the pointer moves).
//
// The editor has no form of its own (#475): its fields are part of the edit sheet's form, which saves them along with
// the clip's other settings. A change made with the mouse or the helper buttons marks the form as changed (a `change`
// event for frontend/components/unsaved-changes.js). The overlay preview is an htmx request with the form's values.
const WIDTH = 1920;
const HEIGHT = 1080;
const MIN_WIDTH = 32;
const MIN_HEIGHT = 18;
const MAX_ROTATION = 180;
const MAX_CROP = 90;
// (Canvas pixels.) How close an edge or the center must come to snap.
const SNAP = 24;
const EDGES = ["left", "top", "right", "bottom"];
// (Degrees.) How close a rotation dragged with the mouse must come to a multiple of 45° to snap; the step with Shift.
const SNAP_ROTATION = 3;
const ROTATION_STEP = 15;

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const tenths = (value) => Math.round(value * 10) / 10;
const degrees = (radians) => (radians * 180) / Math.PI;
/** An angle in −180° to 180°. */
const wrapAngle = (angle) => ((((angle + 180) % 360) + 360) % 360) - 180;

/** A rotation dragged with the mouse: in steps with Shift, otherwise snapped to multiples of 45° when close. */
function snapRotation(angle, stepped) {
    if (stepped) {
        return Math.round(angle / ROTATION_STEP) * ROTATION_STEP;
    }
    const nearest = Math.round(angle / 45) * 45;
    return Math.abs(angle - nearest) <= SNAP_ROTATION ? nearest : angle;
}

/** At most the canvas's size, and at least the smallest box of it on the canvas (#475). */
function clampBox(box) {
    const width = clamp(Math.round(box.width), MIN_WIDTH, WIDTH);
    const height = clamp(Math.round(box.height), MIN_HEIGHT, HEIGHT);
    return {
        x: clamp(Math.round(box.x), MIN_WIDTH - width, WIDTH - MIN_WIDTH),
        y: clamp(Math.round(box.y), MIN_HEIGHT - height, HEIGHT - MIN_HEIGHT),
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
    const stage = editor.querySelector("[data-placement-stage]");
    const canvas = editor.querySelector("[data-placement-canvas]");
    const boxElement = editor.querySelector("[data-placement-box]");
    const cropElement = editor.querySelector("[data-placement-crop]");
    const areaElement = editor.querySelector("[data-placement-area]");
    const cropMaxElement = editor.querySelector("[data-placement-crop-max]");
    const ghostElement = editor.querySelector("[data-placement-ghost]");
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
        // (The largest box is at most the canvas's size; the far ends keep the smallest box on the canvas.)
        const widest = Math.max(box.width, Math.floor(Math.min(WIDTH, (HEIGHT * box.width) / box.height)));
        max.width = Math.round(clamp(max.width, box.width, widest));
        max.x = Math.round(clamp(max.x, box.x, WIDTH - MIN_WIDTH));
        max.y = Math.round(clamp(max.y, box.y, HEIGHT - MIN_HEIGHT));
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

    /** The picture in the box (canvas pixels, around the box's center, before the rotation): the cropped video, fitted
     * into the box (`shown*`), and the whole video at that scale (`full*`; `fullLeft`/`fullTop`: its top left corner). */
    const picture = () => {
        const naturalWidth = videoRatio || box.width / box.height;
        const croppedWidth = naturalWidth * (1 - (crop.left + crop.right) / 100);
        const croppedHeight = 1 - (crop.top + crop.bottom) / 100;
        const scale = Math.min(box.width / croppedWidth, box.height / croppedHeight);
        const shownWidth = croppedWidth * scale;
        const shownHeight = croppedHeight * scale;
        const fullWidth = naturalWidth * scale;
        const fullHeight = scale;
        return {
            shownWidth,
            shownHeight,
            fullWidth,
            fullHeight,
            fullLeft: -shownWidth / 2 - (fullWidth * crop.left) / 100,
            fullTop: -shownHeight / 2 - (fullHeight * crop.top) / 100,
        };
    };

    /** The video in the box: the crop element is the cropped video fitted into the box; the video inside it is
     * positioned so that only the cropped part shows (percentages, so it scales with the frame). The crop handles sit
     * on the picture's edges; a random crop's frame shows what its upper ends leave of the video. */
    const renderVideo = () => {
        const { shownWidth, shownHeight, fullWidth, fullHeight, fullLeft, fullTop } = picture();
        const percentX = (x) => `${((x + box.width / 2) / box.width) * 100}%`;
        const percentY = (y) => `${((y + box.height / 2) / box.height) * 100}%`;
        const style = cropElement.style;
        style.width = `${(shownWidth / box.width) * 100}%`;
        style.height = `${(shownHeight / box.height) * 100}%`;
        style.left = percentX(-shownWidth / 2);
        style.top = percentY(-shownHeight / 2);
        style.setProperty("--video-width", `${(fullWidth / shownWidth) * 100}%`);
        style.setProperty("--video-height", `${(fullHeight / shownHeight) * 100}%`);
        style.setProperty("--video-left", `${((fullLeft + shownWidth / 2) / shownWidth) * 100}%`);
        style.setProperty("--video-top", `${((fullTop + shownHeight / 2) / shownHeight) * 100}%`);
        boxElement.style.setProperty("--picture-left", percentX(-shownWidth / 2));
        boxElement.style.setProperty("--picture-right", percentX(shownWidth / 2));
        boxElement.style.setProperty("--picture-top", percentY(-shownHeight / 2));
        boxElement.style.setProperty("--picture-bottom", percentY(shownHeight / 2));
        if (cropMaxElement) {
            cropMaxElement.hidden = !random.crop;
            const left = fullLeft + (fullWidth * max.crop.left) / 100;
            const right = fullLeft + fullWidth * (1 - max.crop.right / 100);
            const top = fullTop + (fullHeight * max.crop.top) / 100;
            const bottom = fullTop + fullHeight * (1 - max.crop.bottom / 100);
            Object.assign(cropMaxElement.style, {
                left: percentX(left),
                top: percentY(top),
                width: `${((right - left) / box.width) * 100}%`,
                height: `${((bottom - top) / box.height) * 100}%`,
            });
        }
    };

    /** The upper ends of X, Y, the size and the rotation, as a box (the lower ends of the values that aren't random). */
    const ghost = () => {
        const width = widestWidth();
        return {
            x: random.x ? max.x : box.x,
            y: random.y ? max.y : box.y,
            width,
            height: heightFor(width),
            rotation: random.rotation ? max.rotation : rotation,
        };
    };

    const renderGhost = () => {
        if (!ghostElement) {
            return;
        }
        ghostElement.hidden = !(random.x || random.y || random.size || random.rotation);
        const other = ghost();
        Object.assign(ghostElement.style, {
            left: `${(other.x / WIDTH) * 100}%`,
            top: `${(other.y / HEIGHT) * 100}%`,
            width: `${(other.width / WIDTH) * 100}%`,
            height: `${(other.height / HEIGHT) * 100}%`,
            transform: other.rotation ? `rotate(${other.rotation}deg)` : "",
        });
        keepHandlesInView(ghostElement, other, other.rotation);
        // Only the handles of the values that are random.
        if (random.x || random.y) {
            ghostElement.setAttribute("data-movable", "");
        } else {
            ghostElement.removeAttribute("data-movable");
        }
        for (const [handle, name] of [
            ["ghost-size", "size"],
            ["ghost-rotate", "rotation"],
        ]) {
            const element = ghostElement.querySelector(`[data-placement-handle="${handle}"]`);
            if (element) {
                element.hidden = !random[name];
            }
        }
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

    /** The part of the frame that shows (the canvas and its margin), in canvas pixels, less room for a handle. */
    const visibleArea = () => {
        const outer = stage?.getBoundingClientRect();
        const inner = canvas.getBoundingClientRect();
        if (!outer || !inner.width || !inner.height) {
            return null;
        }
        const scale = WIDTH / inner.width;
        const room = 10;
        return {
            left: (outer.left + room - inner.left) * scale,
            top: (outer.top + room - inner.top) * scale,
            right: (outer.right - room - inner.left) * scale,
            bottom: (outer.bottom - room - inner.top) * scale,
        };
    };

    /** A box past the edge of the frame (#475): its corners and knobs move into the part of it that shows (CSS
     * variables, in percent of the box; only while it isn't rotated). */
    const keepHandlesInView = (element, b, angle) => {
        const area = angle ? null : visibleArea();
        const insets = { left: 0, top: 0, right: 0, bottom: 0 };
        if (area && b.width > 0 && b.height > 0) {
            insets.left = clamp(area.left - b.x, 0, b.width) / b.width;
            insets.right = clamp(b.x + b.width - area.right, 0, b.width - insets.left * b.width) / b.width;
            insets.top = clamp(area.top - b.y, 0, b.height) / b.height;
            insets.bottom = clamp(b.y + b.height - area.bottom, 0, b.height - insets.top * b.height) / b.height;
        }
        for (const [edge, inset] of Object.entries(insets)) {
            if (inset > 0) {
                element.style.setProperty(`--inset-${edge}`, `${inset * 100}%`);
            } else {
                element.style.removeProperty(`--inset-${edge}`);
            }
        }
    };

    /** Shows the values: the box, the video, the ranges and the fields (except `typingIn`, the field being typed in). */
    const render = (typingIn = null) => {
        boxElement.style.left = `${(box.x / WIDTH) * 100}%`;
        boxElement.style.top = `${(box.y / HEIGHT) * 100}%`;
        boxElement.style.width = `${(box.width / WIDTH) * 100}%`;
        boxElement.style.height = `${(box.height / HEIGHT) * 100}%`;
        boxElement.style.transform = rotation ? `rotate(${rotation}deg)` : "";
        keepHandlesInView(boxElement, box, rotation);
        renderVideo();
        renderArea();
        renderGhost();
        for (const [name, value] of Object.entries(values())) {
            const field = fields[name];
            if (field && field !== typingIn && Number(field.value) !== value) {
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

    // Typing in a field (#464) updates the frame with every key, from the values as they were before (so that a value
    // that is only half typed doesn't push the others around for good); leaving the field (or Enter) takes the value.
    let typing = null; // {field, before}
    const snapshot = () => ({
        box: { ...box },
        rotation,
        crop: { ...crop },
        max: { ...max, crop: { ...max.crop } },
    });
    const restore = (state) => {
        box = { ...state.box };
        rotation = state.rotation;
        crop = { ...state.crop };
        Object.assign(max, state.max, { crop: { ...state.max.crop } });
    };

    const update = () => {
        typing = null;
        normalize();
        render();
    };

    /** A change with the mouse or a helper button: the sheet's form has unsaved changes. */
    const changed = () => {
        editor.dispatchEvent(new Event("change", { bubbles: true }));
    };
    new ResizeObserver(() => render(typing?.field)).observe(canvas);

    const takeVideoRatio = () => {
        if (video.videoWidth && video.videoHeight) {
            videoRatio = video.videoWidth / video.videoHeight;
            render(typing?.field);
        }
    };
    video?.addEventListener("loadedmetadata", takeVideoRatio);
    // (Its size may already be known, e.g. when the editor is set up again.)
    if (video && video.readyState >= 1) {
        takeVideoRatio();
    }

    /** Takes the value of a field. */
    const apply = (name, value) => {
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
    };

    for (const [name, field] of Object.entries(fields)) {
        field.addEventListener("input", () => {
            const value = Number(field.value);
            // (Empty while a number is half typed, like "-".)
            if (field.value === "" || !Number.isFinite(value)) {
                return;
            }
            if (typing?.field !== field) {
                typing = { field, before: snapshot() };
            }
            restore(typing.before);
            apply(name, value);
            normalize();
            render(field);
        });
        field.addEventListener("change", () => {
            if (typing?.field === field) {
                restore(typing.before);
            }
            apply(name, Number(field.value) || 0);
            update();
        });
        field.addEventListener("blur", () => {
            // (Typed and changed back: no change event, but the field shows the value as it is kept.)
            if (typing?.field === field) {
                update();
            }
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
        changed();
    });
    editor.querySelector("[data-placement-fill]")?.addEventListener("click", () => {
        box = { x: 0, y: 0, width: WIDTH, height: HEIGHT };
        random.x = false;
        random.y = false;
        random.size = false;
        update();
        changed();
    });

    // Dragging (#464): the box (move, with its ranges), a corner (resize, the opposite corner stays), the knob (rotate),
    // a crop bar (crop; the picture stays), an edge of a random crop's frame (its upper end), and the box of the upper
    // ends (move, its corner: the largest size, its knob: the largest rotation).
    let drag = null;
    /** Where the pointer is, in canvas pixels. */
    const pointer = (event, rect) => ({
        x: ((event.clientX - rect.left) / rect.width) * WIDTH,
        y: ((event.clientY - rect.top) / rect.height) * HEIGHT,
    });
    /** A point in the coordinates of a box rotated by `angle` (degrees) around `center`. */
    const toLocal = (point, center, angle) => {
        const radians = (angle * Math.PI) / 180;
        const dx = point.x - center.x;
        const dy = point.y - center.y;
        return {
            x: dx * Math.cos(radians) + dy * Math.sin(radians),
            y: -dx * Math.sin(radians) + dy * Math.cos(radians),
        };
    };
    const centerOf = (b) => ({ x: b.x + b.width / 2, y: b.y + b.height / 2 });
    const angleTo = (point, center) => degrees(Math.atan2(point.y - center.y, point.x - center.x));

    canvas.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) {
            return;
        }
        const handle = event.target.closest("[data-placement-handle]")?.dataset.placementHandle;
        const kind = handle || (event.target.closest("[data-placement-box]") ? "move" : null);
        if (!kind) {
            return;
        }
        event.preventDefault();
        // (A field that is being typed in takes its value first.)
        if (document.activeElement instanceof HTMLElement && editor.contains(document.activeElement)) {
            document.activeElement.blur();
        }
        const rect = canvas.getBoundingClientRect();
        const start = pointer(event, rect);
        const other = ghost();
        drag = {
            pointerId: event.pointerId,
            kind,
            rect,
            start,
            startX: event.clientX,
            startY: event.clientY,
            scale: WIDTH / rect.width,
            box: { ...box },
            rotation,
            crop: { ...crop },
            max: { ...max, crop: { ...max.crop } },
            picture: picture(),
            ghost: other,
            spanX: spanX(),
            spanY: spanY(),
            widest: widestWidth(),
            ratio: ratio(),
        };
        canvas.setPointerCapture(event.pointerId);
        canvas.dataset.dragging = kind;
        if (kind === "move" || kind.length <= 2) {
            boxElement.dataset.dragging = "true";
        }
    });

    canvas.addEventListener("pointermove", (event) => {
        if (!drag || event.pointerId !== drag.pointerId) {
            return;
        }
        const now = pointer(event, drag.rect);
        const dx = (event.clientX - drag.startX) * drag.scale;
        const dy = (event.clientY - drag.startY) * drag.scale;
        const { kind } = drag;
        if (kind === "move") {
            moveBox(dx, dy);
        } else if (kind === "rotate") {
            // The box turns as far as the pointer turns around its center (the knob may not sit right above the
            // center, #475).
            const turn = angleTo(now, centerOf(drag.box)) - angleTo(drag.start, centerOf(drag.box));
            rotation = wrapAngle(snapRotation(wrapAngle(drag.rotation + turn), event.shiftKey));
        } else if (kind.startsWith("crop-max-")) {
            cropMax(kind.slice(9), toLocal(now, centerOf(drag.box), drag.rotation));
        } else if (kind.startsWith("crop-")) {
            cropEdge(kind.slice(5), toLocal(now, centerOf(drag.box), drag.rotation));
        } else if (kind === "ghost-move") {
            if (random.x) max.x = drag.max.x + dx;
            if (random.y) max.y = drag.max.y + dy;
        } else if (kind === "ghost-size") {
            // Along the box's own directions; the height follows the box's ratio.
            const local = toLocal({ x: drag.start.x + dx, y: drag.start.y + dy }, drag.start, drag.ghost.rotation);
            const r = drag.box.width / drag.box.height;
            max.width = drag.ghost.width + (Math.abs(local.x) >= Math.abs(local.y * r) ? local.x : local.y * r);
        } else if (kind === "ghost-rotate") {
            const turn = angleTo(now, centerOf(drag.ghost)) - angleTo(drag.start, centerOf(drag.ghost));
            max.rotation = snapRotation(wrapAngle(drag.ghost.rotation + turn), event.shiftKey);
        } else {
            resizeBox(kind, dx, dy);
        }
        update();
    });

    /** The box moves; its X and Y ranges move along (it may reach past the canvas edges, #475: at least the smallest
     * box stays on the canvas, at both ends of the ranges). */
    const moveBox = (dx, dy) => {
        const { box: start } = drag;
        const x = snap(
            clamp(start.x + dx, MIN_WIDTH - start.width, WIDTH - MIN_WIDTH - drag.spanX),
            drag.widest + drag.spanX,
            WIDTH,
        );
        const y = snap(
            clamp(start.y + dy, MIN_HEIGHT - start.height, HEIGHT - MIN_HEIGHT - drag.spanY),
            heightFor(drag.widest) + drag.spanY,
            HEIGHT,
        );
        box = { ...box, x, y };
        max.x = Math.round(x) + drag.spanX;
        max.y = Math.round(y) + drag.spanY;
    };

    /** A crop edge follows the pointer (`local`: in the box's coordinates); the picture stays where it is on the screen,
     * and the box becomes the cropped picture. */
    const cropEdge = (edge, local) => {
        const { fullWidth, fullHeight, fullLeft, fullTop } = drag.picture;
        const start = drag.crop;
        const next = { ...start };
        // (The picture keeps the box's smallest size.)
        const roomX = Math.max(0, 100 - (MIN_WIDTH / fullWidth) * 100);
        const roomY = Math.max(0, 100 - (MIN_HEIGHT / fullHeight) * 100);
        if (edge === "left") {
            next.left = clamp(((local.x - fullLeft) / fullWidth) * 100, 0, Math.max(0, Math.min(MAX_CROP, roomX) - start.right));
        } else if (edge === "right") {
            next.right = clamp(
                ((fullLeft + fullWidth - local.x) / fullWidth) * 100,
                0,
                Math.max(0, Math.min(MAX_CROP, roomX) - start.left),
            );
        } else if (edge === "top") {
            next.top = clamp(((local.y - fullTop) / fullHeight) * 100, 0, Math.max(0, Math.min(MAX_CROP, roomY) - start.bottom));
        } else {
            next.bottom = clamp(
                ((fullTop + fullHeight - local.y) / fullHeight) * 100,
                0,
                Math.max(0, Math.min(MAX_CROP, roomY) - start.top),
            );
        }
        crop = next;
        const left = fullLeft + (fullWidth * next.left) / 100;
        const right = fullLeft + fullWidth * (1 - next.right / 100);
        const top = fullTop + (fullHeight * next.top) / 100;
        const bottom = fullTop + fullHeight * (1 - next.bottom / 100);
        // The cropped picture's center, back on the canvas.
        const radians = (drag.rotation * Math.PI) / 180;
        const middleX = (left + right) / 2;
        const middleY = (top + bottom) / 2;
        const center = centerOf(drag.box);
        const x = center.x + middleX * Math.cos(radians) - middleY * Math.sin(radians);
        const y = center.y + middleX * Math.sin(radians) + middleY * Math.cos(radians);
        const width = right - left;
        const height = bottom - top;
        box = { x: x - width / 2, y: y - height / 2, width, height };
    };

    /** An edge of a random crop's frame (the part of the video that its upper ends leave) follows the pointer. */
    const cropMax = (edge, local) => {
        const { fullWidth, fullHeight, fullLeft, fullTop } = drag.picture;
        if (edge === "left") {
            max.crop.left = ((local.x - fullLeft) / fullWidth) * 100;
        } else if (edge === "right") {
            max.crop.right = ((fullLeft + fullWidth - local.x) / fullWidth) * 100;
        } else if (edge === "top") {
            max.crop.top = ((local.y - fullTop) / fullHeight) * 100;
        } else {
            max.crop.bottom = ((fullTop + fullHeight - local.y) / fullHeight) * 100;
        }
    };

    /** A corner (`handle`: nw, ne, sw, se) is dragged: the box resizes, the opposite corner stays. */
    const resizeBox = (handle, dx, dy) => {
        const { box: start } = drag;
        const west = handle.includes("w");
        const north = handle.includes("n");
        if (!rotation) {
            // The fixed corner, and how far the dragged one may go: up to the canvas's size, past the canvas edges
            // (#475), but the smallest box of it stays on the canvas.
            const fixedX = west ? start.x + start.width : start.x;
            const fixedY = north ? start.y + start.height : start.y;
            const maxWidth = WIDTH;
            const maxHeight = HEIGHT;
            const minWidth = Math.max(MIN_WIDTH, west ? fixedX - (WIDTH - MIN_WIDTH) : MIN_WIDTH - fixedX);
            const minHeight = Math.max(MIN_HEIGHT, north ? fixedY - (HEIGHT - MIN_HEIGHT) : MIN_HEIGHT - fixedY);
            let width = clamp(start.width + (west ? -dx : dx), minWidth, maxWidth);
            let height = clamp(start.height + (north ? -dy : dy), minHeight, maxHeight);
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
            return;
        }
        // A rotated box: the pointer moves in the box's own directions, and the opposite corner stays where it is on
        // the screen (the box is then kept on the canvas).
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
    };

    const endDrag = (event) => {
        if (!drag || event.pointerId !== drag.pointerId) {
            return;
        }
        if (event.clientX !== drag.startX || event.clientY !== drag.startY) {
            changed();
        }
        drag = null;
        delete canvas.dataset.dragging;
        delete boxElement.dataset.dragging;
    };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);

    update();
}

export function initPlacementEditorContent(root) {
    for (const editor of root.querySelectorAll("[data-placement-editor]")) {
        initEditor(editor);
    }
}
