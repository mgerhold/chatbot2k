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
    sound.play("chime");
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
        sound.play("fireworks");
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
