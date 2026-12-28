"""A frozen copy of the old language's lexer, parser and AST (`chatbot2k.scripting_engine`, language version 2), kept
only for the migration converter (`chatbot2k.scripting.migration`, spec §9.1). The old engine is removed after the
switch-over (PR 25); the converter keeps working on this copy, which is removed in a later release.

The copy is the old code as of the switch-over, with two changes: the imports point here, and everything that runs a
script is left out (the `evaluate`/`execute` methods, the values, the built-in implementations). The parser checks
the old types as before, so `get_data_type()` still tells the type of every expression. Don't change the behaviour:
the converter must see exactly the scripts the old engine saw.
"""
