"""Compact S-expression forms of expressions and patterns, for checking the shape of parse trees in tests."""

from chatbot2k.scripting import ast


def _name(library: ast.Name | None, name: ast.Name) -> str:
    return name.text if library is None else f"{library.text}.{name.text}"


def sexpr(node: ast.Expression | ast.Pattern) -> str:  # noqa: C901, PLR0911, PLR0912 (one case per node type)
    match node:
        case ast.IntLiteral(value=value) | ast.FloatLiteral(value=value):
            return str(value)
        case ast.DurationLiteral(value=value):
            return f"{value.amount}{value.unit}"
        case ast.BoolLiteral(value=value):
            return "true" if value else "false"
        case ast.NoneLiteral():
            return "none"
        case ast.StringLiteral(parts=parts, raw=raw):
            inner = "".join(part if isinstance(part, str) else _interpolation(part) for part in parts)
            return f"'{inner}'" if raw else f'"{inner}"'
        case ast.NameReference(name=name):
            return name.text
        case ast.FieldAccess(target=target, field=field, optional=optional):
            return f"({'?.' if optional else '.'} {sexpr(target)} {field.text})"
        case ast.Index(target=target, index=index):
            return f"([] {sexpr(target)} {sexpr(index)})"
        case ast.Call(callee=callee, arguments=arguments):
            return f"(call {' '.join(sexpr(part) for part in (callee, *arguments))})"
        case ast.UnaryExpression(operator=operator, operand=operand):
            return f"({'neg' if operator is ast.UnaryOperator.NEGATE else 'not'} {sexpr(operand)})"
        case ast.BinaryExpression(left=left, operator=operator, right=right):
            return f"({operator} {sexpr(left)} {sexpr(right)})"
        case ast.VariantReference(library=library, enum=enum, variant=variant):
            return f"{_name(library, enum)}::{variant.text}"
        case ast.ListLiteral(elements=elements):
            return f"(list{''.join(' ' + sexpr(element) for element in elements)})"
        case ast.MapLiteral(entries=entries):
            return f"(map{''.join(f' {sexpr(e.key)}:{sexpr(e.value)}' for e in entries)})"
        case ast.RecordLiteral(library=library, name=name, fields=fields, base=base):
            parts = [f.name.text if f.shorthand else f"{f.name.text}:{sexpr(f.value)}" for f in fields]
            if base is not None:
                parts.append(f"..{sexpr(base)}")
            return f"(record {_name(library, name)}{''.join(' ' + part for part in parts)})"
        case ast.Lambda(parameters=parameters, body=body):
            return f"(lambda ({' '.join(p.text for p in parameters)}) {sexpr(body)})"
        case ast.Cast(kind=kind, argument=argument):
            return f"({kind} {sexpr(argument)})"
        case ast.Block(statements=statements, value=value):
            return f"(block {len(statements)}{'' if value is None else ' ' + sexpr(value)})"
        case ast.IfExpression(condition=condition, then_block=then_block, else_branch=else_branch):
            if isinstance(condition, ast.LetCondition):
                condition_text = f"(let {sexpr(condition.pattern)} {sexpr(condition.value)})"
            else:
                condition_text = sexpr(condition)
            else_text = "" if else_branch is None else " " + sexpr(else_branch)
            return f"(if {condition_text} {sexpr(then_block)}{else_text})"
        case ast.MatchExpression(scrutinee=scrutinee, arms=arms):
            arms_text = "".join(f" [{sexpr(arm.pattern)} {sexpr(arm.body)}]" for arm in arms)
            return f"(match {sexpr(scrutinee)}{arms_text})"
        case ast.WildcardPattern():
            return "_"
        case ast.BindingPattern(name=name):
            return name.text
        case ast.VariantPattern(library=library, enum=enum, variant=variant, arguments=arguments):
            text = f"{_name(library, enum)}::{variant.text}"
            return text if arguments is None else f"({text} {' '.join(sexpr(a) for a in arguments)})"
        case ast.IntPattern(value=value):
            return str(value)
        case ast.StringPattern(value=value, raw=raw):
            return f"'{value}'" if raw else f'"{value}"'
        case ast.BoolPattern(value=value):
            return "true" if value else "false"
        case ast.RangePattern(low=low, high=high, inclusive=inclusive):
            return f"{low}{'..=' if inclusive else '..<'}{high}"
        case ast.AlternativePattern(alternatives=alternatives):
            return f"(| {' '.join(sexpr(a) for a in alternatives)})"


def _interpolation(interpolation: ast.Interpolation) -> str:
    return f"{{{sexpr(interpolation.expression)}{':?' if interpolation.debug else ''}}}"
