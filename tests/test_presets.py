import io
import json
import urllib.error
import zipfile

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


def test_overwrite_skips_validator_when_preset_is_unchanged():
    calls: list[str] = []
    files = {"presets/unchanged-test.txt": b"--name=s1\n"}

    first = import_tree(files, overwrite=True, validator=lambda n, _c: calls.append(n))
    assert len(first["imported"]) == 1
    assert first["imported"][0]["unchanged"] is False
    assert calls == ["unchanged-test"]

    second = import_tree(files, overwrite=True, validator=lambda n, _c: calls.append(n))
    assert len(second["imported"]) == 1
    assert second["imported"][0]["unchanged"] is True
    # Валидатор не должен вызываться повторно для неизменившегося пресета
    assert calls == ["unchanged-test"]


def test_sync_remote_presets_extracts_both_subdir_and_prefix_layouts(monkeypatch):
    import io
    import zipfile

    def make_repo_zip(entries: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for path, payload in entries.items():
                zf.writestr(path, payload)
        return buf.getvalue()

    # 1) subdir layout (magisk-zapret2: repo-main/zapret2/{presets,lua,bin,lists})
    magisk_zip = make_repo_zip(
        {
            "magisk-zapret2-main/zapret2/presets/RemoteSub.txt": b"--lua-init=@lua/r_sub.lua --name=s1\n",
            "magisk-zapret2-main/zapret2/lua/r_sub.lua": b"-- lua\n",
            "magisk-zapret2-main/system/bin/ignored.bin": b"ignored",
        }
    )
    monkeypatch.setattr(presets, "_download_remote_zip", lambda url, timeout=45.0: magisk_zip)
    res1 = presets.sync_remote_presets("magisk-zapret2", overwrite=True)
    assert res1["source"] == "magisk-zapret2"
    assert [p["name"] for p in res1["imported"]] == ["RemoteSub"]
    assert not (presets.DATA_ROOT / "bin" / "ignored.bin").exists()

    # 2) presets_prefix layout (zapretgui: repo-main/src/presets/builtin/winws2/*.txt)
    gui_zip = make_repo_zip(
        {
            "zapretgui-main/src/presets/builtin/winws2/RemoteGui.txt": b"--name=g1\n",
            "zapretgui-main/src/presets/builtin/winws1/IgnoredV1.txt": b"--name=v1\n",
        }
    )
    monkeypatch.setattr(presets, "_download_remote_zip", lambda url, timeout=45.0: gui_zip)
    res2 = presets.sync_remote_presets("zapretgui", overwrite=True)
    assert res2["source"] == "zapretgui"
    assert [p["name"] for p in res2["imported"]] == ["RemoteGui"]

    with pytest.raises(PresetError, match="Неизвестный источник"):
        presets.sync_remote_presets("unknown-source")


def test_nameless_profiles_keep_new_delimiter_and_separate_globals():
    raw = (
        b"--lua-init=@lua/zapret-lib.lua\n"
        b"--lua-init=@lua/zapret-antidpi.lua\n"
        b"--wf-tcp-out=80,443\n"
        b"--wf-udp-out=443\n"
        b"--filter-tcp=80,443\n"
        b"--ipset-exclude=lists/ipset-ru.txt\n"
        b"--lua-desync=multisplit:pos=1\n"
        b"--new\n"
        b"--filter-udp=443\n"
        b"--ipset-exclude=lists/ipset-ru.txt\n"
        b"--lua-desync=fake:repeats=4\n"
    )
    converted = presets.convert_preset(raw, "Default.txt")
    assert any("zapret-antidpi.lua" in g for g in converted["global_lines"])
    assert len(converted["strategies"]) == 2
    assert any("--filter-tcp=" in line for line in converted["strategies"][0]["lines"])
    assert any("--filter-udp=" in line for line in converted["strategies"][1]["lines"])


def test_legacy_files_prefix_maps_to_lists_and_bin():
    text = (
        "--blob=quic_google:@..\\files\\quic_initial_www_google_com.bin\n"
        "--hostlist=..\\files\\list-youtube.txt\n"
    )
    refs = {(r["kind"], r["rel"]) for r in presets.asset_refs(text)}
    assert refs == {
        ("bin", "quic_initial_www_google_com.bin"),
        ("lists", "list-youtube.txt"),
    }


def test_download_remote_zip_retries_on_transient_dns_error(monkeypatch):

    attempts = []

    class DummyResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def flaky_urlopen(request, timeout=45.0):
        attempts.append(request.full_url)
        if len(attempts) < 3:
            raise urllib.error.URLError("[Errno -5] No address associated with hostname")
        return DummyResp(b"PK-zip-bytes")

    monkeypatch.setattr(presets.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(presets.time, "sleep", lambda _s: None)
    data = presets._download_remote_zip("https://example.test/archive.zip")
    assert data == b"PK-zip-bytes"
    assert len(attempts) == 3


def _repo_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(f"repo-main/{name}", payload)
    return buffer.getvalue()


def test_check_remote_presets_reports_new_changed_unchanged(monkeypatch):
    source = "zapret2-youtube-discord"
    original_a = b"--name=a1\n"
    files = {
        "presets/chk-a.txt": original_a,
        "presets/chk-b.txt": b"--name=b1\n",
    }
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    imported = presets.sync_remote_presets(source, overwrite=False)
    assert len(imported["imported"]) == 2

    same = presets.check_remote_presets(source)
    assert same["new"] == 0
    assert same["changed"] == 0
    assert same["unchanged"] == 2
    assert same["unknown"] == 0
    assert same["errors"] == 0

    files["presets/chk-a.txt"] = b"--name=a2\n"
    files["presets/chk-c.txt"] = b"--name=c1\n"
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    fresh = presets.check_remote_presets(source)
    assert fresh["new"] == 1
    assert fresh["changed"] == 1
    assert fresh["unchanged"] == 1


def test_check_remote_presets_rejects_unknown_source():
    with pytest.raises(PresetError, match="Неизвестный источник"):
        presets.check_remote_presets("no-such-source")


def test_check_backfills_missing_source_hash_without_changing_preset(monkeypatch):
    source = "zapret2-youtube-discord"
    text = b"--name=legacy1\n"
    files = {"presets/chk-legacy.txt": text}
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    presets.sync_remote_presets(source, overwrite=False)

    # Имитируем импорт старой версией: мета есть, хешей источников нет.
    meta = presets._read_meta("chk-legacy", source)
    meta.pop("source_hashes", None)
    meta.pop("source_sha256", None)
    presets._write_meta("chk-legacy", meta, source)
    before = presets.preset_path("chk-legacy", source).read_text(
        encoding="utf-8"
    )

    result = presets.check_remote_presets(source)
    assert result["unchanged"] == 1
    assert result["unknown"] == 0
    assert (
        presets.preset_path("chk-legacy", source).read_text(encoding="utf-8")
        == before
    )
    assert (
        presets._read_meta("chk-legacy", source)
        .get("source_hashes", {})
        .get(source)
    )


def test_check_remote_presets_emits_progress_stages(monkeypatch):
    source = "zapret2-youtube-discord"
    files = {"presets/chk-progress.txt": b"--name=p1\n"}
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    events: list[dict] = []
    presets.check_remote_presets(source, progress=events.append)

    stages = [event["stage"] for event in events]
    assert {"download", "extract", "classify", "compare", "done"} <= set(stages)
    fractions = [event["fraction"] for event in events if event["fraction"] is not None]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0


def test_sync_emits_import_subtasks(monkeypatch):
    source = "zapret2-youtube-discord"
    files = {"presets/chk-stream.txt": b"--name=s1\n"}
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    events: list[dict] = []
    presets.sync_remote_presets(source, overwrite=True, progress=events.append)

    stages = [event["stage"] for event in events]
    assert {"download", "extract", "classify", "import", "done"} <= set(stages)
    import_events = [event for event in events if event["stage"] == "import"]
    assert import_events and import_events[-1]["current"] == 1
    fractions = [event["fraction"] for event in events if event["fraction"] is not None]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0


def test_import_zip_emits_progress():
    files = {"presets/chk-zipprog.txt": b"--name=z1\n"}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    events: list[dict] = []
    presets.import_zip(buffer.getvalue(), overwrite=True, progress=events.append)
    stages = [event["stage"] for event in events]
    assert "import" in stages
    assert stages[-1] == "done"


def test_repeat_sync_does_not_rewrite_unchanged_presets(monkeypatch):
    source = "zapret2-youtube-discord"
    files = {"presets/chk-idem.txt": b"# BuiltinVersion: 1.0\n--name=x\n"}
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    path = presets.preset_path("chk-idem", source)

    first = presets.sync_remote_presets(source, overwrite=True)
    assert first["updated"] == 1
    assert first["unchanged"] == 0
    mtime = path.stat().st_mtime_ns

    second = presets.sync_remote_presets(source, overwrite=True)
    assert second["updated"] == 0
    assert second["unchanged"] == 1
    assert path.stat().st_mtime_ns == mtime


def test_repeat_sync_with_conflicting_asset_is_idempotent(monkeypatch):
    source = "zapret2-youtube-discord"
    existing = presets.DATA_ROOT / "lists" / "chk-asset.txt"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("old.example\n", encoding="utf-8")

    files = {
        "presets/chk-asset-preset.txt": b"--hostlist=lists/chk-asset.txt\n--name=a\n",
        "lists/chk-asset.txt": b"new.example\n",
    }
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )

    first = presets.sync_remote_presets(source, overwrite=True)
    assert first["updated"] == 1
    assert first["assets_copied"] == 1

    second = presets.sync_remote_presets(source, overwrite=True)
    assert second["updated"] == 0
    assert second["unchanged"] == 1
    assert second["assets_copied"] == 0


def test_repeat_sync_with_crlf_source_is_idempotent(monkeypatch):
    source = "zapret2-youtube-discord"
    files = {
        "presets/chk-crlf.txt": b"# BuiltinVersion: 1.0\r\n--name=crlf\r\n"
    }
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: _repo_zip(files)
    )
    path = presets.preset_path("chk-crlf", source)

    first = presets.sync_remote_presets(source, overwrite=True)
    assert first["updated"] == 1
    assert "\r" not in path.read_text(encoding="utf-8")
    mtime = path.stat().st_mtime_ns

    second = presets.sync_remote_presets(source, overwrite=True)
    assert second["updated"] == 0
    assert second["unchanged"] == 1
    assert path.stat().st_mtime_ns == mtime


def test_preset_version_parsing_and_comparison():
    version = presets._preset_version(
        "# Preset: x\n# Created: 2026-01-01T00:00:00\n"
        "# Modified: 2026-02-01T10:20:30\n# BuiltinVersion: 2.4\n"
    )
    assert version == {"modified": "2026-02-01T10:20:30", "builtin": "2.4"}
    assert presets._preset_version("# BuiltinVersion: 1.9\n")["modified"] == ""

    newer = {"modified": "2026-03-01T00:00:00", "builtin": ""}
    older = {"modified": "2026-02-01T00:00:00", "builtin": ""}
    assert presets._version_newer(newer, older) is True
    assert presets._version_newer(older, newer) is False

    assert presets._version_newer(
        {"modified": "", "builtin": "2.10"}, {"modified": "", "builtin": "2.9"}
    ) is True
    assert presets._version_newer(
        {"modified": "", "builtin": "2.9"}, {"modified": "", "builtin": "2.10"}
    ) is False
    assert presets._version_newer(
        {"modified": "", "builtin": "1.0"}, {"modified": "", "builtin": ""}
    ) is None


def test_overwrite_updates_newer_and_skips_older_version(monkeypatch):
    source = "zapret2-youtube-discord"
    path = presets.preset_path("chk-ver", source)
    archives = {
        "v1": _repo_zip(
            {"presets/chk-ver.txt": b"# BuiltinVersion: 1.0\n--name=v1\n"}
        ),
        "v2": _repo_zip(
            {"presets/chk-ver.txt": b"# BuiltinVersion: 2.0\n--name=v2\n"}
        ),
    }

    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: archives["v1"]
    )
    presets.sync_remote_presets(source, overwrite=True)
    assert "--name=v1" in path.read_text(encoding="utf-8")

    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: archives["v2"]
    )
    updated = presets.sync_remote_presets(source, overwrite=True)
    assert updated["imported"] and not updated["skipped"]
    assert "--name=v2" in path.read_text(encoding="utf-8")

    # Откат на старую версию не должен перезаписывать установленную.
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: archives["v1"]
    )
    rolled_back = presets.sync_remote_presets(source, overwrite=True)
    assert rolled_back["imported"] == []
    assert rolled_back["skipped"]
    assert "старее" in rolled_back["skipped"][0]["reason"]
    assert "--name=v2" in path.read_text(encoding="utf-8")

    check = presets.check_remote_presets(source)
    assert check["older"] == 1
    assert check["changed"] == 0


def test_sources_with_same_preset_name_live_in_separate_sets(monkeypatch):
    from_a = "zapret2-youtube-discord"
    from_b = "zui"
    name = "chk-sets"
    archive_a = _repo_zip(
        {f"presets/{name}.txt": b"# BuiltinVersion: 1.0\n--name=from-a\n"}
    )
    archive_b = _repo_zip(
        {
            f"resources/zapret2/presets/{name}.txt": (
                b"# BuiltinVersion: 1.0\n--name=from-b\n"
            )
        }
    )
    archives = {
        presets.REMOTE_SOURCES[from_a]["url"]: archive_a,
        presets.REMOTE_SOURCES[from_b]["url"]: archive_b,
    }
    monkeypatch.setattr(
        presets, "_download_remote_zip", lambda url, timeout=45.0: archives[url]
    )

    first = presets.sync_remote_presets(from_a, overwrite=True)
    assert first["updated"] == 1
    second = presets.sync_remote_presets(from_b, overwrite=True)
    assert second["updated"] == 1

    path_a = presets.preset_path(name, from_a)
    path_b = presets.preset_path(name, from_b)
    assert path_a != path_b
    assert "--name=from-a" in path_a.read_text(encoding="utf-8")
    assert "--name=from-b" in path_b.read_text(encoding="utf-8")

    # Оба набора видны в списке, у каждого свой id и заголовок.
    items = {item["id"]: item for item in presets.list_presets()}
    assert f"{from_a}/{name}" in items
    assert f"{from_b}/{name}" in items
    assert items[f"{from_b}/{name}"]["set_title"] == "ZUI"

    # Повторные импорты ничего не перетирают между наборами.
    assert presets.sync_remote_presets(from_a, overwrite=True)["updated"] == 0
    assert presets.sync_remote_presets(from_b, overwrite=True)["updated"] == 0
    assert "--name=from-a" in path_a.read_text(encoding="utf-8")
    assert "--name=from-b" in path_b.read_text(encoding="utf-8")


def test_legacy_flat_presets_are_migrated_into_sets(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    presets_dir = data_root / "presets"
    presets_dir.mkdir(parents=True)
    (presets_dir / "old-gui.txt").write_text("--name=gui\n", encoding="utf-8")
    (presets_dir / "old-gui.json").write_text(
        json.dumps({"origin": "zapretgui"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (presets_dir / "old-manual.txt").write_text("--name=manual\n", encoding="utf-8")
    state_dir = data_root / "managed"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({"active": "old-manual"}), encoding="utf-8"
    )

    monkeypatch.setattr(presets, "PRESETS_DIR", presets_dir)
    monkeypatch.setattr(presets, "DATA_ROOT", data_root)
    monkeypatch.setattr(presets, "MANAGED_DIR", state_dir)
    monkeypatch.setattr(presets, "STATE_FILE", state_dir / "state.json")

    items = {item["id"]: item for item in presets.list_presets()}
    assert "zapretgui/old-gui" in items
    assert "local/old-manual" in items
    assert not (presets_dir / "old-gui.txt").exists()
    assert (presets_dir / "zapretgui" / "old-gui.json").is_file()
    assert presets.get_active() == "local/old-manual"


def test_local_presets_with_known_source_hash_are_reassigned(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "data"
    presets_dir = data_root / "presets"
    local_dir = presets_dir / "local"
    local_dir.mkdir(parents=True)
    (local_dir / "old-src.txt").write_text("--name=x\n", encoding="utf-8")
    (local_dir / "old-src.json").write_text(
        json.dumps(
            {
                "name": "old-src",
                "origin": None,
                "source_hashes": {"zapretgui": "abc"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(presets, "PRESETS_DIR", presets_dir)
    monkeypatch.setattr(presets, "DATA_ROOT", data_root)
    monkeypatch.setattr(presets, "MANAGED_DIR", data_root / "managed")
    monkeypatch.setattr(presets, "STATE_FILE", data_root / "managed" / "state.json")
    presets._LAYOUT_READY.discard(str(presets_dir))

    items = {item["id"]: item for item in presets.list_presets()}
    assert "zapretgui/old-src" in items
    assert not (local_dir / "old-src.txt").exists()
    meta = json.loads(
        (presets_dir / "zapretgui" / "old-src.json").read_text(encoding="utf-8")
    )
    assert meta["origin"] == "zapretgui"
    assert meta["set"] == "zapretgui"


def test_import_rejects_asset_path_traversal():
    escaped = presets.DATA_ROOT.parent / "escaped-pwn.lua"
    escaped.unlink(missing_ok=True)
    files = {
        "presets/evil-traversal.txt": b"--lua-init=@lua/../../escaped-pwn.lua --name=x\n",
        "lua/escaped-pwn.lua": b"-- pwned\n",
    }
    result = import_tree(files, overwrite=True)
    assert result["imported"] == []
    assert result["errors"]
    assert not escaped.exists()

    escaped_dir = presets.DATA_ROOT.parent / "escaped-auto-dir"
    files_auto = {
        "presets/evil-auto.txt": b"--hostlist-auto=lists/../../escaped-auto-dir/auto.txt --name=x\n",
    }
    result_auto = import_tree(files_auto, overwrite=True)
    assert result_auto["imported"] == []
    assert result_auto["errors"]
    assert not escaped_dir.exists()


def test_split_ref_preserves_leading_slash_for_absolute_paths():
    assert presets._split_ref("/etc/hosts.txt", "lists") is None
    assert presets._split_ref("./lists/a.txt", "lists") == ("lists", "a.txt")


def test_check_assets_and_details_do_not_probe_outside_data_root():
    outside = presets.DATA_ROOT.parent / "outside-secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    try:
        text = "--hostlist=lists/../../outside-secret.txt\n"
        assert presets.check_assets(text) == ["lists/../../outside-secret.txt"]
        details = presets.asset_details(text)
        assert details and details[0]["exists"] is False
    finally:
        outside.unlink(missing_ok=True)
