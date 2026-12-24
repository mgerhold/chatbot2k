from enum import Enum
from enum import auto
from typing import final


@final
class TokenType(Enum):
    COLON = auto()
    COMMA = auto()
    DOLLAR = auto()
    EXCLAMATION_MARK = auto()
    HASH = auto()
    SEMICOLON = auto()
    EQUALS = auto()
    EQUALS_EQUALS = auto()
    EXCLAMATION_MARK_EQUALS = auto()
    LESS_THAN = auto()
    LESS_THAN_EQUALS = auto()
    GREATER_THAN = auto()
    GREATER_THAN_EQUALS = auto()
    DOT_DOT_EQUALS = auto()
    DOT_DOT_LESS_THAN = auto()
    PLUS = auto()
    MINUS = auto()
    ASTERISK = auto()
    PERCENT = auto()
    QUESTION_MARK = auto()
    SLASH = auto()
    LEFT_PARENTHESIS = auto()
    RIGHT_PARENTHESIS = auto()
    LEFT_SQUARE_BRACKET = auto()
    RIGHT_SQUARE_BRACKET = auto()
    DOT = auto()
    LEFT_CURLY_BRACKET = auto()
    RIGHT_CURLY_BRACKET = auto()

    PERMISSION = auto()
    STORE = auto()
    PARAMS = auto()
    PRINT = auto()
    LET = auto()
    # The uppercase `IF` of blocks (#330); the lowercase `if` of list comprehensions is `IF`.
    IF_BLOCK = auto()
    ELSE = auto()
    WHILE = auto()
    BREAK = auto()
    CONTINUE = auto()
    TYPE = auto()
    # Functions and library scripts (#331).
    FUNCTION = auto()
    RETURN = auto()
    IMPORT = auto()
    # The uppercase `AS` of `IMPORT lib AS alias`; the lowercase `as` of list comprehensions is `AS`.
    AS_IMPORT = auto()
    # `~>` before the return type of a function.
    TILDE_GREATER_THAN = auto()

    IDENTIFIER = auto()
    STRING_LITERAL = auto()
    NUMBER_LITERAL = auto()
    BOOL_LITERAL = auto()

    STRING = auto()
    NUMBER = auto()
    BOOL = auto()
    LIST = auto()

    AND = auto()
    OR = auto()
    NOT = auto()

    FOR = auto()
    AS = auto()
    IF = auto()
    YEET = auto()
    FOLD = auto()
    WITH = auto()
    SPLIT = auto()
    JOIN = auto()
    SORT = auto()

    END_OF_INPUT = auto()
