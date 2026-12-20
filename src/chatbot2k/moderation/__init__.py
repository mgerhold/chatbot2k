"""Checking texts from viewers before they are read out (#303): blocked terms, cleanup and moderator reviews.

The license of the TTS model forbids using it for harassment, defamation or disparagement (see
`tools/tts-lab/FINDINGS.md`), so every text that a reward script reads out is checked first.
"""
