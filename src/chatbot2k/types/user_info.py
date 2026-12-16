from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import computed_field
from pydantic import model_validator


@final
class UserInfo(BaseModel):
    """A Twitch user (the Twitch features of the web interface are keyed by Twitch user ID)."""

    model_config = ConfigDict(frozen=True)

    id: str
    login: str
    display_name: str


@final
class DiscordUserInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    username: str
    display_name: str


@final
class LoginPlatform(StrEnum):
    """The platform a web interface session was logged in with (the `platform` claim of the session JWT)."""

    TWITCH = "twitch"
    DISCORD = "discord"


@final
class Viewer(BaseModel):
    """Whoever is logged in to the web interface: with Twitch or Discord, and with the other account if they are
    linked. A linked Twitch and Discord account act as one person."""

    model_config = ConfigDict(frozen=True)

    logged_in_with: LoginPlatform
    twitch: Optional[UserInfo]
    discord: Optional[DiscordUserInfo]

    @model_validator(mode="after")
    def _has_the_account_they_logged_in_with(self) -> "Viewer":
        if self._logged_in_account() is None:
            raise ValueError(f"A viewer logged in with {self.logged_in_with} needs that account.")
        return self

    def _logged_in_account(self) -> Optional[UserInfo | DiscordUserInfo]:
        match self.logged_in_with:
            case LoginPlatform.TWITCH:
                return self.twitch
            case LoginPlatform.DISCORD:
                return self.discord

    @computed_field
    @property
    def display_name(self) -> str:
        """The name of the account they logged in with."""
        account: Final = self._logged_in_account()
        if account is None:
            raise AssertionError("Checked by the validator.")
        return account.display_name

    @computed_field
    @property
    def login_name(self) -> str:
        """The login name of the account they logged in with (Twitch login or Discord username)."""
        account: Final = self._logged_in_account()
        if account is None:
            raise AssertionError("Checked by the validator.")
        return account.login if isinstance(account, UserInfo) else account.username

    @property
    def is_linked(self) -> bool:
        return self.twitch is not None and self.discord is not None
