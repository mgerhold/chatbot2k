"""The descriptions of the built-ins (#663): one for every function and method of the catalogue, examples that parse,
and the README's tables generated from them."""

from pathlib import Path
from typing import Final

from chatbot2k.scripting.catalogue.descriptions import FUNCTION_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import METHOD_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import restrictions
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import namespace_function
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.readme import README_PATH
from chatbot2k.scripting.catalogue.readme import generated_readme
from chatbot2k.scripting.parser import parse

_ROOT: Final = Path(__file__).resolve().parents[3]


def test_every_function_has_a_description() -> None:
    functions: Final = {
        *(function.qualified_name for table in NAMESPACE_FUNCTIONS.values() for function in table.values()),
        *FREE_FUNCTIONS,
    }
    assert set(FUNCTION_DESCRIPTIONS) == functions


def test_every_method_has_a_description() -> None:
    methods: Final = {f"{receiver}.{name}" for receiver, table in METHODS.items() for name in table}
    assert set(METHOD_DESCRIPTIONS) == methods


def test_descriptions_are_sentences_with_balanced_code() -> None:
    for name, description in {**FUNCTION_DESCRIPTIONS, **METHOD_DESCRIPTIONS}.items():
        assert description.text.endswith("."), name
        assert description.text.count("`") % 2 == 0, name


def test_examples_parse() -> None:
    for name, description in {**FUNCTION_DESCRIPTIONS, **METHOD_DESCRIPTIONS}.items():
        if description.example is None:
            continue
        example = description.example.split("  //")[0]
        statement = example if example.endswith(("}", ";")) else f"let _x = {example};"
        parsed = parse(f"function main() {{\n    {statement}\n}}\n")
        assert not parsed.diagnostics, (name, parsed.diagnostics)


def test_restrictions_name_the_trigger_rules() -> None:
    reply: Final = namespace_function("chat", "reply")
    say: Final = namespace_function("tts", "say")
    review: Final = namespace_function("text", "review")
    scene: Final = namespace_function("obs", "scene")
    send: Final = namespace_function("chat", "send")
    assert reply is not None and say is not None and review is not None and scene is not None and send is not None
    assert restrictions(reply) == ["Only in chat command and chat pattern scripts."]
    assert restrictions(say) == ["Not in daemon scripts."]
    assert restrictions(review) == ["Only in reward scripts.", "Only in the script's own functions, not in libraries."]
    assert restrictions(scene) == ['Needs the script setting "May control OBS".']
    assert restrictions(send) == []


def test_the_readme_tables_are_up_to_date() -> None:
    readme: Final = (_ROOT / README_PATH).read_text(encoding="utf-8")
    assert "<!-- catalogue: methods -->" in readme
    assert readme == generated_readme(readme), (
        "README.md's tables of built-ins are out of date: run `uv run python -m chatbot2k.scripting.catalogue.readme`"
    )
