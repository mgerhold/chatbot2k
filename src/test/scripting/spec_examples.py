"""The code examples of the language spec (`docs/scripting/redesign.md`, local-only), shared by the tests.

The spec is the test plan (§11.1): every example must lex, parse, check and, where it runs, behave as described.
"""

from typing import Final

GIVE_POINTS: Final = """\
// Settings: trigger: command !give; permission: moderator.

store points: per User Int = 0;

function main(target: User, amount: Int(1..=100)) {
    let total = store.add(points[target], amount);
    chat.reply("{target} now has {total} points (+{amount}).");
}
"""

TTS_REWARD: Final = """\
// Settings: trigger: reward "TTS".

function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;   // the only variant, so this pattern can't fail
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
"""

EVENT_ALERTS: Final = """\
// Settings: triggers: events follow, cheer, resub_message; run mode: queue, lane "alerts".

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
"""

EVENT_HISTORY_LIBRARY: Final = """\
// Library "event_history" (a script without triggers).

export enum Kind { Follow, Gift, Cheer, Raid }

export record Entry {
    user: String,
    kind: Kind,
    amount: Int,
    time: Timestamp,
}

export store entries: List<Entry> = [];
export signal entry_added;

const MAX_ENTRIES: Int = 10;

export function add(user: String, kind: Kind, amount: Int) {
    store.push(entries, Entry { user, kind, amount, time: time.now() }, MAX_ENTRIES);
    signal.send(entry_added);
}

export function describe(entry: Entry) ~> String {
    match entry.kind {
        Kind::Follow => "{entry.user} followed",
        Kind::Gift => "{entry.user} gifted {entry.amount} subs",
        Kind::Cheer => "{entry.user} cheered {entry.amount} bits",
        Kind::Raid => "{entry.user} raided with {entry.amount} viewers",
    }
}
"""

HISTORY_EVENTS: Final = """\
// Script "history_events". Settings: triggers: events follow, gift_subs, cheer, raid.

import event_history as history;

function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(event) => history.add(event.user.name, history.Kind::Follow, 0),
        Trigger::GiftSubs(event) => history.add(event.user?.name ?? "Anonymous", history.Kind::Gift, event.gift_count),
        Trigger::Cheer(event) => history.add(event.user?.name ?? "Anonymous", history.Kind::Cheer, event.bits),
        Trigger::Raid(event) => history.add(event.user.name, history.Kind::Raid, event.viewers),
    }
}
"""

LAST_EVENT: Final = """\
// Script "last_event". Settings: trigger: command !last.

import event_history;

function main() {
    let line = event_history.entries.last()?.describe() ?? "Nothing happened yet.";
    chat.reply(line);
}
"""

RAID_ALERT: Final = """\
// Script "raid_alert". Settings: trigger: event raid; run mode: queue, lane "alerts".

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
        sound.play("as_fireworks");
    }
}
"""

SHOUTOUT: Final = """\
// Script "shoutout". Settings: triggers: command !so, called by scripts; permission: moderator.

function main(target: User) {
    if target.platform != Platform::Twitch {
        chat.send("Shoutouts only work for Twitch users.");
        return;
    }
    chat.send("Go check out {target} at https://twitch.tv/{target.login}!");
}
"""

TRIVIA: Final = """\
// Script "trivia". Settings: trigger: command !trivia; permission: moderator.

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
"""

# The examples of the tour (§1.4), in order.
TOUR_EXAMPLES: Final = (
    GIVE_POINTS,
    TTS_REWARD,
    EVENT_ALERTS,
    EVENT_HISTORY_LIBRARY,
    HISTORY_EVENTS,
    LAST_EVENT,
    RAID_ALERT,
    SHOUTOUT,
    TRIVIA,
)

# The examples of the other sections, in order. Snippets that mix declarations and statements keep their declarations
# at the top level and have their statements wrapped in `function main() { … }`; `{ … }` placeholders become `{}`.
# Left out: §5.2's signature sketches (`arg1: T1, …`, `=> …`) and §6.2's built-in `record StoreEntry<T>`, which aren't
# code a script can contain.

INTERPOLATIONS: Final = """\
function main(user: User, count: Int, xs: List<Int>, entry: Entry) {
    chat.send("Hello {user}!");
    chat.send("{count} {if count == 1 { "sub" } else { "subs" }}");
    chat.send("Total: {xs.map(|x| x * 2).sum()}");
    chat.send("Debug: {entry:?}");
}
"""

RECORDS: Final = """\
record Entry {
    user: String,
    amount: Int,
    time: Timestamp,
}

function main() {
    let e = Entry { user: "cozy__wolf", amount: 1, time: time.now() };
    let bigger = Entry { amount: e.amount + 5, ..e };   // a changed copy
    chat.send("{e.user}: {e.amount} → {bigger.amount}");
}
"""

ENUMS: Final = """\
enum Mood {
    Happy,
    Sad(reason: String),
    Excited(level: Int, reason: String),
}

function main() {
    let m = Mood::Sad("Rain");
    let line = match m {
        Mood::Happy => "yay",
        Mood::Sad(reason) => "sad: {reason}",
        Mood::Excited(10, _) => "beside myself",
        Mood::Excited(7..=9, reason) => "very excited: {reason}",
        Mood::Excited(_, reason) => "excited: {reason}",
    };
    chat.send(line);
}
"""

OPTIONS: Final = """\
function find_winner(names: List<String>) ~> String? {
    if names.is_empty() { none } else { names[0] }   // names[0] is wrapped into Some
}

function main(names: List<String>) {
    if let winner = find_winner(names) {
        chat.send("Winner: {winner}");     // winner: String
    } else {
        chat.send("Nobody played.");
    }
}
"""

SHADOWING: Final = """\
function main(count: String) {
    let count = parse<Int>(count) ?? 1;   // a new `count: Int` hides the parameter
    let count = count.clamp(1, 10);
    chat.reply("{count}");
}
"""

TRIGGER_RECORDS: Final = """\
record CommandCall {
    name: String,          // the command as written, without "!", lowercase: "give"
    user: User,            // who sent it
    text: String,          // the whole message
    arguments: String,     // the text after the command name, as sent
    time: Timestamp,
}

record ScriptCall {
    script: String,        // the name of the calling script
    caller: User?,         // the caller of the calling run (the broadcaster for daemons)
}

record Redemption {
    user: User,            // the redeeming user
    reward: String,        // the reward's title
    cost: Int,             // channel points
    input: String,         // the user's text, cleaned as the reward's settings say ("" without input)
    input_raw: String,     // the text exactly as entered
    time: Timestamp,       // when it was redeemed
}

record ChatMessage {
    user: User,
    text: String,
    time: Timestamp,
}
"""

EVENT_RECORDS: Final = """\
record FollowEvent        { user: User, time: Timestamp }
record SubscribeEvent     { user: User, tier: Int, is_gift: Bool, time: Timestamp }
record ResubMessageEvent  {
    user: User, tier: Int,
    message: String,        // without links, noise and cheermotes; may be ""
    message_raw: String,
    months: Int,            // in total
    streak_months: Int?,    // none if the user doesn't share it
    duration_months: Int,   // paid for at once
    time: Timestamp,
}
record GiftSubsEvent      {
    user: User?,            // none: anonymous gift
    tier: Int,
    gift_count: Int,
    cumulative_gift_count: Int?,   // none if anonymous or not shared
    recipients: List<String>,      // display names (planned with #341; [] until then)
    time: Timestamp,
}
record CheerEvent         { user: User?, bits: Int, message: String, message_raw: String, time: Timestamp }
record RaidEvent          { user: User, viewers: Int, time: Timestamp }   // user: the raiding broadcaster
record HypeTrainBeginEvent {
    level: Int, points: Int, progress: Int, goal: Int,
    all_time_high_level: Int, all_time_high_points: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, expires_at: Timestamp, time: Timestamp,
}
record HypeTrainProgressEvent {
    level: Int, points: Int, progress: Int, goal: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, expires_at: Timestamp, time: Timestamp,
}
record HypeTrainEndEvent  {
    level: Int, points: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, ended_at: Timestamp, cooldown_ends_at: Timestamp, time: Timestamp,
}
record StreamOnlineEvent  { stream_type: StreamType, started_at: Timestamp, time: Timestamp }
record StreamOfflineEvent { time: Timestamp }

enum HypeTrainType { Regular, GoldenKappa, Treasure }
enum StreamType { Live, Playlist, WatchParty, Premiere, Rerun }
"""

COMMAND_ARGUMENTS: Final = """\
function main(target: User, length: Duration, reason: String?) { chat.reply("{target}: {length}, {reason ?? "-"}"); }
"""

MUTABLE_COMMAND_ARGUMENTS: Final = """\
function main(mutable amount: Int(1..=100), words: List<String>) {   // mutable is allowed on main, too
    amount += words.length();
    chat.reply("{amount}");
}
"""

ALERTS_LIBRARY: Final = """\
// library "alerts"
export record Card { title: String, text: String }
export const DEFAULT_TEMPLATE: Template = "alert";
export store shown_today: Int = 0;
export signal card_left;
export function show(card: Card) { helper(card.title); }
function helper(title: String) { log(title); }          // private
"""

IMPORTS: Final = """\
import alerts;
import timers as t;

function main() {
    t.last_any = time.now();
    signal.send(alerts.card_left);
}
"""

# Not in the spec: a library that §5.5's example imports as `t`.
TIMERS_LIBRARY: Final = """\
export store last_any: Timestamp? = none;
"""

STORES: Final = """\
store count: Int = 0;
store recent: List<history.Entry> = [];
store last_run: Map<String, Timestamp> = [:];
store points: per User Int = 0;
"""

SIGNALS: Final = """\
signal banner_landed;                 // declared; exportable from libraries

function main() {
    signal.send(banner_landed);           // wakes every run waiting for it right now
    let landed = signal.wait(banner_landed, 5s);   // Bool: false on timeout; counts as waiting
    if not landed { log("Nobody sent it in time."); }
}
"""

SPAWNS: Final = """\
function main(user: User) {
    spawn fireworks(3);              // own function
    spawn alerts.confetti();         // library function
    spawn tts.say("Raid!");          // a built-in: don't wait for it (its result is discarded)
    spawn scripts.shoutout(user);    // another script, in its own lane
}
"""

SCRIPT_CALLS: Final = """\
function main(target: User) {
    match scripts.shoutout(target) {              // waits until the run ends
        RunResult::Finished => {},
        other => log("The shoutout didn't run: {other:?}"),
    }
    spawn scripts.discord_reminder();             // doesn't wait; the RunResult is discarded
}
"""

BUILT_IN_USER: Final = """\
record User {
    key: String,         // platform + user ID, e.g. "twitch:123456" or "discord:9876543210"; stable
    platform: Platform,
    id: String,          // the platform's user ID
    login: String,       // login name ("" on Discord if unknown)
    name: String,        // display name
}

record ChatterCount { user: User, messages: Int }     // chat.top_chatters (#366, planned)
record StreamSummary {}                                // stream.summary (#363, planned; fields decided there)

record Speech { text: String, length: Duration, ready: Bool, id: String }       // tts.prepare (#683)
record SceneItem {                                                             // overlay.node/sound/speech (#683)
    rule: String, start: Duration, end: Duration?, sound: Asset?, speech: Speech?, volume: Float,
}
record Scene {                                                                 // overlay.play (#683)
    template: Template, texts: Map<String, String>, items: List<SceneItem>, outro_start: Duration, layer: Layer?,
}
"""

BUILT_IN_ENUMS: Final = """\
enum Platform { Twitch, Discord }
enum Language { En, De }
enum TtsResult { Played, Failed, Rejected, Skipped, Blocked, Uncertain }
enum CheckResult { Allowed, Blocked, Uncertain }
enum ReviewResult { Allowed, Refused, Timeout, Withdrawn }
enum DiscordResult { Sent, UnknownChannel, Failed }
enum ObsResult { Ok, Failed, NoOverlay }                   // (#361, placeholder)
enum RaidResult { Ok, NotAllowed, NotFound, NotLive, RateLimited, Failed }   // (#362, placeholder)
enum RunResult { Finished, Failed(error: String), Dropped(reason: String), Rejected(reason: String) }
enum Decision { Fulfill, Refund(reason: String) }        // returned by a reward script's main (#491)
enum RunOrigin { Live, Replay, TestPreview, TestOnStream, RunButton }
enum Side { Left, Right, Top, Bottom }
enum Animation { Fade, Pop, Shake, Instant, SlideIn(from: Side), SlideOut(to: Side) }
enum HypeTrainType { Regular, GoldenKappa, Treasure }
enum StreamType { Live, Playlist, WatchParty, Premiere, Rerun }
"""

DECISION: Final = """\
enum Decision { Fulfill, Refund(reason: String) }

function main(trigger: Trigger) ~> Decision {}
"""

REWARD_WITH_SPAWN: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    if not stream.live() {
        return Decision::Refund("The stream is offline.");
    }
    spawn celebrate(redemption.user);   // keeps running after the decision
    Decision::Fulfill
}

function celebrate(user: User) {
    let card = overlay.show("celebration", "{user} redeemed the confetti!");
    sound.play("as_confetti");
    overlay.wait(card, 10s);
}
"""

SECTION_EXAMPLES: Final = (
    INTERPOLATIONS,
    RECORDS,
    ENUMS,
    OPTIONS,
    SHADOWING,
    TRIGGER_RECORDS,
    EVENT_RECORDS,
    COMMAND_ARGUMENTS,
    MUTABLE_COMMAND_ARGUMENTS,
    ALERTS_LIBRARY,
    IMPORTS,
    STORES,
    SIGNALS,
    SPAWNS,
    SCRIPT_CALLS,
    BUILT_IN_USER,
    BUILT_IN_ENUMS,
    DECISION,
    REWARD_WITH_SPAWN,
)

# Every example of the spec.
ALL_EXAMPLES: Final = (*TOUR_EXAMPLES, *SECTION_EXAMPLES)
