import re
import json
import html
import time
import shutil
import base64
import unicodedata
import requests
import subprocess
from pathlib import Path
from urllib.parse import quote_plus, unquote_plus, urlparse
import sys
sys.stdout.reconfigure(encoding="utf-8")
import argparse
import itertools
from rich.console import Console
from rich.prompt import Prompt
from rich.panel import Panel
from rich.theme import Theme
from rich.table import Table

console = Console(theme=Theme({
    "info": "cyan",
    "warning": "yellow",
    "danger": "bold red",
    "success": "bold green"
}))

from mutagen.id3 import TPE2
from mutagen.id3 import (
    ID3,
    TIT2,
    TPE1,
    TALB,
    TCON,
    TYER,
    APIC,
)
from mutagen.mp4 import MP4, MP4Cover
import base64
from pyDes import des, ECB, PAD_PKCS5


with open("config.json") as f:
    CONFIG = json.load(f)

LB_USER = CONFIG.get("listenbrainz_user", "")
LASTFM_API_KEY = CONFIG.get("lastfm_api_key", "")
LASTFM_USER = CONFIG.get("lastfm_user", "")
MUSIC_DIR = Path(CONFIG["music_dir"])
BAD_WORDS = [x.lower() for x in CONFIG["bad_words"]]
DEFAULT_LIMIT = int(CONFIG.get("playlist_limit", 20))

HEADERS = {
    "User-Agent": "BrainzPod/1.0",
    "Accept": "application/json",
}


def sanitize(name):
    return re.sub(r'[\\/*?:"<>|]', "", name)


def get_playlists():
    url = f"https://api.listenbrainz.org/1/user/{LB_USER}/playlists/createdfor"

    r = requests.get(url, headers=HEADERS, timeout=20)

    if r.status_code != 200:
        print("Failed to fetch playlists")
        return []

    data = r.json()

    playlists = []

    for item in data["playlists"]:

        playlist = item["playlist"]

        title = playlist["title"]

        identifier = playlist["identifier"]

        playlists.append({
            "title": title,
            "id": identifier.split("/")[-1]
        })

    return playlists


def get_tracks(playlist_id):
    url = f"https://api.listenbrainz.org/1/playlist/{playlist_id}"

    r = requests.get(url, headers=HEADERS, timeout=20)

    if r.status_code != 200:
        print(f"Failed to fetch tracks for {playlist_id}")
        return []

    data = r.json()

    tracks = []

    playlist = data.get("playlist", {})

    for t in playlist.get("track", []):

        artist = t.get("creator", "").strip()
        title = t.get("title", "").strip()

        if not artist or not title:
            continue

        tracks.append({
            "artist": artist,
            "title": title
        })

    return tracks

def _check_lastfm_user():
    if not LASTFM_USER or LASTFM_USER == "YOUR_LASTFM_USERNAME":
        console.print("[danger]Last.fm username not configured.[/danger]")
        console.print("Set 'lastfm_user' in config.json.")
        return False
    return True


def fetch_lastfm_station(station_url, limit=20, label=None):
    """Fetch tracks from a public Last.fm player station JSON URL (no API key required)."""
    if label:
        console.print(f"  [info]Fetching {label} from Last.fm station JSON:[/info] {station_url}")

    tracks = []
    seen = set()
    target = limit or 25
    max_rounds = min(8, max(2, (target // 15) + 2))

    for round_idx in range(max_rounds):
        if len(tracks) >= target:
            break

        try:
            r = requests.get(station_url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                if round_idx == 0:
                    console.print(f"[danger]Last.fm station request failed: HTTP {r.status_code}[/danger]")
                break

            ct = r.headers.get("content-type", "")
            if "json" not in ct.lower():
                if round_idx == 0:
                    console.print("[danger]Last.fm returned a non-JSON response for this station URL.[/danger]")
                break

            data = r.json()
        except Exception as e:
            if round_idx == 0:
                console.print(f"[danger]Last.fm station fetch failed:[/danger] {e}")
            break

        playlist = data.get("playlist", [])
        if not playlist:
            break

        added_this_round = 0
        for t in playlist:
            title = (t.get("name") or t.get("_name") or "").strip()
            artists = t.get("artists") or []
            artist = ""
            if isinstance(artists, list) and artists:
                first = artists[0]
                if isinstance(first, dict):
                    artist = (first.get("name") or first.get("_name") or "").strip()
                elif isinstance(first, str):
                    artist = first.strip()

            if not artist or not title:
                continue

            key = (artist.lower(), title.lower())
            if key in seen:
                continue
            seen.add(key)

            entry = {"artist": artist, "title": title}
            dur = t.get("duration")
            if isinstance(dur, (int, float)) and dur > 0:
                entry["duration"] = float(dur)

            for link in (t.get("playlinks") or t.get("_playlinks") or []):
                if isinstance(link, dict) and link.get("affiliate") == "youtube" and link.get("url"):
                    entry["youtube_url"] = link["url"]
                    break

            tracks.append(entry)
            added_this_round += 1

            if len(tracks) >= target:
                break

        if added_this_round == 0:
            break

        if len(tracks) < target:
            time.sleep(0.4)

    return tracks[:target] if limit else tracks


def _fetch_lastfm_user_station(station, limit=20, label=None):
    if not _check_lastfm_user():
        return []
    user_enc = quote_plus(LASTFM_USER.strip())
    url = f"https://www.last.fm/player/station/user/{user_enc}/{station}"
    return fetch_lastfm_station(url, limit=limit, label=label)


def get_lastfm_recommendations(limit=20):
    """Fetch personalized recommended tracks from Last.fm's public station JSON."""
    return _fetch_lastfm_user_station("recommended", limit=limit, label="Recommendations")


def get_lastfm_mix(limit=20):
    """Fetch Last.fm Mix (Weekly Jams: favorites + recommendations) from public station JSON."""
    return _fetch_lastfm_user_station("mix", limit=limit, label="Mix (Weekly Jams)")


def get_lastfm_neighbours(limit=20):
    """Fetch Last.fm Neighbours taste-match tracks from public station JSON."""
    return _fetch_lastfm_user_station("neighbours", limit=limit, label="Neighbours")


def get_lastfm_library(limit=20):
    """Fetch personal library rotation from Last.fm's public station JSON."""
    return _fetch_lastfm_user_station("library", limit=limit, label="Library Rotation")


def get_lastfm_obsessions(limit=20):
    """Fetch the user's Last.fm Obsessions from public station JSON."""
    return _fetch_lastfm_user_station("obsessions", limit=limit, label="Obsessions")


def get_lastfm_artist_radio(artist, limit=20):
    """Fetch an Artist Radio station from Last.fm's public station JSON."""
    if not artist or not artist.strip():
        return []
    artist_enc = quote_plus(artist.strip())
    url = f"https://www.last.fm/player/station/music/{artist_enc}"
    return fetch_lastfm_station(url, limit=limit, label=f"Artist Radio ({artist.strip()})")


STATION_TITLES = {
    "recommended": "Recommendations",
    "recommendations": "Recommendations",
    "mix": "Mix",
    "neighbours": "Neighbours",
    "library": "Library",
    "obsessions": "Obsessions",
    "weekly": "Weekly",
}


def get_lastfm_url_tracks(url, limit=20):
    """Parse a Last.fm station, artist, or user URL into a playlist via public station JSON."""
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    parts = [p for p in path.split("/") if p]

    station_url = None
    playlist_title = "Station"

    if path.startswith("player/station/"):
        station_url = url
        tail = unquote_plus(parts[-1]) if parts else "Station"
        if len(parts) >= 4 and parts[2] == "user":
            playlist_title = STATION_TITLES.get(tail.lower(), tail.title())
        elif len(parts) >= 4 and parts[2] == "music":
            playlist_title = f"Artist Radio - {tail}"
        else:
            playlist_title = tail
    elif len(parts) >= 2 and parts[0] == "music":
        artist_part = parts[1]
        station_url = f"https://www.last.fm/player/station/music/{artist_part}"
        playlist_title = f"Artist Radio - {unquote_plus(artist_part)}"
    elif len(parts) >= 2 and parts[0] == "user":
        user_part = parts[1]
        known_stations = {"recommended", "mix", "library", "neighbours", "obsessions"}
        station_part = parts[2] if (len(parts) >= 3 and parts[2] in known_stations) else "mix"
        station_url = f"https://www.last.fm/player/station/user/{user_part}/{station_part}"
        playlist_title = STATION_TITLES.get(station_part, station_part.title())

    if not station_url:
        console.print("[danger]Unsupported Last.fm URL.[/danger] Use a station URL like https://www.last.fm/player/station/user/<user>/recommended or an artist URL.")
        return playlist_title, []

    tracks = fetch_lastfm_station(station_url, limit=limit, label=playlist_title)
    return playlist_title, tracks


def get_lastfm_weekly_tracks(limit=20):
    """Fetch weekly top tracks (uses Last.fm Pro API if active, else ListenBrainz weekly stats)."""
    if LASTFM_API_KEY and LASTFM_API_KEY != "YOUR_LASTFM_API_KEY" and LASTFM_USER:
        try:
            r = requests.get("http://ws.audioscrobbler.com/2.0/", params={
                "method": "user.getweeklytrackchart",
                "user": LASTFM_USER,
                "api_key": LASTFM_API_KEY,
                "format": "json",
            }, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                data = r.json()
                if "error" not in data:
                    chart = data.get("weeklytrackchart", {}).get("track", [])
                    if isinstance(chart, dict):
                        chart = [chart]
                    tracks = []
                    for t in chart:
                        artist = t["artist"].get("#text", "") if isinstance(t.get("artist"), dict) else (t.get("artist") or "")
                        title = t.get("name", "")
                        if artist and title:
                            tracks.append({"artist": artist, "title": title})
                        if limit and len(tracks) >= limit:
                            break
                    if tracks:
                        return tracks
            elif r.status_code == 403:
                console.print("  [warning]Last.fm's weekly chart API now requires Last.fm Pro.[/warning]")
        except Exception:
            pass

    if LB_USER and LB_USER != "YOUR_LISTENBRAINZ_USERNAME":
        console.print(f"  [info]Fetching weekly top tracks from ListenBrainz for:[/info] {LB_USER}")
        try:
            r = requests.get(
                f"https://api.listenbrainz.org/1/stats/user/{quote_plus(LB_USER)}/recordings",
                params={"range": "week", "count": limit or 25},
                headers=HEADERS,
                timeout=20
            )
            if r.status_code == 200:
                recordings = r.json().get("payload", {}).get("recordings", [])
                tracks = [
                    {"artist": rec.get("artist_name", "").strip(), "title": rec.get("track_name", "").strip()}
                    for rec in recordings
                    if rec.get("artist_name") and rec.get("track_name")
                ]
                if tracks:
                    return tracks[:limit] if limit else tracks
        except Exception as e:
            console.print(f"[danger]ListenBrainz weekly stats fetch failed:[/danger] {e}")

    console.print("[warning]Weekly Chart is not exposed via Last.fm's free JSON endpoints.[/warning]")
    console.print("Use [bold cyan]Mix (Weekly Jams)[/bold cyan] or [bold cyan]Library Rotation[/bold cyan], or configure 'listenbrainz_user' in config.json.")
    return []


def get_youtube_tracks(url):
    console.print(f"  [info]Parsing YouTube Playlist:[/info] {url}")
    cmd = [sys.executable, "-m", "yt_dlp", "--flat-playlist", "--dump-json", url]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore")
    
    if result.returncode != 0:
        console.print("[danger]Failed to fetch YouTube playlist[/danger]")
        return "", []
        
    lines = [line for line in result.stdout.split('\n') if line.strip()]
    tracks = []
    playlist_title = "YouTube Playlist"
    
    for line in lines:
        try:
            data = json.loads(line)
            if not tracks and "playlist_title" in data:
                playlist_title = data["playlist_title"]
            
            title = data.get("title", "").strip()
            artist = data.get("uploader", "").strip()
            if title and title != "[Private video]" and title != "[Deleted video]":
                tracks.append({"title": title, "artist": artist})
        except:
            pass
            
    return playlist_title, tracks

def get_apple_music_tracks(url):
    console.print(f"  [info]Parsing Apple Music Playlist:[/info] {url}")
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=20)
    r.encoding = 'utf-8'
    playlist_title = "Apple Music Playlist"
    tracks = []
    
    title_match = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    if title_match:
        t = html.unescape(title_match.group(1).strip())
        t = t.split(" by ")[0]
        playlist_title = t.replace("\u200e", "").strip()
        
    match = re.search(r'<script type="application/json" id="serialized-server-data">(.*?)</script>', r.text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(1))
            
            def extract_songs(obj):
                if isinstance(obj, dict):
                    # Check if it's a song
                    if "artistName" in obj and "playAction" in obj:
                        title = obj.get("title") or obj.get("trackName")
                        artist = obj.get("artistName")
                        if title and artist:
                            tracks.append({"title": html.unescape(title), "artist": html.unescape(artist)})
                    for v in obj.values():
                        extract_songs(v)
                elif isinstance(obj, list):
                    for i in obj:
                        extract_songs(i)
                        
            extract_songs(data)
            
            # Deduplicate while preserving order
            seen = set()
            dedup = []
            for t in tracks:
                k = (t["title"], t["artist"])
                if k not in seen:
                    dedup.append(t)
                    seen.add(k)
            tracks = dedup
        except Exception as e:
            console.print(f"[danger]Apple Music JSON Parse Error:[/danger] {e}")
            
    return playlist_title, tracks

def get_spotify_tracks(url):
    console.print(f"  [info]Parsing Spotify Playlist:[/info] {url}")
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=20)
    r.encoding = 'utf-8'
    playlist_title = "Spotify Playlist"
    tracks = []
    
    title_match = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    if title_match:
        playlist_title = html.unescape(title_match.group(1).strip())
        
    rows = r.text.split('data-testid="track-row"')
    for row in rows[1:]:
        # Track title is inside the link to the track itself:
        # href="/track/..." ... ><span ...>TRACK NAME</span>
        t_match = re.search(r'href="/track/[^"]+".*?<span[^>]*>([^<]+)</span>', row)
        a_match = re.search(r'href="/artist/[^"]+">([^<]+)</a>', row)
        if t_match and a_match:
            tracks.append({
                "title": html.unescape(t_match.group(1)),
                "artist": html.unescape(a_match.group(1))
            })
            
    return playlist_title, tracks

def get_jiosaavn_tracks(url):
    console.print(f"  [info]Parsing JioSaavn Playlist:[/info] {url}")
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=20)
    r.encoding = 'utf-8'
    playlist_title = "JioSaavn Playlist"
    tracks = []
    
    title_match = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    if title_match:
        t = html.unescape(title_match.group(1).strip())
        t = t.split(" | ")[0]
        playlist_title = t.strip()
        
    # Search for INITIAL_DATA
    match = re.search(r'window\.__INITIAL_DATA__\s*=\s*(.*?});', r.text, re.DOTALL)
    if not match:
        match = re.search(r'window\.__INITIAL_DATA__\s*=\s*(\{.*?\})\n', r.text)
        
    if match:
        try:
            json_str = match.group(1).strip()
            if json_str.endswith('});'):
                json_str = json_str[:-2]
            data = json.loads(json_str)
            playlist = data.get('playlist', {}).get('playlist', {})
            if "title" in playlist:
                 playlist_title = playlist["title"]
            for t in playlist.get('list', []):
                tracks.append({
                    "title": html.unescape(t.get('title', '')),
                    "artist": html.unescape(t.get('subtitle', ''))
                })
        except (json.JSONDecodeError, KeyError, TypeError):
            pass

    # HTML Parsing fallback
    if not tracks:
        articles = re.findall(r'<article class="o-snippet o-snippet--draggable".*?</article>', r.text, re.DOTALL)
        for art in articles:
            t_match = re.search(r'href="/song/[^"]+">([^<]+)</a>', art)
            if not t_match:
                continue
            title = html.unescape(t_match.group(1).strip())
            
            a_matches = re.findall(r'href="/artist/[^"]+">\s*(?:<!--.*?-->)?\s*([^<]+)</a>', art)
            artist = html.unescape(", ".join([a.strip() for a in a_matches]))
            tracks.append({"title": title, "artist": artist})
            
    return playlist_title, tracks


def enrich_metadata(track):
    query = f"{track['title']} {track['artist']}".strip()

    url = "https://itunes.apple.com/search"

    params = {
        "term": query,
        "entity": "song",
        "limit": 5
    }

    try:
        r = requests.get(url, params=params, timeout=20)
        data = r.json()

        results = data.get("results", [])
        if results:
            item = None
            expected_artist = track.get("artist", "").strip()
            expected_title = track.get("title", "").strip()

            if expected_artist:
                for cand in results:
                    if (
                        artists_match(expected_artist, cand.get("artistName", ""))
                        and titles_match(expected_title, cand.get("trackName", ""))
                    ):
                        item = cand
                        break
            else:
                item = results[0]

            if item:
                track["title"] = item.get("trackName", track.get("title"))
                track["artist"] = item.get("artistName", track.get("artist"))
                track["album"] = item.get("collectionName")
                track["genre"] = item.get("primaryGenreName")
                track["year"] = item.get("releaseDate", "")[:4]
                itunes_dur = (item.get("trackTimeMillis") or 0) / 1000.0
                if itunes_dur > 0:
                    track["duration"] = itunes_dur

                art = item.get("artworkUrl100")
                if art:
                    track["cover_url"] = art.replace(
                        "100x100",
                        "1000x1000"
                    )

    except Exception as e:
        print("Metadata fetch failed:", e)

    return track


def is_bad_result(text):
    text = text.lower()

    for word in BAD_WORDS:
        if word in text:
            return True

    return False


def clean_str(s):
    if not s:
        return ""
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return " ".join(s.split())


def artists_match(expected_artist, candidate_artists):
    if not expected_artist:
        return True
    exp = clean_str(expected_artist)
    cand = clean_str(candidate_artists)
    if not exp or not cand:
        return True
    if exp in cand or cand in exp:
        return True
    exp_parts = [p.strip() for p in re.split(r",|&|\bfeat\b|\bft\b|\band\b|/", exp) if p.strip()]
    cand_parts = [p.strip() for p in re.split(r",|&|\bfeat\b|\bft\b|\band\b|/", cand) if p.strip()]
    for ep in exp_parts:
        for cp in cand_parts:
            if ep and cp and (ep in cp or cp in ep):
                return True
    exp_tokens = set(t for t in exp.split() if t not in ("the", "a", "an", "and", "or", "feat", "ft"))
    cand_tokens = set(t for t in cand.split() if t not in ("the", "a", "an", "and", "or", "feat", "ft"))
    return bool(exp_tokens and cand_tokens and (exp_tokens & cand_tokens))


def titles_match(expected_title, candidate_title):
    if not expected_title or not candidate_title:
        return True
    exp = clean_str(expected_title)
    cand = clean_str(candidate_title)
    if exp in cand or cand in exp:
        return True
    exp_c = clean_str(re.sub(r"\(.*?\)|\[.*?\]", "", expected_title))
    cand_c = clean_str(re.sub(r"\(.*?\)|\[.*?\]", "", candidate_title))
    if exp_c and cand_c and (exp_c in cand_c or cand_c in exp_c):
        return True
    return False


def search_jiosaavn(query, expected_artist="", expected_title="", expected_duration=0):
    url = "https://www.jiosaavn.com/api.php"
    params = {
        "__call": "search.getResults",
        "q": query,
        "p": 1,
        "n": 10,
        "_format": "json",
        "_marker": 0
    }
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=20)
        if r.status_code == 200:
            data = r.json()
            results = data.get("results", [])
            candidates = []
            for item in results:
                song = html.unescape(item.get("song", ""))
                primary = html.unescape(item.get("primary_artists", ""))
                singers = html.unescape(item.get("singers", ""))
                music = html.unescape(item.get("music", "") or "")
                all_artists = f"{primary} {singers} {music}"

                if is_bad_result(song) or is_bad_result(item.get("album", "")):
                    continue
                if expected_title and not titles_match(expected_title, song):
                    continue
                if expected_artist and not artists_match(expected_artist, all_artists):
                    continue

                dur = int(item.get("duration", 0) or 0)
                dur_diff = abs(dur - expected_duration) if (expected_duration and dur) else 0
                if expected_duration and dur and dur_diff > 20:
                    continue

                score = 100 - dur_diff
                if item.get("320kbps") == "true":
                    score += 5
                candidates.append((score, item))

            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                return candidates[0][1]
    except Exception as e:
        print("JioSaavn search failed:", e)
    return None


def get_dec_url(enc_url):
    des_cipher = des(b"38346591", ECB, b"\0\0\0\0\0\0\0\0", pad=None, padmode=PAD_PKCS5)
    enc_url = base64.b64decode(enc_url.strip())
    dec_url = des_cipher.decrypt(enc_url, padmode=PAD_PKCS5).decode("utf-8")
    dec_url = dec_url.replace("_96.mp4", "_320.mp4")
    return dec_url


def download_song(track, outdir):
    artist = track.get("artist", "").strip()
    title = track.get("title", "").strip()
    expected_duration = track.get("duration", 0) or 0

    safe_name = sanitize(title)
    final_mp3 = outdir / f"{safe_name}.mp3"

    if final_mp3.exists():
        console.print(f"  [dim]Skipping existing:[/dim] {safe_name}")
        return final_mp3

    # 1. Search JioSaavn with title + artist first
    saavn_query = f"{title} {artist}".strip() if artist else title
    console.print(f"  [info]Searching JioSaavn:[/info] {saavn_query}")
    saavn_result = search_jiosaavn(
        saavn_query,
        expected_artist=artist,
        expected_title=title,
        expected_duration=expected_duration
    )

    # 2. Fallback search on JioSaavn with just title, but strictly verifying artist
    if not saavn_result and artist:
        saavn_result = search_jiosaavn(
            title,
            expected_artist=artist,
            expected_title=title,
            expected_duration=expected_duration
        )

    # If verified track found on JioSaavn
    if saavn_result and "encrypted_media_url" in saavn_result:
        matched_artist = html.unescape(saavn_result.get("primary_artists", ""))
        matched_song = html.unescape(saavn_result.get("song", ""))
        console.print(f"  [success]JioSaavn verified match:[/success] {matched_artist} - {matched_song}")

        try:
            console.print("  [info]Downloading from JioSaavn...[/info]")
            dec_url = get_dec_url(saavn_result["encrypted_media_url"])

            # Use ffmpeg to download the stream and convert directly to mp3
            cmd = [
                "ffmpeg",
                "-y",
                "-i", dec_url,
                "-vn",
                "-c:a", "libmp3lame",
                "-q:a", "0",
                str(final_mp3)
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore"
            )

            if result.returncode == 0 and final_mp3.exists():
                return final_mp3
            else:
                console.print("  [warning]JioSaavn download failed, falling back to yt-dlp[/warning]")
        except Exception as e:
            console.print(f"  [danger]JioSaavn processing failed:[/danger] {e}")
            console.print("  [warning]Falling back to yt-dlp[/warning]")
    else:
        if expected_duration > 0:
            console.print("  [warning]No matching artist/track found on JioSaavn. Falling back to yt-dlp.[/warning]")

    # 3. Fallback to yt-dlp (YouTube)
    def _run_ytdlp_audio(target):
        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            target,
            "--extract-audio",
            "--audio-format",
            "mp3",
            "--audio-quality",
            "0",
            "-f",
            "bestaudio/best",
            "--no-playlist",
            "--no-update",
            "--output",
            str(outdir / f"{safe_name}.%(ext)s"),
        ]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )

    yt_query = f"{title} {artist} official audio" if (artist and artist.lower() not in title.lower()) else f"{title} official audio"
    console.print(f"  [info]Searching YouTube:[/info] {yt_query}")

    result = _run_ytdlp_audio(f"ytsearch1:{yt_query}")
    if result.returncode == 0 and final_mp3.exists():
        return final_mp3

    if track.get("youtube_url"):
        console.print(f"  [warning]YouTube search failed, trying Last.fm playlink:[/warning] {track['youtube_url']}")
        result = _run_ytdlp_audio(track["youtube_url"])
        if result.returncode == 0 and final_mp3.exists():
            return final_mp3

    if result.returncode != 0:
        print("yt-dlp failed")
        print(result.stderr[:1000])
        return None

    print("MP3 not found after download")
    return None


def embed_metadata(file_path, track):
    file_str = str(file_path)
    if file_str.endswith(".mp4") or file_str.endswith(".m4a"):
        try:
            audio = MP4(file_path)
        except Exception:
            console.print("[danger]Could not load MP4 tags[/danger]")
            return
            
        if track.get("title"):
            audio["\xa9nam"] = track["title"]
        if track.get("artist"):
            audio["\xa9ART"] = track["artist"]
        
        album_artist = track.get("album_artist", track.get("artist"))
        if album_artist:
            audio["aART"] = album_artist
            
        if track.get("album"):
            audio["\xa9alb"] = track["album"]
        if track.get("genre"):
            audio["\xa9gen"] = track["genre"]
        if track.get("year"):
            audio["\xa9day"] = str(track["year"])
            
        if track.get("cover_url"):
            try:
                img = requests.get(track["cover_url"]).content
                covr_fmt = MP4Cover.FORMAT_PNG if track["cover_url"].endswith("png") else MP4Cover.FORMAT_JPEG
                audio["covr"] = [MP4Cover(img, covr_fmt)]
            except Exception as e:
                print("Cover art failed:", e)
                
        audio.save()
        return

    try:
        audio = ID3(file_path)
    except Exception:
        audio = ID3()

    audio.delall("TIT2")
    audio.delall("TPE1")
    audio.delall("TPE2")
    audio.delall("TALB")
    audio.delall("TCON")
    audio.delall("TYER")
    audio.delall("APIC")

    audio.add(
        TIT2(
            encoding=3,
            text=track["title"]
        )
    )

    audio.add(
        TPE1(
            encoding=3,
            text=track["artist"]
        )
    )

    audio.add(
        TPE2(
            encoding=3,
            text=track.get(
                "album_artist",
                track["artist"]
            )
        )
    )

    if track.get("album"):
        audio.add(
            TALB(
                encoding=3,
                text=track["album"]
            )
        )

    if track.get("genre"):
        audio.add(
            TCON(
                encoding=3,
                text=track["genre"]
            )
        )

    if track.get("year"):
        audio.add(
            TYER(
                encoding=3,
                text=str(track["year"])
            )
        )

    if track.get("cover_url"):
        try:
            img = requests.get(track["cover_url"]).content

            audio.add(
                APIC(
                    encoding=3,
                    mime="image/jpeg",
                    type=3,
                    desc="Cover",
                    data=img
                )
            )

        except Exception as e:
            print("Cover art failed:", e)

    audio.save(file_path)

def download_single_song(query):
    folder = MUSIC_DIR / "Singles"

    folder.mkdir(
        parents=True,
        exist_ok=True
    )

    track = {
        "artist": "",
        "title": query
    }

    parts = query.split(" - ", 1)

    if len(parts) == 2:
        track["artist"] = parts[0]
        track["title"] = parts[1]

    track = enrich_metadata(track)

    mp3 = download_song(track, folder)

    if mp3:
        embed_metadata(mp3, track)
        console.print("[success]Finished single download![/success] 🎉")

def download_album(album_name):
    console.print(f"\n[bold magenta]Searching album:[/bold magenta] {album_name}")

    url = "https://itunes.apple.com/search"

    params = {
        "term": album_name,
        "entity": "album",
        "limit": 1
    }

    r = requests.get(url, params=params)

    data = r.json()

    if data["resultCount"] == 0:
        print("Album not found")
        return

    album = data["results"][0]

    collection_id = album["collectionId"]

    lookup = requests.get(
        "https://itunes.apple.com/lookup",
        params={
            "id": collection_id,
            "entity": "song"
        }
    ).json()

    album_title = sanitize(album["collectionName"])

    folder = MUSIC_DIR / album_title

    folder.mkdir(
        parents=True,
        exist_ok=True
    )

    tracks = lookup["results"][1:]

    console.print(f"[success]Tracks found:[/success] {len(tracks)}\n")

    for idx, t in enumerate(tracks, start=1):

        cover = (
            t.get("artworkUrl100", "")
             .replace("100x100", "1000x1000")
        )

        track = {
            "artist": t.get("artistName", ""),
            "title": t.get("trackName", ""),
            "album": t.get("collectionName", ""),
            "album_artist": album.get("artistName", "Various Artists"),
            "genre": t.get("primaryGenreName", ""),
            "year": t.get("releaseDate", "")[:4],
            "cover_url": cover,
            "duration": t.get("trackTimeMillis", 0) / 1000.0
        }

        console.print(
            f"[bold blue][{idx}/{len(tracks)}][/bold blue] "
            f"[bold white]{track['artist']}[/bold white] - [dim]{track['title']}[/dim]"
        )

        mp3 = download_song(track, folder)

        if mp3:
            embed_metadata(mp3, track)

    console.print("\n[success]Album finished![/success] 🎧")

def select_playlists(playlists):
    console.print(Panel("Available Playlists", expand=False, style="bold cyan"))

    for idx, playlist in enumerate(playlists, start=1):
        console.print(f"[magenta][{idx}][/magenta] {playlist['title']}")

    choice = Prompt.ask("\n[bold yellow]Type playlist numbers (e.g. 1,2) or 'all'[/bold yellow]").strip()

    if choice.lower() == "all":
        return playlists

    selected = []

    try:
        indexes = [
            int(x.strip()) - 1
            for x in choice.split(",")
        ]

        for i in indexes:
            if 0 <= i < len(playlists):
                selected.append(playlists[i])

    except (ValueError, IndexError):
        console.print("[danger]Invalid selection[/danger]")
        return []

    return selected


def show_lastfm_menu(limit=DEFAULT_LIMIT):
    """Interactive menu for selecting and generating Last.fm playlists."""
    has_lfm_user = bool(LASTFM_USER and LASTFM_USER != "YOUR_LASTFM_USERNAME")
    has_lb_user = bool(LB_USER and LB_USER != "YOUR_LISTENBRAINZ_USERNAME")

    if not has_lfm_user and not has_lb_user:
        console.print("\n[danger]Last.fm username is not configured.[/danger]")
        console.print("Please set [bold cyan]'lastfm_user'[/bold cyan] in config.json (no API key required!).\n")
        return []

    current_limit = {"val": limit}
    options = []

    if has_lfm_user:
        options.extend([
            {
                "id": "recommendations",
                "name": "Recommendations",
                "title": STATION_TITLES["recommendations"],
                "desc": "Personalized discoveries from Last.fm station JSON",
                "fetch": lambda: get_lastfm_recommendations(limit=current_limit["val"]),
                "batch": True,
            },
            {
                "id": "mix",
                "name": "Mix (Weekly Jams)",
                "title": STATION_TITLES["mix"],
                "desc": "Blend of your favorites + new recommendations",
                "fetch": lambda: get_lastfm_mix(limit=current_limit["val"]),
                "batch": True,
            },
            {
                "id": "neighbours",
                "name": "Neighbours",
                "title": STATION_TITLES["neighbours"],
                "desc": "Taste-match: tracks from similar listeners",
                "fetch": lambda: get_lastfm_neighbours(limit=current_limit["val"]),
                "batch": True,
            },
            {
                "id": "library",
                "name": "Library Rotation",
                "title": STATION_TITLES["library"],
                "desc": "Personal rotation from your Last.fm library",
                "fetch": lambda: get_lastfm_library(limit=current_limit["val"]),
                "batch": True,
            },
            {
                "id": "obsessions",
                "name": "Obsessions",
                "title": STATION_TITLES["obsessions"],
                "desc": "Tracks you've set as Obsessions on Last.fm",
                "fetch": lambda: get_lastfm_obsessions(limit=current_limit["val"]),
                "batch": True,
            },
            {
                "id": "weekly",
                "name": "Weekly Chart",
                "title": STATION_TITLES["weekly"],
                "desc": "Weekly top tracks (ListenBrainz stats / Last.fm Pro)",
                "fetch": lambda: get_lastfm_weekly_tracks(limit=current_limit["val"]),
                "batch": has_lb_user,
            },
        ])

    options.append({
        "id": "artist_radio",
        "name": "Artist Radio",
        "title": "Artist Radio",
        "desc": "Similar tracks radio for any artist (Last.fm JSON)",
        "fetch": "artist_radio",
        "limit_ref": current_limit,
        "batch": False,
    })

    if has_lb_user:
        options.append({
            "id": "listenbrainz",
            "name": "ListenBrainz Playlists",
            "title": "ListenBrainz Playlists",
            "desc": f"Sync playlists created for {LB_USER}",
            "fetch": "listenbrainz",
            "batch": False,
        })

    table = Table(
        title="Last.fm Playlist Generator",
        title_style="bold magenta",
        border_style="cyan",
        show_header=True,
        header_style="bold green"
    )
    table.add_column("#", justify="center", style="bold yellow", width=4)
    table.add_column("Playlist", style="bold white", width=22)
    table.add_column("Description", style="dim white")

    for idx, opt in enumerate(options, start=1):
        table.add_row(f"[{idx}]", opt["name"], opt["desc"])

    console.print()
    console.print(table)
    user_display = LASTFM_USER if has_lfm_user else LB_USER
    console.print(f"[dim]User: [bold cyan]{user_display}[/bold cyan] | Target: [bold cyan]{current_limit['val']}[/bold cyan] tracks/playlist (type [bold yellow]'limit <N>'[/bold yellow] to change)[/dim]\n")

    while True:
        choice = Prompt.ask(
            "[bold yellow]Select playlist(s) (e.g. 1, 3 | 'all' | 'limit 50' | 'q' to quit)[/bold yellow]"
        ).strip()

        if not choice:
            continue

        if choice.lower() in ("q", "quit", "exit"):
            console.print("[warning]Playlist generation cancelled.[/warning]")
            return []

        # Check for limit adjustment command, e.g. "limit 50" or "l 50"
        parts = choice.split()
        if len(parts) == 2 and parts[0].lower() in ("limit", "l", "count", "tracks") and parts[1].isdigit():
            new_val = int(parts[1])
            if new_val > 0:
                current_limit["val"] = new_val
                console.print(f"[success]Target track limit updated to [bold white]{new_val}[/bold white] tracks/playlist![/success]\n")
                continue
            else:
                console.print("[danger]Track limit must be greater than 0.[/danger]")
                continue

        if choice.lower() == "all":
            return [opt for opt in options if opt.get("batch")]

        selected = []
        try:
            indexes = [int(x.strip()) - 1 for x in choice.split(",") if x.strip()]
            for i in indexes:
                if 0 <= i < len(options):
                    selected.append(options[i])
                else:
                    console.print(f"[danger]Number {i + 1} is out of range.[/danger]")
            if selected:
                return selected
            else:
                console.print("[danger]No valid playlists selected. Please try again.[/danger]")
        except ValueError:
            console.print("[danger]Invalid input. Enter numbers separated by commas (e.g. 1, 3) or 'limit 50'.[/danger]")


def main():
    parser = argparse.ArgumentParser(description="BrainzPod Music Downloader & Last.fm Playlist Generator")

    parser.add_argument(
        "mode",
        nargs="?",
        default="playlist",
        help="Mode: playlist, song, album, or lastfm"
    )

    parser.add_argument(
        "query",
        nargs="*",
        help="Song name, album name, or playlist URL"
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Target number of tracks per playlist (default: {DEFAULT_LIMIT})"
    )

    parser.add_argument(
        "--weekly",
        action="store_true",
        help="Sync weekly listened chart (ListenBrainz stats / Last.fm Pro)"
    )

    parser.add_argument(
        "--mix",
        action="store_true",
        help="Last.fm Mix (Weekly Jams): favorites + new tracks"
    )

    parser.add_argument(
        "--neighbours",
        action="store_true",
        help="Last.fm Neighbours: tracks from similar listeners"
    )

    parser.add_argument(
        "--library",
        action="store_true",
        help="Last.fm Library Rotation: personal library shuffle"
    )

    parser.add_argument(
        "--obsessions",
        action="store_true",
        help="Last.fm Obsessions: tracks set as Obsessions"
    )

    parser.add_argument(
        "--recommendations",
        action="store_true",
        help="Last.fm Recommendations station"
    )

    parser.add_argument(
        "--artist",
        type=str,
        default="",
        help="Last.fm Artist Radio for a given artist name"
    )

    args = parser.parse_args()

    query = " ".join(args.query).strip()

    if args.mode == "song":
        if not query:
            print("Provide song name")
            return
        download_single_song(query)
        return

    if args.mode == "album":
        if not query:
            print("Provide album name")
            return
        download_album(query)
        return

    limit = args.limit

    if args.mode == "playlist" and query:
        # Check if it's a URL
        if "http" in query:
            url = query
            if "youtube.com" in url or "youtu.be" in url:
                playlist_title, tracks = get_youtube_tracks(url)
            elif "apple.com" in url:
                playlist_title, tracks = get_apple_music_tracks(url)
            elif "spotify.com" in url:
                playlist_title, tracks = get_spotify_tracks(url)
            elif "jiosaavn.com" in url:
                playlist_title, tracks = get_jiosaavn_tracks(url)
            elif "last.fm" in url:
                playlist_title, tracks = get_lastfm_url_tracks(url, limit=limit)
            else:
                print("Unsupported platform URL")
                return

            if not tracks:
                print("No tracks found in the playlist.")
                return

            playlists = [{"title": playlist_title, "id": "url", "tracks": tracks}]
        else:
            print("To sync a specific playlist URL, use: py sync.py playlist <url>")
            return

    elif args.weekly or args.mix or args.neighbours or args.library or args.obsessions or args.recommendations or args.artist:
        # Optional CLI flags for unattended/direct execution
        if args.artist:
            artist_name = args.artist.strip()
            playlists = [{"title": f"Artist Radio - {artist_name}", "id": "artist_radio", "fetch": lambda a=artist_name: get_lastfm_artist_radio(a, limit=limit)}]
        elif args.weekly:
            playlists = [{"title": STATION_TITLES["weekly"], "id": "weekly", "fetch": lambda: get_lastfm_weekly_tracks(limit=limit)}]
        elif args.mix:
            playlists = [{"title": STATION_TITLES["mix"], "id": "mix", "fetch": lambda: get_lastfm_mix(limit=limit)}]
        elif args.neighbours:
            playlists = [{"title": STATION_TITLES["neighbours"], "id": "neighbours", "fetch": lambda: get_lastfm_neighbours(limit=limit)}]
        elif args.library:
            playlists = [{"title": STATION_TITLES["library"], "id": "library", "fetch": lambda: get_lastfm_library(limit=limit)}]
        elif args.obsessions:
            playlists = [{"title": STATION_TITLES["obsessions"], "id": "obsessions", "fetch": lambda: get_lastfm_obsessions(limit=limit)}]
        else:
            playlists = [{"title": STATION_TITLES["recommendations"], "id": "recommendations", "fetch": lambda: get_lastfm_recommendations(limit=limit)}]

    else:
        # Interactive Last.fm Playlist Menu
        selected_options = show_lastfm_menu(limit=limit)
        if not selected_options:
            return

        playlists = []
        for opt in selected_options:
            if opt["id"] == "listenbrainz":
                lb_playlists = get_playlists()
                if not lb_playlists:
                    console.print("[warning]No ListenBrainz playlists found.[/warning]")
                else:
                    chosen_lb = select_playlists(lb_playlists)
                    playlists.extend(chosen_lb)
            elif opt["id"] == "artist_radio":
                artist_name = Prompt.ask("[bold yellow]Enter artist name for Artist Radio[/bold yellow]").strip()
                if artist_name:
                    target_lim = opt["limit_ref"]["val"]
                    playlists.append({
                        "title": f"Artist Radio - {artist_name}",
                        "id": "artist_radio",
                        "fetch": lambda a=artist_name, lim=target_lim: get_lastfm_artist_radio(a, limit=lim),
                    })
            else:
                playlists.append({
                    "title": opt["title"],
                    "id": opt["id"],
                    "fetch": opt["fetch"]
                })

    for playlist in playlists:
        pname = sanitize(playlist["title"])

        console.print(Panel(f"Syncing Playlist: [bold white]{pname}[/bold white]", expand=False, style="bold magenta"))

        # Fetch tracks first before touching the directory
        if "tracks" in playlist:
            tracks = playlist["tracks"]
        elif "fetch" in playlist and callable(playlist["fetch"]):
            tracks = playlist["fetch"]()
        else:
            tracks = get_tracks(playlist["id"])

        if not tracks:
            console.print(f"[warning]No tracks found for '{pname}'. Skipping.[/warning]\n")
            continue

        folder = MUSIC_DIR / pname

        if folder.exists():
            shutil.rmtree(folder)

        folder.mkdir(
            parents=True,
            exist_ok=True
        )

        console.print(f"[success]Tracks found:[/success] {len(tracks)}\n")

        for idx, track in enumerate(tracks, start=1):

            console.print(
                f"[bold blue][{idx}/{len(tracks)}][/bold blue] "
                f"[bold white]{track['artist']}[/bold white] - [dim]{track['title']}[/dim]"
            )

            track = enrich_metadata(track)

            mp3 = download_song(track, folder)

            if not mp3:
                continue

            embed_metadata(mp3, track)

            print("Finished")


if __name__ == "__main__":
    main()
