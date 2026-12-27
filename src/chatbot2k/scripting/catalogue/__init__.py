"""The built-in catalogue of the scripting language (spec §6): types only, no implementations.

- `records`: the built-in records and enums (§6.2, §5.3);
- `signatures`: parsing the spec's signature notation into checker types;
- `functions`: namespace functions and free built-ins with their flags and trigger rules (§6.3, §6.5);
- `methods`: methods of built-in types (§6.4);
- `triggers`: trigger kinds and the per-script `Trigger` enum (§5.2, §5.3).
"""
