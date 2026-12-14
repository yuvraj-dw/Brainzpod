import json
import threading

import sync


def _use_tmp_library(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(sync, "library_dir", lambda: tmp_path / "Library")
    monkeypatch.setattr(sync, "playlists_dir", lambda: tmp_path / "Playlists")
    monkeypatch.setattr(sync, "manifest_path",
                        lambda: tmp_path / "Manifest" / "library.json")


def test_atomic_json_write_temp_names_are_unique(tmp_path):
    names = []
    real_open = open

    def spy_open(file, *args, **kwargs):
        names.append(str(file))
        return real_open(file, *args, **kwargs)

    import builtins
    builtins.open = spy_open
    try:
        t1 = threading.Thread(target=sync._atomic_json_write,
                              args=(tmp_path / "a.json", {"a": 1}))
        t2 = threading.Thread(target=sync._atomic_json_write,
                              args=(tmp_path / "b.json", {"b": 2}))
        t1.start(); t2.start(); t1.join(); t2.join()
    finally:
        builtins.open = real_open
    tmps = [n for n in names if n.endswith(".tmp")]
    assert len(tmps) == 2
    assert tmps[0] != tmps[1]


def test_concurrent_register_track_keeps_every_write(tmp_path, monkeypatch):
    _use_tmp_library(tmp_path, monkeypatch)
    (tmp_path / "Library").mkdir()
    (tmp_path / "Manifest").mkdir(parents=True, exist_ok=True)

    def worker(n):
        p = tmp_path / "Library" / f"track{n}.mp3"
        p.write_bytes(b"")
        sync.register_track({"artist": "A", "title": f"T{n}"}, p)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    saved = json.loads((tmp_path / "Manifest" / "library.json").read_text(
        encoding="utf-8"))
    assert len(saved["tracks"]) == 8
