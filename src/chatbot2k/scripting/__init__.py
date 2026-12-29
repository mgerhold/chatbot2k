"""The redesigned scripting language (language version 3).

Since the switch-over (v3 PR 24), every script runs on it; the old engine (`chatbot2k.scripting_engine`) goes with
PR 25. See issue #491 for the design.
"""

from typing import Final

# The language version of new-language scripts (`chatbot2k.database.tables.Script.language_version`).
LANGUAGE_VERSION: Final = 3
