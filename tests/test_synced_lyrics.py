import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from mutagen.id3 import ID3, TIT2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync


SYNCED_LRC = (
    "[ar:The Strokes]\r\n[ti:Reptilia]\r\n"
    "[00:17.28] He seemed impressed by the way you came in\r\n"
    "[00:21.03] \"Tell us a story, I know you're not boring\"\r\n"
    "[00:25.29] I was afraid that you would not insist\r\n"
)


def test_has_lrc_timestamps_requires_two_timed_lines():
    assert sync._has_lrc_timestamps(SYNCED_LRC) is True
    # Multiple stamps on one line still count as one timed line.
    one_line = "[00:12.34][01:20.10] This ship is taking me far away"
    assert sync._has_lrc_timestamps(one_line) is False


def test_has_lrc_timestamps_ignores_metadata_and_malformed_tags():
    assert sync._has_lrc_timestamps("") is False
    assert sync._has_lrc_timestamps(None) is False
    assert sync._has_lrc_timestamps("[ar:Muse]\n[ti:Starlight]\n[length:04:00]") is False
    assert sync._has_lrc_timestamps("[0:aa.bb] nope\n[1:2] nope\n[00:12.3456] nope") is False
    assert sync._has_lrc_timestamps("Just plain lyrics\nwith no timing") is False


def test_extract_lrclib_lyrics_prefers_synced_text():
    item = {
        "instrumental": False,
        "plainLyrics": "He seemed impressed by the way you came in",
        "syncedLyrics": SYNCED_LRC,
    }
    assert sync._extract_lrclib_lyrics(item) == SYNCED_LRC


def test_extract_lrclib_lyrics_falls_back_to_plain_lyrics():
    item = {
        "instrumental": False,
        "plainLyrics": "Line one\r\nLine two",
        "syncedLyrics": "[00:01.00] Line one",  # one timed line only
    }
    assert sync._extract_lrclib_lyrics(item) == "Line one\nLine two"


def test_extract_lrclib_lyrics_strips_one_line_or_malformed_lrc():
    assert (
        sync._extract_lrclib_lyrics({"syncedLyrics": "[00:01.00] Only line"})
        == "Only line"
    )
    assert (
        sync._extract_lrclib_lyrics({"syncedLyrics": "[00:bogus] nope\n[xx:yy] nope"})
        == "[00:bogus] nope\n[xx:yy] nope"
    )
    assert sync._extract_lrclib_lyrics({"instrumental": True, "syncedLyrics": SYNCED_LRC}) is None


def test_fetch_lyrics_keeps_synced_lrc_from_lrclib():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "instrumental": False,
        "plainLyrics": "He seemed impressed by the way you came in",
        "syncedLyrics": SYNCED_LRC,
    }
    with patch("sync.requests.get", return_value=resp):
        lyrics = sync.fetch_lyrics({"artist": "The Strokes", "title": "Reptilia", "duration": 218})

    assert lyrics == SYNCED_LRC


def test_refresh_lyrics_reembeds_uslt_without_download(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    path = tmp_path / "Library" / "The Strokes" / "Room On Fire" / "02 - Reptilia.mp3"
    path.parent.mkdir(parents=True)
    ID3().save(path)
    tags = ID3(path)
    tags.add(TIT2(encoding=3, text="Reptilia"))
    tags.save(path)

    sync.save_library({
        "version": 1,
        "tracks": {
            "text:the strokes|reptilia|218": {
                "path": str(path.relative_to(tmp_path)),
                "title": "Reptilia",
                "artist": "The Strokes",
                "album": "Room On Fire",
                "duration": 218.0,
                "itunes_persistent_id": "",
            }
        },
    })

    with patch("sync.fetch_lyrics", return_value=SYNCED_LRC) as mock_fetch:
        assert sync.refresh_lyrics("reptilia") is True

    mock_fetch.assert_called_once()
    assert ID3(path).getall("USLT")[0].text == SYNCED_LRC


def test_refresh_lyrics_reports_missing_title(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    with patch("sync.fetch_lyrics") as mock_fetch:
        assert sync.refresh_lyrics("No Such Song") is False
    mock_fetch.assert_not_called()
