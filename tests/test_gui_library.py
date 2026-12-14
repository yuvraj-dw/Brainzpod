import json
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")


def _write_library(root: Path):
    tracks = {}
    for key, album in (("a", "Album A"), ("b", "Album B")):
        rel = Path("Library") / "Artist" / album / f"01 - {key.upper()}.mp3"
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        tracks[key] = {
            "path": str(rel), "title": key.upper(), "artist": "Artist",
            "album": album, "duration": 100,
        }
    manifest = root / "Manifest" / "library.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"version": 1, "tracks": tracks}),
                        encoding="utf-8")
    playlists = root / "Playlists"
    playlists.mkdir(parents=True, exist_ok=True)
    (playlists / "Keep.json").write_text(
        json.dumps({"name": "Keep", "tracks": ["b"]}), encoding="utf-8")


def test_gui_delete_is_permanent(tmp_path, monkeypatch):
    import sync
    import brainzpod_gui as gui

    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)

    try:
        app = gui.BrainzPodApp()
    except tk.TclError:
        pytest.skip("no display available")
    app.withdraw()
    try:
        page = app.library_page
        page.refresh()
        app.update_idletasks()

        for row in page.album_rows:
            row["var"].set(row["text"].endswith("Album A"))
        page._update_counts()
        assert page.get_keep_album_texts() == ["Artist|Album A"]

        monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)

        def run_task(label, func, on_done):
            on_done("ok", func())
            return True

        monkeypatch.setattr(app, "run_task", run_task)
        page.delete_unselected()

        assert (tmp_path / "Library" / "Artist" / "Album A" / "01 - A.mp3").is_file()
        assert not (tmp_path / "Library" / "Artist" / "Album B").exists()
        assert not any(p.name.startswith("_Archive_") for p in tmp_path.iterdir())

        saved = json.loads((tmp_path / "Manifest" / "library.json").read_text(
            encoding="utf-8"))
        assert set(saved["tracks"]) == {"a"}
    finally:
        app.destroy()
