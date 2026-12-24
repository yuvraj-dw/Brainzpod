import re
import json
import html
import time
import os
import shutil
import hashlib
import base64
import asyncio
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from threading import RLock as _RLock
import requests
import subprocess
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote_plus, urlparse
import sys
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass
import argparse
import itertools
from rich.console import Console
from rich.prompt import Prompt
from rich.panel import Panel
from rich.theme import Theme
from rich.table import Table

GUI_MODE = bool(os.environ.get("BRAINZPOD_GUI"))

console = Console(
    theme=Theme({
        "info": "cyan",
        "warning": "yellow",
        "danger": "bold red",
        "success": "bold green"
    }),
    # The desktop app reads ANSI from a pipe; without this Rich would pick the
    # legacy Windows console renderer and emit plain text.
    force_terminal=True if GUI_MODE else None,
    color_system="truecolor" if GUI_MODE else None,
    legacy_windows=False if GUI_MODE else None,
)

from mutagen.id3 import (
    ID3,
    TIT2,
    TPE1,
    TPE2,
    TALB,
    TCON,
    TYER,
    TRCK,
    TPOS,
    USLT,
    APIC,
    TXXX,
)
from mutagen.mp4 import MP4, MP4Cover
from mutagen.mp3 import MP3
import base64
from pyDes import des, ECB, PAD_PKCS5


with open(Path(__file__).resolve().parent / "config.json", encoding="utf-8") as f:
    CONFIG = json.load(f)

LB_USER = CONFIG.get("listenbrainz_user", "")
LASTFM_API_KEY = CONFIG.get("lastfm_api_key", "")
LASTFM_USER = CONFIG.get("lastfm_user", "")
SPOTIFY_CLIENT_ID = CONFIG.get("spotify_client_id", "")
SPOTIFY_CLIENT_SECRET = CONFIG.get("spotify_client_secret", "")
MUSIC_DIR = Path(CONFIG["music_dir"])
if not MUSIC_DIR.is_absolute():
    MUSIC_DIR = (Path(__file__).resolve().parent / MUSIC_DIR).resolve()
BAD_WORDS = [x.lower() for x in CONFIG["bad_words"]]

# Alternate recordings keep the same title/artist, so artist+title matching
# alone still lets them through. Always reject these markers; config can add
# more bad words but cannot switch these off.
# ponytail: title-marker heuristic. Ceiling: a genuine title containing one of
# these words — handled by allowing markers present in the requested title.
# Upgrade path: rank results by a popularity/metadata source instead of titles.
BUILTIN_BAD_WORDS = [
    "instrumental", "karaoke", "cover", "covers", "tribute", "made famous by",
    "in the style of", "backing track", "nightcore", "lullaby", "ringtone",
    "8d", "acoustic", "remix", "reprise", "demo",
]
BAD_WORDS += [w for w in BUILTIN_BAD_WORDS if w not in BAD_WORDS]

# Albums that are reissues/compilations. They are valid copies of the track but
# carry the wrong album/year, so rank them below the original release.
COMPILATION_MARKERS = (
    "greatest hits", "best of", "compilation", "8-tracks", "essential",
    "hits", "now that's",
)
DEFAULT_LIMIT = int(CONFIG.get("playlist_limit", 20))
# Set from --workers in main(); None means use config download_workers.
RUN_WORKERS = None
EMBED_LYRICS = bool(CONFIG.get("embed_lyrics", True))
AUTO_IMPORT_ITUNES = bool(CONFIG.get("auto_import_itunes", True))
# YouTube cookies: use cookies.txt when present, else optionally pull from a
# browser via yt-dlp (e.g. "chrome" or "chrome:C:\\path\\to\\Profile").
COOKIES_FILE = str(CONFIG.get("cookies_file", "cookies.txt") or "cookies.txt")
COOKIES_FROM_BROWSER = str(CONFIG.get("cookies_from_browser", "") or "")
# Skip playlist tracks already present on a connected iPod (prevents duplicate
# songs when a playlist is dragged on in manual mode).
SKIP_IPOD_TRACKS = bool(CONFIG.get("skip_ipod_tracks", True))
# Existing local library tracks are reused in regenerated playlists (not
# re-downloaded) so the playlist stays complete. Set false for new-only lists
# when dragging manually in iPod manual mode.
PLAYLIST_INCLUDE_EXISTING = bool(CONFIG.get("playlist_include_existing", True))
# Fingerprint-check every download with Shazam. Off = trust source metadata.
VERIFY_DOWNLOADS = bool(CONFIG.get("verify_downloads", True))
# Wall-clock budget for a Shazam fingerprint check. A 503 storm on Shazam's
# endpoint used to stall workers for ~12 minutes (20 retries x 60s backoff).
SHAZAM_TIMEOUT = float(CONFIG.get("shazam_timeout", 8))
# Prefer JioSaavn results flagged explicit_content == 1 over clean releases.
PREFER_EXPLICIT = bool(CONFIG.get("prefer_explicit", True))

HEADERS = {
    "User-Agent": "BrainzPod/1.0",
    "Accept": "application/json",
}

# Hide consoles for ffmpeg / yt-dlp / tasklist when the app is launched with
# pythonw. Without this Windows creates a console window per child process.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Serialises manifest/playlist read-modify-write cycles. Download workers run
# in threads, so every helper that touches library.json or Playlists/*.json
# must hold this lock for the whole read->mutate->write.
_STATE_LOCK = _RLock()
# JioSaavn resets TLS connections under parallel bursts; serialise its searches.
_JIOSAAVN_LOCK = threading.Lock()


def _get_with_retries(url, label="Request", attempts=3, **kwargs):
    """GET with exponential-backoff retries for transient TLS/connection failures."""
    last_error = None
    for attempt in range(attempts):
        try:
            return requests.get(url, **kwargs)
        except requests.exceptions.RequestException as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(min(4.0, 0.8 * (2 ** attempt)))
    print(f"{label} failed:", last_error)
    return None


def _cookies_path():
    path = Path(COOKIES_FILE)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    return path


def _ytdlp_cookie_args():
    """--cookies cookies.txt when present, else --cookies-from-browser."""
    path = _cookies_path()
    try:
        if path.is_file() and path.stat().st_size > 0:
            return ["--cookies", str(path)]
    except OSError:
        pass
    if COOKIES_FROM_BROWSER:
        return ["--cookies-from-browser", COOKIES_FROM_BROWSER]
    return []


def save_cookies(browser_spec=None):
    """Extract browser cookies (YouTube) into cookies.txt for yt-dlp."""
    spec = (browser_spec or COOKIES_FROM_BROWSER or "").strip()
    if not spec:
        console.print(
            "[warning]Set cookies_from_browser in config.json "
            '(e.g. "chrome" or "chrome:C:\\\\path\\\\to\\\\Profile").[/warning]'
        )
        return False
    try:
        from yt_dlp.cookies import SUPPORTED_BROWSERS, extract_cookies_from_browser
    except Exception as e:
        console.print(f"[danger]yt-dlp cookie support unavailable: {e}[/danger]")
        return False

    if ":" in spec:
        browser, profile = spec.split(":", 1)
    else:
        browser, profile = spec, None
    browser = browser.strip().lower()
    if browser not in SUPPORTED_BROWSERS:
        console.print(f"[danger]Unsupported browser: {browser}[/danger]")
        return False

    try:
        jar = extract_cookies_from_browser(browser, profile.strip() if profile else None)
        path = _cookies_path()
        jar.save(str(path), ignore_discard=True, ignore_expires=True)
        console.print(f"[success]Saved {len(jar)} cookies to {path}[/success]")
        return True
    except Exception as e:
        console.print(f"[danger]Cookie extraction failed: {e}[/danger]")
        console.print(
            "[warning]Close the browser completely (background processes too) "
            "and try again, or export a Netscape cookies.txt manually.[/warning]"
        )
        return False


def sanitize(name):
    return re.sub(r'[\\/*?:"<>|]', "", name)


def format_album_filename(title, track_number, track_count=None, disc_number=1, disc_count=1):
    """Build a zero-padded track-prefixed filename stem for album tracks."""
    safe_title = sanitize(title or "").strip() or f"Track {track_number}"
    track_width = max(2, len(str(int(track_count or track_number))))
    track_part = f"{int(track_number):0{track_width}d}"

    if int(disc_count or 1) > 1:
        disc_width = len(str(int(disc_count)))
        disc_part = f"{int(disc_number or 1):0{disc_width}d}"
        return f"{disc_part}-{track_part} - {safe_title}"

    return f"{track_part} - {safe_title}"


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


def _clean_yt_uploader(uploader):
    name = (uploader or "").strip()
    name = re.sub(r"\s*-\s*Topic\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*Official\s+YouTube\s+Channel\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*Official\s+Channel\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*YouTube\s+Channel\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*公式(?:YouTube)?チャンネル\s*$", "", name, flags=re.I)
    name = re.sub(r"\s+official\s*$", "", name, flags=re.I)
    return name.strip()


def _clean_yt_title(title, artist):
    t = title or ""
    t = re.sub(
        r"[\(\[【]\s*(?:official|music video|mv|lyrics?|audio|hd|4k|公式)[^\)\]】]*[\)\]】]",
        " ", t, flags=re.I,
    )
    t = re.sub(r"\s*(?:music video|official video|mv)\s*$", " ", t, flags=re.I)
    if artist:
        for sep in (" / ", " - ", " – "):
            if sep in t:
                parts = [p.strip() for p in t.split(sep)]
                parts = [
                    p for p in parts
                    if p and clean_str(artist) not in clean_str(p) and "公式" not in p
                ]
                if parts:
                    t = " ".join(parts)
                break
    return " ".join(t.split())


def get_youtube_tracks(url):
    console.print(f"  [info]Parsing YouTube Playlist:[/info] {url}")
    cmd = [sys.executable, "-m", "yt_dlp", "--flat-playlist", "--dump-json",
           *_ytdlp_cookie_args(), url]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                            errors="ignore", creationflags=_NO_WINDOW)
    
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
            artist = _clean_yt_uploader(data.get("uploader", "").strip())
            title = _clean_yt_title(title, artist)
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


def fetch_lastfm_track_info(artist, title):
    """Album/duration/genre/art from Last.fm; used to fill iTunes gaps."""
    if not (artist and title and LASTFM_API_KEY):
        return {}
    try:
        r = requests.get(
            "https://ws.audioscrobbler.com/2.0/",
            params={
                "method": "track.getInfo",
                "api_key": LASTFM_API_KEY,
                "artist": artist,
                "track": title,
                "format": "json",
            },
            timeout=20,
        )
        if r.status_code != 200:
            return {}
        data = r.json().get("track") or {}
    except Exception:
        return {}

    info = {}
    album = data.get("album") or {}
    if album.get("title"):
        info["album"] = album["title"]
    duration = int(data.get("duration") or 0)
    if duration:
        info["duration"] = duration / 1000.0
    image = ""
    for img in album.get("image") or []:
        if img.get("#text"):
            image = img["#text"]
    if image:
        info["cover_url"] = image
    tags = (data.get("toptags") or {}).get("tag") or []
    if tags and tags[0].get("name"):
        info["genre"] = tags[0]["name"]
    return info


def _fill_missing_metadata(track, lastfm=None):
    """Last.fm fallback for whatever the primary source didn't provide."""
    if track.get("album") and track.get("duration") and track.get("genre"):
        return track
    info = lastfm if lastfm is not None else fetch_lastfm_track_info(
        (track.get("artist") or "").strip(),
        (track.get("title") or "").strip(),
    )
    if info.get("album") and not track.get("album"):
        track["album"] = info["album"]
    if info.get("duration") and not track.get("duration"):
        track["duration"] = info["duration"]
    if info.get("genre") and not track.get("genre"):
        track["genre"] = info["genre"]
    if info.get("cover_url") and not track.get("cover_url"):
        # Lower priority than JioSaavn/iTunes art; embed_metadata falls back to it.
        track["cover_url_fallback"] = info["cover_url"]
    return track


def _jiosaavn_metadata(track):
    """The verified JioSaavn match for this track, if there is one."""
    artist = (track.get("artist") or "").strip()
    title = (track.get("title") or "").strip()
    if not (artist and title):
        return None
    match = search_jiosaavn(
        f"{title} {artist}".strip(),
        expected_artist=artist,
        expected_title=title,
        expected_duration=track.get("duration", 0) or 0,
    )
    if match and match.get("encrypted_media_url"):
        return match
    return None


SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_URL = "https://api.spotify.com/v1"
_spotify_token = {"value": "", "expires_at": 0.0}


def _spotify_access_token():
    if not (SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET):
        return ""
    now = time.time()
    if _spotify_token["value"] and now < _spotify_token["expires_at"]:
        return _spotify_token["value"]
    try:
        r = requests.post(
            SPOTIFY_TOKEN_URL,
            data={"grant_type": "client_credentials"},
            auth=(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET),
            timeout=20,
        )
        if r.status_code != 200:
            return ""
        data = r.json()
    except Exception:
        return ""
    token = data.get("access_token") or ""
    if not token:
        return ""
    # Renew a minute early so a long album run doesn't hit a 401.
    _spotify_token["value"] = token
    _spotify_token["expires_at"] = now + int(data.get("expires_in") or 3600) - 60
    return token


def fetch_spotify_metadata(artist, title):
    """Spotify track metadata (album, year, duration, 640px art), or {}."""
    if not (artist or title):
        return {}
    token = _spotify_access_token()
    if not token:
        return {}

    query = f"{artist} {title}".strip() if artist else title
    headers = {"Authorization": f"Bearer {token}"}
    for market in ("IN", "US"):
        try:
            r = requests.get(
                f"{SPOTIFY_API_URL}/search",
                params={"q": query, "type": "track", "limit": 20, "market": market},
                headers=headers,
                timeout=20,
            )
            if r.status_code == 401:
                _spotify_token["value"] = ""
                _spotify_token["expires_at"] = 0.0
                continue
            if r.status_code != 200:
                continue
            items = (r.json().get("tracks") or {}).get("items") or []
        except Exception:
            continue

        best, best_score = None, None
        for item in items:
            name = item.get("name") or ""
            item_artist = ", ".join(a.get("name", "") for a in item.get("artists", []))
            album = item.get("album") or {}
            if artist and not artists_match(artist, item_artist):
                continue
            if title and not titles_match(title, name):
                continue
            if is_bad_result(name, title) or is_bad_result(album.get("name", ""), title):
                continue
            # Popularity breaks ties between the original and covers/remasters.
            score = item.get("popularity") or 0
            if best_score is None or score > best_score:
                best, best_score = item, score
        if not best:
            continue

        album = best.get("album") or {}
        images = album.get("images") or []
        return {
            "id": best.get("id") or "",
            "title": best.get("name") or title,
            "artist": ", ".join(a.get("name", "") for a in best.get("artists", [])),
            "album": album.get("name") or "",
            "year": (album.get("release_date") or "")[:4],
            "duration": (best.get("duration_ms") or 0) / 1000.0,
            "cover_url": images[0].get("url") if images else "",
            "track_number": best.get("track_number"),
            "track_count": album.get("total_tracks"),
            "disc_number": best.get("disc_number"),
        }
    return {}


def fetch_spotify_album(query):
    """Album + full tracklist from Spotify (used when iTunes has no release)."""
    if not query:
        return None
    token = _spotify_access_token()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}"}
    q_tokens = set(clean_str(query).split())
    best = None
    best_score = None
    market = "IN"
    for market in ("IN", "US"):
        try:
            r = requests.get(
                f"{SPOTIFY_API_URL}/search",
                params={"q": query, "type": "album", "limit": 20, "market": market},
                headers=headers,
                timeout=20,
            )
            if r.status_code == 401:
                _spotify_token["value"] = ""
                _spotify_token["expires_at"] = 0.0
                continue
            if r.status_code != 200:
                continue
            items = (r.json().get("albums") or {}).get("items") or []
        except Exception:
            continue

        for item in items:
            name = item.get("name") or ""
            artists = ", ".join(a.get("name", "") for a in item.get("artists", []))
            if not name:
                continue
            if is_bad_result(name, query) or is_bad_result(artists, query):
                continue
            t = set(clean_str(name).split())
            a = set(clean_str(artists).split())
            score = 100 * len(q_tokens & (t | a)) / max(len(q_tokens), 1)
            if t and t <= q_tokens:
                score += 40
            if a and a <= q_tokens:
                score += 40
            score += (item.get("popularity") or 0) / 10.0
            if best_score is None or score > best_score:
                best, best_score = item, score
        if best:
            break
    if not best or not best.get("id"):
        return None

    try:
        r = requests.get(
            f"{SPOTIFY_API_URL}/albums/{best['id']}",
            params={"market": market},
            headers=headers,
            timeout=20,
        )
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:
        return None

    album_artists = ", ".join(a.get("name", "") for a in data.get("artists", []))
    album_name = data.get("name") or best.get("name") or ""
    year = (data.get("release_date") or "")[:4]
    images = data.get("images") or []
    cover = images[0].get("url") if images else ""
    items = (data.get("tracks") or {}).get("items") or []
    disc_count = max([int(t.get("disc_number") or 1) for t in items] or [1])
    tracks = []
    for item in items:
        track_artists = ", ".join(a.get("name", "") for a in item.get("artists", []))
        tracks.append({
            "title": item.get("name") or "",
            "artist": track_artists or album_artists,
            "album": album_name,
            "album_artist": album_artists,
            "year": year,
            "cover_url": cover,
            "duration": (item.get("duration_ms") or 0) / 1000.0,
            "track_number": int(item.get("track_number") or 0),
            "track_count": len(items),
            "disc_number": int(item.get("disc_number") or 1),
            "disc_count": disc_count,
            "_spotify_id": item.get("id") or "",
        })
    if not tracks:
        return None
    return {"name": album_name, "artist": album_artists, "tracks": tracks}


def _lookup_metadata(track):
    """Fetch Spotify, JioSaavn and Last.fm metadata for a track concurrently.

    Spotify has the cleanest album/art data, so it leads; JioSaavn resolves
    the audio and supplies the verified match; Last.fm fills whatever is
    still missing. JioSaavn verification gets stricter once Spotify supplies
    the duration, so the JioSaavn search is chained after Spotify inside the
    same worker. Last.fm runs in a second worker from the start.
    """
    artist = (track.get("artist") or "").strip()
    title = (track.get("title") or "").strip()

    def spotify_then_saavn():
        spotify = {}
        try:
            spotify = fetch_spotify_metadata(artist, title) or {}
        except Exception:
            spotify = {}
        probe = dict(track)
        if spotify.get("duration"):
            # A known duration makes the JioSaavn verification stricter.
            probe["duration"] = spotify["duration"]
        try:
            saavn = _jiosaavn_metadata(probe)
        except Exception:
            saavn = None
        return spotify, saavn

    def lastfm_only():
        try:
            return fetch_lastfm_track_info(artist, title) or {}
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_meta = pool.submit(spotify_then_saavn)
        fut_lastfm = pool.submit(lastfm_only)
        spotify, saavn = fut_meta.result()
        lastfm = fut_lastfm.result()
    return spotify, saavn, lastfm


def enrich_metadata(track):
    spotify, saavn, lastfm = _lookup_metadata(track)
    if spotify.get("duration"):
        track["duration"] = spotify["duration"]
    if saavn:
        track["_saavn"] = saavn

    if spotify:
        if spotify.get("id"):
            track["_spotify_id"] = spotify["id"]
        for key in (
            "title", "artist", "album", "year", "cover_url",
            "track_number", "track_count", "disc_number",
        ):
            if spotify.get(key):
                track[key] = spotify[key]
        return _fill_missing_metadata(track, lastfm)

    if saavn:
        title = html.unescape(saavn.get("song") or "").strip()
        artist = html.unescape(saavn.get("primary_artists") or "").strip()
        album = html.unescape(saavn.get("album") or "").strip()
        year = str(saavn.get("year") or "").strip()
        duration = int(saavn.get("duration") or 0)
        image = saavn.get("image") or ""
        if title:
            track["title"] = title
        if artist:
            track["artist"] = artist
        if album:
            track["album"] = album
        if year:
            track["year"] = year[:4]
        if duration:
            track["duration"] = float(duration)
        if image:
            track["cover_url"] = re.sub(r"\d+x\d+", "500x500", image)
        return _fill_missing_metadata(track, lastfm)

    query = f"{track['title']} {track['artist']}".strip()

    url = "https://itunes.apple.com/search"

    # The US storefront misses a lot of Indian releases, and the IN storefront
    # has the same global catalogue, so try both (IN first) and de-duplicate.
    results = []
    seen = set()
    for country in ("IN", "US"):
        params = {
            "term": query,
            "entity": "song",
            "limit": 15,
            "country": country,
        }
        try:
            r = requests.get(url, params=params, timeout=20)
            for cand in r.json().get("results", []):
                key = (
                    cand.get("trackName"),
                    cand.get("artistName"),
                    cand.get("collectionName"),
                )
                if key not in seen:
                    seen.add(key)
                    results.append(cand)
        except Exception:
            continue

    try:
        if results:
            item = None
            expected_artist = track.get("artist", "").strip()
            expected_title = track.get("title", "").strip()

            if expected_artist:
                for cand in results:
                    if (
                        not is_bad_result(cand.get("trackName", ""), expected_title)
                        and not is_bad_result(cand.get("collectionName", ""), expected_title)
                        and artists_match(expected_artist, cand.get("artistName", ""))
                        and titles_match(expected_title, cand.get("trackName", ""))
                    ):
                        item = cand
                        break
            else:
                item = next(
                    (
                        cand for cand in results
                        if not is_bad_result(cand.get("trackName", ""), expected_title)
                        and not is_bad_result(cand.get("collectionName", ""), expected_title)
                    ),
                    None,
                )

            if item:
                track["title"] = item.get("trackName", track.get("title"))
                track["artist"] = item.get("artistName", track.get("artist"))
                track["album"] = item.get("collectionName")
                track["genre"] = item.get("primaryGenreName")
                track["year"] = item.get("releaseDate", "")[:4]
                itunes_dur = (item.get("trackTimeMillis") or 0) / 1000.0
                if itunes_dur > 0:
                    track["duration"] = itunes_dur
                if item.get("trackNumber"):
                    track["track_number"] = int(item["trackNumber"])
                if item.get("trackCount"):
                    track["track_count"] = int(item["trackCount"])
                if item.get("discNumber"):
                    track["disc_number"] = int(item["discNumber"])
                if item.get("discCount"):
                    track["disc_count"] = int(item["discCount"])

                art = item.get("artworkUrl100")
                if art:
                    track["cover_url"] = art.replace(
                        "100x100",
                        "1000x1000"
                    )

    except Exception as e:
        print("Metadata fetch failed:", e)

    return _fill_missing_metadata(track, lastfm)


def is_bad_result(text, expected=""):
    # Whole-word match so "live" doesn't reject "Deliver" and "cover" doesn't
    # reject "Undercover". A word that is part of the requested title (e.g.
    # "Live Forever") is allowed — otherwise the filter would reject the song
    # the user actually asked for.
    normalized = f" {clean_str(text)} "
    allowed = f" {clean_str(expected)} "
    return any(
        f" {clean_str(word)} " in normalized and f" {clean_str(word)} " not in allowed
        for word in BAD_WORDS
    )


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


def _is_explicit_result(item):
    """True when JioSaavn reports this result as the explicit version."""
    value = item.get("explicit_content") if item else None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes")


def search_jiosaavn(query, expected_artist="", expected_title="", expected_duration=0):
    url = "https://www.jiosaavn.com/api.php"
    params = {
        "__call": "search.getResults",
        "q": query,
        "p": 1,
        "n": 25,
        "_format": "json",
        "_marker": 0
    }
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json",
               "Connection": "close"}
    try:
        r = None
        for host in ("https://www.jiosaavn.com/api.php",
                     "https://jiosaavn.com/api.php",
                     "https://www.saavn.com/api.php"):
            with _JIOSAAVN_LOCK:
                r = _get_with_retries(host, label="JioSaavn search", attempts=3,
                                      params=params, headers=headers, timeout=20)
            if r is not None:
                break
        if r is None:
            return None
        if r.status_code == 200:
            data = r.json()
            results = data.get("results", [])
            candidates = []
            for item in results:
                song = html.unescape(item.get("song", ""))
                primary = html.unescape(item.get("primary_artists", ""))
                singers = html.unescape(item.get("singers", ""))
                album = html.unescape(item.get("album", "") or "")
                # `music` is the composer/composer credit — treating it as a
                # performer lets cover bands through ("Creep" by a karaoke act
                # credits Radiohead as composer).
                all_artists = f"{primary} {singers}"

                if is_bad_result(song, expected_title) or is_bad_result(album, expected_title):
                    continue
                if expected_title and not titles_match(expected_title, song):
                    continue

                dur = int(item.get("duration", 0) or 0)
                dur_diff = abs(dur - expected_duration) if (expected_duration and dur) else 0
                if expected_duration and dur and dur_diff > 20:
                    continue

                if expected_artist and not artists_match(expected_artist, all_artists):
                    # Translated/aliased artist names (Shirley Kwan ↔ 關淑怡):
                    # accept a near-exact title + duration match even when the
                    # credited artist is in another script.
                    if not (expected_duration and dur and dur_diff <= 2):
                        continue

                score = 100 - dur_diff
                # Explicit versions are what the user wants whenever both a
                # clean and an explicit release exist. This bonus dominates
                # duration/album ties so the explicit copy wins.
                if PREFER_EXPLICIT and _is_explicit_result(item):
                    score += 1000
                if item.get("320kbps") == "true":
                    score += 5
                album_n = album.lower()
                if any(marker in album_n for marker in COMPILATION_MARKERS):
                    score -= 10
                # Barely-there tie-breaker: the earlier release is the original.
                year = int(item.get("year", 0) or 0)
                if year:
                    score -= year / 1000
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


# ---------------------------------------------------------------------------
# Canonical library + playlist manifests
# ---------------------------------------------------------------------------
# One file per recording. Playlists are JSON lists of library keys, so adding
# the same song to several playlists never copies or re-imports it.
def library_dir():
    return MUSIC_DIR / "Library"


def playlists_dir():
    return MUSIC_DIR / "Playlists"


def manifest_path():
    return MUSIC_DIR / "Manifest" / "library.json"


def _atomic_json_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique per process/thread so concurrent writers never collide on one
    # temp file; the final replace() is atomic.
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    # Windows antivirus/indexers can hold the target briefly; retry the swap.
    for attempt in range(6):
        try:
            tmp.replace(path)
            return
        except OSError:
            time.sleep(0.2 * (attempt + 1))
    # Last resort: write the target directly so progress isn't lost.
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        tmp.unlink()
    except OSError:
        pass


def load_library():
    with _STATE_LOCK:
        try:
            with open(manifest_path(), encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        data.setdefault("version", 1)
        data.setdefault("tracks", {})
        data.setdefault("delivered", {})
        return data


def save_library(data):
    with _STATE_LOCK:
        _atomic_json_write(manifest_path(), data)


def playlist_path(name):
    return playlists_dir() / f"{sanitize(name)}.json"


def save_playlist(name, keys):
    with _STATE_LOCK:
        _atomic_json_write(
            playlist_path(name),
            {"name": name, "tracks": list(dict.fromkeys(keys))},
        )


def load_playlists():
    with _STATE_LOCK:
        out = {}
        for path in playlists_dir().glob("*.json"):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                out[data.get("name") or path.stem] = data.get("tracks", [])
            except Exception:
                continue
        return out


def track_key(track):
    spotify_id = track.get("_spotify_id")
    if spotify_id:
        return f"spotify:{spotify_id}"
    artist = clean_str(track.get("artist") or "")
    title = clean_str(track.get("title") or "")
    duration = int(round(float(track.get("duration") or 0)))
    return f"text:{artist}|{title}|{duration}"


def _first_text(value):
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else ""
    return str(value or "")


def _first_int(value):
    try:
        return int(str(value).split("/")[0])
    except Exception:
        return 0


def read_track_tags(path):
    """Tags needed by the migration; {} for an unreadable file."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".mp3":
            audio = ID3(path)
            key = None
            for frame in audio.getall("TXXX"):
                if frame.desc == "BRAINZPOD_KEY" and frame.text:
                    key = str(frame.text[0])
            return {
                "title": str(audio.get("TIT2") or ""),
                "artist": str(audio.get("TPE1") or ""),
                "album": str(audio.get("TALB") or ""),
                "album_artist": str(audio.get("TPE2") or ""),
                "track_number": _first_int(audio.get("TRCK")),
                "duration": float(MP3(path).info.length or 0),
                "key": key,
            }
        if suffix in (".m4a", ".mp4"):
            audio = MP4(path)
            key = None
            values = audio.get("----:com.apple.iTunes:BRAINZPOD_KEY")
            if values:
                key = values[0].decode("utf-8", "ignore")
            trkn = audio.get("trkn") or []
            return {
                "title": _first_text(audio.get("\xa9nam")),
                "artist": _first_text(audio.get("\xa9ART")),
                "album": _first_text(audio.get("\xa9alb")),
                "album_artist": _first_text(audio.get("aART")),
                "track_number": trkn[0][0] if trkn else 0,
                "duration": float(audio.info.length or 0),
                "key": key,
            }
    except Exception:
        return {}
    return {}


def _fuzzy_same(left, right):
    if clean_str(left.get("title")) != clean_str(right.get("title")):
        return False
    if clean_str(left.get("artist")) != clean_str(right.get("artist")):
        return False
    ld = float(left.get("duration") or 0)
    rd = float(right.get("duration") or 0)
    return not (ld and rd) or abs(ld - rd) <= 3


def is_delivered(track):
    """True when this recording was already imported/delivered once.

    Kept separately from ``tracks`` so it survives permanent pruning: deleting
    local files must not make a future playlist download/re-add the song that
    is already on the iPod.
    """
    manifest = load_library()
    delivered = manifest.get("delivered") or {}
    key = track.get("_key") or track_key(track)
    if key in delivered:
        return True
    for record in delivered.values():
        if _fuzzy_same(track, record):
            return True
    # Backfill: tracks imported before the delivered history existed.
    for record in manifest["tracks"].values():
        if record.get("itunes_persistent_id") and _fuzzy_same(track, record):
            return True
    return False


def mark_delivered(manifest, key, record):
    delivered = manifest.setdefault("delivered", {})
    delivered[key] = {
        "title": record.get("title") or "",
        "artist": record.get("artist") or "",
        "album": record.get("album") or "",
        "duration": float(record.get("duration") or 0),
        "itunes_persistent_id": record.get("itunes_persistent_id", ""),
    }


def find_local_key(track):
    """Manifest key of an existing local file for this recording, if any."""
    manifest = load_library()
    tracks = manifest["tracks"]
    key = track.get("_key") or track_key(track)
    ordered = [key] if key in tracks else []
    if not any((MUSIC_DIR / tracks[k]["path"]).exists() for k in ordered):
        for candidate, record in tracks.items():
            if candidate not in ordered and _fuzzy_same(track, record):
                ordered.append(candidate)
                break
    for candidate in ordered:
        record = tracks.get(candidate)
        if record and (MUSIC_DIR / record["path"]).exists():
            return candidate
    return None


def find_library_track(track):
    """Path of an existing canonical file for this recording, if any."""
    manifest = load_library()
    key = track.get("_key") or track_key(track)
    record = manifest["tracks"].get(key)
    if record:
        path = MUSIC_DIR / record["path"]
        if path.exists():
            return path
    for record in manifest["tracks"].values():
        if _fuzzy_same(track, record):
            path = MUSIC_DIR / record["path"]
            if path.exists():
                return path
    return None


def _collision_name(dest, key):
    suffix = hashlib.sha1(key.encode("utf-8")).hexdigest()[:6]
    return dest.with_name(f"{dest.stem} [{suffix}]{dest.suffix}")


def library_destination(track, filename_stem=None):
    artist = sanitize(track.get("artist") or "Unknown Artist").strip() or "Unknown Artist"
    album = sanitize(track.get("album") or "").strip()
    track_number = int(track.get("track_number") or 0)
    if album and (filename_stem or track_number):
        album_artist = sanitize(track.get("album_artist") or artist).strip() or artist
        base = library_dir() / album_artist / album
        stem = sanitize(filename_stem or f"{track_number:02d} - {track.get('title')}")
    else:
        base = library_dir() / artist
        stem = sanitize(track.get("title") or "Untitled")
    dest = base / f"{stem}.mp3"

    key = track.get("_key") or track_key(track)
    manifest = load_library()
    record = manifest["tracks"].get(key)
    canonical = (MUSIC_DIR / record["path"]).resolve() if record else None
    if dest.exists() and (canonical is None or dest.resolve() != canonical):
        tags = read_track_tags(dest)
        if tags and _key_from_tags(tags) != key:
            dest = _collision_name(dest, key)
    return dest


def _key_from_tags(tags):
    return tags.get("key") or track_key(tags)


def _remap_playlist_key(old_key, new_key):
    for name, keys in load_playlists().items():
        if old_key in keys:
            save_playlist(name, [new_key if k == old_key else k for k in keys])


def register_track(track, path):
    with _STATE_LOCK:
        manifest = load_library()
        key = track.get("_key") or track_key(track)
        track["_key"] = key
        try:
            rel = str(path.relative_to(MUSIC_DIR))
        except ValueError:
            rel = str(path)

        # Keep exactly one manifest record per file/recording: a track first seen
        # under a text key and later resolved to a Spotify id must not exist twice.
        for other_key, other in list(manifest["tracks"].items()):
            if other_key == key:
                continue
            try:
                same_path = (MUSIC_DIR / other["path"]).resolve() == path.resolve()
            except Exception:
                same_path = False
            if same_path or _fuzzy_same(track, other):
                del manifest["tracks"][other_key]
                _remap_playlist_key(other_key, key)

        previous = manifest["tracks"].get(key) or {}
        manifest["tracks"][key] = {
            "path": rel,
            "title": track.get("title") or "",
            "artist": track.get("artist") or "",
            "album": track.get("album") or "",
            "duration": float(track.get("duration") or 0),
            "itunes_persistent_id": previous.get("itunes_persistent_id", ""),
        }
        save_library(manifest)
    return key


def add_to_playlist(name, key):
    with _STATE_LOCK:
        keys = load_playlists().get(name, [])
        if key not in keys:
            keys.append(key)
        save_playlist(name, keys)


def _audio_duration(path):
    try:
        suffix = path.suffix.lower()
        if suffix == ".mp3":
            return float(MP3(path).info.length or 0)
        if suffix in (".m4a", ".mp4"):
            return float(MP4(path).info.length or 0)
    except Exception:
        pass
    return 0.0


def _duration_ok(actual, expected):
    """Reject previews/Shorts/truncated files when the expected length is known."""
    if not expected or not actual:
        return True
    return (expected * 0.75) <= actual <= (expected * 1.25 + 5)


_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")


def _detect_leading_silence(path):
    """Seconds of silence at the very start of the file (0.0 when none).

    A leading gap shifts every lyric timestamp; 5s of silence is the offset
    that made synced lyrics look broken, so only silence that begins at ~0 and
    lasts at least a second is reported.
    """
    path = Path(path)
    if not path.is_file():
        return 0.0

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i", str(path),
        "-af", "silencedetect=noise=-50dB:d=1.5",
        "-f", "null",
        "-",
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=120,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return 0.0

    stderr = result.stderr
    if not isinstance(stderr, str) or not stderr:
        return 0.0

    starts = [float(m.group(1)) for m in _SILENCE_START_RE.finditer(stderr)]
    ends = [float(m.group(1)) for m in _SILENCE_END_RE.finditer(stderr)]
    if not starts or not ends:
        return 0.0

    start, end = starts[0], ends[0]
    # "At ~0" absorbs codec priming/timestamp rounding at the file start.
    if start > 0.25 or end <= start:
        return 0.0
    if (end - start) < 1.0:
        return 0.0
    return end


def _restore_stream_copy_tags(original, new_path):
    """Reattach frames a stream-copy trim dropped (USLT/APIC/TXXX, ©lyr...)."""
    suffix = new_path.suffix.lower()
    if suffix == ".mp3":
        try:
            new_tags = ID3(new_path)
        except Exception:
            new_tags = ID3()
        changed = False
        for frame in original.values():
            try:
                if frame.FrameID not in new_tags:
                    new_tags.add(frame)
                    changed = True
            except Exception:
                continue
        if changed:
            try:
                new_tags.save(new_path)
            except Exception:
                pass
        return

    if suffix in (".m4a", ".mp4"):
        try:
            new_tags = MP4(new_path)
        except Exception:
            return
        changed = False
        for key, value in original.items():
            if key not in new_tags:
                try:
                    new_tags[key] = value
                    changed = True
                except Exception:
                    continue
        if changed:
            try:
                new_tags.save()
            except Exception:
                pass


def _trim_leading_silence(path):
    """Stream-copy away leading silence; return seconds trimmed (0 when none)."""
    path = Path(path)
    if not path.is_file():
        return 0.0

    original_duration = _audio_duration(path)
    # Short files (jingles, interludes) and unknown lengths are left untouched.
    if original_duration < 30:
        return 0.0

    detected = _detect_leading_silence(path)
    if detected < 1.0 or detected > 30.0:
        return 0.0

    suffix = path.suffix
    tmp = path.with_name(f"{path.stem}.trim{suffix}")
    tmp.unlink(missing_ok=True)

    original_tags = None
    if suffix.lower() == ".mp3":
        try:
            original_tags = ID3(path)
        except Exception:
            original_tags = None
    elif suffix.lower() in (".m4a", ".mp4"):
        try:
            original_tags = MP4(path)
        except Exception:
            original_tags = None

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-nostats",
        "-ss", f"{detected:.3f}",
        "-i", str(path),
        "-c", "copy",
        "-map_metadata", "0",
        str(tmp),
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=180,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        tmp.unlink(missing_ok=True)
        return 0.0

    if result.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return 0.0

    new_duration = _audio_duration(tmp)
    expected_duration = original_duration - detected
    if new_duration <= 0 or abs(new_duration - expected_duration) > 2.0:
        tmp.unlink(missing_ok=True)
        return 0.0

    if original_tags is not None:
        _restore_stream_copy_tags(original_tags, tmp)

    # Windows indexers/antivirus can hold the target briefly; retry the swap.
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            break
        except OSError:
            time.sleep(0.2 * (attempt + 1))
    else:
        tmp.unlink(missing_ok=True)
        return 0.0

    return detected


def _trim_and_update_duration(track, path, source="download"):
    """Trim leading silence and keep library.json's duration in sync."""
    trimmed = _trim_leading_silence(path)
    if trimmed <= 0:
        return 0.0
    new_duration = _audio_duration(path)
    if new_duration > 0:
        track["duration"] = new_duration
    console.print(
        f"  [info]Trimmed {trimmed:.2f}s of leading silence from {source} file "
        f"(new duration {new_duration:.1f}s).[/info]"
    )
    return trimmed


_shazam_unavailable_logged = False


def _log_shazam_unavailable(message):
    global _shazam_unavailable_logged
    if _shazam_unavailable_logged:
        return
    _shazam_unavailable_logged = True
    console.print(f"  [dim]{message}[/dim]")


def _make_shazam(Shazam):
    """Build a Shazam client with a bounded retry policy when shazamio allows it.

    Returns ``(shazam, http_client)``. shazamio only closes clients it built
    itself (``Shazam.close()`` is a no-op for an injected ``http_client``), so
    the caller owns and must close ``http_client``. ``http_client`` is ``None``
    when the default client is used (Shazam then owns it).
    """
    try:
        from shazamio.client import HTTPClient
        from aiohttp_retry import ExponentialRetry
        client = HTTPClient(retry_options=ExponentialRetry(
            attempts=2, start_timeout=0.5, max_timeout=2,
            statuses={500, 502, 503, 504, 429},
        ))
        return Shazam(http_client=client), client
    except Exception:
        return Shazam(), None


def _has_non_latin(text):
    return any(ord(ch) > 0x024F for ch in (text or ""))


def _verify_audio_identity(path, title, artist):
    """Fingerprint the file with Shazam: True/False, or None when it can't tell.

    Catches mislabeled downloads (a B-side tagged as the single). Optional by
    design: a missing package, offline machine, or Shazam outage yields None and
    never blocks the pipeline.
    """
    if not VERIFY_DOWNLOADS:
        return None
    # Shazam frequently returns romanized/translated metadata for non-Latin
    # songs (e.g. 槇原敬之 -> Noriyuki Makihara), which would falsely reject a
    # correct download; treat those as inconclusive.
    if _has_non_latin(title) or _has_non_latin(artist):
        return None

    path = Path(path)
    try:
        if not path.is_file() or path.stat().st_size < 32768:
            return None
    except OSError:
        return None
    if not (title or artist):
        return None

    try:
        from shazamio import Shazam
    except Exception:
        _log_shazam_unavailable("shazamio not installed; skipping fingerprint verification.")
        return None

    try:
        loop = asyncio.new_event_loop()
        try:
            # shazamio defaults to 20 retries with 60s backoff (~12 min on a
            # 503). Cap both the retry count and the whole recognition so a
            # Shazam outage costs seconds, not minutes.
            shazam, http_client = _make_shazam(Shazam)
            try:
                result = loop.run_until_complete(
                    asyncio.wait_for(shazam.recognize(str(path)),
                                     timeout=SHAZAM_TIMEOUT))
            except asyncio.TimeoutError:
                _log_shazam_unavailable(
                    f"Shazam verification timed out after {SHAZAM_TIMEOUT:.0f}s; skipping.")
                return None
            finally:
                # shazamio keeps an aiohttp client open; release it on this loop.
                try:
                    loop.run_until_complete(
                        asyncio.wait_for(shazam.close(), timeout=2))
                except Exception:
                    pass
                # An injected HTTPClient is not owned by Shazam, so close it
                # ourselves or aiohttp reports an unclosed session at exit.
                if http_client is not None:
                    try:
                        loop.run_until_complete(
                            asyncio.wait_for(http_client.close(), timeout=2))
                    except Exception:
                        pass
        finally:
            loop.close()
    except Exception:
        return None

    if not isinstance(result, dict):
        return None
    matched = result.get("track") or {}
    heard_title = str(matched.get("title") or "").strip()
    heard_artist = str(matched.get("subtitle") or "").strip()
    if not heard_title:
        return None
    if _has_non_latin(heard_title) or _has_non_latin(heard_artist):
        return None

    if title and not titles_match(title, heard_title):
        return False
    if artist and heard_artist and not artists_match(artist, heard_artist):
        return False
    return True


def download_song(track, outdir=None, filename_stem=None, playlist=None):
    artist = track.get("artist", "").strip()
    title = track.get("title", "").strip()
    expected_duration = track.get("duration", 0) or 0
    track["_key"] = track.get("_key") or track_key(track)

    def _done(path):
        register_track(track, path)
        if playlist:
            add_to_playlist(playlist, track["_key"])
        return path

    existing = find_library_track(track)
    if existing:
        console.print(f"  [dim]Already in library:[/dim] {existing.name}")
        return _done(existing)

    final_mp3 = library_destination(track, filename_stem)
    final_mp3.parent.mkdir(parents=True, exist_ok=True)
    if final_mp3.exists():
        tags = read_track_tags(final_mp3)
        if tags and _fuzzy_same(track, tags):
            console.print(f"  [dim]Adopting existing file:[/dim] {final_mp3.name}")
            return _done(final_mp3)
        final_mp3 = _collision_name(final_mp3, track["_key"])
        final_mp3.parent.mkdir(parents=True, exist_ok=True)

    # 1. Reuse the match enrich_metadata already verified, else search JioSaavn.
    saavn_result = track.get("_saavn")
    if not (saavn_result and saavn_result.get("encrypted_media_url")):
        saavn_result = None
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

        # JioSaavn ships its own cover; use it when iTunes had no match, so the
        # MP3 never ends up without artwork.
        if not track.get("cover_url"):
            image = saavn_result.get("image") or ""
            if image:
                track["cover_url"] = re.sub(r"\d+x\d+", "500x500", image)

        # iTunes is missing some regional releases entirely (e.g. Bad Bunny's
        # "Yonaguni" in the IN store); the verified JioSaavn match still knows
        # the album.
        if not track.get("album"):
            album = html.unescape(saavn_result.get("album") or "").strip()
            if album:
                track["album"] = album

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
                errors="ignore",
                creationflags=_NO_WINDOW,
            )

            if result.returncode == 0 and final_mp3.exists():
                actual = _audio_duration(final_mp3)
                if not _duration_ok(actual, expected_duration):
                    console.print(
                        f"  [warning]Downloaded {actual:.0f}s vs expected "
                        f"{float(expected_duration):.0f}s; rejecting and falling back.[/warning]"
                    )
                    final_mp3.unlink(missing_ok=True)
                else:
                    verdict = _verify_audio_identity(final_mp3, title, artist)
                    if verdict is False:
                        console.print(
                            f"  [warning]JioSaavn audio does not match "
                            f"{artist} - {title}; discarding and falling back.[/warning]"
                        )
                        final_mp3.unlink(missing_ok=True)
                    else:
                        _trim_and_update_duration(track, final_mp3, source="JioSaavn")
                        return _done(final_mp3)
            else:
                console.print("  [warning]JioSaavn download failed, falling back to yt-dlp[/warning]")
        except Exception as e:
            console.print(f"  [danger]JioSaavn processing failed:[/danger] {e}")
            console.print("  [warning]Falling back to yt-dlp[/warning]")
    else:
        if expected_duration > 0:
            console.print("  [warning]No matching artist/track found on JioSaavn. Falling back to yt-dlp.[/warning]")

    # 3. Fallback to yt-dlp (YouTube)
    blocked = [
        marker for marker in (
            "instrumental", "karaoke", "cover", "tribute", "made famous",
            "nightcore", "slowed", "reverb", "sped up", "speed up", "8d",
            "bass boosted", "acoustic", "live", "demo", "remix",
            "b-side", "b side",
        )
        if marker not in (title or "").lower()
    ]
    match_filters = []
    if blocked:
        match_filters.append("title !~= (?i)(" + "|".join(blocked) + ")")
    if expected_duration:
        # Keep the search from selecting Shorts/previews/1-hour edits.
        low = max(10, expected_duration * 0.75)
        high = expected_duration * 1.25 + 5
        match_filters.append(f"duration >= {low:.0f}")
        match_filters.append(f"duration <= {high:.0f}")
    match_filter = " & ".join(match_filters) if match_filters else None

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
            *_ytdlp_cookie_args(),
            # Let yt-dlp fetch the current JS challenge solver; the bundled one
            # goes stale and produces "addOnDisposeCallback" errors.
            "--remote-components",
            "ejs:github",
            # Search several results and skip karaoke/instrumental/cover/
            # slowed re-uploads instead of blindly taking the first hit.
            *(["--match-filter", match_filter] if match_filter else []),
            "--max-downloads",
            "1",
            # Save the video thumbnail next to the MP3; embed_metadata picks it
            # up when iTunes/JioSaavn gave us no cover.
            "--write-thumbnail",
            "--convert-thumbnails",
            "jpg",
            "--output",
            str(final_mp3.parent / f"{final_mp3.stem.replace('%', '%%')}.%(ext)s"),
        ]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=_NO_WINDOW,
        )

    yt_query = f"{title} {artist} official audio" if (artist and artist.lower() not in title.lower()) else f"{title} official audio"
    console.print(f"  [info]Searching YouTube:[/info] {yt_query}")

    result = _run_ytdlp_audio(f"ytsearch10:{yt_query}")
    # --max-downloads exits 101 by design once the first match is saved, so the
    # produced MP3 (not the exit code) is the success signal.
    if final_mp3.exists():
        actual = _audio_duration(final_mp3)
        if _duration_ok(actual, expected_duration):
            if _verify_audio_identity(final_mp3, title, artist) is False:
                console.print(
                    f"  [warning]YouTube audio does not match "
                    f"{artist} - {title}; deleting.[/warning]"
                )
                final_mp3.unlink(missing_ok=True)
                return None
            _trim_and_update_duration(track, final_mp3, source="YouTube")
            _attach_ytdlp_thumbnail(track, final_mp3.parent, final_mp3.stem)
            return _done(final_mp3)
        console.print(
            f"  [warning]YouTube file is {actual:.0f}s vs expected "
            f"{float(expected_duration):.0f}s; rejecting.[/warning]"
        )
        final_mp3.unlink(missing_ok=True)

    if track.get("youtube_url"):
        console.print(f"  [warning]YouTube search failed, trying Last.fm playlink:[/warning] {track['youtube_url']}")
        result = _run_ytdlp_audio(track["youtube_url"])
        if final_mp3.exists():
            actual = _audio_duration(final_mp3)
            if _duration_ok(actual, expected_duration):
                if _verify_audio_identity(final_mp3, title, artist) is False:
                    console.print(
                        f"  [warning]YouTube playlink audio does not match "
                        f"{artist} - {title}; deleting.[/warning]"
                    )
                    final_mp3.unlink(missing_ok=True)
                    return None
                _trim_and_update_duration(track, final_mp3, source="YouTube")
                _attach_ytdlp_thumbnail(track, final_mp3.parent, final_mp3.stem)
                return _done(final_mp3)
            console.print(
                f"  [warning]Playlink file is {actual:.0f}s vs expected "
                f"{float(expected_duration):.0f}s; rejecting.[/warning]"
            )
            final_mp3.unlink(missing_ok=True)

    if result.returncode != 0:
        print("yt-dlp failed")
        print(result.stderr[:1000])
        return None

    print("MP3 not found after download")
    return None


def _attach_ytdlp_thumbnail(track, outdir, safe_name):
    """Use the thumbnail yt-dlp just wrote if we have no cover URL yet."""
    thumb = outdir / f"{safe_name}.jpg"
    if not thumb.exists() or thumb.stat().st_size == 0:
        return
    if track.get("cover_url") or track.get("cover_url_fallback"):
        # iTunes/JioSaavn/Last.fm already supplied artwork; don't leave the JPEG around.
        thumb.unlink(missing_ok=True)
        return
    track["cover_url"] = str(thumb)


_LRC_META_RE = re.compile(r"^\[(?:ar|ti|al|au|by|length|re|ve|offset):.*\]$", re.IGNORECASE)
_LRC_TIME_RE = re.compile(r"\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]")
_LRC_WORD_RE = re.compile(r"<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>")


def normalize_lyrics(text):
    """Normalize line endings and collapse excess blank lines in plain lyrics."""
    if not text:
        return None
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    return normalized or None


def strip_lrc_timestamps(text):
    """Convert synced LRC text to clean plain lyrics by stripping metadata tags and timestamps."""
    if not text:
        return None
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _LRC_META_RE.match(line.strip()):
            continue
        cleaned = _LRC_WORD_RE.sub("", _LRC_TIME_RE.sub("", line)).strip()
        lines.append(cleaned)
    return normalize_lyrics("\n".join(lines))


def _has_lrc_timestamps(text):
    """True when at least two lines carry a real [mm:ss.xx] timing."""
    if not text:
        return False
    timed_lines = 0
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if _LRC_META_RE.match(stripped):
            continue
        if _LRC_TIME_RE.match(stripped):
            timed_lines += 1
            if timed_lines >= 2:
                return True
    return False


def _extract_lrclib_lyrics(item):
    if not item or item.get("instrumental"):
        return None
    synced = item.get("syncedLyrics")
    if _has_lrc_timestamps(synced):
        # Keep the timestamps so Ecoute can scroll them; do not strip LRC.
        return synced
    plain = normalize_lyrics(item.get("plainLyrics"))
    if plain:
        return plain
    return strip_lrc_timestamps(synced)


def _primary_artist(artist):
    if not artist:
        return ""
    return re.split(r"\s*(?:,|&|\bfeat\.?|\bft\.?)\s*", artist, maxsplit=1, flags=re.IGNORECASE)[0].strip()


def _select_lrclib_candidate(results, title, artist, album="", duration=0):
    if not isinstance(results, list):
        return None
    candidates = []
    alb_norm = clean_str(album)
    for item in results:
        cand_title = item.get("trackName", "")
        cand_artist = item.get("artistName", "")
        if not titles_match(title, cand_title):
            continue
        if artist and not artists_match(artist, cand_artist):
            continue
        dur = item.get("duration") or 0
        dur_diff = abs(dur - duration) if (duration and dur) else 0
        if duration and dur and dur_diff > 20:
            continue
        text = _extract_lrclib_lyrics(item)
        if not text:
            continue
        score = 100 - dur_diff
        if (item.get("plainLyrics") or "").strip():
            score += 5
        if alb_norm and alb_norm in clean_str(item.get("albumName", "")):
            score += 5
        candidates.append((score, text))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _fetch_lrclib_lyrics(title, artist, album="", duration=0):
    try:
        if artist:
            params = {"track_name": title, "artist_name": artist}
            if album:
                params["album_name"] = album
            if duration and duration > 0:
                params["duration"] = int(round(duration))

            r = requests.get("https://lrclib.net/api/get", params=params, headers=HEADERS, timeout=8)
            if r.status_code == 200:
                data = r.json()
                if data.get("instrumental"):
                    return None, True
                text = _extract_lrclib_lyrics(data)
                if text:
                    return text, False

        search_queries = [{"q": f"{title} {artist}".strip()}]
        primary = _primary_artist(artist)
        if primary and primary != artist:
            search_queries.append({"track_name": title, "artist_name": primary})
            search_queries.append({"track_name": title})

        for query_params in search_queries:
            r = requests.get("https://lrclib.net/api/search", params=query_params, headers=HEADERS, timeout=8)
            if r.status_code == 200:
                text = _select_lrclib_candidate(r.json(), title, artist, album=album, duration=duration)
                if text:
                    return text, False
    except (requests.RequestException, ValueError, TypeError):
        return None, False

    return None, False


def _fetch_lyrics_ovh(artist, title):
    if not artist or not title:
        return None

    title_candidates = [title]
    base_title = re.sub(r"\s*(\([^)]*\)|\[[^\]]*\])", "", title).strip()
    if base_title and base_title != title:
        title_candidates.append(base_title)

    artist_candidates = [artist]
    primary_artist = _primary_artist(artist)
    if primary_artist and primary_artist != artist:
        artist_candidates.append(primary_artist)

    for cand_artist in artist_candidates:
        for cand_title in title_candidates:
            url = f"https://api.lyrics.ovh/v1/{quote(cand_artist, safe='')}/{quote(cand_title, safe='')}"
            try:
                r = requests.get(url, headers=HEADERS, timeout=8)
                if r.status_code == 200:
                    text = normalize_lyrics(r.json().get("lyrics"))
                    if text:
                        return text
                elif r.status_code != 404:
                    return None
            except (requests.RequestException, ValueError, TypeError):
                return None

    return None


def fetch_lyrics(track):
    """Fetch plain lyrics from LRCLIB (primary) with lyrics.ovh fallback."""
    title = (track.get("title") or "").strip()
    artist = (track.get("artist") or "").strip()
    album = (track.get("album") or "").strip()
    duration = track.get("duration") or 0

    if not title:
        return None

    lyrics, is_instrumental = _fetch_lrclib_lyrics(title, artist, album=album, duration=duration)
    if is_instrumental:
        return None
    if lyrics:
        return lyrics

    return _fetch_lyrics_ovh(artist, title)


def has_embedded_lyrics(file_path):
    """Return True if the MP3 or MP4 file already contains non-empty embedded lyrics."""
    file_str = str(file_path).lower()
    if file_str.endswith(".mp4") or file_str.endswith(".m4a"):
        try:
            mp4 = MP4(file_path)
            vals = mp4.get("\xa9lyr") or []
            return any(str(v).strip() for v in vals)
        except Exception:
            return False

    try:
        tags = ID3(file_path)
        return any(str(getattr(frame, "text", frame)).strip() for frame in tags.getall("USLT"))
    except Exception:
        return False


def _read_embedded_lyrics(path):
    """Non-empty embedded lyric strings for a library file ([] when none)."""
    path = Path(path)
    suffix = path.suffix.lower()
    texts = []
    try:
        if suffix in (".m4a", ".mp4"):
            for value in MP4(path).get("\xa9lyr") or []:
                text = str(value).strip()
                if text:
                    texts.append(text)
            return texts
        for frame in ID3(path).getall("USLT"):
            text = str(getattr(frame, "text", frame)).strip()
            if text:
                texts.append(text)
    except Exception:
        return []
    return texts


def _has_embedded_lrc(path):
    """True when the file already carries synced LRC lyrics (2+ timed lines)."""
    return any(_has_lrc_timestamps(text) for text in _read_embedded_lyrics(path))


def _read_cover(url_or_path):
    """Bytes from an artwork URL, or from a local file yt-dlp wrote.

    A local file is removed once read so the music folder isn't left with a
    stray .jpg next to the MP3.
    """
    value = str(url_or_path)
    if value.startswith(("http://", "https://")):
        resp = requests.get(value, timeout=20)
        resp.raise_for_status()
        return resp.content
    path = Path(value)
    data = path.read_bytes()
    path.unlink(missing_ok=True)
    return data


def _apply_lyrics_tag(audio, file_str, lyrics):
    """Write lyrics into an already-loaded MP3/MP4 tag object."""
    if file_str.endswith(".mp4") or file_str.endswith(".m4a"):
        audio["\xa9lyr"] = [lyrics]
    else:
        audio.delall("USLT")
        audio.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))


def _write_lyrics_tag(path, lyrics):
    """Embed lyrics into a library file; False when the tag can't be written."""
    path = Path(path)
    file_str = str(path).lower()
    try:
        audio = MP4(path) if file_str.endswith((".mp4", ".m4a")) else ID3(path)
    except Exception:
        return False
    _apply_lyrics_tag(audio, file_str, lyrics)
    try:
        if file_str.endswith((".mp4", ".m4a")):
            audio.save()
        else:
            audio.save(path)
    except Exception:
        return False
    return True


def embed_metadata(file_path, track, embed_lyrics=EMBED_LYRICS):
    cover_url = track.get("cover_url") or track.get("cover_url_fallback")
    lyrics = normalize_lyrics(track.get("lyrics"))
    if not lyrics and embed_lyrics and not has_embedded_lyrics(file_path):
        console.print("  [info]Fetching lyrics...[/info]")
        lyrics = fetch_lyrics(track)
        if lyrics:
            console.print("  [success]Embedded lyrics found.[/success]")
        else:
            console.print("  [dim]Lyrics not found.[/dim]")

    file_str = str(file_path).lower()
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
        if track.get("track_number"):
            audio["trkn"] = [(int(track["track_number"]), int(track.get("track_count") or 0))]
        if track.get("disc_number"):
            audio["disk"] = [(int(track["disc_number"]), int(track.get("disc_count") or 0))]
        if lyrics:
            _apply_lyrics_tag(audio, file_str, lyrics)

        key_value = track.get("_key") or track_key(track)
        audio["----:com.apple.iTunes:BRAINZPOD_KEY"] = [key_value.encode("utf-8")]

        if cover_url:
            try:
                img = _read_cover(cover_url)
                covr_fmt = MP4Cover.FORMAT_PNG if str(cover_url).lower().endswith(".png") else MP4Cover.FORMAT_JPEG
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
    audio.delall("TRCK")
    audio.delall("TPOS")

    title = track.get("title", "")
    artist = track.get("artist", "")

    if title:
        audio.add(TIT2(encoding=3, text=title))

    if artist:
        audio.add(TPE1(encoding=3, text=artist))

    album_artist = track.get("album_artist", artist)
    if album_artist:
        audio.add(TPE2(encoding=3, text=album_artist))

    if track.get("album"):
        audio.add(TALB(encoding=3, text=track["album"]))

    if track.get("genre"):
        audio.add(TCON(encoding=3, text=track["genre"]))

    if track.get("year"):
        audio.add(TYER(encoding=3, text=str(track["year"])))

    if track.get("track_number"):
        trck_text = (
            f"{int(track['track_number'])}/{int(track['track_count'])}"
            if track.get("track_count")
            else str(int(track["track_number"]))
        )
        audio.add(TRCK(encoding=3, text=trck_text))

    if track.get("disc_number"):
        tpos_text = (
            f"{int(track['disc_number'])}/{int(track['disc_count'])}"
            if track.get("disc_count")
            else str(int(track["disc_number"]))
        )
        audio.add(TPOS(encoding=3, text=tpos_text))

    if lyrics:
        _apply_lyrics_tag(audio, file_str, lyrics)

    key_value = track.get("_key") or track_key(track)
    audio.delall("TXXX:BRAINZPOD_KEY")
    audio.add(TXXX(encoding=3, desc="BRAINZPOD_KEY", text=key_value))

    if cover_url:
        try:
            img = _read_cover(cover_url)
            audio.delall("APIC")
            audio.add(
                APIC(
                    encoding=3,
                    mime="image/png" if str(cover_url).lower().endswith(".png") else "image/jpeg",
                    type=3,
                    desc="Cover",
                    data=img
                )
            )
        except Exception as e:
            print("Cover art failed:", e)

    audio.save(file_path)


def _library_audio_files():
    root = library_dir()
    if not root.exists():
        return []
    return sorted(
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".mp3", ".m4a", ".mp4")
    )


def _find_library_file_by_title(title):
    """Path of an existing library file whose title matches exactly (case-insensitive)."""
    wanted = (title or "").strip().casefold()
    if not wanted:
        return None
    seen = set()
    for record in load_library()["tracks"].values():
        path = MUSIC_DIR / (record.get("path") or "")
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        if (record.get("title") or "").strip().casefold() == wanted:
            return path
    for path in _library_audio_files():
        if path in seen:
            continue
        tags = read_track_tags(path)
        if (tags.get("title") or "").strip().casefold() == wanted:
            return path
    return None


def refresh_lyrics(title):
    """Re-fetch and re-embed lyrics for one existing library file, no download."""
    path = _find_library_file_by_title(title)
    if not path:
        console.print(f"[danger]No library track titled '{title}'.[/danger]")
        return False

    tags = read_track_tags(path)
    track = {
        "title": tags.get("title") or title,
        "artist": tags.get("artist") or "",
        "album": tags.get("album") or "",
        "duration": tags.get("duration") or 0,
    }

    console.print(
        f"  [info]Fetching lyrics for {track['artist']} - {track['title']}...[/info]"
    )
    lyrics = fetch_lyrics(track)
    if not lyrics:
        console.print("  [dim]Lyrics not found.[/dim]")
        return False

    if not _write_lyrics_tag(path, lyrics):
        console.print("[danger]Could not load audio tags[/danger]")
        return False

    kind = "synced" if _has_lrc_timestamps(lyrics) else "plain"
    console.print(f"  [success]Embedded {kind} lyrics into {path.name}.[/success]")
    return True


def refresh_all_lyrics(limit=0, dry_run=False):
    """Upgrade every library track to synced LRC lyrics where LRCLIB has them.

    Existing synced tags are never replaced, and a plain-text fetch is never
    written: the pass only adds timestamps, so a second run is a no-op.
    """
    manifest = load_library()
    updated = skipped = failed = 0
    seen_paths = set()
    candidates = 0

    for record in manifest["tracks"].values():
        raw_path = str(record.get("path") or "").strip()
        path = MUSIC_DIR / raw_path if raw_path else None
        if not path or not path.is_file():
            skipped += 1
            continue
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)

        if limit and candidates >= limit:
            break
        candidates += 1

        title = record.get("title") or ""
        artist = record.get("artist") or ""
        label = f"{artist or '?'} - {title or path.stem}"

        if _has_embedded_lrc(path):
            console.print(f"  [dim]Synced lyrics already present:[/dim] {label}")
            skipped += 1
            continue

        track = {
            "title": title,
            "artist": artist,
            "album": record.get("album") or "",
            "duration": record.get("duration") or _audio_duration(path),
        }
        lyrics = fetch_lyrics(track)
        if not lyrics:
            console.print(f"  [dim]No lyrics found:[/dim] {label}")
            skipped += 1
            continue
        if not _has_lrc_timestamps(lyrics):
            console.print(f"  [dim]Only plain lyrics available, keeping tag:[/dim] {label}")
            skipped += 1
            continue

        if dry_run:
            console.print(f"  [info]Would embed synced lyrics:[/info] {label}")
            updated += 1
            continue

        if _write_lyrics_tag(path, lyrics):
            console.print(f"  [success]Embedded synced lyrics:[/success] {label}")
            updated += 1
        else:
            console.print(f"  [danger]Could not write lyrics:[/danger] {label}")
            failed += 1

    console.print(
        f"[success]Lyrics refresh:[/success] updated={updated} skipped={skipped} "
        f"failed={failed}" + (" [yellow](dry run)[/yellow]" if dry_run else "")
    )
    return {"updated": updated, "skipped": skipped, "failed": failed}


def download_single_song(query, embed_lyrics=EMBED_LYRICS):
    track = {
        "artist": "",
        "title": query
    }

    parts = query.split(" - ", 1)

    if len(parts) == 2:
        track["artist"] = parts[0]
        track["title"] = parts[1]

    track = enrich_metadata(track)

    mp3 = download_song(track)

    if mp3:
        embed_metadata(mp3, track, embed_lyrics=embed_lyrics)
        console.print("[success]Finished single download![/success] 🎉")
        auto_import()

def _album_file_stem(track):
    if not track.get("track_number"):
        return None
    return format_album_filename(
        track["title"],
        int(track["track_number"]),
        track_count=int(track.get("track_count") or 0) or None,
        disc_number=int(track.get("disc_number") or 1),
        disc_count=int(track.get("disc_count") or 1),
    )


def _clamp_workers(value):
    try:
        return max(1, min(int(value), 8))
    except (TypeError, ValueError):
        return 3


def download_tracks_parallel(tracks, process_track, workers=None):
    """Run ``process_track(idx, track)`` with up to ``workers`` in flight.

    Returns results in input order. ``None`` marks a track that failed or
    was skipped. A worker hitting an exception does not abort the batch.
    ``workers=1`` runs strictly sequentially, exactly like the old loop.
    """
    if workers is None:
        workers = RUN_WORKERS if RUN_WORKERS is not None else CONFIG.get("download_workers", 3)
    workers = _clamp_workers(workers)
    if not tracks:
        return []

    def run(item):
        idx, track = item
        try:
            return process_track(idx, track)
        except Exception as exc:
            label = ""
            if isinstance(track, dict):
                label = f" {track.get('artist', '')} - {track.get('title', '')}"
            console.print(
                f"[warning][{idx}]{label} failed: {exc}[/warning]")
            return None

    if workers == 1 or len(tracks) == 1:
        return [run((idx, track)) for idx, track in enumerate(tracks, start=1)]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run, (idx, track))
                   for idx, track in enumerate(tracks, start=1)]
        return [f.result() for f in futures]


def _download_album_tracks(tracks, embed_lyrics):
    def process(idx, track):
        console.print(
            f"[bold blue][{idx}/{len(tracks)}][/bold blue] "
            f"[bold white]{track['artist']}[/bold white] - [dim]{track['title']}[/dim]"
        )
        mp3 = download_song(track, filename_stem=_album_file_stem(track))
        if mp3:
            embed_metadata(mp3, track, embed_lyrics=embed_lyrics)
        return mp3

    download_tracks_parallel(tracks, process)


def download_album(album_name, embed_lyrics=EMBED_LYRICS):
    console.print(f"\n[bold magenta]Searching album:[/bold magenta] {album_name}")

    # Spotify has releases iTunes/Apple sometimes doesn't carry at all.
    spotify = fetch_spotify_album(album_name)
    if spotify:
        console.print(
            f"[success]Spotify album:[/success] {spotify['artist']} - "
            f"{spotify['name']} ({len(spotify['tracks'])} tracks)\n"
        )
        _download_album_tracks(spotify["tracks"], embed_lyrics)
        console.print("\n[success]Album finished![/success] 🎧")
        auto_import()
        return

    url = "https://itunes.apple.com/search"

    params = {
        "term": album_name,
        "entity": "album",
        "limit": 1
    }

    r = requests.get(url, params=params, timeout=20)

    data = r.json()

    if data.get("resultCount", 0) == 0 or not data.get("results"):
        print("Album not found")
        return

    album = data["results"][0]

    collection_id = album["collectionId"]

    lookup = requests.get(
        "https://itunes.apple.com/lookup",
        params={
            "id": collection_id,
            "entity": "song"
        },
        timeout=20
    ).json()

    results = lookup.get("results", [])
    if any(item.get("wrapperType") for item in results):
        raw_tracks = [
            item for item in results
            if item.get("wrapperType") == "track" and item.get("kind", "song") == "song"
        ]
    else:
        raw_tracks = results[1:]

    indexed_tracks = list(enumerate(raw_tracks, start=1))
    indexed_tracks.sort(
        key=lambda pair: (
            int(pair[1].get("discNumber") or 1),
            int(pair[1].get("trackNumber") or pair[0]),
            pair[0],
        )
    )
    raw_tracks = [pair[1] for pair in indexed_tracks]

    disc_count = max(
        [int(t.get("discCount") or 0) for t in raw_tracks]
        + [int(t.get("discNumber") or 1) for t in raw_tracks],
        default=1,
    )
    per_disc_counts = {}
    for t in raw_tracks:
        d = int(t.get("discNumber") or 1)
        per_disc_counts[d] = max(
            per_disc_counts.get(d, 0),
            int(t.get("trackCount") or 0),
            int(t.get("trackNumber") or 0),
        )

    console.print(f"[success]Tracks found:[/success] {len(raw_tracks)}\n")

    disc_seen = {}
    tracks = []
    for t in raw_tracks:
        disc_num = int(t.get("discNumber") or 1)
        disc_seen[disc_num] = disc_seen.get(disc_num, 0) + 1
        track_num = int(t.get("trackNumber") or disc_seen[disc_num])
        track_count = int(t.get("trackCount") or per_disc_counts.get(disc_num) or disc_seen[disc_num])
        cover = (
            t.get("artworkUrl100", "")
            .replace("100x100", "1000x1000")
        )
        tracks.append({
            "artist": t.get("artistName", ""),
            "title": t.get("trackName", ""),
            "album": t.get("collectionName", ""),
            "album_artist": album.get("artistName", "Various Artists"),
            "genre": t.get("primaryGenreName", ""),
            "year": t.get("releaseDate", "")[:4],
            "cover_url": cover,
            "duration": t.get("trackTimeMillis", 0) / 1000.0,
            "track_number": track_num,
            "track_count": track_count,
            "disc_number": disc_num,
            "disc_count": disc_count,
        })

    _download_album_tracks(tracks, embed_lyrics)
    console.print("\n[success]Album finished![/success] 🎧")
    auto_import()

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


def migrate_library(dry_run=False, delete_duplicates=True):
    """Move loose playlist folders/files into the canonical library.

    Idempotent: registered files are skipped, duplicates are deleted, and old
    folder names become playlist manifests.
    """
    library_dir().mkdir(parents=True, exist_ok=True)
    playlists_dir().mkdir(parents=True, exist_ok=True)
    manifest = load_library()
    registered_paths = {rec["path"] for rec in manifest["tracks"].values()}
    seen = dict(manifest["tracks"])
    playlist_keys = load_playlists()
    moved = deleted = skipped = 0
    old_dirs = set()

    media = [
        p for p in MUSIC_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in (".mp3", ".m4a", ".mp4")
    ]
    for path in media:
        try:
            rel = path.relative_to(MUSIC_DIR)
        except ValueError:
            continue
        top = rel.parts[0]
        if top in ("Manifest", "Playlists"):
            continue
        if str(rel) in registered_paths:
            continue

        tags = read_track_tags(path)
        if not tags:
            skipped += 1
            console.print(f"  [warning]Skipping unreadable file:[/warning] {rel}")
            continue
        inferred = not tags.get("title") or not tags.get("artist")
        if inferred:
            # Untagged files: derive what we can from the library path.
            if not tags.get("title"):
                tags["title"] = re.sub(r"^\d+\s*-\s*", "", path.stem)
            if not tags.get("artist") and len(rel.parts) >= 3 and rel.parts[0] == "Library":
                tags["artist"] = rel.parts[1]
                if len(rel.parts) >= 4 and not tags.get("album"):
                    tags["album"] = rel.parts[2]
        if not tags.get("title"):
            skipped += 1
            console.print(f"  [warning]Skipping untagged file:[/warning] {rel}")
            continue

        key = _key_from_tags(tags)
        tags["_key"] = key
        existing_key = key
        if key not in seen:
            existing_key = next((k for k, rec in seen.items() if _fuzzy_same(tags, rec)), key)
        existing = seen.get(existing_key)

        source = top if top != "Library" and len(rel.parts) > 1 else None
        if source:
            old_dirs.add(MUSIC_DIR / source)

        if existing and (dry_run or (MUSIC_DIR / existing["path"]).exists()):
            if delete_duplicates and path.resolve() != (MUSIC_DIR / existing["path"]).resolve():
                if not dry_run:
                    path.unlink()
                deleted += 1
                console.print(f"  [dim]Duplicate removed:[/dim] {rel}")
            if source:
                playlist_keys.setdefault(source, [])
                if existing_key not in playlist_keys[source]:
                    playlist_keys[source].append(existing_key)
            continue

        dest = library_destination(tags)
        if dry_run:
            console.print(f"  [dim]Would move:[/dim] {rel} -> {dest.relative_to(MUSIC_DIR)}")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.resolve() != path.resolve():
                if dest.exists() and dest.stat().st_size >= path.stat().st_size:
                    path.unlink()
                    console.print(f"  [dim]Kept larger copy:[/dim] {dest.relative_to(MUSIC_DIR)}")
                else:
                    if dest.exists():
                        dest.unlink()
                    shutil.move(str(path), str(dest))
                    console.print(f"  [info]Moved:[/info] {rel} -> {dest.relative_to(MUSIC_DIR)}")

        if not dry_run:
            register_track(tags, dest)
            if inferred:
                # Write the inferred tags so iTunes can read them too.
                embed_metadata(dest, tags, embed_lyrics=False)
            seen[key] = load_library()["tracks"][key]
        else:
            seen[key] = {
                "path": str(dest.relative_to(MUSIC_DIR)),
                "title": tags.get("title") or "",
                "artist": tags.get("artist") or "",
                "duration": float(tags.get("duration") or 0),
            }
        moved += 1

        if source:
            playlist_keys.setdefault(source, [])
            if key not in playlist_keys[source]:
                playlist_keys[source].append(key)

    if not dry_run:
        for name, keys in playlist_keys.items():
            save_playlist(name, keys)
        # Remove empty legacy playlist folders.
        for folder in sorted(old_dirs, key=lambda p: len(p.parts), reverse=True):
            for sub in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if sub.is_dir() and not any(sub.iterdir()):
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
            if folder.is_dir() and not any(folder.iterdir()):
                try:
                    folder.rmdir()
                except OSError:
                    pass

    console.print(
        f"[success]Library migration:[/success] moved={moved} "
        f"duplicates_deleted={deleted} skipped={skipped}"
        + (" [yellow](dry run)[/yellow]" if dry_run else "")
    )


def _itunes_id(track):
    """Stable identity for an iTunes track (PersistentID is not exposed via
    the Windows COM binding; TrackDatabaseID is)."""
    for attr in ("TrackDatabaseID", "trackID"):
        try:
            value = getattr(track, attr)
            if value:
                return str(value)
        except Exception:
            pass
    return ""


def _itunes_track_info(track):
    raw_duration = float(getattr(track, "Duration", 0) or 0)
    return {
        "persistent_id": _itunes_id(track),
        "name": str(getattr(track, "Name", "") or ""),
        "artist": str(getattr(track, "Artist", "") or ""),
        "album": str(getattr(track, "Album", "") or ""),
        # COM reports ms in most builds; the >10000 heuristic covers seconds.
        "duration": raw_duration / 1000.0 if raw_duration > 10000 else raw_duration,
        "location": str(getattr(track, "Location", "") or ""),
    }


def _itunes_playlist_id(playlist):
    try:
        value = getattr(playlist, "playlistID")
        if value:
            return str(value)
    except Exception:
        pass
    return _itunes_id(playlist)


def _list_user_playlists(source):
    """Fresh snapshot of user playlists: name, playlist id, member track ids."""
    out = []
    try:
        pls = source.Playlists
    except Exception:
        return out
    for i in range(1, pls.Count + 1):
        try:
            pl = pls.Item(i)
            if int(getattr(pl, "Kind", 0) or 0) != 2:
                continue
            ids = set()
            for j in range(1, pl.Tracks.Count + 1):
                ids.add(_itunes_id(pl.Tracks.Item(j)))
            out.append({
                "name": str(pl.Name),
                "playlist_id": _itunes_playlist_id(pl),
                "ids": ids,
            })
        except Exception:
            continue
    return out


def _find_user_playlist(source, playlist_id):
    try:
        pls = source.Playlists
    except Exception:
        return None
    for i in range(1, pls.Count + 1):
        try:
            pl = pls.Item(i)
            if int(getattr(pl, "Kind", 0) or 0) == 2 and _itunes_playlist_id(pl) == str(playlist_id):
                return pl
        except Exception:
            continue
    return None


def _delete_user_playlist(source, playlist_id):
    """Delete one playlist by id, re-fetching it first.

    iTunes COM invalidates every other playlist wrapper from the same snapshot
    after a delete, so callers must not reuse old playlist objects.
    """
    pl = _find_user_playlist(source, playlist_id)
    if pl is None:
        return True
    try:
        pl.Delete()
        return True
    except Exception as e:
        console.print(f"[warning]Could not delete playlist ({playlist_id}): {e}[/warning]")
        return False


def _fresh_library_entries(library):
    entries = []
    try:
        total = int(library.Tracks.Count)
    except Exception:
        return entries
    for i in range(1, total + 1):
        try:
            com = library.Tracks.Item(i)
            entries.append((com, _itunes_track_info(com)))
        except Exception:
            continue
    return entries


def _index_entries(entries):
    by_name = {}
    by_location = {}
    by_id = {}
    for com, info in entries:
        by_name.setdefault((clean_str(info["name"]), clean_str(info["artist"])), []).append((com, info))
        if info["location"]:
            try:
                by_location[str(Path(info["location"]).resolve()).lower()] = (com, info)
            except Exception:
                pass
        if info["persistent_id"]:
            by_id[info["persistent_id"]] = (com, info)
    return by_name, by_location, by_id


def _find_library_track_by_id(library, track_id):
    if not track_id:
        return None
    try:
        total = int(library.Tracks.Count)
    except Exception:
        return None
    for i in range(1, total + 1):
        try:
            com = library.Tracks.Item(i)
            if _itunes_id(com) == str(track_id):
                return com
        except Exception:
            continue
    return None


def _ensure_single_playlist(source, app, name):
    entries = [e for e in _list_user_playlists(source) if e["name"] == name]
    if len(entries) > 1:
        keep = max(entries, key=lambda e: len(e["ids"]))
        for entry in entries:
            if entry["playlist_id"] != keep["playlist_id"]:
                _delete_user_playlist(source, entry["playlist_id"])
        return _find_user_playlist(source, keep["playlist_id"])
    if entries:
        return _find_user_playlist(source, entries[0]["playlist_id"])
    try:
        return app.CreatePlaylist(name)
    except Exception:
        return None


def import_to_itunes(dry_run=False, delete_duplicates=True, delete_files=True, launch=True):
    """Idempotently add the canonical library + playlists to iTunes and merge
    duplicate library entries (keeping the canonical file)."""
    try:
        import win32com.client as win32
    except Exception:
        return {"error": "pywin32 is not installed"}
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass

    try:
        if not launch:
            # Dispatch launches iTunes when it isn't running; the watcher must
            # not do that, so check the process first.
            try:
                listing = subprocess.run(
                    ["tasklist", "/FI", "IMAGENAME eq iTunes.exe"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    creationflags=_NO_WINDOW,
                ).stdout.lower()
                if "itunes.exe" not in listing:
                    return {"error": "iTunes is not running"}
            except Exception:
                pass
        app = win32.Dispatch("iTunes.Application")
        library = app.LibraryPlaylist
        source = app.LibrarySource
    except Exception as e:
        return {"error": f"iTunes COM unavailable ({e})"}

    entries = _fresh_library_entries(library)

    # Drop library entries whose file we moved/deleted (e.g. migration renames).
    stale_removed = 0
    if delete_duplicates and not dry_run:
        kept_entries = []
        library_root = MUSIC_DIR.resolve()
        for com, info in entries:
            remove = False
            if info["location"]:
                try:
                    location = Path(info["location"]).resolve()
                    location.relative_to(library_root)
                    remove = not location.exists()
                except Exception:
                    remove = False
            if remove:
                try:
                    com.Delete()
                    stale_removed += 1
                    continue
                except Exception:
                    pass
            kept_entries.append((com, info))
        entries = kept_entries

    by_name, by_location, by_id = _index_entries(entries)

    def find_existing(record):
        stored_id = str(record.get("itunes_persistent_id") or "")
        if stored_id and stored_id in by_id:
            return by_id[stored_id]
        # The path is the next strongest identity: it survives stale/blank tags.
        try:
            location = str((MUSIC_DIR / record["path"]).resolve()).lower()
        except Exception:
            location = ""
        if location and location in by_location:
            com, info = by_location[location]
            try:
                com.UpdateInfoFromFile()
                info = _itunes_track_info(com)
                by_location[location] = (com, info)
            except Exception:
                pass
            return com, info
        pair = (clean_str(record.get("title", "")), clean_str(record.get("artist", "")))
        want = float(record.get("duration") or 0)
        for com, info in by_name.get(pair, []):
            if not want or not info["duration"] or abs(info["duration"] - want) <= 3:
                return com, info
        return None, None

    manifest = load_library()
    added = matched = missing = failed = 0
    imported = {}
    for key, record in manifest["tracks"].items():
        path = MUSIC_DIR / record["path"]
        if not path.exists():
            missing += 1
            continue
        com, info = find_existing(record)
        if com is None:
            if dry_run:
                added += 1
                continue
            try:
                # AddFile returns an IITOperationStatus, not a track.
                operation = library.AddFile(str(path.resolve()))
                com = None
                if operation is not None and operation.Tracks.Count > 0:
                    com = operation.Tracks.Item(1)
            except Exception:
                com = None
            if com is None:
                com, info = find_existing(record)
            else:
                info = _itunes_track_info(com)
            if com is None or info is None:
                failed += 1
                continue
            by_name.setdefault((clean_str(info["name"]), clean_str(info["artist"])), []).append((com, info))
            added += 1
        else:
            matched += 1
        record["itunes_persistent_id"] = info["persistent_id"]
        mark_delivered(manifest, key, record)
        imported[key] = info

    # Playlists mirror the current manifests: all same-name copies are removed
    # and one fresh list is created with this run's tracks. "All Music" is
    # add-only. Deleting any playlist invalidates COM wrappers from earlier
    # snapshots (playlists and tracks), so deletions happen first and tracks are
    # re-read fresh before adding anything.
    if not dry_run:
        all_music = _ensure_single_playlist(source, app, "All Music")
        all_music_id = _itunes_playlist_id(all_music) if all_music is not None else ""
        creations = []
        for name, keys in load_playlists().items():
            if name == "All Music":
                continue
            desired = [imported[k] for k in keys if k in imported]
            desired_ids = {info["persistent_id"] for info in desired}
            pl_entries = [e for e in _list_user_playlists(source) if e["name"] == name]
            if not desired:
                for entry in pl_entries:
                    _delete_user_playlist(source, entry["playlist_id"])
                continue
            matching = next((e for e in pl_entries if e["ids"] == desired_ids), None)
            if matching is not None:
                for entry in pl_entries:
                    if entry["playlist_id"] != matching["playlist_id"]:
                        _delete_user_playlist(source, entry["playlist_id"])
                continue
            for entry in pl_entries:
                _delete_user_playlist(source, entry["playlist_id"])
            creations.append((name, desired))

        entries = _fresh_library_entries(library)
        by_name, by_location, by_id = _index_entries(entries)

        if all_music_id:
            all_music = _find_user_playlist(source, all_music_id)
            if all_music is not None:
                try:
                    existing_ids = {
                        _itunes_id(all_music.Tracks.Item(j))
                        for j in range(1, all_music.Tracks.Count + 1)
                    }
                except Exception:
                    existing_ids = set()
                for info in imported.values():
                    pid = info["persistent_id"]
                    if pid in existing_ids:
                        continue
                    pair = by_id.get(pid)
                    if not pair:
                        continue
                    try:
                        all_music.AddTrack(pair[0])
                        existing_ids.add(pid)
                    except Exception:
                        pass

        for name, desired in creations:
            try:
                new_playlist = app.CreatePlaylist(name)
            except Exception:
                new_playlist = None
            if new_playlist is None:
                continue
            for info in desired:
                pair = by_id.get(info["persistent_id"])
                if not pair:
                    continue
                try:
                    new_playlist.AddTrack(pair[0])
                except Exception:
                    pass

    duplicates_removed = 0
    files_deleted = 0
    if delete_duplicates:
        if not dry_run:
            entries = _fresh_library_entries(library)
            by_name, by_location, by_id = _index_entries(entries)
        canonical = {
            str((MUSIC_DIR / rec["path"]).resolve()).lower()
            for rec in manifest["tracks"].values()
        }
        groups = {}
        for com, info in entries:
            groups.setdefault((clean_str(info["name"]), clean_str(info["artist"])), []).append((com, info))
        for group in groups.values():
            if len(group) < 2:
                continue
            ordered = sorted(group, key=lambda pair: pair[1]["duration"] or 0)
            kept = []
            for com, info in ordered:
                twin = next(
                    (
                        k for k in kept
                        if not info["duration"] or not k[1]["duration"]
                        or abs(info["duration"] - k[1]["duration"]) <= 1.5
                    ),
                    None,
                )
                if twin is None:
                    kept.append((com, info))
                    continue
                keeper = twin
                twin_path = str(Path(twin[1]["location"]).resolve()).lower() if twin[1]["location"] else ""
                info_path = str(Path(info["location"]).resolve()).lower() if info["location"] else ""
                if twin_path not in canonical and info_path in canonical:
                    keeper = (com, info)
                duplicates_removed += 1
                if dry_run:
                    continue
                keeper_com = _find_library_track_by_id(library, keeper[1]["persistent_id"])
                for entry in _list_user_playlists(source):
                    if info["persistent_id"] in entry["ids"] and keeper[1]["persistent_id"] not in entry["ids"]:
                        pl = _find_user_playlist(source, entry["playlist_id"])
                        if pl is not None and keeper_com is not None:
                            try:
                                pl.AddTrack(keeper_com)
                            except Exception:
                                pass
                duplicate_com = _find_library_track_by_id(library, info["persistent_id"])
                if duplicate_com is not None:
                    try:
                        duplicate_com.Delete()
                    except Exception:
                        continue
                if delete_files and info["location"]:
                    duplicate_file = Path(info["location"])
                    try:
                        resolved = str(duplicate_file.resolve()).lower()
                    except Exception:
                        resolved = ""
                    if resolved and resolved not in canonical:
                        try:
                            duplicate_file.unlink()
                            files_deleted += 1
                        except Exception:
                            pass

    # Files deleted from the canonical library must leave iTunes too — including
    # when iTunes copied them into its own media folder (the stored track ID
    # still points at them).
    missing_keys = set()
    for key, record in list(manifest["tracks"].items()):
        if (MUSIC_DIR / record["path"]).exists():
            continue
        missing_keys.add(key)
        stored_id = str(record.get("itunes_persistent_id") or "")
        if dry_run:
            if stored_id:
                stale_removed += 1
            continue
        com = _find_library_track_by_id(library, stored_id) if stored_id else None
        if com is None:
            try:
                location = str((MUSIC_DIR / record["path"]).resolve()).lower()
            except Exception:
                location = ""
            for candidate_com, candidate_info in _fresh_library_entries(library):
                if candidate_info["location"] and str(Path(candidate_info["location"]).resolve()).lower() == location:
                    com = candidate_com
                    break
        if com is not None:
            try:
                com.Delete()
                stale_removed += 1
            except Exception:
                pass
        del manifest["tracks"][key]

    if missing_keys and not dry_run:
        for name, keys in load_playlists().items():
            kept = [k for k in keys if k not in missing_keys]
            if kept != keys:
                save_playlist(name, kept)

    if not dry_run:
        save_library(manifest)

    return {
        "added": added,
        "matched": matched,
        "missing": missing,
        "failed": failed,
        "duplicates_removed": duplicates_removed,
        "stale_removed": stale_removed,
        "files_deleted": files_deleted,
        "dry_run": dry_run,
    }


def auto_import():
    if not AUTO_IMPORT_ITUNES:
        return
    result = import_to_itunes()
    if "error" in result:
        console.print(f"[warning]iTunes import skipped:[/warning] {result['error']}")
        return
    console.print(
        f"[success]iTunes:[/success] added={result['added']} "
        f"matched={result['matched']} duplicates_removed={result['duplicates_removed']} "
        f"files_deleted={result['files_deleted']}"
    )


def watch_library(interval=300, dry_run=False):
    console.print(
        f"[info]Watching {MUSIC_DIR} every {interval}s; Ctrl+C to stop.[/info]"
    )
    while True:
        try:
            migrate_library(dry_run=dry_run)
            result = import_to_itunes(dry_run=dry_run, launch=False)
            if "error" in result:
                console.print(f"[warning]iTunes:[/warning] {result['error']}")
            else:
                console.print(
                    f"[success]iTunes sync:[/success] added={result['added']} "
                    f"duplicates_removed={result['duplicates_removed']} "
                    f"files_deleted={result['files_deleted']}"
                )
        except KeyboardInterrupt:
            break
        except Exception as e:
            console.print(f"[danger]Watch error:[/danger] {e}")
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            break


_IPOD_TRACKS_CACHE = None
_IPOD_TRACKS_LOADED = False


def _itunes_running():
    try:
        listing = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq iTunes.exe"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_NO_WINDOW,
        ).stdout.lower()
        return "itunes.exe" in listing
    except Exception:
        return False


def _ipod_source(app):
    try:
        sources = app.Sources
        for i in range(1, sources.Count + 1):
            src = sources.Item(i)
            try:
                if int(getattr(src, "Kind", 0) or 0) == 2:
                    return src
            except Exception:
                continue
    except Exception:
        pass
    return None


def _ipod_track_info(track):
    info = _itunes_track_info(track)
    return {
        "id": info["persistent_id"],
        "title": info["name"],
        "artist": info["artist"],
        "album": info["album"],
        "duration": info["duration"],
    }


def scan_ipod(launch=False):
    """Read the connected iPod's tracks/playlists; {'error': ...} when absent."""
    try:
        import win32com.client as win32
    except Exception:
        return {"error": "pywin32 is not installed"}
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass
    if not launch and not _itunes_running():
        return {"error": "iTunes is not running"}
    try:
        app = win32.Dispatch("iTunes.Application")
    except Exception as e:
        return {"error": f"iTunes COM unavailable ({e})"}
    dev = _ipod_source(app)
    if dev is None:
        return {"error": "No iPod/device is connected in iTunes"}

    playlists = []
    tracks = []
    seen = set()
    try:
        pls = dev.Playlists
        main_pl = None
        for i in range(1, pls.Count + 1):
            try:
                pl = pls.Item(i)
                name = str(pl.Name)
                kind = int(getattr(pl, "Kind", 0) or 0)
                count = int(pl.Tracks.Count)
            except Exception:
                continue
            playlists.append({
                "name": name,
                "kind": kind,
                "tracks": count,
                "id": _itunes_playlist_id(pl),
            })
            if kind == 1:
                main_pl = pl
        # The main device playlist holds every song; reading only it avoids
        # walking the same 279 tracks once per playlist.
        sources = [main_pl] if main_pl is not None else [
            pls.Item(i) for i in range(1, pls.Count + 1)
        ]
        for pl in sources:
            try:
                count = int(pl.Tracks.Count)
            except Exception:
                continue
            for j in range(1, count + 1):
                try:
                    track = pl.Tracks.Item(j)
                    key = _itunes_id(track) or f"{track.Name}|{track.Artist}"
                    if key in seen:
                        continue
                    seen.add(key)
                    tracks.append(_ipod_track_info(track))
                except Exception:
                    continue
    except Exception as e:
        return {"error": f"Could not read iPod ({e})"}
    return {"device": str(dev.Name), "tracks": tracks, "playlists": playlists}


def _ipod_track_index():
    global _IPOD_TRACKS_CACHE, _IPOD_TRACKS_LOADED
    if not _IPOD_TRACKS_LOADED:
        _IPOD_TRACKS_LOADED = True
        result = scan_ipod(launch=False)
        _IPOD_TRACKS_CACHE = [] if "error" in result else result.get("tracks", [])
    return _IPOD_TRACKS_CACHE or []


def is_on_ipod(track):
    """True when the track is already on the connected iPod (no duplicates on drag)."""
    if not SKIP_IPOD_TRACKS:
        return False
    for info in _ipod_track_index():
        if _fuzzy_same(track, info):
            return True
    return False


def clean_ipod(fix=False):
    """Report (and with fix=True clean) duplicate playlists/tracks on the iPod.

    Device playlists cannot be deleted directly through COM; with fix=True the
    duplicate playlists are cleaned in iTunes first and an iPod sync is started,
    which reconciles the device. Deleting a playlist never deletes its songs.
    """
    try:
        import win32com.client as win32
    except Exception:
        return {"error": "pywin32 is not installed"}
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass
    try:
        app = win32.Dispatch("iTunes.Application")
    except Exception as e:
        return {"error": f"iTunes COM unavailable ({e})"}
    dev = _ipod_source(app)
    if dev is None:
        return {"error": "No iPod/device is connected in iTunes"}
    try:
        pls = dev.Playlists
    except Exception as e:
        return {"error": f"Could not read iPod ({e})"}

    builtin = {"Music", "Movies", "TV Shows", "Books", "Audiobooks"}
    groups = {}
    pls_list = []
    for i in range(1, pls.Count + 1):
        try:
            pl = pls.Item(i)
            name = str(pl.Name)
            kind = int(getattr(pl, "Kind", 0) or 0)
            pid = _itunes_playlist_id(pl)
            count = int(pl.Tracks.Count)
        except Exception:
            continue
        pls_list.append((i, pl, name, kind, pid))
        if kind == 2 and name not in builtin:
            groups.setdefault(name, []).append((i, pl, pid, count))

    duplicate_playlists = []
    for name, items in groups.items():
        if len(items) < 2:
            continue
        ordered = sorted(
            items,
            key=lambda item: int(item[2]) if str(item[2]).isdigit() else 0,
        )
        keep = ordered[-1]
        for i, pl, pid, count in ordered[:-1]:
            duplicate_playlists.append({
                "name": name, "id": pid, "tracks": count, "keep_id": keep[2],
            })

    # Device playlists cannot be deleted directly through COM (Delete returns
    # E_FAIL). Instead clean duplicate playlists in the iTunes library, then
    # let iTunes sync the device, which removes the stale copies.
    if fix and duplicate_playlists:
        try:
            import_to_itunes(dry_run=False)
        except Exception as e:
            console.print(f"[warning]iTunes playlist cleanup failed: {e}[/warning]")
        try:
            dev.UpdateIPod()
        except Exception as e:
            console.print(f"[warning]iPod sync could not be started: {e}[/warning]")
        for _ in range(30):
            time.sleep(2)
            try:
                current = dev.Playlists
                current_groups = {}
                for i in range(1, current.Count + 1):
                    pl = current.Item(i)
                    if int(getattr(pl, "Kind", 0) or 0) != 2:
                        continue
                    name = str(pl.Name)
                    if name in builtin:
                        continue
                    current_groups.setdefault(name, []).append(
                        (_itunes_playlist_id(pl), int(pl.Tracks.Count))
                    )
                remaining = []
                for name, items in current_groups.items():
                    if len(items) > 1:
                        ordered = sorted(
                            items,
                            key=lambda item: int(item[0]) if str(item[0]).isdigit() else 0,
                        )
                        for pid, count in ordered[:-1]:
                            remaining.append({
                                "name": name, "id": pid, "tracks": count,
                                "keep_id": ordered[-1][0],
                            })
                if not remaining:
                    duplicate_playlists = []
                    break
                duplicate_playlists = remaining
            except Exception:
                break

    duplicate_tracks = []
    main = next((pl for i, pl, name, kind, pid in pls_list if kind == 1), None)
    if main is not None:
        entries = []
        try:
            total = int(main.Tracks.Count)
        except Exception:
            total = 0
        for i in range(1, total + 1):
            try:
                track = main.Tracks.Item(i)
                info = _itunes_track_info(track)
                info["obj"] = track
                entries.append(info)
            except Exception:
                continue
        by_pair = {}
        for info in entries:
            pair = (clean_str(info["name"]), clean_str(info["artist"]))
            by_pair.setdefault(pair, []).append(info)
        for group in by_pair.values():
            if len(group) < 2:
                continue
            kept = []
            for info in group:
                twin = next(
                    (
                        k for k in kept
                        if not info["duration"] or not k["duration"]
                        or abs(info["duration"] - k["duration"]) <= 1.5
                    ),
                    None,
                )
                if twin is None:
                    kept.append(info)
                    continue
                duplicate_tracks.append({
                    "name": info["name"],
                    "artist": info["artist"],
                    "duration": info["duration"],
                })
                if not fix:
                    continue
                for i, pl, name, kind, pid in pls_list:
                    if kind != 2:
                        continue
                    try:
                        ids = {
                            _itunes_id(pl.Tracks.Item(j))
                            for j in range(1, pl.Tracks.Count + 1)
                        }
                    except Exception:
                        continue
                    if info["persistent_id"] in ids and twin["persistent_id"] not in ids:
                        try:
                            pl.AddTrack(twin["obj"])
                        except Exception:
                            pass
                try:
                    info["obj"].Delete()
                except Exception:
                    pass

    return {
        "device": str(dev.Name),
        "playlists": len(pls_list),
        "duplicate_playlists": duplicate_playlists,
        "duplicate_tracks": duplicate_tracks,
        "fixed": bool(fix),
    }


def _station_playlists_from_args(args, limit):
    """Build a playlist list from every station flag that was passed.

    The interactive menu lets people pick several stations at once; the CLI
    flags follow the same model, so ``--mix --neighbours`` runs both.
    """
    playlists = []
    stations = (
        (args.weekly, STATION_TITLES["weekly"], "weekly", get_lastfm_weekly_tracks),
        (args.mix, STATION_TITLES["mix"], "mix", get_lastfm_mix),
        (args.neighbours, STATION_TITLES["neighbours"], "neighbours", get_lastfm_neighbours),
        (args.library, STATION_TITLES["library"], "library", get_lastfm_library),
        (args.obsessions, STATION_TITLES["obsessions"], "obsessions", get_lastfm_obsessions),
        (args.recommendations, STATION_TITLES["recommendations"], "recommendations", get_lastfm_recommendations),
    )
    for enabled, title, playlist_id, fetch in stations:
        if enabled:
            playlists.append({
                "title": title,
                "id": playlist_id,
                "fetch": lambda f=fetch: f(limit=limit),
            })

    if args.artist:
        artist_name = args.artist.strip()
        if artist_name:
            playlists.append({
                "title": f"Artist Radio - {artist_name}",
                "id": "artist_radio",
                "fetch": lambda a=artist_name: get_lastfm_artist_radio(a, limit=limit),
            })
    return playlists


def _fetch_url_playlists(urls, limit):
    """Parse one or more playlist URLs into download-ready playlists."""
    playlists = []
    used_titles = {}
    for url in urls:
        lower = url.lower()
        if "youtube.com" in lower or "youtu.be" in lower:
            playlist_title, tracks = get_youtube_tracks(url)
        elif "apple.com" in lower:
            playlist_title, tracks = get_apple_music_tracks(url)
        elif "spotify.com" in lower:
            playlist_title, tracks = get_spotify_tracks(url)
        elif "jiosaavn.com" in lower:
            playlist_title, tracks = get_jiosaavn_tracks(url)
        elif "last.fm" in lower:
            playlist_title, tracks = get_lastfm_url_tracks(url, limit=limit)
        else:
            console.print("[danger]Unsupported platform URL:[/danger] " + url)
            continue

        if not tracks:
            console.print(f"[warning]No tracks found in:[/warning] {url}")
            continue

        count = used_titles.get(playlist_title, 0) + 1
        used_titles[playlist_title] = count
        if count > 1:
            playlist_title = f"{playlist_title} ({count})"

        playlists.append({"title": playlist_title, "id": "url", "tracks": tracks})
    return playlists


def main():
    global AUTO_IMPORT_ITUNES, RUN_WORKERS
    parser = argparse.ArgumentParser(description="BrainzPod Music Downloader & Last.fm Playlist Generator")

    parser.add_argument(
        "mode",
        nargs="?",
        default="playlist",
        help="Mode: playlist, song, album, migrate, import, watch, or lastfm"
    )

    parser.add_argument(
        "query",
        nargs="*",
        help="Song name, album name, or playlist URL"
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=f"Target number of tracks per playlist (default: {DEFAULT_LIMIT})"
    )

    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Tracks downloaded in parallel (1-8; default: config download_workers or 3)"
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

    parser.add_argument(
        "--no-lyrics",
        action="store_true",
        help="Disable fetching and embedding lyrics"
    )

    parser.add_argument(
        "--refresh-lyrics",
        metavar="TITLE",
        help="Re-fetch and re-embed lyrics for one existing library track (exact title)"
    )

    parser.add_argument(
        "--refresh-all-lyrics",
        action="store_true",
        help="Upgrade every library track to synced LRC lyrics where available"
    )

    parser.add_argument(
        "--no-import",
        action="store_true",
        help="Do not run the iTunes import/dedupe after downloading"
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="For migrate/import/watch/refresh-all-lyrics: report changes without writing or deleting"
    )

    parser.add_argument(
        "--interval",
        type=int,
        default=300,
        help="Seconds between watch passes (default: 300)"
    )

    parser.add_argument(
        "--fix",
        action="store_true",
        help="For device: remove duplicate playlists/tracks found on the connected iPod"
    )

    parser.add_argument(
        "--browser",
        type=str,
        default="",
        help='For cookies: browser spec, e.g. "chrome" or "chrome:C:\\path\\to\\Profile"'
    )

    parser.add_argument(
        "--playlist-url",
        action="append",
        default=[],
        metavar="URL",
        help="Playlist URL to import; repeat for several (YouTube, Spotify, Apple Music, JioSaavn, Last.fm)"
    )

    args = parser.parse_args()

    RUN_WORKERS = _clamp_workers(args.workers) if args.workers is not None else None
    if args.workers is not None and RUN_WORKERS != args.workers:
        console.print(f"[warning]--workers clamped to {RUN_WORKERS} (valid: 1-8).[/warning]")

    if args.no_import:
        AUTO_IMPORT_ITUNES = False

    should_embed_lyrics = EMBED_LYRICS and not args.no_lyrics
    query = " ".join(args.query).strip()

    if args.refresh_lyrics:
        refresh_lyrics(args.refresh_lyrics)
        return

    if args.refresh_all_lyrics:
        refresh_all_lyrics(
            limit=args.limit if (args.limit or 0) > 0 else 0,
            dry_run=args.dry_run,
        )
        return

    if args.mode == "cookies":
        save_cookies(args.browser or None)
        return

    if args.mode == "migrate":
        migrate_library(dry_run=args.dry_run)
        if not args.no_import and not args.dry_run:
            auto_import()
        return

    if args.mode == "import":
        result = import_to_itunes(dry_run=args.dry_run)
        if "error" in result:
            console.print(f"[danger]iTunes import failed:[/danger] {result['error']}")
        else:
            console.print(f"[success]iTunes import:[/success] {result}")
        return

    if args.mode == "watch":
        watch_library(interval=args.interval, dry_run=args.dry_run)
        return

    if args.mode == "device":
        result = clean_ipod(fix=args.fix)
        if "error" in result:
            console.print(f"[danger]iPod:[/danger] {result['error']}")
        else:
            console.print(f"[success]iPod:[/success] {result['device']}")
            console.print(
                f"duplicate playlists: {len(result['duplicate_playlists'])} | "
                f"duplicate tracks: {len(result['duplicate_tracks'])}"
                + (" (fixed)" if result["fixed"] else " (report only, use --fix)")
            )
        return

    if args.mode == "song":
        if not query:
            print("Provide song name")
            return
        download_single_song(query, embed_lyrics=should_embed_lyrics)
        return

    if args.mode == "album":
        if not query:
            print("Provide album name")
            return
        download_album(query, embed_lyrics=should_embed_lyrics)
        return

    limit = args.limit if args.limit is not None else DEFAULT_LIMIT

    if args.mode == "playlist" and (query or args.playlist_url):
        urls = []
        for raw in list(args.playlist_url) + list(args.query):
            url = raw.strip()
            if url.lower().startswith(("http://", "https://")) and url not in urls:
                urls.append(url)
        if urls:
            playlists = _fetch_url_playlists(urls, limit)
            if not playlists:
                return
        elif query:
            print("To sync a specific playlist URL, use: py sync.py playlist <url>")
            return
        else:
            playlists = []

    elif args.weekly or args.mix or args.neighbours or args.library or args.obsessions or args.recommendations or args.artist:
        # Unattended flags: any number of stations can be selected at once.
        playlists = _station_playlists_from_args(args, limit)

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

    downloaded_any = False
    processed_any = False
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

        legacy_folder = MUSIC_DIR / pname
        if legacy_folder.exists():
            console.print(
                f"[warning]Legacy folder '{pname}' still exists; run "
                f"[bold]py sync.py migrate[/bold] to move it into the library.[/warning]"
            )

        console.print(f"[success]Tracks found:[/success] {len(tracks)}\n")

        playlist_keys = []

        def process_track(idx, track, _pname=pname, _tracks=tracks):
            console.print(
                f"[bold blue][{idx}/{len(_tracks)}][/bold blue] "
                f"[bold white]{track['artist']}[/bold white] - [dim]{track['title']}[/dim]"
            )
            if PLAYLIST_INCLUDE_EXISTING:
                local_key = find_local_key(track)
                if local_key:
                    console.print("  [dim]Using existing library track.[/dim]")
                    return local_key
            if is_delivered(track) or is_on_ipod(track):
                console.print("  [dim]Already delivered; skipping.[/dim]")
                return None
            enriched = enrich_metadata(track)
            if PLAYLIST_INCLUDE_EXISTING:
                local_key = find_local_key(enriched)
                if local_key:
                    console.print("  [dim]Using existing library track.[/dim]")
                    return local_key
            if is_delivered(enriched) or is_on_ipod(enriched):
                console.print("  [dim]Already delivered; skipping.[/dim]")
                return None
            mp3 = download_song(enriched, playlist=_pname)
            if not mp3:
                return None
            embed_metadata(mp3, enriched, embed_lyrics=should_embed_lyrics)
            print("Finished")
            return enriched.get("_key") or track_key(enriched)

        results = download_tracks_parallel(tracks, process_track)
        for result in results:
            if result is None:
                continue
            playlist_keys.append(result)
            downloaded_any = True

        # Always overwrite the manifest, even when every track was already
        # delivered: the old playlist must die instead of keeping last week's
        # list forever.
        save_playlist(pname, playlist_keys)
        processed_any = True

    if downloaded_any or processed_any:
        auto_import()


if __name__ == "__main__":
    main()
