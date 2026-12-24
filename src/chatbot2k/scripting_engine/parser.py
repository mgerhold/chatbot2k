from collections.abc import Callable
from functools import lru_cache
from typing import Annotated
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import cast
from typing import final

from chatbot2k.scripting_engine.libraries import LibraryResolver
from chatbot2k.scripting_engine.precedence import Precedence
from chatbot2k.scripting_engine.token import Token
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Import
from chatbot2k.scripting_engine.types.ast import Parameter
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.ast import ScriptPermission
from chatbot2k.scripting_engine.types.ast import Store
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_NAMESPACES
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.builtin_types import BUILTIN_RECORD_TYPES
from chatbot2k.scripting_engine.types.builtins import BUILTIN_FUNCTIONS
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import ListType
from chatbot2k.scripting_engine.types.data_types import MapType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import RecordField
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.expressions import BinaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import BinaryOperator
from chatbot2k.scripting_engine.types.expressions import BoolLiteralExpression
from chatbot2k.scripting_engine.types.expressions import BuiltinCallExpression
from chatbot2k.scripting_engine.types.expressions import CallOperationExpression
from chatbot2k.scripting_engine.types.expressions import EmptyMapLiteralExpression
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.expressions import FieldAccessExpression
from chatbot2k.scripting_engine.types.expressions import FoldExpression
from chatbot2k.scripting_engine.types.expressions import FunctionCallExpression
from chatbot2k.scripting_engine.types.expressions import JoinExpression
from chatbot2k.scripting_engine.types.expressions import ListComprehensionExpression
from chatbot2k.scripting_engine.types.expressions import ListLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ListOfEmptyListsLiteralExpression
from chatbot2k.scripting_engine.types.expressions import MapLiteralEntry
from chatbot2k.scripting_engine.types.expressions import MapLiteralExpression
from chatbot2k.scripting_engine.types.expressions import NumberLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ParameterIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import RecordLiteralExpression
from chatbot2k.scripting_engine.types.expressions import SortExpression
from chatbot2k.scripting_engine.types.expressions import SplitExpression
from chatbot2k.scripting_engine.types.expressions import StoreIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import StringLiteralExpression
from chatbot2k.scripting_engine.types.expressions import SubscriptOperationExpression
from chatbot2k.scripting_engine.types.expressions import TernaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import UnaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import UnaryOperator
from chatbot2k.scripting_engine.types.expressions import VariableIdentifierExpression
from chatbot2k.scripting_engine.types.statements import AssignmentStatement
from chatbot2k.scripting_engine.types.statements import BreakStatement
from chatbot2k.scripting_engine.types.statements import CallStatement
from chatbot2k.scripting_engine.types.statements import ContinueStatement
from chatbot2k.scripting_engine.types.statements import FieldStep
from chatbot2k.scripting_engine.types.statements import FunctionDefinition
from chatbot2k.scripting_engine.types.statements import FunctionParameter
from chatbot2k.scripting_engine.types.statements import IfStatement
from chatbot2k.scripting_engine.types.statements import IndexStep
from chatbot2k.scripting_engine.types.statements import PlaceStep
from chatbot2k.scripting_engine.types.statements import PrintStatement
from chatbot2k.scripting_engine.types.statements import ReturnStatement
from chatbot2k.scripting_engine.types.statements import Statement
from chatbot2k.scripting_engine.types.statements import VariableDefinitionStatement
from chatbot2k.scripting_engine.types.statements import WhileStatement


class ParserError(RuntimeError): ...


@final
class ExpectedTokenError(ParserError):
    def __init__(self, token: Token, message: str) -> None:
        start_position: Final = token.source_location.range.start
        super().__init__(
            f"Expected {message} at line {start_position.line}, column {start_position.column}, got '{token.type}'."
        )


def _position(token: Token) -> str:
    start_position: Final = token.source_location.range.start
    return f"line {start_position.line}, column {start_position.column}"


@final
class NotACallStatementError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(f"Only calls can be statements (at {_position(token)}). Did you forget 'PRINT' or '='?")


@final
class NotAssignableError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(
            "Only variables, parameters, stores and their fields and entries can be assigned to "
            + f"(at {_position(token)})."
        )


@final
class NoValueError(ParserError):
    def __init__(self, call: "BuiltinCallExpression | FunctionCallExpression") -> None:
        super().__init__(
            f"'{call.written_name}' doesn't return a value, so it can only be called as a statement, "
            + f"e.g. {call.written_name}(...);"
        )


@final
class UnknownFunctionError(ParserError):
    def __init__(self, name: str, token: Token) -> None:
        super().__init__(f"Unknown function '{name}' at {_position(token)}.")


@final
class UnknownNamespaceError(ParserError):
    def __init__(self, name: str, token: Token) -> None:
        super().__init__(f"Unknown namespace '{name}' at {_position(token)}.")


@final
class QuotedCallOnlyError(ParserError):
    def __init__(self, name: str, token: Token) -> None:
        super().__init__(
            f"'{name}' can only be called with its quoted name (at {_position(token)}), e.g. '{name}'(...)."
        )


@final
class BuiltinArgumentTypeError(ParserError):
    def __init__(self, name: str, parameters: str, argument_types: list[DataType], token: Token) -> None:
        arguments: Final = ", ".join(str(argument_type) for argument_type in argument_types)
        super().__init__(f"'{name}' takes {parameters}, but got ({arguments}) at {_position(token)}.")


@final
class OutsideOfLoopError(ParserError):
    def __init__(self, token: Token) -> None:
        keyword: Final = token.source_location.lexeme
        super().__init__(f"'{keyword}' can only be used inside 'WHILE' (at {_position(token)}).")


@final
class ConditionTypeError(ParserError):
    def __init__(self, keyword: str, condition_type: DataType, token: Token) -> None:
        super().__init__(
            f"The condition of '{keyword}' must be a bool, got '{condition_type}' (at {_position(token)})."
        )


@final
class UnknownTypeError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(f"Unknown type '{token.source_location.lexeme}' at {_position(token)}.")


@final
class TypeDeclarationError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class MisplacedDeclarationError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(
            f"'{token.source_location.lexeme}' at {_position(token)} is out of order. A script declares, in this "
            + "order: PERMISSION, IMPORT, TYPE, STORE, PARAMS, FUNCTION, then the statements."
        )


@final
class RecordLiteralError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class UnknownFieldError(ParserError):
    def __init__(self, data_type: DataType, field: str, token: Token) -> None:
        if isinstance(data_type, RecordType):
            fields = ", ".join(field.name for field in data_type.fields)
            message = f"A {data_type} has no field '{field}' (at {_position(token)}). Its fields are: {fields}."
        else:
            message = f"A value of type '{data_type}' has no fields (at {_position(token)})."
        super().__init__(message)


@final
class MapLiteralError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class NameIsATypeError(ParserError):
    def __init__(self, name: str) -> None:
        super().__init__(f"'{name}' is the name of a type.")


@final
class NameTakenError(ParserError):
    def __init__(self, name: str, what: str) -> None:
        super().__init__(f"'{name}' is the name of {what}.")


@final
class LibraryImportError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class LibraryContentError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(
            f"A library script only declares IMPORT, TYPE, STORE and FUNCTION; '{token.source_location.lexeme}' at "
            + f"{_position(token)} isn't allowed here."
        )


@final
class FunctionDeclarationError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class FunctionCallError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class ReturnError(ParserError):
    def __init__(self, message: str, token: Token) -> None:
        super().__init__(f"{message} (at {_position(token)}).")


@final
class MissingReturnError(ParserError):
    def __init__(self, function: FunctionDefinition) -> None:
        super().__init__(
            f"Not every path of the function '{function.name}' (line {function.line}) ends with 'RETURN'. A function "
            + f"with a return type must return a {function.return_type} on every path."
        )


@final
class UnreachableCodeError(ParserError):
    def __init__(self, token: Token) -> None:
        super().__init__(f"The statement at {_position(token)} can never run: it comes after 'RETURN'.")


@final
class UnknownPermissionError(ParserError):
    def __init__(self, token: Token) -> None:
        start_position: Final = token.source_location.range.start
        super().__init__(
            f"Unknown permission level '{token.source_location.lexeme}' at line {start_position.line}, column "
            + f"{start_position.column}. Use 'viewer', 'moderator' or 'broadcaster'."
        )


@final
class MisplacedPermissionError(ParserError):
    def __init__(self, token: Token) -> None:
        start_position: Final = token.source_location.range.start
        super().__init__(
            f"The permission declaration at line {start_position.line}, column {start_position.column} must come "
            + "first, before 'IMPORT', 'TYPE', 'STORE', 'PARAMS' and 'FUNCTION'."
        )


@final
class StoreRedefinitionError(ParserError):
    def __init__(self, store_name: str) -> None:
        super().__init__(f"Store '{store_name}' is already defined.")


@final
class VariableRedefinitionError(ParserError):
    def __init__(self, variable_name: str) -> None:
        super().__init__(f"Variable '{variable_name}' is already defined.")


@final
class InitializationTypeError(ParserError):
    def __init__(self, variable_name: str, expected_type: DataType, actual_type: Optional[DataType]) -> None:
        if actual_type is None:
            msg = f"Variable '{variable_name}' expected to be initialized with value of type '{expected_type}'."
        else:
            msg = (
                f"Cannot initialize variable '{variable_name}' of type "
                + f"'{expected_type}' with value of type '{actual_type}'."
            )
        super().__init__(msg)


@final
class UnknownVariableError(ParserError):
    def __init__(self, variable_name: str) -> None:
        super().__init__(f"Variable '{variable_name}' is not defined.")


@final
class ParameterShadowsStoreError(ParserError):
    def __init__(self, parameter_name: str) -> None:
        super().__init__(f"Parameter '{parameter_name}' shadows store with the same name.")


@final
class VariableShadowsParameterError(ParserError):
    def __init__(self, variable_name: str) -> None:
        super().__init__(f"Variable '{variable_name}' shadows parameter with the same name.")


@final
class VariableShadowsStoreError(ParserError):
    def __init__(self, variable_name: str) -> None:
        super().__init__(f"Variable '{variable_name}' shadows store with the same name.")


@final
class DuplicateParameterNameError(ParserError):
    def __init__(self, parameter_name: str) -> None:
        super().__init__(f"Parameter '{parameter_name}' is already defined.")


@final
class TernaryConditionTypeError(ParserError):
    def __init__(self, condition_type: DataType) -> None:
        super().__init__(f"Ternary operator condition must be of type 'bool', got '{condition_type}'.")


@final
class TernaryOperatorTypeError(ParserError):
    def __init__(self, true_type: DataType, false_type: DataType) -> None:
        super().__init__(f"Ternary operator branches must have the same type, got '{true_type}' and '{false_type}'.")


@final
class ParserTypeError(ParserError):
    def __init__(self, message: str) -> None:
        super().__init__(message)


@final
class SubscriptOperatorTypeError(ParserError):
    def __init__(self, operand_type: DataType, index_type: DataType) -> None:
        super().__init__(f"Cannot subscript value of type '{operand_type}' with index of type '{index_type}'.")


@final
class AssignmentTypeError(ParserError):
    def __init__(self, lvalue_type: DataType, rvalue_type: DataType) -> None:
        super().__init__(f"Cannot assign value of type '{rvalue_type}' to target of type '{lvalue_type}'.")


@final
class TypeNotCallableError(ParserError):
    def __init__(self, type_: DataType) -> None:
        super().__init__(f"Value of type '{type_}' is not callable.")


@final
class EmptyListLiteralWithoutTypeAnnotationError(ParserError):
    def __init__(self, what: str = "list") -> None:
        super().__init__(f"Empty {what} literal requires an explicit type annotation.")


@final
class EmptyListLiteralAssignmentToNonListError(ParserError):
    def __init__(self, target_type: DataType, what: str = "list") -> None:
        super().__init__(f"Cannot assign empty {what} literal to target of type '{target_type}'.")


@final
class ListElementTypeMismatchError(ParserError):
    def __init__(self, expected_type: DataType, actual_type: DataType) -> None:
        super().__init__(f"List element type mismatch: expected '{expected_type}', got '{actual_type}'.")


@final
class ExpectedEmptyListLiteralError(ParserError):
    def __init__(self, num_elements: int) -> None:
        super().__init__(f"Expected an empty list literal, got a list literal with {num_elements} element(s).")


@final
class ExpectedNonEmptyListLiteralError(ParserError):
    def __init__(self) -> None:
        super().__init__("Expected a non-empty list literal.")


@final
class TypeNotIterableError(ParserError):
    def __init__(self, type_: DataType) -> None:
        super().__init__(f"Value of type '{type_}' is not iterable.")


@final
class NestedListComprehensionsWithoutParenthesesError(ParserError):
    def __init__(self) -> None:
        super().__init__("Nested list comprehensions must be enclosed in parentheses.")


@final
class ListComprehensionConditionTypeError(ParserError):
    def __init__(self, condition_type: DataType) -> None:
        super().__init__(f"List comprehension condition must be of type 'bool', got '{condition_type}'.")


@final
class FoldExpressionTypeError(ParserError):
    def __init__(self, expected_type: DataType, actual_type: DataType) -> None:
        super().__init__(f"Fold expression type error: expected '{expected_type}', got '{actual_type}'.")


type _UnaryParser = Callable[
    [
        Parser,
        _ParseContext,
    ],
    Expression,
]
type _BinaryParser = Callable[
    [
        Parser,
        Annotated[Expression, "left operand"],
        _ParseContext,
    ],
    Expression,
]

_BINARY_OPERATOR_BY_TOKEN_TYPE = {
    # Arithmetic operators.
    TokenType.PLUS: BinaryOperator.ADD,
    TokenType.MINUS: BinaryOperator.SUBTRACT,
    TokenType.ASTERISK: BinaryOperator.MULTIPLY,
    TokenType.SLASH: BinaryOperator.DIVIDE,
    TokenType.PERCENT: BinaryOperator.MODULO,
    # Relational operators.
    TokenType.EQUALS_EQUALS: BinaryOperator.EQUALS,
    TokenType.EXCLAMATION_MARK_EQUALS: BinaryOperator.NOT_EQUALS,
    TokenType.LESS_THAN: BinaryOperator.LESS_THAN,
    TokenType.LESS_THAN_EQUALS: BinaryOperator.LESS_THAN_OR_EQUAL,
    TokenType.GREATER_THAN: BinaryOperator.GREATER_THAN,
    TokenType.GREATER_THAN_EQUALS: BinaryOperator.GREATER_THAN_OR_EQUAL,
    # Range operators.
    TokenType.DOT_DOT_EQUALS: BinaryOperator.RANGE_INCLUSIVE,
    TokenType.DOT_DOT_LESS_THAN: BinaryOperator.RANGE_EXCLUSIVE,
    # Logical operators.
    TokenType.AND: BinaryOperator.AND,
    TokenType.OR: BinaryOperator.OR,
}


_UNARY_OPERATOR_BY_TOKEN_TYPE = {
    # Arithmetic operators.
    TokenType.PLUS: UnaryOperator.PLUS,
    TokenType.MINUS: UnaryOperator.NEGATE,
    # Logical operators.
    TokenType.NOT: UnaryOperator.NOT,
    # Miscellaneous operators.
    TokenType.DOLLAR: UnaryOperator.TO_NUMBER,
    TokenType.EXCLAMATION_MARK: UnaryOperator.EVALUATE,
    TokenType.QUESTION_MARK: UnaryOperator.TO_BOOL,
    TokenType.HASH: UnaryOperator.TO_STRING,
}


@final
class _TableEntry(NamedTuple):
    prefix_parser: Optional[_UnaryParser]
    infix_parser: Optional[_BinaryParser]
    infix_precedence: Precedence

    @classmethod
    @lru_cache
    def unused(cls) -> Self:
        return cls(None, None, Precedence.UNKNOWN)


@final
class _ParseContext(NamedTuple):
    stores: list[Store]
    parameters: list[Parameter]
    variable_definitions: list[VariableDefinitionStatement]


@final
class Parser:
    def __init__(
        self,
        script_name: str,
        tokens: list[Token],
        *,
        binary_operation_types: Optional[dict[int, DataType]] = None,
        libraries: Optional[LibraryResolver] = None,
        is_library: bool = False,
    ) -> None:
        """`binary_operation_types`: if given, the parser fills it with the type of each binary operation, by the source
        offset of its operator (the block editor tells text chains from number and list chains by it, #479)."""
        self._script_name: Final = script_name
        self._tokens: Final = tokens
        self._binary_operation_types: Final = binary_operation_types
        self._current_index = 0
        # How many `WHILE` loops surround the statement being parsed (`BREAK` and `CONTINUE` need one).
        self._loop_depth = 0
        # The record types the script declares (`TYPE`, #332), by name.
        self._types: Final[dict[str, RecordType]] = {}
        # Finds the libraries for `IMPORT` (#331); `None` where nothing can be imported (e.g. code evaluated with '!').
        self._libraries: Final = libraries
        # Whether the script is a library (#331): only `IMPORT`, `TYPE`, `STORE` and `FUNCTION`.
        self._is_library: Final = is_library
        # The imported libraries by the name the script uses for them (the alias, or the library's name).
        self._imports: Final[dict[str, Script]] = {}
        # The functions the script defines (#331), by name: known before their bodies are parsed.
        self._functions: Final[dict[str, FunctionDefinition]] = {}
        # The function whose body is being parsed (`RETURN` needs one).
        self._function: Optional[FunctionDefinition] = None
        # Whether the initial value of a store is being parsed (it can't call functions).
        self._in_store_value = False

    def parse(self) -> Script:
        if self._is_library and self._current().type in {TokenType.PERMISSION, TokenType.PARAMS}:
            raise LibraryContentError(self._current())
        permission: Final = self._permission()
        self._reject_misplaced(_PERMISSION_SECTION)
        imports: Final = self._import_declarations()
        self._reject_misplaced(_IMPORT_SECTION)
        types: Final = self._type_declarations()
        self._reject_misplaced(_TYPE_SECTION)
        stores: Final = self._stores()
        self._reject_misplaced(_STORE_SECTION)
        if self._is_library and self._current().type == TokenType.PARAMS:
            raise LibraryContentError(self._current())
        parameters: Final = self._parameters(stores)
        self._reject_misplaced(_PARAMS_SECTION)
        functions: Final = self._function_definitions(stores, parameters)
        self._reject_misplaced(_FUNCTION_SECTION)
        if self._is_library:
            if not self._is_at_end():
                raise LibraryContentError(self._current())
            statements: list[Statement] = []
        else:
            statements = self._statements(stores, parameters)
        return Script(
            name=self._script_name,
            language_version=CURRENT_LANGUAGE_VERSION,
            permission=permission,
            is_library=self._is_library,
            imports=imports,
            types=types,
            stores=stores,
            parameters=parameters,
            functions=functions,
            statements=statements,
        )

    def _permission(self) -> ScriptPermission:
        """The optional `PERMISSION viewer;` (or `moderator`, `broadcaster`) at the top of the script."""
        if self._match(TokenType.PERMISSION) is None:
            return ScriptPermission.VIEWER
        token: Final = self._expect(TokenType.IDENTIFIER, "'viewer', 'moderator' or 'broadcaster' after 'PERMISSION'")
        try:
            permission: Final = ScriptPermission(token.source_location.lexeme)
        except ValueError:
            raise UnknownPermissionError(token) from None
        self._expect(TokenType.SEMICOLON, "';' after permission declaration")
        return permission

    def _reject_misplaced(self, done: int) -> None:
        """A declaration after the declarations that must follow it: `done` is the section that was just parsed."""
        token: Final = self._current()
        section: Final = _SECTIONS.get(token.type)
        if section is None or section > done:
            return
        if token.type == TokenType.PERMISSION:
            raise MisplacedPermissionError(token)
        raise MisplacedDeclarationError(token)

    def _import_declarations(self) -> list[Import]:
        """`IMPORT name;` and `IMPORT name AS alias;` (#331)."""
        imports: Final[list[Import]] = []
        while (keyword := self._match(TokenType.IMPORT)) is not None:
            name_token = self._expect(TokenType.IDENTIFIER, "the name of a library after 'IMPORT'")
            name = name_token.source_location.lexeme
            alias_token = (
                self._expect(TokenType.IDENTIFIER, f"a name after 'IMPORT {name} AS'")
                if self._match(TokenType.AS_IMPORT) is not None
                else name_token
            )
            alias = alias_token.source_location.lexeme
            self._expect(TokenType.SEMICOLON, "';' after the import")
            if self._libraries is None:
                raise LibraryImportError("Libraries can only be imported by saved scripts", keyword)
            if alias in BUILTIN_NAMESPACES:
                raise LibraryImportError(
                    f"'{alias}' is the name of built-in functions: import the library under another name, e.g. "
                    + f"'IMPORT {name} AS my_{alias};'",
                    alias_token,
                )
            if any(existing.name == name for existing in imports):
                raise LibraryImportError(f"The library '{name}' is imported twice", name_token)
            if alias in self._imports:
                raise LibraryImportError(f"Two libraries are imported as '{alias}'", alias_token)
            if name == self._script_name:
                raise LibraryImportError("A library can't import itself", name_token)
            library = self._libraries(name)
            if library is None:
                raise LibraryImportError(f"There is no library script '{name}'", name_token)
            if self._is_library and self._imports_transitively(library, self._script_name):
                raise LibraryImportError(
                    f"The library '{name}' imports '{self._script_name}' (directly or through other libraries): "
                    + "libraries can't import each other in a cycle",
                    name_token,
                )
            self._imports[alias] = library
            imports.append(Import(name=name, alias=alias))
        return imports

    def _imports_transitively(self, library: Script, name: str) -> bool:
        """Whether `library` imports the library `name`, directly or through other libraries."""
        if self._libraries is None:
            return False
        seen: Final[set[str]] = set()
        pending: Final = [library]
        while pending:
            current = pending.pop()
            for imported in current.imports:
                if imported.name == name:
                    return True
                if imported.name not in seen:
                    seen.add(imported.name)
                    found = self._libraries(imported.name)
                    if found is not None:
                        pending.append(found)
        return False

    def _function_definitions(self, stores: list[Store], parameters: list[Parameter]) -> list[FunctionDefinition]:
        """`FUNCTION name(a: number) ~> string { ... }` (#331). All headers are read first, so that a function can call
        the functions defined after it (and itself)."""
        headers: Final[list[tuple[FunctionDefinition, int]]] = []
        while self._current().type == TokenType.FUNCTION:
            headers.append(self._function_header(stores, parameters))
        for function, _ in headers:
            for parameter in function.parameters:
                if parameter.name in self._functions:
                    raise NameTakenError(parameter.name, "a function")
        end: Final = self._current_index
        functions: Final[list[FunctionDefinition]] = []
        for header, body_start in headers:
            self._current_index = body_start
            variables = [
                VariableDefinitionStatement(
                    variable_name=parameter.name,
                    data_type=parameter.data_type,
                    initial_value=_create_default_value_expression(parameter.data_type),
                )
                for parameter in header.parameters
            ]
            self._function = header
            try:
                body = self._block(_ParseContext(stores, [], variables), "FUNCTION")
            finally:
                self._function = None
            function = header.model_copy(update={"body": body})
            if function.return_type is not None and not _always_returns(body):
                raise MissingReturnError(function)
            functions.append(function)
        self._current_index = end
        return functions

    def _function_header(self, stores: list[Store], parameters: list[Parameter]) -> tuple[FunctionDefinition, int]:
        """The name, parameters and return type of a function; skips its body. Returns where the body starts."""
        keyword: Final = self._expect(TokenType.FUNCTION, "'FUNCTION'")  # This is a double-check.
        name_token: Final = self._expect(TokenType.IDENTIFIER, "the name of the function after 'FUNCTION'")
        name: Final = name_token.source_location.lexeme
        if name in BUILTIN_SIGNATURES or name in BUILTIN_FUNCTIONS:
            raise FunctionDeclarationError(f"'{name}' is the name of a built-in function", name_token)
        if name in self._functions:
            raise FunctionDeclarationError(f"The function '{name}' is already defined", name_token)
        self._ensure_name_free(name)
        if any(store.name == name for store in stores):
            raise NameTakenError(name, "a store")
        if any(parameter.name == name for parameter in parameters):
            raise NameTakenError(name, "a parameter")
        self._expect(TokenType.LEFT_PARENTHESIS, f"'(' after 'FUNCTION {name}'")
        function_parameters: Final[list[FunctionParameter]] = []
        while self._current().type != TokenType.RIGHT_PARENTHESIS:
            parameter_token = self._expect(TokenType.IDENTIFIER, f"the name of a parameter of '{name}'")
            parameter_name = parameter_token.source_location.lexeme
            if any(parameter.name == parameter_name for parameter in function_parameters):
                raise FunctionDeclarationError(f"'{name}' has the parameter '{parameter_name}' twice", parameter_token)
            self._ensure_name_free(parameter_name)
            if parameter_name == name:
                raise NameTakenError(parameter_name, "a function")
            if any(store.name == parameter_name for store in stores):
                raise NameTakenError(parameter_name, "a store")
            if any(parameter.name == parameter_name for parameter in parameters):
                raise NameTakenError(parameter_name, "a parameter of the script")
            self._expect(TokenType.COLON, f"':' and the type of the parameter '{parameter_name}'")
            function_parameters.append(FunctionParameter(name=parameter_name, data_type=self._data_type()))
            if self._match(TokenType.COMMA) is None:
                break
        self._expect(TokenType.RIGHT_PARENTHESIS, f"')' after the parameters of '{name}'")
        return_type: Final = self._data_type() if self._match(TokenType.TILDE_GREATER_THAN) is not None else None
        body_start: Final = self._current_index
        if self._current().type != TokenType.LEFT_CURLY_BRACKET:
            raise ExpectedTokenError(self._current(), f"'{{' before the body of '{name}'")
        depth = 0
        while True:
            token = self._advance()
            if token.type == TokenType.LEFT_CURLY_BRACKET:
                depth += 1
            elif token.type == TokenType.RIGHT_CURLY_BRACKET:
                depth -= 1
                if depth == 0:
                    break
            elif token.type == TokenType.END_OF_INPUT:
                raise ExpectedTokenError(token, f"'}}' at the end of the function '{name}'")
        function: Final = FunctionDefinition(
            name=name,
            parameters=function_parameters,
            return_type=return_type,
            body=[],
            line=keyword.source_location.range.start.line,
        )
        self._functions[name] = function
        return function, body_start

    def _type_declarations(self) -> list[RecordType]:
        """`TYPE Name = {field: type, ...};` (#332). A type can use the types declared before it."""
        declared: Final[list[RecordType]] = []
        while self._match(TokenType.TYPE) is not None:
            name_token = self._expect(TokenType.IDENTIFIER, "the name of the type after 'TYPE'")
            name = name_token.source_location.lexeme
            if not name[0].isupper():
                raise TypeDeclarationError(
                    f"The name of a type must start with an uppercase letter: '{name}'", name_token
                )
            if name in BUILTIN_RECORD_TYPES:
                raise TypeDeclarationError(f"'{name}' is the name of a built-in type", name_token)
            if name in self._types:
                raise TypeDeclarationError(f"The type '{name}' is already declared", name_token)
            self._expect(TokenType.EQUALS, f"'=' after 'TYPE {name}'")
            self._expect(TokenType.LEFT_CURLY_BRACKET, f"'{{' before the fields of '{name}'")
            fields: list[RecordField] = []
            while not (fields and self._current().type == TokenType.RIGHT_CURLY_BRACKET):
                field_token = self._expect(TokenType.IDENTIFIER, f"the name of a field of '{name}'")
                field_name = field_token.source_location.lexeme
                if any(field.name == field_name for field in fields):
                    raise TypeDeclarationError(f"'{name}' has the field '{field_name}' twice", field_token)
                self._expect(TokenType.COLON, f"':' after the field '{field_name}'")
                fields.append(RecordField(name=field_name, data_type=self._data_type()))
                if self._match(TokenType.COMMA) is None:
                    break
            self._expect(TokenType.RIGHT_CURLY_BRACKET, f"'}}' after the fields of '{name}'")
            self._expect(TokenType.SEMICOLON, "';' after the type declaration")
            # A library's types are known by the library's name (`alerts.Entry`) to the scripts that import it.
            record_type = RecordType(name=name, origin=self._script_name if self._is_library else "", fields=fields)
            self._types[name] = record_type
            declared.append(record_type)
        return declared

    def _record_type(self, name: str) -> Optional[RecordType]:
        return self._types.get(name) or BUILTIN_RECORD_TYPES.get(name)

    def _stores(self) -> list[Store]:
        stores: Final[list[Store]] = []
        while self._match(TokenType.STORE) is not None:
            stores.append(self._store(stores))
        return stores

    def _store(self, stores: list[Store]) -> Store:
        store_name: Final = self._expect(TokenType.IDENTIFIER, "store name").source_location.lexeme
        previous_definition: Final = next(
            (store for store in stores if store.name == store_name),
            None,
        )
        if previous_definition is not None:
            raise StoreRedefinitionError(store_name)
        self._ensure_not_a_type(store_name)
        annotated_type: Final = self._data_type() if self._match(TokenType.COLON) is not None else None
        self._expect(TokenType.EQUALS, "'=' after store name")
        self._in_store_value = True
        try:
            value: Final = self._expression(
                _ParseContext(
                    stores=stores,
                    parameters=[],
                    variable_definitions=[],
                ),
                Precedence.UNKNOWN,
            )
        finally:
            self._in_store_value = False
        store: Final = Store(
            name=store_name,
            value=_initialized(value, annotated_type, store_name),
        )
        self._expect(TokenType.SEMICOLON, "';' after store declaration")
        return store

    def _parameters(self, stores: list[Store]) -> list[Parameter]:
        if self._match(TokenType.PARAMS) is None:
            return []
        parameters: Final[list[Parameter]] = []
        while True:
            identifier_token = self._expect(TokenType.IDENTIFIER, "parameter name")
            parameter_name = identifier_token.source_location.lexeme
            self._ensure_not_a_type(parameter_name)
            if next((store.name for store in stores if store.name == parameter_name), None) is not None:
                raise ParameterShadowsStoreError(parameter_name)
            if next((parameter.name for parameter in parameters if parameter.name == parameter_name), None) is not None:
                raise DuplicateParameterNameError(parameter_name)
            parameter = Parameter(name=parameter_name)
            parameters.append(parameter)
            if self._match(TokenType.COMMA) is None or self._current().type == TokenType.SEMICOLON:
                break
        self._expect(TokenType.SEMICOLON, "';' after parameter list")
        return parameters

    def _statements(
        self,
        stores: list[Store],
        parameters: list[Parameter],
    ) -> list[Statement]:
        statements: Final[list[Statement]] = []
        # The following list is only used internally to keep track of variable definitions
        # that already happened. It is not part of the returned Script. Using this list,
        # the parser does a simple semantic check to prevent re-defining variables and
        # to ensure variables are defined before use. This is not a clear separation
        # of concerns, but we don't want to add a separate semantic analysis phase.
        variable_definitions: Final[list[VariableDefinitionStatement]] = []
        while not self._is_at_end():
            statements.append(self._statement(_ParseContext(stores, parameters, variable_definitions)))
        if not statements:
            raise ExpectedTokenError(self._current(), "at least one statement")
        return statements

    def _statement(
        self,
        environment: _ParseContext,
    ) -> Statement:
        statement: Statement
        line: Final = self._current().source_location.range.start.line
        match self._current().type:
            case TokenType.IF_BLOCK:
                return self._if_statement(environment).model_copy(update={"line": line})
            case TokenType.WHILE:
                return self._while_statement(environment).model_copy(update={"line": line})
            case TokenType.BREAK | TokenType.CONTINUE:
                statement = self._loop_control_statement()
            case TokenType.RETURN:
                statement = self._return_statement(environment)
            case TokenType.PRINT:
                statement = self._print_statement(environment)
            case TokenType.IDENTIFIER if self._peek().type == TokenType.EQUALS:
                statement = self._assignment(environment)
            case TokenType.LET:
                statement = self._variable_definition(environment)
            case token_type if Parser._PARSER_TABLE[token_type].prefix_parser is not None:
                statement = self._call_statement(environment)
            case _:
                raise ExpectedTokenError(self._current(), "statement")
        self._expect(TokenType.SEMICOLON, "';' after statement")
        return statement.model_copy(update={"line": line})

    def _if_statement(
        self,
        context: _ParseContext,
    ) -> IfStatement:
        """`IF condition { ... }`, optionally followed by `ELSE IF condition { ... }` (an `IF` inside the `ELSE`) and
        `ELSE { ... }`."""
        keyword: Final = self._expect(TokenType.IF_BLOCK, "'IF'")  # This is a double-check.
        condition: Final = self._condition(keyword, context)
        then_body: Final = self._block(context, "IF")
        if self._match(TokenType.ELSE) is None:
            return IfStatement(condition=condition, then_body=then_body)
        if self._current().type == TokenType.IF_BLOCK:
            line: Final = self._current().source_location.range.start.line
            else_if: Final = self._if_statement(context).model_copy(update={"line": line})
            return IfStatement(condition=condition, then_body=then_body, else_body=[else_if])
        return IfStatement(condition=condition, then_body=then_body, else_body=self._block(context, "ELSE"))

    def _while_statement(
        self,
        context: _ParseContext,
    ) -> WhileStatement:
        keyword: Final = self._expect(TokenType.WHILE, "'WHILE'")  # This is a double-check.
        condition: Final = self._condition(keyword, context)
        self._loop_depth += 1
        try:
            body: Final = self._block(context, "WHILE")
        finally:
            self._loop_depth -= 1
        return WhileStatement(condition=condition, body=body)

    def _return_statement(self, context: _ParseContext) -> Statement:
        """`RETURN value` or `RETURN` (without the ';'), only inside a function (#331)."""
        keyword: Final = self._expect(TokenType.RETURN, "'RETURN'")  # This is a double-check.
        function: Final = self._function
        if function is None:
            raise ReturnError("'RETURN' can only be used inside a function", keyword)
        if self._current().type == TokenType.SEMICOLON:
            if function.return_type is not None:
                raise ReturnError(f"'{function.name}' must return a {function.return_type}", keyword)
            return ReturnStatement()
        if function.return_type is None:
            raise ReturnError(
                f"'{function.name}' has no return type, so it can't return a value (write '~> type' after its "
                + "parameters)",
                keyword,
            )
        value: Final = _reified(self._expression(context, Precedence.UNKNOWN), function.return_type)
        if _is_untyped(value) or value.get_data_type() != function.return_type:
            raise ReturnError(f"'{function.name}' returns a {function.return_type}, not a {_type_text(value)}", keyword)
        return ReturnStatement(value=value)

    def _loop_control_statement(self) -> Statement:
        """`BREAK` or `CONTINUE` (without the ';'), only inside a `WHILE`."""
        token: Final = self._advance()
        if self._loop_depth == 0:
            raise OutsideOfLoopError(token)
        return BreakStatement() if token.type == TokenType.BREAK else ContinueStatement()

    def _condition(
        self,
        keyword: Token,
        context: _ParseContext,
    ) -> Expression:
        start: Final = self._current()
        condition: Final = self._expression(context, Precedence.UNKNOWN)
        condition_type: Final = condition.get_data_type()
        if not isinstance(condition_type, BoolType):
            raise ConditionTypeError(keyword.source_location.lexeme, condition_type, start)
        return condition

    def _block(
        self,
        context: _ParseContext,
        keyword: str,
    ) -> list[Statement]:
        """`{ statements }` (may be empty). The variables defined inside end with the block, so sibling blocks and the
        statements after the block may define them again; inside, no name of the outside may be defined again."""
        match keyword:
            case "ELSE":
                expected = "'{' after 'ELSE'"
            case "FUNCTION":
                expected = "'{' before the body of the function"
            case _:
                expected = f"'{{' after the condition of '{keyword}'"
        self._expect(TokenType.LEFT_CURLY_BRACKET, expected)
        defined_before: Final = len(context.variable_definitions)
        statements: Final[list[Statement]] = []
        try:
            while self._current().type != TokenType.RIGHT_CURLY_BRACKET:
                if self._is_at_end():
                    raise ExpectedTokenError(self._current(), f"'}}' at the end of the block of '{keyword}'")
                if statements and isinstance(statements[-1], ReturnStatement):
                    raise UnreachableCodeError(self._current())
                statements.append(self._statement(context))
        finally:
            del context.variable_definitions[defined_before:]
        self._expect(TokenType.RIGHT_CURLY_BRACKET, "'}'")
        return statements

    def _call_statement(
        self,
        context: _ParseContext,
    ) -> Statement:
        """A call whose result is discarded (#329), e.g. `chat_send('hi');`. Anything else, e.g. `1 + 2;`, is an
        error: it would do nothing, so probably 'PRINT' or '=' is missing."""
        start: Final = self._current()
        expression: Final = self._expression(context, Precedence.UNKNOWN, allows_no_value=True)
        if self._current().type == TokenType.EQUALS:
            return self._place_assignment(expression, start, context)
        if not isinstance(expression, CallOperationExpression | BuiltinCallExpression | FunctionCallExpression):
            raise NotACallStatementError(start)
        return CallStatement(call=expression)

    def _place_assignment(
        self,
        target: Expression,
        start: Token,
        context: _ParseContext,
    ) -> Statement:
        """An assignment to a field or an entry (#332): `e.amount = 2;`, `counts['x'] = 1;`, `l[0].name = 'y';`."""
        steps: Final[list[PlaceStep]] = []
        root = target
        while True:
            match root:
                case FieldAccessExpression(operand=operand, field_name=field_name):
                    steps.append(FieldStep(name=field_name))
                    root = operand
                case SubscriptOperationExpression(operand=operand, index=index) if not isinstance(
                    operand.get_data_type(), StringType
                ):
                    steps.append(IndexStep(index=index))
                    root = operand
                case StoreIdentifierExpression() | VariableIdentifierExpression() if steps:
                    break
                case _:
                    raise NotAssignableError(start)
        steps.reverse()
        self._expect(TokenType.EQUALS, "'=' in assignment")
        value: Final = self._expression(context, Precedence.UNKNOWN)
        place_type: Final = target.get_data_type()
        assigned: Final = _reified(value, place_type)
        if assigned.get_data_type() != place_type:
            raise AssignmentTypeError(place_type, assigned.get_data_type())
        return AssignmentStatement(assignment_target=root, path=steps, expression=assigned)

    def _print_statement(
        self,
        context: _ParseContext,
    ) -> Statement:
        self._expect(TokenType.PRINT, "'print' keyword")  # This is a double-check.
        expression: Final = self._expression(context, Precedence.UNKNOWN)
        try:
            expression_type: Final = expression.get_data_type()
        except TypeError as e:
            raise ParserTypeError(str(e)) from e
        match expression_type:
            case StringType() | NumberType() | BoolType() | ListType() | RecordType() | MapType():
                return PrintStatement(argument=expression)
            case _:
                raise ParserTypeError(f"Invalid type for operation: '{expression_type}'.")

    def _assignment(
        self,
        context: _ParseContext,
    ) -> Statement:
        identifier_token: Final = self._expect(TokenType.IDENTIFIER, "assignment target")
        identifier_name: Final = identifier_token.source_location.lexeme

        # Check if it's a store.
        if (store := next((store for store in context.stores if store.name == identifier_name), None)) is not None:
            lvalue: StoreIdentifierExpression | ParameterIdentifierExpression | VariableIdentifierExpression = (
                StoreIdentifierExpression(
                    store_name=identifier_name,
                    data_type=store.data_type,
                )
            )
        # Check if it's a parameter.
        elif (
            next((parameter for parameter in context.parameters if parameter.name == identifier_name), None) is not None
        ):
            lvalue = ParameterIdentifierExpression(parameter_name=identifier_name)
        # Check if it's a variable.
        elif (
            variable := next(
                (var for var in context.variable_definitions if var.variable_name == identifier_name),
                None,
            )
        ) is not None:
            lvalue = VariableIdentifierExpression(
                variable_name=identifier_name,
                data_type=variable.data_type,
            )
        else:
            raise UnknownVariableError(identifier_name)

        self._expect(TokenType.EQUALS, "'=' in assignment")
        rvalue_expr: Expression = self._expression(context, Precedence.UNKNOWN)

        # Empty list and map literals get the type of the target.
        rvalue_expr = _reified(rvalue_expr, lvalue.get_data_type())

        lvalue_type: Final = lvalue.get_data_type()
        rvalue_type: Final = rvalue_expr.get_data_type()
        if lvalue_type != rvalue_type:
            raise AssignmentTypeError(lvalue_type, rvalue_type)

        return AssignmentStatement(
            assignment_target=lvalue,
            expression=rvalue_expr,
        )

    def _variable_definition(
        self,
        context: _ParseContext,
    ) -> Statement:
        self._expect(TokenType.LET, "'let' keyword")  # This is a double-check.
        identifier_token: Final = self._expect(TokenType.IDENTIFIER, "variable name")
        identifier_name: Final = identifier_token.source_location.lexeme
        self._ensure_not_a_type(identifier_name)
        if next((store.name for store in context.stores if store.name == identifier_name), None) is not None:
            raise VariableShadowsStoreError(identifier_name)
        if (
            next((parameter.name for parameter in context.parameters if parameter.name == identifier_name), None)
            is not None
        ):
            raise VariableShadowsParameterError(identifier_name)
        previous_definition: Final = next(
            (definition for definition in context.variable_definitions if definition.variable_name == identifier_name),
            None,
        )
        if previous_definition is not None:
            raise VariableRedefinitionError(identifier_name)

        annotated_type: Optional[DataType] = None
        if self._match(TokenType.COLON):
            # Explicit type annotation given.
            annotated_type = self._data_type()
        self._expect(TokenType.EQUALS, "'=' in variable definition")
        initial_value: Final = self._expression(
            context,
            Precedence.UNKNOWN,
        )

        # Empty list and map literals require an explicit type annotation.
        typed_initial_value: Final = _initialized(initial_value, annotated_type, identifier_name)
        definition: Final = VariableDefinitionStatement(
            variable_name=identifier_name,
            data_type=typed_initial_value.get_data_type(),
            initial_value=typed_initial_value,
        )
        context.variable_definitions.append(definition)
        return definition

    def _data_type(self) -> DataType:
        match self._current().type:
            case TokenType.STRING:
                self._advance()
                return StringType()
            case TokenType.NUMBER:
                self._advance()
                return NumberType()
            case TokenType.BOOL:
                self._advance()
                return BoolType()
            case TokenType.LIST:
                self._advance()
                self._expect(TokenType.LESS_THAN, "'<' in list type")
                element_type: Final = self._data_type()
                self._expect(TokenType.GREATER_THAN, "'>' in list type")
                return ListType(of_type=element_type)
            case TokenType.IDENTIFIER:
                token: Final = self._advance()
                name: Final = token.source_location.lexeme
                if name == "map" and self._current().type == TokenType.LESS_THAN:
                    # `map` is a type only here (a contextual word): v1 scripts may have a variable `map`.
                    self._advance()
                    key_token: Final = self._current()
                    key_type: Final = self._data_type()
                    if not isinstance(key_type, StringType | NumberType):
                        raise MapLiteralError(f"The keys of a map are strings or numbers, not '{key_type}'", key_token)
                    self._expect(TokenType.COMMA, "',' between the key type and the value type of a map")
                    value_type: Final = self._data_type()
                    self._expect(TokenType.GREATER_THAN, "'>' in map type")
                    return MapType(key_type=key_type, value_type=value_type)
                if name in self._imports and self._current().type == TokenType.DOT:
                    # A type of an imported library, e.g. `alerts.Entry` (#331).
                    self._advance()
                    type_token: Final = self._expect(TokenType.IDENTIFIER, f"the name of a type after '{name}.'")
                    library_type: Final = _library_type(self._imports[name], type_token.source_location.lexeme)
                    if library_type is None:
                        raise UnknownTypeError(type_token)
                    return library_type
                record_type: Final = self._record_type(name)
                if record_type is None:
                    raise UnknownTypeError(token)
                return record_type
            case _:
                raise ExpectedTokenError(self._current(), "data type")

    def _expression(
        self,
        context: _ParseContext,
        precedence: Precedence,
        *,
        allows_no_value: bool = False,
    ) -> Expression:
        """An expression. Only a call statement (`allows_no_value`) may be a call of a function without a result."""
        table_entry = Parser._PARSER_TABLE[self._current().type]
        prefix_parser: Final = table_entry.prefix_parser
        if prefix_parser is None:
            raise ExpectedTokenError(self._current(), "expression")
        left_operand = prefix_parser(self, context)

        while True:
            table_entry = Parser._PARSER_TABLE[self._current().type]
            if table_entry.infix_precedence <= precedence or table_entry.infix_parser is None:
                if not allows_no_value:
                    Parser._ensure_value(left_operand)
                return left_operand
            Parser._ensure_value(left_operand)
            left_operand = table_entry.infix_parser(self, left_operand, context)

    @staticmethod
    def _ensure_value(expression: Expression) -> None:
        if isinstance(expression, BuiltinCallExpression | FunctionCallExpression) and expression.returns_nothing:
            raise NoValueError(expression)

    def _identifier(
        self,
        context: _ParseContext,
    ) -> Expression:
        identifier_token: Final = self._expect(TokenType.IDENTIFIER, "identifier")  # This is a double-check.
        identifier_name: Final = identifier_token.source_location.lexeme
        if (
            self._current().type == TokenType.DOT
            and identifier_name in BUILTIN_NAMESPACES
            and self._peek(2).type == TokenType.LEFT_PARENTHESIS
        ):
            # A field can't be called, so a namespace before `.name(` wins over a variable of the same name: a v1
            # variable `text` doesn't hide `text.check(...)`.
            return self._namespaced_call(identifier_token, context)
        if identifier_name in self._imports and self._current().type == TokenType.DOT:
            return self._library_member(identifier_token, context)
        record_type: Final = self._types.get(identifier_name)
        if record_type is not None and self._current().type == TokenType.LEFT_CURLY_BRACKET:
            return self._record_literal(record_type, context)
        store: Final = next(
            (store for store in context.stores if store.name == identifier_name),
            None,
        )
        if store is not None:
            return StoreIdentifierExpression(
                store_name=store.name,
                data_type=store.data_type,
            )
        parameter: Final = next(
            (parameter for parameter in context.parameters if parameter.name == identifier_name),
            None,
        )
        if parameter is not None:
            return ParameterIdentifierExpression(parameter_name=parameter.name)
        variable_definition: Final = next(
            (definition for definition in context.variable_definitions if definition.variable_name == identifier_name),
            None,
        )
        if variable_definition is not None:
            return VariableIdentifierExpression(
                variable_name=variable_definition.variable_name,
                data_type=variable_definition.data_type,
            )
        if self._current().type == TokenType.DOT:
            # Not a variable: a namespace, e.g. `chat.send(...)`.
            return self._namespaced_call(identifier_token, context)
        if identifier_name in BUILTIN_RECORD_TYPES and self._current().type == TokenType.LEFT_CURLY_BRACKET:
            raise RecordLiteralError(
                f"The built-in type '{identifier_name}' can't be made with a literal", identifier_token
            )
        function: Final = self._functions.get(identifier_name)
        if function is not None and self._current().type == TokenType.LEFT_PARENTHESIS:
            return self._function_call(function, None, identifier_name, identifier_token, context)
        if self._current().type == TokenType.LEFT_PARENTHESIS:
            # A bare call of a built-in function, e.g. `length(names)`. A variable of the same name hides it: calling
            # a string variable calls the function or script it names, as in v1.
            return self._builtin_call(identifier_name, identifier_name, identifier_token, context)
        raise UnknownVariableError(identifier_name)

    def _library_member(self, alias_token: Token, context: _ParseContext) -> Expression:
        """`alias.function(...)` or `alias.Type {...}`: a function or type of an imported library (#331)."""
        alias: Final = alias_token.source_location.lexeme
        library: Final = self._imports[alias]
        self._expect(TokenType.DOT, "'.'")  # This is a double-check.
        member_token: Final = self._expect(TokenType.IDENTIFIER, f"the name of a function or type after '{alias}.'")
        member: Final = member_token.source_location.lexeme
        written_name: Final = f"{alias}.{member}"
        if self._current().type == TokenType.LEFT_CURLY_BRACKET:
            library_type: Final = _library_type(library, member)
            if library_type is None:
                raise UnknownTypeError(member_token)
            return self._record_literal(library_type, context)
        function: Final = next((function for function in library.functions if function.name == member), None)
        if function is None or self._current().type != TokenType.LEFT_PARENTHESIS:
            raise FunctionCallError(f"The library '{library.name}' has no function '{member}'", member_token)
        return self._function_call(function, library.name, written_name, member_token, context)

    def _function_call(
        self,
        function: FunctionDefinition,
        library: Optional[str],
        written_name: str,
        name_token: Token,
        context: _ParseContext,
    ) -> Expression:
        """A call of a function of the script or of a library (#331); the current token is the '('."""
        if self._in_store_value:
            raise FunctionCallError(f"The initial value of a store can't call '{written_name}'", name_token)
        self._expect(TokenType.LEFT_PARENTHESIS, f"'(' after '{written_name}'")
        arguments: Final = self._arguments(context)
        if len(arguments) != len(function.parameters):
            raise FunctionCallError(
                f"'{written_name}' takes {len(function.parameters)} argument"
                + ("" if len(function.parameters) == 1 else "s")
                + f" ({_parameters_text(function)}), but got {len(arguments)}",
                name_token,
            )
        checked: Final[list[Expression]] = []
        for parameter, argument in zip(function.parameters, arguments, strict=True):
            value = _reified(argument, parameter.data_type)
            if _is_untyped(value) or value.get_data_type() != parameter.data_type:
                raise FunctionCallError(
                    f"The parameter '{parameter.name}' of '{written_name}' is a {parameter.data_type}, not a "
                    + _type_text(value),
                    name_token,
                )
            checked.append(value)
        return FunctionCallExpression(
            function_name=function.name,
            library=library,
            written_name=written_name,
            arguments=checked,
            result_type=function.return_type,
        )

    def _record_literal(
        self,
        record_type: RecordType,
        context: _ParseContext,
    ) -> Expression:
        """`Entry {user: 'x', amount: 1}` (#332): every field exactly once, in any order."""
        opening: Final = self._expect(TokenType.LEFT_CURLY_BRACKET, f"'{{' after '{record_type}'")
        values: Final[dict[str, Expression]] = {}
        while self._current().type != TokenType.RIGHT_CURLY_BRACKET:
            field_token = self._expect(TokenType.IDENTIFIER, f"the name of a field of '{record_type}'")
            field_name = field_token.source_location.lexeme
            field_type = record_type.field_type(field_name)
            if field_type is None:
                raise UnknownFieldError(record_type, field_name, field_token)
            if field_name in values:
                raise RecordLiteralError(f"The field '{field_name}' is given twice", field_token)
            self._expect(TokenType.COLON, f"':' after the field '{field_name}'")
            value = _reified(self._expression(context, Precedence.UNKNOWN), field_type)
            if value.get_data_type() != field_type:
                raise RecordLiteralError(
                    f"The field '{field_name}' of '{record_type}' is a {field_type}, not a {value.get_data_type()}",
                    field_token,
                )
            values[field_name] = value
            if self._match(TokenType.COMMA) is None:
                break
        self._expect(TokenType.RIGHT_CURLY_BRACKET, f"'}}' after the fields of '{record_type}'")
        missing: Final = [field.name for field in record_type.fields if field.name not in values]
        if missing:
            raise RecordLiteralError(
                f"The '{record_type}' needs a value for every field; missing: {', '.join(missing)}", opening
            )
        return RecordLiteralExpression(
            record_type=record_type, fields={field.name: values[field.name] for field in record_type.fields}
        )

    def _field_access(
        self,
        left_operand: Expression,
        context: _ParseContext,
    ) -> Expression:
        """`e.user` (#332)."""
        self._expect(TokenType.DOT, "'.'")  # This is a double-check.
        field_token: Final = self._expect(TokenType.IDENTIFIER, "the name of a field after '.'")
        field_name: Final = field_token.source_location.lexeme
        operand_type: Final = _data_type_of(left_operand)
        field_type: Final = operand_type.field_type(field_name) if isinstance(operand_type, RecordType) else None
        if field_type is None:
            raise UnknownFieldError(operand_type, field_name, field_token)
        return FieldAccessExpression(operand=left_operand, field_name=field_name, data_type=field_type)

    def _namespaced_call(
        self,
        namespace_token: Token,
        context: _ParseContext,
    ) -> Expression:
        """A call of a built-in function in a namespace, e.g. `chat.send('hi')`."""
        namespace: Final = namespace_token.source_location.lexeme
        self._expect(TokenType.DOT, "'.'")  # This is a double-check.
        member: Final = self._expect(TokenType.IDENTIFIER, f"a function name after '{namespace}.'")
        written_name: Final = f"{namespace}.{member.source_location.lexeme}"
        if namespace not in BUILTIN_NAMESPACES:
            raise UnknownNamespaceError(namespace, namespace_token)
        function_name: Final = NAMESPACED_BUILTINS.get(written_name)
        if function_name is None:
            raise UnknownFunctionError(written_name, namespace_token)
        if self._current().type != TokenType.LEFT_PARENTHESIS:
            raise ExpectedTokenError(self._current(), f"'(' after '{written_name}'")
        return self._builtin_call(written_name, function_name, namespace_token, context)

    def _builtin_call(
        self,
        written_name: str,
        function_name: str,
        name_token: Token,
        context: _ParseContext,
    ) -> Expression:
        """A typed call of a built-in function (`BuiltinCallExpression`); the current token is the '('."""
        signature: Final = BUILTIN_SIGNATURES.get(function_name)
        if signature is None:
            if function_name in BUILTIN_FUNCTIONS:
                raise QuotedCallOnlyError(function_name, name_token)
            raise UnknownFunctionError(written_name, name_token)
        self._expect(TokenType.LEFT_PARENTHESIS, f"'(' after '{written_name}'")
        arguments: Final = self._arguments(context)
        if (
            function_name == "get"
            and len(arguments) == 3
            and isinstance(map_type := arguments[0].get_data_type(), MapType)
        ):
            # The default of `get(map, key, [])` gets the type of the map's values.
            arguments[2] = _reified(arguments[2], map_type.value_type)
        argument_types: Final[list[DataType]] = []
        for argument in arguments:
            if _is_untyped(argument):
                raise EmptyListLiteralWithoutTypeAnnotationError(_untyped_noun(argument))
            argument_types.append(argument.get_data_type())
        if not signature.accepts(argument_types):
            raise BuiltinArgumentTypeError(written_name, signature.parameters, argument_types, name_token)
        return BuiltinCallExpression(
            function_name=function_name,
            written_name=written_name,
            arguments=arguments,
            result_type=signature.result_for(argument_types),
        )

    def _arguments(
        self,
        context: _ParseContext,
    ) -> list[Expression]:
        """The arguments of a call, after the '(' up to and including the ')'."""
        arguments: Final[list[Expression]] = []
        while True:
            if self._match(TokenType.RIGHT_PARENTHESIS) is not None:
                break
            arguments.append(self._expression(context, Precedence.UNKNOWN))
            if self._match(TokenType.COMMA) is None:
                self._expect(TokenType.RIGHT_PARENTHESIS, "')' after function call arguments")
                break
        return arguments

    def _number_literal(
        self,
        _context: _ParseContext,
    ) -> Expression:
        number_token: Final = self._expect(TokenType.NUMBER_LITERAL, "number literal")  # This is a double-check.
        return NumberLiteralExpression(value=float(number_token.source_location.lexeme))

    def _string_literal(
        self,
        _context: _ParseContext,
    ) -> Expression:
        string_token: Final = self._expect(TokenType.STRING_LITERAL, "string literal")  # This is a double-check.
        return StringLiteralExpression.from_lexeme(string_token.source_location.lexeme)

    def _bool_literal(
        self,
        _context: _ParseContext,
    ) -> Expression:
        bool_token: Final = self._expect(TokenType.BOOL_LITERAL, "boolean literal")  # This is a double-check.
        lexeme: Final = bool_token.source_location.lexeme
        match lexeme:
            case "true":
                value = True
            case "false":
                value = False
            case _:
                msg: Final = f"unexpected boolean literal: {lexeme}"
                raise AssertionError(msg)
        return BoolLiteralExpression(value=value)

    def _unary_operation(
        self,
        context: _ParseContext,
    ) -> Expression:
        unary_operator: Final = _UNARY_OPERATOR_BY_TOKEN_TYPE.get(self._current().type)
        if unary_operator is None:
            msg: Final = f"unexpected unary operator: {self._current().type}"
            raise AssertionError(msg)
        self._advance()
        operand: Final = self._expression(context, Precedence.UNARY)
        return UnaryOperationExpression(operator=unary_operator, operand=operand)

    def _grouped_expression(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.LEFT_PARENTHESIS, "'('")  # This is a double-check.
        expression: Final = self._expression(context, Precedence.UNKNOWN)
        self._expect(TokenType.RIGHT_PARENTHESIS, "')' after grouped expression")
        return expression

    def _is_at_end(self) -> bool:
        return (
            self._current_index >= len(self._tokens) or self._tokens[self._current_index].type == TokenType.END_OF_INPUT
        )

    def _current(self) -> Token:
        return self._tokens[-1] if self._is_at_end() else self._tokens[self._current_index]

    def _peek(self, offset: int = 1) -> Token:
        """The token `offset` tokens after the current one."""
        return self._tokens[min(self._current_index + offset, len(self._tokens) - 1)]

    def _advance(self) -> Token:
        result: Final = self._current()
        if not self._is_at_end():
            self._current_index += 1
        return result

    def _match(self, token_type: TokenType) -> Optional[Token]:
        if self._is_at_end() or self._current().type != token_type:
            return None
        return self._advance()

    def _expect(self, token_type: TokenType, error_message: str) -> Token:
        token: Final = self._match(token_type)
        if token is None:
            raise ExpectedTokenError(self._current(), error_message)
        return token

    def _binary_expression(
        self,
        left_operand: Expression,
        context: _ParseContext,
    ) -> Expression:
        binary_operator: Final = _BINARY_OPERATOR_BY_TOKEN_TYPE.get(self._current().type)
        if binary_operator is None:
            msg = f"unexpected binary operator: {self._current().type}"
            raise AssertionError(msg)
        precedence: Final = Parser._PARSER_TABLE[self._current().type].infix_precedence
        operator_token: Final = self._advance()
        right_operand: Final = self._expression(context, precedence)
        try:
            expression: Final = BinaryOperationExpression(
                left=left_operand, operator=binary_operator, right=right_operand
            )
            if self._binary_operation_types is not None:
                self._binary_operation_types[operator_token.source_location.offset] = expression.get_data_type()
        except TypeError as e:
            raise ParserTypeError(str(e)) from e
        return expression

    def _ternary_expression(
        self,
        left_operand: Expression,
        context: _ParseContext,
    ) -> Expression:
        if not isinstance(left_operand.get_data_type(), BoolType):
            raise TernaryConditionTypeError(left_operand.get_data_type())

        self._expect(TokenType.QUESTION_MARK, "'?' in ternary expression")  # This is a double-check.
        true_expression: Final = self._expression(context, Precedence.TERNARY)
        self._expect(TokenType.COLON, "':' in ternary expression")
        false_expression: Final = self._expression(context, Precedence.TERNARY)

        true_data_type: Final = true_expression.get_data_type()
        false_data_type: Final = false_expression.get_data_type()
        if true_data_type != false_data_type:
            raise TernaryOperatorTypeError(true_data_type, false_data_type)

        return TernaryOperationExpression(
            condition=left_operand,
            true_expression=true_expression,
            false_expression=false_expression,
            data_type=true_data_type,
        )

    def _call_operation(
        self,
        left_operand: Expression,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.LEFT_PARENTHESIS, "'(' in function call")  # This is a double-check.
        arguments: Final = self._arguments(context)
        operand_type: Final = left_operand.get_data_type()
        if not isinstance(operand_type, StringType):
            raise TypeNotCallableError(operand_type)
        return CallOperationExpression(
            callee=left_operand,
            arguments=arguments,
        )

    def _list_literal(
        self,
        context: _ParseContext,
    ) -> Expression:
        opening: Final = self._expect(TokenType.LEFT_SQUARE_BRACKET, "'[' in list literal")  # This is a double-check.
        if self._match(TokenType.COLON) is not None:
            # `[:]`, the empty map (#332).
            self._expect(TokenType.RIGHT_SQUARE_BRACKET, "']' after '[:' (the empty map)")
            return EmptyMapLiteralExpression()
        elements: Final[list[Expression]] = []
        while True:
            if self._match(TokenType.RIGHT_SQUARE_BRACKET) is not None:
                break
            element = self._expression(context, Precedence.UNKNOWN)
            if not elements and self._current().type == TokenType.COLON:
                return self._map_literal(element, opening, context)
            elements.append(element)
            if self._match(TokenType.COMMA) is None:
                self._expect(TokenType.RIGHT_SQUARE_BRACKET, "']' after list literal elements")
                break

        if not elements:
            return ListOfEmptyListsLiteralExpression(nested_empty_lists=[])

        # Empty list and map literals inside the list are not considered during type checking: they get the type of
        # the other elements. At least one other element must be present to infer the list's element type.
        inferred_element_type: Optional[DataType] = None
        for element in elements:
            if _is_untyped(element):
                continue
            element_type = element.get_data_type()
            if inferred_element_type is None:
                inferred_element_type = element_type
            elif inferred_element_type != element_type:
                raise ListElementTypeMismatchError(inferred_element_type, element_type)

        if inferred_element_type is None:
            return ListOfEmptyListsLiteralExpression(
                nested_empty_lists=cast(list[ListOfEmptyListsLiteralExpression | EmptyMapLiteralExpression], elements)
            )
        inferred_elements: Final[list[Expression]] = []
        for element in elements:
            if not _is_untyped(element):
                inferred_elements.append(element)
                continue
            try:
                inferred_elements.append(_reified(element, inferred_element_type))
            except ParserError:
                # There are empty literals inside this list, but also an element of another type.
                expected: DataType = (
                    ListType(of_type=inferred_element_type)
                    if isinstance(element, ListOfEmptyListsLiteralExpression)
                    else MapType(key_type=StringType(), value_type=inferred_element_type)
                )
                raise ListElementTypeMismatchError(expected_type=expected, actual_type=inferred_element_type) from None
        return ListLiteralExpression(
            elements=inferred_elements,
            element_type=inferred_element_type,
        )

    def _map_literal(
        self,
        first_key: Expression,
        opening: Token,
        context: _ParseContext,
    ) -> Expression:
        """`['a': 1, 'b': 2]` (#332), after the first key. A key with a ternary needs brackets:
        `[(c ? 'x' : 'y'): 1]`."""
        pairs: Final[list[tuple[Expression, Expression]]] = []
        key = first_key
        while True:
            self._expect(TokenType.COLON, "':' after the key of a map entry")
            pairs.append((key, self._expression(context, Precedence.UNKNOWN)))
            if self._match(TokenType.COMMA) is None:
                self._expect(TokenType.RIGHT_SQUARE_BRACKET, "']' after the entries of the map")
                break
            if self._match(TokenType.RIGHT_SQUARE_BRACKET) is not None:
                break
            key = self._expression(context, Precedence.UNKNOWN)
        key_type: Optional[DataType] = None
        value_type: Optional[DataType] = None
        for key_expression, value_expression in pairs:
            if _is_untyped(key_expression):
                raise MapLiteralError("The keys of a map are strings or numbers", opening)
            this_key_type = key_expression.get_data_type()
            if not isinstance(this_key_type, StringType | NumberType):
                raise MapLiteralError(f"The keys of a map are strings or numbers, not '{this_key_type}'", opening)
            if key_type is not None and this_key_type != key_type:
                raise MapLiteralError(f"All keys of a map have one type: '{key_type}' and '{this_key_type}'", opening)
            key_type = this_key_type
            if _is_untyped(value_expression):
                continue
            this_value_type = value_expression.get_data_type()
            if value_type is not None and this_value_type != value_type:
                raise MapLiteralError(
                    f"All values of a map have one type: '{value_type}' and '{this_value_type}'", opening
                )
            value_type = this_value_type
        if key_type is None:
            raise AssertionError("A map literal has at least one entry here.")
        if value_type is None:
            raise MapLiteralError(
                "The type of the map's values can't be deduced: give the map a type annotation", opening
            )
        return MapLiteralExpression(
            key_type=key_type,
            value_type=value_type,
            entries=[MapLiteralEntry(key=key, value=_reified(value, value_type)) for key, value in pairs],
        )

    def _subscript_operator(
        self,
        left_operand: Expression,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.LEFT_SQUARE_BRACKET, "'[' in subscript operation")  # This is a double-check.
        index_expression: Final = self._expression(context, Precedence.UNKNOWN)
        self._expect(TokenType.RIGHT_SQUARE_BRACKET, "']' after subscript index")
        operand_type: Final = left_operand.get_data_type()
        index_type: Final = index_expression.get_data_type()
        match operand_type, index_type:
            case StringType(), NumberType():
                return SubscriptOperationExpression(
                    operand=left_operand,
                    index=index_expression,
                    data_type=StringType(),
                )
            case ListType(of_type=element_type), NumberType():
                return SubscriptOperationExpression(
                    operand=left_operand,
                    index=index_expression,
                    data_type=element_type,
                )
            case MapType(key_type=key_type, value_type=value_type), _ if index_type == key_type:
                return SubscriptOperationExpression(
                    operand=left_operand,
                    index=index_expression,
                    data_type=value_type,
                )
            case _, _:
                raise SubscriptOperatorTypeError(operand_type, index_type)

    def _list_comprehension(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.FOR, "'for' in list comprehension")  # This is a double-check.
        iterable: Final = self._expression(context, Precedence.UNKNOWN)
        iterable_type: Final = iterable.get_data_type()
        loop_variable_type: DataType
        match iterable_type:
            case StringType():
                loop_variable_type = StringType()
            case ListType(of_type=element_type):
                loop_variable_type = element_type
            case _:
                raise TypeNotIterableError(iterable_type)

        self._expect(TokenType.AS, "'as' in list comprehension")
        loop_variable_identifier: Final = self._expect(TokenType.IDENTIFIER, "loop variable name")
        loop_variable_name: Final = loop_variable_identifier.source_location.lexeme
        self._ensure_not_shadowed(loop_variable_name, context)
        context.variable_definitions.append(
            VariableDefinitionStatement(
                variable_name=loop_variable_name,
                data_type=loop_variable_type,
                initial_value=_create_default_value_expression(loop_variable_type),
            )
        )
        condition: Final = (
            self._expression(context, Precedence.UNKNOWN) if self._match(TokenType.IF) is not None else None
        )
        if condition is not None and not isinstance(condition.get_data_type(), BoolType):
            raise ListComprehensionConditionTypeError(condition.get_data_type())
        self._expect(TokenType.YEET, "'yeet' in list comprehension")
        if self._current().type == TokenType.FOR:
            # For better readability, we forbid nested list comprehensions without explicit parentheses.
            raise NestedListComprehensionsWithoutParenthesesError()

        yield_expression: Final = self._expression(context, Precedence.UNKNOWN)
        # We remove the loop variable from the context after parsing the comprehension. This way, we simulate
        # having scopes, although we don't really support scopes.
        context.variable_definitions.pop()
        return ListComprehensionExpression(
            iterable=iterable,
            element_variable_name=loop_variable_name,
            condition=condition,
            expression=yield_expression,
        )

    def _fold(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.FOLD, "'fold' in fold expression")  # This is a double-check.
        iterable: Final = self._expression(context, Precedence.UNKNOWN)
        iterable_type: Final = iterable.get_data_type()
        element_type: DataType
        match iterable_type:
            case StringType():
                element_type = StringType()
            case ListType(of_type=element_type_):
                element_type = element_type_
            case _:
                raise TypeNotIterableError(iterable_type)
        self._expect(TokenType.AS, "'as' in fold expression")
        start_value: Final = self._expression(context, Precedence.UNKNOWN)
        start_value_type: Final = start_value.get_data_type()
        self._expect(TokenType.COMMA, "',' after start value in fold expression")
        accumulator_identifier: Final = self._expect(TokenType.IDENTIFIER, "accumulator identifier")
        accumulator_name: Final = accumulator_identifier.source_location.lexeme
        self._ensure_not_shadowed(accumulator_name, context)
        self._expect(TokenType.COMMA, "',' in fold expression")
        element_identifier: Final = self._expect(TokenType.IDENTIFIER, "element identifier")
        element_name: Final = element_identifier.source_location.lexeme
        self._ensure_not_shadowed(element_name, context)
        self._expect(TokenType.WITH, "'with' in fold expression")
        context.variable_definitions.append(
            VariableDefinitionStatement(
                variable_name=accumulator_name,
                data_type=start_value_type,
                initial_value=_create_default_value_expression(ListType(of_type=element_type)),
            )
        )
        context.variable_definitions.append(
            VariableDefinitionStatement(
                variable_name=element_name,
                data_type=element_type,
                initial_value=_create_default_value_expression(element_type),
            )
        )
        fold_expression: Final = self._expression(context, Precedence.UNKNOWN)
        fold_expression_type: Final = fold_expression.get_data_type()
        if fold_expression_type != start_value_type:
            raise FoldExpressionTypeError(
                expected_type=element_type,
                actual_type=fold_expression_type,
            )
        # We remove the accumulator and element variables from the context after parsing the fold expression.
        # This way, we simulate having scopes, although we don't really support scopes.
        context.variable_definitions.pop()
        context.variable_definitions.pop()
        return FoldExpression(
            iterable=iterable,
            start=start_value,
            accumulator_variable_name=accumulator_name,
            element_variable_name=element_name,
            expression=fold_expression,
        )

    def _split(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.SPLIT, "'split' keyword")  # This is a double-check.
        self._expect(TokenType.LEFT_PARENTHESIS, "'(' after split")

        # Parse the first argument (the string to split)
        string_expression: Final = self._expression(context, Precedence.UNKNOWN)
        string_type: Final = string_expression.get_data_type()
        if not isinstance(string_type, StringType):
            raise ParserTypeError(f"split expects a string as the first argument, got '{string_type}'")

        # Check if there's a delimiter argument
        delimiter_expression: Optional[Expression] = None
        if self._match(TokenType.COMMA) is not None:
            # Check if this is just a trailing comma (no second argument)
            if self._current().type != TokenType.RIGHT_PARENTHESIS:
                delimiter_expression = self._expression(context, Precedence.UNKNOWN)
                delimiter_type: Final = delimiter_expression.get_data_type()
                if not isinstance(delimiter_type, StringType):
                    raise ParserTypeError(f"split expects a string as the second argument, got '{delimiter_type}'")
                # Allow trailing comma after second argument
                self._match(TokenType.COMMA)

        self._expect(TokenType.RIGHT_PARENTHESIS, "')' after split arguments")

        return SplitExpression(
            string_expression=string_expression,
            delimiter_expression=delimiter_expression,
        )

    def _join(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.JOIN, "'join' keyword")  # This is a double-check.
        self._expect(TokenType.LEFT_PARENTHESIS, "'(' after join")

        # Parse the first argument (the list to join)
        list_expression: Final = self._expression(context, Precedence.UNKNOWN)
        list_type: Final = list_expression.get_data_type()
        if not isinstance(list_type, ListType):
            raise ParserTypeError(f"join expects a list as the first argument, got '{list_type}'")
        if not isinstance(list_type.of_type, StringType):
            raise ParserTypeError(f"join expects a list of strings, got '{list_type}'")

        # Check if there's a delimiter argument
        delimiter_expression: Optional[Expression] = None
        if self._match(TokenType.COMMA) is not None:
            # Check if this is just a trailing comma (no second argument)
            if self._current().type != TokenType.RIGHT_PARENTHESIS:
                delimiter_expression = self._expression(context, Precedence.UNKNOWN)
                delimiter_type: Final = delimiter_expression.get_data_type()
                if not isinstance(delimiter_type, StringType):
                    raise ParserTypeError(f"join expects a string as the second argument, got '{delimiter_type}'")
                # Allow trailing comma after second argument
                self._match(TokenType.COMMA)

        self._expect(TokenType.RIGHT_PARENTHESIS, "')' after join arguments")

        return JoinExpression(
            list_expression=list_expression,
            delimiter_expression=delimiter_expression,
        )

    def _sort(
        self,
        context: _ParseContext,
    ) -> Expression:
        self._expect(TokenType.SORT, "'sort' keyword")  # This is a double-check.
        self._expect(TokenType.LEFT_PARENTHESIS, "'(' after sort")

        # Parse the list expression
        list_expression: Final = self._expression(context, Precedence.UNKNOWN)
        list_type: Final = list_expression.get_data_type()
        if not isinstance(list_type, ListType):
            raise ParserTypeError(f"sort expects a list as the first argument, got '{list_type}'")

        # Check if semicolon is present (optional for list<number>)
        if self._match(TokenType.SEMICOLON) is None:
            # No semicolon - only allowed for list<number>
            if not isinstance(list_type.of_type, NumberType):
                raise ParserTypeError(
                    f"sort without comparison expression is only allowed for list<number>, got '{list_type}'"
                )
            self._expect(TokenType.RIGHT_PARENTHESIS, "')' after sort expression")
            return SortExpression(
                list_expression=list_expression,
                lhs_variable_name=None,
                rhs_variable_name=None,
                comparison_expression=None,
            )

        # Semicolon present - parse full comparison syntax
        lhs_identifier: Final = self._expect(TokenType.IDENTIFIER, "lhs identifier in sort")
        lhs_name: Final = lhs_identifier.source_location.lexeme
        self._ensure_not_shadowed(lhs_name, context)

        self._expect(TokenType.COMMA, "',' between lhs and rhs identifiers in sort")

        rhs_identifier: Final = self._expect(TokenType.IDENTIFIER, "rhs identifier in sort")
        rhs_name: Final = rhs_identifier.source_location.lexeme
        self._ensure_not_shadowed(rhs_name, context)

        # Add temporary variables to context for type checking
        element_type: Final = list_type.of_type
        context.variable_definitions.append(
            VariableDefinitionStatement(
                variable_name=lhs_name,
                data_type=element_type,
                initial_value=_create_default_value_expression(element_type),
            )
        )
        context.variable_definitions.append(
            VariableDefinitionStatement(
                variable_name=rhs_name,
                data_type=element_type,
                initial_value=_create_default_value_expression(element_type),
            )
        )

        self._expect(TokenType.YEET, "'yeet' in sort expression")

        comparison_expression: Final = self._expression(context, Precedence.UNKNOWN)
        comparison_type: Final = comparison_expression.get_data_type()
        if not isinstance(comparison_type, BoolType):
            raise ParserTypeError(f"sort comparison expression must return bool, got '{comparison_type}'")

        # Remove temporary variables from context
        context.variable_definitions.pop()
        context.variable_definitions.pop()

        self._expect(TokenType.RIGHT_PARENTHESIS, "')' after sort expression")

        return SortExpression(
            list_expression=list_expression,
            lhs_variable_name=lhs_name,
            rhs_variable_name=rhs_name,
            comparison_expression=comparison_expression,
        )

    def _ensure_not_a_type(self, name: str) -> None:
        """A new name (of a store, parameter, variable, ...) mustn't be the name of a type, a function or an imported
        library."""
        if name in self._types:
            raise NameIsATypeError(name)
        if name in self._functions:
            raise NameTakenError(name, "a function")
        if name in self._imports:
            raise NameTakenError(name, "an imported library")

    def _ensure_name_free(self, name: str) -> None:
        self._ensure_not_a_type(name)

    def _ensure_not_shadowed(
        self,
        identifier_name: str,
        context: _ParseContext,
    ) -> None:
        self._ensure_not_a_type(identifier_name)
        if next((store.name for store in context.stores if store.name == identifier_name), None) is not None:
            raise VariableShadowsStoreError(identifier_name)
        if (
            next((parameter.name for parameter in context.parameters if parameter.name == identifier_name), None)
            is not None
        ):
            raise VariableShadowsParameterError(identifier_name)
        if (
            next(
                (
                    definition
                    for definition in context.variable_definitions
                    if definition.variable_name == identifier_name
                ),
                None,
            )
            is not None
        ):
            raise VariableRedefinitionError(identifier_name)

    _PARSER_TABLE = {
        TokenType.COLON: _TableEntry.unused(),
        TokenType.COMMA: _TableEntry.unused(),
        TokenType.DOLLAR: _TableEntry(_unary_operation, None, Precedence.UNARY),
        TokenType.EXCLAMATION_MARK: _TableEntry(_unary_operation, None, Precedence.UNARY),
        TokenType.HASH: _TableEntry(_unary_operation, None, Precedence.UNARY),
        TokenType.QUESTION_MARK: _TableEntry(_unary_operation, _ternary_expression, Precedence.TERNARY),
        TokenType.SEMICOLON: _TableEntry.unused(),
        TokenType.EQUALS: _TableEntry.unused(),
        TokenType.EQUALS_EQUALS: _TableEntry(None, _binary_expression, Precedence.EQUALITY),
        TokenType.EXCLAMATION_MARK_EQUALS: _TableEntry(None, _binary_expression, Precedence.EQUALITY),
        TokenType.LESS_THAN: _TableEntry(None, _binary_expression, Precedence.COMPARISON),
        TokenType.LESS_THAN_EQUALS: _TableEntry(None, _binary_expression, Precedence.COMPARISON),
        TokenType.GREATER_THAN: _TableEntry(None, _binary_expression, Precedence.COMPARISON),
        TokenType.GREATER_THAN_EQUALS: _TableEntry(None, _binary_expression, Precedence.COMPARISON),
        TokenType.DOT_DOT_EQUALS: _TableEntry(None, _binary_expression, Precedence.RANGE),
        TokenType.DOT_DOT_LESS_THAN: _TableEntry(None, _binary_expression, Precedence.RANGE),
        TokenType.PLUS: _TableEntry(_unary_operation, _binary_expression, Precedence.SUM),
        TokenType.MINUS: _TableEntry(_unary_operation, _binary_expression, Precedence.SUM),
        TokenType.ASTERISK: _TableEntry(None, _binary_expression, Precedence.PRODUCT),
        TokenType.PERCENT: _TableEntry(None, _binary_expression, Precedence.PRODUCT),
        TokenType.SLASH: _TableEntry(None, _binary_expression, Precedence.PRODUCT),
        TokenType.LEFT_PARENTHESIS: _TableEntry(_grouped_expression, _call_operation, Precedence.CALL),
        TokenType.RIGHT_PARENTHESIS: _TableEntry.unused(),
        TokenType.LEFT_SQUARE_BRACKET: _TableEntry(_list_literal, _subscript_operator, Precedence.CALL),
        TokenType.RIGHT_SQUARE_BRACKET: _TableEntry.unused(),
        TokenType.DOT: _TableEntry(None, _field_access, Precedence.CALL),
        TokenType.LEFT_CURLY_BRACKET: _TableEntry.unused(),
        TokenType.RIGHT_CURLY_BRACKET: _TableEntry.unused(),
        TokenType.PERMISSION: _TableEntry.unused(),
        TokenType.STORE: _TableEntry.unused(),
        TokenType.PARAMS: _TableEntry.unused(),
        TokenType.PRINT: _TableEntry.unused(),
        TokenType.LET: _TableEntry.unused(),
        TokenType.IF_BLOCK: _TableEntry.unused(),
        TokenType.ELSE: _TableEntry.unused(),
        TokenType.WHILE: _TableEntry.unused(),
        TokenType.BREAK: _TableEntry.unused(),
        TokenType.CONTINUE: _TableEntry.unused(),
        TokenType.TYPE: _TableEntry.unused(),
        TokenType.FUNCTION: _TableEntry.unused(),
        TokenType.RETURN: _TableEntry.unused(),
        TokenType.IMPORT: _TableEntry.unused(),
        TokenType.AS_IMPORT: _TableEntry.unused(),
        TokenType.TILDE_GREATER_THAN: _TableEntry.unused(),
        TokenType.IDENTIFIER: _TableEntry(_identifier, None, Precedence.UNARY),
        TokenType.STRING_LITERAL: _TableEntry(_string_literal, None, Precedence.UNARY),
        TokenType.NUMBER_LITERAL: _TableEntry(_number_literal, None, Precedence.UNARY),
        TokenType.BOOL_LITERAL: _TableEntry(_bool_literal, None, Precedence.UNARY),
        TokenType.STRING: _TableEntry.unused(),
        TokenType.NUMBER: _TableEntry.unused(),
        TokenType.BOOL: _TableEntry.unused(),
        TokenType.LIST: _TableEntry.unused(),
        TokenType.AND: _TableEntry(None, _binary_expression, Precedence.AND),
        TokenType.OR: _TableEntry(None, _binary_expression, Precedence.OR),
        TokenType.NOT: _TableEntry(_unary_operation, None, Precedence.UNARY),
        TokenType.FOR: _TableEntry(_list_comprehension, None, Precedence.UNKNOWN),
        TokenType.AS: _TableEntry.unused(),
        TokenType.IF: _TableEntry.unused(),
        TokenType.YEET: _TableEntry.unused(),
        TokenType.FOLD: _TableEntry(_fold, None, Precedence.UNKNOWN),
        TokenType.WITH: _TableEntry.unused(),
        TokenType.SPLIT: _TableEntry(_split, None, Precedence.UNKNOWN),
        TokenType.JOIN: _TableEntry(_join, None, Precedence.UNKNOWN),
        TokenType.SORT: _TableEntry(_sort, None, Precedence.UNKNOWN),
        TokenType.END_OF_INPUT: _TableEntry.unused(),
    }

    if set(_PARSER_TABLE) != set(TokenType):
        missing_tokens: Final = set(TokenType) - set(_PARSER_TABLE)
        msg: Final = f"Parser table is missing entries for token types: {missing_tokens}"
        raise AssertionError(msg)


# The sections of a script, in their order (`Parser._reject_misplaced`).
_PERMISSION_SECTION: Final = 0
_IMPORT_SECTION: Final = 1
_TYPE_SECTION: Final = 2
_STORE_SECTION: Final = 3
_PARAMS_SECTION: Final = 4
_FUNCTION_SECTION: Final = 5
_SECTIONS: Final = {
    TokenType.PERMISSION: _PERMISSION_SECTION,
    TokenType.IMPORT: _IMPORT_SECTION,
    TokenType.TYPE: _TYPE_SECTION,
    TokenType.STORE: _STORE_SECTION,
    TokenType.PARAMS: _PARAMS_SECTION,
    TokenType.FUNCTION: _FUNCTION_SECTION,
}


def _library_type(library: Script, name: str) -> Optional[RecordType]:
    return next((record_type for record_type in library.types if record_type.name == name), None)


def _parameters_text(function: FunctionDefinition) -> str:
    return ", ".join(f"{parameter.name}: {parameter.data_type}" for parameter in function.parameters)


def _type_text(expression: Expression) -> str:
    return _untyped_noun(expression) if _is_untyped(expression) else str(expression.get_data_type())


def _always_returns(statements: list[Statement]) -> bool:
    """Whether every path through the statements ends with `RETURN` (#331): the last statement is a `RETURN`, or an `IF`
    with an `ELSE` whose branches all return. A `WHILE` never counts, also `WHILE true`."""
    if not statements:
        return False
    match statements[-1]:
        case ReturnStatement():
            return True
        case IfStatement(then_body=then_body, else_body=else_body):
            return else_body is not None and _always_returns(then_body) and _always_returns(else_body)
        case _:
            return False


def _is_untyped(expression: Expression) -> bool:
    """Whether the expression is an empty list or map literal (or a list of them), which gets its type from where it
    is used."""
    return isinstance(expression, ListOfEmptyListsLiteralExpression | EmptyMapLiteralExpression)


def _untyped_noun(expression: Expression) -> str:
    return "map" if isinstance(expression, EmptyMapLiteralExpression) else "list"


def _data_type_of(expression: Expression) -> DataType:
    if _is_untyped(expression):
        raise EmptyListLiteralWithoutTypeAnnotationError(_untyped_noun(expression))
    try:
        return expression.get_data_type()
    except TypeError as e:
        raise ParserTypeError(str(e)) from e


def _reified(expression: Expression, data_type: DataType) -> Expression:
    """The expression with the type `data_type` if it is an empty list or map literal (`[]`, `[[], []]`, `[:]`), which
    gets its type from where it is used; any other expression as it is."""
    match expression:
        case EmptyMapLiteralExpression():
            if not isinstance(data_type, MapType):
                raise EmptyListLiteralAssignmentToNonListError(data_type, "map")
            return MapLiteralExpression(key_type=data_type.key_type, value_type=data_type.value_type, entries=[])
        case ListOfEmptyListsLiteralExpression(nested_empty_lists=nested):
            if not isinstance(data_type, ListType):
                raise EmptyListLiteralAssignmentToNonListError(data_type)
            if nested and not isinstance(data_type.of_type, ListType | MapType):
                raise ExpectedEmptyListLiteralError(len(nested))
            return ListLiteralExpression(
                elements=[_reified(element, data_type.of_type) for element in nested], element_type=data_type.of_type
            )
        case _:
            return expression


def _initialized(value: Expression, annotated_type: Optional[DataType], name: str) -> Expression:
    """The initial value of a variable or store, with the annotated type (if any). An empty list or map literal needs
    the annotation."""
    if annotated_type is None:
        if _is_untyped(value):
            raise EmptyListLiteralWithoutTypeAnnotationError(_untyped_noun(value))
        return value
    if _is_untyped(value):
        try:
            return _reified(value, annotated_type)
        except EmptyListLiteralAssignmentToNonListError:
            raise InitializationTypeError(name, annotated_type, None) from None
    value_type: Final = value.get_data_type()
    if value_type != annotated_type:
        raise InitializationTypeError(name, annotated_type, value_type)
    return value


def _create_default_value_expression(data_type: DataType) -> Expression:
    match data_type:
        case StringType():
            return StringLiteralExpression(value="")
        case NumberType():
            return NumberLiteralExpression(value=0.0)
        case BoolType():
            return BoolLiteralExpression(value=False)
        case ListType(of_type=element_type):
            return ListLiteralExpression(elements=[], element_type=element_type)
        case MapType(key_type=key_type, value_type=value_type):
            return MapLiteralExpression(key_type=key_type, value_type=value_type, entries=[])
        case RecordType(fields=fields):
            return RecordLiteralExpression(
                record_type=data_type,
                fields={field.name: _create_default_value_expression(field.data_type) for field in fields},
            )
