import pytest

from app import presets
from app.backups import BackupError, read_config_backup
from app.presets import PresetError, _replace_ref, _safe_name, import_tree


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("--hostlist=lists/a.txt", "--hostlist=NEW"),
        ("--hostlist=lists/a.txt.bak", "--hostlist=lists/a.txt.bak"),
        ("--hostlist=xlists/a.txt", "--hostlist=xlists/a.txt"),
        ("--ipset=/var/lib/zapret2/lists/a.txt", "--ipset=/var/lib/zapret2/lists/a.txt"),
        ('--lua-init=@"lists/a.txt"', '--lua-init=@"NEW"'),
        ("--a=lists/a.txt --b lists/a.txt", "--a=NEW --b NEW"),
        ("--hostlist=lists/a.txt\n--x", "--hostlist=NEW\n--x"),
    ],
)
def test_replace_ref_only_touches_whole_arguments(text, expected):
    assert _replace_ref(text, "lists/a.txt", "NEW") == expected


def test_replace_ref_handles_paths_with_spaces():
    text = '--lua-init=@"lua/my lib.lua" --name=x'
    assert _replace_ref(text, "lua/my lib.lua", "/d/lua/my lib.lua") == (
        '--lua-init=@"/d/lua/my lib.lua" --name=x'
    )


def test_import_rewrites_assets_to_data_root(tmp_path):
    name = "rewrite-check"
    files = {
        f"presets/{name}.txt": (
            "--lua-init=@lua/zapret-lib.lua --hostlist=lists/rw-a.txt --name=x\n"
            "--name=lists/rw-a.txt.bak\n"
        ).encode(),
        "lua/zapret-lib.lua": b"-- lib\n",
        "lists/rw-a.txt": b"example.com\n",
    }
    result = import_tree(files, overwrite=True)
    assert result["errors"] == []
    text = presets.preset_path(name).read_text(encoding="utf-8")
    assert str(presets.DATA_ROOT / "lua" / "zapret-lib.lua") in text
    assert f"--hostlist={presets.DATA_ROOT / 'lists' / 'rw-a.txt'}" in text
    assert "--name=lists/rw-a.txt.bak" in text


def test_import_reports_missing_assets():
    files = {"presets/missing-asset.txt": b"--hostlist=lists/never-there-zz.txt\n"}
    result = import_tree(files, overwrite=True)
    assert result["imported"] == []
    assert "Не хватает" in result["errors"][0]["error"]


def test_import_requires_presets_folder():
    with pytest.raises(PresetError, match="presets"):
        import_tree({"lua/x.lua": b"-- x"})


@pytest.mark.parametrize("bad", ["../escape", "a/b", "..", "", "a\\b"])
def test_preset_names_cannot_escape_directory(bad):
    with pytest.raises(PresetError):
        _safe_name(bad)


def test_backup_names_cannot_escape_directory():
    with pytest.raises(BackupError):
        read_config_backup("../../etc/passwd")


def test_list_presets_caches_parse_and_tracks_asset_existence():
    name = "cache-track"
    asset = presets.DATA_ROOT / "lists" / "cache-track-list.txt"
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_text("example.com\n", encoding="utf-8")
    presets.save_preset(name, "--hostlist=lists/cache-track-list.txt --name=s1\n")

    first = {item["name"]: item for item in presets.list_presets()}[name]
    assert first["assets_ok"] is True
    assert first["strategies"] == 1

    # Удаление ассета сразу отражается в missing без изменения самого пресета.
    asset.unlink()
    second = {item["name"]: item for item in presets.list_presets()}[name]
    assert second["assets_ok"] is False
    assert second["missing"] == ["lists/cache-track-list.txt"]

    # Изменение пресета сбрасывает кэш по (mtime_ns, size).
    presets.save_preset(name, "--name=s1\n--new\n--name=s2\n")
    third = {item["name"]: item for item in presets.list_presets()}[name]
    assert third["assets_ok"] is True
    assert third["strategies"] == 2
