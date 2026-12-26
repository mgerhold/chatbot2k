from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.types.template_contexts import CommonContext

router: Final = APIRouter()


@router.get("/legal-notice", tags=["Legal Notice"])
async def legal_notice(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="legal_notice.html",
        context=common_context.model_dump(),
    )


@router.get("/imprint", tags=["Legal Notice"])
async def imprint_redirect() -> RedirectResponse:
    # The page used to be called "Imprint". Keep old links and bookmarks working.
    return RedirectResponse("/legal-notice", status_code=301)
