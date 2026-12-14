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


def test_parallel_helper_preserves_order_and_runs_concurrently():
    live = []
    peak = []
    lock = threading.Lock()

    def work(idx, track):
        with lock:
            live.append(idx)
            peak.append(len(live))
        import time
        time.sleep(0.05)
        with lock:
            live.remove(idx)
        return f"{idx}:{track}"

    out = sync.download_tracks_parallel(["a", "b", "c", "d"], work, workers=3)
    assert out == ["1:a", "2:b", "3:c", "4:d"]
    assert max(peak) > 1


def test_parallel_helper_workers_one_is_sequential():
    live = 0
    peak = 0

    def work(idx, track):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        live -= 1
        return track

    assert sync.download_tracks_parallel(["a", "b", "c"], work, workers=1) == [
        "a", "b", "c"]
    assert peak == 1


def test_parallel_helper_survives_a_failing_track():
    def work(idx, track):
        if idx == 2:
            raise RuntimeError("boom")
        return track

    out = sync.download_tracks_parallel(["a", "b", "c"], work, workers=2)
    assert out == ["a", None, "c"]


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
