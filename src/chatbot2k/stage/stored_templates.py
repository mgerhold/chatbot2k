"""Stored templates (#578): templates the broadcaster makes (for the alert editor, #349), kept in the database next to
the built-in ones in code (`chatbot2k.stage.templates.BUILTIN_TEMPLATES`).

Scripts, the v3 checker and the v3 bot host find them like built-in ones (`find_template`, `template_names`), and the
Assets page counts the assets they use. A stored template's name may not be a built-in template's. The URLs the server
fills in before it sends an element (`src`, `font_src`) aren't stored: they come from the assets at the time it shows.

There is no page for them yet: the alert editor (#349) creates and changes them through this module.
"""

from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import VideoNode
from chatbot2k.stage.templates import is_builtin_template
from chatbot2k.stage.templates import stored_template
from chatbot2k.stage.templates import stored_templates


@final
class StoredTemplateError(ValueError):
    """A stored template that can't be created, changed or deleted, with a message for the broadcaster."""


def list_stored_templates(database: Database) -> list[StageTemplate]:
    """The stored templates, by name (without the built-in ones)."""
    return stored_templates(database)


def get_stored_template(database: Database, name: str) -> Optional[StageTemplate]:
    """The stored template with this name (case and surrounding spaces don't matter); `None` for a built-in one."""
    key: Final = name.strip().lower()
    if is_builtin_template(key):
        return None
    row: Final = database.get_stored_template(key)
    return None if row is None else stored_template(row)


def create_stored_template(database: Database, template: StageTemplate, *, now: Optional[datetime] = None) -> None:
    """Raises `StoredTemplateError` if its name is a built-in template's or a stored one's."""
    _check_name(template.name)
    try:
        database.add_stored_template(name=template.name, data=_data(template), now=now or datetime.now(UTC))
    except ValueError:
        raise StoredTemplateError(f"There already is a template named '{template.name}'.") from None


def update_stored_template(
    database: Database, name: str, template: StageTemplate, *, now: Optional[datetime] = None
) -> None:
    """Replaces the stored template `name` with `template`, renaming it if `template` has another name. Raises
    `StoredTemplateError` if there is no stored template `name`, or if the new name is a built-in template's or another
    stored one's."""
    old_name: Final = name.strip().lower()
    if template.name != old_name:
        _check_name(template.name)
    try:
        database.update_stored_template(
            old_name=old_name, name=template.name, data=_data(template), now=now or datetime.now(UTC)
        )
    except KeyError:
        raise StoredTemplateError(f"There is no stored template named '{name}'.") from None
    except ValueError:
        raise StoredTemplateError(f"There already is a template named '{template.name}'.") from None


def delete_stored_template(database: Database, name: str) -> None:
    """Raises `StoredTemplateError` if there is no stored template with this name."""
    try:
        database.remove_stored_template(name.strip().lower())
    except KeyError:
        raise StoredTemplateError(f"There is no stored template named '{name}'.") from None


def _check_name(name: str) -> None:
    if is_builtin_template(name):
        raise StoredTemplateError(f"'{name}' is the name of a built-in template.")


def _data(template: StageTemplate) -> str:
    without_urls: Final = template.model_copy(
        update={
            "root": _without_urls(template.root),
            "sounds": [cue.model_copy(update={"src": None}) for cue in template.sounds],
        }
    )
    return without_urls.model_dump_json()


def _without_urls(node: Node) -> Node:
    match node:
        case GroupNode():
            return node.model_copy(update={"children": [_without_urls(child) for child in node.children]})
        case TextNode():
            return node.model_copy(update={"font_src": None})
        case ImageNode() | GifNode() | VideoNode():
            return node.model_copy(update={"src": None})
        case RectNode():
            return node
