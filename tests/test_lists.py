import pytest

from app import lists
from app.lists import ListError, list_path, validate_content


def test_valid_hostlist_passes_validation():
    result = validate_content("example.com\n*.example.org\n# comment\n10.0.0.0/8\n")
    assert result["ok"] is True
    assert result["counts"]["domains"] == 2
    assert result["counts"]["ips"] == 1
    assert result["counts"]["comments"] == 1


def test_invalid_lines_are_reported_with_numbers():
    result = validate_content("good.com\nbad line!!\n")
    assert result["ok"] is False
    assert result["errors"][0]["line"] == 2


@pytest.mark.parametrize("bad", ["../escape", "a/b.txt", "../../etc/passwd", "x\\y"])
def test_list_names_cannot_escape_directory(bad):
    with pytest.raises(ListError):
        list_path(bad)


def test_list_name_gets_txt_suffix():
    assert list_path("my-hosts").name == "my-hosts.txt"


def test_save_creates_backup_of_previous_version():
    name = "backup-check.txt"
    lists.create_list(name, "one.com\n")
    result = lists.save_list(name, "two.com\n")
    assert result["changed"] is True
    assert result["backup"] is not None
    assert (lists.BACKUP_DIR / result["backup"]).read_text(encoding="utf-8") == "one.com\n"
