"""Tests of the parser: statements and blocks (spec §3.4), statement-level rules (§3.7) and error recovery in blocks."""

from typing import Final

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.source import Position


def _body(code: str) -> ast.Block:
    """The body of `function f() { <code> }`; fails if there are diagnostics."""
    result: Final = parse(f"function f() {{ {code} }}")
    assert result.diagnostics == (), result.diagnostics
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    return function.body


def _statement(code: str) -> ast.Statement:
    body: Final = _body(code)
    assert len(body.statements) == 1, body
    assert body.value is None
    return body.statements[0]


def _diagnostics(code: str) -> tuple[Diagnostic, ...]:
    return parse(f"function f() {{\n{code}\n}}").diagnostics


def _single_diagnostic(code: str) -> Diagnostic:
    diagnostics: Final = _diagnostics(code)
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


def _name_of(expression: ast.Expression) -> str:
    assert isinstance(expression, ast.NameReference)
    return expression.name.text


def _dotted(expression: ast.Expression) -> str:
    """`a.b?.c[…](…)` written back compactly, for checking the shape of postfix chains."""
    match expression:
        case ast.NameReference(name=name):
            return name.text
        case ast.FieldAccess(target=target, field=field, optional=optional):
            return f"{_dotted(target)}{'?.' if optional else '.'}{field.text}"
        case ast.Index(target=target, index=index):
            return f"{_dotted(target)}[{_dotted(index)}]"
        case ast.Call(callee=callee, arguments=arguments):
            return f"{_dotted(callee)}({', '.join(_dotted(argument) for argument in arguments)})"
        case ast.IntLiteral(value=value):
            return str(value)
        case _:
            return type(expression).__name__


# `let`.


def test_let() -> None:
    statement: Final = _statement("let total = 1;")
    assert isinstance(statement, ast.LetStatement)
    assert not statement.mutable
    assert isinstance(statement.target, ast.BindingPattern)
    assert statement.target.name.text == "total"
    assert statement.type is None
    assert isinstance(statement.value, ast.IntLiteral)
    assert (statement.span.start, statement.span.end) == (Position(1, 16), Position(1, 30))


def test_let_mutable_with_type() -> None:
    statement: Final = _statement("let mutable xs: List<Int> = ys;")
    assert isinstance(statement, ast.LetStatement)
    assert statement.mutable
    assert isinstance(statement.type, ast.NamedType)
    assert statement.type.name.text == "List"


def test_let_underscore_discards() -> None:
    statement: Final = _statement('let _ = tts.say("hi");')
    assert isinstance(statement, ast.LetStatement)
    assert isinstance(statement.target, ast.WildcardPattern)
    assert _dotted(statement.value) == "tts.say(StringLiteral)"


def test_underscore_prefixed_names_are_bindings() -> None:
    statement: Final = _statement("let _unused = 1;")
    assert isinstance(statement, ast.LetStatement)
    assert isinstance(statement.target, ast.BindingPattern)


def test_let_with_a_variant_pattern() -> None:
    # Tour example 2.
    statement: Final = _statement("let Trigger::Reward(redemption) = trigger;")
    assert isinstance(statement, ast.LetStatement)
    target: Final = statement.target
    assert isinstance(target, ast.VariantPattern)
    assert (target.library, target.enum.text, target.variant.text) == (None, "Trigger", "Reward")
    assert target.arguments is not None
    (argument,) = target.arguments
    assert isinstance(argument, ast.BindingPattern)
    assert argument.name.text == "redemption"
    assert target.span.start == Position(1, 20)


def test_let_with_library_variant_and_nested_patterns() -> None:
    statement: Final = _statement("let lib.Wrapper::Pair(_, Inner::Only(x),) = value;")
    assert isinstance(statement, ast.LetStatement)
    target: Final = statement.target
    assert isinstance(target, ast.VariantPattern)
    assert target.library is not None
    assert (target.library.text, target.enum.text, target.variant.text) == ("lib", "Wrapper", "Pair")
    assert target.arguments is not None
    wildcard, inner = target.arguments
    assert isinstance(wildcard, ast.WildcardPattern)
    assert isinstance(inner, ast.VariantPattern)
    assert inner.arguments is not None
    assert isinstance(inner.arguments[0], ast.BindingPattern)


def test_let_with_a_variant_without_data() -> None:
    statement: Final = _statement("let Unit::Only = value;")
    assert isinstance(statement, ast.LetStatement)
    assert isinstance(statement.target, ast.VariantPattern)
    assert statement.target.arguments is None


def test_let_mutable_needs_a_plain_name() -> None:
    diagnostic: Final = _single_diagnostic("let mutable Trigger::Raid(event) = trigger;")
    assert diagnostic.code is DiagnosticCode.MUTABLE_PATTERN
    assert diagnostic.message == "`let mutable` needs a plain name: `let mutable name = …;`"
    assert (diagnostic.start, diagnostic.end) == (Position(2, 13), Position(2, 33))
    assert _single_diagnostic("let mutable _ = f();").code is DiagnosticCode.MUTABLE_PATTERN


def test_let_needs_a_value() -> None:
    diagnostic: Final = _single_diagnostic("let x;")
    assert diagnostic.message == "expected `=` and a value (`let` always needs a value), found `;`"


def test_a_variant_pattern_without_data_has_no_parentheses() -> None:
    diagnostic: Final = _single_diagnostic("let E::V() = v;")
    assert diagnostic.message == "a variant pattern without fields has no parentheses: write `E::V`"


def test_let_needs_a_pattern() -> None:
    assert _single_diagnostic("let 5 = x;").message == "expected a pattern, found `5`"


# Assignments and places.


@pytest.mark.parametrize("operator", list(ast.AssignOperator))
def test_assignment_operators(operator: ast.AssignOperator) -> None:
    statement: Final = _statement(f"count {operator.value} 2;")
    assert isinstance(statement, ast.AssignStatement)
    assert statement.operator is operator
    assert statement.place.name.text == "count"
    assert statement.place.library is None
    assert statement.place.indices == ()


def test_assignment_to_a_per_user_store_entry() -> None:
    statement: Final = _statement("points[target] += 10;")
    assert isinstance(statement, ast.AssignStatement)
    place: Final = statement.place
    assert place.name.text == "points"
    assert [_name_of(index) for index in place.indices] == ["target"]
    assert (place.span.start, place.span.end) == (Position(1, 16), Position(1, 30))


def test_assignment_to_nested_elements() -> None:
    statement: Final = _statement("grid[row][column] = 1;")
    assert isinstance(statement, ast.AssignStatement)
    assert [_name_of(index) for index in statement.place.indices] == ["row", "column"]


def test_assignment_to_a_library_store() -> None:
    statement: Final = _statement("history.entries[key] = entry;")
    assert isinstance(statement, ast.AssignStatement)
    place: Final = statement.place
    assert place.library is not None
    assert (place.library.text, place.name.text) == ("history", "entries")
    assert [_name_of(index) for index in place.indices] == ["key"]


@pytest.mark.parametrize("target", ["f()", "a.b.c", "xs[0].name", "a?.b", "(1)", "f()[0]"])
def test_invalid_assignment_targets(target: str) -> None:
    diagnostic: Final = _single_diagnostic(f"{target} = 1;")
    assert diagnostic.code is DiagnosticCode.INVALID_ASSIGNMENT_TARGET
    assert diagnostic.message == (
        "can't assign to this with `=`: only variables, stores and list or map elements (`xs[i]`, "
        + "`lib.store[key]`) can be assigned; records are immutable"
    )
    assert diagnostic.start == Position(2, 1 if target != "(1)" else 2)


def test_parsing_goes_on_after_an_invalid_assignment_target() -> None:
    result: Final = parse("function f() {\n    f() = 1;\n    go();\n}")
    assert [d.code for d in result.diagnostics] == [DiagnosticCode.INVALID_ASSIGNMENT_TARGET]
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert len(function.body.statements) == 1


# Expression statements (§3.7).


def test_call_statements() -> None:
    body: Final = _body('chat.send("hi"); greet(user); x.f(); 1.max(2); xs[0].show(); a?.b();')
    assert [
        _dotted(statement.expression) for statement in body.statements if isinstance(statement, ast.ExpressionStatement)
    ] == [
        "chat.send(StringLiteral)",
        "greet(user)",
        "x.f()",
        "1.max(2)",
        "xs[0].show()",
        "a?.b()",
    ]
    assert all(isinstance(statement, ast.ExpressionStatement) and statement.semicolon for statement in body.statements)


@pytest.mark.parametrize("code", ["x;", "42;", '"text";', "xs[0];", "a.b;", "true;"])
def test_only_calls_can_be_statements(code: str) -> None:
    diagnostic: Final = _single_diagnostic(code)
    assert diagnostic.code is DiagnosticCode.NOT_A_STATEMENT
    assert diagnostic.message == "only calls can be statements: this value would be unused"
    assert (diagnostic.start, diagnostic.end) == (Position(2, 1), Position(2, len(code)))


def test_block_like_statements_need_no_semicolon() -> None:
    body: Final = _body("if ready { go(); } { inner(); } if a { b(); } else { c(); }; done();")
    first, second, third, fourth = body.statements
    assert isinstance(first, ast.ExpressionStatement)
    assert isinstance(first.expression, ast.IfExpression)
    assert not first.semicolon
    assert isinstance(second, ast.ExpressionStatement)
    assert isinstance(second.expression, ast.Block)
    assert isinstance(third, ast.ExpressionStatement)
    assert third.semicolon
    assert isinstance(fourth, ast.ExpressionStatement)
    assert body.value is None


def test_else_if_chains() -> None:
    statement: Final = _statement("if a { x(); } else if b { y(); } else { z(); };")
    assert isinstance(statement, ast.ExpressionStatement)
    outer: Final = statement.expression
    assert isinstance(outer, ast.IfExpression)
    assert isinstance(outer.else_branch, ast.IfExpression)
    assert isinstance(outer.else_branch.else_branch, ast.Block)


def test_stray_semicolon_in_a_block() -> None:
    diagnostic: Final = _single_diagnostic("go();;")
    assert diagnostic.code is DiagnosticCode.STRAY_SEMICOLON
    assert diagnostic.message == "stray `;`: remove it"
    assert diagnostic.start == Position(2, 6)
    assert _single_diagnostic(";").code is DiagnosticCode.STRAY_SEMICOLON


# Block values.


def test_trailing_expression_is_the_block_value() -> None:
    body: Final = _body("let a = 1; a.max(2)")
    assert len(body.statements) == 1
    assert body.value is not None
    assert _dotted(body.value) == "a.max(2)"


def test_trailing_block_like_expression_is_the_block_value() -> None:
    body: Final = _body("go(); if a { 1 } else { 2 }")
    assert len(body.statements) == 1
    assert isinstance(body.value, ast.IfExpression)
    assert isinstance(body.value.then_block.value, ast.IntLiteral)


def test_trailing_if_without_else_is_a_statement() -> None:
    # §3.7: an `if` without `else` is always a statement.
    body: Final = _body("if a { go(); }")
    assert body.value is None
    assert isinstance(body.statements[0], ast.ExpressionStatement)


def test_a_block_like_expression_with_semicolon_is_a_statement() -> None:
    body: Final = _body("if a { 1 } else { 2 };")
    assert body.value is None
    assert len(body.statements) == 1


def test_block_expressions_as_values() -> None:
    statement: Final = _statement("let x = { let y = 2; y };")
    assert isinstance(statement, ast.LetStatement)
    assert isinstance(statement.value, ast.Block)
    assert statement.value.value is not None
    assert _name_of(statement.value.value) == "y"


# Loops and jumps.


def test_for_over_a_list() -> None:
    statement: Final = _statement("for entry in history.entries { show(entry); }")
    assert isinstance(statement, ast.ForStatement)
    assert statement.first.text == "entry"
    assert statement.second is None
    assert _dotted(statement.iterable) == "history.entries"
    assert len(statement.body.statements) == 1


def test_for_over_a_map() -> None:
    statement: Final = _statement("for key, value in m { log(key); }")
    assert isinstance(statement, ast.ForStatement)
    assert statement.first.text == "key"
    assert statement.second is not None
    assert statement.second.text == "value"


def test_while_break_continue() -> None:
    statement: Final = _statement("while running() { if a { break; } continue; }")
    assert isinstance(statement, ast.WhileStatement)
    assert _dotted(statement.condition) == "running()"
    if_statement, continue_statement = statement.body.statements
    assert isinstance(continue_statement, ast.ContinueStatement)
    assert isinstance(if_statement, ast.ExpressionStatement)
    assert isinstance(if_statement.expression, ast.IfExpression)
    assert isinstance(if_statement.expression.then_block.statements[0], ast.BreakStatement)


def test_return_with_and_without_value() -> None:
    body: Final = _body("if a { return; } return compute(1);")
    if_statement, return_value = body.statements
    assert isinstance(if_statement, ast.ExpressionStatement)
    assert isinstance(if_statement.expression, ast.IfExpression)
    bare: Final = if_statement.expression.then_block.statements[0]
    assert isinstance(bare, ast.ReturnStatement)
    assert bare.value is None
    assert isinstance(return_value, ast.ReturnStatement)
    assert return_value.value is not None
    assert _dotted(return_value.value) == "compute(1)"


def test_spawn() -> None:
    body: Final = _body("spawn fireworks_when_landed(); spawn scripts.shoutout(event.user);")
    first, second = body.statements
    assert isinstance(first, ast.SpawnStatement)
    assert _dotted(first.call) == "fireworks_when_landed()"
    assert isinstance(second, ast.SpawnStatement)
    assert _dotted(second.call) == "scripts.shoutout(event.user)"


@pytest.mark.parametrize("code", ["spawn f;", "spawn f().x;", "spawn 5;"])
def test_spawn_needs_a_call(code: str) -> None:
    diagnostic: Final = _single_diagnostic(code)
    assert diagnostic.code is DiagnosticCode.SPAWN_WITHOUT_CALL
    assert diagnostic.message == "`spawn` needs a call: `spawn function_name(…);`"
    assert diagnostic.start == Position(2, 7)


# Expressions available so far.


def test_literals() -> None:
    body: Final = _body('f(1, 2.5, 500ms, true, false, none, \'raw\', "", "a{{b}}");')
    statement: Final = body.statements[0]
    assert isinstance(statement, ast.ExpressionStatement)
    call: Final = statement.expression
    assert isinstance(call, ast.Call)
    int_, float_, duration, true, false, none, raw, empty, braces = call.arguments
    assert isinstance(int_, ast.IntLiteral)
    assert int_.value == 1
    assert isinstance(float_, ast.FloatLiteral)
    assert float_.value == 2.5
    assert isinstance(duration, ast.DurationLiteral)
    assert duration.value.milliseconds == 500
    assert isinstance(true, ast.BoolLiteral)
    assert true.value
    assert isinstance(false, ast.BoolLiteral)
    assert not false.value
    assert isinstance(none, ast.NoneLiteral)
    assert isinstance(raw, ast.StringLiteral)
    assert (raw.parts, raw.raw) == (("raw",), True)
    assert isinstance(empty, ast.StringLiteral)
    assert (empty.parts, empty.raw) == ((), False)
    assert isinstance(braces, ast.StringLiteral)
    assert braces.parts == ("a{b}",)


def test_interpolated_string() -> None:
    statement: Final = _statement('chat.reply("{target} now has {total:?} points.");')
    assert isinstance(statement, ast.ExpressionStatement)
    assert isinstance(statement.expression, ast.Call)
    string: Final = statement.expression.arguments[0]
    assert isinstance(string, ast.StringLiteral)
    target, has, total, points = string.parts
    assert isinstance(target, ast.Interpolation)
    assert (_name_of(target.expression), target.debug) == ("target", False)
    assert (target.span.start, target.span.end) == (Position(1, 28), Position(1, 36))
    assert has == " now has "
    assert isinstance(total, ast.Interpolation)
    assert (_name_of(total.expression), total.debug) == ("total", True)
    assert points == " points."


def test_postfix_chains_and_parentheses() -> None:
    statement: Final = _statement("let line = (entries.last()?.describe)()[0];")
    assert isinstance(statement, ast.LetStatement)
    assert _dotted(statement.value) == "entries.last()?.describe()[0]"


def test_expression_spans() -> None:
    statement: Final = _statement("let x = a.b(c)[d];")
    assert isinstance(statement, ast.LetStatement)
    value: Final = statement.value
    assert (value.span.start, value.span.end) == (Position(1, 24), Position(1, 33))
    assert isinstance(value, ast.Index)
    assert (value.target.span.start, value.target.span.end) == (Position(1, 24), Position(1, 30))


def test_missing_expression() -> None:
    assert _single_diagnostic("let x = ;").message == "expected an expression, found `;`"


# Missing semicolons, unclosed blocks and recovery.


def test_missing_semicolon_before_a_line_break_is_reported_and_parsing_goes_on() -> None:
    result: Final = parse("function f() {\n    let a = 1\n    let b = 2;\n    go()\n    stop();\n}")
    assert [(d.code, d.start, d.suggestion) for d in result.diagnostics] == [
        (DiagnosticCode.MISSING_SEMICOLON, Position(2, 14), ";"),
        (DiagnosticCode.MISSING_SEMICOLON, Position(4, 9), ";"),
    ]
    assert result.diagnostics[0].message == "missing `;`"
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert len(function.body.statements) == 4


def test_missing_semicolon_before_a_closing_brace() -> None:
    result: Final = parse("function f() ~> Int { return 1 }")
    assert [(d.code, d.start) for d in result.diagnostics] == [(DiagnosticCode.MISSING_SEMICOLON, Position(1, 31))]


def test_something_else_on_the_same_line_is_an_unexpected_token() -> None:
    diagnostic: Final = _single_diagnostic("let a = 1 2;")
    assert diagnostic.code is DiagnosticCode.UNEXPECTED_TOKEN
    assert diagnostic.message == "expected `;`, found `2`"


def test_unclosed_block() -> None:
    result: Final = parse("function f() {\n    go();\n")
    assert [(d.code, d.message, d.start) for d in result.diagnostics] == [
        (DiagnosticCode.UNCLOSED_DELIMITER, "unclosed `{`: add a matching `}`", Position(1, 14)),
    ]
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert len(function.body.statements) == 1


def test_unclosed_block_before_the_next_declaration() -> None:
    result: Final = parse("function f() {\n    go();\nfunction g() {}")
    assert [d.code for d in result.diagnostics] == [DiagnosticCode.UNCLOSED_DELIMITER]
    assert [item.name.text for item in result.script.items if isinstance(item, ast.FunctionDeclaration)] == ["f", "g"]


def test_unclosed_argument_list() -> None:
    result: Final = parse("function f() {\n    go(1, 2\n}")
    assert [d.message for d in result.diagnostics] == ["expected `,` or `)` in the arguments, found `}`"]


def test_several_errors_in_a_block_are_all_reported() -> None:
    result: Final = parse(
        """function f() {
    let = 1;
    x;
    ok();
    if a { let y = ; } else { also_ok(); }
    spawn g;
    count + 1;
    last();
}
function g() {}"""
    )
    assert [(d.line, d.code) for d in result.diagnostics] == [
        (2, DiagnosticCode.UNEXPECTED_TOKEN),
        (3, DiagnosticCode.NOT_A_STATEMENT),
        (5, DiagnosticCode.UNEXPECTED_TOKEN),
        (6, DiagnosticCode.SPAWN_WITHOUT_CALL),
        (7, DiagnosticCode.UNEXPECTED_TOKEN),
    ]
    f, g = result.script.items
    assert isinstance(f, ast.FunctionDeclaration)
    assert isinstance(g, ast.FunctionDeclaration)
    calls: Final = [
        _dotted(statement.expression)
        for statement in f.body.statements
        if isinstance(statement, ast.ExpressionStatement) and isinstance(statement.expression, ast.Call)
    ]
    assert calls == ["ok()", "last()"]


def test_recovery_stops_before_a_statement_keyword() -> None:
    result: Final = parse("function f() {\n    let a = 1 2 let b = 3;\n    go();\n}")
    assert len(result.diagnostics) == 1
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert [type(statement) for statement in function.body.statements] == [ast.LetStatement, ast.ExpressionStatement]


def test_recovery_skips_nested_brackets() -> None:
    result: Final = parse("function f() {\n    go(1 2, { stop(); });\n    ok();\n}")
    assert len(result.diagnostics) == 1
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert len(function.body.statements) == 1
