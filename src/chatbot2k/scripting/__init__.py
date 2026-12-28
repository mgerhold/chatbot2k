"""The redesigned scripting language (language version 3).

Built dark alongside the current engine (`chatbot2k.scripting_engine`): nothing in the running bot uses this package
until the switch-over. See issue #491 for the design.
"""

from typing import Final

# The language version of new-language scripts (`chatbot2k.database.tables.Script.language_version`).
LANGUAGE_VERSION: Final = 3
