"""The alert editor's model (#349): alert documents, the operations that change them, and their storage and history.

- `document`: what an alert is (one event kind, variants with conditions and an explicit "Otherwise", a nested scene,
  motions, sounds, TTS, the hold and an optional chat message).
- `placeholders`: the placeholders and condition fields per event kind, from the v3 payload records.
- `operations`: every operation, each with a JSON schema (its argument model) and a named permission.
- `service`: drafts, publishing, the revision history with undo and redo, and the revision check.
- `codegen`: the v3 event script and the templates generated from a document.
- `publish`: publishing, deleting and converting an alert's script and templates.
- `preview`: running the generated script of a draft as a preview on a virtual clock, with the timed scene as the
  result.
- `test_on_stream`: playing the generated script of a draft for real for a fake event (the overlay, and its chat and
  Discord messages are sent).
- `pinning`: test event values that make a chosen variant play (the editor's canvas).

The UI, a later LLM assistant and an MCP endpoint (#551) all go through the same operations.
"""
