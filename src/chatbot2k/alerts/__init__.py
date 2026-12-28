"""The alert editor's model (#349): alert documents, the operations that change them, and their storage and history.

- `document`: what an alert is (one event kind, variants with conditions and an explicit "Otherwise", a nested scene,
  motions, sounds, TTS, the hold and an optional chat message).
- `placeholders`: the placeholders and condition fields per event kind, from the v3 payload records.
- `operations`: every operation, each with a JSON schema (its argument model) and a named permission.
- `service`: drafts, publishing, the revision history with undo and redo, and the revision check.

The UI, a later LLM assistant and an MCP endpoint (#551) all go through the same operations. Code generation and
publishing to a script come later (A5).
"""
