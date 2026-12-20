// The moderators' TTS queue (templates/moderation/tts.html): reloads its content whenever the server says that the
// queue changed (server-sent events from `moderation_tts_events`). Whenever the connection opens (also after a dropped
// connection), it reloads once: changes between rendering the page and connecting would be missed otherwise.
const RECONNECT_DELAY_MS = 3000;

function reload(queue) {
    window.htmx.trigger(queue, "tts-queue-changed");
}

function connect(queue) {
    if (!queue.isConnected) {
        return;
    }
    const source = new EventSource(queue.dataset.eventsUrl);
    source.onopen = () => reload(queue);
    source.onmessage = () => reload(queue);
    source.onerror = () => {
        source.close();
        setTimeout(() => connect(queue), RECONNECT_DELAY_MS);
    };
}

export function initTtsQueues() {
    for (const queue of document.querySelectorAll("[data-tts-queue]")) {
        if (queue.dataset.ttsQueueReady || !queue.dataset.eventsUrl || !("EventSource" in window)) {
            continue;
        }
        queue.dataset.ttsQueueReady = "";
        connect(queue);
    }
}
