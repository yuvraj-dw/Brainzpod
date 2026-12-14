import shutil
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from mutagen.id3 import ID3, TIT2, USLT

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync

# Keep a handle on the real runner: individual tests patch sync.subprocess.run.
_REAL_RUN = subprocess.run

SYNCED_LRC = (
    "[ar:The Strokes]\r\n[ti:Reptilia]\r\n"
    "[00:17.28] He seemed impressed by the way you came in\r\n"
    "[00:21.03] \"Tell us a story, I know you're not boring\"\r\n"
)
PLAIN_LYRICS = "He seemed impressed by the way you came in\nTell us a story"


def _require_ffmpeg():
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")


def _make_tone(path, seconds=1.0):
    _require_ffmpeg()
    _REAL_RUN(
        [
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", str(seconds), "-c:a", "libmp3lame", "-q:a", "4", str(path),
        ],
        check=True,
        capture_output=True,
    )


def _make_silence_then_tone(path, silence=2.0, tone=33.0):
    _require_ffmpeg()
    _REAL_RUN(
        [
            "ffmpeg", "-y", "-hide_banner",
            "-f", "lavfi", "-i", f"aevalsrc=0:d={silence}:s=44100",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={tone}:sample_rate=44100",
            "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1",
            "-c:a", "libmp3lame", "-q:a", "4", str(path),
        ],
        check=True,
        capture_output=True,
    )


def _write_tags(path, title="Reptilia", lyrics=None):
    tags = ID3(path)
    tags.add(TIT2(encoding=3, text=title))
    if lyrics:
        tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
    tags.save(path)


# ---------------------------------------------------------------------------
# Bad-word filters
# ---------------------------------------------------------------------------

def test_bad_words_reject_b_side_markers():
    lowered = [word.lower() for word in sync.BAD_WORDS]
    assert "b-side" in lowered
    assert "b side" in lowered
    assert "instrumental" in lowered
    assert "karaoke" in lowered

    assert sync.is_bad_result("Reptilia (B-Side)", "Reptilia") is True
    assert sync.is_bad_result("Reptilia - B Side", "Reptilia") is True
    # A song actually named with the marker stays downloadable.
    assert sync.is_bad_result("B-Side", "B-Side") is False


def test_download_song_blocks_b_side_in_ytdlp_filter(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", False)

    track = {"artist": "The Strokes", "title": "Reptilia", "duration": 218}
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return MagicMock(returncode=1, stderr="no results")

    with patch("sync.search_jiosaavn", return_value=None), \
         patch("sync.subprocess.run", side_effect=fake_run):
        assert sync.download_song(track) is None

    filters = [cmd[cmd.index("--match-filter") + 1] for cmd in calls if "--match-filter" in cmd]
    assert filters
    assert "b-side" in filters[0]
    assert "b side" in filters[0]


# ---------------------------------------------------------------------------
# Leading-silence detection and trimming
# ---------------------------------------------------------------------------

def test_detect_leading_silence_reports_only_leading_silence(tmp_path):
    _require_ffmpeg()
    with_silence = tmp_path / "silence-then-tone.mp3"
    _make_silence_then_tone(with_silence, silence=2.0, tone=3.0)

    detected = sync._detect_leading_silence(with_silence)
    assert 1.6 <= detected <= 2.6

    tone_only = tmp_path / "tone.mp3"
    _make_tone(tone_only, seconds=3)
    assert sync._detect_leading_silence(tone_only) == 0.0
    assert sync._detect_leading_silence(tmp_path / "missing.mp3") == 0.0


def test_trim_leading_silence_shrinks_duration_and_keeps_tags(tmp_path):
    _require_ffmpeg()
    path = tmp_path / "Reptilia.mp3"
    _make_silence_then_tone(path, silence=2.0, tone=33.0)
    _write_tags(path, title="Reptilia", lyrics=SYNCED_LRC)

    before = sync._audio_duration(path)
    assert before >= 34

    trimmed = sync._trim_leading_silence(path)

    after = sync._audio_duration(path)
    assert 1.5 <= trimmed <= 2.6
    assert after < before - 1.5
    assert abs(after - (before - trimmed)) <= 1.0

    tags = ID3(path)
    assert str(tags["TIT2"]) == "Reptilia"
    assert tags.getall("USLT")[0].text == SYNCED_LRC


def test_trim_leading_silence_leaves_short_files_alone(tmp_path):
    _require_ffmpeg()
    path = tmp_path / "short.mp3"
    _make_silence_then_tone(path, silence=2.0, tone=3.0)
    before = path.read_bytes()

    assert sync._trim_leading_silence(path) == 0.0
    assert path.read_bytes() == before


def test_trim_and_update_duration_updates_track(tmp_path):
    _require_ffmpeg()
    path = tmp_path / "track.mp3"
    _make_silence_then_tone(path, silence=2.0, tone=33.0)
    track = {"title": "Track", "artist": "Artist", "duration": 999.0}

    assert sync._trim_and_update_duration(track, path, source="Jio") > 0
    assert 30 <= track["duration"] <= 34


# ---------------------------------------------------------------------------
# Bulk synced-lyrics upgrade
# ---------------------------------------------------------------------------

def test_has_embedded_lrc_distinguishes_synced_plain_and_missing(tmp_path):
    synced = tmp_path / "synced.mp3"
    plain = tmp_path / "plain.mp3"
    empty = tmp_path / "empty.mp3"
    for path in (synced, plain, empty):
        _make_tone(path)

    _write_tags(synced, lyrics=SYNCED_LRC)
    _write_tags(plain, lyrics=PLAIN_LYRICS)

    assert sync._has_embedded_lrc(synced) is True
    assert sync._has_embedded_lrc(plain) is False
    assert sync._has_embedded_lrc(empty) is False


def _seed_library(tmp_path, entries):
    tracks = {}
    for key, path, title in entries:
        tracks[key] = {
            "path": str(path.relative_to(tmp_path)) if path else f"Library/{title}.mp3",
            "title": title,
            "artist": "The Strokes",
            "album": "Room On Fire",
            "duration": 218.0,
            "itunes_persistent_id": "",
        }
    sync.save_library({"version": 1, "tracks": tracks})


def test_refresh_all_lyrics_upgrades_only_plain_to_synced(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    library = tmp_path / "Library" / "The Strokes" / "Room On Fire"
    library.mkdir(parents=True)

    already = library / "01 - Reptilia.mp3"
    plain = library / "02 - 12:51.mp3"
    no_lyrics = library / "03 - Automatic Stop.mp3"
    for path in (already, plain, no_lyrics):
        _make_tone(path)
    _write_tags(already, lyrics=SYNCED_LRC)
    _write_tags(plain, lyrics=PLAIN_LYRICS)

    missing = library / "04 - Missing.mp3"
    _seed_library(tmp_path, [
        ("a", already, "Reptilia"),
        ("b", plain, "12:51"),
        ("c", no_lyrics, "Automatic Stop"),
        ("d", missing, "Missing"),
    ])

    lyrics_by_title = {"12:51": SYNCED_LRC, "Automatic Stop": PLAIN_LYRICS}

    with patch("sync.fetch_lyrics", side_effect=lambda t: lyrics_by_title.get(t["title"])) as mock_fetch:
        result = sync.refresh_all_lyrics()

    assert result == {"updated": 1, "skipped": 3, "failed": 0}
    # The already-synced file is never re-fetched.
    assert [c.args[0]["title"] for c in mock_fetch.call_args_list] == ["12:51", "Automatic Stop"]
    assert ID3(plain).getall("USLT")[0].text == SYNCED_LRC
    assert ID3(no_lyrics).getall("USLT") == []
    assert ID3(already).getall("USLT")[0].text == SYNCED_LRC


def test_refresh_all_lyrics_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    library = tmp_path / "Library" / "The Strokes" / "Room On Fire"
    library.mkdir(parents=True)
    plain = library / "02 - 12:51.mp3"
    _make_tone(plain)
    _write_tags(plain, lyrics=PLAIN_LYRICS)
    _seed_library(tmp_path, [("b", plain, "12:51")])

    with patch("sync.fetch_lyrics", return_value=SYNCED_LRC):
        result = sync.refresh_all_lyrics(dry_run=True)

    assert result["updated"] == 1
    assert ID3(plain).getall("USLT")[0].text == PLAIN_LYRICS


def test_refresh_all_lyrics_respects_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    library = tmp_path / "Library" / "The Strokes" / "Room On Fire"
    library.mkdir(parents=True)
    first = library / "01 - a.mp3"
    second = library / "02 - b.mp3"
    for path in (first, second):
        _make_tone(path)
    _seed_library(tmp_path, [("a", first, "One"), ("b", second, "Two")])

    with patch("sync.fetch_lyrics", return_value=PLAIN_LYRICS) as mock_fetch:
        result = sync.refresh_all_lyrics(limit=1)

    assert result["updated"] == 0
    assert mock_fetch.call_count == 1


# ---------------------------------------------------------------------------
# Fingerprint verification
# ---------------------------------------------------------------------------

def _fake_shazam(payload=None, error=None):
    class FakeShazam:
        async def recognize(self, path):
            if error:
                raise error
            return payload

    module = types.ModuleType("shazamio")
    module.Shazam = FakeShazam
    return module


def _fingerprint_file(tmp_path):
    path = tmp_path / "song.mp3"
    path.write_bytes(b"\0" * 40000)
    return path


def test_verify_audio_identity_accepts_match(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    monkeypatch.setitem(sys.modules, "shazamio", _fake_shazam(
        {"track": {"title": "Reptilia", "subtitle": "The Strokes"}}
    ))
    path = _fingerprint_file(tmp_path)

    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is True


def test_verify_audio_identity_rejects_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    monkeypatch.setitem(sys.modules, "shazamio", _fake_shazam(
        {"track": {"title": "12:51", "subtitle": "The Strokes"}}
    ))
    path = _fingerprint_file(tmp_path)

    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is False


def test_verify_audio_identity_returns_none_when_it_cannot_tell(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    path = _fingerprint_file(tmp_path)

    # No Shazam match in the response.
    monkeypatch.setitem(sys.modules, "shazamio", _fake_shazam({"matches": []}))
    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None

    # Shazam call raised (offline, quota, decode error).
    monkeypatch.setitem(sys.modules, "shazamio", _fake_shazam(error=RuntimeError("offline")))
    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None

    # Package missing.
    monkeypatch.setitem(sys.modules, "shazamio", None)
    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None

    # Disabled by config.
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", False)
    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None

    # File too small to be audio.
    assert sync._verify_audio_identity(tmp_path / "nope.mp3", "Reptilia", "The Strokes") is None


def test_verify_audio_identity_times_out_instead_of_hanging(tmp_path, monkeypatch):
    import asyncio
    import time

    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    monkeypatch.setattr(sync, "SHAZAM_TIMEOUT", 0.2)
    path = _fingerprint_file(tmp_path)

    class SlowShazam:
        async def recognize(self, path):
            await asyncio.sleep(30)
            return {"track": {"title": "Reptilia", "subtitle": "The Strokes"}}

        async def close(self):
            return None

    module = types.ModuleType("shazamio")
    module.Shazam = SlowShazam
    monkeypatch.setitem(sys.modules, "shazamio", module)

    started = time.time()
    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None
    assert time.time() - started < 2


def test_verify_audio_identity_bounds_shazam_retries(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    path = _fingerprint_file(tmp_path)
    captured = {}

    class FakeShazam:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs

        async def recognize(self, path):
            return {"track": {"title": "Reptilia", "subtitle": "The Strokes"}}

        async def close(self):
            return None

    module = types.ModuleType("shazamio")
    module.Shazam = FakeShazam
    monkeypatch.setitem(sys.modules, "shazamio", module)

    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is True
    if "http_client" in captured["kwargs"]:
        attempts = captured["kwargs"]["http_client"].retry_options.attempts
        assert attempts <= 3


def _fake_shazam_with_client(recognize_result=None, sleep=0):
    """Fake shazamio whose injected HTTPClient is NOT closed by Shazam.close()
    (matching real shazamio: only clients Shazam built itself are owned)."""
    import asyncio

    closed = []

    class FakeHTTPClient:
        def __init__(self, retry_options=None):
            self.retry_options = retry_options

        async def close(self):
            closed.append(True)

    class FakeShazam:
        def __init__(self, http_client=None):
            self.http_client = http_client

        async def recognize(self, path):
            if sleep:
                await asyncio.sleep(sleep)
            return recognize_result

        async def close(self):
            return None  # injected client is not ours to close

    client_mod = types.ModuleType("shazamio.client")
    client_mod.HTTPClient = FakeHTTPClient
    module = types.ModuleType("shazamio")
    module.Shazam = FakeShazam
    module.client = client_mod
    return module, client_mod, closed


def test_verify_audio_identity_closes_injected_http_client(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    path = _fingerprint_file(tmp_path)
    module, client_mod, closed = _fake_shazam_with_client(
        {"track": {"title": "Reptilia", "subtitle": "The Strokes"}})
    monkeypatch.setitem(sys.modules, "shazamio", module)
    monkeypatch.setitem(sys.modules, "shazamio.client", client_mod)

    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is True
    assert closed == [True]


def test_verify_audio_identity_closes_client_after_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    monkeypatch.setattr(sync, "SHAZAM_TIMEOUT", 0.1)
    path = _fingerprint_file(tmp_path)
    module, client_mod, closed = _fake_shazam_with_client(sleep=30)
    monkeypatch.setitem(sys.modules, "shazamio", module)
    monkeypatch.setitem(sys.modules, "shazamio.client", client_mod)

    assert sync._verify_audio_identity(path, "Reptilia", "The Strokes") is None
    assert closed == [True]


def test_download_song_deletes_mislabeled_audio_and_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)

    saavn = {
        "encrypted_media_url": "enc",
        "song": "Reptilia",
        "primary_artists": "The Strokes",
        "album": "Room On Fire",
    }
    track = {"artist": "The Strokes", "title": "Reptilia", "duration": 100}
    dest = sync.library_destination(track)
    attempts = {"jiosaavn": 0, "ytdlp": 0}

    def fake_run(cmd, **kwargs):
        if any("silencedetect" in str(part) for part in cmd):
            return MagicMock(returncode=0, stderr="")
        if "-c:a" in cmd:
            attempts["jiosaavn"] += 1
        else:
            attempts["ytdlp"] += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        _REAL_RUN(
            ["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i",
             "sine=frequency=440:sample_rate=44100", "-t", "100", str(dest)],
            check=True,
            capture_output=True,
        )
        return MagicMock(returncode=0)

    with patch("sync.search_jiosaavn", return_value=saavn), \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync._verify_audio_identity", return_value=False), \
         patch("sync.subprocess.run", side_effect=fake_run):
        assert sync.download_song(track) is None

    assert attempts == {"jiosaavn": 1, "ytdlp": 1}
    assert not dest.exists()


def test_download_song_keeps_file_when_verification_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)

    saavn = {
        "encrypted_media_url": "enc",
        "song": "Reptilia",
        "primary_artists": "The Strokes",
        "album": "Room On Fire",
    }
    track = {"artist": "The Strokes", "title": "Reptilia", "duration": 100}
    dest = sync.library_destination(track)

    def fake_run(cmd, **kwargs):
        if any("silencedetect" in str(part) for part in cmd):
            return MagicMock(returncode=0, stderr="")
        dest.parent.mkdir(parents=True, exist_ok=True)
        _REAL_RUN(
            ["ffmpeg", "-y", "-hide_banner", "-f", "lavfi", "-i",
             "sine=frequency=440:sample_rate=44100", "-t", "100", str(dest)],
            check=True,
            capture_output=True,
        )
        return MagicMock(returncode=0)

    with patch("sync.search_jiosaavn", return_value=saavn), \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync._verify_audio_identity", return_value=None), \
         patch("sync.subprocess.run", side_effect=fake_run):
        assert sync.download_song(track) == dest

    assert dest.exists()
