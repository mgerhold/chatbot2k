"""Pages shown in both workspaces: in the broadcaster's admin workspace and in the moderator area (#495).

Such a page has one route per workspace, which renders the same template in the workspace's layout (`layout`), while
its content (partials, live updates, forms) uses the same routes in both. Forms work without JavaScript, too: then the
answer leads back to the page the form was sent from.
"""

from typing import Final
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import RedirectResponse

ADMIN_LAYOUT: Final = "admin/base.html"
MODERATION_LAYOUT: Final = "moderation/base.html"


def redirect_back(request: Request, *, admin_route: str, moderation_route: str) -> RedirectResponse:
    """Without htmx: back to the page the form was sent from, the broadcaster's or the moderators' (the default)."""
    referer: Final = urlparse(request.headers.get("referer", "")).path
    target: Final = admin_route if referer == request.app.url_path_for(admin_route) else moderation_route
    return RedirectResponse(request.url_for(target), status_code=303)
