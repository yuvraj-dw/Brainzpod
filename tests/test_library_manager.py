import json
import types
from pathlib import Path

import pytest

import library_manager as lm
import sync


def _write_library(tmp_path):
    tracks = {}
    for key, album in (("a", "Album A"), ("b", "Album B"), ("c", "Album C")):
        rel = Path("Library") / "Artist" / album / f"01 - {key.upper()}.mp3"
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        tracks[key] = {
            "path": str(rel),
            "title": key.upper(),
            "artist": "Artist",
            "album": album,
            "duration": 100,
        }
    manifest = tmp_path / "Manifest" / "library.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"version": 1, "tracks": tracks}), encoding="utf-8")

    playlists = tmp_path / "Playlists"
    playlists.mkdir(parents=True, exist_ok=True)
    (playlists / "Keep.json").write_text(
        json.dumps({"name": "Keep", "tracks": ["b"]}), encoding="utf-8"
    )
    (playlists / "Other.json").write_text(
        json.dumps({"name": "Other", "tracks": ["c"]}), encoding="utf-8"
    )
    return tracks


def test_prune_deletes_permanently(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)

    lib, playlists = lm.load_state()
    plan = lm.plan_prune(lib, playlists, ["Artist|Album A"], ["Keep.json"])

    assert {item["key"] for item in plan["kept"]} == {"a", "b"}
    assert [item["key"] for item in plan["deleted"]] == ["c"]
    assert plan["retired_playlists"] == ["Other.json"]

    report = lm.execute_prune(lib, playlists, plan, itunes=False)

    assert len(report["deleted"]) == 1
    assert not (tmp_path / "Library" / "Artist" / "Album C" / "01 - C.mp3").exists()
    assert not (tmp_path / "Library" / "Artist" / "Album C").exists()
    assert (tmp_path / "Library" / "Artist" / "Album A" / "01 - A.mp3").is_file()

    # No archive is created anywhere.
    assert not any(path.name.startswith("_Archive_") for path in tmp_path.iterdir())

    assert (tmp_path / "Playlists" / "Keep.json").is_file()
    assert not (tmp_path / "Playlists" / "Other.json").exists()

    pruned = json.loads((tmp_path / "Manifest" / "library.json").read_text(encoding="utf-8"))
    assert set(pruned["tracks"]) == {"a", "b"}
    keep = json.loads((tmp_path / "Playlists" / "Keep.json").read_text(encoding="utf-8"))
    assert keep["tracks"] == ["b"]


def test_prune_can_delete_a_kept_playlists_track(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)

    lib, playlists = lm.load_state()
    plan = lm.plan_prune(lib, playlists, ["Artist|Album A"], ["Keep.json"],
                         protect_playlist_tracks=False)

    assert {item["key"] for item in plan["kept"]} == {"a"}
    assert {item["key"] for item in plan["deleted"]} == {"b", "c"}


def test_prune_can_empty_the_library(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    lib, playlists = lm.load_state()

    with pytest.raises(ValueError):
        lm.plan_prune(lib, playlists, [], [])

    plan = lm.plan_prune(lib, playlists, [], [], allow_empty=True)
    assert plan["kept"] == []
    assert {item["key"] for item in plan["deleted"]} == {"a", "b", "c"}

    report = lm.execute_prune(lib, playlists, plan, itunes=False)
    assert {item["key"] for item in report["deleted"]} == {"a", "b", "c"}

    saved = json.loads((tmp_path / "Manifest" / "library.json").read_text(
        encoding="utf-8"))
    assert saved["tracks"] == {}
    assert not any((tmp_path / "Library").rglob("*.mp3"))


def test_orphan_cover_art_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    cover = tmp_path / "Library" / "Artist" / "Album C" / "cover.jpg"
    cover.write_bytes(b"image")

    lib, playlists = lm.load_state()
    plan = lm.plan_prune(lib, playlists, ["Artist|Album A"], ["Keep.json"])
    lm.execute_prune(lib, playlists, plan, itunes=False)

    assert not cover.exists()
    assert not cover.parent.exists()


def _station_args(**overrides):
    args = types.SimpleNamespace(
        weekly=False, mix=False, neighbours=False, library=False,
        obsessions=False, recommendations=False, artist=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_station_flags_build_one_playlist_per_flag(monkeypatch):
    args = _station_args(mix=True, neighbours=True, artist="Radiohead")
    playlists = sync._station_playlists_from_args(args, limit=7)

    assert [item["id"] for item in playlists] == ["mix", "neighbours", "artist_radio"]
    assert playlists[-1]["title"] == "Artist Radio - Radiohead"


def test_no_station_flags_builds_nothing():
    assert sync._station_playlists_from_args(_station_args(), limit=5) == []


def test_prune_preserves_delivered_history(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    manifest_path = tmp_path / "Manifest" / "library.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["delivered"] = {
        "c": {"title": "C", "artist": "Artist", "album": "Album C", "duration": 100},
    }
    manifest_path.write_text(json.dumps(data), encoding="utf-8")

    lib, playlists = lm.load_state()
    plan = lm.plan_prune(
        lib, playlists, ["Artist|Album A"], ["Keep.json"], allow_empty=True
    )
    lm.execute_prune(lib, playlists, plan, itunes=False)

    pruned = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "c" not in pruned["tracks"]
    assert "c" in pruned["delivered"]
    assert sync.is_delivered({"title": "C", "artist": "Artist", "duration": 100})
