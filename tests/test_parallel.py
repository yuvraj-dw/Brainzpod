import json
import threading

import pytest

import sync


@pytest.fixture(autouse=True)
def _no_ipod_scan(monkeypatch):
    monkeypatch.setattr(sync, "SKIP_IPOD_TRACKS", False)


def _use_tmp_library(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(sync, "library_dir", lambda: tmp_path / "Library")
    monkeypatch.setattr(sync, "playlists_dir", lambda: tmp_path / "Playlists")
    monkeypatch.setattr(sync, "manifest_path",
                        lambda: tmp_path / "Manifest" / "library.json")


def test_enrich_metadata_overlaps_lookups(monkeypatch):
    import time
    active = []
    peak = []
    lock = threading.Lock()

    def enter(payload):
        with lock:
            active.append(1)
            peak.append(len(active))
        time.sleep(0.08)
        with lock:
            active.pop()
        return payload

    monkeypatch.setattr(sync, "fetch_spotify_metadata",
                        lambda a, t: enter({"duration": 160, "title": "S",
                                            "artist": "A", "album": "Al",
                                            "cover_url": "c"}))
    monkeypatch.setattr(sync, "_jiosaavn_metadata",
                        lambda t: enter({"song": "S", "primary_artists": "A",
                                         "encrypted_media_url": "x"}))
    monkeypatch.setattr(sync, "fetch_lastfm_track_info",
                        lambda a, t: enter({"genre": "Pop"}))

    out = sync.enrich_metadata({"artist": "A", "title": "S"})
    assert out["album"] == "Al"
    assert out["_saavn"]["encrypted_media_url"] == "x"
    assert out["genre"] == "Pop"
    assert max(peak) > 1


def test_enrich_metadata_merge_order_matches_sequential(monkeypatch):
    monkeypatch.setattr(sync, "fetch_spotify_metadata",
                        lambda a, t: {"duration": 160, "title": "S",
                                      "artist": "A", "album": "SP", "cover_url": "s"})
    monkeypatch.setattr(sync, "_jiosaavn_metadata",
                        lambda t: {"song": "S", "primary_artists": "A",
                                   "album": "SA", "encrypted_media_url": "x"})
    monkeypatch.setattr(sync, "fetch_lastfm_track_info",
                        lambda a, t: {"album": "LF", "genre": "Pop", "cover_url": "l"})
    out = sync.enrich_metadata({"artist": "A", "title": "S"})
    assert out["album"] == "SP"
    assert out["cover_url"] == "s"
    assert out["genre"] == "Pop"
    assert "_saavn" in out


def test_playlist_mode_runs_tracks_in_parallel(monkeypatch):
    import sys
    import time
    from pathlib import Path

    calls = []
    lock = threading.Lock()

    def fake_dl(track, playlist=None, **kwargs):
        with lock:
            calls.append(track["title"])
        time.sleep(0.03)
        return Path("fake.mp3")

    class Silent:
        @staticmethod
        def print(*args, **kwargs):
            return None

    monkeypatch.setattr(sys, "argv", ["sync.py", "playlist", "--weekly",
                                      "--workers", "4"])
    monkeypatch.setattr(sync, "download_song", fake_dl)
    monkeypatch.setattr(sync, "enrich_metadata", lambda t: t)
    monkeypatch.setattr(sync, "embed_metadata", lambda *a, **k: None)
    monkeypatch.setattr(sync, "save_playlist", lambda *a, **k: None)
    monkeypatch.setattr(sync, "auto_import", lambda: None)
    monkeypatch.setattr(sync, "console", Silent())
    monkeypatch.setattr(sync, "MUSIC_DIR", Path("."))
    monkeypatch.setattr(sync, "sanitize", lambda s: s)

    tracks = [{"artist": "A", "title": f"T{i}"} for i in range(4)]
    playlist = {"title": "P", "tracks": tracks}
    monkeypatch.setattr(sync, "_station_playlists_from_args",
                        lambda args, limit: [playlist])
    monkeypatch.setattr(sync, "track_key", lambda t: t["title"])

    t0 = time.time()
    sync.main()
    elapsed = time.time() - t0
    assert sorted(calls) == ["T0", "T1", "T2", "T3"]
    assert elapsed < 0.3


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
