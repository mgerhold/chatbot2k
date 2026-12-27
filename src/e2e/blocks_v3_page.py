"""A test-only page for the block editor of the new scripting language (#491, PR 22): the "Blocks | Code" tabs with the
editor bundle `blocks_editor_v3.bundle.js`, a code field and trigger checkboxes, wired to `v3_router`.

The new language is dark until the developer flag of PR 16 (`CHATBOT2K_SCRIPTING_V3`) makes it reachable in the real
script editor, so the app has no page for it yet. The e2e server (`server.create_app`) includes `v3_router` and this
page through `include_blocks_editor_v3()`; the production app includes neither.
"""

from html import escape
from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import FastAPI
from fastapi import Query
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.responses import Response

from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.routes.admin_visual_scripts import v3_router

PAGE_PATH: Final = "/e2e/blocks-v3"

# The trigger checkboxes of the page: (trigger kind, label).
TRIGGERS: Final = (
    ("command", "Command"),
    ("reward", "Reward"),
    ("called", "Called by scripts"),
    ("follow", "Follow"),
    ("raid", "Raid"),
    ("subscribe", "Subscribe"),
)

router: Final = APIRouter()


def include_blocks_editor_v3(app: FastAPI) -> None:
    """Makes the block editor of the new language reachable in `app`: its endpoints (under `/admin`, for the
    broadcaster) and this test page."""
    app.include_router(v3_router, prefix="/admin", dependencies=[Depends(get_broadcaster_user)])
    app.include_router(router)


def _trigger_boxes(checked: frozenset[str]) -> str:
    boxes: Final[list[str]] = []
    for kind, text in TRIGGERS:
        attributes = f'type="checkbox" name="triggers" value="{kind}"' + (" checked" if kind in checked else "")
        boxes.append(f'<label class="flex items-center gap-2"><input {attributes}> {text}</label>')
    return "\n".join(boxes)


@router.get(PAGE_PATH)
async def blocks_editor_v3_page(
    request: Request, triggers: Annotated[str, Query()] = "", source: Annotated[str, Query()] = ""
) -> HTMLResponse:
    """The editor for a script with the comma-separated `triggers` (trigger kinds) and the code `source`."""
    checked: Final = frozenset(kind for kind in triggers.split(",") if kind)

    def url(name: str) -> str:
        return escape(request.app.url_path_for(name))

    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Block editor of the new language (test page)</title>
<link rel="stylesheet" href="/static/css/app.css">
<script type="module" src="/static/js/app.bundle.js"></script>
</head>
<body>
<main class="p-4 flex flex-col gap-4">
<h1>Block editor of the new language</h1>
<form class="flex flex-col gap-4" data-testid="script-form" onsubmit="return false">
<fieldset class="flex flex-wrap gap-4"><legend>Triggers</legend>
{_trigger_boxes(checked)}
</fieldset>
<div class="script-editor-main" style="flex: none; height: 640px" data-blocks-editor data-view="code"
     data-initial-view="code"
     data-source="v3-source" data-bundle-url="/static/js/blocks_editor_v3.bundle.js"
     data-media-url="/static/blockly-media/"
     data-palette-url="{url("v3_blocks_palette")}"
     data-from-code-url="{url("v3_blocks_from_code")}"
     data-to-code-url="{url("v3_blocks_to_code")}"
     data-missing-arms-url="{url("v3_blocks_missing_arms")}"
     data-when-triggered-url="{url("v3_blocks_when_triggered")}"
     data-trigger-inputs='input[name="triggers"]'
     data-view-url="{PAGE_PATH}/view" data-testid="blocks-editor">
    <div class="blocks-tabs" role="tablist" aria-label="Edit the script as">
        <button type="button" class="blocks-tab" role="tab" id="v3-tab-blocks" aria-selected="false" tabindex="-1"
                aria-controls="v3-blocks-panel" data-blocks-tab="blocks">Blocks</button>
        <button type="button" class="blocks-tab" role="tab" id="v3-tab-code" aria-selected="true"
                aria-controls="v3-code-panel" data-blocks-tab="code">Code</button>
    </div>
    <div class="script-editor-surface">
        <div id="v3-blocks-panel" class="script-editor-panel" role="tabpanel" aria-labelledby="v3-tab-blocks" hidden
             data-blocks-panel>
            <div class="blocks-workspace" data-blocks-workspace data-testid="blocks-workspace"></div>
        </div>
        <div id="v3-code-panel" class="script-editor-panel" role="tabpanel" aria-labelledby="v3-tab-code"
             data-code-panel>
            <label class="sr-only" for="v3-source">Script</label>
            <textarea class="input input-mono script-editor-code" id="v3-source" name="source_code" rows="16"
                      autocomplete="off" autocapitalize="off" spellcheck="false">{escape(source)}</textarea>
        </div>
    </div>
    <div class="script-editor-status" data-testid="script-editor-status">
        <p class="field-message field-message-error blocks-message" role="alert" data-blocks-message></p>
        <div class="text-small" aria-live="polite" data-blocks-status></div>
    </div>
</div>
</form>
</main>
</body>
</html>
""")


@router.post(f"{PAGE_PATH}/view")
async def blocks_editor_v3_view() -> Response:
    """The tabs remember the last one used; the test page doesn't."""
    return Response(status_code=204)
