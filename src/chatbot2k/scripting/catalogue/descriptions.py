"""What each built-in function and method does (#663): the texts of the code editor's hover help and completion, and of
the README's tables of built-ins (`chatbot2k.scripting.catalogue.readme` writes those from here, so the two can't drift
apart).

Every entry of `functions` and `methods` has a description; a unit test fails if one is missing or if a description
names a built-in that doesn't exist. Texts are Markdown with code in backticks only (the editor shows backticks as code
and nothing else). They describe what the implementation (`chatbot2k.scripting.builtins`) does; the flags (waits,
effect), the trigger rules and the signature are shown next to them, so they don't repeat those. `example` is a short
line of code where one helps.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.functions import ALL_TRIGGERS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.triggers import TriggerClass


@final
@dataclass(frozen=True, slots=True)
class Description:
    text: str
    example: Optional[str] = None


_D = Description

# Namespace functions and free built-ins, by qualified name (`chat.send`, `log`).
FUNCTION_DESCRIPTIONS: Final[Mapping[str, Description]] = {
    # `chat`.
    "chat.send": _D(
        "Sends a chat message right away, to the chat the run belongs to (the command's, otherwise Twitch). A run tree "
        + "may send at most 5 messages with `chat.send`, `chat.reply` and `discord.send` together; more fail the run."
    ),
    "chat.reply": _D(
        "Answers the chat message that started the run, in its chat (as a reply where the platform supports it). "
        + "Counts against the same limit of 5 messages as `chat.send`."
    ),
    "chat.wait": _D(
        "Waits for the first matching chat message after the call, or `none` after the timeout (at most 10 minutes). "
        + "Plain patterns match whole words, case-insensitive; a pattern starting with `!` matches the first word, an "
        + "empty pattern every message. `from`: only that user's messages. Test previews get `none` at once.",
        'let answer = chat.wait("yes", 30s);',
    ),
    "chat.collect": _D(
        "Collects the matching chat messages until the timeout (at most 10 minutes), one per user (their first), in "
        + "the order they arrived. Patterns as for `chat.wait`. Test previews get `[]` at once."
    ),
    "chat.wait_regex": _D(
        "Like `chat.wait`, with a regular expression that may match anywhere in the message (case-insensitive)."
    ),
    "chat.collect_regex": _D(
        "Like `chat.collect`, with a regular expression that may match anywhere in the message (case-insensitive)."
    ),
    "chat.messages_since": _D("The number of Twitch chat messages of all users since `time` (planned)."),
    "chat.top_chatters": _D("The users with the most chat messages in the current or last stream (planned)."),
    # `discord`.
    "discord.send": _D(
        "Posts to a Discord channel right away. `channel` is a name configured on the Discord Channels page. Texts "
        + "longer than 2,000 characters are cut; mentions only notify if the channel allows pings. Shares the limit "
        + "of 5 messages with `chat.send`. Test previews don't post and return `Sent` for a configured channel.",
        'discord.send("announcements", "We are live!");',
    ),
    # `tts` and `text`.
    "tts.say": _D(
        "Reads the text out on the overlay and waits until it has been played. Without `language`, it is detected. "
        + "A text that contains or may contain a blocked term isn't read out (`Blocked`, `Uncertain`); `Skipped` "
        + "if a moderator skipped it or TTS is off, `Rejected` if it is empty, too long or too many texts wait."
    ),
    "tts.prepare": _D(
        "Synthesizes the text now, without reading it out, and returns it with its length, to be played as part of a "
        + "scene (`overlay.speech`). The text is moderated like in `tts.say`: a text that contains or may contain a "
        + "blocked term, an empty or too long one, and any text while TTS is off gives a speech that isn't `ready` "
        + "and lasts `0s`. Texts are cached for a while, so preparing the same text again is quick.",
        'let speech = tts.prepare("{user} says: {event.message}");',
    ),
    "text.check": _D(
        "Checks the text against the terms of the Text Moderation page: `Allowed`, `Blocked` or `Uncertain`."
    ),
    "text.clean": _D("The text without links and noise (long runs of digits or symbols)."),
    "text.language": _D("Guesses the text's language: `Language::En` or `Language::De`, the languages TTS reads."),
    "text.review": _D(
        "Asks a moderator in chat to allow the text and waits for the decision: `Allowed`, `Refused`, `Timeout` "
        + "(after 10 minutes) or `Withdrawn` (TTS was turned off meanwhile). An allowed text then passes the "
        + "moderation of this run (e.g. in `tts.say`)."
    ),
    # `overlay` and `sound`.
    "overlay.show": _D(
        "Shows an element made from a template and returns its handle right away. `text` replaces `{text}` in the "
        + "template. Without `animation` it enters with the template's; without `layer` it shows on the layer the "
        + "Overlay sounds use (or above every layer). The element leaves when the run ends, unless it is persistent. "
        + "A missing template shows nothing and adds a warning.",
        'let card = overlay.show("alert", "Thanks for the follow!");',
    ),
    "overlay.show_texts": _D(
        "Like `overlay.show`, but fills the template's text slots by name. A slot without a text stays empty; a name "
        + "the template has no slot for adds a warning.",
        'overlay.show_texts("alert", ["title": "Raid!", "name": raider.name]);',
    ),
    "overlay.hide": _D(
        "Lets the element leave (with its template's exit animation, or `animation`, a `SlideOut` or a preset); "
        + "`false` if it doesn't show (any more)."
    ),
    "overlay.wait": _D(
        "Waits until the element has entered and shown for its template's duration (or `duration`, at most 60 "
        + "seconds); `false` at once if it doesn't show. Test previews don't wait."
    ),
    "overlay.persist": _D(
        "Keeps the element after the run, also when the bot restarts, until a script hides it or it is removed on the "
        + "Stage page; `false` if it doesn't show."
    ),
    "overlay.connected": _D("Whether an overlay is connected (the Stage page's preview doesn't count)."),
    "overlay.node": _D(
        "A scene item that times the template's node with this `id`: it shows from `start` (its entrance and tweens "
        + "count from there, a GIF or video starts playing there). With `end`, its exit ends exactly at `end` and it's "
        + "gone afterwards; without, it stays until the scene's outro.",
        'overlay.node("el_confetti", title_end, title_end + 3s)',
    ),
    "overlay.sound": _D(
        "A scene item that plays a sound asset (by its ID) at `start` (`volume` 0.0 to 1.0, default 1.0). Its `end` is "
        + "known if the asset's length was measured (`overlay.asset_length`).",
        'overlay.sound("cheer", "as_chime", 400ms)',
    ),
    "overlay.speech": _D(
        "A scene item that plays a prepared speech (`tts.prepare`) at `start`, in the TTS channel of the mixer. A "
        + "speech that isn't `ready`, and `none`, play nothing.",
        'overlay.speech("tts", speech, sound_end - 300ms)',
    ),
    "overlay.play": _D(
        "Plays a `Scene` on the overlay and returns once it has ended: the template's nodes and the audio items as "
        + "the scene times them; at `outro_start` the element is hidden (the exits of the nodes without an end "
        + "play), and it's removed once everything is over. The overlay plays it on its own clock, frame-accurately. "
        + "Items for nodes the template doesn't have, and missing sounds, add a warning. Test previews don't wait.",
        'overlay.play(Scene { template: "card", texts: [:], items: [], outro_start: 4s, layer: none });',
    ),
    "overlay.asset_length": _D(
        "How long an asset plays: a sound's or a video's length, one loop of a GIF, as measured on upload. `none` if "
        + "the asset doesn't exist or has no length (images, fonts, still GIFs). Assets are referred to by their IDs.",
        'let cheer_end = 400ms + (overlay.asset_length("as_chime") ?? 0s);',
    ),
    "sound.play": _D(
        "Plays a sound asset (Assets page; by its ID, which completion inserts for its name) on the layer the Overlay "
        + "sounds use. A missing asset, or one that isn't a sound, plays nothing and adds a warning.",
        'sound.play("as_chime");',
    ),
    "sound.clip": _D(
        "Plays a soundboard clip on the Soundboard sounds' layer, also while the soundboard is off and without "
        + "cooldowns. A missing clip plays nothing and adds a warning."
    ),
    # `store`.
    "store.add": _D(
        "Adds `amount` to an `Int` or `Float` store (or per-user entry) atomically and returns the new value.",
        "store.add(points[user], 5);",
    ),
    "store.push": _D(
        "Appends `value` to a list store atomically, dropping the oldest entries beyond `max_length`.",
        "store.push(recent, user.name, 10);",
    ),
    "store.update": _D(
        "Changes a store's value with a lambda (pure: no waiting, no effects) atomically and returns the new value.",
        "store.update(stats, |s| Stats { wins: s.wins + 1, ..s });",
    ),
    "store.reset": _D("Sets a store back to its initial value; a per-user entry is removed."),
    "store.top": _D(
        "The `count` highest values of a per-user store, highest first (ties by the user's key), as entries with "
        + "`user` and `value`.",
        'for entry in store.top(points, 3) { chat.send("{entry.user.name}: {entry.value}"); }',
    ),
    # `signal` and `scripts`.
    "signal.send": _D("Wakes every run that waits for the signal right now. A signal nobody waits for is lost."),
    "signal.wait": _D("Waits until the signal is sent: `true`, or `false` after the timeout."),
    "scripts.call": _D(
        'Runs the script with this name (only scripts with the "called by scripts" trigger and without command '
        + "arguments) and waits for its result. With a fixed name, write `scripts.<name>(…)` instead.",
    ),
    # `time` and `random`.
    "time.now": _D("The current time."),
    "time.since": _D("The time passed since `t` (`time.now() - t`)."),
    "time.wait": _D(
        "Pauses the run (a negative duration counts as 0). Waiting doesn't count against the time limit. Test "
        + "previews don't wait.",
        "time.wait(5s);",
    ),
    "time.from_unix": _D("The time `seconds` after 1970-01-01 00:00 UTC (a Unix timestamp)."),
    "random.int": _D("A random whole number from `min` to `max`, both included; `min > max` fails the run."),
    "random.float": _D("A random number from `min` to `max`."),
    "random.choice": _D("A random element of the list, or `none` for an empty list."),
    "random.shuffle": _D("A shuffled copy of the list."),
    "random.chance": _D(
        "`true` with probability `p` (0 never, 1 always).", 'if random.chance(0.1) { chat.send("Lucky!"); }'
    ),
    # `lane` and `stream`.
    "lane.busy": _D(
        "Whether a run is running or waiting in the lane (the script's own lane, too). Lanes no script uses are never "
        + "busy."
    ),
    "lane.last_finished": _D("When the last run in the lane finished, or `none` (planned)."),
    "stream.live": _D("Whether the stream is live."),
    "stream.summary": _D("A summary of the current or last stream (planned)."),
    # `obs` and `raid` (placeholders).
    "obs.scene": _D("Switches OBS to the scene (planned: returns `ObsResult::NoOverlay` for now)."),
    "obs.current_scene": _D("The current scene in OBS, or `none` (planned: always `none` for now)."),
    "obs.source_visible": _D(
        "Shows or hides a source in a scene in OBS (planned: returns `ObsResult::NoOverlay` for now)."
    ),
    "obs.stop_stream": _D("Stops the stream in OBS (planned: returns `ObsResult::NoOverlay` for now)."),
    "raid.start": _D(
        "Starts a raid on the channel of `target` (planned). `NotAllowed` unless the broadcaster started the run."
    ),
    "raid.cancel": _D("Cancels the pending raid (planned). `NotAllowed` unless the broadcaster started the run."),
    # `run`.
    "run.caller": _D(
        "Who started the run: the chatter, the redeeming viewer, the event's user (`none` for anonymous gifts and "
        + "cheers, hype trains and stream events), or the broadcaster for the Run button and daemons. Called and "
        + "spawned runs inherit it."
    ),
    "run.origin": _D(
        "How the run started: `RunOrigin::Live`, `Replay` (Event Log), `TestPreview`, `TestOnStream` or `RunButton`."
    ),
    # `users`.
    "users.twitch": _D("A Twitch account by login (`@` is ignored), or `none` if there is none."),
    "users.known": _D(
        "A user the bot knows, by login or display name (`@` is ignored), on `platform` (the platform of the run's "
        + "trigger if left out), or `none`."
    ),
    "users.is_twitch_moderator": _D(
        "Whether the user is a moderator of the Twitch channel (the broadcaster counts): from the chat badges, "
        + "otherwise asked on Twitch."
    ),
    "users.is_vip": _D(
        "Whether the user is a VIP of the Twitch channel: from the chat badges, otherwise asked on Twitch."
    ),
    "users.is_subscriber": _D(
        "Whether the user subscribes to the Twitch channel: from the chat badges, otherwise asked on Twitch."
    ),
    "users.sub_tier": _D("The user's subscription tier (1, 2 or 3), or `none` if not subscribed."),
    "users.sub_months": _D(
        "The months the user has subscribed, from the badges of their chat messages (known for 24 hours), or `none`."
    ),
    "users.is_founder": _D("Whether the user has the founder badge, from their chat messages."),
    "users.follow_age": _D("How long the user has followed the Twitch channel, or `none` if not following."),
    "users.account_age": _D("How old the user's Twitch account is, or `none` without a Twitch account."),
    "users.chat_messages": _D("The user's chat messages while the stream was live, all-time total."),
    "users.streams_chatted": _D("The number of streams in which the user chatted, all-time total."),
    "users.has_discord_role": _D("Whether the user has the role with this ID on the Discord server."),
    "users.is_discord_admin": _D("Whether the user is an administrator of the Discord server."),
    "users.discord_member_since": _D(
        "How long the user has been a member of the Discord server, or `none` if not a member."
    ),
    "users.is_booster": _D("Whether the user boosts the Discord server."),
    "users.is_linked": _D("Whether the user's Twitch and Discord accounts are linked."),
    "users.hand_picked": _D("Whether the user is on the role's member list (only in role rules)."),
    # `log`.
    "log": _D(
        "Writes a line to the run's log: the test result, the Event Log, or the bot's log. Never in chat. Show a "
        + "value's details with `{x:?}`.",
        'log("points: {points:?}");',
    ),
}

# Methods, by receiver type name and method name (`String.length`, `List.sum`).
METHOD_DESCRIPTIONS: Final[Mapping[str, Description]] = {
    # `String`.
    "String.length": _D("The number of characters (code points)."),
    "String.is_empty": _D('Whether the text is `""`.'),
    "String.upper": _D("The text in uppercase."),
    "String.lower": _D("The text in lowercase."),
    "String.trim": _D("The text without whitespace at the start and end."),
    "String.trim_start": _D("The text without whitespace at the start."),
    "String.trim_end": _D("The text without whitespace at the end."),
    "String.contains": _D("Whether `part` occurs in the text (case-sensitive)."),
    "String.starts_with": _D("Whether the text starts with `prefix`."),
    "String.ends_with": _D("Whether the text ends with `suffix`."),
    "String.replace": _D("The text with every occurrence of `old` replaced by `new`."),
    "String.split": _D(
        "The parts between the separators. The default splits at runs of whitespace and drops empty parts; an empty "
        + "separator fails the run (use `chars()`).",
        'let words = "a b  c".split();  // ["a", "b", "c"]',
    ),
    "String.substring": _D(
        "The characters from `start` up to (not including) `end`, or to the end. Indices outside the text are moved "
        + "to its ends.",
        '"stream".substring(0, 3)  // "str"',
    ),
    "String.char_at": _D("The character at `index` (from 0), or `none` outside the text."),
    "String.chars": _D("The characters (code points) as a list."),
    "String.index_of": _D("The index of the first occurrence of `part`, or `none`."),
    "String.repeat": _D('The text `count` times in a row (`""` for 0 or less).'),
    "String.matches": _D(
        "Whether the regular expression matches anywhere in the text (case-sensitive; `(?i)` ignores case)."
    ),
    # `Int`.
    "Int.abs": _D("The number without its sign."),
    "Int.min": _D("The smaller of the number and `other`."),
    "Int.max": _D("The larger of the number and `other`."),
    "Int.clamp": _D("The number limited to `low` … `high`.", "amount.clamp(1, 100)"),
    "Int.pow": _D("The number to the power of `exponent`; a negative exponent fails the run."),
    # `Float`.
    "Float.abs": _D("The number without its sign."),
    "Float.min": _D("The smaller of the number and `other`."),
    "Float.max": _D("The larger of the number and `other`."),
    "Float.clamp": _D("The number limited to `low` … `high`."),
    "Float.pow": _D("The number to the power of `exponent`."),
    "Float.sqrt": _D("The square root; a negative number fails the run."),
    "Float.round": _D("The nearest whole number (halves to the even one, `2.5` becomes `2`)."),
    "Float.floor": _D("The nearest whole number below or equal."),
    "Float.ceil": _D("The nearest whole number above or equal."),
    "Float.to_fixed": _D("The number as text with exactly `digits` decimals.", "average.to_fixed(2)"),
    # `Duration` and `Timestamp`.
    "Duration.total_ms": _D("The duration in whole milliseconds."),
    "Duration.total_seconds": _D("The duration in seconds."),
    "Duration.min": _D("The shorter of the two durations.", "let first_end = sound_end.min(speech_end);"),
    "Duration.max": _D(
        "The longer of the two durations, e.g. the end of whatever ends last.", "let outro = intro.max(speech_end);"
    ),
    "Timestamp.format": _D(
        "The time as text in UTC, written with Python's `strftime` codes.", 'time.now().format("%H:%M")'
    ),
    "Timestamp.unix": _D("Whole seconds since 1970-01-01 00:00 UTC (a Unix timestamp)."),
    # `List<T>`.
    "List.length": _D("The number of elements."),
    "List.is_empty": _D("Whether the list has no elements."),
    "List.get": _D("The element at `index` (from 0), or `none` outside the list (`xs[i]` fails the run there)."),
    "List.first": _D("The first element, or `none` for an empty list."),
    "List.last": _D("The last element, or `none` for an empty list."),
    "List.contains": _D("Whether an element equals `x`."),
    "List.index_of": _D("The index of the first element equal to `x`, or `none`."),
    "List.map": _D("A list of `f`'s result for each element.", "names.map(|n| n.upper())"),
    "List.filter": _D("The elements for which `f` is `true`.", "numbers.filter(|n| n > 0)"),
    "List.fold": _D(
        "Combines the elements from the first to the last, starting with `initial`.",
        "numbers.fold(0, |sum, n| sum + n)",
    ),
    "List.any": _D("Whether `f` is `true` for at least one element."),
    "List.all": _D("Whether `f` is `true` for every element (`true` for an empty list)."),
    "List.find": _D("The first element for which `f` is `true`, or `none`."),
    "List.count": _D("The number of elements for which `f` is `true`."),
    "List.sort_by": _D(
        "The elements sorted by `less` (whether the first argument comes before the second); keeps the order of equal "
        + "elements.",
        "entries.sort_by(|a, b| a.amount > b.amount)",
    ),
    "List.sort_by_key": _D(
        "The elements sorted by the key `key` gives for each, ascending; keeps the order of equal keys.",
        "users.sort_by_key(|u| u.name)",
    ),
    "List.reverse": _D("The elements in reverse order."),
    "List.take": _D("The first `n` elements (fewer if the list is shorter)."),
    "List.skip": _D("The elements after the first `n`."),
    "List.slice": _D(
        "The elements from `start` up to (not including) `end`, or to the end. Indices outside the list are moved to "
        + "its ends."
    ),
    "List.with": _D("A copy with the element at `index` replaced by `value`; an index outside the list fails the run."),
    "List.distinct": _D("The elements without repetitions (the first of equal elements, in order)."),
    "List.sort": _D("The elements sorted ascending (numbers, texts, durations or times)."),
    "List.min": _D("The smallest element, or `none` for an empty list (numbers, texts, durations or times)."),
    "List.max": _D("The largest element, or `none` for an empty list (numbers, texts, durations or times)."),
    "List.join": _D("The texts joined into one, with `separator` between them.", 'names.join(", ")'),
    "List.sum": _D("The sum of the numbers (0 for an empty list)."),
    # `Map<K, V>`.
    "Map.length": _D("The number of entries."),
    "Map.is_empty": _D("Whether the map has no entries."),
    "Map.get": _D("The value of `key`, or `none` (`m[key]` fails the run for a missing key).", "m.get(key) ?? 0"),
    "Map.has": _D("Whether the map has an entry for `key`."),
    "Map.keys": _D("The keys, in the order they were added."),
    "Map.values": _D("The values, in the order their keys were added."),
    "Map.with": _D("A copy with `key` set to `value` (a replaced value keeps its position)."),
    "Map.without": _D("A copy without the entry for `key`."),
    "Map.map_values": _D("A map with the same keys and `f`'s result for each value."),
    "Map.filter": _D("The entries for which `f` (given the key and the value) is `true`."),
    # `Option<T>`.
    "Option.is_some": _D("Whether there is a value (not `none`)."),
    "Option.is_none": _D("Whether it is `none`."),
    "Option.unwrap_or": _D("The value, or `default` for `none` (like `?? default`)."),
    "Option.unwrap": _D("The value; `none` fails the run."),
    "Option.map": _D("`f`'s result for the value, or `none` for `none`."),
    # `Range`.
    "Range.contains": _D("Whether `x` is in the range."),
    "Range.length": _D("The number of whole numbers in the range."),
    "Range.to_list": _D("The numbers of the range as a list, ascending."),
    "Range.rev": _D("The numbers of the range as a list, descending.", 'for i in (1..=3).rev() { log("{i}"); }'),
    # `User`.
    "User.is_broadcaster": _D(
        "Whether the user is the broadcaster (their Twitch account or the linked Discord account)."
    ),
    "User.has_role": _D(
        "Whether the user has the role, as its rule on the Roles page decides; a result that can't be known (Twitch "
        + "or Discord unreachable) fails the run."
    ),
}


# The trigger classes as the notes name them.
_TRIGGER_TEXTS: Final[Mapping[TriggerClass, str]] = {
    TriggerClass.COMMAND: "chat command",
    TriggerClass.CALLED: "called",
    TriggerClass.REWARD: "reward",
    TriggerClass.EVENT: "event",
    TriggerClass.CHAT_PATTERN: "chat pattern",
    TriggerClass.DAEMON: "daemon",
}


def _listing(texts: list[str]) -> str:
    return texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + " and " + texts[-1]


def restrictions(function: BuiltinFunction) -> list[str]:
    """Where a script may call `function`, as sentences (none if everywhere): its trigger rule (§6.5), "only in the
    script's own functions" and "may control OBS"."""
    notes: Final[list[str]] = []
    if function.triggers != ALL_TRIGGERS:
        missing: Final = ALL_TRIGGERS - function.triggers
        if len(missing) == 1:
            notes.append(f"Not in {_TRIGGER_TEXTS[next(iter(missing))]} scripts.")
        else:
            allowed: Final = [text for trigger, text in _TRIGGER_TEXTS.items() if trigger in function.triggers]
            notes.append(f"Only in {_listing(allowed)} scripts.")
    if function.own_functions_only:
        notes.append("Only in the script's own functions, not in libraries.")
    if function.needs_obs_permission:
        notes.append('Needs the script setting "May control OBS".')
    return notes
