import re
import json
import html
import shutil
import base64
import unicodedata
import requests
import subprocess
from pathlib import Path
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
    "User-Agent": "ListenBrainzSync/1.0"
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

def get_lastfm_weekly_tracks(limit=20):
    """Fetch the user's weekly track chart from Last.fm."""
    if not LASTFM_API_KEY or not LASTFM_USER or LASTFM_API_KEY == "YOUR_LASTFM_API_KEY":
        console.print("[danger]Last.fm not configured.[/danger]")
        console.print("Set 'lastfm_api_key' and 'lastfm_user' in config.json.")
        console.print("Get a free API key at https://www.last.fm/api/account/create")
        return []

    console.print(f"  [info]Fetching Last.fm weekly chart for:[/info] {LASTFM_USER}")
    url = "http://ws.audioscrobbler.com/2.0/"
    params = {
        "method": "user.getweeklytrackchart",
        "user": LASTFM_USER,
        "api_key": LASTFM_API_KEY,
        "format": "json",
    }
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            console.print(f"[danger]Last.fm request failed: {r.status_code}[/danger]")
            return []
        data = r.json()
    except Exception as e:
        console.print(f"[danger]Last.fm fetch failed:[/danger] {e}")
        return []

    chart = data.get("weeklytrackchart", {}).get("track", [])
    if isinstance(chart, dict):
        chart = [chart]

    tracks = []
    for t in chart:
        artist = ""
        if isinstance(t.get("artist"), dict):
            artist = t["artist"].get("#text", "")
        elif isinstance(t.get("artist"), str):
            artist = t["artist"]
        title = t.get("name", "")
        if artist and title:
            tracks.append({"artist": artist, "title": title})
        if limit and len(tracks) >= limit:
            break

    return tracks


def get_lastfm_recommendations(limit=20):
    """Generate NEW recommended tracks from the user's weekly listening via Last.fm similar tracks."""
    if not LASTFM_API_KEY or not LASTFM_USER or LASTFM_API_KEY == "YOUR_LASTFM_API_KEY":
        console.print("[danger]Last.fm not configured.[/danger]")
        console.print("Set 'lastfm_api_key' and 'lastfm_user' in config.json.")
        console.print("Get a free API key at https://www.last.fm/api/account/create")
        return []

    # Seed from the user's weekly top tracks (full chart for best seeds)
    seeds = get_lastfm_weekly_tracks(limit=None)
    if not seeds:
        console.print("[warning]No weekly tracks to seed recommendations from.[/warning]")
        return []

    console.print(f"  [info]Generating recommendations from {len(seeds)} seed tracks (target: {limit})...[/info]")

    seen = set((t["artist"].lower(), t["title"].lower()) for t in seeds)
    recommended = []

    # Dynamically scale seeds and similar tracks based on target limit
    seed_count = min(len(seeds), max(8, limit // 2))
    sim_limit = max(5, min(30, (limit // max(1, seed_count)) + 5))

    for seed in seeds[:seed_count]:
        if len(recommended) >= limit:
            break
        params = {
            "method": "track.getsimilar",
            "artist": seed["artist"],
            "track": seed["title"],
            "api_key": LASTFM_API_KEY,
            "format": "json",
            "limit": sim_limit,
        }
        try:
            r = requests.get("http://ws.audioscrobbler.com/2.0/", params=params, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                continue
            data = r.json()
        except Exception:
            continue

        similar = data.get("similartracks", {}).get("track", [])
        if isinstance(similar, dict):
            similar = [similar]

        for t in similar:
            artist = ""
            if isinstance(t.get("artist"), dict):
                artist = t["artist"].get("name", "") or t["artist"].get("#text", "")
            elif isinstance(t.get("artist"), str):
                artist = t["artist"]
            title = t.get("name", "")
            if not artist or not title:
                continue
            key = (artist.lower(), title.lower())
            if key in seen:
                continue
            seen.add(key)
            recommended.append({"artist": artist, "title": title})
            if len(recommended) >= limit:
                break

    return recommended


def get_lastfm_mix(limit=20):
    """Favorites + new tracks: weekly top tracks + recommendations combined (Weekly Jams)."""
    half = max(1, limit // 2)
    seeds = get_lastfm_weekly_tracks(limit=half)
    recs = get_lastfm_recommendations(limit=limit - len(seeds))
    seen = set()
    out = []
    for s, r in itertools.zip_longest(seeds, recs):
        for t in (s, r):
            if t:
                key = (t["artist"].lower(), t["title"].lower())
                if key not in seen:
                    seen.add(key)
                    out.append(t)
                    if len(out) >= limit:
                        return out
    return out


def get_lastfm_neighbours(limit=20):
    """Taste-match: discover tracks from artists similar to the user's top artists."""
    if not LASTFM_API_KEY or not LASTFM_USER:
        return []

    # Scale number of top artists to check based on target limit
    artist_fetch_count = max(5, min(25, limit // 2))
    try:
        r = requests.get("http://ws.audioscrobbler.com/2.0/", params={
            "method": "user.gettopartists", "user": LASTFM_USER,
            "api_key": LASTFM_API_KEY, "format": "json", "limit": artist_fetch_count, "period": "overall",
        }, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return []
        data = r.json()
    except Exception:
        return []
    top_artists = data.get("topartists", {}).get("artist", [])
    if isinstance(top_artists, dict):
        top_artists = [top_artists]

    seen_artists = set(a.get("name", "").lower() for a in top_artists)
    seen_tracks = set()
    out = []

    for a in top_artists:
        if len(out) >= limit:
            break
        artist_name = a.get("name", "")
        if not artist_name:
            continue
        # Find similar artists
        try:
            r = requests.get("http://ws.audioscrobbler.com/2.0/", params={
                "method": "artist.getsimilar", "artist": artist_name,
                "api_key": LASTFM_API_KEY, "format": "json", "limit": 4,
            }, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                continue
            sim_data = r.json()
        except Exception:
            continue
        similar = sim_data.get("similarartists", {}).get("artist", [])
        if isinstance(similar, dict):
            similar = [similar]
        for sa in similar:
            if len(out) >= limit:
                break
            sa_name = sa.get("name", "")
            if not sa_name or sa_name.lower() in seen_artists:
                continue
            seen_artists.add(sa_name.lower())
            # Get top tracks of similar artist
            try:
                r = requests.get("http://ws.audioscrobbler.com/2.0/", params={
                    "method": "artist.gettoptracks", "artist": sa_name,
                    "api_key": LASTFM_API_KEY, "format": "json", "limit": 4,
                }, headers=HEADERS, timeout=20)
                if r.status_code != 200:
                    continue
                tdata = r.json()
            except Exception:
                continue
            tracks = tdata.get("toptracks", {}).get("track", [])
            if isinstance(tracks, dict):
                tracks = [tracks]
            for t in tracks:
                title = t.get("name", "")
                if not title:
                    continue
                key = (sa_name.lower(), title.lower())
                if key in seen_tracks:
                    continue
                seen_tracks.add(key)
                out.append({"artist": sa_name, "title": title})
                if len(out) >= limit:
                    return out
    return out


def get_lastfm_library(limit=20):
    """Personal rotation: user's top tracks (library shuffle)."""
    if not LASTFM_API_KEY or not LASTFM_USER:
        return []
    try:
        r = requests.get("http://ws.audioscrobbler.com/2.0/", params={
            "method": "user.gettoptracks", "user": LASTFM_USER,
            "api_key": LASTFM_API_KEY, "format": "json", "limit": limit, "period": "overall",
        }, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return []
        data = r.json()
    except Exception:
        return []
    tracks = data.get("toptracks", {}).get("track", [])
    if isinstance(tracks, dict):
        tracks = [tracks]
    out = []
    for t in tracks:
        artist = ""
        if isinstance(t.get("artist"), dict):
            artist = t["artist"].get("name", "") or t["artist"].get("#text", "")
        elif isinstance(t.get("artist"), str):
            artist = t["artist"]
        title = t.get("name", "")
        if artist and title:
            out.append({"artist": artist, "title": title})
    return out[:limit]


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
    query = f"{track['title']} {track['artist']}"

    url = "https://itunes.apple.com/search"

    params = {
        "term": query,
        "entity": "song",
        "limit": 1
    }

    try:
        r = requests.get(url, params=params, timeout=20)
        data = r.json()

        if data["resultCount"] > 0:
            item = data["results"][0]

            track["title"] = item.get("trackName", track.get("title"))
            track["artist"] = item.get("artistName", track.get("artist"))
            track["album"] = item.get("collectionName")
            track["genre"] = item.get("primaryGenreName")
            track["year"] = item.get("releaseDate", "")[:4]
            track["duration"] = (item.get("trackTimeMillis") or 0) / 1000.0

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
    yt_query = f"{title} {artist} official audio" if (artist and artist.lower() not in title.lower()) else f"{title} official audio"
    console.print(f"  [info]Searching YouTube:[/info] {yt_query}")

    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",

        f"ytsearch1:{yt_query}",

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
        str(outdir / f"{safe_name}.%(ext)s")
    ]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore"
    )

    if result.returncode != 0:
        print("yt-dlp failed")
        print(result.stderr[:1000])
        return None

    if final_mp3.exists():
        return final_mp3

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
    if not LASTFM_API_KEY or not LASTFM_USER or LASTFM_API_KEY == "YOUR_LASTFM_API_KEY":
        console.print("\n[danger]Last.fm is not configured.[/danger]")
        console.print("Please set [bold cyan]'lastfm_api_key'[/bold cyan] and [bold cyan]'lastfm_user'[/bold cyan] in config.json.")
        console.print("Get a free API key at https://www.last.fm/api/account/create\n")
        return []

    current_limit = {"val": limit}

    options = [
        {
            "id": "recommendations",
            "name": "Recommendations",
            "title": f"Last.fm Recommendations - {LASTFM_USER}",
            "desc": "Discover new tracks similar to your weekly listening",
            "fetch": lambda: get_lastfm_recommendations(limit=current_limit["val"]),
        },
        {
            "id": "weekly",
            "name": "Weekly Chart",
            "title": f"Last.fm Weekly - {LASTFM_USER}",
            "desc": "Your most played tracks from the past week",
            "fetch": lambda: get_lastfm_weekly_tracks(limit=current_limit["val"]),
        },
        {
            "id": "mix",
            "name": "Mix (Weekly Jams)",
            "title": f"Last.fm Mix - {LASTFM_USER}",
            "desc": "Blend of weekly favorites + new recommendations",
            "fetch": lambda: get_lastfm_mix(limit=current_limit["val"]),
        },
        {
            "id": "neighbours",
            "name": "Neighbours",
            "title": f"Last.fm Neighbours - {LASTFM_USER}",
            "desc": "Tracks from artists similar to your top artists",
            "fetch": lambda: get_lastfm_neighbours(limit=current_limit["val"]),
        },
        {
            "id": "library",
            "name": "Library Rotation",
            "title": f"Last.fm Library - {LASTFM_USER}",
            "desc": "Personal rotation: your all-time top tracks",
            "fetch": lambda: get_lastfm_library(limit=current_limit["val"]),
        },
    ]

    if LB_USER:
        options.append({
            "id": "listenbrainz",
            "name": "ListenBrainz Playlists",
            "title": "ListenBrainz Playlists",
            "desc": f"Sync playlists created for {LB_USER}",
            "fetch": "listenbrainz",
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
    console.print(f"[dim]User: [bold cyan]{LASTFM_USER}[/bold cyan] | Target: [bold cyan]{current_limit['val']}[/bold cyan] tracks/playlist (type [bold yellow]'limit <N>'[/bold yellow] to change)[/dim]\n")

    while True:
        choice = Prompt.ask(
            f"[bold yellow]Select playlist(s) (e.g. 1, 3 | 'all' | 'limit 50' | 'q' to quit)[/bold yellow]"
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
            # Select all Last.fm options (excluding ListenBrainz)
            return [opt for opt in options if opt["id"] != "listenbrainz"]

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
        help="Sync your Last.fm weekly listened chart"
    )

    parser.add_argument(
        "--mix",
        action="store_true",
        help="Weekly Jams: favorites + new tracks combined"
    )

    parser.add_argument(
        "--neighbours",
        action="store_true",
        help="Taste-match: tracks from similar users"
    )

    parser.add_argument(
        "--library",
        action="store_true",
        help="Personal rotation: your top tracks"
    )

    parser.add_argument(
        "--recommendations",
        action="store_true",
        help="Last.fm recommendations from weekly listening"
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

    elif args.weekly or args.mix or args.neighbours or args.library or args.recommendations:
        # Optional CLI flags for unattended/direct execution
        if args.weekly:
            playlists = [{"title": f"Last.fm Weekly - {LASTFM_USER}", "id": "weekly", "fetch": lambda: get_lastfm_weekly_tracks(limit=limit)}]
        elif args.mix:
            playlists = [{"title": f"Last.fm Mix - {LASTFM_USER}", "id": "mix", "fetch": lambda: get_lastfm_mix(limit=limit)}]
        elif args.neighbours:
            playlists = [{"title": f"Last.fm Neighbours - {LASTFM_USER}", "id": "neighbours", "fetch": lambda: get_lastfm_neighbours(limit=limit)}]
        elif args.library:
            playlists = [{"title": f"Last.fm Library - {LASTFM_USER}", "id": "library", "fetch": lambda: get_lastfm_library(limit=limit)}]
        else:
            playlists = [{"title": f"Last.fm Recommendations - {LASTFM_USER}", "id": "recommendations", "fetch": lambda: get_lastfm_recommendations(limit=limit)}]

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
