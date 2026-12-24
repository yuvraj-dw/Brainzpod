import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests as req_lib
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync

# Keep a handle on the real runner: tests patch sync.subprocess.run.
_REAL_RUN = subprocess.run


def _is_ffmpeg_probe(cmd):
    """Silence-detection probes run through subprocess.run too; fakes skip them."""
    return any("silencedetect" in str(part) for part in cmd)


@pytest.fixture(autouse=True)
def _disable_itunes_import(monkeypatch):
    monkeypatch.setattr(sync, "AUTO_IMPORT_ITUNES", False)
    # Fingerprint checks hit the network; dedicated tests opt back in.
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", False)
    # Device scans need a connected iPod; unit tests run without one.
    monkeypatch.setattr(sync, "SKIP_IPOD_TRACKS", False)


def test_format_album_filename_single_disc_zero_padded():
    assert sync.format_album_filename("Take a Bow", 1, track_count=12) == "01 - Take a Bow"
    assert sync.format_album_filename("Starlight", 2, track_count=12) == "02 - Starlight"
    assert sync.format_album_filename("Intro", 1, track_count=105) == "001 - Intro"


def test_format_album_filename_multidisc_and_sanitization():
    assert (
        sync.format_album_filename("Dani California", 1, track_count=14, disc_number=1, disc_count=2)
        == "1-01 - Dani California"
    )
    assert (
        sync.format_album_filename("Desecration Smile", 1, track_count=14, disc_number=2, disc_count=2)
        == "2-01 - Desecration Smile"
    )
    assert sync.format_album_filename("What/Is:This?", 3, track_count=10) == "03 - WhatIsThis"


def test_download_song_uses_custom_filename_stem_for_existing_skip(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    existing = tmp_path / "Library" / "Muse" / "Take a Bow.mp3"
    existing.parent.mkdir(parents=True)
    _make_media(existing)
    track = {"artist": "Muse", "title": "Take a Bow"}
    sync.register_track(track, existing)

    with patch("sync.search_jiosaavn") as mock_saavn:
        out = sync.download_song(track, filename_stem="01 - Take a Bow")

    assert out == existing
    mock_saavn.assert_not_called()


def test_strip_lrc_timestamps_removes_headers_and_timecodes():
    raw = (
        "[ar:Muse]\r\n[ti:Starlight]\r\n"
        "[00:12.34] Far away\r\n"
        "[00:16.50][01:20.10] <00:16.50>This ship is taking me far away\r\n\r\n\r\n"
        "[00:22.00] Far away from the memories\r\n"
    )
    cleaned = sync.strip_lrc_timestamps(raw)
    assert cleaned == (
        "Far away\n"
        "This ship is taking me far away\n\n"
        "Far away from the memories"
    )
    assert sync.strip_lrc_timestamps("[ar:Muse]\n[00:10.00]   ") is None


def test_fetch_lyrics_prefers_lrclib_get_plain_lyrics():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "instrumental": False,
        "plainLyrics": "Line one\r\nLine two",
        "syncedLyrics": "[00:01.00] Line one",
    }
    with patch("sync.requests.get", return_value=resp) as mock_get:
        lyrics = sync.fetch_lyrics({
            "artist": "Muse",
            "title": "Starlight",
            "album": "Black Holes and Revelations",
            "duration": 240.0,
        })

    assert lyrics == "Line one\nLine two"
    assert mock_get.call_count == 1
    assert mock_get.call_args.args[0] == "https://lrclib.net/api/get"


def test_fetch_lyrics_stops_on_instrumental_without_fallback():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"instrumental": True, "plainLyrics": None, "syncedLyrics": None}
    with patch("sync.requests.get", return_value=resp) as mock_get:
        lyrics = sync.fetch_lyrics({"artist": "Muse", "title": "Interlude", "duration": 60})

    assert lyrics is None
    assert mock_get.call_count == 1


def test_fetch_lyrics_falls_back_to_lrclib_search_with_strict_validation():
    get_404 = MagicMock(status_code=404)
    search_200 = MagicMock(status_code=200)
    search_200.json.return_value = [
        {
            "artistName": "Wrong Artist",
            "trackName": "Ghodey Pe Sawaar",
            "duration": 193,
            "plainLyrics": "Wrong lyrics",
        },
        {
            "artistName": "Amit Trivedi & Sireesha Bhagavatula",
            "trackName": "Ghodey Pe Sawaar",
            "albumName": "Qala",
            "duration": 194,
            "instrumental": False,
            "plainLyrics": "",
            "syncedLyrics": "[00:10.00] Ghodey pe sawaar",
        },
    ]

    with patch("sync.requests.get", side_effect=[get_404, search_200]) as mock_get:
        lyrics = sync.fetch_lyrics({
            "artist": "Sireesha Bhagavatula",
            "title": "Ghodey Pe Sawaar",
            "album": "Qala (Music From The Netflix Film)",
            "duration": 193,
        })

    assert lyrics == "Ghodey pe sawaar"
    assert mock_get.call_args_list[1].args[0] == "https://lrclib.net/api/search"


def test_fetch_lyrics_skips_lrclib_search_on_timeout_and_uses_lyrics_ovh():
    ovh_200 = MagicMock(status_code=200)
    ovh_200.json.return_value = {"lyrics": "Corrupt, you corrupt\r\nBring corruption"}

    with patch("sync.requests.get", side_effect=[req_lib.ReadTimeout("timeout"), ovh_200]) as mock_get:
        lyrics = sync.fetch_lyrics({"artist": "Muse", "title": "Take a Bow", "duration": 275})

    assert lyrics == "Corrupt, you corrupt\nBring corruption"
    assert mock_get.call_count == 2
    assert "api.lyrics.ovh/v1/Muse/Take%20a%20Bow" in mock_get.call_args_list[1].args[0]


def test_fetch_lyrics_lyrics_ovh_retries_without_parenthetical():
    get_404 = MagicMock(status_code=404)
    search_empty = MagicMock(status_code=200)
    search_empty.json.return_value = []
    ovh_404 = MagicMock(status_code=404)
    ovh_200 = MagicMock(status_code=200)
    ovh_200.json.return_value = {"lyrics": "Cleaned title lyrics"}

    with patch("sync.requests.get", side_effect=[get_404, search_empty, ovh_404, ovh_200]) as mock_get:
        lyrics = sync.fetch_lyrics({"artist": "Artist", "title": "Song (Bonus Track)"})

    assert lyrics == "Cleaned title lyrics"
    assert mock_get.call_args_list[3].args[0].endswith("/Artist/Song")


def _make_media(path: Path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    _REAL_RUN(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.2", str(path)],
        check=True,
        capture_output=True,
    )


def _make_media_seconds(path: Path, seconds: float):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    _REAL_RUN(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", str(seconds), str(path)],
        check=True,
        capture_output=True,
    )


def test_embed_metadata_mp3_writes_track_disc_and_lyrics(tmp_path):
    mp3 = tmp_path / "01 - Take a Bow.mp3"
    _make_media(mp3)
    track = {
        "title": "Take a Bow",
        "artist": "Muse",
        "album": "Black Holes and Revelations",
        "album_artist": "Muse",
        "genre": "Alternative",
        "year": "2006",
        "track_number": 1,
        "track_count": 12,
        "disc_number": 1,
        "disc_count": 2,
    }

    with patch("sync.fetch_lyrics", return_value="Corrupt, you corrupt"):
        sync.embed_metadata(mp3, track, embed_lyrics=True)

    tags = ID3(mp3)
    assert str(tags["TRCK"]) == "1/12"
    assert str(tags["TPOS"]) == "1/2"
    uslt = tags.getall("USLT")
    assert len(uslt) == 1
    assert uslt[0].text == "Corrupt, you corrupt"
    assert sync.has_embedded_lyrics(mp3) is True


def test_embed_metadata_preserves_existing_lyrics_and_skips_refetch(tmp_path):
    mp3 = tmp_path / "song.mp3"
    _make_media(mp3)
    track = {"title": "Take a Bow", "artist": "Muse", "lyrics": "Existing lyrics"}
    sync.embed_metadata(mp3, track, embed_lyrics=True)

    with patch("sync.fetch_lyrics") as mock_fetch:
        sync.embed_metadata(mp3, {"title": "Take a Bow", "artist": "Muse", "track_number": 1}, embed_lyrics=True)

    mock_fetch.assert_not_called()
    assert ID3(mp3).getall("USLT")[0].text == "Existing lyrics"


def test_embed_metadata_mp4_writes_trkn_disk_and_lyrics(tmp_path):
    m4a = tmp_path / "01 - Track.m4a"
    _make_media(m4a)
    track = {
        "title": "Track",
        "artist": "Artist",
        "album": "Album",
        "track_number": 3,
        "track_count": 10,
        "disc_number": 2,
        "disc_count": 2,
        "lyrics": "Line 1\nLine 2",
    }

    sync.embed_metadata(m4a, track, embed_lyrics=True)
    mp4 = MP4(m4a)
    assert mp4["trkn"] == [(3, 10)]
    assert mp4["disk"] == [(2, 2)]
    assert mp4["\xa9lyr"] == ["Line 1\nLine 2"]
    assert sync.has_embedded_lyrics(m4a) is True


def test_enrich_metadata_populates_track_and_disc_numbers():
    itunes_resp = MagicMock(status_code=200)
    itunes_resp.json.return_value = {
        "results": [{
            "artistName": "Muse",
            "trackName": "Starlight",
            "collectionName": "Black Holes and Revelations",
            "primaryGenreName": "Alternative",
            "releaseDate": "2006-07-03T07:00:00Z",
            "trackTimeMillis": 240000,
            "trackNumber": 2,
            "trackCount": 12,
            "discNumber": 1,
            "discCount": 1,
            "artworkUrl100": "https://example.com/100x100.jpg",
        }]
    }
    with patch("sync.fetch_spotify_metadata", return_value={}), \
         patch("sync.requests.get", return_value=itunes_resp):
        out = sync.enrich_metadata({"artist": "Muse", "title": "Starlight"})

    assert out["track_number"] == 2
    assert out["track_count"] == 12
    assert out["disc_number"] == 1
    assert out["disc_count"] == 1


def test_download_album_sorts_tracks_and_tags_order_in_library(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)

    search_resp = MagicMock(status_code=200)
    search_resp.json.return_value = {
        "resultCount": 1,
        "results": [{"collectionId": 999, "collectionName": "Black Holes and Revelations", "artistName": "Muse"}],
    }
    lookup_resp = MagicMock(status_code=200)
    lookup_resp.json.return_value = {
        "results": [
            {"wrapperType": "collection", "collectionId": 999},
            {
                "wrapperType": "track",
                "kind": "song",
                "artistName": "Muse",
                "trackName": "Starlight",
                "collectionName": "Black Holes and Revelations",
                "trackNumber": 2,
                "trackCount": 2,
                "discNumber": 1,
                "discCount": 1,
                "trackTimeMillis": 240000,
            },
            {
                "wrapperType": "track",
                "kind": "music-video",
                "artistName": "Muse",
                "trackName": "Starlight (Video)",
                "trackNumber": 99,
            },
            {
                "wrapperType": "track",
                "kind": "song",
                "artistName": "Muse",
                "trackName": "Take a Bow",
                "collectionName": "Black Holes and Revelations",
                "trackNumber": 1,
                "trackCount": 2,
                "discNumber": 1,
                "discCount": 1,
                "trackTimeMillis": 275000,
            },
        ]
    }

    seen_stems = []

    def fake_download(track, outdir=None, filename_stem=None, playlist=None):
        seen_stems.append(filename_stem)
        p = sync.library_destination(track, filename_stem)
        p.parent.mkdir(parents=True, exist_ok=True)
        _make_media(p)
        return p

    with patch("sync.fetch_spotify_album", return_value=None), \
         patch("sync.requests.get", side_effect=[search_resp, lookup_resp]), \
         patch("sync.download_song", side_effect=fake_download), \
         patch("sync.fetch_lyrics", return_value="Test lyrics"):
        sync.download_album("Black Holes and Revelations", embed_lyrics=True)

    album_dir = tmp_path / "Library" / "Muse" / "Black Holes and Revelations"
    # Tracks may start in any order when downloaded in parallel; the sorted
    # tracklist order is proven by the track numbers below.
    assert sorted(seen_stems) == ["01 - Take a Bow", "02 - Starlight"]
    assert (album_dir / "01 - Take a Bow.mp3").exists()
    assert (album_dir / "02 - Starlight.mp3").exists()
    assert str(ID3(album_dir / "01 - Take a Bow.mp3")["TRCK"]) == "1/2"
    assert str(ID3(album_dir / "02 - Starlight.mp3")["TRCK"]) == "2/2"
    assert ID3(album_dir / "01 - Take a Bow.mp3").getall("USLT")[0].text == "Test lyrics"


def test_download_album_multidisc_ordering_and_filenames(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)

    search_resp = MagicMock(status_code=200)
    search_resp.json.return_value = {
        "resultCount": 1,
        "results": [{"collectionId": 555, "collectionName": "Double Album", "artistName": "Band"}],
    }
    lookup_resp = MagicMock(status_code=200)
    lookup_resp.json.return_value = {
        "results": [
            {"wrapperType": "collection", "collectionId": 555},
            {
                "wrapperType": "track",
                "kind": "song",
                "artistName": "Band",
                "trackName": "Disc Two Opener",
                "collectionName": "Double Album",
                "trackNumber": 1,
                "trackCount": 1,
                "discNumber": 2,
                "discCount": 2,
                "trackTimeMillis": 180000,
            },
            {
                "wrapperType": "track",
                "kind": "song",
                "artistName": "Band",
                "trackName": "Disc One Opener",
                "collectionName": "Double Album",
                "trackNumber": 1,
                "trackCount": 1,
                "discNumber": 1,
                "discCount": 2,
                "trackTimeMillis": 200000,
            },
        ]
    }

    seen_stems = []

    def fake_download(track, outdir=None, filename_stem=None, playlist=None):
        seen_stems.append(filename_stem)
        p = sync.library_destination(track, filename_stem)
        p.parent.mkdir(parents=True, exist_ok=True)
        _make_media(p)
        return p

    with patch("sync.fetch_spotify_album", return_value=None), \
         patch("sync.requests.get", side_effect=[search_resp, lookup_resp]), \
         patch("sync.download_song", side_effect=fake_download):
        sync.download_album("Double Album", embed_lyrics=False)

    # Parallel workers may start in any order; tags below prove disc order.
    assert sorted(seen_stems) == ["1-01 - Disc One Opener", "2-01 - Disc Two Opener"]
    album_dir = tmp_path / "Library" / "Band" / "Double Album"
    assert str(ID3(album_dir / "1-01 - Disc One Opener.mp3")["TPOS"]) == "1/2"
    assert str(ID3(album_dir / "2-01 - Disc Two Opener.mp3")["TPOS"]) == "2/2"


def test_main_passes_no_lyrics_flag(monkeypatch):
    captured = {}
    monkeypatch.setattr("sys.argv", ["sync.py", "album", "Qala", "--no-lyrics"])
    with patch("sync.download_album", side_effect=lambda q, embed_lyrics=True: captured.update({"q": q, "embed_lyrics": embed_lyrics})):
        sync.main()
    assert captured == {"q": "Qala", "embed_lyrics": False}


def test_main_passes_no_lyrics_flag_for_song_and_playlist(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)

    captured_song = {}
    monkeypatch.setattr("sys.argv", ["sync.py", "song", "Muse - Starlight", "--no-lyrics"])
    with patch("sync.download_single_song", side_effect=lambda q, embed_lyrics=True: captured_song.update({"q": q, "embed_lyrics": embed_lyrics})):
        sync.main()
    assert captured_song == {"q": "Muse - Starlight", "embed_lyrics": False}

    captured_embed = {}
    monkeypatch.setattr("sys.argv", ["sync.py", "--recommendations", "--no-lyrics"])
    fake_mp3 = tmp_path / "Library" / "Muse" / "Starlight.mp3"

    def fake_download_song(track, outdir=None, filename_stem=None, playlist=None):
        fake_mp3.parent.mkdir(parents=True, exist_ok=True)
        _make_media(fake_mp3)
        return fake_mp3

    with patch("sync.get_lastfm_recommendations", return_value=[{"artist": "Muse", "title": "Starlight"}]), \
         patch("sync.enrich_metadata", side_effect=lambda t: t), \
         patch("sync.download_song", side_effect=fake_download_song), \
         patch("sync.embed_metadata", side_effect=lambda p, t, embed_lyrics=True: captured_embed.update({"embed_lyrics": embed_lyrics})):
        sync.main()
    assert captured_embed == {"embed_lyrics": False}


def test_embed_metadata_no_lyrics_preserves_existing_uslt(tmp_path):
    mp3 = tmp_path / "song.mp3"
    _make_media(mp3)
    sync.embed_metadata(mp3, {"title": "Song", "artist": "Artist", "lyrics": "Keep me"}, embed_lyrics=True)

    with patch("sync.fetch_lyrics") as mock_fetch:
        sync.embed_metadata(mp3, {"title": "Song", "artist": "Artist", "track_number": 2}, embed_lyrics=False)

    mock_fetch.assert_not_called()
    assert ID3(mp3).getall("USLT")[0].text == "Keep me"
    assert str(ID3(mp3)["TRCK"]) == "2"


def test_fetch_lyrics_lyrics_ovh_retries_primary_artist_on_collab():
    ovh_404 = MagicMock(status_code=404)
    ovh_200 = MagicMock(status_code=200)
    ovh_200.json.return_value = {"lyrics": "Primary artist lyrics"}

    with patch("sync._fetch_lrclib_lyrics", return_value=(None, False)), \
         patch("sync.requests.get", side_effect=[ovh_404, ovh_200]) as mock_get:
        lyrics = sync.fetch_lyrics({"artist": "Muse & Guest", "title": "Starlight"})

    assert lyrics == "Primary artist lyrics"
    assert mock_get.call_args_list[1].args[0].endswith("/Muse/Starlight")


def test_fetch_lyrics_retries_lrclib_with_primary_artist_for_multi_artist_credits():
    get_404 = MagicMock(status_code=404)
    full_credit_empty = MagicMock(status_code=200)
    full_credit_empty.json.return_value = []
    primary_hits = MagicMock(status_code=200)
    primary_hits.json.return_value = [
        {
            "artistName": "Amit Trivedi",
            "trackName": "Rubaaiyaan",
            "albumName": "Qala",
            "duration": 267,
            "instrumental": False,
            "plainLyrics": "Rubaaiyaan lyrics",
        }
    ]

    with patch("sync.requests.get", side_effect=[get_404, full_credit_empty, primary_hits]) as mock_get:
        lyrics = sync.fetch_lyrics({
            "artist": "Amit Trivedi, Swanand Kirkire & Shahid Mallya",
            "title": "Rubaaiyaan",
            "album": "Qala (Music From The Netflix Film)",
            "duration": 267,
        })

    assert lyrics == "Rubaaiyaan lyrics"
    assert mock_get.call_args_list[2].kwargs["params"] == {
        "track_name": "Rubaaiyaan",
        "artist_name": "Amit Trivedi",
    }


def test_is_bad_result_rejects_alternates_but_not_words_containing_them():
    assert sync.is_bad_result("Starlight (Instrumental)")
    assert sync.is_bad_result("Starlight (Karaoke Version)")
    assert sync.is_bad_result("Starlight (Cover)")
    assert sync.is_bad_result("Creep - Slowed + Reverb")
    assert sync.is_bad_result("Creep (Live)", "Creep")
    assert not sync.is_bad_result("Live Forever", "Live Forever")
    assert not sync.is_bad_result("Deliver")
    assert not sync.is_bad_result("Undercover")
    assert not sync.is_bad_result("Starlight")


def test_enrich_metadata_skips_alternate_recordings():
    itunes_resp = MagicMock(status_code=200)
    itunes_resp.json.return_value = {
        "results": [
            {
                "artistName": "Muse",
                "trackName": "Starlight (Instrumental)",
                "collectionName": "Starlight",
            },
            {
                "artistName": "Muse",
                "trackName": "Starlight",
                "collectionName": "Black Holes and Revelations",
                "artworkUrl100": "https://example.com/100x100.jpg",
                "trackTimeMillis": 240000,
            },
        ]
    }
    with patch("sync.fetch_spotify_metadata", return_value={}), \
         patch("sync.requests.get", return_value=itunes_resp):
        out = sync.enrich_metadata({"artist": "Muse", "title": "Starlight"})

    assert out["title"] == "Starlight"
    assert out["album"] == "Black Holes and Revelations"
    assert out["cover_url"] == "https://example.com/1000x1000.jpg"


def test_download_song_falls_back_to_jiosaavn_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    saavn = {
        "encrypted_media_url": "encrypted",
        "song": "Starlight",
        "primary_artists": "Muse",
        "album": "Black Holes and Revelations",
        "image": "https://c.saavncdn.com/cover-150x150.jpg",
    }

    def fake_run(cmd, **kwargs):
        if _is_ffmpeg_probe(cmd):
            return MagicMock(returncode=1, stderr="")
        Path(cmd[-1]).write_bytes(b"ID3")
        return MagicMock(returncode=0)

    track = {"artist": "Muse", "title": "Starlight"}
    with patch("sync.search_jiosaavn", return_value=saavn), \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync.subprocess.run", side_effect=fake_run):
        out = sync.download_song(track)

    assert out == tmp_path / "Library" / "Muse" / "Starlight.mp3"
    assert track["cover_url"] == "https://c.saavncdn.com/cover-500x500.jpg"
    assert track["album"] == "Black Holes and Revelations"


def test_embed_metadata_keeps_existing_art_when_no_cover_url(tmp_path):
    mp3 = tmp_path / "song.mp3"
    _make_media(mp3)
    tags = ID3(mp3)
    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=b"existing-art"))
    tags.save()

    sync.embed_metadata(mp3, {"title": "Song", "artist": "Artist"}, embed_lyrics=False)

    assert ID3(mp3).getall("APIC")


def test_attach_ytdlp_thumbnail_uses_local_file(tmp_path):
    thumb = tmp_path / "Starlight.jpg"
    thumb.write_bytes(b"jpeg")
    track = {"artist": "Muse", "title": "Starlight"}

    sync._attach_ytdlp_thumbnail(track, tmp_path, "Starlight")

    assert track["cover_url"] == str(thumb)


def test_attach_ytdlp_thumbnail_removes_file_when_cover_exists(tmp_path):
    thumb = tmp_path / "Starlight.jpg"
    thumb.write_bytes(b"jpeg")
    track = {"artist": "Muse", "title": "Starlight", "cover_url": "https://example.com/c.jpg"}

    sync._attach_ytdlp_thumbnail(track, tmp_path, "Starlight")

    assert track["cover_url"] == "https://example.com/c.jpg"
    assert not thumb.exists()


def test_read_cover_reads_and_removes_local_thumbnail(tmp_path):
    thumb = tmp_path / "cover.jpg"
    thumb.write_bytes(b"jpeg-bytes")

    assert sync._read_cover(str(thumb)) == b"jpeg-bytes"
    assert not thumb.exists()


def test_download_song_accepts_ytdlp_exit_101_when_mp3_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    track = {"artist": "Muse", "title": "Starlight"}

    def fake_run(cmd, **kwargs):
        dest = sync.library_destination(track)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ID3")
        return MagicMock(returncode=101)

    with patch("sync.search_jiosaavn", return_value=None), \
         patch("sync.subprocess.run", side_effect=fake_run):
        out = sync.download_song(track)

    assert out == tmp_path / "Library" / "Muse" / "Starlight.mp3"


def test_search_jiosaavn_ignores_composer_credit_for_artist_match():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "results": [
            {
                "song": "Creep",
                "primary_artists": "Cover Band",
                "singers": "Cover Band",
                "music": "Radiohead",
                "album": "Creep",
                "duration": "236",
                "encrypted_media_url": "cover",
            },
            {
                "song": "Creep",
                "primary_artists": "Radiohead",
                "singers": "Radiohead",
                "music": "Radiohead, Albert Hammond",
                "album": "Pablo Honey",
                "duration": "238",
                "encrypted_media_url": "original",
            },
        ]
    }

    with patch("sync.requests.get", return_value=resp):
        hit = sync.search_jiosaavn(
            "Creep Radiohead", expected_artist="Radiohead", expected_title="Creep"
        )

    assert hit["encrypted_media_url"] == "original"


def test_search_jiosaavn_prefers_original_album_over_compilation():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "results": [
            {
                "song": "Wish You Were Here",
                "primary_artists": "Pink Floyd",
                "album": "8-Tracks",
                "year": "2026",
                "duration": "330",
                "encrypted_media_url": "compilation",
            },
            {
                "song": "Wish You Were Here",
                "primary_artists": "Pink Floyd",
                "album": "Wish You Were Here",
                "year": "2016",
                "duration": "330",
                "encrypted_media_url": "original",
            },
        ]
    }

    with patch("sync.requests.get", return_value=resp):
        hit = sync.search_jiosaavn(
            "Wish You Were Here Pink Floyd",
            expected_artist="Pink Floyd",
            expected_title="Wish You Were Here",
        )

    assert hit["encrypted_media_url"] == "original"


def test_enrich_metadata_uses_jiosaavn_as_primary():
    saavn_resp = MagicMock(status_code=200)
    saavn_resp.json.return_value = {
        "results": [{
            "song": "Yonaguni",
            "primary_artists": "Bad Bunny",
            "album": "Yonaguni",
            "year": "2021",
            "duration": "206",
            "image": "https://c.saavncdn.com/x-150x150.jpg",
            "encrypted_media_url": "enc",
        }]
    }
    lastfm_resp = MagicMock(status_code=200)
    lastfm_resp.json.return_value = {
        "track": {
            "album": {"title": "Yonaguni - Single", "image": []},
            "duration": "205000",
            "toptags": {"tag": [{"name": "reggaeton"}]},
        }
    }

    with patch("sync.fetch_spotify_metadata", return_value={}), \
         patch("sync.requests.get", side_effect=[saavn_resp, lastfm_resp]) as mock_get:
        out = sync.enrich_metadata({"artist": "Bad Bunny", "title": "Yonaguni"})

    assert out["album"] == "Yonaguni"
    assert out["year"] == "2021"
    assert out["duration"] == 206.0
    assert out["cover_url"].endswith("500x500.jpg")
    assert out["genre"] == "reggaeton"
    assert out["_saavn"]["encrypted_media_url"] == "enc"
    # JioSaavn + Last.fm only; iTunes was never consulted.
    assert mock_get.call_count == 2


def test_enrich_metadata_falls_back_to_itunes_and_lastfm():
    empty = MagicMock(status_code=200)
    empty.json.return_value = {"results": []}
    lastfm = MagicMock(status_code=200)
    lastfm.json.return_value = {
        "track": {
            "album": {"title": "Pablo Honey", "image": [{"#text": "https://lastfm/300.png"}]},
            "duration": "250000",
            "toptags": {"tag": [{"name": "rock"}]},
        }
    }

    def route(url, *args, **kwargs):
        return lastfm if "audioscrobbler" in url else empty

    with patch("sync.fetch_spotify_metadata", return_value={}), \
         patch("sync.requests.get", side_effect=route):
        out = sync.enrich_metadata({"artist": "Radiohead", "title": "Creep"})

    assert out["album"] == "Pablo Honey"
    assert out["duration"] == 250.0
    assert out["genre"] == "rock"
    assert out["cover_url_fallback"] == "https://lastfm/300.png"
    assert "cover_url" not in out


def test_download_song_reuses_enriched_jiosaavn_match(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    saavn = {
        "encrypted_media_url": "enc",
        "song": "Yonaguni",
        "primary_artists": "Bad Bunny",
        "album": "Yonaguni",
    }

    def fake_run(cmd, **kwargs):
        if _is_ffmpeg_probe(cmd):
            return MagicMock(returncode=1, stderr="")
        Path(cmd[-1]).write_bytes(b"ID3")
        return MagicMock(returncode=0)

    track = {"artist": "Bad Bunny", "title": "Yonaguni", "_saavn": saavn}
    with patch("sync.search_jiosaavn") as mock_search, \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync.subprocess.run", side_effect=fake_run):
        out = sync.download_song(track)

    assert out == tmp_path / "Library" / "Bad Bunny" / "Yonaguni.mp3"
    mock_search.assert_not_called()


def test_embed_metadata_uses_lastfm_cover_fallback(tmp_path):
    mp3 = tmp_path / "song.mp3"
    _make_media(mp3)

    with patch("sync._read_cover", return_value=b"image-bytes") as mock_cover:
        sync.embed_metadata(
            mp3,
            {"title": "Song", "artist": "Artist", "cover_url_fallback": "https://lastfm/300.png"},
            embed_lyrics=False,
        )

    mock_cover.assert_called_once_with("https://lastfm/300.png")
    assert ID3(mp3).getall("APIC")


def test_track_key_prefers_spotify_id():
    assert sync.track_key({"title": "X", "artist": "Y", "_spotify_id": "abc"}) == "spotify:abc"
    plain = sync.track_key({"title": "X", "artist": "Y", "duration": 200})
    assert plain.startswith("text:y|x|")


def test_embed_metadata_writes_brainzpod_key(tmp_path):
    mp3 = tmp_path / "song.mp3"
    _make_media(mp3)
    track = {"title": "Song", "artist": "Artist", "duration": 200, "_spotify_id": "spot123"}
    sync.embed_metadata(mp3, track, embed_lyrics=False)

    tags = ID3(mp3)
    keys = [f.text[0] for f in tags.getall("TXXX") if f.desc == "BRAINZPOD_KEY"]
    assert keys == ["spotify:spot123"]


def test_register_track_and_add_to_playlist(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    path = tmp_path / "Library" / "Muse" / "Starlight.mp3"
    path.parent.mkdir(parents=True)
    _make_media(path)
    track = {"title": "Starlight", "artist": "Muse", "duration": 240}

    key = sync.register_track(track, path)
    sync.add_to_playlist("Mix", key)
    sync.add_to_playlist("Mix", key)

    manifest = sync.load_library()
    assert manifest["tracks"][key]["path"] == "Library\\Muse\\Starlight.mp3" or manifest["tracks"][key]["path"] == "Library/Muse/Starlight.mp3"
    assert sync.load_playlists()["Mix"] == [key]


def test_migrate_library_dedupes_and_builds_playlists(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    track = {"title": "Starlight", "artist": "Muse", "duration": 240}

    for playlist in ("Mix", "Weekly"):
        folder = tmp_path / playlist
        folder.mkdir(parents=True)
        mp3 = folder / "Starlight.mp3"
        _make_media(mp3)
        sync.embed_metadata(mp3, track, embed_lyrics=False)

    sync.migrate_library()

    library_files = list((tmp_path / "Library").rglob("*.mp3"))
    assert len(library_files) == 1
    assert not (tmp_path / "Mix" / "Starlight.mp3").exists()
    assert not (tmp_path / "Weekly" / "Starlight.mp3").exists()
    key = sync.track_key(track)
    playlists = sync.load_playlists()
    assert playlists["Mix"] == [key]
    assert playlists["Weekly"] == [key]


def test_download_song_reuses_track_across_playlists(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    saavn = {
        "encrypted_media_url": "enc",
        "song": "Starlight",
        "primary_artists": "Muse",
        "album": "Black Holes and Revelations",
    }

    def fake_run(cmd, **kwargs):
        if _is_ffmpeg_probe(cmd):
            return MagicMock(returncode=1, stderr="")
        Path(cmd[-1]).write_bytes(b"ID3")
        return MagicMock(returncode=0)

    with patch("sync.search_jiosaavn", return_value=saavn) as mock_search, \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync.subprocess.run", side_effect=fake_run):
        first = sync.download_song({"artist": "Muse", "title": "Starlight"}, playlist="Mix")
        second = sync.download_song({"artist": "Muse", "title": "Starlight"}, playlist="Weekly")

    assert first == second
    assert mock_search.call_count == 1
    key = sync.track_key({"artist": "Muse", "title": "Starlight", "duration": 0})
    playlists = sync.load_playlists()
    assert key in playlists["Mix"]
    assert key in playlists["Weekly"]


def test_register_track_collapses_text_twin_when_spotify_key_arrives(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    path = tmp_path / "Library" / "Muse" / "Starlight.mp3"
    path.parent.mkdir(parents=True)
    _make_media(path)

    text_track = {"title": "Starlight", "artist": "Muse", "duration": 240}
    text_key = sync.register_track(text_track, path)
    sync.add_to_playlist("Mix", text_key)

    spotify_track = {"title": "Starlight", "artist": "Muse", "duration": 240, "_spotify_id": "abc"}
    spotify_key = sync.register_track(spotify_track, path)

    manifest = sync.load_library()
    assert text_key not in manifest["tracks"]
    assert spotify_key in manifest["tracks"]
    assert sync.load_playlists()["Mix"] == [spotify_key]


def test_fetch_spotify_metadata_picks_popular_and_rejects_alternates():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "tracks": {
            "items": [
                {
                    "name": "Yonaguni (Instrumental)",
                    "artists": [{"name": "Bad Bunny"}],
                    "album": {"name": "Yonaguni", "images": [{"url": "https://x/instr.jpg"}]},
                    "popularity": 99,
                    "duration_ms": 200000,
                },
                {
                    "name": "Yonaguni",
                    "artists": [{"name": "Bad Bunny"}],
                    "album": {
                        "name": "Yonaguni",
                        "release_date": "2021-06-04",
                        "images": [{"url": "https://i.scdn.co/640"}],
                        "total_tracks": 1,
                    },
                    "popularity": 90,
                    "duration_ms": 205000,
                    "track_number": 1,
                    "disc_number": 1,
                },
            ]
        }
    }

    with patch("sync._spotify_access_token", return_value="tok"), \
         patch("sync.requests.get", return_value=resp):
        out = sync.fetch_spotify_metadata("Bad Bunny", "Yonaguni")

    assert out["album"] == "Yonaguni"
    assert out["year"] == "2021"
    assert out["duration"] == 205.0
    assert out["cover_url"] == "https://i.scdn.co/640"
    assert out["track_number"] == 1


def test_fetch_spotify_metadata_without_keys_returns_empty():
    with patch("sync.SPOTIFY_CLIENT_ID", ""), \
         patch("sync.SPOTIFY_CLIENT_SECRET", ""):
        assert sync.fetch_spotify_metadata("Bad Bunny", "Yonaguni") == {}


def test_enrich_metadata_prefers_spotify_over_jiosaavn():
    spotify = {
        "title": "Yonaguni",
        "artist": "Bad Bunny",
        "album": "Yonaguni",
        "year": "2021",
        "duration": 205.0,
        "cover_url": "https://i.scdn.co/640",
        "track_number": 1,
        "track_count": 1,
        "disc_number": 1,
    }
    saavn = {
        "encrypted_media_url": "enc",
        "song": "Yonaguni",
        "primary_artists": "Bad Bunny",
        "album": "Yonaguni",
        "image": "https://c.saavncdn.com/x-150x150.jpg",
    }

    with patch("sync.fetch_spotify_metadata", return_value=spotify), \
         patch("sync._jiosaavn_metadata", return_value=saavn), \
         patch("sync.fetch_lastfm_track_info", return_value={}):
        out = sync.enrich_metadata({"artist": "Bad Bunny", "title": "Yonaguni"})

    assert out["album"] == "Yonaguni"
    assert out["cover_url"] == "https://i.scdn.co/640"
    assert out["track_number"] == 1
    assert out["_saavn"] == saavn


def test_fetch_spotify_album_builds_tracklist():
    search = MagicMock(status_code=200)
    search.json.return_value = {
        "albums": {
            "items": [
                {"id": "other", "name": "The New Abnormal",
                 "artists": [{"name": "MAXI MERAKI"}], "popularity": 10},
                {"id": "alb1", "name": "The New Abnormal",
                 "artists": [{"name": "The Strokes"}], "popularity": 80},
            ]
        }
    }
    album = MagicMock(status_code=200)
    album.json.return_value = {
        "name": "The New Abnormal",
        "artists": [{"name": "The Strokes"}],
        "release_date": "2020-04-10",
        "images": [{"url": "https://i.scdn.co/640"}],
        "tracks": {
            "items": [
                {"id": "t1", "name": "The Adults Are Talking",
                 "artists": [{"name": "The Strokes"}],
                 "track_number": 1, "disc_number": 1, "duration_ms": 309000},
                {"id": "t2", "name": "Selfless",
                 "artists": [{"name": "The Strokes"}],
                 "track_number": 2, "disc_number": 1, "duration_ms": 222000},
            ]
        },
    }

    with patch("sync._spotify_access_token", return_value="tok"), \
         patch("sync.requests.get", side_effect=[search, album]):
        out = sync.fetch_spotify_album("The New Abnormal The Strokes")

    assert out["artist"] == "The Strokes"
    assert out["name"] == "The New Abnormal"
    assert len(out["tracks"]) == 2
    assert out["tracks"][0]["track_number"] == 1
    assert out["tracks"][0]["cover_url"] == "https://i.scdn.co/640"
    assert out["tracks"][0]["_spotify_id"] == "t1"


def test_download_album_prefers_spotify():
    album = {
        "name": "The New Abnormal",
        "artist": "The Strokes",
        "tracks": [{
            "title": "The Adults Are Talking",
            "artist": "The Strokes",
            "album": "The New Abnormal",
            "album_artist": "The Strokes",
            "year": "2020",
            "cover_url": "https://i.scdn.co/640",
            "duration": 309.0,
            "track_number": 1,
            "track_count": 9,
            "disc_number": 1,
            "disc_count": 1,
            "_spotify_id": "t1",
        }],
    }

    with patch("sync.fetch_spotify_album", return_value=album), \
         patch("sync.download_song", return_value=None) as download, \
         patch("sync.requests.get") as requests_get:
        sync.download_album("The New Abnormal The Strokes", embed_lyrics=False)

    download.assert_called_once()
    requests_get.assert_not_called()


def test_search_jiosaavn_matches_translated_artist_by_duration():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "results": [
            {
                "song": "忘記他",
                "primary_artists": "張學友",
                "singers": "張學友",
                "album": "我與你",
                "duration": "205",
                "encrypted_media_url": "wrong-artist",
            },
            {
                "song": "忘記他",
                "primary_artists": "關淑怡",
                "singers": "關淑怡",
                "album": "Shirley Kwan 不撓不屈 全紀錄",
                "duration": "200",
                "encrypted_media_url": "right-artist",
            },
        ]
    }

    with patch("sync.requests.get", return_value=resp):
        hit = sync.search_jiosaavn(
            "忘記他 Shirley Kwan",
            expected_artist="Shirley Kwan",
            expected_title="忘記他",
            expected_duration=200.8,
        )

    assert hit["encrypted_media_url"] == "right-artist"


def test_duration_validation_rejects_truncated_downloads():
    assert not sync._duration_ok(59.2, 135.0)
    assert sync._duration_ok(146.5, 135.0)
    assert sync._duration_ok(135.0, 135.0)
    assert sync._duration_ok(0, 135.0)
    assert sync._duration_ok(59.2, 0)


def test_download_song_rejects_short_jiosaavn_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    saavn = {
        "encrypted_media_url": "enc",
        "song": "Базовый минимум",
        "primary_artists": "SABI, MIA BOYKA",
        "album": "Базовый минимум",
    }
    track = {"artist": "SABI, MIA BOYKA", "title": "Базовый минимум", "duration": 135.0}
    dest = sync.library_destination(track)
    calls = []

    def fake_run(cmd, **kwargs):
        if _is_ffmpeg_probe(cmd):
            return MagicMock(returncode=1, stderr="")
        calls.append(cmd)
        if cmd[0] == "ffmpeg":
            target = Path(cmd[-1])
            target.parent.mkdir(parents=True, exist_ok=True)
            _make_media_seconds(target, 1)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            _make_media_seconds(dest, 135)
        return MagicMock(returncode=0)

    with patch("sync.search_jiosaavn", return_value=saavn), \
         patch("sync.get_dec_url", return_value="https://example.com/a.mp4"), \
         patch("sync.subprocess.run", side_effect=fake_run):
        out = sync.download_song(track)

    assert out == dest
    assert len(calls) == 2
    assert sync._audio_duration(dest) > 100


def test_delivered_history_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    manifest = sync.load_library()
    sync.mark_delivered(manifest, "spotify:abc", {
        "title": "Starlight",
        "artist": "Muse",
        "duration": 240,
        "itunes_persistent_id": "42",
    })
    sync.save_library(manifest)

    assert sync.is_delivered({"title": "Starlight", "artist": "Muse"})
    assert sync.is_delivered({"title": "Other", "artist": "Muse"}) is False


def test_delivered_track_is_skipped_on_playlist_regeneration(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    manifest = sync.load_library()
    sync.mark_delivered(manifest, "spotify:abc", {
        "title": "Starlight",
        "artist": "Muse",
        "duration": 240,
    })
    sync.save_library(manifest)

    monkeypatch.setattr(
        "sys.argv",
        ["sync.py", "--recommendations", "--no-lyrics", "--no-import"],
    )
    with patch("sync.get_lastfm_recommendations", return_value=[{"artist": "Muse", "title": "Starlight"}]), \
         patch("sync.enrich_metadata") as enrich, \
         patch("sync.download_song") as download:
        sync.main()

    enrich.assert_not_called()
    download.assert_not_called()
    assert sync.load_playlists()["Recommendations"] == []


def test_existing_local_track_stays_in_regenerated_playlist(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MUSIC_DIR", tmp_path)
    path = tmp_path / "Library" / "Muse" / "Starlight.mp3"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"audio")
    key = "spotify:abc"
    manifest = sync.load_library()
    manifest["tracks"][key] = {
        "path": str(path.relative_to(tmp_path)),
        "title": "Starlight",
        "artist": "Muse",
        "album": "Black Holes",
        "duration": 240.0,
        "itunes_persistent_id": "42",
    }
    sync.mark_delivered(manifest, key, manifest["tracks"][key])
    sync.save_library(manifest)

    monkeypatch.setattr(
        "sys.argv",
        ["sync.py", "--recommendations", "--no-lyrics", "--no-import"],
    )
    with patch("sync.get_lastfm_recommendations", return_value=[{"artist": "Muse", "title": "Starlight"}]), \
         patch("sync.enrich_metadata") as enrich, \
         patch("sync.download_song") as download:
        sync.main()

    enrich.assert_not_called()
    download.assert_not_called()
    assert sync.load_playlists()["Recommendations"] == [key]


def test_is_on_ipod_matches_device_track(monkeypatch):
    tracks = [{"title": "Starlight", "artist": "Muse", "duration": 240}]
    monkeypatch.setattr(sync, "SKIP_IPOD_TRACKS", True)
    monkeypatch.setattr(sync, "_ipod_track_index", lambda: tracks)

    assert sync.is_on_ipod({"title": "Starlight", "artist": "Muse"})
    assert sync.is_on_ipod({"title": "Other", "artist": "Muse"}) is False


def test_clean_youtube_playlist_metadata():
    assert sync._clean_yt_uploader("S.Kiyotaka & Omega Tribe - Topic") == "S.Kiyotaka & Omega Tribe"
    assert sync._clean_yt_uploader("中島みゆき公式チャンネル") == "中島みゆき"
    assert sync._clean_yt_uploader("槇原敬之 Official Channel") == "槇原敬之"
    assert sync._clean_yt_title("地上の星 / 中島みゆき [公式]", "中島みゆき") == "地上の星"
    assert sync._clean_yt_title("Mou Koinante Shinai", "槇原敬之") == "Mou Koinante Shinai"


def test_has_non_latin_skips_shazam_verification(monkeypatch):
    assert sync._has_non_latin("槇原敬之")
    assert sync._has_non_latin("地上の星")
    assert not sync._has_non_latin("Radiohead")
    monkeypatch.setattr(sync, "VERIFY_DOWNLOADS", True)
    assert sync._verify_audio_identity("missing.mp3", "地上の星", "中島みゆき") is None
