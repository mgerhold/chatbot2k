"""Templates for new event scripts (#436): ready-made scripts for the usual alerts, as a starting point. "New from
template" on the Scripts page opens the event script editor with a template's name, events and code; nothing is
saved until the broadcaster saves it.

Every template is written in the new scripting language (#491), compiles as an event script and opens as blocks (see
the tests of the script examples). Its ID is the new script's snake_case name.
"""

from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.twitch_events.models import TwitchEventKind


@final
@dataclass(frozen=True)
class EventScriptTemplate:
    # The template's address (`?template=` of the editor) and the name of the new script.
    id: str
    title: str
    description: str
    event_kinds: tuple[TwitchEventKind, ...]
    source_code: str


EVENT_SCRIPT_TEMPLATES: Final = (
    EventScriptTemplate(
        id="thank_followers",
        title="Thank followers",
        description="Thanks each new follower in the chat.",
        event_kinds=(TwitchEventKind.FOLLOW,),
        source_code="""function main(trigger: Trigger) {
    let Trigger::Follow(event) = trigger;
    chat.send("Welcome, {event.user.name}! Thanks for the follow.");
}
""",
    ),
    EventScriptTemplate(
        id="cheer_tiers",
        title="Cheer tiers",
        description="Thanks for cheers, the more bits the louder: big cheers are also read out.",
        event_kinds=(TwitchEventKind.CHEER,),
        source_code="""function main(trigger: Trigger) {
    let Trigger::Cheer(event) = trigger;
    let who = event.user?.name ?? "Anonymous";
    if event.bits >= 1000 {
        chat.send("WOW! {who} cheered {event.bits} bits! Thank you so much!");
        let _result = tts.say("{who} cheered {event.bits} bits!");
    } else if event.bits >= 100 {
        chat.send("Thank you for the {event.bits} bits, {who}!");
    } else {
        chat.send("Thanks for the bits, {who}!");
    }
}
""",
    ),
    EventScriptTemplate(
        id="raid_welcome",
        title="Welcome raiders",
        description="Welcomes the raiders and thanks the raiding channel.",
        event_kinds=(TwitchEventKind.RAID,),
        source_code="""function main(trigger: Trigger) {
    let Trigger::Raid(event) = trigger;
    chat.send("Welcome, raiders! Thank you for the raid with {event.viewers} viewers, {event.user.name}!");
}
""",
    ),
    EventScriptTemplate(
        id="sub_thanks",
        title="Thank subs and gifts",
        description="Thanks for new subs, resubs and gifted subs (the gifter, not each viewer who got one).",
        event_kinds=(TwitchEventKind.SUBSCRIBE, TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.GIFT_SUBS),
        source_code="""function main(trigger: Trigger) {
    match trigger {
        Trigger::GiftSubs(event) => {
            let gifter = event.user?.name ?? "An anonymous gifter";
            chat.send("{gifter} gifted {event.gift_count} subs! Thank you!");
        }
        Trigger::ResubMessage(event) => chat.send("Thanks for {event.months} months, {event.user.name}!"),
        Trigger::Subscribe(event) => {
            // A gift sends one sub per viewer who got one: the gifter is thanked for all of them above.
            if not event.is_gift {
                chat.send("Thanks for the sub, {event.user.name}!");
            }
        }
    }
}
""",
    ),
)


def event_script_template(template_id: str) -> Optional[EventScriptTemplate]:
    return next((template for template in EVENT_SCRIPT_TEMPLATES if template.id == template_id), None)
