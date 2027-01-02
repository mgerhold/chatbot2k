# Chatbot2k

Chatbot2k is a multi-platform chatbot application with an integrated web dashboard for managing commands, clips, and bot settings. It connects to Discord and Twitch simultaneously, providing a unified interface for chat moderation and interaction.

## Features

### Core Functionality
🔌 **Multi-Platform Support** – Connects to Discord and Twitch simultaneously  
🗣️ **Command System** – Static responses, parameterized commands, and custom script commands  
📖 **Dictionary** – Auto-responds with definitions when keywords/acronyms are mentioned  
📹 **Soundboard** – Trigger audio/video clips via commands  
⌨️ **Custom Scripting Language** – A statically typed language for commands, channel point rewards and Twitch events, written as code or built from blocks  
🌐 **Web Dashboard** – Manage bot features and settings through a web interface  
🔐 **OAuth Authentication** – Secure login with Twitch OAuth for the broadcaster and viewers  
🔔 **Live Notifications** – Discord notifications when streams go live

### Web Dashboard

The broadcaster's admin menu groups its sections, most used first: **Live**, **Automation**, **Chat & Viewers**,
**Discord** and **Setup**. One group is open at a time (the group of the current page); the overview lists its section
tiles under the same headings.

- **General Settings** – Configure basic application settings
- **Commands Management** – View all available commands
- **Scripts** – All scripts and what starts them (chat commands, Twitch events, channel point rewards), filtered by
  trigger, each with an on/off switch and a Run button. Each script has an editor with the tabs Blocks and Code, a live
  check, its settings and a Test section (see [The Script Editor](#the-script-editor))
- **Soundboard** – Upload, play, and delete audio/video clips
- **Live Notifications** – Configure Twitch channels for stream-live notifications
- **Discord Channels** – Names for the Discord channels that scripts post to with `discord.send`, and whether
  `@everyone`/`@here` and role mentions may ping there (see [Chat and Discord](#chat-and-discord))
- **Event Log** – The channel's latest Twitch events, filtered by kind and updated live (see
  [Event Log](#event-log))
- **Roles** – Who may use what: each role's rule (an expression such as
  `users.is_subscriber(user) and users.chat_messages(user) >= 200`, checked while typing), its hand-picked members,
  where it is used, and "Check a user" with the values the rule used. Only trusted roles (no engagement counters) can
  hold permissions; a role in use keeps its key and can't be deleted
- **Moderation** – A moderator area at `/moderation/` (see [Moderator Area](#moderator-area))
- **Overlay** – Embedded media player for OBS/streaming software (see [Overlay and Audio Mixer](#overlay-and-audio-mixer))
- **Alerts** – Alerts for follows, subs, cheers, raids and other Twitch events, made without code, previewed with test
  events and published as scripts (see [Alerts](#alerts))

### Command Types
- **Static Commands** – Simple text responses (e.g., `!discord` → "Join my Discord: discord.gg/...")
- **Parameterized Commands** – Response templates with placeholders (e.g., `!hello @user`)
- **Script Commands** – Custom logic using the built-in [scripting language](#scripting-language)
- **Soundboard Commands** – Trigger media clips on stream (Twitch) or post them to the channel as a file (Discord; clips exceeding the server's upload limit are posted as a link). Managed exclusively via web UI

## Development

The project is written in **Python 3.13+** and uses [Astral's uv](https://docs.astral.sh/uv/) as the package manager.

### Setup

The tools (uv and Node.js 20 or newer) come with the Nix dev shell: with [direnv](https://direnv.net/), run
`direnv allow` once and the shell loads whenever you enter the directory. Without direnv, use `nix develop`. Without
Nix, install uv and Node.js 20+ yourself.

Install dependencies:

```bash
uv sync
npm ci
```

The web interface's CSS and JavaScript are built from `frontend/` into `static/` (the built files are committed).
After changing templates or files in `frontend/`, rebuild them, or keep a watcher running:

```bash
npm run build
npm run dev
```

Run the bot locally with hot-reloading:

```bash
uv run uvicorn chatbot2k.main:app --host 0.0.0.0 --port 8080 --reload
```

### Logging In with Discord (Optional)

Viewers log in to the web interface with Twitch. To let them log in with Discord, too (to see and delete their data on
the privacy page, and to connect their Discord and Twitch accounts on the connected accounts page), set up OAuth2 for
the bot's Discord application in the [Discord Developer Portal](https://discord.com/developers/applications): under
**OAuth2**, add the redirect URL (`https://<your domain>/auth/discord/callback`), then set `DISCORD_CLIENT_ID`,
`DISCORD_CLIENT_SECRET` and `DISCORD_REDIRECT_URI` (see `.env.example`). Without them, the Discord login isn't offered.
Only the `identify` scope is used, and Discord's tokens are revoked right after the login.

### Connecting the Twitch Channel (Optional)

Channel point rewards need the broadcaster's authorization for the bot's own Twitch app (`TWITCH_CLIENT_ID`): Twitch
only lets the app that created a reward fulfill or refund its redemptions. In the
[Twitch developer console](https://dev.twitch.tv/console/apps), add `https://<your domain>/admin/twitch-channel/callback`
as an OAuth redirect URL of that app, and set `TWITCH_CHANNEL_CONNECTION_REDIRECT_URI` to the same URL (see
`.env.example`). The broadcaster then connects the channel in the admin area under **Twitch Channel**. The
`channel:read:redemptions` and `channel:manage:redemptions` scopes are requested, and these optional ones:

- `moderation:read`, which lets the bot check who moderates the channel (see [Moderator Area](#moderator-area)) and ask
  Twitch's AutoMod about viewers' texts;
- `moderator:read:blocked_terms`, which lets it import the channel's blocked terms (see
  [Channel Point Rewards](#channel-point-rewards));
- `moderator:read:followers` (follows), `channel:read:subscriptions` (subs, resubs and gift subs), `bits:read` (cheers)
  and `channel:read:hype_train` (hype trains), which let the bot receive these Twitch events of the channel with
  EventSub, along with stream online/offline and incoming raids, which need no scope. The bot subscribes only to the
  events whose scope was granted. The events are recorded in the [Event Log](#event-log), and
  [event scripts](#twitch-events) react to them;
- `channel:manage:raids`, which isn't used yet: it's asked for now, so the broadcaster won't have to reconnect again
  when scripts can start raids.

The bot checks the authorization every hour and refreshes the token when needed. If Twitch no longer accepts it, or
one of the first two scopes is missing (e.g. after an update that needs another one), the admin area asks the
broadcaster to connect again. Without an optional scope (e.g. connected before it was added), everything else keeps
working, and the **Twitch Channel** page says what reconnecting would add.

### Event Log

Every Twitch event of the channel that the bot receives (see above: follows, subs, resubs, gift subs, cheers, raids,
hype trains, stream online/offline) is recorded once (by its Twitch message ID), with the viewer, the amounts (tier,
months, gift subs, bits, raiders, hype train level), the viewer's text and Twitch's payload. Anonymous gifts and cheers,
hype trains and online/offline are recorded without a viewer; the hype train contributors aren't stored. The
broadcaster's **Event Log** page (`/admin/event-log`) lists the latest 50 events, filtered by kind, and updates live.
It also shows what the [event scripts](#twitch-events) did with each event: "Scripts ran", "A script failed"
or "Skipped (late)", and per script its `log` lines, or its error with the line.

Events are deleted after 30 days. Viewers see, export and delete theirs on the privacy page, like their redemptions.
Anonymous daily statistics (per day (UTC) and kind: the number of events, bits, gift subs and raiders; no names or IDs)
are counted when an event is recorded and kept for good, for statistics and recaps.

### Moderator Area

Members of the **Moderators** role (and the broadcaster) find **Moderation** in the account menu. Each page and action
needs a named permission (`moderation.dashboard`, `redemptions.view`, `clips.review`, `tts.control`, `lanes.control`,
`quotes.review`, `soundboard.toggle_web`, `sessions.reset`), which the Moderators role holds by default; the broadcaster
holds all of them, also when logged in with the Discord account linked to their Twitch account. The Moderators role has
the channel's Twitch moderators, the Discord server's administrators and the members of the Discord moderator role, so
the area is open to them whether they log in with Twitch, with a Discord account linked to their Twitch account, or with
Discord alone. The bot asks Twitch with the channel connection (`moderation:read`) and keeps the answer for about a
minute, so a moderator who loses the role loses access within that time. Until the broadcaster has granted
`moderation:read`, a Twitch moderator only gets in when logging in with Twitch. The moderator area has:

- **Dashboard** (`/moderation/`): the soundboard and TTS switches, the session resets for entrance sounds and automatic
  shoutouts, the clips to review and the texts waiting for a moderator, the latest redemptions (live), and **Who did what**:
  what moderators and the broadcaster did there and with the moderator chat commands (`!soundboard`, `!tts`), with
  their names. It's kept for 30 days.
- **Pending Clips** (`/moderation/pending-clips`): the same review as the broadcaster's page; the viewer is notified.
- **TTS Queue** (`/moderation/tts`, see [Channel Point Rewards](#channel-point-rewards)).
- **Lanes** (`/moderation/lanes`, see [Lanes and Run Modes](#lanes-and-run-modes)).

The broadcaster has the same TTS Queue and Lanes pages in the admin workspace (`/admin/tts`, `/admin/lanes`), so the
admin menu doesn't switch to the moderator area. Everything else under `/admin` stays with the broadcaster.

### Overlay and Audio Mixer

The overlay is one browser source in OBS (1920×1080). Its URL contains a secret key: copy it from the **Stage** page
of the admin area (broadcaster only), which also explains the OBS setup and can generate a new key (the old URL stops
working). The key is kept out of the bot's logs. The overlay shows elements from scripts (alerts made from templates,
see [Overlay and Sound](#overlay-and-sound), and the alerts of the [Alerts](#alerts) page) with PixiJS, and plays soundboard clips (also the clips of raid event
actions), entrance sounds, TTS and the scripts' sounds. On the Stage page you can add **layers**: each can be shown,
hidden, reordered, muted and given a volume, and each kind of sound can be put on a layer (a hidden layer hides its
elements and mutes its sounds). The page shows whether an overlay is connected and what it renders with, a small live
preview, and a form to try the templates.

The **Assets** page (broadcaster only) keeps the files the overlay shows and plays: images (PNG, JPG, WebP, up to
10 MB), GIFs (10 MB), videos (WebM, also with transparency, 100 MB), sounds (MP3, WAV, OGG, FLAC, AAC, M4A, 25 MB)
and fonts (TTF, OTF, WOFF2, 5 MB, for the texts of templates). Each asset has a fixed ID (e.g. `as_3f9a2c`, shown in
its sheet): alerts, templates and scripts refer to it by that ID, e.g. `sound.play("as_chime")`, so renaming an
asset breaks nothing. The code editor offers assets by name and inserts their IDs, shows the name when you point at an
ID, and offers to replace a name by its ID; the block editor shows a dropdown of the assets' names. Viewers still type
names (a command's `Asset` argument, `parse<Asset>`). Upload, preview, rename, describe and delete them there;
uploading under an existing name replaces that asset's file after a confirmation (the old file is gone for good; the
ID stays). Deleting one (🗑 in the list, or in its sheet) asks first and lists the alerts and variants that use it:
confirming removes its images, GIFs, videos and sounds from those alerts' drafts and published versions (what started
after them keeps its start time; a text in that font gets the default font), and scripts and templates that use it
are named as a warning. When an asset is missing, the overlay skips it (an alert shows without its GIF, `sound.play` plays
nothing), and the script run gets a warning (in test runs and in the Event Log). The bot used to come with three
assets (`sparkle`, `chime` and `pop`, with the IDs `as_sparkle`, `as_chime` and `as_pop`); an update copies them into
the Assets page once, where they are ordinary assets from then on. The files are stored next to the soundboard clips (`static/soundboard/stage-assets/`). Soundboard clips
are separate.

The overlay mixes the sound itself, so add it to OBS once and mix in the admin area. The **Audio Mixer** page
(broadcaster only) has a strip per layer (input gain, an effect chain, fader up to +6 dB, mute, solo, a level meter, an
icon and a **Test** button) and the **Master** strip. A fresh install only has the master. Each strip's effect chain
starts with a limiter; **Add effect** adds an EQ, compressor, echo, reverb, pan (with auto-pan),
telephone/radio/megaphone, robot voice, distortion, bitcrusher or another limiter (any of them as often as you like, on
the master too). Drag an effect by its grip to reorder it; every effect is bypassed until you switch it on. The limiter,
compressor and bitcrusher need the overlay on https or localhost (AudioWorklet), like the meters.

**Ducking** (lowering e.g. the music while TTS speaks): give the TTS layer a **send** into a group (**Add send**; up to
8 per layer, each with a level, on/off, and before or after the fader), add a compressor to the music layer and switch
its **Side-chain** on, then set the group's **Out** to that compressor. The compressor then reacts to the group's level
instead of its own sound (threshold, ratio, attack, hold, release), and the group isn't heard. Choices that would make a
loop are grayed out. The kinds of sounds arrive on
the layers they are routed to (**Sources** on the mixer page, or "Sounds on layers" on the Stage page):

| Kind | Plays |
|---|---|
| Soundboard | soundboard clips, from chat commands, raid event actions and scripts (`sound.clip`) |
| Entrance sounds | entrance sounds |
| TTS | texts read out by `tts.say` |
| Overlay | sounds of scripts (`sound.play`) |

A kind without a route goes straight into the master. Videos in elements play on the element's layer. Videos of
soundboard clips and entrance sounds show on the layer their kind is routed to (without a route, above every layer),
so they hide and move with it. They fill the screen unless you place them: the edit sheet of a video clip (Soundboard
and Entrance Sounds pages) shows the video where it lands on the overlay (its player plays it there), with a box to
drag, resize, rotate and crop with the mouse (or with numbers), and a preview on the overlay (with a frame, and with
sound through the clip's layer strip; pressed again, it plays once more alongside). Each of X, Y, the size, the
rotation and the crop can be **random** within a range, drawn anew on every play; the editor shows the area the video
can land in and the upper ends of the ranges, which can be dragged too. On the Soundboard page, the second play button of a clip plays it **on stream** (also while the
soundboard is switched off, and without cooldowns). A layer's fader
and mute are its volume and mute on the Stage page, and a hidden layer is muted unless you switch its mute off while
it's hidden. For more control, add **groups** with the **+** on the desk (next to the master; the dialog can route
layers to the new group right away); the **pen** next to a group's name renames or deletes it. A layer feeds a group
or the master, and a group always feeds the master. The arrow next to a layer's name shows the layer on the Stage page.
Double-click or Ctrl+click (⌘+click on a Mac) a fader or a gain knob to set it back to 0 dB. A sound's volume is clip × layer strip × group strip × master (only soundboard clips have a volume of their
own, set on the **Soundboard** page). Changes are saved and apply right away, also to sounds that are playing. The
overlay uses the Web Audio API. In a normal browser (not OBS), it can only play sound after you have clicked the page
once.

### Alerts

The **Alerts** page (Live group, broadcaster only) makes overlay alerts without code. An alert reacts to one kind of
Twitch event (follow, sub, resub, gifted subs, cheer, raid, hype train, stream online or offline) and has **variants**:
each one has its own look, sounds, TTS, duration and chat message, and **conditions** on the event's fields (e.g.
bits ≥ 100, tier = 3, is anonymous), combined with AND. The variants are checked from top to bottom and the first one
that matches plays; the last one, "Otherwise", has no conditions. A variant can also play no alert. Several alerts
for the same kind of event all play, one after the other (the list warns about it). **Duplicate** copies an alert,
also to another kind of event.

The editor shows the selected variant's scene on a 1920×1080 canvas with a timeline, and next to it the alert's
**structure**: the alert, its variants, and per variant its elements (front to back, groups with their children) and
its sounds and TTS. Rows collapse (the browser remembers which), are dragged to reorder them, add with **+** and
delete with 🗑 (after asking, and saying what depends on it). Below the structure, the selected row's settings:

- **Elements:** texts with placeholders such as `{user}` and `{bits}` (fonts from the Assets page, a text can shrink to
  fit its box), boxes, images, GIFs and videos, nested in groups. Drag them on the canvas, or use the arrow keys.
- **Variants:** the name, the conditions, the duration, the chat message and the anchor.
- **Timing:** every element, sound and TTS starts at a time or after another item ends (or, for an element, has
  entered), with an offset, e.g. "the TTS starts 0.3 s before the sound ends". GIFs and videos play forever or a
  number of times: then they have their own lifetime (their entrance and exit play inside it), or keep their last
  frame until the outro.
- **Motion:** an enter and an exit motion per element or group (preset, start, duration, easing), and tweens of
  position, scale, rotation and opacity (with yoyo). Drag the bars on the timeline to move them in time. The timeline
  shows the whole time each element shows (striped per play for a GIF or video that plays a number of times), links
  each item to the one it starts after, and says what decides the hold; dragging an element's, a sound's or a TTS's
  bar changes its start rule (its time, or its offset after the item it follows).
- **Sound and TTS:** sounds with a volume on the variant's layer, and TTS of a text with placeholders (e.g. the
  viewer's message, only if there is one).
- **Duration:** a fixed hold, or "until the last timed item ends, but at least N seconds", between the intro and the
  outro.
- **Settings** (select the alert): the lane and run mode (alerts queue in the lane `alerts` by default), the layer,
  the name anonymous viewers get, and the generated code.

Every change is saved as a draft with its history (**Undo**, **Redo**, **Discard changes**); the live alert keeps
playing the published version until you **Publish**. Publishing generates an ordinary event script and a template per
variant. The script prepares the TTS first (the next alert in the lane is prepared while the current one plays),
computes when each item starts and ends, and plays the whole alert as one scene. The script is listed on the Scripts
page with an **Alert** badge and opens read-only there (the editor shows the generated code, too), and the alert's
switch turns it off and on. **Convert to script** turns an alert into a normal script for good: you can then edit its
code, but not with the alert editor any more.

**Trying it out:**

- **Preview:** the canvas plays the draft's script for a fake event (a test event whose fields you can change), with
  its sounds through the Audio Mixer as on stream; scrubbing the playhead is silent. Selecting a variant fills in test
  values that make it play. Nothing shows on stream or goes to the chat, and the seed of random effects can be rerolled.
- **Test on stream:** plays the draft (or the published version) for the test event for real, like a real event: on
  the overlay with its sounds and TTS, and it sends its chat message to the chat and its Discord message to Discord.
  Stored values don't change, and the Event Log doesn't list it.

### Development Tools

Run linting, formatting, and type-checking:

```bash
uv run fix
```

Run tests with coverage:

```bash
uv run test
```

Check code quality without making changes:

```bash
uv run check
```

The end-to-end tests in `src/e2e/` drive the web interface in a real browser (Chromium via Playwright), at a phone
and a desktop width, and check every page with axe-core. They need `npm ci` (for axe-core) and, once, the browser:

```bash
uv run playwright install chromium
uv run pytest src/e2e
```

Add `--headed --slowmo 300` to watch them, or `--tracing retain-on-failure` to get a trace of failed tests in
`test-results/` (open it with `uv run playwright show-trace <trace.zip>`).

To see how the scripting engine copes with many concurrent scripts (event loop lag), run the benchmark in
[`tools/script-bench/`](tools/script-bench/README.md):

```bash
uv run python tools/script-bench/bench.py
```

### Database Migrations

The project uses Alembic for database migrations:

```bash
# Create a new migration
uv run alembic revision -m "description"

# Apply migrations
uv run alembic upgrade head

# Rollback one migration
uv run alembic downgrade -1
```

---

## Scripting Language

The bot has its own scripting language for commands, channel point rewards and reactions to Twitch events: statically
typed, with a syntax in the style of C and Rust. Scripts are checked when they are saved, so most mistakes (a typo in a
name, a missing case, a forgotten decision of a reward) are found before the script ever runs. The broadcaster adds,
edits, tests and deletes scripts on the admin page **Scripts**, as code or as blocks (see
[The Script Editor](#the-script-editor)). Adding scripts from chat with `!command add-script` is switched off.

The examples below are complete scripts unless they say otherwise. What starts a script (its triggers), who may run it
and how its runs wait for each other are **settings** in the editor, not part of the code; each example names its
settings in its first comment.

### A Short Tour

**A chat command with typed arguments.** The parameters of `main` are the command's arguments:

<!-- script: command -->
```
// Settings: chat command !give; who may run it: Moderators.

store points: per User Int = 0;

function main(target: User, amount: Int(1..=100)) {
    let total = store.add(points[target], amount);
    chat.reply("{target} now has {total} points (+{amount}).");
}
```

`!give @cozy__wolf 25` runs the script. The bot parses the arguments before the run: `target` must be a user, `amount`
a whole number from 1 to 100. Otherwise the script doesn't run, and the bot answers with what went wrong and the usage
line generated from `main`: `Usage: !give <target: user> <amount: 1..=100>`. `points` is a per-user store: one value
per user, kept in the database. `"{target}"` puts a value into a text (here the user's display name).

**A reward that reads the viewer's text out.** A reward script's `main` returns the redemption's decision:

<!-- script: reward -->
```
// Settings: channel point reward "TTS".

function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    let language = text.language(redemption.input);
    let says = match language {
        Language::De => "sagt",
        Language::En => "says",
    };
    match tts.say("{redemption.user} {says}: {redemption.input}", language) {
        TtsResult::Played => Decision::Fulfill,
        TtsResult::Blocked | TtsResult::Uncertain => Decision::Refund("That text isn't allowed."),
        other => Decision::Refund("Sorry, that did not work ({other})."),
    }
}
```

`tts.say` returns a `TtsResult`, an enum. Enum values are always written with their enum's name and `::`. The `match`
is the last expression of `main`, so its value is the returned `Decision`; the checker makes sure that every path ends
with one. The bot fulfills or refunds when `main` returns; if the run fails before that, the redemption is refunded.

**An event script with several triggers.**

<!-- script: follow, cheer, resub_message -->
```
// Settings: Twitch events follow, cheer and resub_message; run mode Queue, lane "alerts".

const TTS_MIN_BITS: Int = 100;

function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(event) => alert("Thanks for the follow, {event.user}!"),
        Trigger::Cheer(event) => {
            let who = event.user?.name ?? "An anonymous cheerer";
            alert("{who} cheered {event.bits} bits!");
            if event.bits >= TTS_MIN_BITS and not event.message.is_empty() {
                let _ = tts.say("{who} says: {event.message}");
            }
        }
        Trigger::ResubMessage(event) => alert(
            "{event.user} resubscribed for {event.months} {if event.months == 1 { "month" } else { "months" }}!"
        ),
    }
}

function alert(message: String) {
    let card = overlay.show("alert", message, Animation::Pop);
    sound.play("as_chime");
    overlay.wait(card);   // the template's duration; the card leaves when the run ends
}
```

`Trigger` has exactly one variant per trigger kind of the script, and the `match` must cover all of them: turning on
the `raid` event in the settings makes the script fail to save until it handles `Trigger::Raid(event)`. Anonymous
cheers have no user, so `event.user` is a `User?` (an optional user) there: `?.` reads a field only if there is a
value, and `??` gives a default. `let _ = …` drops the `TtsResult` on purpose; results that report whether an effect
worked can't be dropped silently.

**A chat game that waits for answers.**

<!-- script: command -->
```
// Settings: chat command !trivia; who may run it: Moderators.

record Question { text: String, answer: String }

store trivia_wins: per User Int = 0;

const QUESTIONS: List<Question> = [
    Question { text: "Who wrote SICP? (one last name)", answer: "abelson" },
    Question { text: "Which language has a borrow checker?", answer: "rust" },
];

function main() {
    let question = random.choice(QUESTIONS) ?? QUESTIONS[0];
    chat.send("Trivia: {question.text} You have 30 seconds!");
    if let message = chat.wait(question.answer, 30s) {
        let wins = store.add(trivia_wins[message.user], 1);
        chat.send("{message.user} got it! Wins so far: {wins}");
    } else {
        chat.send("Nobody knew it. The answer was: {question.answer}");
    }
}
```

`chat.wait` returns the first matching chat message, or `none` after 30 seconds; `if let` continues with the message
if there is one. Waiting costs nothing: other scripts and the bot keep running meanwhile.

**Scripts that work together.** A raid alert shows a banner, plays fireworks when it has landed, and starts the
shoutout script:

<!-- script: raid -->
```
// Settings: Twitch event raid; run mode Queue, lane "alerts".

signal banner_landed;

function main(trigger: Trigger) {
    let Trigger::Raid(event) = trigger;
    spawn fireworks_when_landed();
    let banner = overlay.show(
        "banner", "{event.user} is raiding with {event.viewers} viewers!", Animation::SlideIn(Side::Left)
    );
    time.wait(800ms);
    signal.send(banner_landed);
    spawn scripts.shoutout(event.user);
    overlay.wait(banner, 4s);
    overlay.hide(banner, Animation::SlideOut(Side::Right));
}

function fireworks_when_landed() {
    if signal.wait(banner_landed, 5s) {
        sound.play("as_4b7e1d" /* fireworks */);
    }
}
```

<!-- script: command, called -->
```
// Script "shoutout". Settings: chat command !so, called by scripts; who may run it: Moderators.

function main(target: User) {
    if target.platform != Platform::Twitch {
        chat.send("Shoutouts only work for Twitch users.");
        return;
    }
    chat.send("Go check out {target} at https://twitch.tv/{target.login}!");
}
```

`spawn` starts a call as an independent run and goes on at once. `scripts.shoutout(...)` is allowed because the
shoutout script has the setting **Called by scripts**; its arguments are checked against its `main`. The called run
checks the shoutout script's own permission setting against the user who started the run (here a Twitch event, which
counts as allowed).

### Scripts and Triggers

A script is a name, its code and its settings. The **triggers** decide what starts it:

| Trigger | Set in | `Trigger` variant | Payload |
|---|---|---|---|
| Chat command (e.g. `!counter`) | the command editor | `Trigger::Command(call)` | `CommandCall` |
| Channel point reward | the reward editor | `Trigger::Reward(redemption)` | `Redemption` |
| Twitch event (follow, sub, cheer, raid, ...) | the event script editor | `Trigger::Follow(event)`, ... | `FollowEvent`, ... |
| Called by scripts | a checkbox in the command and event script editors | `Trigger::Called(call)` | `ScriptCall` |

A script without triggers is a **library** (see [Libraries](#libraries)). A reward script can't have other triggers,
since its `main` returns a `Decision` and no other `main` does. The Scripts page lists all scripts, filtered by trigger
kind (the rewards alone are also at `/admin/reward-scripts`).

**`main`** is where a script starts. Its first parameter is optional: if its type is `Trigger`, `main` gets the trigger
that started the run, with its data. The further parameters are the arguments of the chat command; a script whose
`main` has them can only have chat command triggers and *Called by scripts*. The forms are:

```
function main() { … }                                 // doesn't need the trigger
function main(target: User, amount: Int) { … }        // a chat command with arguments
function main(trigger: Trigger) { … }                 // match on the trigger
function main(trigger: Trigger) ~> Decision { … }     // a reward script
```

The payloads are records (read-only):

| Record | Fields |
|---|---|
| `CommandCall` | `name` (the command without `!`, lowercase), `user` (who sent it), `text` (the whole message), `arguments` (the text after the command), `time` |
| `Redemption` | `user`, `reward` (the title), `cost`, `input` (the viewer's text, cleaned as the reward's settings say; `""` without input), `input_raw` (as entered), `time` |
| `ScriptCall` | `script` (the calling script's name), `caller` (`User?`: who started the calling run) |

**Users.** `User` is a person on Twitch or on Discord, with the fields `key` (platform and user ID, e.g.
`"twitch:123456"`), `platform` (`Platform::Twitch` or `Platform::Discord`), `id`, `login` and `name` (the display
name). Two users are the same if their keys are, so a renamed user stays the same user; the same person on Twitch and
on Discord is two users. `user.is_broadcaster()` and `user.has_role(Role::Moderators)` ask about the broadcaster and the
roles of the **Roles** page (`Role` has one variant per role key). The bot checks the role when it is asked (that may
take a moment); if Twitch or Discord can't tell, the run fails, so a missing answer is never taken for a "no".

**Which built-ins a script may call** depends on its triggers: a built-in may only be used if **every** trigger of the
script allows it, and this is checked when the script is saved (also through the libraries it uses):

- `chat.reply` answers a chat command, so only scripts whose triggers are all chat commands may use it (not with
  *Called by scripts*; use `chat.send` there);
- `text.review` (ask a moderator) is only for reward scripts, in their own functions;
- everything else, `tts.say` and `discord.send` included, is allowed for every trigger. For chat commands, the
  permission setting decides who may use them: e.g. a `!say` that reads texts out should be limited to the Moderators.

**Who may run a script** is the setting **Who may run it** in the editor: everyone (no restriction, the default), one
of the roles of the **Roles** page (and the broadcaster), or only the broadcaster. It applies when the script is run from
chat with its chat command (Twitch or Discord; on Discord, only the account linked to the broadcaster's Twitch account is
the broadcaster), and when another script calls it: then it is checked against the user who started the run, and a
call for a user who may not run the script is rejected. Reward and event scripts ignore it.

**The public Commands page** (`/?section=scripts`) lists the scripts with a chat command, each one only to those who
may run it: everyone sees the commands without a restriction, also without logging in; a command limited to a role only
logged-in members of the role, and broadcaster-only commands only the broadcaster. The same holds for the other commands
on the page. Commands limited to a role or to the broadcaster carry a badge (the role's name or "Broadcaster"). The
code is shown only if the script's **Show the code publicly** setting is on (usually on for commands everyone may run).
Reward and event scripts never appear there.

**⚠️ Note**: Soundboard clips cannot be added/removed via chat commands – they must be managed by the broadcaster through
the web dashboard.

#### Command Arguments

The bot splits the message after the command name at spaces (`"…"` keeps spaces together, `\` escapes), then reads
each word by its parameter's type **before the run**. If anything doesn't fit, the script doesn't run, and the bot
replies with the problem and the usage line, e.g. `'abc' is not a whole number (amount). Usage: !give <target: user>
<amount: 1..=100>`.

| Type | Accepts |
|---|---|
| `String` | one word |
| `Int`, `Float` | a number (`Float` also with `.`) |
| `Int(1..=100)`, `Int(0..<10)`, `Float(…)` | a number within the range (only in `main`) |
| `Bool` | `true`/`false`, `yes`/`no`, `on`/`off` |
| `Duration` | `500ms`, `30s`, `5m`, `1h`, combinations like `1m30s`, or a number of seconds; more than 0 |
| `User` | a login or display name, with or without `@`; on Discord also a mention |
| `Clip`, `Asset`, `Template`, `Layer` | the name of a soundboard clip (approved), a Stage asset (the script gets its ID), an overlay template or a layer that exists |
| an enum without data (e.g. `Language`, or one of the script's) | a variant's name, in any case (`de`, `De`) |
| `T?` (only at the end) | the word, or nothing (`none`) |
| `List<T>` (only last) | all remaining words, also none: `function main(words: List<String>)`, then `words.join(" ")` |

A `User` argument is looked up on the platform the command came from: from Twitch, among the Twitch users the bot has
seen in the channel first, then on Twitch (so `!so` works for streamers who never chatted here); from Discord, among the
Discord users the bot knows. Too many words are an error too, unless the last parameter is a `List`.

#### Channel Point Rewards

Reward scripts run when a viewer redeems a channel point reward. The broadcaster creates them under **Scripts** (filter
"Rewards"; after connecting the channel under **Twitch Channel**): each one is a reward on Twitch plus its script. The
editor has the reward's settings (title, cost, color, description, whether viewers enter a text, cooldown and limits per
stream and viewer, the checks of the viewer's text). The bot creates the reward hidden and keeps it up to date when it
is saved. Changes made in the Twitch dashboard are shown there; visibility and pausing are taken over, other changes can
be taken over or overwritten. Twitch doesn't let the bot set reward images, so upload them in the Twitch dashboard. A
reward script's stores belong to it alone. Receiving redemptions needs the EventSub webhook (production only), like the
live notifications.

The value `main` returns decides the redemption: `Decision::Fulfill`, or `Decision::Refund(reason)`, which is announced
in chat with its reason (translation `REWARD_REDEMPTION_REFUNDED`). A run that fails or is cancelled before `main`
returns is refunded. Redemptions the bot missed (e.g. while it was offline) are refunded after 10 minutes. The Scripts
page lists recent redemptions, which are kept for 30 days; the list (also on the moderators' dashboard) updates live.

Work that should go on after the decision (e.g. a long animation) is spawned; the spawned run keeps going after `main`
has returned, and its errors don't change the decision:

<!-- script: reward -->
```
// Settings: channel point reward "Confetti".

function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    if not stream.live() {
        return Decision::Refund("The stream is offline.");
    }
    spawn celebrate(redemption.user);
    Decision::Fulfill
}

function celebrate(user: User) {
    let card = overlay.show("big-text", "{user} redeemed the confetti!");
    sound.play("as_9c2f5a" /* confetti */);
    overlay.wait(card, 10s);
}
```

New rewards start with a script that reads the viewer's text out after their name, and the description "Your text is
read out by a computer voice.": reading the viewer's name first makes clear who wrote the text and that a computer voice
reads it (the license of the TTS model asks for that).

**Text moderation.** Before the script runs, the viewer's text is checked as the reward's settings say: too long texts
are refunded, links and noise are removed, and the text is checked against the terms on the admin page **Text
Moderation**. A text with a blocked term is refunded (the viewer isn't told which term). A text that *may* contain one
waits for a moderator: the bot asks in chat (translation `REWARD_REDEMPTION_HELD`, which mentions the broadcaster and
links the TTS queue page `/moderation/tts`, open to the channel's moderators). Allowed, the script runs; refused, or
without a decision within 10 minutes, the redemption is refunded. Texts are compared normalized, so creative spellings
are found too: leetspeak (`sh1t`), stretched letters (`fuuuck`), spelled out (`f u c k`, `f.u.c.k`) and similar sounds
(`phuck`) block; a word split in two (`fu ck`), hidden letters (`f*ck`), one vowel more or less (`biatch`) and words
between the words of a term make the text uncertain. Each term matches as a whole word (with common English and German
endings) or anywhere in a word, and either blocks, always asks a moderator, or is always allowed (for harmless words
that are similar to a blocked term). The page imports lists of offensive words in 14 languages
([LDNOOBW](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words), CC BY 4.0) and lets you
try a text. `tts.say` checks every text itself, too, whatever the reward's settings are.

The channel's own moderation on Twitch counts as well. A text the bot's terms allow, but that Twitch's AutoMod would
hold (with the channel's AutoMod settings), waits for a moderator too (needs `moderation:read`; not asked for test runs
and the "try a text" box). AutoMod can only be asked a few times a minute: when that limit is reached or Twitch doesn't
answer within 5 seconds, only the bot's terms apply, and the log says so. The **Text Moderation** page imports the
channel's blocked terms from Twitch (needs `moderator:read:blocked_terms`) as blocking terms, marked "Twitch" (a `*` at
the start or end matches anywhere in a word; terms with a `*` inside are skipped). Importing again adds the new ones and
removes the ones that are gone on Twitch; terms that were on the list already keep their settings.

A script that builds its own text can check it, and ask a moderator when the check isn't sure:

<!-- script: reward -->
```
// Settings: channel point reward "Question of the day", viewers enter a text.

function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    let question = "Today's question: {redemption.input}";
    let allowed = match text.check(question) {
        CheckResult::Allowed => true,
        CheckResult::Blocked => false,
        CheckResult::Uncertain => text.review(question) == ReviewResult::Allowed,
    };
    if allowed {
        chat.send(question);
        Decision::Fulfill
    } else {
        Decision::Refund("That question isn't allowed.")
    }
}
```

**Moderator controls.** Moderators (and the broadcaster) can stop TTS in the chat:

- `!tts off` stops the text being read out, and the texts waiting to be read out get `TtsResult::Skipped`. Redemptions
  of TTS rewards that wait for a moderator are refunded. The TTS rewards are paused on Twitch, so viewers can't redeem
  them meanwhile; a redemption that still comes in is refunded. A **TTS reward** is a reward whose script can call
  `tts.say` (also through the libraries it uses). Other scripts that call `tts.say` aren't paused, but get
  `TtsResult::Skipped` while TTS is off.
- `!tts on` turns TTS on again and resumes the rewards the bot paused. Rewards you paused yourself stay paused.

The **Scripts** page (filter "Rewards") has the same switch. TTS stays off after the bot restarts.

**TTS queue.** The page `/moderation/tts` (for moderators, see [Moderator Area](#moderator-area); the broadcaster's is
`/admin/tts`) shows live what is read out, what waits, the texts that wait for a moderator's decision, and what was read
out recently. Moderators can skip the text being read out or remove a waiting one: its `tts.say` returns
`TtsResult::Skipped`, and the script decides (the script of new rewards refunds). The buttons act on exactly the text
they belong to, so the stream delay doesn't matter: if the text has ended meanwhile, nothing is skipped. That's also why
there is no chat command for skipping. The page has the TTS switch as well.

#### Twitch Events

Event scripts run when something happens on the channel. The broadcaster adds them under **Scripts** (filter "Twitch
events", or **New from template**): a name, the events it reacts to, and the code. Every event the bot receives is
recorded in the [Event Log](#event-log), and every script with a trigger for its kind runs, independently of the
others. The Event Log shows what each script did: its `log` lines and its error with the line. An event that Twitch
sent more than 30 seconds ago (e.g. delivered again after the bot was offline) doesn't run scripts ("Skipped (late)"),
since an alert for something that happened minutes ago would only confuse the stream; the Event Log can replay it.

Each event kind has its own record with exactly its fields; `time` is when Twitch sent the event:

| Event (variant) | Fields |
|---|---|
| `follow` (`Trigger::Follow`) | `user` |
| `subscribe` (`Trigger::Subscribe`) | `user`, `tier` (1–3, Prime is 1), `is_gift` (a gift sends one per viewer who got one) |
| `resub_message` (`Trigger::ResubMessage`) | `user`, `tier`, `message` (without links, noise and cheermotes), `message_raw`, `months` (in total), `streak_months` (`Int?`: none if not shared), `duration_months` (paid for at once) |
| `gift_subs` (`Trigger::GiftSubs`) | `user` (`User?`: none if anonymous), `tier`, `gift_count`, `cumulative_gift_count` (`Int?`) |
| `cheer` (`Trigger::Cheer`) | `user` (`User?`), `bits`, `message`, `message_raw` |
| `raid` (`Trigger::Raid`) | `user` (the raiding broadcaster), `viewers` |
| `hype_train_begin`, `hype_train_progress` | `level`, `points`, `progress`, `goal`, `train_type` (`HypeTrainType::Regular`, `GoldenKappa`, `Treasure`), `is_shared_train`, `started_at`, `expires_at`; at the begin also `all_time_high_level`, `all_time_high_points` |
| `hype_train_end` | `level`, `points`, `train_type`, `is_shared_train`, `started_at`, `ended_at`, `cooldown_ends_at` |
| `stream_online` | `stream_type` (`StreamType::Live`, `Playlist`, `WatchParty`, `Premiere`, `Rerun`), `started_at` |
| `stream_offline` | – |

Every event record also has `time`. The viewers' texts of resubs and cheers are checked by `tts.say` like a reward's
text: a text that contains or may contain a blocked term isn't read out (`TtsResult::Blocked` or `Uncertain`); event
scripts can't ask a moderator. An event script with a `stream_offline` trigger can say goodbye on Discord (with a
channel named `announcements` on the **Discord Channels** page):

<!-- script: stream_offline -->
```
// Settings: Twitch event stream_offline.

function main() {
    match discord.send("announcements", "The stream is over. Thanks for watching, see you next time!") {
        DiscordResult::Sent => {}
        other => log("Not posted: {other}"),
    }
}
```

#### Called Scripts

**Called scripts.** A script with the setting **Called by scripts** can be run by other scripts as
`scripts.<name>(arguments)`, where the arguments are those of its `main` (checked when saving). The call starts a
separate run of the script, in its own lane with its run mode, as if it had been triggered; its `main` gets
`Trigger::Called(call)` if it takes the trigger. The caller waits until the run has ended and gets a `RunResult`:
`RunResult::Finished`, `RunResult::Failed(error)`, `RunResult::Dropped(reason)` (its lane dropped it) or
`RunResult::Rejected(reason)` (the user who started the run may not run it, or an argument is out of its range).
Scripts don't return values: shared code that computes values belongs in a library. `spawn scripts.<name>(…)` doesn't
wait. `scripts.call(name)` calls a script by a computed name (for scripts whose `main` has no arguments). Saving a script
that would break a caller (another signature, or *Called by scripts* turned off) is refused, with the list of callers.

```
match scripts.shoutout(target) {
    RunResult::Finished => {}
    other => log("The shoutout didn't run: {other:?}"),
}
```

#### Libraries

A **library** is a script without triggers: it has no `main`, and other scripts import what it marks with `export`
(functions, records, enums, constants, stores and signals). Library code runs inside the run that calls it, with its
limits and effects, and reads and writes the library's stores, so a library store is how scripts share data:

<!-- library: event_history -->
```
// Library "event_history".

export enum Kind { Follow, Gift, Cheer, Raid }

export record Entry {
    user: String,
    kind: Kind,
    amount: Int,
    time: Timestamp,
}

export store entries: List<Entry> = [];

const MAX_ENTRIES: Int = 10;

export function add(user: String, kind: Kind, amount: Int) {
    store.push(entries, Entry { user, kind, amount, time: time.now() }, MAX_ENTRIES);
}

export function describe(entry: Entry) ~> String {
    match entry.kind {
        Kind::Follow => "{entry.user} followed",
        Kind::Gift => "{entry.user} gifted {entry.amount} subs",
        Kind::Cheer => "{entry.user} cheered {entry.amount} bits",
        Kind::Raid => "{entry.user} raided with {entry.amount} viewers",
    }
}
```

<!-- script: follow, gift_subs, cheer, raid -->
```
// Settings: Twitch events follow, gift_subs, cheer and raid.

import event_history as history;

function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(event) => history.add(event.user.name, history.Kind::Follow, 0),
        Trigger::GiftSubs(event) => history.add(event.user?.name ?? "Anonymous", history.Kind::Gift, event.gift_count),
        Trigger::Cheer(event) => history.add(event.user?.name ?? "Anonymous", history.Kind::Cheer, event.bits),
        Trigger::Raid(event) => history.add(event.user.name, history.Kind::Raid, event.viewers),
    }
}
```

<!-- script: command -->
```
// Settings: chat command !last.

import event_history;

function main() {
    let line = event_history.entries.last()?.describe() ?? "Nothing happened yet.";
    chat.reply(line);
}
```

Imported items are used with the library's name or alias and `.` (`history.add`, `history.Kind::Follow`). A function
of a library can also be called like a method on the library's types: `entry.describe()` is
`event_history.describe(entry)`. Everything without `export` is private, and an exported item may not mention a
private type. Imports aren't passed on (a script that needs two libraries imports both), and import cycles are an
error. Saving a library checks every script that uses it again; if one would break, saving is refused, with the
scripts and their errors. The Scripts page has no editor for libraries yet ([#662](https://github.com/mgerhold/chatbot2k/issues/662)).

### Lanes and Run Modes

Each script has a **run mode**, set in its editor (the section **Lane**). It decides how the script's runs wait for each
other, whatever started them (chat command, reward, Twitch event, another script):

- **Parallel** (the default): every run starts at once. Parallel runs are in no lane, so the editor hides the lane
  field.
- **Queue**: a run waits in the script's **lane** until the runs before it in that lane have finished, first come, first
  served. Scripts with the same lane wait for each other: e.g. all alerts in the lane `alerts` play one after another,
  while a confetti effect without a lane starts at once.
- **Drop if busy**: a run is dropped while something runs or waits in the script's lane.

Queue and Drop if busy need a lane: with them, the editor shows the lane field as required.

A lane exists as long as a script names it (lowercase letters, digits, `-` and `_`). By default, at most **20 runs**
wait in a lane, each for at most **5 minutes**; further or older runs are dropped. The broadcaster changes these limits
per lane on the **Lanes** page (in the menu's Live group, next to TTS Queue), where moderators and the broadcaster also
see what runs and waits in each lane, and **clear** a lane: its waiting runs are dropped and its running run is
cancelled. Every dropped run is logged and listed there: a dropped reward is refunded ("It's busy right now, try again
later." or "A moderator cleared the waiting runs."), a dropped event script shows why in the Event Log, a dropped chat
command doesn't answer, and a dropped called script gives its caller `RunResult::Dropped`. Spawned functions run in no
lane; a spawned script (`spawn scripts.x(…)`) runs in its own lane. Test runs don't wait in lanes. The TTS queue is
separate: a run that reads a text out waits for it there, inside its lane. `lane.busy(name)` tells a script whether a
lane is busy; a run sees itself, so a script's own lane is always busy while it runs.

### The Script Editor

Each script has an editor page (from its card on the Scripts page). The code is on the left; the settings, the test and
a short help are on the side.

- **Blocks | Code.** On large screens, the script can also be built from blocks. The blocks are another view of the
  code: each change of the blocks updates the code, and the code is what is saved and tested. Code without a block of
  its own shows as a "code" block and stays as written. The toolbox only offers the built-ins that the script's
  triggers allow. The shapes of the connectors show the types; hover over a block for its description. A "when triggered" block handles each trigger of
  the script, and a match block can add its missing cases.
- **Live check.** While typing, the code is checked; its problems (with line and column, and often a suggested fix)
  are shown below the code. A script with problems can't be saved.
- **Format** (Shift+Alt+F) lays the code out in the standard way. Saving never changes the code.
- **Trigger**: the chat command (set when adding; it can't be changed: add a new command and delete the old one), the
  Twitch events, or the reward's settings.
- **Permission**: **Who may run it** (see [Scripts and Triggers](#scripts-and-triggers)), **May control OBS** (for the
  planned OBS functions) and **Called by scripts**. A script added from the command or reward editor gets a **script
  name** there (lowercase letters, digits and `_`; empty: made from the command or the title), by which other scripts
  call it; event scripts are named by their name field. The name can't be changed later, since the script's stores
  belong to it.
- **Lane**: the run mode and the lane (see [Lanes and Run Modes](#lanes-and-run-modes)).
- **Test**: runs the code in the editor, saved or not, for a fake trigger. Choose one of the script's triggers and fill
  in its data: for a chat command the sender (name, platform and roles: the permission setting and `has_role` go by
  them) and the arguments, which are parsed like in chat; for a called script the calling script and who started the
  run; for a reward the viewer, their text and what a moderator would decide if one is asked; for an event its fields.
  **Preview** (the default) only lists what would happen: chat and Discord messages, texts read out (synthesized, so
  you can listen to them), overlay elements and sounds, `log` lines, warnings, spawned runs, changes of stored values,
  the reward's decision and errors with their line; waits return at once, and `chat.wait` gets `none`. **On stream**
  does it for real (chat, Discord, TTS, overlay). Either way, stored values stay as they are, nothing is added to the
  Event Log, and nothing happens on Twitch. Only one test runs at a time, since synthesizing competes with the texts read
  out on stream.
- **Run** (in the editor's header and on the script's card) runs the **saved** script for real, as if the trigger had
  happened, after a confirmation: choose the trigger and fill in its data. Chat messages are sent, texts are read out,
  the overlay plays and stored values change; you are `run.caller()`. A reward's decision does nothing, since there is
  no real redemption. The run shows in the Event Log.

Each script has an on/off switch on its card: a switched-off script's triggers don't fire (a reward is paused on
Twitch) and other scripts can't call it; its test still works.

**Updates of the language.** The source code of a script is what counts. When an update of the bot changes the
language, every script is checked again at startup (stored values stay). A script that doesn't compile anymore is
**disabled**: its triggers don't fire (a disabled reward is refunded), other scripts can't call it, and the Scripts page
and its editor show it with the error. Saving it with code that compiles enables it again.

**Scripts from the old language.** The language was redesigned from the ground up; an update converted the scripts
written in the old language automatically. A converted script shows "Converted: review it" on its card and, in its
editor, the points to check (e.g. "`/` divides decimal numbers here, as before: check whether whole numbers were
meant."). Saving the script removes the note.

### Language Reference

#### Basics

- **Comments**: `// to the end of the line` and `/* block */`; block comments nest.
- **Statements** end with `;`. Blocks are in `{ }`. Keywords are lowercase: `and break const continue else enum export
  false for function if import in let match mutable none not or record return spawn true while`.
- **Names**: types and enum variants are `UpperCamelCase` (`Entry`, `TtsResult::Played`), constants
  `SCREAMING_SNAKE_CASE` (`MAX_ENTRIES`), everything else `snake_case` (variables, functions, stores, script names).
  A wrong form is an error that suggests the right one. A name starting with `_` may stay unused. The names of the
  built-in namespaces (`chat`, `text`, `time`, `users`, ...) can't be used as names (record fields may use them).
- **Numbers**: `Int` (`42`, `1_000_000`) and `Float` (`3.14`; both sides of `.` need digits). They don't mix:
  `n * 1.5` needs `as<Float>(n) * 1.5`. `/` on `Int`s rounds down (`7 / 2 == 3`); dividing by zero fails the run.
- **Durations**: a whole number with a unit: `500ms`, `5s`, `2m`, `1h`; combine them with `+` (`1m + 30s`).
- **Texts**: `"…"` with escapes (`\n`, `\t`, `\"`, `\\`, `\u{1F600}`) and **interpolation**: `"Hi {user}!"` puts
  the value of any expression into the text, also `"{count} {if count == 1 { "sub" } else { "subs" }}"`; `{{` and `}}`
  are braces. `{x:?}` writes any value in its debug form (lists, records, options). `'…'` is a raw text without escapes
  and interpolation, e.g. for regular expressions.
- **Operators**, from loosest to tightest: `or`; `and`; `==` `!=` `<` `<=` `>` `>=` (not chained); ranges `..<` `..=`;
  `??`; `+` `-`; `*` `/` `%`; prefix `-` and `not`; calls, `.`, `?.` and indexing `[]`. `not` binds tightly:
  `not a == b` is `(not a) == b`, so write `a != b`. `+` also joins texts and lists. There are no implicit
  conversions.

#### Types

| Type | Values |
|---|---|
| `Int`, `Float`, `Bool`, `String` | whole numbers (arbitrary size), decimals, `true`/`false`, texts |
| `Duration`, `Timestamp` | `5s`; a point in time from `time.now()` or a payload (`t + 5m`, `t2 - t1`) |
| `List<T>` | `[1, 2, 3]`, `[]` |
| `Map<K, V>` | `["a": 1, "b": 2]`, `[:]`; keys are `String`, `Int` or a data-less enum; insertion-ordered |
| `T?` (`Option<T>`) | a value or `none` |
| `Range` | `0..<10`, `1..=5`; a range whose end is below its start is empty: count down with `(1..=5).rev()` |
| `User` | a person on Twitch or Discord |
| `Asset`, `Clip`, `Template`, `Layer` | Stage assets by their IDs (`"as_chime"`; as text, an asset gives its name), and names of soundboard clips, overlay templates and layers: a text literal, checked when saving |
| `Element`, `Signal` | an overlay element from `overlay.show`; a declared signal |

Lists, maps and records are values: changing a copy never changes the original. Equality (`==`) works on every type; a
`User` compares by its key. Ordering (`<`, sorting) works on numbers, texts, durations and timestamps. `as<T>(x)`
converts where it can't fail (`Int` to `Float`, `Float` to `Int` truncating, `Bool` to `Int`, text-like values to
`String`); `parse<T>(text)` reads a text and gives `none` if it doesn't fit (`parse<Int>("42")`, also `Float`, `Bool`,
`Duration`, the name types and data-less enums).

#### Variables, Functions and Control Flow

```
let name = "Alice";                       // immutable; the type is inferred
let mutable count = 0;                    // may be assigned
count += 1;
let limit: Int? = none;                   // with a type
let label = if count == 1 { "time" } else { "times" };   // if and match are expressions

for i in 0..<3 { log("{i}"); }
for key, value in ["a": 1] { log("{key}={value}"); }
while count < 10 { count *= 2; }

function greet(user: User, note: String?) ~> String {
    "Hi {user}{note ?? ""}"                // the last expression without ; is the value
}
```

- Functions are declared with `function`, the return type after `~>`; without it, a function returns nothing. Trailing
  parameters of a `T?` type may be left out (`greet(user)`). `return` leaves a function early. A parameter is immutable
  unless declared `mutable`; the caller's value never changes.
- Top-level items (functions, records, enums, `const`, `store`, `signal`, `import`) may come in any order; there is no
  code outside functions. Constants are computed when the script is saved.
- A name may be declared again (shadowing): `let count = parse<Int>(count) ?? 1;`.
- `if` without `else` is a statement. Loops use `break` and `continue`. Only calls (and `if`, `match`, blocks) can be
  statements: `1 + 2;` is an error.
- **Unused names are errors**: a variable, parameter or private function that is never used, and a `let mutable` that
  is never changed. Results that report whether an effect worked (`TtsResult`, `ReviewResult`, `DiscordResult`,
  `RunResult`, and a `Decision` returned by a helper) can't be dropped silently: use them, or write `let _ = …`.
- Values have **methods**: `name.length()`, `xs.map(|x| x * 2)`. A script's own function whose first parameter fits
  can be called the same way: `entry.describe()` is `describe(entry)`. `|x| …` (a lambda) only exists as an argument
  of built-ins, and must not wait or have effects.

#### Records, Enums and Options

```
record Entry { user: String, amount: Int }

enum Mood {
    Happy,
    Sad(reason: String),
}

let e = Entry { user: "cozy__wolf", amount: 1 };
let bigger = Entry { amount: e.amount + 5, ..e };   // a changed copy; fields can't be assigned
let m = Mood::Sad("Rain");
let line = match m {
    Mood::Happy => "yay",
    Mood::Sad(reason) => "sad: {reason}",
};
```

- A record literal names its type and lists every field (`Entry { user }` is short for `Entry { user: user }`).
  Built-in records (`User`, the payloads) can be read, but not built, so a script can't fake a user or an event.
- Enum values are always qualified: `Mood::Happy`, `Decision::Refund("Offline")`, `Animation::SlideIn(Side::Left)`.
- A `match` must cover every case; a final `_` or name catches the rest. Patterns are `_`, names, literals (`Int`,
  `String`, `Bool`), `Int` ranges (`1..=5`), variants with nested patterns (`Mood::Sad(reason)`) and alternatives
  (`A | B`). An arm that can never match is an error.
- `let Trigger::Reward(redemption) = trigger;` works when there is only that one case.
- **Options**: a `T` is wrapped automatically where a `T?` is expected (`let x: Int? = 5;`); `none` is the empty one.
  `x ?? default`, `x?.field`, `x?.method()`, `if let value = x { … } else { … }`, `match` with `Option::Some(v)` and
  `Option::None`, and the methods `is_some()`, `is_none()`, `unwrap_or(d)`, `map(f)` and `unwrap()` (which fails the
  run on `none`). After `if x != none`, `x` is still optional: use `if let`.

#### Stores

```
store count: Int = 0;                       // one value
store last_run: Map<String, Timestamp> = [:];
store points: per User Int = 0;             // one value per user
```

Stores keep their values in the database. Their type is always written, and their initial value is computed when the
script is saved; a store keeps its value when the script is saved again, unless its type changed. Every run sees the
current value, and every assignment is saved at once (`count += 1;`, `last_run[name] = time.now();`,
`points[user] += 10;`). A per-user store is indexed with a `User`; an unknown user has the initial value. Viewers see,
export and delete their per-user values on the privacy page.

Many runs may change a store at the same time. An assignment is atomic when its right side doesn't wait and has no
effects; an assignment whose right side waits (or has effects) and reads the same store is an error that points to the
`store.*` helpers, which are always atomic: `store.add(points[user], 5)`, `store.push(entries, entry, 10)`,
`store.update(stats, |s| Stats { wins: s.wins + 1, ..s })`, `store.reset(count)` and `store.top(points, 3)` (the
highest per-user values). Test runs read the real values and change a private copy.

#### Signals and spawn

`spawn f(x);` starts a call (an own or a library function, a built-in or `scripts.<name>`) as an independent run and
goes on at once. Spawned runs have their own limits and keep running when the spawning run ends; their errors are only
logged. A run may spawn at most 20 times, and spawned runs may spawn again up to 4 generations.

A `signal` declared at the top level wakes runs that wait for it: `signal.send(s)` wakes every run waiting right now
(a signal nobody waits for is lost), `signal.wait(s, 5s)` returns `false` after the timeout. Two scripts share a signal
through a library. Start the waiting run (e.g. with `spawn`) before the other one sends.

### Built-in Functions

The built-ins that use the world outside the script are in namespaces (`chat.send`); `log`, `as<T>` and `parse<T>` are
free. **Waits** means that the run waits for the result; waiting doesn't count against the script's time limit, and
other runs go on meanwhile.

#### Chat and Discord

<!-- catalogue: chat discord -->
| Function | |
|---|---|
| `chat.send(text)` | Sends a chat message right away, to the chat the run belongs to (the command's, otherwise Twitch). A run tree may send at most 5 messages with `chat.send`, `chat.reply` and `discord.send` together; more fail the run. |
| `chat.reply(text)` | Answers the chat message that started the run, in its chat (as a reply where the platform supports it). Counts against the same limit of 5 messages as `chat.send`. Only in chat command and chat pattern scripts. |
| `chat.wait(pattern, timeout, from)` ~> `ChatMessage?` (waits) | Waits for the first matching chat message after the call, or `none` after the timeout (at most 10 minutes). Plain patterns match whole words, case-insensitive; a pattern starting with `!` matches the first word, an empty pattern every message. `from`: only that user's messages. Test previews get `none` at once. Example: `let answer = chat.wait("yes", 30s);` |
| `chat.collect(pattern, timeout, from)` ~> `List<ChatMessage>` (waits) | Collects the matching chat messages until the timeout (at most 10 minutes), one per user (their first), in the order they arrived. Patterns as for `chat.wait`. Test previews get `[]` at once. |
| `chat.wait_regex(pattern, timeout, from)` ~> `ChatMessage?` (waits) | Like `chat.wait`, with a regular expression that may match anywhere in the message (case-insensitive). |
| `chat.collect_regex(pattern, timeout, from)` ~> `List<ChatMessage>` (waits) | Like `chat.collect`, with a regular expression that may match anywhere in the message (case-insensitive). |
| `discord.send(channel, text)` ~> `DiscordResult` | Posts to a Discord channel right away. `channel` is a name configured on the Discord Channels page. Texts longer than 2,000 characters are cut; mentions only notify if the channel allows pings. Shares the limit of 5 messages with `chat.send`. Test previews don't post and return `Sent` for a configured channel. Example: `discord.send("announcements", "We are live!");` |
<!-- /catalogue -->

A `ChatMessage` has `user`, `text` and `time`. Patterns have at most 200 characters, and at most 50 runs wait for chat
at once. Messages still go through the normal command handling, and the bot's own messages never match. The limit of
**5 messages** counts per run tree (a run with the runs it calls and spawns).

`discord.send` takes a channel **name** that the broadcaster configures in the admin area under **Discord Channels**
(e.g. `"announcements"`), so scripts never contain Discord channel IDs. Names are lowercase letters, digits, `-` and
`_`; the script's name is compared in lowercase. `DiscordResult::Failed` means not posted: Discord isn't connected, the
bot can't see the channel or isn't allowed to post there, or the text is empty. Texts longer than Discord's limit of
2,000 characters are cut (ending with `…`). Mentions are posted as text, but don't notify anyone, unless the channel
has **Allow @everyone/@here and role pings** checked on the **Discord Channels** page (off by default): then
`@everyone`, `@here` and role mentions notify, e.g. for "the stream is live". Mentions of users never do. Test runs in
preview don't post anything: they show "Would post to Discord #name" with the text, and `discord.send` returns
`DiscordResult::Sent` for a configured channel. The bot needs the **View Channel** and **Send Messages** permissions in
the channel. The **Discord Channels** page offers the text channels where it has both; while Discord isn't reachable,
the channel's ID is entered instead (in Discord with developer mode on: right-click the channel, **Copy Channel ID**).

#### TTS and Text Checks

<!-- catalogue: tts text -->
| Function | |
|---|---|
| `tts.say(text, language)` ~> `TtsResult` (waits) | Reads the text out on the overlay and waits until it has been played. Without `language`, it is detected. A text that contains or may contain a blocked term isn't read out (`Blocked`, `Uncertain`); `Skipped` if a moderator skipped it or TTS is off, `Rejected` if it is empty, too long or too many texts wait. Not in daemon scripts. |
| `tts.prepare(text, language)` ~> `Speech` (waits) | Synthesizes the text now, without reading it out, and returns it with its length, to be played as part of a scene (`overlay.speech`). The text is moderated like in `tts.say`: a text that contains or may contain a blocked term, an empty or too long one, and any text while TTS is off gives a speech that isn't `ready` and lasts `0s`. Texts are cached for a while, so preparing the same text again is quick. Not in daemon scripts. Example: `let speech = tts.prepare("{user} says: {event.message}");` |
| `text.check(text)` ~> `CheckResult` | Checks the text against the terms of the Text Moderation page: `Allowed`, `Blocked` or `Uncertain`. |
| `text.clean(text)` ~> `String` | The text without links and noise (long runs of digits or symbols). |
| `text.language(text)` ~> `Language` | Guesses the text's language: `Language::En` or `Language::De`, the languages TTS reads. |
| `text.review(text)` ~> `ReviewResult` (waits) | Asks a moderator in chat to allow the text and waits for the decision: `Allowed`, `Refused`, `Timeout` (after 10 minutes) or `Withdrawn` (TTS was turned off meanwhile). An allowed text then passes the moderation of this run (e.g. in `tts.say`). Only in reward scripts. Only in the script's own functions, not in libraries. |
<!-- /catalogue -->

#### Overlay and Sound

Scripts show **elements** on the overlay, made from **templates**, and play sounds. Without a connected overlay, these
functions work, but nothing shows or plays. The built-in templates are `alert` (a card at the top with the `sparkle`
asset, `as_sparkle`), `banner` (along the bottom edge), `toast` (top right) and `big-text` (in the middle); the Stage page shows them
with their durations and lets you try them. An asset a template uses that doesn't exist (any more) is left out, and the
run gets a warning. Names of templates, layers and clips and the IDs of assets are checked when the script is saved.

<!-- catalogue: overlay sound -->
| Function | |
|---|---|
| `overlay.show(template, text, animation, layer)` ~> `Element` | Shows an element made from a template and returns its handle right away. `text` replaces `{text}` in the template. Without `animation` it enters with the template's; without `layer` it shows on the layer the Overlay sounds use (or above every layer). The element leaves when the run ends, unless it is persistent. A missing template shows nothing and adds a warning. Example: `let card = overlay.show("alert", "Thanks for the follow!");` |
| `overlay.show_texts(template, texts, animation, layer)` ~> `Element` | Like `overlay.show`, but fills the template's text slots by name. A slot without a text stays empty; a name the template has no slot for adds a warning. Example: `overlay.show_texts("alert", ["title": "Raid!", "name": raider.name]);` |
| `overlay.hide(element, animation)` ~> `Bool` | Lets the element leave (with its template's exit animation, or `animation`, a `SlideOut` or a preset); `false` if it doesn't show (any more). |
| `overlay.wait(element, duration)` ~> `Bool` (waits) | Waits until the element has entered and shown for its template's duration (or `duration`, at most 60 seconds); `false` at once if it doesn't show. Test previews don't wait. |
| `overlay.persist(element)` ~> `Bool` | Keeps the element after the run, also when the bot restarts, until a script hides it or it is removed on the Stage page; `false` if it doesn't show. |
| `overlay.connected()` ~> `Bool` | Whether an overlay is connected (the Stage page's preview doesn't count). |
| `overlay.node(id, start, end)` ~> `SceneItem` | A scene item that times the template's node with this `id`: it shows from `start` (its entrance and tweens count from there, a GIF or video starts playing there). With `end`, its exit ends exactly at `end` and it's gone afterwards; without, it stays until the scene's outro. Example: `overlay.node("el_confetti", title_end, title_end + 3s)` |
| `overlay.sound(name, asset, start, volume)` ~> `SceneItem` | A scene item that plays a sound asset (by its ID) at `start` (`volume` 0.0 to 1.0, default 1.0). Its `end` is known if the asset's length was measured (`overlay.asset_length`). Example: `overlay.sound("cheer", "as_chime", 400ms)` |
| `overlay.speech(name, speech, start, volume)` ~> `SceneItem` | A scene item that plays a prepared speech (`tts.prepare`) at `start`, in the TTS channel of the mixer. A speech that isn't `ready`, and `none`, play nothing. Example: `overlay.speech("tts", speech, sound_end - 300ms)` |
| `overlay.play(scene)` (waits) | Plays a `Scene` on the overlay and returns once it has ended: the template's nodes and the audio items as the scene times them; at `outro_start` the element is hidden (the exits of the nodes without an end play), and it's removed once everything is over. The overlay plays it on its own clock, frame-accurately. Items for nodes the template doesn't have, and missing sounds, add a warning. Test previews don't wait. Example: `overlay.play(Scene { template: "card", texts: [:], items: [], outro_start: 4s, layer: none });` |
| `overlay.asset_length(asset)` ~> `Duration?` | How long an asset plays: a sound's or a video's length, one loop of a GIF, as measured on upload. `none` if the asset doesn't exist or has no length (images, fonts, still GIFs). Assets are referred to by their IDs. Example: `let cheer_end = 400ms + (overlay.asset_length("as_chime") ?? 0s);` |
| `sound.play(asset)` | Plays a sound asset (Assets page; by its ID, which completion inserts for its name) on the layer the Overlay sounds use. A missing asset, or one that isn't a sound, plays nothing and adds a warning. Example: `sound.play("as_chime");` |
| `sound.clip(clip)` | Plays a soundboard clip on the Soundboard sounds' layer, also while the soundboard is off and without cooldowns. A missing clip plays nothing and adds a warning. |
<!-- /catalogue -->

Animations are `Animation::Fade`, `Pop`, `Shake`, `Instant` (none), `SlideIn(Side::Left)` and `SlideOut(Side::Right)`
(sides `Left`, `Right`, `Top`, `Bottom`). A sound, template or layer that doesn't exist when the run uses it does
nothing, and the run gets a warning. In test previews, the result lists what would show and play, without waiting;
test runs on stream, the Run button and Event Log replays show and play for real.

#### Stores, Signals and Scripts

<!-- catalogue: store signal scripts -->
| Function | |
|---|---|
| `store.add(place, amount)` ~> `T` | Adds `amount` to an `Int` or `Float` store (or per-user entry) atomically and returns the new value. Example: `store.add(points[user], 5);` |
| `store.push(place, value, max_length)` | Appends `value` to a list store atomically, dropping the oldest entries beyond `max_length`. Example: `store.push(recent, user.name, 10);` |
| `store.update(place, change)` ~> `T` | Changes a store's value with a lambda (pure: no waiting, no effects) atomically and returns the new value. Example: `store.update(stats, \|s\| Stats { wins: s.wins + 1, ..s });` |
| `store.reset(place)` | Sets a store back to its initial value; a per-user entry is removed. |
| `store.top(store, count)` ~> `List<StoreEntry<T>>` | The `count` highest values of a per-user store, highest first (ties by the user's key), as entries with `user` and `value`. Example: `for entry in store.top(points, 3) { chat.send("{entry.user.name}: {entry.value}"); }` |
| `signal.send(s)` | Wakes every run that waits for the signal right now. A signal nobody waits for is lost. |
| `signal.wait(s, timeout)` ~> `Bool` (waits) | Waits until the signal is sent: `true`, or `false` after the timeout. |
| `scripts.call(name)` ~> `RunResult` (waits) | Runs the script with this name (only scripts with the "called by scripts" trigger and without command arguments) and waits for its result. With a fixed name, write `scripts.<name>(…)` instead. |
<!-- /catalogue -->

#### Time, Randomness and the Run

<!-- catalogue: time random lane stream run log -->
| Function | |
|---|---|
| `time.now()` ~> `Timestamp` | The current time. |
| `time.since(t)` ~> `Duration` | The time passed since `t` (`time.now() - t`). |
| `time.wait(d)` (waits) | Pauses the run (a negative duration counts as 0). Waiting doesn't count against the time limit. Test previews don't wait. Example: `time.wait(5s);` |
| `time.from_unix(seconds)` ~> `Timestamp` | The time `seconds` after 1970-01-01 00:00 UTC (a Unix timestamp). |
| `random.int(min, max)` ~> `Int` | A random whole number from `min` to `max`, both included; `min > max` fails the run. |
| `random.float(min, max)` ~> `Float` | A random number from `min` to `max`. |
| `random.choice(items)` ~> `T?` | A random element of the list, or `none` for an empty list. |
| `random.shuffle(items)` ~> `List<T>` | A shuffled copy of the list. |
| `random.chance(p)` ~> `Bool` | `true` with probability `p` (0 never, 1 always). Example: `if random.chance(0.1) { chat.send("Lucky!"); }` |
| `lane.busy(name)` ~> `Bool` | Whether a run is running or waiting in the lane (the script's own lane, too). Lanes no script uses are never busy. |
| `stream.live()` ~> `Bool` | Whether the stream is live. |
| `run.caller()` ~> `User?` | Who started the run: the chatter, the redeeming viewer, the event's user (`none` for anonymous gifts and cheers, hype trains and stream events), or the broadcaster for the Run button and daemons. Called and spawned runs inherit it. |
| `run.origin()` ~> `RunOrigin` | How the run started: `RunOrigin::Live`, `Replay` (Event Log), `TestPreview`, `TestOnStream` or `RunButton`. |
| `log(text)` | Writes a line to the run's log: the test result, the Event Log, or the bot's log. Never in chat. Show a value's details with `{x:?}`. Example: `log("points: {points:?}");` |
<!-- /catalogue -->

#### Users

<!-- catalogue: users -->
| Function | |
|---|---|
| `users.twitch(login)` ~> `User?` (waits) | A Twitch account by login (`@` is ignored), or `none` if there is none. |
| `users.known(name, platform)` ~> `User?` | A user the bot knows, by login or display name (`@` is ignored), on `platform` (the platform of the run's trigger if left out), or `none`. |
| `users.is_twitch_moderator(user)` ~> `Bool` (waits) | Whether the user is a moderator of the Twitch channel (the broadcaster counts): from the chat badges, otherwise asked on Twitch. |
| `users.is_vip(user)` ~> `Bool` (waits) | Whether the user is a VIP of the Twitch channel: from the chat badges, otherwise asked on Twitch. |
| `users.is_subscriber(user)` ~> `Bool` (waits) | Whether the user subscribes to the Twitch channel: from the chat badges, otherwise asked on Twitch. |
| `users.sub_tier(user)` ~> `Int?` (waits) | The user's subscription tier (1, 2 or 3), or `none` if not subscribed. |
| `users.sub_months(user)` ~> `Int?` | The months the user has subscribed, from the badges of their chat messages (known for 24 hours), or `none`. |
| `users.is_founder(user)` ~> `Bool` | Whether the user has the founder badge, from their chat messages. |
| `users.follow_age(user)` ~> `Duration?` (waits) | How long the user has followed the Twitch channel, or `none` if not following. |
| `users.account_age(user)` ~> `Duration?` (waits) | How old the user's Twitch account is, or `none` without a Twitch account. |
| `users.chat_messages(user)` ~> `Int` | The user's chat messages while the stream was live, all-time total. |
| `users.streams_chatted(user)` ~> `Int` | The number of streams in which the user chatted, all-time total. |
| `users.has_discord_role(user, role_id)` ~> `Bool` (waits) | Whether the user has the role with this ID on the Discord server. |
| `users.is_discord_admin(user)` ~> `Bool` (waits) | Whether the user is an administrator of the Discord server. |
| `users.discord_member_since(user)` ~> `Duration?` (waits) | How long the user has been a member of the Discord server, or `none` if not a member. |
| `users.is_booster(user)` ~> `Bool` (waits) | Whether the user boosts the Discord server. |
| `users.is_linked(user)` ~> `Bool` | Whether the user's Twitch and Discord accounts are linked. |
<!-- /catalogue -->

These are the functions of the role rules (see **Roles**), and they also read the linked account. If Twitch or Discord
can't tell (unreachable, or a scope is missing), the run fails.

`obs.*` (scenes and sources in OBS, with the setting **May control OBS**) and `raid.*` (start or cancel a raid) are
planned: they can be written already, but don't do anything yet.

#### Methods

All methods are free of effects. Indices start at 0; an index outside a list fails the run (`get(i)` gives `none`
instead).

<!-- catalogue: methods -->
| `String` | |
|---|---|
| `length()` ~> `Int` | The number of characters (code points). |
| `is_empty()` ~> `Bool` | Whether the text is `""`. |
| `upper()` ~> `String` | The text in uppercase. |
| `lower()` ~> `String` | The text in lowercase. |
| `trim()` ~> `String` | The text without whitespace at the start and end. |
| `trim_start()` ~> `String` | The text without whitespace at the start. |
| `trim_end()` ~> `String` | The text without whitespace at the end. |
| `contains(part)` ~> `Bool` | Whether `part` occurs in the text (case-sensitive). |
| `starts_with(prefix)` ~> `Bool` | Whether the text starts with `prefix`. |
| `ends_with(suffix)` ~> `Bool` | Whether the text ends with `suffix`. |
| `replace(old, new)` ~> `String` | The text with every occurrence of `old` replaced by `new`. |
| `split(separator)` ~> `List<String>` | The parts between the separators. The default splits at runs of whitespace and drops empty parts; an empty separator fails the run (use `chars()`). Example: `let words = "a b  c".split();  // ["a", "b", "c"]` |
| `substring(start, end)` ~> `String` | The characters from `start` up to (not including) `end`, or to the end. Indices outside the text are moved to its ends. Example: `"stream".substring(0, 3)  // "str"` |
| `char_at(index)` ~> `String?` | The character at `index` (from 0), or `none` outside the text. |
| `chars()` ~> `List<String>` | The characters (code points) as a list. |
| `index_of(part)` ~> `Int?` | The index of the first occurrence of `part`, or `none`. |
| `repeat(count)` ~> `String` | The text `count` times in a row (`""` for 0 or less). |
| `matches(regex)` ~> `Bool` | Whether the regular expression matches anywhere in the text (case-sensitive; `(?i)` ignores case). |

| `Int` | |
|---|---|
| `abs()` ~> `Int` | The number without its sign. |
| `min(other)` ~> `Int` | The smaller of the number and `other`. |
| `max(other)` ~> `Int` | The larger of the number and `other`. |
| `clamp(low, high)` ~> `Int` | The number limited to `low` … `high`. Example: `amount.clamp(1, 100)` |
| `pow(exponent)` ~> `Int` | The number to the power of `exponent`; a negative exponent fails the run. |

| `Float` | |
|---|---|
| `abs()` ~> `Float` | The number without its sign. |
| `min(other)` ~> `Float` | The smaller of the number and `other`. |
| `max(other)` ~> `Float` | The larger of the number and `other`. |
| `clamp(low, high)` ~> `Float` | The number limited to `low` … `high`. |
| `pow(exponent)` ~> `Float` | The number to the power of `exponent`. |
| `sqrt()` ~> `Float` | The square root; a negative number fails the run. |
| `round()` ~> `Int` | The nearest whole number (halves to the even one, `2.5` becomes `2`). |
| `floor()` ~> `Int` | The nearest whole number below or equal. |
| `ceil()` ~> `Int` | The nearest whole number above or equal. |
| `to_fixed(digits)` ~> `String` | The number as text with exactly `digits` decimals. Example: `average.to_fixed(2)` |

| `Duration` | |
|---|---|
| `total_ms()` ~> `Int` | The duration in whole milliseconds. |
| `total_seconds()` ~> `Float` | The duration in seconds. |
| `min(other)` ~> `Duration` | The shorter of the two durations. Example: `let first_end = sound_end.min(speech_end);` |
| `max(other)` ~> `Duration` | The longer of the two durations, e.g. the end of whatever ends last. Example: `let outro = intro.max(speech_end);` |

| `Timestamp` | |
|---|---|
| `format(pattern)` ~> `String` | The time as text in UTC, written with Python's `strftime` codes. Example: `time.now().format("%H:%M")` |
| `unix()` ~> `Int` | Whole seconds since 1970-01-01 00:00 UTC (a Unix timestamp). |

| `List<T>` | |
|---|---|
| `length()` ~> `Int` | The number of elements. |
| `is_empty()` ~> `Bool` | Whether the list has no elements. |
| `get(index)` ~> `T?` | The element at `index` (from 0), or `none` outside the list (`xs[i]` fails the run there). |
| `first()` ~> `T?` | The first element, or `none` for an empty list. |
| `last()` ~> `T?` | The last element, or `none` for an empty list. |
| `contains(x)` ~> `Bool` | Whether an element equals `x`. |
| `index_of(x)` ~> `Int?` | The index of the first element equal to `x`, or `none`. |
| `map(f)` ~> `List<U>` | A list of `f`'s result for each element. Example: `names.map(\|n\| n.upper())` |
| `filter(f)` ~> `List<T>` | The elements for which `f` is `true`. Example: `numbers.filter(\|n\| n > 0)` |
| `fold(initial, f)` ~> `A` | Combines the elements from the first to the last, starting with `initial`. Example: `numbers.fold(0, \|sum, n\| sum + n)` |
| `any(f)` ~> `Bool` | Whether `f` is `true` for at least one element. |
| `all(f)` ~> `Bool` | Whether `f` is `true` for every element (`true` for an empty list). |
| `find(f)` ~> `T?` | The first element for which `f` is `true`, or `none`. |
| `count(f)` ~> `Int` | The number of elements for which `f` is `true`. |
| `sort_by(less)` ~> `List<T>` | The elements sorted by `less` (whether the first argument comes before the second); keeps the order of equal elements. Example: `entries.sort_by(\|a, b\| a.amount > b.amount)` |
| `sort_by_key(key)` ~> `List<T>` | The elements sorted by the key `key` gives for each, ascending; keeps the order of equal keys. Example: `users.sort_by_key(\|u\| u.name)` |
| `reverse()` ~> `List<T>` | The elements in reverse order. |
| `take(n)` ~> `List<T>` | The first `n` elements (fewer if the list is shorter). |
| `skip(n)` ~> `List<T>` | The elements after the first `n`. |
| `slice(start, end)` ~> `List<T>` | The elements from `start` up to (not including) `end`, or to the end. Indices outside the list are moved to its ends. |
| `with(index, value)` ~> `List<T>` | A copy with the element at `index` replaced by `value`; an index outside the list fails the run. |
| `distinct()` ~> `List<T>` | The elements without repetitions (the first of equal elements, in order). |
| `sort()` ~> `List<T>` | The elements sorted ascending (numbers, texts, durations or times). |
| `min()` ~> `T?` | The smallest element, or `none` for an empty list (numbers, texts, durations or times). |
| `max()` ~> `T?` | The largest element, or `none` for an empty list (numbers, texts, durations or times). |
| `join(separator)` ~> `String` | The texts joined into one, with `separator` between them. Example: `names.join(", ")` |
| `sum()` ~> `T` | The sum of the numbers (0 for an empty list). |

| `Map<K, V>` | |
|---|---|
| `length()` ~> `Int` | The number of entries. |
| `is_empty()` ~> `Bool` | Whether the map has no entries. |
| `get(key)` ~> `V?` | The value of `key`, or `none` (`m[key]` fails the run for a missing key). Example: `m.get(key) ?? 0` |
| `has(key)` ~> `Bool` | Whether the map has an entry for `key`. |
| `keys()` ~> `List<K>` | The keys, in the order they were added. |
| `values()` ~> `List<V>` | The values, in the order their keys were added. |
| `with(key, value)` ~> `Map<K, V>` | A copy with `key` set to `value` (a replaced value keeps its position). |
| `without(key)` ~> `Map<K, V>` | A copy without the entry for `key`. |
| `map_values(f)` ~> `Map<K, U>` | A map with the same keys and `f`'s result for each value. |
| `filter(f)` ~> `Map<K, V>` | The entries for which `f` (given the key and the value) is `true`. |

| `Option<T>` | |
|---|---|
| `is_some()` ~> `Bool` | Whether there is a value (not `none`). |
| `is_none()` ~> `Bool` | Whether it is `none`. |
| `unwrap_or(default)` ~> `T` | The value, or `default` for `none` (like `?? default`). |
| `unwrap()` ~> `T` | The value; `none` fails the run. |
| `map(f)` ~> `U?` | `f`'s result for the value, or `none` for `none`. |

| `Range` | |
|---|---|
| `contains(x)` ~> `Bool` | Whether `x` is in the range. |
| `length()` ~> `Int` | The number of whole numbers in the range. |
| `to_list()` ~> `List<Int>` | The numbers of the range as a list, ascending. |
| `rev()` ~> `List<Int>` | The numbers of the range as a list, descending. Example: `for i in (1..=3).rev() { log("{i}"); }` |

| `User` | |
|---|---|
| `is_broadcaster()` ~> `Bool` | Whether the user is the broadcaster (their Twitch account or the linked Discord account). |
| `has_role(role)` ~> `Bool` (waits) | Whether the user has the role, as its rule on the Roles page decides; a result that can't be known (Twitch or Discord unreachable) fails the run. |
<!-- /catalogue -->

Lists can't be changed in place: `xs = xs + [x];` or `xs[i] = v;` on a `let mutable` list builds the changed list.
`m[key]` fails the run for a missing key; `m.get(key) ?? default` doesn't.

<!-- script: command -->
```
// Settings: chat command !average. "!average 10 20 30 40" answers "Sum: 100, average: 25.00".

function main(numbers: List<Int>) {
    if numbers.is_empty() {
        chat.reply("Usage: !average <numbers…>");
        return;
    }
    let sum = numbers.sum();
    let average = as<Float>(sum) / as<Float>(numbers.length());
    chat.reply("Sum: {sum}, average: {average.to_fixed(2)}");
}
```

### Limits and Errors

Many scripts can run at the same time without slowing down the rest of the bot (chat, TTS, overlay):

- **Time limit** (General Settings, default 30 s): the time a run computes by itself. Waiting (e.g. for `tts.say` to be
  played, for a moderator, or for `time.wait`) has its own limit of 15 minutes per run.
- **Steps** (General Settings, default 200,000): a run may take this many steps (statements, loop iterations, calls,
  and the elements that built-ins create or visit). Library code counts for the run that calls it; called and spawned
  runs have their own budgets. Unlike the time limit, the number of steps doesn't depend on how busy the bot is.
- **Call depth:** functions and scripts may call each other at most 100 levels deep, so that an endless recursion stops
  with a clear error.
- **Taking turns:** every 200 steps a running script lets the rest of the bot run, so a long loop doesn't block it.
- **Running at the same time:** at most 3 runs compute at the same time; further runs wait for their turn (first come,
  first served). A run that waits doesn't count, since waiting costs nothing, and waiting for a turn doesn't count
  against the time limit.
- **Effects:** 5 chat and Discord messages per run tree, 20 `spawn`s per run (4 generations), and the limits of
  `chat.wait` above.

These values were tuned with the benchmark in [`tools/script-bench/`](tools/script-bench/README.md).

**Errors.** Bugs fail the run: dividing by zero, an index outside a list, a missing map key, `unwrap()` on `none`,
`random.int` with `min > max`, a number that gets too large, exceeding a limit. There is no `try`/`catch`. Failures
that aren't the script's fault are values instead (`TtsResult`, `DiscordResult`, `RunResult`, `none` from `chat.wait`),
and the checker makes sure the script handles them. Where an error goes depends on what started the run: a chat command
answers that an error occurred, a reward is refunded (with the error on the redemption), an event script's error is in
the Event Log, and a test shows it in its result. Errors name the line and column.

---

## Architecture

### Technology Stack

- **Backend**: FastAPI (Python 3.13+)
- **Database**: SQLite with SQLModel ORM
- **Migrations**: Alembic
- **Chat APIs**: 
  - Discord.py for Discord integration
  - TwitchAPI for Twitch integration
- **Authentication**: Twitch OAuth with JWT session tokens
- **Frontend**: Jinja2 templates with server-side rendering
- **Package Management**: uv

### Project Structure

```
chatbot2k/
├── src/chatbot2k/
│   ├── chats/              # Chat platform integrations
│   ├── command_handlers/   # Command execution logic
│   ├── database/           # Database engine and models
│   ├── models/             # SQLModel data models
│   ├── routes/             # FastAPI route handlers
│   ├── scripting/          # The scripting language (checker, compiler, runtime, built-ins, blocks)
│   ├── types/              # Type definitions
│   └── utils/              # Helper utilities
├── templates/              # Jinja2 HTML templates
├── static/                 # CSS, JS, images
├── migrations/             # Alembic database migrations
├── deploy/backup/          # Backup and restore scripts for the deployed instance
├── data/                   # Runtime data (soundboard files, etc.)
└── tests/                  # Test suite
```

### Key Components

- **AppState** – Singleton managing database, chat connections, and command handlers
- **Database** – SQLite with models for commands, translations, settings, clips, etc.
- **Command Handlers** – Pluggable handlers for different command types
- **Scripting Language** – Lexer, parser, type checker, compiler and runtime of the scripting language, its built-ins,
  the mapping to the block editor, and the converter of scripts from the old language
- **Broadcaster** – System for posting messages repeatedly at a specified interval

### Backups

The deployed instance is backed up weekly (and before every deploy) into an encrypted ZIP file that
is uploaded to OneDrive. See [deploy/backup/README.md](deploy/backup/README.md) for installation and
restore instructions.

---

## License

MIT license. See [LICENSE.txt](LICENSE.txt) for details.

