import json
from pathlib import Path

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


def test_prune_archives_and_restores(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)

    lib, playlists = lm.load_state()
    plan = lm.plan_prune(lib, playlists, ["Artist|Album A"], ["Keep.json"])

    assert {item["key"] for item in plan["kept"]} == {"a", "b"}
    assert [item["key"] for item in plan["moved"]] == ["c"]

    report = lm.execute_prune(lib, playlists, plan, itunes=False)
    archive = Path(report["archive"])

    assert len(report["moved"]) == 1
    assert not (tmp_path / "Library" / "Artist" / "Album C" / "01 - C.mp3").exists()
    assert (archive / "Library" / "Artist" / "Album C" / "01 - C.mp3").is_file()
    assert (tmp_path / "Playlists" / "Keep.json").is_file()
    assert not (tmp_path / "Playlists" / "Other.json").exists()
    assert (archive / "Playlists" / "Other.json").is_file()

    pruned = json.loads((tmp_path / "Manifest" / "library.json").read_text(encoding="utf-8"))
    assert set(pruned["tracks"]) == {"a", "b"}
    keep = json.loads((tmp_path / "Playlists" / "Keep.json").read_text(encoding="utf-8"))
    assert keep["tracks"] == ["b"]

    result = lm.restore_archive(report["archive"], itunes=False)
    assert result["restored"] == 1
    assert (tmp_path / "Library" / "Artist" / "Album C" / "01 - C.mp3").is_file()

    restored = json.loads((tmp_path / "Manifest" / "library.json").read_text(encoding="utf-8"))
    assert set(restored["tracks"]) == {"a", "b", "c"}
