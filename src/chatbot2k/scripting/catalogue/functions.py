"""The namespace functions and free built-ins (spec §6.1, §6.3) with their flags and trigger rules (§6.5).

Every entry is the spec's signature text plus its flags:

- **waits**: suspends the run (its time counts as waiting, not against the timeout or the step budget);
- **effect**: has an effect on the outside world;
- **writes**: writes state the run shares with other runs (the store-writing `store.*` helpers and `signal.send`); not
  an effect for the trigger rules (§6.5), but not pure either (§5.6, #553);
- **pure** (derived): doesn't wait, has no effect, doesn't write state, and isn't `scripts.*` (§5.6). Only pure calls
  are allowed in lambdas and atomic store right-hand sides. `time.*` and `random.*` (except `time.wait`) and `log` are
  pure in this sense; no namespace function may be used in a constant initializer (§5.1 allows only pure built-in
  *methods* there);
- **triggers**: the trigger classes that may call it (§6.5: a script may call it only if every one of its trigger
  kinds allows it);
- `own_functions_only` (`text.review`: only in the script's own functions, not in libraries), `needs_obs_permission`
  (`obs.*`: only with the script setting "may control OBS");
- **attributes** (#505): the `users.*` attribute functions are what role rules may call (`in_rules`); scripts may
  call them too (N5, R8), except `users.hand_picked` (`in_scripts` is `False`: it reads the member list of the role
  whose rule runs). They're marked **trusted** if a role whose rule uses only trusted functions may hold web
  permissions (decision 16);
- **status**: whether the bot provides it yet. `PLANNED` and `PLACEHOLDER` entries are part of the language, but their
  stories (the issue named) still have to build or settle them.

`scripts.<name>(args…)` isn't listed: its members are the scripts with the *called by scripts* trigger, with their own
signatures (§5.8). `as<T>(x)` and `parse<T>(s)` are syntax (§4.13), not entries.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.records import CATALOGUE_TYPES
from chatbot2k.scripting.catalogue.signatures import Parameter
from chatbot2k.scripting.catalogue.signatures import ParameterMode
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.catalogue.signatures import parse_signature
from chatbot2k.scripting.catalogue.triggers import TriggerClass


@final
class Status(StrEnum):
    AVAILABLE = "available"
    PLANNED = "planned"  # The spec gives the signature; the story that provides it isn't done yet.
    PLACEHOLDER = "placeholder"  # The spec's signature is a placeholder; the story settles the details.


ALL_TRIGGERS: Final = frozenset(TriggerClass)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BuiltinFunction:
    namespace: Optional[str]  # `None` for a free built-in (`log`).
    signature: Signature
    text: str  # The signature as written in the catalogue.
    waits: bool = False
    effect: bool = False
    writes: bool = False
    triggers: frozenset[TriggerClass] = ALL_TRIGGERS
    own_functions_only: bool = False
    needs_obs_permission: bool = False
    status: Status = Status.AVAILABLE
    issue: Optional[int] = None  # The story that builds or settles a planned or placeholder built-in.
    in_rules: bool = False  # Role rules may call it (#505: the `users.*` attribute functions).
    in_scripts: bool = True  # Scripts may call it (`False` for `users.hand_picked`: only role rules have a role).
    trusted: bool = False  # A rule that calls it can still be trusted (decision 16).

    @property
    def name(self) -> str:
        return self.signature.name

    @property
    def qualified_name(self) -> str:
        return self.name if self.namespace is None else f"{self.namespace}.{self.name}"

    @property
    def pure(self) -> bool:
        return not (self.waits or self.effect or self.writes or self.namespace == "scripts")

    @property
    def available(self) -> bool:
        return self.status is Status.AVAILABLE

    def allowed_for(self, classes: frozenset[TriggerClass]) -> bool:
        """Whether a script whose trigger kinds are in `classes` may call it (§6.5; "may control OBS" not included)."""
        return classes <= self.triggers


_C = TriggerClass
_ALL_BUT_DAEMON: Final = ALL_TRIGGERS - {_C.DAEMON}


def _function(
    text: str,
    *,
    waits: bool = False,
    effect: bool = False,
    writes: bool = False,
    triggers: frozenset[TriggerClass] = ALL_TRIGGERS,
    own_functions_only: bool = False,
    needs_obs_permission: bool = False,
    status: Status = Status.AVAILABLE,
    issue: Optional[int] = None,
) -> BuiltinFunction:
    parsed: Final = parse_signature(text, CATALOGUE_TYPES)
    signature = parsed.signature
    if parsed.namespace == "store" and signature.parameters:
        # §6.3.6: the first argument of every `store.*` helper is a store place (`store.top`: a whole per-user store).
        first = signature.parameters[0]
        if first.mode is ParameterMode.VALUE:
            first = Parameter(first.name, first.type, first.default, ParameterMode.STORE_PLACE)
        signature = Signature(
            signature.name, signature.type_parameters, (first, *signature.parameters[1:]), signature.result
        )
    return BuiltinFunction(
        namespace=parsed.namespace,
        signature=signature,
        text=text,
        waits=waits,
        effect=effect,
        writes=writes,
        triggers=triggers,
        own_functions_only=own_functions_only,
        needs_obs_permission=needs_obs_permission,
        status=status,
        issue=issue,
    )


def _attribute(text: str, *, waits: bool = False, trusted: bool = False, in_scripts: bool = True) -> BuiltinFunction:
    """A `users.*` attribute function (#505): for role rules and scripts (N5)."""
    function: Final = _function(text, waits=waits)
    return replace(function, in_rules=True, in_scripts=in_scripts, trusted=trusted)


_FUNCTIONS: Final = (
    # §6.3.1 `chat`.
    _function("chat.send(text: String)", effect=True),
    _function("chat.reply(text: String)", effect=True, triggers=frozenset({_C.COMMAND, _C.CHAT_PATTERN})),
    _function("chat.wait(pattern: String, timeout: Duration, from: User? = none) ~> ChatMessage?", waits=True),
    _function("chat.collect(pattern: String, timeout: Duration, from: User? = none) ~> List<ChatMessage>", waits=True),
    _function("chat.wait_regex(pattern: String, timeout: Duration, from: User? = none) ~> ChatMessage?", waits=True),
    _function(
        "chat.collect_regex(pattern: String, timeout: Duration, from: User? = none) ~> List<ChatMessage>", waits=True
    ),
    _function("chat.messages_since(time: Timestamp) ~> Int", status=Status.PLANNED, issue=366),
    _function("chat.top_chatters(count: Int) ~> List<ChatterCount>", status=Status.PLANNED, issue=366),
    # §6.3.2 `discord` (every trigger class, §6.5).
    _function("discord.send(channel: String, text: String) ~> DiscordResult", effect=True),
    # §6.3.3 `tts` and `text`.
    _function(
        "tts.say(text: String, language: Language? = none) ~> TtsResult",
        waits=True,
        effect=True,
        triggers=_ALL_BUT_DAEMON,
    ),
    _function("tts.prepare(text: String, language: Language? = none) ~> Speech", waits=True, triggers=_ALL_BUT_DAEMON),
    _function("text.check(text: String) ~> CheckResult"),
    _function("text.clean(text: String) ~> String"),
    _function("text.language(text: String) ~> Language"),
    _function(
        "text.review(text: String) ~> ReviewResult",
        waits=True,
        triggers=frozenset({_C.REWARD}),
        own_functions_only=True,
    ),
    # §6.3.5 `overlay` and `sound`.
    _function(
        'overlay.show(template: Template, text: String = "", animation: Animation? = none, layer: Layer? = none)'
        + " ~> Element",
        effect=True,
    ),
    _function(
        "overlay.show_texts(template: Template, texts: Map<String, String>, animation: Animation? = none,"
        + " layer: Layer? = none) ~> Element",
        effect=True,
    ),
    _function("overlay.hide(element: Element, animation: Animation? = none) ~> Bool", effect=True),
    _function("overlay.wait(element: Element, duration: Duration? = none) ~> Bool", waits=True),
    _function("overlay.persist(element: Element) ~> Bool", effect=True),
    _function("overlay.connected() ~> Bool"),
    # #683: scenes.
    _function("overlay.node(id: String, start: Duration, end: Duration? = none) ~> SceneItem"),
    _function("overlay.sound(name: String, asset: Asset, start: Duration, volume: Float? = none) ~> SceneItem"),
    _function("overlay.speech(name: String, speech: Speech?, start: Duration, volume: Float? = none) ~> SceneItem"),
    _function("overlay.play(scene: Scene)", waits=True, effect=True),
    _function("overlay.asset_length(asset: Asset) ~> Duration?"),
    _function("sound.play(asset: Asset)", effect=True),
    _function("sound.clip(clip: Clip)", effect=True),
    # §6.3.6 `store`.
    _function("store.add<T: Int | Float>(place: T, amount: T) ~> T", writes=True),
    _function("store.push<T>(place: List<T>, value: T, max_length: Int)", writes=True),
    _function("store.update<T>(place: T, change: |T| ~> T) ~> T", writes=True),
    _function("store.reset<T>(place: T)", writes=True),
    _function("store.top<T: Int | Float>(store: per User T, count: Int) ~> List<StoreEntry<T>>"),
    # §6.3.7 `signal` and `scripts`.
    _function("signal.send(s: Signal)", writes=True),
    _function("signal.wait(s: Signal, timeout: Duration) ~> Bool", waits=True),
    _function("scripts.call(name: String) ~> RunResult", waits=True),
    # §6.3.8 `time` and `random`.
    _function("time.now() ~> Timestamp"),
    _function("time.since(t: Timestamp) ~> Duration"),
    _function("time.wait(d: Duration)", waits=True),
    _function("time.from_unix(seconds: Int) ~> Timestamp"),
    _function("random.int(min: Int, max: Int) ~> Int"),
    _function("random.float(min: Float, max: Float) ~> Float"),
    _function("random.choice<T>(items: List<T>) ~> T?"),
    _function("random.shuffle<T>(items: List<T>) ~> List<T>"),
    _function("random.chance(p: Float) ~> Bool"),
    # §6.3.9 `lane` and `stream`.
    _function("lane.busy(name: String) ~> Bool"),
    _function("lane.last_finished(name: String) ~> Timestamp?", status=Status.PLANNED, issue=357),
    _function("stream.live() ~> Bool"),
    _function("stream.summary() ~> StreamSummary", status=Status.PLANNED, issue=363),
    # §6.3.10 `obs` and `raid` (placeholders).
    _function(
        "obs.scene(name: String) ~> ObsResult",
        waits=True,
        effect=True,
        needs_obs_permission=True,
        status=Status.PLACEHOLDER,
        issue=361,
    ),
    _function(
        "obs.current_scene() ~> String?", waits=True, needs_obs_permission=True, status=Status.PLACEHOLDER, issue=361
    ),
    _function(
        "obs.source_visible(scene: String, source: String, visible: Bool) ~> ObsResult",
        waits=True,
        effect=True,
        needs_obs_permission=True,
        status=Status.PLACEHOLDER,
        issue=361,
    ),
    _function(
        "obs.stop_stream() ~> ObsResult",
        waits=True,
        effect=True,
        needs_obs_permission=True,
        status=Status.PLACEHOLDER,
        issue=361,
    ),
    _function("raid.start(target: User) ~> RaidResult", effect=True, status=Status.PLACEHOLDER, issue=362),
    _function("raid.cancel() ~> RaidResult", effect=True, status=Status.PLACEHOLDER, issue=362),
    # §6.3.11 `run`.
    _function("run.caller() ~> User?"),
    _function("run.origin() ~> RunOrigin"),
    # §6.3.12 `users`.
    _function("users.twitch(login: String) ~> User?", waits=True),
    _function("users.known(name: String, platform: Platform? = none) ~> User?"),
    # The user attributes of role rules (#505, R3) and scripts (N5, R8). Each reads the linked account too (decision
    # 10); a value that is unavailable (Twitch or Discord unreachable, a scope missing) ends a rule as "not granted"
    # (N4) and fails a script's run.
    _attribute("users.is_twitch_moderator(user: User) ~> Bool", waits=True, trusted=True),
    _attribute("users.is_vip(user: User) ~> Bool", waits=True, trusted=True),
    _attribute("users.is_subscriber(user: User) ~> Bool", waits=True),
    _attribute("users.sub_tier(user: User) ~> Int?", waits=True),  # 1, 2 or 3; `none`: not subscribed.
    # From the chat message's badges, or those of the user's last Twitch message (Helix doesn't tell).
    _attribute("users.sub_months(user: User) ~> Int?"),
    _attribute("users.is_founder(user: User) ~> Bool"),
    _attribute("users.follow_age(user: User) ~> Duration?", waits=True),  # `none`: not following.
    _attribute("users.account_age(user: User) ~> Duration?", waits=True),  # `none`: no Twitch account.
    _attribute("users.chat_messages(user: User) ~> Int"),  # All-time totals while live (#593).
    _attribute("users.streams_chatted(user: User) ~> Int"),
    _attribute("users.has_discord_role(user: User, role_id: String) ~> Bool", waits=True, trusted=True),  # By ID (N1).
    _attribute("users.is_discord_admin(user: User) ~> Bool", waits=True, trusted=True),
    _attribute("users.discord_member_since(user: User) ~> Duration?", waits=True),  # `none`: not a member.
    _attribute("users.is_booster(user: User) ~> Bool", waits=True),
    _attribute("users.is_linked(user: User) ~> Bool", trusted=True),
    # The role's member list (N2): only in role rules.
    _attribute("users.hand_picked(user: User) ~> Bool", trusted=True, in_scripts=False),
    # §6.3.13 `log` (a free built-in: not reserved, user names may shadow it).
    _function("log(text: String)"),
)


def _index() -> tuple[dict[str, dict[str, BuiltinFunction]], dict[str, BuiltinFunction]]:
    namespaces: Final[dict[str, dict[str, BuiltinFunction]]] = {}
    free: Final[dict[str, BuiltinFunction]] = {}
    for function in _FUNCTIONS:
        table = free if function.namespace is None else namespaces.setdefault(function.namespace, {})
        if function.name in table:
            raise ValueError(f"`{function.qualified_name}` is listed twice")
        table[function.name] = function
    return namespaces, free


_namespaces, _free = _index()

# Namespace functions by namespace and name. `scripts` also has the dynamic members `scripts.<name>` (§5.8).
NAMESPACE_FUNCTIONS: Final[Mapping[str, Mapping[str, BuiltinFunction]]] = _namespaces
# Free built-in functions by name (§6.1): `log`.
FREE_FUNCTIONS: Final[Mapping[str, BuiltinFunction]] = _free
# The namespaces of §6.1.
NAMESPACE_NAMES: Final = frozenset(NAMESPACE_FUNCTIONS)


def namespace_function(namespace: str, name: str) -> Optional[BuiltinFunction]:
    return NAMESPACE_FUNCTIONS.get(namespace, {}).get(name)
