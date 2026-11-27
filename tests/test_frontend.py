import re
from pathlib import Path

import pytest
import tree_sitter_javascript
from tree_sitter import Language, Parser

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"
STYLE_CSS = STATIC / "style.css"
INNER_HTML_RE = re.compile(r"innerHTML\s*\+?=\s*([^;]+);")
PARSER = Parser(Language(tree_sitter_javascript.language()))


def test_static_files_are_separate():
    assert APP_JS.is_file(), "JS должен лежать в отдельном файле"
    assert STYLE_CSS.is_file(), "CSS должен лежать в отдельном файле"


def test_index_references_external_assets():
    html = INDEX.read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/style.css?v={{APP_VERSION}}" />' in html
    assert '<script src="/static/app.js?v={{APP_VERSION}}"></script>' in html
    assert "<style>" not in html
    # внутри <script> не должно быть тела (только src)
    for script in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S):
        assert script.strip() == ""


def test_index_version_placeholder_is_replaced():
    from app import main

    html = main.index().body.decode("utf-8")
    assert "{{APP_VERSION}}" not in html
    assert f"/static/app.js?v={main.app.version}" in html
    assert f"/static/style.css?v={main.app.version}" in html


def test_app_js_is_valid_javascript():
    script = APP_JS.read_text(encoding="utf-8")
    tree = PARSER.parse(script.encode("utf-8"))
    assert not tree.root_node.has_error, "синтаксическая ошибка в app.js"


def test_parser_detects_syntax_errors():
    assert PARSER.parse(b"const a = ;").root_node.has_error


def test_innerhtml_is_only_assigned_constants():
    """innerHTML с данными пользователя — XSS. Разрешены только литералы без подстановок."""
    script = APP_JS.read_text(encoding="utf-8")
    assignments = [value.strip() for value in INNER_HTML_RE.findall(script)]
    assert assignments
    for value in assignments:
        assert value in ('""', "''") or re.fullmatch(r"'[^'$+`]*'", value), value


@pytest.mark.parametrize("name", ["waitForUpdate", "runUpdate"])
def test_update_flow_functions_exist(name):
    assert re.search(rf"async function {name}\(", APP_JS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("fn", ["showToast", "confirmDialog", "promptDialog"])
def test_dialog_helpers_exist(fn):
    assert re.search(rf"function {fn}\(", APP_JS.read_text(encoding="utf-8"))


def test_no_native_dialogs_in_frontend():
    """confirm/prompt/alert блокируют страницу и выпадают из дизайна."""
    script = APP_JS.read_text(encoding="utf-8")
    for name in ("confirm", "prompt", "alert"):
        assert not re.search(rf"(?<![A-Za-z0-9_]){name}\s*\(", script), name


def test_dialog_and_toast_markup_present():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="dialog-overlay"' in html
    assert 'id="toasts"' in html


def test_tabs_are_disambiguated():
    html = INDEX.read_text(encoding="utf-8")
    assert "Действия" in html
    assert "Журнал службы" in html


def test_password_change_ui_present():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    assert 'id="password-overlay"' in html
    assert 'id="btn-open-password"' in html
    assert 'minlength="5"' in html
    assert 'maxlength="12"' in html
    assert "function openPasswordModal(" in script
    assert "async function submitPasswordChange(" in script


def test_single_network_update_button_opens_modal():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    assert ">⟳ Обновление пресетов<" in html
    assert "Обновление пресетов из сети" not in html
    assert 'id="btn-net-update"' in html
    assert 'id="net-update-overlay"' in html
    # Старые элементы панели убраны
    for legacy in (
        'id="preset-source"',
        'id="btn-preset-sync"',
        'id="btn-preset-import"',
        'id="preset-file"',
    ):
        assert legacy not in html
    assert "function openNetDialog(" in script
    assert "async function importNetGithub(" in script


def test_network_modal_has_zip_github_and_log():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    for element in (
        'id="net-zip-import"',
        'id="net-zip-file"',
        'id="net-github-import"',
        'id="net-sources"',
        'id="net-overwrite"',
        'id="net-overwrite-hint"',
        'id="progress-bar"',
        'id="progress-meta"',
        'id="progress-steps"',
        'id="progress-close"',
    ):
        assert element in html
    for function in (
        "function renderNetSources(",
        "function setProgress(",
        "function progressLog(",
        "async function streamPresetTask(",
        "async function importNetZip(",
        "async function importNetGithub(",
    ):
        assert function in script
    assert "/api/presets/sync/stream" in script


def test_overwrite_hint_explains_import_mode():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    assert 'id="net-overwrite-hint"' in html
    assert "function updateNetOverwriteHint(" in script
    assert "внутри каждого набора" in script
    assert "существующие пресеты в наборе пропускаются" in script


def test_preset_tabs_split_sets():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    assert 'id="preset-tabs"' in html
    assert "function renderPresetTabs(" in script
    assert "presetSetFilter" in script
    # Пустые наборы тоже видны: иначе непонятно, где Zapret2 GUI.
    assert "(presetData.sets || []);" in script
    assert "count > 0" not in script
    assert '?set=' in script
    assert 'form.append("set", "local")' in script


def test_overwrite_option_is_shared_for_zip_and_github():
    html = INDEX.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")
    assert html.count('id="net-overwrite"') == 1
    position = html.index('id="net-overwrite"')
    assert position < html.index("Импорт из ZIP")
    assert position < html.index("Импорт с GitHub")
    assert "/api/presets/import/stream" in script
    assert "body instanceof FormData" in script


def test_overlay_layers_keep_confirm_above_network_modal():
    css = STYLE_CSS.read_text(encoding="utf-8")

    def z_index(selector: str) -> int:
        match = re.search(
            rf"{re.escape(selector)}\s*\{{[^}}]*z-index:\s*(\d+)", css
        )
        assert match, f"нет z-index для {selector}"
        return int(match.group(1))

    network = z_index("#net-update-overlay")
    password = z_index("#password-overlay")
    confirm = z_index("#dialog-overlay")
    toasts = z_index(".toasts")
    assert network < confirm
    assert password < confirm
    assert toasts > confirm


def test_favicon_exists_and_is_linked():
    assert (STATIC / "favicon.svg").is_file()
    html = INDEX.read_text(encoding="utf-8")
    assert 'rel="icon"' in html
    assert 'href="/static/favicon.svg"' in html
