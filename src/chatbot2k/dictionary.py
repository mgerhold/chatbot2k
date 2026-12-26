import re
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.utils.urls import remove_urls


@final
class Dictionary:
    _MAX_NUM_EXPLANATIONS_AT_ONCE = 4

    @final
    class _InternalEntry(NamedTuple):
        word: str
        pattern: re.Pattern[str]
        explanation: str

    def __init__(self, database: Database) -> None:
        loaded: Final = database.get_dictionary_entries()
        self._database = database
        self._entries = [
            self._InternalEntry(
                entry.word,
                Dictionary._build_regex(entry.word),
                entry.explanation,
            )
            for entry in loaded
        ]

    def get_explanations(self, chat_message: ChatMessage) -> Optional[list[ChatResponse]]:
        # If a dictionary entry is found in a URL, we ignore it. E.g., to avoid
        # explaining "COM" in "example.com".
        # The chat decides which part of the text is scanned (e.g. Discord leaves out spoilers and code).
        stripped_text: Final = remove_urls(chat_message.sender_chat.dictionary_text(chat_message))
        matching_entries = [
            (entry.word, entry.explanation)
            for entry in self._entries
            if entry.pattern.search(stripped_text) is not None
            and chat_message.sender_chat.should_show_dictionary_explanation(entry.word, chat_message)
        ]
        if not matching_entries:
            return None
        original_number_of_matches: Final = len(matching_entries)
        is_exceeding_maximum = len(matching_entries) > Dictionary._MAX_NUM_EXPLANATIONS_AT_ONCE
        if is_exceeding_maximum:
            # Cap the number of explanations to the maximum allowed (minus one for the additional
            # info message).
            matching_entries = matching_entries[: Dictionary._MAX_NUM_EXPLANATIONS_AT_ONCE - 1]
        for word, _ in matching_entries:
            # Each chat implementation owns its own cooldown strategy/state (e.g. time-based
            # for Twitch, per-channel message-count-based for Discord).
            chat_message.sender_chat.record_dictionary_explanation_shown(word, chat_message)

        responses = [
            ChatResponse(
                text=f"{f'{word}: {explanation}'}",
                chat_message=chat_message,
                attachment=None,
            )
            for word, explanation in matching_entries
        ]
        if is_exceeding_maximum:
            responses.append(
                ChatResponse(
                    text=f"Note: Only the first {Dictionary._MAX_NUM_EXPLANATIONS_AT_ONCE - 1} explanations are shown. "
                    + "There were another "
                    + f"{original_number_of_matches - (Dictionary._MAX_NUM_EXPLANATIONS_AT_ONCE - 1)} "
                    + "explanations available.",
                    chat_message=chat_message,
                    attachment=None,
                )
            )

        return responses

    def as_dict(self) -> dict[str, str]:
        return {entry.word: entry.explanation for entry in self._entries}

    def add_entry(self, *, word: str, explanation: str) -> None:
        if any(entry.word.lower() == word.lower() for entry in self._entries):
            raise AssertionError
        new_entry: Final = self._InternalEntry(
            word=word,
            pattern=Dictionary._build_regex(word),
            explanation=explanation,
        )
        self._entries.append(new_entry)
        self._database.add_dictionary_entry(word=new_entry.word, explanation=new_entry.explanation)

    def update_entry(self, *, word: str, new_explanation: str) -> None:
        for i, entry in enumerate(self._entries):
            if entry.word.lower() == word.lower():
                updated_entry = self._InternalEntry(
                    word=entry.word,
                    pattern=entry.pattern,
                    explanation=new_explanation,
                )
                self._entries[i] = updated_entry
                self._database.update_dictionary_entry_case_insensitive(
                    word=entry.word,
                    new_explanation=new_explanation,
                )
                return
        raise KeyError(f"Dictionary entry for word '{word}' not found.")

    def remove_entry(self, word: str) -> None:
        self._entries = [entry for entry in self._entries if entry.word.lower() != word.lower()]
        self._database.remove_dictionary_entry_case_insensitive(word=word)

    @staticmethod
    def _build_regex(word: str) -> re.Pattern[str]:
        escaped = re.escape(word)

        # Always match the base abbreviation case-insensitively.
        base: Final = rf"(?i:{escaped})"

        # Additionally match a plural form only if the persisted abbreviation is ALL CAPS
        # and the user wrote the ALL-CAPS abbreviation followed by a *lowercase* 's' (e.g. "ABCs").
        if word.isupper():
            plural = f"{escaped}s"  # case-sensitive
            return re.compile(rf"\b(?:{base}|{plural})\b")
        return re.compile(rf"\b{base}\b")
