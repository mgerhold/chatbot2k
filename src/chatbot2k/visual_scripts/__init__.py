"""The editor for visual scripting (#436): scripts as Blockly blocks.

The code is the truth: blocks are read from the code (`code_to_blocks`) and written back as code (`blocks_to_code`).
Both directions run on the server, so they use the real lexer and the real signatures of the built-in functions. The
block types and the toolbox come from `palette`, generated from `builtin_signatures.py` for the built-in functions.
"""
