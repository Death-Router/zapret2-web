import re
from pathlib import Path

import pytest
import tree_sitter_javascript
from tree_sitter import Language, Parser

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "app" / "static" / "index.html"
SCRIPT_RE = re.compile(r"<script(?:\s[^>]*)?>(.*?)</script>", re.S)
INNER_HTML_RE = re.compile(r"innerHTML\s*\+?=\s*([^;]+);")
PARSER = Parser(Language(tree_sitter_javascript.language()))


def inline_scripts() -> list[str]:
    return SCRIPT_RE.findall(INDEX.read_text(encoding="utf-8"))


def test_inline_script_is_valid_javascript():
    scripts = inline_scripts()
    assert scripts, "в index.html нет inline-скрипта"
    for script in scripts:
        tree = PARSER.parse(script.encode("utf-8"))
        assert not tree.root_node.has_error, "синтаксическая ошибка в inline-скрипте"


def test_parser_detects_syntax_errors():
    assert PARSER.parse(b"const a = ;").root_node.has_error


def test_innerhtml_is_only_assigned_constants():
    """innerHTML с данными пользователя — XSS. Разрешены только литералы без подстановок."""
    assignments = []
    for script in inline_scripts():
        assignments += [value.strip() for value in INNER_HTML_RE.findall(script)]
    assert assignments
    for value in assignments:
        assert value in ('""', "''") or re.fullmatch(r"'[^'$+`]*'", value), value


@pytest.mark.parametrize("name", ["waitForUpdate", "runUpdate"])
def test_update_flow_functions_exist(name):
    assert re.search(rf"async function {name}\(", INDEX.read_text(encoding="utf-8"))
