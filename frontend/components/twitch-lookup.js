// Twitch username lookup (markup: `twitch_user_field` in templates/components/forms.html).
//
// After a short pause in typing, the name is checked with the server. The status below the field says
// "Checking…", shows the user (avatar, name and ID), "User not found", or a network error with "Try again".
// Submit buttons with `data-requires-twitch-user` in the same form are only enabled while a user is found, and
// an answer for a name that was changed in the meantime is ignored.

const DEBOUNCE_MS = 400;
const ICONS = "/static/icons.svg";

function iconElement(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", `icon icon-sm${name === "spin" ? " animate-spin" : ""}`);
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `${ICONS}#${name}`);
    svg.append(use);
    return svg;
}

function textElement(text) {
    const span = document.createElement("span");
    span.textContent = text;
    return span;
}

function initTwitchLookup(field) {
    if (field.dataset.lookupReady) {
        return;
    }
    field.dataset.lookupReady = "";
    const input = field.querySelector("[data-twitch-lookup-input]");
    const status = field.querySelector("[data-twitch-lookup-status]");
    const hiddenId = field.querySelector("[data-twitch-lookup-id]");
    const form = field.closest("form");
    let timer = null;
    let controller = null;

    const setFound = (found) => {
        field.dataset.found = found ? "true" : "false";
        for (const button of form?.querySelectorAll("[data-requires-twitch-user]") ?? []) {
            button.disabled = !found;
        }
    };

    const show = (state, ...children) => {
        status.dataset.state = state;
        status.replaceChildren(...children);
        if (state === "not-found" || state === "error") {
            input.setAttribute("aria-invalid", "true");
        } else {
            input.removeAttribute("aria-invalid");
        }
    };

    const check = async () => {
        const name = input.value.trim().replace(/^@/, "");
        controller?.abort();
        if (hiddenId) {
            hiddenId.value = "";
        }
        setFound(false);
        if (name === "") {
            show("idle", textElement(status.dataset.help));
            return;
        }
        controller = new AbortController();
        show("checking", iconElement("spin"), textElement("Checking…"));
        try {
            const url = `${field.dataset.url}?${new URLSearchParams({ username: name })}`;
            const response = await fetch(url, { signal: controller.signal, headers: { Accept: "application/json" } });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
            const data = await response.json();
            if (!data.valid) {
                show("not-found", iconElement("alert"), textElement("User not found"));
                return;
            }
            const avatar = document.createElement("img");
            avatar.src = data.profile_image_url;
            avatar.alt = "";
            avatar.className = "twitch-lookup-avatar";
            show("found", avatar, textElement(`Found: ${data.display_name} · ID ${data.user_id}`));
            if (hiddenId) {
                hiddenId.value = data.user_id;
            }
            setFound(true);
        } catch (error) {
            if (error.name === "AbortError") {
                return;
            }
            const retry = document.createElement("button");
            retry.type = "button";
            retry.className = "link";
            retry.textContent = "Try again";
            retry.addEventListener("click", check);
            show("error", iconElement("alert"), textElement("Network error ·"), retry);
        }
    };

    input.addEventListener("input", () => {
        clearTimeout(timer);
        controller?.abort();
        setFound(false);
        timer = setTimeout(check, DEBOUNCE_MS);
    });
    if (status.dataset.state === "error") {
        // The server rejected this name (e.g. "already set up"): its message stays until the name is changed.
        setFound(false);
    } else if (input.value.trim() !== "") {
        // E.g. the server sent the form back because of another field: check the entered name again.
        check();
    } else {
        setFound(false);
    }
}

export function initTwitchLookupContent(root) {
    for (const field of root.querySelectorAll("[data-twitch-lookup]")) {
        initTwitchLookup(field);
    }
}
