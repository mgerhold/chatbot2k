from twitchAPI.type import AuthScope

SCOPES = [AuthScope.USER_READ_MODERATED_CHANNELS]
JWT_ALG = "HS256"
SESSION_COOKIE = "session"
OAUTH_STATE_COOKIE = "twitch_oauth_state"
POST_LOGIN_REDIRECT_COOKIE = "post_login_redirect"
JWT_EXPIRY_DAYS = 7
# Set by "/auth/<platform>/login?link=1": the login links the account to the logged-in viewer's other account.
ACCOUNT_LINK_COOKIE = "account_link"
