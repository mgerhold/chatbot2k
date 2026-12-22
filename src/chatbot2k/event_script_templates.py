"""Templates for new event scripts (#436): ready-made scripts for the usual alerts, as a starting point. "New from
template" on the Scripts page opens the event script editor with a template's name, events and code; nothing is
saved until the broadcaster saves it.

Every template compiles as an event script and opens as blocks without "code" blocks (see the tests of the script
examples and of the visual scripts).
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
        id="thank-followers",
        title="Thank followers",
        description="Thanks each new follower in the chat.",
        event_kinds=(TwitchEventKind.FOLLOW,),
        source_code="""LET who = event_user();
chat.send('Welcome, ' + who + '! Thanks for the follow.');""",
    ),
    EventScriptTemplate(
        id="cheer-tiers",
        title="Cheer tiers",
        description="Thanks for cheers, the more bits the louder: big cheers are also read out.",
        event_kinds=(TwitchEventKind.CHEER,),
        source_code="""LET bits = $event_field('bits');
LET who = event_user() == '' ? 'Anonymous' : event_user();
IF bits >= 1000 {
    chat.send('WOW! ' + who + ' cheered ' + event_field('bits') + ' bits! Thank you so much!');
    LET result = tts.say(who + ' cheered ' + event_field('bits') + ' bits!');
} ELSE IF bits >= 100 {
    chat.send('Thank you for the ' + event_field('bits') + ' bits, ' + who + '!');
} ELSE {
    chat.send('Thanks for the bits, ' + who + '!');
}""",
    ),
    EventScriptTemplate(
        id="raid-welcome",
        title="Welcome raiders",
        description="Welcomes the raiders and thanks the raiding channel.",
        event_kinds=(TwitchEventKind.RAID,),
        source_code="""LET raider = event_user();
LET viewers = event_field('viewers');
chat.send('Welcome, raiders! Thank you for the raid with ' + viewers + ' viewers, ' + raider + '!');""",
    ),
    EventScriptTemplate(
        id="sub-thanks",
        title="Thank subs and gifts",
        description="Thanks for new subs, resubs and gifted subs (the gifter, not each viewer who got one).",
        event_kinds=(TwitchEventKind.SUBSCRIBE, TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.GIFT_SUBS),
        source_code="""LET who = event_user();
LET kind = event_type();
IF kind == 'gift_subs' {
    LET gifter = event_field('is_anonymous') == 'true' ? 'An anonymous gifter' : who;
    chat.send(gifter + ' gifted ' + event_field('gift_count') + ' subs! Thank you!');
} ELSE IF kind == 'resub_message' {
    chat.send('Thanks for ' + event_field('months') + ' months, ' + who + '!');
} ELSE IF event_field('is_gift') == 'false' {
    // A gift sends one sub per viewer who got one: the gifter is thanked for all of them above.
    chat.send('Thanks for the sub, ' + who + '!');
}""",
    ),
)


def event_script_template(template_id: str) -> Optional[EventScriptTemplate]:
    return next((template for template in EVENT_SCRIPT_TEMPLATES if template.id == template_id), None)
