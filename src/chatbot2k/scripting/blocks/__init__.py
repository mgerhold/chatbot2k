"""The block editor of the scripting language, server side (spec §8): code ↔ blocks, the palette and the toolbox.

The code stays the truth. The editor asks for the blocks of a script (`script_to_blocks`), and for the code of its
blocks (`blocks_to_code`), which always goes through the canonical printer, so blocks produce canonical text. Code →
blocks → code gives `print_script(parse(code))`, comments and empty lines included.

The blocks are a Blockly workspace in its JSON serialization (`{"blocks": {"languageVersion": 0, "blocks": […]}}`);
`model` describes the shapes. `palette` lists what the toolbox offers for a script and its trigger kinds; `arms` holds
the "add missing arms" and "when triggered" logic. The endpoints are `v3_router` in `routes/admin_visual_scripts.py`.
"""
