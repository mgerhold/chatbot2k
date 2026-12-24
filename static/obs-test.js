// OBS connection test (#360): connects to obs-websocket v5 on this PC, authenticates, reads a few facts and shows them.
//
// - The password comes from the URL fragment (`#obs=<password>`). A fragment is never sent to the server. The password
//   is only used to compute the authentication string, and it is never shown, logged or put into an error message
//   (OBS writes the browser source's console errors into its log file).
// - Read-only: `send()` refuses every request type that isn't in `READ_ONLY_REQUESTS`.
// - Nothing goes back to the server: the page's Content-Security-Policy only allows WebSockets to localhost.
//
// Optional fragment parameter: `port=<n>` (default 4455), e.g. `#obs=<password>&port=4456`.
//
// Running it in OBS:
// 1. OBS → Tools → WebSocket Server Settings: check "Enable WebSocket server", note the port (4455) and click
//    "Show Connect Info" to copy the server password.
// 2. In a scene that isn't on stream, add a Browser source (not "Local file") with the URL
//    `https://<bot>/static/obs-test.html#obs=<password>` (percent-encode `#`, `&`, `%` in the password), 1920×1080.
// 3. Read the result in the preview (or right-click → Interact to click "Run again"), then delete the source: its
//    URL contains the password.

"use strict";

const DEFAULT_PORT = 4455;
const HOSTS = ["localhost", "127.0.0.1"];
const RPC_VERSION = 1;
const TIMEOUT_MS = 8000;

const READ_ONLY_REQUESTS = new Set(["GetVersion", "GetSceneList", "GetCurrentProgramScene"]);

const OP = { Hello: 0, Identify: 1, Identified: 2, Event: 5, Request: 6, RequestResponse: 7 };

const CLOSE_CODES = {
    1000: "closed normally",
    1001: "OBS is shutting down",
    1006: "no connection: obs-websocket isn't running, uses another port, or the connection was blocked",
    4000: "unknown reason",
    4002: "message decode error",
    4003: "missing data field",
    4004: "invalid data field type",
    4005: "invalid data field value",
    4006: "unknown OpCode",
    4007: "not identified",
    4008: "already identified",
    4009: "authentication failed: the password is wrong",
    4010: "unsupported RPC version",
    4011: "session invalidated (kicked from the WebSocket server's session list)",
    4012: "unsupported feature",
};

const verdict = document.getElementById("verdict");
const facts = document.getElementById("facts");
const logArea = document.getElementById("log");

/** Reads the fragment's parameters. `+` stays a plus (unlike URLSearchParams), so passwords with `+` work. */
function fragmentParameters() {
    const result = new Map();
    for (const part of window.location.hash.replace(/^#/, "").split("&")) {
        if (part === "") {
            continue;
        }
        const index = part.indexOf("=");
        const name = index < 0 ? part : part.slice(0, index);
        const raw = index < 0 ? "" : part.slice(index + 1);
        let value = raw;
        try {
            value = decodeURIComponent(raw);
        } catch {
            // Not percent-encoded correctly: use it as typed.
        }
        result.set(name, value);
    }
    return result;
}

function setVerdict(text, state) {
    verdict.textContent = text;
    verdict.className = state;
}

function fact(label, value) {
    const row = document.createElement("tr");
    const header = document.createElement("th");
    header.textContent = label;
    const cell = document.createElement("td");
    if (value instanceof Node) {
        cell.append(value);
    } else {
        cell.textContent = String(value);
    }
    row.append(header, cell);
    row.dataset.fact = label;
    facts.append(row);
}

function log(line) {
    const time = new Date().toLocaleTimeString();
    logArea.textContent += `${time}  ${line}\n`;
}

function base64(buffer) {
    let binary = "";
    for (const byte of new Uint8Array(buffer)) {
        binary += String.fromCharCode(byte);
    }
    return btoa(binary);
}

async function sha256Base64(text) {
    return base64(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
}

/** obs-websocket v5: base64(sha256(base64(sha256(password + salt)) + challenge)). */
async function authenticationString(password, salt, challenge) {
    const secret = await sha256Base64(password + salt);
    return sha256Base64(secret + challenge);
}

function describeClose(code) {
    return `${code} (${CLOSE_CODES[code] || "see the obs-websocket close codes"})`;
}

/** What the browser source itself reports: secure context, Web Crypto, the loopback permission, window.obsstudio. */
async function environmentFacts() {
    fact("Page", `${window.location.protocol}//${window.location.host} (secure context: ${window.isSecureContext ? "yes" : "no"})`);
    fact("Web Crypto", window.crypto && window.crypto.subtle ? "available" : "not available");
    let loopback = "not supported by this browser";
    try {
        // Chromium's Local Network Access (WebSockets to localhost from a public site, Chromium 147+).
        const status = await navigator.permissions.query({ name: "loopback-network" });
        loopback = status.state;
    } catch {
        // Older Chromium doesn't know the permission.
    }
    fact("Loopback network permission", loopback);
    const studio = window.obsstudio;
    if (!studio) {
        fact("OBS browser source", "no (window.obsstudio is missing: this isn't an OBS browser source)");
        return;
    }
    const level = await new Promise((resolve) => {
        try {
            studio.getControlLevel((value) => resolve(value));
            setTimeout(() => resolve("no answer"), 1000);
        } catch {
            resolve("unknown");
        }
    });
    const levels = ["None", "Read access to OBS status", "Read access to user information", "Basic access", "Advanced access", "Full access"];
    const levelName = typeof level === "number" && levels[level] ? `${level}, ${levels[level]}` : String(level);
    fact("OBS browser source", `yes (obs-browser ${studio.pluginVersion || "?"}, page permissions: ${levelName})`);
}

/** Opens one connection and resolves when it closes, with what was read. */
function connect(host, port, password) {
    return new Promise((resolve) => {
        const result = { host, opened: false, hello: null, identified: false, responses: {}, closeCode: null, error: null };
        let socket;
        try {
            socket = new WebSocket(`ws://${host}:${port}`, "obswebsocket.json");
        } catch (error) {
            result.error = `could not open the connection (${error.name})`;
            resolve(result);
            return;
        }
        const pending = new Set();
        const timer = setTimeout(() => {
            result.error = "timed out";
            socket.close();
        }, TIMEOUT_MS);

        function send(requestType) {
            if (!READ_ONLY_REQUESTS.has(requestType)) {
                throw new Error(`Refused request ${requestType}: this page only reads.`);
            }
            pending.add(requestType);
            socket.send(JSON.stringify({ op: OP.Request, d: { requestType, requestId: requestType } }));
        }

        socket.addEventListener("open", () => {
            result.opened = true;
            log(`Connected to ws://${host}:${port}.`);
        });
        socket.addEventListener("message", async (event) => {
            let message;
            try {
                message = JSON.parse(event.data);
            } catch {
                result.error = "obs-websocket sent something that isn't JSON";
                socket.close();
                return;
            }
            if (message.op === OP.Hello) {
                result.hello = message.d;
                const identify = { rpcVersion: RPC_VERSION, eventSubscriptions: 0 };
                if (message.d.authentication) {
                    log("obs-websocket asks for a password.");
                    if (password === null) {
                        result.error = "obs-websocket needs a password, but the URL has no #obs=<password>";
                        socket.close();
                        return;
                    }
                    if (!(window.crypto && window.crypto.subtle)) {
                        result.error = "Web Crypto isn't available (the page isn't a secure context)";
                        socket.close();
                        return;
                    }
                    const { salt, challenge } = message.d.authentication;
                    identify.authentication = await authenticationString(password, salt, challenge);
                } else {
                    log("obs-websocket doesn't ask for a password (authentication is turned off).");
                }
                socket.send(JSON.stringify({ op: OP.Identify, d: identify }));
            } else if (message.op === OP.Identified) {
                result.identified = true;
                log(`Authenticated (RPC version ${message.d.negotiatedRpcVersion}).`);
                for (const requestType of READ_ONLY_REQUESTS) {
                    send(requestType);
                }
            } else if (message.op === OP.RequestResponse) {
                const { requestType, requestStatus, responseData } = message.d;
                pending.delete(requestType);
                result.responses[requestType] = requestStatus.result
                    ? { ok: true, data: responseData || {} }
                    : { ok: false, error: `${requestStatus.code}${requestStatus.comment ? `: ${requestStatus.comment}` : ""}` };
                if (pending.size === 0) {
                    log("Read everything; closing the connection.");
                    socket.close(1000);
                }
            }
        });
        socket.addEventListener("close", (event) => {
            clearTimeout(timer);
            result.closeCode = event.code;
            log(`Connection closed: ${describeClose(event.code)}.`);
            resolve(result);
        });
    });
}

function showResult(result, port) {
    const hello = result.hello;
    fact("Address", `ws://${result.host}:${port}`);
    if (hello) {
        fact("OBS version", hello.obsStudioVersion);
        fact("obs-websocket version", hello.obsWebSocketVersion);
        fact("Password required", hello.authentication ? "yes" : "no");
    }
    if (!result.identified) {
        return;
    }
    const version = result.responses.GetVersion;
    if (version && version.ok) {
        fact("Platform", `${version.data.platformDescription || version.data.platform} (RPC ${version.data.rpcVersion}, ${version.data.availableRequests.length} requests available)`);
    }
    const current = result.responses.GetCurrentProgramScene;
    const currentName = current && current.ok ? current.data.sceneName || current.data.currentProgramSceneName : null;
    if (current) {
        fact("Current scene", current.ok ? currentName : `failed (${current.error})`);
    }
    const scenes = result.responses.GetSceneList;
    if (scenes && scenes.ok) {
        // obs-websocket lists the scenes bottom first; OBS shows the highest index at the top.
        const ordered = [...scenes.data.scenes].sort((a, b) => b.sceneIndex - a.sceneIndex);
        const list = document.createElement("ol");
        for (const scene of ordered) {
            const item = document.createElement("li");
            item.textContent = scene.sceneName;
            if (scene.sceneName === currentName) {
                item.className = "current";
            }
            list.append(item);
        }
        fact(`Scenes (${ordered.length})`, list);
    } else if (scenes) {
        fact("Scenes", `failed (${scenes.error})`);
    }
}

async function run() {
    facts.replaceChildren();
    logArea.textContent = "";
    setVerdict("Testing…", "running");
    const parameters = fragmentParameters();
    const password = parameters.has("obs") ? parameters.get("obs") : null;
    const port = Number.parseInt(parameters.get("port") || "", 10) || DEFAULT_PORT;
    fact("Password in the URL fragment", password === null ? "no" : "yes");
    await environmentFacts();

    let result = null;
    for (const host of HOSTS) {
        result = await connect(host, port, password);
        if (result.opened) {
            break;
        }
        log(`No connection to ${host}.`);
    }
    showResult(result, port);
    if (result.identified && Object.values(result.responses).every((response) => response.ok)) {
        setVerdict("OK: connected, authenticated and read from OBS. Nothing was changed.", "ok");
    } else if (result.identified) {
        setVerdict("Partly: authenticated, but some reads failed (see below).", "failed");
    } else if (result.error) {
        setVerdict(`Failed: ${result.error}.`, "failed");
    } else {
        setVerdict(`Failed: ${describeClose(result.closeCode)}.`, "failed");
    }
}

document.getElementById("again").addEventListener("click", () => {
    run();
});
run();
