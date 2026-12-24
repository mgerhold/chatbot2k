# Chatbot2k

Chatbot2k is a multi-platform chatbot application with an integrated web dashboard for managing commands, clips, and bot settings. It connects to Discord and Twitch simultaneously, providing a unified interface for chat moderation and interaction.

## Features

### Core Functionality
🔌 **Multi-Platform Support** – Connects to Discord and Twitch simultaneously  
🗣️ **Command System** – Static responses, parameterized commands, and custom script commands  
📖 **Dictionary** – Auto-responds with definitions when keywords/acronyms are mentioned  
📹 **Soundboard** – Trigger audio/video clips via commands  
⌨️ **Custom Scripting Language** – Create complex commands with persistent state and logic  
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
  trigger
- **Soundboard** – Upload, play, and delete audio/video clips
- **Live Notifications** – Configure Twitch channels for stream-live notifications
- **Discord Channels** – Names for the Discord channels that scripts post to with `'discord_send'`, and whether
  `@everyone`/`@here` and role mentions may ping there (see [Chat Functions](#chat-functions))
- **Event Log** – The channel's latest Twitch events, filtered by kind and updated live (see
  [Event Log](#event-log))
- **Moderation** – A moderator area at `/moderation/` (see [Moderator Area](#moderator-area))
- **Overlay** – Embedded media player for OBS/streaming software (see [Overlay and Audio Mixer](#overlay-and-audio-mixer))

### Command Types
- **Static Commands** – Simple text responses (e.g., `!discord` → "Join my Discord: discord.gg/...")
- **Parameterized Commands** – Response templates with placeholders (e.g., `!hello @user`)
- **Script Commands** – Custom logic using the built-in scripting language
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
  [Reward Script Functions](#reward-script-functions));
- `moderator:read:followers` (follows), `channel:read:subscriptions` (subs, resubs and gift subs), `bits:read` (cheers)
  and `channel:read:hype_train` (hype trains), which let the bot receive these Twitch events of the channel with
  EventSub, along with stream online/offline and incoming raids, which need no scope. The bot subscribes only to the
  events whose scope was granted. The events are recorded in the [Event Log](#event-log), and
  [event scripts](#event-script-functions) react to them;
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
It also shows what the [event scripts](#event-script-functions) did with each event: "Scripts ran", "A script failed"
or "Skipped (late)", and per script its output, or its error with the line.

Events are deleted after 30 days. Viewers see, export and delete theirs on the privacy page, like their redemptions.
Anonymous daily statistics (per day (UTC) and kind: the number of events, bits, gift subs and raiders; no names or IDs)
are counted when an event is recorded and kept for good, for statistics and recaps.

### Moderator Area

The channel's Twitch moderators (and the broadcaster) find **Moderation** in the account menu. It's open to them
whether they log in with Twitch or with a Discord account linked to their Twitch account. The bot asks Twitch with the
channel connection (`moderation:read`) and keeps the answer for a minute, so a moderator who loses the role loses
access within that time. Until the broadcaster has granted `moderation:read`, only moderators who log in with Twitch get
in. The moderator area has:

- **Dashboard** (`/moderation/`): the soundboard and TTS switches, the session resets for entrance sounds and automatic
  shoutouts, the clips to review and the texts waiting for a moderator, the latest redemptions (live), and **Who did what**:
  what moderators and the broadcaster did there and with the moderator chat commands (`!soundboard`, `!tts`), with
  their names. It's kept for 30 days.
- **Pending Clips** (`/moderation/pending-clips`): the same review as the broadcaster's page; the viewer is notified.
- **TTS Queue** (`/moderation/tts`, see [Reward Script Functions](#reward-script-functions)).

Everything else under `/admin` stays with the broadcaster.

### Overlay and Audio Mixer

The overlay is one browser source in OBS (1920×1080). Its URL contains a secret key: copy it from the **Stage** page
of the admin area (broadcaster only), which also explains the OBS setup and can generate a new key (the old URL stops
working). The key is kept out of the bot's logs. The overlay shows elements from scripts (alerts made from templates,
see [Overlay Functions](#overlay-functions)) with PixiJS, and plays soundboard clips (also the clips of raid event
actions), entrance sounds, TTS and the scripts' sounds. On the Stage page you can add **layers**: each can be shown,
hidden, reordered, muted and given a volume, and each kind of sound can be put on a layer (a hidden layer hides its
elements and mutes its sounds). The page shows whether an overlay is connected and what it renders with, a small live
preview, and a form to try the templates.

The **Assets** page (broadcaster only) keeps the files the overlay shows and plays: images (PNG, JPG, WebP, up to
10 MB), GIFs (10 MB), videos (WebM, also with transparency, 100 MB), sounds (MP3, WAV, OGG, FLAC, AAC, M4A, 25 MB)
and fonts (TTF, OTF, WOFF2, 5 MB, for the texts of templates). Scripts and templates use them by name, e.g.
`sound.play('chime')`. Upload, preview, rename, describe and delete them there; uploading under an existing name
replaces that asset after a confirmation (the old file is gone for good), and renaming or deleting one that scripts
use warns first. When an asset is missing, the overlay skips it (an alert shows without its GIF, `sound.play` plays
nothing), and the script run gets a warning (in test runs and in the Event Log). The bot used to come with three
assets (`sparkle`, `chime` and `pop`); an update copies them into the Assets page once, where they are ordinary assets
from then on. The files are stored next to the soundboard clips (`static/soundboard/stage-assets/`). Soundboard clips
are separate.

The overlay mixes the sound itself, so add it to OBS once and mix in the admin area. The **Audio Mixer** page
(broadcaster only) has a strip per layer (input gain, a limiter, fader up to +6 dB, mute, solo, a level meter, an icon
and a **Test** button) and the **Master** strip. A fresh install only has the master. The kinds of sounds arrive on
the layers they are routed to (**Sources** on the mixer page, or "Sounds on layers" on the Stage page):

| Kind | Plays |
|---|---|
| Soundboard | soundboard clips, from chat commands and raid event actions |
| Entrance sounds | entrance sounds |
| TTS | texts read out by `'tts_say'` |
| Overlay | sounds of scripts (`'sound_play'`) |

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

The bot includes a custom scripting language for creating complex, stateful commands. Moderators can add script commands via chat using:

```
!command add-script !<command_name> "<script_code>"
```

The script code can also be a URL to fetch the code from. The broadcaster adds, edits, tests and deletes scripts on the
admin page **Scripts**.

### Scripts and Triggers

Every script has **triggers**: what starts it. There are two kinds of triggers so far:

- **Chat command** – the script runs when someone sends the command (e.g. `!counter`); its arguments are the script's
  `PARAMS`. Scripts added with `!command add-script` have the command as their trigger and are named after it.
- **Channel point reward** – the script runs when a viewer redeems the reward (see
  [Reward Script Functions](#reward-script-functions)). The reward's settings (title, cost, ...) belong to the trigger.

The data model allows several triggers per script and several scripts per trigger; more kinds of triggers
(long-running scripts, chat patterns) are planned. [Library scripts](#library-scripts) have no trigger: they hold
functions, types and stores for other scripts. The **Scripts** page
lists all scripts, with a filter by trigger kind (the rewards alone are also at `/admin/reward-scripts`). A command's
editor has a **Test** section that runs the script (saved or not) with the arguments you enter and shows the answer,
chat messages and changes of stored values, without sending anything to the chat or changing stored values. A command
can't be renamed (its stores are keyed by the script's name): add a new one and delete the old one.

A built-in function that only some kinds of triggers allow (e.g. the `'redeem_...'` functions, only for rewards) may
only be used if **every** trigger of the script allows it; this is checked when the script is saved. **`'trigger'()`**
returns the kind of trigger that started the run: `'command'` or `'reward'` (scripts called by other scripts get the
trigger of the script that started the run).

**Lanes and run modes.** Each script has a **run mode**, set in its editor next to the triggers (the field
**Lane**). It decides how the script's runs wait for each other, whatever started them (chat command, reward or
Twitch event):

- **Parallel** (the default, also for all scripts from before): every run starts at once.
- **Queue**: a run waits in the script's **lane** until the runs before it in that lane have finished, first come, first
  served. Scripts with the same lane wait for each other: e.g. all alerts in the lane `alerts` play one after another,
  while a confetti effect without a lane starts at once.
- **Drop if busy**: a run is dropped while something runs or waits in the script's lane.

A lane exists as long as a script names it (lowercase letters, digits, `-` and `_`). By default, at most **20 runs**
wait in a lane, each for at most **5 minutes**; further or older runs are dropped. The broadcaster changes these limits
per lane on the **Lanes** page (in the menu's Live group, next to TTS Queue), where moderators and the broadcaster also
see what runs and waits in each lane, and **clear** a lane: its waiting runs are dropped and its running run is
cancelled. Every dropped run is logged and listed there: a dropped reward is refunded ("It's busy right now, try again
later." or "A moderator cleared the waiting runs."), a dropped event script shows why in the Event Log, and a dropped
chat command doesn't answer. The editors' test runs don't wait in lanes. The TTS queue is separate: a run that reads a
text out waits for it there, inside its lane. `lane.busy(name)` tells a script whether a lane is busy (see
[Lane Functions](#lane-functions)).

**Who may run a script from chat.** A script declares it at its very top, before `STORE` and `PARAMS`:

```
PERMISSION moderator;
PARAMS user;
PRINT 'Shoutout to ' + user + '!';
```

`PERMISSION viewer;` (the default, if there is no declaration), `PERMISSION moderator;` (moderators and the
broadcaster) or `PERMISSION broadcaster;`. The level only applies when the script is run from chat with its chat
command: scripts called by other scripts, and scripts started by a reward, ignore it. A moderator-only script can
therefore help a public one; whoever writes the public script is responsible for what it lets viewers do.

**The public Commands page** (`/?section=scripts`) lists the scripts with a chat command, but each one only to those
who may run it: everyone sees the viewer commands, logged-in moderators also the moderator commands, and the broadcaster
all of them. Commands above viewer level carry a badge ("Mods", "Broadcaster"). The code is shown only if the script's
**Show the code publicly** setting (in the editor) is on. It is on by default for viewer scripts and off for the
others; scripts added with `!command add-script` get the default. Reward scripts never appear there.

**Updates of the language.** The source code of a script is what counts; the bot saves the compiled form alongside.
When an update of the bot changes the language, it compiles every script again from its source code at startup (stored
values stay). Existing scripts are meant to keep working, but a script that doesn't compile anymore is **disabled**: its
triggers don't fire (a disabled reward is refunded), other scripts can't call it, and the admin overview, the Scripts
page and the script's editor show it with the error. Saving it with code that compiles enables it again. Scripts whose
code comes from a URL keep their compiled form, since the bot doesn't fetch code at startup.

**⚠️ Note**: Soundboard clips cannot be added/removed via chat commands – they must be managed by the broadcaster through the web dashboard.

### Script Structure

Each script can contain:

1. **PERMISSION declaration** (optional) – Who may run the script from chat (see [Scripts and Triggers](#scripts-and-triggers))
2. **IMPORT declarations** (optional) – The [library scripts](#library-scripts) the script uses
3. **TYPE declarations** (optional) – [Record types](#records) of the script
4. **STORE declarations** (optional) – Persistent variables saved in the database
5. **PARAMS declarations** (optional) – Parameters users provide when invoking the command
6. **FUNCTION definitions** (optional) – The script's own [functions](#functions)
7. **Statements** – The actual code (variable definitions, assignments, calls, prints, `IF`, `WHILE`)

The declarations come in this order. A script has at least one statement; only a [library](#library-scripts) has
none.

### Data Types

The language supports the following data types:

- **Boolean** – Literals `true` and `false`
- **Number** – Integers and floating-point numbers (maps to Python's `float`)
  - Examples: `42`, `3.14`, `-7`, `0`
- **String** – UTF-8 text enclosed in single quotes
  - Escape sequences: `\'` (quote), `\n` (newline), `\\` (backslash)
  - Example: `'Hello, world!'`
- **List** – Ordered collections of same-typed elements
  - Syntax: `[1, 2, 3]`, `['a', 'b']`, `[[1, 2], [3, 4]]`
  - Type notation: `list<number>`, `list<string>`, `list<list<number>>`
- **Record** – A value with named fields of fixed types, declared with `TYPE` (see [Records](#records))
  - Syntax: `Entry { name: 'Bob', score: 3 }`, type notation: `Entry`
- **Map** – Keys of one type (`string` or `number`) with values of one type (see [Maps](#maps))
  - Syntax: `['bob': 3, 'alice': 5]`, `[:]` (empty), type notation: `map<string, number>`

Lists, records and maps are values: assigning one to another variable or passing it to a function copies it, so
changing the copy never changes the original.

#### Records

A script declares its record types with `TYPE` at the top, after `PERMISSION` and before `STORE`. A record literal
names the type and gives **every** field (in any order); fields are read with `.`:

```
TYPE Entry = { name: string, score: number, tags: list<string> };
LET e = Entry { name: 'Bob', score: 3, tags: [] };
PRINT e.name + ': ' + #e.score;  // Bob: 3
e.score = e.score + 1;           // changes only this field of e
PRINT #e;                        // Entry {name: Bob, score: 4, tags: []}
```

Field types can be any type, also other records (declared above) and maps. Type names start with an uppercase letter
and can't be the name of a variable, store or parameter of the script. `==` compares records field by field. The built-in record
types `Viewer` and `TwitchEvent` (see [Event Script Functions](#event-script-functions)) can be used in annotations,
but only the bot creates their values.

#### Maps

A map stores values under keys. All keys have the same type (`string` or `number`), and all values have the same type:

```
LET scores = ['bob': 3, 'alice': 5];
LET empty: map<string, number> = [:];
scores['carol'] = 1;              // adds a key or replaces its value
PRINT scores['bob'];              // 3
PRINT has(scores, 'dave');        // false
PRINT get(scores, 'dave', 0);     // 0 (the default, since there is no key 'dave')
```

Reading a key that the map doesn't have (`scores['dave']`) stops the script with an error; use `has` or `get` for
keys that may be missing. Maps remember the order in which keys were added; `keys` and `values` follow it. `==`
compares maps by their keys and values, regardless of the order. The functions for maps are listed under
[Map Functions](#map-functions).

### Reserved Keywords

```
and     as      AS      bool    BREAK   CONTINUE        ELSE    false
fold    for     FUNCTION        IF      if      IMPORT  join    LET
list    not     number  or      PARAMS  PERMISSION      PRINT   RETURN
sort    split   string  STORE   true    TYPE    WHILE   with    yeet
```

`map` is only special in type annotations (`map<string, number>`), so it can still be a name.

The statement keywords (`LET`, `PRINT`, `IF`, `ELSE`, `WHILE`, ...) are uppercase; the lowercase `if` belongs to list
comprehensions.

### Identifiers

- Must start with an ASCII letter
- May contain letters, digits, and underscores
- Case-sensitive
- Cannot be a reserved keyword

### Comments

`//` starts a comment that runs to the end of the line; there are no block comments. Inside a string literal, `//` is
ordinary text, and a single `/` is still division. Comments also work in code evaluated with `!`.

```
STORE count = 0;  // how often the command ran
count = count + 1;
PRINT 'https://example.com'; // the '//' inside the string is not a comment
```

### STORE Declarations

Persistent variables saved to the database:

```
STORE <store_name> = <initial_value>;
STORE <store_name>: <type> = <initial_value>;
```

- Created once when the script is first added
- A type annotation is needed when the type can't be seen from the value, e.g. `STORE scores: map<string, number> = [:];`
- Scoped to the individual script
- Can reference other stores defined earlier
- Changes persist between invocations

**Examples:**

```
STORE counter = 0;
STORE greeting = 'Hello, world!';
STORE total = counter + 10;
PRINT greeting;
```

### PARAMS Declarations

Define parameters that users provide when invoking the command:

```
PARAMS <param1>, <param2>, ...;
```

- All parameters are strings
- Must be unique within the script
- Cannot shadow store names

**Example:**

```
PARAMS name, message;
PRINT 'Hello, ' + name + '! You said: ' + message;
```

Invocation: `!greet Alice "How are you?"`

### Statements

#### Variable Definitions

Define local (non-persistent) variables:

```
LET <var_name> = <expression>;
LET <var_name>: <type> = <expression>;
```

- Type annotations required for empty lists
- Cannot shadow existing names
- Scoped to single execution

**Examples:**

```
LET x = 42;
LET message = 'Hello, ' + 'world!';
LET numbers = [1, 2, 3];
LET empty_list: list<string> = [];
```

#### Assignments

Update stores, parameters, or variables, or a part of them (an element of a list, a field of a record, the value
under a key of a map):

```
<name> = <expression>;
<name>[<index>] = <expression>;
<name>.<field> = <expression>;
<name>[<key>].<field>[<index>] = <expression>;
```

- Store changes persist to database
- Must respect type compatibility
- Failed executions don't update stores

**Examples:**

```
STORE counter = 0;
PARAMS name;

counter = counter + 1;  // Updates database
name = 'upper'(name);   // Modifies parameter value

LET x = 10;
x = x * 2;             // Updates local variable

LET xs = [1, 2, 3];
xs[0] = 10;            // [10, 2, 3]; the index must exist
LET ages = ['bob': 30];
ages['alice'] = 25;    // adds the key 'alice'
```

The indices are evaluated first, then the value on the right.

#### Call Statements

A call can stand alone as a statement; its result is discarded. This is how scripts use functions with an effect:

```
chat_send('Hello!');          // a built-in function, called bare
chat.send('Hello!');          // the same, by its namespaced name
'chat_send'('Hello!');        // the same, quoted (the form from before)
'!greet'('Alice');            // another script
```

Only calls can be statements: `1 + 2;` or `x == 3;` are errors ("did you forget PRINT or `=`?"), and so is `'a'() + 'b'();`
(the outermost operation must be the call).

#### IF and WHILE

`IF` runs a block when its condition is `true`; `ELSE IF` and `ELSE` add further branches. `WHILE` runs its block
again and again as long as its condition is `true`. Conditions must be `bool` (write `count > 0`, not `count`), and the
braces are required, even around a single statement. There is no `;` after the closing brace.

```
STORE secret = 7;
PARAMS input;
LET guess = $input;
IF guess == secret {
    PRINT 'Correct!';
} ELSE IF guess < secret {
    PRINT 'Too low.';
} ELSE {
    PRINT 'Too high.';
}
```

Inside a `WHILE`, `BREAK` leaves the loop and `CONTINUE` goes on with the next check of the condition. Both belong to
the innermost `WHILE`; using them outside of one is an error when saving.

```
LET countdown = 5;
WHILE true {
    countdown = countdown - 1;
    IF countdown == 2 {
        CONTINUE;
    }
    IF countdown == 0 {
        BREAK;
    }
    PRINT #countdown + ' ';
}
PRINT 'Go!';
```

Output: `4 3 1 Go!`

Variables defined with `LET` inside a block exist only until the end of that block. Like everywhere else, a name can't
be defined twice: a variable inside a block can't have the name of a variable outside it. Assignments to variables from
outside the block stay after it. Every check of a `WHILE` condition counts as a step (see [Limits](#limits)), so an
endless loop stops with an error.

#### PRINT Statement

Output to chat:

```
PRINT <expression>;
```

- Converts result to string
- Multiple PRINTs are concatenated
- Sent as single message after execution

**Example:**

```
STORE counter = 0;
counter = counter + 1;
PRINT 'This command has been used ';
PRINT counter;
PRINT ' times!';
```

Output: `This command has been used 1 times!`

### Expressions

#### Literals
- Numbers: `42`, `3.14`, `-7`
- Strings: `'Hello'`, `'Line 1\nLine 2'`
- Booleans: `true`, `false`
- Lists: `[1, 2, 3]`, `['a', 'b']`, `[[1], [2]]`
- Records: `Entry { name: 'Bob', score: 3 }` (see [Records](#records))
- Maps: `['bob': 3, 'alice': 5]`, `[:]` (see [Maps](#maps))

#### Operators

**Arithmetic**: `+`, `-`, `*`, `/`, `%` (numbers only)
```
PRINT 2 + 3 * 4;  // 14 (precedence: * before +)
PRINT 10 % 3;     // 1 (modulo)
```

**Comparison**: `==`, `!=`, `<`, `<=`, `>`, `>=`
```
PRINT 5 > 3;              // true
PRINT 'apple' < 'banana'; // true (lexicographic)
```

**Logical**: `and`, `or`, `not` (booleans only)
```
PRINT true and false;     // false
PRINT not (5 > 10);       // true
```

**Ternary**: `condition ? value_if_true : value_if_false`
```
LET age = 18;
PRINT age >= 18 ? 'Adult' : 'Minor';  // Adult
```

**Concatenation**: `+` for strings and lists
```
PRINT 'Hello' + ' ' + 'world';  // Hello world
PRINT [1, 2] + [3, 4];          // [1, 2, 3, 4]
```

**Subscript**: `string[index]` or `list[index]` (0-based), `map[key]`
```
PRINT 'Hello'[1];      // e
PRINT [10, 20, 30][2]; // 30
PRINT ['a': 1]['a'];   // 1
```

**Field access**: `record.field`

#### Conversion Operators

**To Number**: `$expression`
```
PRINT $'42';     // 42
PRINT $true;     // 1
PRINT $false;    // 0
```

**To String**: `#expression`
```
PRINT #42;       // 42
PRINT #true;     // true
PRINT #3.14;     // 3.14
```

**To Boolean**: `?expression`
```
PRINT ?1;        // true
PRINT ?0;        // false
PRINT ?'true';   // true
PRINT ?'false';  // false
```

**Code Evaluation**: `!string_expression`
```
LET code = 'PRINT 2 + 3;';
PRINT !code;  // 5
```

#### Ranges

**Inclusive**: `start ..= end`
```
PRINT 1..=5;   // [1, 2, 3, 4, 5]
PRINT 5..=1;   // [5, 4, 3, 2, 1]
```

**Exclusive**: `start ..< end`
```
PRINT 1..<5;   // [1, 2, 3, 4]
PRINT 0..<0;   // []
```

#### Collection Operations

**split** – Split string into list
```
split(string)              // Split by spaces
split(string, delimiter)   // Split by custom delimiter

PRINT split('a,b,c', ',');        // [a, b, c]
PRINT split('hello world');       // [hello, world]
```

**join** – Join list of strings
```
join(list)                 // No separator
join(list, delimiter)      // Custom separator

PRINT join(['a', 'b'], ',');      // a,b,c
PRINT join(['Hello', 'world']);   // Helloworld
```

**sort** – Sort a list
```
sort(list)                        // Ascending (numbers only)
sort(list; lhs, rhs yeet expr)    // Custom comparison

PRINT sort([3, 1, 4, 1, 5]);                      // [1, 1, 3, 4, 5]
LET words = ['banana', 'apple'];
PRINT sort(words; a, b yeet a < b);               // [apple, banana]
```

#### List Comprehensions

Transform elements from an iterable:

```
for <iterable> as <element> [if <condition>] yeet <expression>
```

**Examples:**

```
// Square numbers
PRINT for [1, 2, 3] as n yeet n * n;  // [1, 4, 9]

// Filter and transform
LET nums = [1, 2, 3, 4, 5];
PRINT for nums as n if n > 2 yeet n * 10;  // [30, 40, 50]

// String to numbers
LET words = ['10', '20', '30'];
PRINT for words as w yeet $w;  // [10, 20, 30]

// Nested (use parentheses)
LET nested = [[1, 2], [3, 4]];
PRINT for nested as sub yeet (for sub as n yeet n * 2);
// [[2, 4], [6, 8]]
```

#### Fold Expressions

Reduce iterable to single value:

```
fold <iterable> as <start>, <acc>, <elem> with <expression>
```

**Examples:**

```
// Sum
LET nums = [1, 2, 3, 4, 5];
PRINT fold nums as 0, acc, n with acc + n;  // 15

// Product
PRINT fold nums as 1, acc, n with acc * n;  // 120

// Concatenate
LET words = ['Hello', ' ', 'World'];
PRINT fold words as '', acc, w with acc + w;  // Hello World

// Count
LET items = ['a', 'b', 'c'];
PRINT fold items as 0, acc, item with acc + 1;  // 3

// Empty list
LET empty: list<number> = [];
PRINT fold empty as 100, acc, n with acc + n;  // 100
```

### Functions

A script can define its own functions after `PARAMS`, before its statements. Each parameter has a type, and the type
of the result comes after `~>`; a function without `~>` has no result:

```
FUNCTION greet(name: string, times: number) ~> string {
    IF times <= 1 {
        RETURN 'Hi ' + name + '!';
    }
    RETURN 'Hi ' + name + '! ' + greet(name, times - 1);
}

FUNCTION announce(text: string) {
    PRINT upper(text);
}

announce(greet('Bob', 2));  // HI BOB! HI BOB!
```

- `RETURN value;` ends the function with its result; a function without a result ends with `RETURN;` or at its end.
  Every way through a function with a result must end with `RETURN`, and code right after a `RETURN` is an error.
  `RETURN` is only allowed in functions.
- A function sees its parameters, the stores, the imported libraries and all functions of the script (also those
  defined below it, so functions may call each other and themselves). It doesn't see the script's `PARAMS` or its
  variables: pass what it needs as arguments.
- Arguments are copied (lists, records and maps are values), so a function can't change the caller's variables; it can
  change stores.
- Names can't be reused: a function can't have the name of a built-in function, a store, a type or another function,
  and its parameters can't have the names of stores.
- `PRINT` inside a function adds to the output of the script that called it.
- A function's calls count as steps, and recursion counts against the call depth (see [Limits](#limits)).
- The functions that decide about a redemption (`redeem.fulfill`, `redeem.refund`, …) can only be called by the reward
  script itself, not inside functions.

### Library Scripts

A **library script** has no trigger. It holds functions, types and stores that other scripts use, and contains only
`IMPORT`, `TYPE`, `STORE` and `FUNCTION` declarations (no statements, `PARAMS` or `PERMISSION`). Libraries are added and
edited on the **Scripts** page (section **Libraries**, also with blocks); they can't be run, and their code is never
public. A script uses a library with `IMPORT` and calls its functions, and uses its types, by the library's name:

```
// The library script 'alerts':
TYPE Entry = { user: string, amount: number };
STORE total = 0;

FUNCTION thank(entry: Entry) ~> string {
    total = total + entry.amount;
    RETURN 'Thanks, ' + entry.user + '! That makes ' + #total + '.';
}
```

```
IMPORT alerts;
PARAMS user;
PRINT alerts.thank(alerts.Entry { user: user, amount: 1 });
```

- `IMPORT alerts AS a;` uses the library by another name (`a.thank(…)`). The name can't be one of the built-in
  namespaces (`chat`, `tts`, …).
- The library's stores belong to the library: every script that imports it changes the same values through its
  functions.
- Imports aren't passed on: a script only sees the libraries it imports itself. A library may import other libraries,
  but not in a circle.
- Saving a library is refused if a script that imports it wouldn't compile anymore (the editor lists the scripts and
  their errors); deleting a library that is imported is refused too. After a library is saved, the scripts that import
  it are compiled again.
- The checks of a script look into the library functions it calls: e.g. a chat command can't call a library function
  that uses a reward's functions.

### Built-in Functions

There are three ways to call a built-in function:

| Form | Example | Result |
|---|---|---|
| bare | `length(names)`, `chat_send('hi')` | typed: `length` returns a `number`, `contains` a `bool`, ... |
| namespaced | `chat.send('hi')`, `redeem.cost()` | typed, the same as the bare form |
| quoted | `'length'(names)`, `'chat_send'('hi')` | always a `string` (the form from before; still works) |

The bare and namespaced forms are checked when the script is saved: the number and the types of the arguments must
fit, and functions without a result (`chat.send`, `redeem.fulfill`, `redeem.refund`, `sound.play`) can only be called as a
[statement](#call-statements). The quoted form returns the result as text and checks the arguments when the script
runs, as before. A variable with the name of a function hides the bare function (calling a variable calls the
function or script whose name it holds, e.g. `LET f = '!greet'; f('Bob')`); the namespaced name still works.

The functions that use the world outside the script also have a namespaced name; their flat names stay valid:

| Namespaced | Flat name |
|---|---|
| `chat.send` | `chat_send` |
| `discord.send` | `discord_send` |
| `tts.say` | `tts_say` |
| `text.check`, `text.clean`, `text.language` | `text_check`, `text_clean`, `text_language` |
| `text.review` | `moderator_review` |
| `redeem.user`, `redeem.user_login`, `redeem.input`, `redeem.input_raw`, `redeem.reward` | `redeem_user`, ... |
| `redeem.cost` (a `number`) | `redeem_cost` |
| `redeem.fulfill`, `redeem.refund` | `redeem_fulfill`, `redeem_refund` |
| `overlay.show` (a handle), `overlay.hide`, `overlay.wait`, `overlay.persist`, `overlay.connected` (`bool`s) | `overlay_show`, ... |
| `sound.play` | `sound_play` |

The quoted form only knows the flat names (`'chat.send'(...)` would call a script of that name).

#### Type & Inspection

- **`type(value)`** – Returns the type as a string (`'string'`, `'number'`, `'bool'`, `'list<type>'`)
- **`length(value)`** – Returns the length of a string or list, or the number of keys of a map (a `number`)

#### Map Functions

- **`has(map, key)`** – Whether the map has the key (a `bool`)
- **`get(map, key, default)`** – The value under the key, or `default` if the map doesn't have it
- **`keys(map)`**, **`values(map)`** – The keys and the values as lists, in the order they were added
- **`without(map, key)`** – A copy of the map without the key (the map itself doesn't change)

#### String Functions

- **`upper(str)`** – Convert to uppercase
- **`lower(str)`** – Convert to lowercase  
- **`trim(str)`** – Remove leading/trailing whitespace
- **`replace(str, old, new)`** – Replace all occurrences
- **`substring(str, start)`**, **`substring(str, start, end)`** – The part of the string from index `start`
  (inclusive) to index `end` (exclusive), or to the end of the string without `end`. Indices start at 0 and must be
  whole numbers; indices outside of the string are clamped to it, and if `end` is before `start`, the result is `''`
- **`contains(haystack, needle)`** – Check if string/list contains value (a `bool`)
- **`starts_with(str, prefix)`** – Check if string starts with prefix (a `bool`)
- **`ends_with(str, suffix)`** – Check if string ends with suffix (a `bool`)

#### Math Functions

- **`abs(num)`** – Absolute value
- **`min(num1, num2, ...)`** – Minimum value (accepts list or varargs)
- **`max(num1, num2, ...)`** – Maximum value (accepts list or varargs)
- **`round(num)`** – Round to nearest integer
- **`floor(num)`** – Round down
- **`ceil(num)`** – Round up
- **`sqrt(num)`** – Square root
- **`pow(base, exponent)`** – Exponentiation

#### Utility Functions

- **`random(min, max)`** – Random float between min and max
- **`random_int(min, max)`** – Random whole number from min to max (both included)
- **`timestamp()`** – Current Unix timestamp (seconds since epoch)
- **`date(format)`** – Current UTC date/time (Python `strftime` format)
- **`trigger()`** – The kind of trigger that started the run: `'command'`, `'reward'`, or `'event:'` and the
  event's kind for event scripts (e.g. `'event:follow'`)

**Examples:**

```
PRINT type([1, 2, 3]);                // list<number>
PRINT length('hello') + 1;            // 6
PRINT 'length'('hello') + '1';        // 51 (the quoted form returns text)
PRINT upper('hello');                 // HELLO
PRINT replace('hi hi', 'hi', 'bye');  // bye bye
PRINT substring('hello', 1, 3);       // el
PRINT substring('hello', 2);          // llo
PRINT min(5, 3, 8);                   // 3
PRINT sqrt(16);                       // 4
PRINT date('%Y-%m-%d');               // 2026-01-02
```

#### Lane Functions

- **`lane.busy(name)`** – Whether something runs or waits in the lane (see
  [Scripts and Triggers](#scripts-and-triggers)): a `bool` (`'true'`/`'false'` when quoted). A run in the lane sees
  itself, so a script's own lane is always busy while it runs; a lane that no script uses is never busy.

```
IF lane.busy('alerts') {
    PRINT 'An alert is playing, please wait a moment.';
} ELSE {
    PRINT 'No alert is playing.';
}
```

#### Chat Functions

- **`chat.send(text)`** – Sends a chat message right away (before the script's output). Returns nothing (`''` when quoted). A script
  can send at most 5 messages this way (together with `discord.send`).
- **`discord.send(channel, text)`** – Posts a message to Discord right away. `channel` is a name that the
  broadcaster configures in the admin area under **Discord Channels** (e.g. `'announcements'`); scripts never contain
  Discord channel IDs. Names are lowercase letters, digits, `-` and `_`; the script's name is compared in lowercase.
  Instead of failing the script, it returns (a `string`):
  - `'sent'` – posted;
  - `'unknown_channel'` – no channel has that name;
  - `'failed'` – not posted: Discord isn't connected, the bot can't see the channel or isn't allowed to post there,
    or the text is empty.

  Texts longer than Discord's limit of 2,000 characters are cut (ending with `…`). Mentions are posted as text, but
  don't notify anyone, unless the channel has **Allow @everyone/@here and role pings** checked on the **Discord
  Channels** page (off by default): then `@everyone`, `@here` and role mentions notify, e.g. for "the stream is live".
  Mentions of users never do.

  It is only available in event and reward scripts (like `tts.say`), so viewers can't post to Discord with a chat
  command: a chat command script that calls it can't be saved, and a call from a chat command (e.g. through a called
  script) fails. It counts against the same limit as `chat.send`: a script run can send at most 5 messages with
  `chat.send` and `discord.send` together (also with an unknown channel or an empty text). Test runs in the admin
  area (fake redeems, fake events) don't post anything: they show "Would post to Discord #name" with the text, and
  `discord.send` returns `'sent'` for a configured channel. A fake event "on stream" posts for real.

  The bot needs the **View Channel** and **Send Messages** permissions in the channel. The **Discord Channels** page
  offers the text channels where it has both; while Discord isn't reachable, the channel's ID is entered instead (in
  Discord with developer mode on: right-click the channel, **Copy Channel ID**).

#### Overlay Functions

Scripts show **elements** on the overlay, made from **templates**, and play sounds. Without a connected overlay, these
functions work, but nothing shows or plays (`'overlay_connected'()` tells). The built-in templates are `alert` (a card
at the top with the `sparkle` asset), `banner` (along the bottom edge), `toast` (top right) and `big-text` (in the
middle); the Stage page shows them with their durations and lets you try them. An asset a template uses that doesn't
exist (any more) is left out, and the run gets a warning. The animations are `fade`, `pop`, `shake`, `none`
and `slide-in`/`slide-out` (from or to the left; also `-left`, `-right`, `-top`, `-bottom`, e.g. `slide-in-top`).

Each function also has a namespaced name (`overlay.show`, `overlay.hide`, `overlay.wait`, `overlay.persist`,
`overlay.connected`, `sound.play`; see [Built-in Functions](#built-in-functions)). Called bare or namespaced,
`overlay.hide`, `overlay.wait`, `overlay.persist` and `overlay.connected` return a `bool`, and `sound.play` returns
nothing.

- **`'overlay_show'(template)`**, **`(template, text)`**, **`(template, text, animation)`**,
  **`(template, text, animation, layer)`** – Shows an element and returns its **handle** right away (without waiting
  for the animation). The text replaces `{text}` in the template. Without an animation (or with `''`), it enters with
  the template's. Without a layer, it shows on the layer the "Overlay" sounds are put on (Stage page), or above every
  layer. The element **leaves when the script ends** (with the template's exit animation), unless it is persistent.
- **`'overlay_wait'(handle)`**, **`(handle, milliseconds)`** – Waits until the element has entered and then shown for
  its template's duration (or the milliseconds given). Returns `'true'`, or `'false'` right away if it doesn't show.
  The bot times this itself (the overlay doesn't report back), and it doesn't count against the script timeout.
- **`'overlay_hide'(handle)`**, **`(handle, animation)`** – Lets the element leave. Returns `'true'`, or `'false'`
  if it doesn't show (any more).
- **`'overlay_persist'(handle)`** – Keeps the element after the script has ended, also when the bot restarts, until a
  script hides it or it is removed on the Stage page. Returns `'true'` or `'false'`.
- **`'overlay_connected'()`** – `'true'` if an overlay is connected (the Stage page's preview doesn't count).
- **`'sound_play'(sound)`** – Plays a sound asset (Assets page, e.g. `'chime'`) on the layer the "Overlay" sounds are
  routed to (or straight into the master). Returns `''`. A sound that doesn't exist plays nothing, and the run gets a
  warning.

```
// An event script for follows
LET card = overlay.show('alert', 'Thanks for the follow, ' + event().user.name + '!');
sound.play('chime');
overlay.wait(card);   // the alert's 5 seconds; it leaves when the script ends
```

In test runs, the result lists what would show and play, without waiting; fake events run on stream and replays
show and play for real.

#### Text Functions

- **`text.check(text)`** – Checks the text against the terms of the text moderation (see below). Returns
  `'allowed'`, `'blocked'` or `'uncertain'` (it may contain a blocked term, and a moderator should decide).
- **`text.clean(text)`** – Removes links and noise (long runs of digits or symbols), like before reading a text out
- **`text.language(text)`** – Guesses the language of the text: `'en'` or `'de'`, the languages TTS reads

#### Reward Script Functions

Reward scripts run when a viewer redeems a channel point reward: they are scripts with a reward trigger. The
broadcaster creates them in the admin area under **Scripts** (filter "Rewards", also at `/admin/reward-scripts`; after
connecting the channel under **Twitch Channel**): each one is a reward on Twitch plus its script. The bot creates the reward hidden and keeps it up to date when it is saved. Changes made in the Twitch dashboard
are shown there; visibility and pausing are taken over, other changes can be taken over or overwritten. Twitch doesn't
let the bot set reward images, so upload them in the Twitch dashboard. A reward script's stores belong to it alone.
When a viewer redeems a reward, the bot runs its script and tells Twitch the outcome. A refund is announced in chat
with its reason (translation `REWARD_REDEMPTION_REFUNDED`); a script that fails before deciding is refunded. Redemptions
the bot missed (e.g. while it was offline) are refunded after 10 minutes. The page lists recent redemptions, which are
kept for 30 days; the list (also on the moderators' dashboard) updates live as redemptions come in and change. Receiving redemptions needs the EventSub webhook (production only), like the live notifications.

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
try a text. `'tts_say'` checks every text itself, too, whatever the reward's settings are.

The channel's own moderation on Twitch counts as well. A text the bot's terms allow, but that Twitch's AutoMod would
hold (with the channel's AutoMod settings), waits for a moderator too (needs `moderation:read`; not asked for fake
redeems and the "try a text" box). AutoMod can only be asked a few times a minute: when that limit is reached or Twitch
doesn't answer within 5 seconds, only the bot's terms apply, and the log says so. The **Text Moderation** page imports
the channel's blocked terms from Twitch (needs `moderator:read:blocked_terms`) as blocking terms, marked "Twitch" (a
`*` at the start or end matches anywhere in a word; terms with a `*` inside are skipped). Importing again adds the new
ones and removes the ones that are gone on Twitch; terms that were on the list already keep their settings.

These functions are only available in reward scripts (scripts whose triggers are all rewards); saving a script with
another trigger that calls one of them fails. `'tts_say'` is also available in
[event scripts](#event-script-functions).

- **`redeem.user()`**, **`redeem.user_login()`** – Display name and login of the viewer
- **`redeem.input()`** – The text the viewer entered (empty if the reward takes no input), cleaned up as the
  reward's settings say (e.g. without links)
- **`redeem.input_raw()`** – The text exactly as the viewer entered it
- **`redeem.reward()`**, **`redeem.cost()`** – Title and cost of the reward (the cost is a `number`)
- **`tts.say(text)`**, **`tts.say(text, language)`** – Reads the text out on the overlay and waits until it
  has been played. The language (`'en'` or `'de'`) is detected if left out. Returns `'played'`, `'failed'`,
  `'rejected'` (e.g. empty or too long text, or too many texts waiting), `'skipped'` (a moderator skipped it on the
  TTS queue page, or TTS is off), or, without reading anything out,
  `'blocked'` or `'uncertain'` if the text contains or may contain a blocked term. Texts a moderator allowed count as
  allowed, also as part of a longer text.
- **`text.review(text)`** – Asks a moderator whether the text may be used (in chat, like above) and waits for
  the decision: `'allowed'`, `'refused'`, `'timeout'` (after 10 minutes) or `'withdrawn'` (TTS was turned off
  meanwhile). Only the reward script itself may call it.
- **`redeem.fulfill()`** – Marks the redemption as fulfilled. Returns nothing (`''` when quoted).
- **`redeem.refund(reason)`** – Refunds the channel points. Returns nothing (`''` when quoted).

A reward script must call `redeem.fulfill()` or `redeem.refund(reason)` (in any of their forms) **exactly once on
every path**: in an `IF`, either both branches decide or neither does. This is checked when the script is saved, so
these calls can't be inside `WHILE`, `for`, `fold` or `sort`, and must be written with their literal name. Scripts called by a reward script (and code run with `!`) can't call them, but can use the other
functions above. Waiting for `'tts_say'` doesn't count against the script timeout.

New rewards start with this script and the description "Your text is read out by a computer voice.": reading the
viewer's name first makes clear who wrote the text and that a computer voice reads it (the license of the TTS model
asks for that).

```
LET language = text.language(redeem.input());
LET says = language == 'de' ? ' sagt: ' : ' says: ';
LET result = tts.say(redeem.user() + says + redeem.input(), language);
IF result == 'played' {
    redeem.fulfill();
} ELSE {
    redeem.refund('Sorry, that did not work (' + result + ').');
}
```

A script that builds its own text can ask a moderator when the check isn't sure:

```
LET question = 'Today\'s question: ' + redeem.input();
LET verdict = text.check(question);
LET decision = verdict == 'uncertain' ? text.review(question) : verdict;
IF decision == 'allowed' {
    chat.send(question);
    redeem.fulfill();
} ELSE {
    redeem.refund('Not allowed (' + decision + ').');
}
```

**Testing.** The editor's **Test** section redeems the reward as a viewer would, with the script in the editor (saved or
not), and shows what would happen: the checks of the viewer's text, chat messages, texts read out (synthesized, so you
can listen to them, but not played on stream), what `'tts_say'` returned, changes of stored values, errors with their
line, and whether the redemption is fulfilled or refunded. Nothing happens on Twitch or on stream, and stored values
stay as they are. You choose what a moderator would decide if one is asked. Only one test runs at a time, since
synthesizing competes with the texts read out on stream.

**Moderator controls.** Moderators (and the broadcaster) can stop TTS in the chat:

- `!tts off` stops the text being read out, and the texts waiting to be read out get `'skipped'`. Redemptions of TTS
  rewards that wait for a moderator are refunded. The TTS rewards are paused on Twitch, so viewers can't redeem them
  meanwhile; a redemption that still comes in is refunded. A **TTS reward** is a reward whose script calls `'tts_say'`.
- `!tts on` turns TTS on again and resumes the rewards the bot paused. Rewards you paused yourself stay paused.

The **Scripts** page (filter "Rewards") has the same switch. TTS stays off after the bot restarts.

**TTS queue.** The page `/moderation/tts` (for moderators and the broadcaster, see
[Moderator Area](#moderator-area)) shows live what is
read out, what waits, the texts that wait for a moderator's decision, and what was read out recently. Moderators can skip
the text being read out or remove a waiting one: its `'tts_say'` returns `'skipped'`, and the script decides (the script
above refunds). The buttons act on exactly the text they belong to, so the stream delay doesn't matter: if the text has
ended meanwhile, nothing is skipped. That's also why there is no chat command for skipping. The page has the TTS switch
as well.

#### Event Script Functions

Event scripts run when something happens on the channel: they are scripts with Twitch event triggers. The broadcaster
adds them in the admin area under **Scripts** (filter "Twitch events"): a name (lowercase; it can't be changed, since
the script's stores belong to it), the events it reacts to, and the code. Every event the bot receives is recorded in
the [Event Log](#event-log), and every script with a trigger for its kind runs in the background, independently of the others, with the same limits as other scripts (see [Limits](#limits)).
The script's output is **not** sent to the chat (use `'chat_send'`); it is shown in the Event Log, with errors and
their line.

**Late events don't run scripts.** An event that Twitch sent more than 30 seconds ago (e.g. delivered again after the
bot was offline or restarted) is recorded as "Skipped (late)", since an alert for something that happened minutes ago
would only confuse the stream. Events that were recorded before never run scripts again.

This function is only available in event scripts (scripts whose triggers are all Twitch events):

- **`event()`** – The event as a `TwitchEvent` record with the fields below, e.g. `event().kind`,
  `event().user.name` or `event().bits`. Every event has every field; fields that don't apply to its kind are empty:
  `''`, `0` or `false` (and the empty viewer, whose fields are all `''`). Numbers are `number`s and flags `bool`s.

| Field | Kinds | Meaning |
|---|---|---|
| `kind` | all | The kind of event: `'follow'`, `'subscribe'`, `'resub_message'`, `'gift_subs'`, `'cheer'`, `'raid'`, `'hype_train_begin'`, `'hype_train_progress'`, `'hype_train_end'`, `'stream_online'` or `'stream_offline'` |
| `timestamp` | all | When Twitch sent the event (Unix timestamp) |
| `user` | follows, subs, resubs, gift subs, cheers, raids | The viewer who caused the event (the raiding broadcaster for raids), a `Viewer`; empty for anonymous gifts and cheers, hype trains and online/offline |
| `is_anonymous` | gift subs, cheers | Whether the gift or cheer is anonymous |
| `amount` | resubs, gift subs, cheers, raids | The main number: months, gifted subs, bits or raiders |
| `tier` | subs, resubs, gift subs | 1, 2 or 3 (Prime subs are tier 1) |
| `is_gift` | subs | Whether the sub was gifted (a gift bomb sends one per recipient) |
| `message` | resubs, cheers | The viewer's text without links and noise (may be empty) |
| `message_raw` | resubs, cheers | The viewer's text as they wrote it |
| `months`, `streak_months`, `duration_months` | resubs | Months in total, in a row (0 if not shared), paid for at once |
| `gift_count`, `cumulative_gift_count` | gift subs | Subs gifted now, and in the channel so far (0 if anonymous or not shared) |
| `bits` | cheers | The bits cheered |
| `viewers` | raids | The raiders |
| `level`, `points`, `train_type`, `is_shared_train` | hype trains | Level, points in total, `'regular'`/`'golden_kappa'`/`'treasure'`, shared with other channels |
| `progress`, `goal`, `expires_at` | hype train begin/progress | Points at the level, needed for the next one, when it ends without more |
| `all_time_high_level`, `all_time_high_points` | hype train begin | The channel's records |
| `started_at` | hype trains, stream online | When the hype train or the stream started (Unix timestamp) |
| `ended_at`, `cooldown_ends_at` | hype train end | When it ended, and when the next one can start (Unix timestamps) |
| `stream_type` | stream online | `'live'`, `'playlist'`, `'watch_party'`, `'premiere'` or `'rerun'` |

A **`Viewer`** record has the fields `key` (`'twitch:'` and the user ID; the same viewer always has the same key),
`platform` (`'twitch'`), `id` (the Twitch user ID), `login`, `name` (the display name) and `level` (`'viewer'` for
the viewers of events).

The older forms still work, but are no longer offered in the block editor: **`event_type()`** (`event().kind`),
**`event_user()`** and **`event_user_login()`** (`event().user.name` and `event().user.login`), and
**`event_field(name)`**, which returns a field as text (numbers as whole numbers, flags as `true`/`false`; the user
as the fields `user`, `user_login` and `user_id`).

Event scripts can read texts out with **`'tts_say'`** (see [Reward Script Functions](#reward-script-functions)). The
viewer's texts of resubs and cheers are viewer texts like a reward's text: `'tts_say'` checks every text against the
blocked terms of the **Text Moderation** page and returns `'blocked'` or `'uncertain'` without reading it out. Event
scripts can't ask a moderator (`'moderator_review'`), so a text that may contain a blocked term isn't read out.

```
LET e = event();
LET who = e.user.name;
LET thanks = e.kind == 'cheer' ? 'Thanks for the ' + #e.bits + ' bits, ' + who + '!'
    : 'Thanks for the resub, ' + who + '!';
chat.send(thanks);
LET result = e.message == '' ? 'nothing' : tts.say(who + ' says: ' + e.message);
```

An event script with a `stream_offline` trigger can say goodbye on Discord (with a channel named `announcements` on
the **Discord Channels** page):

```
LET result = discord.send('announcements', 'The stream is over. Thanks for watching, see you next time!');
PRINT result;  // 'sent', 'unknown_channel' or 'failed', in the Event Log
```

### Limits

Many scripts can run at the same time without slowing down the rest of the bot (chat, TTS, overlay):

- **Time limit** (General Settings, default 30 s): the time a script runs by itself. Waiting for effects (e.g. for
  `'tts_say'` to be played, or for a moderator) has its own limit of 15 minutes.
- **Steps** (General Settings, default 200,000): a script run, together with the scripts it calls and the code it runs
  with `!`, may take this many steps. A step is a statement, an iteration of a list comprehension or `fold`, a
  comparison of `sort` with a custom comparison, a check of a `WHILE` condition, an element of a list that a range, `+` on lists or the default `sort`
  creates, and the statements of called scripts. A script that takes more steps (e.g. a very large list) stops with an
  error. Unlike the time limit, the number of steps doesn't depend on how busy the bot is.
- **Call depth:** scripts and functions may call each other (or run code with `!`) at most 32 levels deep, so that an
  endless recursion stops with a clear error.
- **Taking turns:** every 20 steps a running script lets the rest of the bot run, so a long loop doesn't block it.
- **Running at the same time:** at most 3 script runs compute at the same time; further runs wait for their turn
  (first come, first served). A script that waits for an effect (e.g. for its TTS) doesn't count, since waiting costs
  nothing. Waiting for a turn counts as waiting, not against the time limit.

These values were tuned with the benchmark in [`tools/script-bench/`](tools/script-bench/README.md).

---

### Complete Example Scripts

#### Counter Command

```
STORE count = 0;
count = count + 1;
PRINT 'This command has been used ';
PRINT count;
PRINT ' times!';
```

#### Greeter with Parameters

```
PARAMS name;
PRINT 'Hello, ';
PRINT 'upper'(name);
PRINT '! Welcome to the stream!';
```

#### List Processing

```
PARAMS numbers;
LET num_list = for split(numbers, ',') as n yeet $'trim'(n);
LET sum = fold num_list as 0, acc, n with acc + n;
LET avg = sum / $'length'(num_list);
PRINT 'Sum: ';
PRINT sum;
PRINT ' | Average: ';
PRINT 'round'(avg);
```

Invocation: `!average 10, 20, 30, 40`  
Output: `Sum: 100 | Average: 25`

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
│   ├── scripting_engine/   # Custom language parser/interpreter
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
- **Scripting Engine** – Full lexer/parser/interpreter for custom language
- **Broadcaster** – System for posting messages repeatedly at a specified interval

### Backups

The deployed instance is backed up weekly (and before every deploy) into an encrypted ZIP file that
is uploaded to OneDrive. See [deploy/backup/README.md](deploy/backup/README.md) for installation and
restore instructions.

---

## License

MIT license. See [LICENSE.txt](LICENSE.txt) for details.

