// Live preview of a broadcast message while editing it (templates/admin/partials/broadcast_editor.html):
// the message as it will be posted, "Formatted" (Markdown) or "Raw". The server renders it (constants and
// placeholders replaced); requests are debounced, and an outdated answer never replaces a newer one.

const DEBOUNCE_MS = 300;

function initBroadcastPreview(preview) {
    if (preview.dataset.previewReady) {
        return;
    }
    preview.dataset.previewReady = "";
    const form = preview.closest("form");
    const textarea = form?.querySelector("[data-broadcast-message]");
    const html = preview.querySelector("[data-preview-html]");
    const text = preview.querySelector("[data-preview-text]");
    const status = preview.querySelector("[data-preview-status]");
    if (!textarea || !html || !text) {
        return;
    }

    for (const radio of preview.querySelectorAll("[data-preview-mode]")) {
        radio.addEventListener("change", () => {
            const raw = radio.value === "raw" && radio.checked;
            preview.dataset.mode = raw ? "raw" : "formatted";
            text.hidden = !raw;
            html.hidden = raw;
        });
    }

    let timer = null;
    let controller = null;
    textarea.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
            controller?.abort();
            controller = new AbortController();
            preview.dataset.state = "loading";
            status.textContent = "Updating…";
            try {
                const response = await fetch(textarea.dataset.previewUrl, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ message: textarea.value }),
                    signal: controller.signal,
                });
                if (!response.ok) {
                    throw new Error(`HTTP ${response.status}`);
                }
                const data = await response.json();
                text.textContent = data.text;
                html.innerHTML = data.html; // Sanitized by the server.
                preview.dataset.state = "ready";
                status.textContent = "";
            } catch (error) {
                if (error.name === "AbortError") {
                    return;
                }
                preview.dataset.state = "unavailable";
                status.textContent = "Preview unavailable. It updates again when you keep typing.";
            }
        }, DEBOUNCE_MS);
    });
}

export function initBroadcastPreviewContent(root) {
    for (const preview of root.querySelectorAll("[data-broadcast-preview]")) {
        initBroadcastPreview(preview);
    }
}
