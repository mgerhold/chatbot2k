import os
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final

from dotenv import load_dotenv

from chatbot2k.types.smtp_settings import SmtpCryptoKind
from chatbot2k.types.smtp_settings import SmtpSettings

DATABASE_FILE_ENV_VARIABLE = "DATABASE_FILE"
# The developer flag of the new scripting language (#491, spec §11.1): `CHATBOT2K_SCRIPTING_V3=1` makes new-language
# scripts (language version 3) reachable: their triggers fire and the block editor's endpoints exist. Off in
# production; removed when the bot switches over to the new language.
SCRIPTING_V3_ENV_VARIABLE: Final = "CHATBOT2K_SCRIPTING_V3"
# The developer flag of the alert editor (#349, decided 2026-12-29 in #530): `CHATBOT2K_ALERTS=1` makes publishing an
# alert's script, its preview and the alert pages reachable while they're unfinished. Off in production; removed when
# the alerts are switched on (A10).
ALERTS_ENV_VARIABLE: Final = "CHATBOT2K_ALERTS"

load_dotenv()


def is_scripting_v3_enabled() -> bool:
    """Whether the developer flag of the new scripting language is on (`CHATBOT2K_SCRIPTING_V3=1`, also "true"). Read
    on every call, so tests can switch it; the app's routes read it once when the app is built."""
    return _is_flag_on(SCRIPTING_V3_ENV_VARIABLE)


def is_alerts_enabled() -> bool:
    """Whether the developer flag of the alert editor is on (`CHATBOT2K_ALERTS=1`, also "true"). Read on every call, so
    tests can switch it."""
    return _is_flag_on(ALERTS_ENV_VARIABLE)


def _is_flag_on(variable: str) -> bool:
    return os.getenv(variable, "").strip().lower() in ("1", "true")


def get_environment_variable_or_raise(key: str) -> str:
    value = os.getenv(key)
    if value is None or not value.strip():
        raise ValueError(f"Environment variable '{key}' is not set.")
    return value.strip()


def get_environment_variable_or_default(
    key: str,
    default: str | None,
) -> str | None:
    value = os.getenv(key)
    if value is None or not value.strip():
        return default
    return value.strip()


@final
class OAuthTokens(NamedTuple):
    access_token: str
    refresh_token: str


type TwitchClientSecret = str


@final
class DiscordOAuthSettings(NamedTuple):
    """For logging in to the web interface with Discord (the bot's Discord application, see the README)."""

    client_id: str
    client_secret: str
    redirect_uri: str


@final
class Environment(Enum):
    PRODUCTION = "production"
    DEVELOPMENT = "development"


@final
class Config:
    _ENV_FILE_PATH = Path(os.getcwd()) / ".env"

    def __init__(self) -> None:
        self._environment: Optional[Environment] = None
        self._database_file: Optional[Path] = None
        self._data_root_path: Optional[Path] = None
        self._twitch_client_id: Optional[str] = None
        self._twitch_client_secret: Optional[TwitchClientSecret] = None
        self._twitch_credentials: Optional[OAuthTokens] = None
        self._twitch_channel: Optional[str] = None
        self._twitch_chatbot_web_interface_client_id: Optional[str] = None
        self._twitch_chatbot_web_interface_client_secret: Optional[str] = None
        self._twitch_redirect_uri: Optional[str] = None
        self._twitch_channel_connection_redirect_uri: Optional[str] = None
        self._twitch_eventsub_public_url: Optional[str] = None
        self._twitch_eventsub_listen_port: Optional[int] = None
        self._twitch_eventsub_secret: Optional[str] = None
        self._ignore_existing_subscriptions: Optional[bool] = None
        self._jwt_secret: Optional[str] = None
        self._discord_token: Optional[str] = None
        self._discord_moderator_role_id: Optional[int] = None
        self._discord_oauth_settings: Optional[DiscordOAuthSettings] = None
        self._smtp_host: Optional[str] = None
        self._smtp_port: Optional[int] = None
        self._smtp_username: Optional[str] = None
        self._smtp_password: Optional[str] = None
        self._smtp_crypto: Optional[SmtpCryptoKind] = None
        self._from_email_address: Optional[str] = None
        self.reload()

    def reload(self) -> None:
        load_dotenv()
        self._environment = Environment(get_environment_variable_or_raise("ENVIRONMENT").lower())
        self._database_file = Path(get_environment_variable_or_raise(DATABASE_FILE_ENV_VARIABLE))
        self._data_root_path = Path(get_environment_variable_or_raise("DATA_ROOT_PATH"))
        self._twitch_client_id = get_environment_variable_or_raise("TWITCH_CLIENT_ID")
        self._twitch_client_secret = get_environment_variable_or_raise("TWITCH_CLIENT_SECRET")
        twitch_access_token: Final = get_environment_variable_or_default("TWITCH_ACCESS_TOKEN", None)
        twitch_refresh_token: Final = get_environment_variable_or_default("TWITCH_REFRESH_TOKEN", None)
        if twitch_access_token is not None and twitch_refresh_token is not None:
            self._twitch_credentials = OAuthTokens(twitch_access_token, twitch_refresh_token)
        else:
            self._twitch_credentials = None
        self._twitch_channel = get_environment_variable_or_raise("TWITCH_CHANNEL")
        self._twitch_chatbot_web_interface_client_id = get_environment_variable_or_raise(
            "TWITCH_CHATBOT_WEB_INTERFACE_CLIENT_ID"
        )
        self._twitch_chatbot_web_interface_client_secret = get_environment_variable_or_raise(
            "TWITCH_CHATBOT_WEB_INTERFACE_CLIENT_SECRET"
        )
        self._twitch_redirect_uri = get_environment_variable_or_raise("TWITCH_REDIRECT_URI")
        self._twitch_channel_connection_redirect_uri = get_environment_variable_or_default(
            "TWITCH_CHANNEL_CONNECTION_REDIRECT_URI", None
        )
        self._twitch_eventsub_public_url = get_environment_variable_or_raise("TWITCH_EVENTSUB_PUBLIC_URL")
        self._twitch_eventsub_listen_port = int(get_environment_variable_or_raise("TWITCH_EVENTSUB_LISTEN_PORT"))
        self._twitch_eventsub_secret = get_environment_variable_or_raise("TWITCH_EVENTSUB_SECRET")
        self._ignore_existing_subscriptions = (
            get_environment_variable_or_raise("IGNORE_EXISTING_SUBSCRIPTIONS").lower() == "true"
        )
        self._jwt_secret = get_environment_variable_or_raise("JWT_SECRET")
        self._discord_token = get_environment_variable_or_raise("DISCORD_BOT_TOKEN")
        discord_moderator_role_id_str: Final = get_environment_variable_or_default("DISCORD_MODERATOR_ROLE_ID", None)
        if discord_moderator_role_id_str is not None:
            self._discord_moderator_role_id = int(discord_moderator_role_id_str)
        else:
            self._discord_moderator_role_id = None
        # Logging in to the web interface with Discord is optional: only with all three settings.
        discord_client_id: Final = get_environment_variable_or_default("DISCORD_CLIENT_ID", None)
        discord_client_secret: Final = get_environment_variable_or_default("DISCORD_CLIENT_SECRET", None)
        discord_redirect_uri: Final = get_environment_variable_or_default("DISCORD_REDIRECT_URI", None)
        self._discord_oauth_settings = (
            DiscordOAuthSettings(
                client_id=discord_client_id, client_secret=discord_client_secret, redirect_uri=discord_redirect_uri
            )
            if discord_client_id is not None and discord_client_secret is not None and discord_redirect_uri is not None
            else None
        )

        self._smtp_host = get_environment_variable_or_raise("SMTP_HOST")
        self._smtp_port = int(get_environment_variable_or_raise("SMTP_PORT"))
        self._smtp_username = get_environment_variable_or_raise("SMTP_USERNAME")
        self._smtp_password = get_environment_variable_or_raise("SMTP_PASSWORD")
        self._smtp_crypto = SmtpCryptoKind.from_string(get_environment_variable_or_raise("SMTP_CRYPTO"))
        self._from_email_address = get_environment_variable_or_raise("FROM_EMAIL_ADDRESS")

        self._database_file.parent.mkdir(parents=True, exist_ok=True)

    @property
    def environment(self) -> Environment:
        if self._environment is None:
            raise AssertionError("Environment is not set. This should not happen.")
        return self._environment

    @property
    def database_file(self) -> Path:
        if self._database_file is None:
            raise AssertionError("Database file path is not set. This should not happen.")
        return self._database_file

    @property
    def data_root_path(self) -> Path:
        if self._data_root_path is None:
            raise AssertionError("Data root path is not set. This should not happen.")
        return self._data_root_path

    @property
    def twitch_client_id(self) -> str:
        if self._twitch_client_id is None:
            raise AssertionError("Twitch client ID is not set. This should not happen.")
        return self._twitch_client_id

    @property
    def twitch_client_secret(self) -> TwitchClientSecret:
        if self._twitch_client_secret is None:
            raise AssertionError("Twitch client secret is not set. This should not happen.")
        return self._twitch_client_secret

    @property
    def twitch_credentials(self) -> Optional[OAuthTokens]:
        return self._twitch_credentials

    @property
    def twitch_channel(self) -> str:
        if self._twitch_channel is None:
            raise AssertionError("Twitch channel is not set. This should not happen.")
        return self._twitch_channel

    @property
    def twitch_chatbot_web_interface_client_id(self) -> str:
        if self._twitch_chatbot_web_interface_client_id is None:
            raise AssertionError("Twitch chatbot web interface client ID is not set. This should not happen.")
        return self._twitch_chatbot_web_interface_client_id

    @property
    def twitch_chatbot_web_interface_client_secret(self) -> str:
        if self._twitch_chatbot_web_interface_client_secret is None:
            raise AssertionError("Twitch chatbot web interface client secret is not set. This should not happen.")
        return self._twitch_chatbot_web_interface_client_secret

    @property
    def twitch_redirect_uri(self) -> str:
        if self._twitch_redirect_uri is None:
            raise AssertionError("Twitch redirect URI is not set. This should not happen.")
        return self._twitch_redirect_uri

    @property
    def twitch_channel_connection_redirect_uri(self) -> Optional[str]:
        """Where Twitch sends the broadcaster back after connecting their channel to the bot's app (`TWITCH_CLIENT_ID`),
        or `None` if connecting the channel isn't set up."""
        return self._twitch_channel_connection_redirect_uri

    @property
    def twitch_eventsub_public_url(self) -> str:
        if self._twitch_eventsub_public_url is None:
            raise AssertionError("Twitch EventSub public URL is not set. This should not happen.")
        return self._twitch_eventsub_public_url

    @property
    def twitch_eventsub_listen_port(self) -> int:
        if self._twitch_eventsub_listen_port is None:
            raise AssertionError("Twitch EventSub listen port is not set. This should not happen.")
        return self._twitch_eventsub_listen_port

    @property
    def twitch_eventsub_secret(self) -> str:
        if self._twitch_eventsub_secret is None:
            raise AssertionError("Twitch EventSub secret is not set. This should not happen.")
        return self._twitch_eventsub_secret

    @property
    def ignore_existing_subscriptions(self) -> bool:
        if self._ignore_existing_subscriptions is None:
            raise AssertionError("Ignore existing subscriptions flag is not set. This should not happen.")
        return self._ignore_existing_subscriptions

    @property
    def jwt_secret(self) -> str:
        if self._jwt_secret is None:
            raise AssertionError("JWT secret is not set. This should not happen.")
        return self._jwt_secret

    @property
    def discord_token(self) -> str:
        if self._discord_token is None:
            raise AssertionError("Discord bot token is not set. This should not happen.")
        return self._discord_token

    @property
    def discord_moderator_role_id(self) -> Optional[int]:
        return self._discord_moderator_role_id

    @property
    def discord_oauth_settings(self) -> Optional[DiscordOAuthSettings]:
        """The settings for logging in with Discord, or `None` if that isn't set up."""
        return self._discord_oauth_settings

    @property
    def smtp_settings(self) -> SmtpSettings:
        host: Final = self._smtp_host
        port: Final = self._smtp_port
        username: Final = self._smtp_username
        password: Final = self._smtp_password
        crypto: Final = self._smtp_crypto
        from_address: Final = self._from_email_address
        if host is None:
            raise AssertionError("SMTP host is not set. This should not happen.")
        if port is None:
            raise AssertionError("SMTP port is not set. This should not happen.")
        if username is None:
            raise AssertionError("SMTP username is not set. This should not happen.")
        if password is None:
            raise AssertionError("SMTP password is not set. This should not happen.")
        if crypto is None:
            raise AssertionError("SMTP crypto kind is not set. This should not happen.")
        if from_address is None:
            raise AssertionError("From email address is not set. This should not happen.")
        return SmtpSettings(
            host=host,
            port=port,
            username=username,
            password=password,
            crypto=crypto,
            from_address=from_address,
        )

    @staticmethod
    def _update_env_file(path: Path, updates: dict[str, str]) -> None:
        """
        Update or insert KEY=VALUE pairs in a .env file, preserving comments/blank lines.
        - Handles lines like 'KEY=...', '   KEY=...', or 'export KEY=...'
        - Appends missing keys at the end.
        - Atomic write (temp file + os.replace).
        """
        try:
            original = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            original = ""

        lines: Final = original.splitlines(keepends=True)
        found: Final = dict.fromkeys(updates, False)
        new_lines: Final[list[str]] = []

        for line in lines:
            stripped = line.lstrip()
            replaced = False
            for key, value in updates.items():
                # Match 'KEY=' or 'export KEY=' at start of the stripped line.
                if stripped.startswith(f"{key}=") or stripped.startswith(f"export {key}="):
                    leading_ws = line[: len(line) - len(stripped)]
                    export_prefix = "export " if stripped.startswith("export ") else ""
                    newline = "\n" if line.endswith(("\r\n", "\n")) else ""
                    new_lines.append(f"{leading_ws}{export_prefix}{key}={value}{newline}")
                    found[key] = True
                    replaced = True
                    break
            if not replaced:
                new_lines.append(line)

        # Append any keys not found.
        if new_lines and not new_lines[-1].endswith(("\n", "\r\n")):
            new_lines[-1] = new_lines[-1] + "\n"
        for key, value in updates.items():
            if not found[key]:
                new_lines.append(f"{key}={value}\n")

        new_content = "".join(new_lines)

        # Atomic write
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as tmp:
            tmp.write(new_content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = tmp.name
        os.replace(tmp_path, path)

    def update_twitch_tokens(self, new_access_token: str, new_refresh_token: str) -> None:
        self._twitch_credentials = OAuthTokens(new_access_token, new_refresh_token)
        Config._update_env_file(
            self._ENV_FILE_PATH,
            {
                "TWITCH_ACCESS_TOKEN": new_access_token,
                "TWITCH_REFRESH_TOKEN": new_refresh_token,
            },
        )
