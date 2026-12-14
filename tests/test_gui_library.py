import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication  # noqa: E402

import brainzpod_gui as gui  # noqa: E402
import sync  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    return app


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


def _make_window():
    try:
        return gui.MainWindow()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Qt window unavailable: {exc}")


def test_settings_round_trips_download_workers(tmp_path, monkeypatch, qapp):
    cfg = tmp_path / "config.json"
    cfg.write_text('{"music_dir": "./Music", "download_workers": 5, '
                   '"lastfm_api_key": "secret"}', encoding="utf-8")
    monkeypatch.setattr(gui, "CONFIG_PATH", cfg)
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    window = _make_window()
    try:
        page = window.settings_page
        assert page.workers.value_() == 5
        page.workers.setValue(7)
        page.save()
        data = json.loads(cfg.read_text(encoding="utf-8"))
        assert data["download_workers"] == 7
        assert data["lastfm_api_key"] == "secret"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_command_worker_appends_workers_flag(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text('{"download_workers": 6}', encoding="utf-8")
    monkeypatch.setattr(gui, "CONFIG_PATH", cfg)

    captured = {}

    class FakeProc:
        def __init__(self, *args, **kwargs):
            import io
            self.stdout = io.BytesIO()

        def wait(self):
            return 0

    def fake_popen(cmd, *args, **kwargs):
        captured["cmd"] = list(cmd)
        return FakeProc()

    monkeypatch.setattr(gui.subprocess, "Popen", fake_popen)

    worker = gui.CommandWorker(["--weekly", "--limit", "20"])
    worker.start()
    assert captured["cmd"][-2:] == ["--workers", "6"]

    worker = gui.CommandWorker(["migrate"])
    worker.start()
    assert "--workers" not in captured["cmd"]


def test_gui_delete_is_permanent(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    window = _make_window()
    try:
        page = window.library_page
        page.refresh()

        for text, row in page.album_rows:
            row.setChecked(text.endswith("Album B"))
        page._update_counts()
        assert page.get_delete_albums() == ["Artist|Album B"]

        monkeypatch.setattr(gui, "confirm", lambda *args, **kwargs: True)

        def run_task(func, on_done, on_error):
            try:
                on_done(func())
            except Exception as exc:
                on_error(str(exc))

        monkeypatch.setattr(window, "run_task", run_task)
        page.delete_selected()

        assert (tmp_path / "Library" / "Artist" / "Album A" / "01 - A.mp3").is_file()
        assert not (tmp_path / "Library" / "Artist" / "Album B").exists()
        assert not any(p.name.startswith("_Archive_") for p in tmp_path.iterdir())

        saved = json.loads((tmp_path / "Manifest" / "library.json").read_text(
            encoding="utf-8"))
        assert set(saved["tracks"]) == {"a"}
        playlist = json.loads((tmp_path / "Playlists" / "Keep.json").read_text(
            encoding="utf-8"))
        assert playlist["tracks"] == []
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_gui_can_delete_everything(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    window = _make_window()
    try:
        page = window.library_page
        page.refresh()
        for _text, row in page.album_rows:
            row.setChecked(True)
        page._update_counts()

        monkeypatch.setattr(gui, "confirm_empty_library",
                            lambda *args, **kwargs: True)

        def run_task(func, on_done, on_error):
            try:
                on_done(func())
            except Exception as exc:
                on_error(str(exc))

        monkeypatch.setattr(window, "run_task", run_task)
        page.delete_selected()

        saved = json.loads((tmp_path / "Manifest" / "library.json").read_text(
            encoding="utf-8"))
        assert saved["tracks"] == {}
        assert not any((tmp_path / "Library").rglob("*.mp3"))
        assert not any(p.name.startswith("_Archive_") for p in tmp_path.iterdir())
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_gui_import_button_explains_unsupported_link(tmp_path, monkeypatch, qapp):
    window = _make_window()
    try:
        window.show_page("playlists")
        window.show()
        qapp.processEvents()
        page = window.playlists_page
        page.urls_box.setPlainText("https://example.com/not-a-playlist")
        qapp.processEvents()
        assert not page.btn_urls.isEnabled()
        assert page.url_error.isVisible()
        assert "Unsupported" in page.url_error.text()

        page.urls_box.setPlainText(
            "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
        qapp.processEvents()
        assert page.btn_urls.isEnabled()
        assert not page.url_error.isVisible()
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_gui_tools_buttons_actually_run_their_command(tmp_path, monkeypatch, qapp):
    window = _make_window()
    calls = []
    try:
        monkeypatch.setattr(
            window, "run_command",
            lambda args, label: calls.append((list(args), label)))
        tools = window.tools_page
        by_label = {b.text(): b for b in tools.run_controls}
        by_label["Import"].click()
        by_label["Dry run"].click()
        qapp.processEvents()
        assert calls[0][0] == ["import"]
        assert calls[1][0] == ["migrate", "--dry-run"]
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_gui_multi_station_and_link_commands(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    _write_library(tmp_path)
    window = _make_window()
    calls = []
    try:
        monkeypatch.setattr(
            window, "run_command",
            lambda args, label: calls.append((list(args), label)))
        page = window.playlists_page
        page.station_rows["weekly"].setChecked(True)
        page.station_rows["mix"].setChecked(True)
        page.run_stations()
        assert calls[-1][0] == ["--weekly", "--mix", "--limit", "20"]

        page.urls_box.setPlainText(
            "https://open.spotify.com/playlist/abc\n"
            "https://music.apple.com/us/playlist/xyz\n")
        page.run_urls()
        assert calls[-1][0] == [
            "playlist",
            "--playlist-url", "https://open.spotify.com/playlist/abc",
            "--playlist-url", "https://music.apple.com/us/playlist/xyz",
            "--limit", "20",
        ]
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
